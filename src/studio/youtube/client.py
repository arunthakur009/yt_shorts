"""Isolated YouTube Data API v3 REST & resumable upload client."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from studio.schemas import YouTubeMetadata
from studio.youtube.models import YouTubeChannelInfo
from studio.youtube.oauth import redact_secrets

YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_UPLOAD_BASE = "https://youtube.googleapis.com/upload/youtube/v3"
DEFAULT_RESUMABLE_CHUNK_SIZE = 4 * 1024 * 1024  # Multiple of 256 KiB


class YouTubeAPIError(Exception):
    """Structured error raised when the YouTube Data API rejects a request."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        reason: str | None = None,
        is_retryable: bool = False,
        is_quota_exceeded: bool = False,
    ) -> None:
        super().__init__(redact_secrets(message))
        self.status_code = status_code
        self.reason = reason
        self.is_retryable = is_retryable
        self.is_quota_exceeded = is_quota_exceeded


class YouTubeUploadUncertainError(YouTubeAPIError):
    """Raised when network interruption leaves final upload outcome ambiguous."""

    def __init__(
        self,
        message: str,
        *,
        session_uri: str,
        bytes_uploaded: int,
    ) -> None:
        super().__init__(message, is_retryable=False)
        self.session_uri = session_uri
        self.bytes_uploaded = bytes_uploaded


def _parse_api_error(resp: httpx.Response) -> tuple[str, str | None, bool]:
    """Extract error message, reason code, and quota flag from YouTube JSON error."""
    reason: str | None = None
    msg = resp.text[:400]
    try:
        data = resp.json()
        err = data.get("error") or {}
        if isinstance(err, dict):
            msg = str(err.get("message") or msg)
            errors = err.get("errors") or []
            if errors and isinstance(errors[0], dict):
                reason = str(errors[0].get("reason") or "") or None
    except Exception:
        pass
    is_quota = reason in {
        "quotaExceeded",
        "dailyLimitExceeded",
        "uploadLimitExceeded",
    }
    return redact_secrets(msg), reason, is_quota


def _is_retryable(status_code: int, reason: str | None) -> bool:
    """Transient failures: server errors and short-term rate limits, but not daily quota."""
    return (
        status_code >= 500
        or status_code in (408, 429)
        or reason in {"rateLimitExceeded", "userRateLimitExceeded", "userRequestsExceedRateLimit"}
    )


def _backoff_seconds(attempt: int, resp: httpx.Response | None) -> float:
    """Exponential backoff, honouring a numeric Retry-After header (capped at 60s)."""
    delay = float(2 ** (attempt - 1))
    retry_after = resp.headers.get("retry-after", "") if resp is not None else ""
    if retry_after.isdigit():
        delay = max(delay, float(retry_after))
    return min(delay, 60.0)


def _parse_range_header(range_val: str | None) -> int | None:
    """Parse 'bytes=0-1048575' into next byte offset (1048576)."""
    if not range_val:
        return None
    match = re.search(r"bytes=\d+-(\d+)", range_val)
    if not match:
        return None
    return int(match.group(1)) + 1


class YouTubeDataClient:
    """Thin, mock-friendly REST client for official YouTube Data API v3 operations."""

    def __init__(
        self,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._sleep = sleep
        self._http_client = http_client
        self._timeout = timeout_seconds

    def _client(self) -> tuple[httpx.Client, bool]:
        if self._http_client is not None:
            return self._http_client, False
        return httpx.Client(timeout=self._timeout), True

    @staticmethod
    def _auth_header(access_token: str | None) -> dict[str, str]:
        return {"Authorization": f"Bearer {access_token}"} if access_token else {}

    @staticmethod
    def build_video_resource(metadata: YouTubeMetadata) -> dict[str, Any]:
        """Build an official YouTube Data API v3 Video resource body."""
        status_obj: dict[str, Any] = {
            "privacyStatus": metadata.visibility.value,
            "selfDeclaredMadeForKids": metadata.made_for_kids,
        }
        if metadata.publish_at is not None:
            status_obj["privacyStatus"] = "private"
            status_obj["publishAt"] = metadata.publish_at.isoformat().replace("+00:00", "Z")
        return {
            "snippet": {
                "title": metadata.title,
                "description": metadata.description,
                "tags": list(metadata.tags),
                "categoryId": metadata.category_id,
            },
            "status": status_obj,
        }

    def get_my_channel(self, access_token: str) -> YouTubeChannelInfo:
        """Fetch authenticated channel ID and title via channels.list(mine=true)."""
        client, should_close = self._client()
        try:
            resp = client.get(
                f"{YOUTUBE_API_BASE}/channels",
                params={"part": "snippet,status", "mine": "true"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error querying YouTube channel: {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code != 200:
            msg, reason, is_quota = _parse_api_error(resp)
            raise YouTubeAPIError(
                f"Failed to retrieve YouTube channel (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                reason=reason,
                is_retryable=_is_retryable(resp.status_code, reason),
                is_quota_exceeded=is_quota,
            )

        items = resp.json().get("items") or []
        if not items:
            raise YouTubeAPIError(
                "Authenticated Google account has no active YouTube channel.",
                status_code=404,
                reason="channelNotFound",
            )
        if len(items) > 1:
            raise YouTubeAPIError(
                "Authorization matches several YouTube channels; reconnect and pick one channel.",
                reason="ambiguousChannel",
            )
        first = items[0]
        snippet = first.get("snippet") or {}
        return YouTubeChannelInfo(
            channel_id=str(first["id"]),
            title=str(snippet.get("title") or first["id"]),
            custom_url=snippet.get("customUrl"),
        )

    def initiate_resumable_upload(
        self,
        *,
        access_token: str,
        metadata: YouTubeMetadata,
        total_bytes: int,
        mime_type: str = "video/mp4",
    ) -> str:
        """Initiate a YouTube Data API v3 resumable upload session and return its URI."""
        if total_bytes <= 0:
            raise YouTubeAPIError("Cannot initiate upload for an empty video file.")
        body = self.build_video_resource(metadata)
        client, should_close = self._client()
        try:
            resp = client.post(
                f"{YOUTUBE_UPLOAD_BASE}/videos",
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(total_bytes),
                    "X-Upload-Content-Type": mime_type,
                },
                json=body,
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error initiating resumable upload: {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code not in (200, 201):
            msg, reason, is_quota = _parse_api_error(resp)
            raise YouTubeAPIError(
                f"Failed to initiate YouTube upload (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                reason=reason,
                is_retryable=_is_retryable(resp.status_code, reason),
                is_quota_exceeded=is_quota,
            )

        session_uri = resp.headers.get("location")
        if not session_uri:
            raise YouTubeAPIError("YouTube resumable upload initiation did not return a Location URI.")
        return session_uri

    def probe_resumable_status(
        self,
        *,
        session_uri: str,
        total_bytes: int,
        access_token: str | None = None,
    ) -> tuple[str, int, dict[str, Any] | None]:
        """Query server offset or final result for an interrupted upload session."""
        client, should_close = self._client()
        try:
            resp = client.put(
                session_uri,
                headers={
                    **self._auth_header(access_token),
                    "Content-Length": "0",
                    "Content-Range": f"bytes */{total_bytes}",
                },
                content=b"",
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error probing resumable session status: {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code in (200, 201):
            return "completed", total_bytes, resp.json()
        if resp.status_code == 308:
            next_offset = _parse_range_header(resp.headers.get("range")) or 0
            return "incomplete", next_offset, None
        if resp.status_code in (404, 410):
            return "expired", 0, None
        msg, reason, is_quota = _parse_api_error(resp)
        raise YouTubeAPIError(
            f"Unexpected response probing upload session (HTTP {resp.status_code}): {msg}",
            status_code=resp.status_code,
            reason=reason,
            is_retryable=_is_retryable(resp.status_code, reason),
            is_quota_exceeded=is_quota,
        )

    def upload_resumable_chunks(
        self,
        *,
        session_uri: str,
        video_path: Path,
        start_offset: int = 0,
        chunk_size: int = DEFAULT_RESUMABLE_CHUNK_SIZE,
        max_retries: int = 3,
        mime_type: str = "video/mp4",
        on_chunk_progress: Callable[[int, int], None] | None = None,
        access_token: str | None = None,
    ) -> tuple[int, dict[str, Any], int]:
        """Stream file chunks to a resumable session, probing the server after any ambiguity.

        Raises YouTubeUploadUncertainError whenever the final chunk may have been accepted without
        confirmation, and a retryable YouTubeAPIError when the same session can still be resumed.
        """
        total_bytes = video_path.stat().st_size
        if total_bytes <= 0:
            raise YouTubeAPIError(f"Video file is empty: {video_path}")

        def _report(done: int) -> None:
            if on_chunk_progress:
                on_chunk_progress(done, total_bytes)

        offset = max(0, min(start_offset, total_bytes))
        retries_used = 0  # consecutive attempts without progress
        total_retries_performed = 0
        client, should_close = self._client()
        try:
            with video_path.open("rb") as handle:
                while offset < total_bytes:
                    handle.seek(offset)
                    chunk = handle.read(chunk_size)
                    if not chunk:
                        break
                    end = offset + len(chunk) - 1
                    is_final_chunk = (end + 1) >= total_bytes

                    resp: httpx.Response | None = None
                    cause: Exception | None = None
                    try:
                        resp = client.put(
                            session_uri,
                            headers={
                                **self._auth_header(access_token),
                                "Content-Length": str(len(chunk)),
                                "Content-Range": f"bytes {offset}-{end}/{total_bytes}",
                                "Content-Type": mime_type,
                            },
                            content=chunk,
                        )
                    except httpx.RequestError as exc:
                        cause = exc
                        status, reason, is_quota = None, None, False
                        problem = f"Network interruption during upload at byte {offset}: {exc}"

                    if resp is not None:
                        if resp.status_code in (200, 201):
                            _report(total_bytes)
                            return total_bytes, resp.json(), total_retries_performed

                        status = resp.status_code
                        if status == 308:
                            # No Range header means the server has stored nothing yet.
                            acknowledged = _parse_range_header(resp.headers.get("range")) or 0
                            advanced = acknowledged > offset
                            offset = acknowledged
                            _report(offset)
                            if advanced:
                                retries_used = 0
                                continue
                            reason, is_quota = None, False
                            problem = f"Server acknowledged no new data at byte {offset}"
                        else:
                            msg, reason, is_quota = _parse_api_error(resp)
                            problem = f"YouTube upload failed at byte {offset} (HTTP {status}): {msg}"
                            if not _is_retryable(status, reason):
                                raise YouTubeAPIError(
                                    problem,
                                    status_code=status,
                                    reason=reason,
                                    is_quota_exceeded=is_quota,
                                )

                    if retries_used >= max_retries:
                        if is_final_chunk and status != 308:
                            raise YouTubeUploadUncertainError(
                                f"Final chunk outcome uncertain. {problem}",
                                session_uri=session_uri,
                                bytes_uploaded=offset,
                            ) from cause
                        raise YouTubeAPIError(
                            problem, status_code=status, reason=reason, is_retryable=True
                        ) from cause

                    retries_used += 1
                    total_retries_performed += 1
                    self._sleep(_backoff_seconds(retries_used, resp))
                    if status == 308:
                        continue

                    try:
                        state, probed_offset, payload = self.probe_resumable_status(
                            session_uri=session_uri,
                            total_bytes=total_bytes,
                            access_token=access_token,
                        )
                    except YouTubeAPIError as probe_exc:
                        if is_final_chunk:
                            raise YouTubeUploadUncertainError(
                                f"Upload outcome uncertain after final chunk failure: {probe_exc}",
                                session_uri=session_uri,
                                bytes_uploaded=offset,
                            ) from probe_exc
                        raise
                    if state == "completed" and payload is not None:
                        _report(total_bytes)
                        return total_bytes, payload, total_retries_performed
                    if state == "incomplete":
                        if probed_offset > offset:
                            retries_used = 0
                        offset = probed_offset
                        _report(offset)
                        continue
                    if is_final_chunk:
                        raise YouTubeUploadUncertainError(
                            "Upload session expired after the final chunk was sent; outcome uncertain.",
                            session_uri=session_uri,
                            bytes_uploaded=offset,
                        ) from cause
                    raise YouTubeAPIError(
                        "Resumable upload session expired before the final chunk was sent.",
                        status_code=410,
                        reason="sessionExpired",
                    ) from cause
        finally:
            if should_close:
                client.close()

        raise YouTubeUploadUncertainError(
            "Upload stream ended before receiving YouTube completion response.",
            session_uri=session_uri,
            bytes_uploaded=offset,
        )

    def get_video(self, *, access_token: str, video_id: str) -> dict[str, Any]:
        """Fetch uploaded video details from YouTube Data API v3 videos.list."""
        client, should_close = self._client()
        try:
            resp = client.get(
                f"{YOUTUBE_API_BASE}/videos",
                params={"part": "snippet,status,processingDetails", "id": video_id},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error verifying video '{video_id}': {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code != 200:
            msg, reason, is_quota = _parse_api_error(resp)
            raise YouTubeAPIError(
                f"Failed to fetch YouTube video '{video_id}' (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                reason=reason,
                is_retryable=_is_retryable(resp.status_code, reason),
                is_quota_exceeded=is_quota,
            )

        items = resp.json().get("items") or []
        if not items:
            raise YouTubeAPIError(
                f"YouTube video '{video_id}' was not found on the authenticated channel.",
                status_code=404,
                reason="videoNotFound",
            )
        return dict(items[0])

    def update_video_status(
        self,
        *,
        access_token: str,
        video_id: str,
        status_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Update privacyStatus or publishAt via videos.update(part='status')."""
        client, should_close = self._client()
        try:
            resp = client.put(
                f"{YOUTUBE_API_BASE}/videos",
                params={"part": "status"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                json={"id": video_id, "status": status_payload},
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error updating video '{video_id}': {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code != 200:
            msg, reason, is_quota = _parse_api_error(resp)
            raise YouTubeAPIError(
                f"YouTube rejected status update for '{video_id}' (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                reason=reason,
                is_retryable=_is_retryable(resp.status_code, reason),
                is_quota_exceeded=is_quota,
            )
        return dict(resp.json())

    def set_thumbnail(
        self,
        *,
        access_token: str,
        video_id: str,
        thumbnail_path: Path,
        mime_type: str,
    ) -> dict[str, Any]:
        """Upload custom thumbnail bytes via thumbnails.set."""
        client, should_close = self._client()
        data = thumbnail_path.read_bytes()
        try:
            resp = client.post(
                f"{YOUTUBE_UPLOAD_BASE}/thumbnails/set",
                params={"videoId": video_id},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": mime_type,
                },
                content=data,
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error setting thumbnail for '{video_id}': {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code != 200:
            msg, reason, is_quota = _parse_api_error(resp)
            raise YouTubeAPIError(
                f"YouTube rejected thumbnail for '{video_id}' (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                reason=reason,
                is_retryable=_is_retryable(resp.status_code, reason),
                is_quota_exceeded=is_quota,
            )
        return dict(resp.json())

    def add_to_playlist(
        self,
        *,
        access_token: str,
        playlist_id: str,
        video_id: str,
    ) -> dict[str, Any]:
        """Insert an uploaded video into a YouTube playlist via playlistItems.insert."""
        client, should_close = self._client()
        try:
            resp = client.post(
                f"{YOUTUBE_API_BASE}/playlistItems",
                params={"part": "snippet"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                json={
                    "snippet": {
                        "playlistId": playlist_id,
                        "resourceId": {
                            "kind": "youtube#video",
                            "videoId": video_id,
                        },
                    }
                },
            )
        except httpx.RequestError as exc:
            raise YouTubeAPIError(
                f"Network error adding '{video_id}' to playlist '{playlist_id}': {exc}",
                is_retryable=True,
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code not in (200, 201):
            msg, reason, is_quota = _parse_api_error(resp)
            raise YouTubeAPIError(
                f"Failed to add video '{video_id}' to playlist '{playlist_id}' (HTTP {resp.status_code}): {msg}",
                status_code=resp.status_code,
                reason=reason,
                is_retryable=_is_retryable(resp.status_code, reason),
                is_quota_exceeded=is_quota,
            )
        return dict(resp.json())
