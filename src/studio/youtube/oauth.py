"""Secure local Google OAuth 2.0 loopback PKCE flow for YouTube Data API v3."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import secrets
import tempfile
import threading
import webbrowser
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from studio.config import resolve_youtube_credentials_dir
from studio.schemas import utc_now
from studio.youtube.models import (
    DEFAULT_YOUTUBE_SCOPES,
    OAuthClientConfig,
    OAuthTokenRecord,
    YouTubeAccountStatus,
    YouTubeChannelInfo,
)

YOUTUBE_TOKEN_FILENAME = "credentials.json"
DEFAULT_CLIENT_SECRETS_FILENAME = "client_secret.json"


class YouTubeOAuthError(Exception):
    """Raised when YouTube OAuth setup, authorization, or refresh fails."""


class YouTubeCredentialsMissingError(YouTubeOAuthError):
    """Raised when client secrets or stored OAuth tokens are absent."""


class YouTubeAuthorizationRejectedError(YouTubeOAuthError):
    """Raised when the user rejects OAuth consent or returns invalid state."""


class YouTubeTokenRevokedError(YouTubeOAuthError):
    """Raised when the stored refresh token is expired or revoked."""


def redact_secrets(text: str, *, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub OAuth tokens, client secrets, auth codes, and upload session URIs from messages/logs."""
    # A resumable session URI authorizes writes on its own, so drop the whole URL.
    scrubbed = re.sub(
        r"https?://[^\s\"'<>]*(?:upload_id=|/upload)[^\s\"'<>]*",
        "[REDACTED UPLOAD URL]",
        text,
        flags=re.IGNORECASE,
    )
    scrubbed = re.sub(
        r"(Bearer\s+)[A-Za-z0-9._\-+/=]+",
        r"\1[REDACTED]",
        scrubbed,
        flags=re.IGNORECASE,
    )
    scrubbed = re.sub(
        r"((?:\b(?:upload_id|access_token|refresh_token|client_secret|code_verifier)|[?&](?:code|token))=)"
        r"[^&\s\"'<>]+",
        r"\1[REDACTED]",
        scrubbed,
        flags=re.IGNORECASE,
    )
    # Google token formats: access (ya29.), refresh (1//), client secret (GOCSPX-)
    scrubbed = re.sub(r"(?:ya29\.|\b1//|GOCSPX-)[A-Za-z0-9._\-]+", "[REDACTED]", scrubbed)
    scrubbed = re.sub(
        r'("(?:access_token|refresh_token|client_secret|code)"\s*:\s*")[^"]+(")',
        r"\1[REDACTED]\2",
        scrubbed,
        flags=re.IGNORECASE,
    )
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            scrubbed = scrubbed.replace(secret, "[REDACTED]")
    return scrubbed


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def resolve_client_secrets_path(
    explicit_path: Path | None = None,
    *,
    credentials_dir: Path | None = None,
) -> Path | None:
    """Find OAuth client secrets file without inspecting project directories."""
    candidates: list[Path] = []
    if explicit_path is not None:
        candidates.append(explicit_path.expanduser().resolve())
    env_path = os.environ.get("STUDIO_YOUTUBE_CLIENT_SECRETS_FILE")
    if env_path:
        candidates.append(Path(env_path).expanduser().resolve())
    creds_dir = (credentials_dir or resolve_youtube_credentials_dir()).resolve()
    candidates.append(creds_dir / DEFAULT_CLIENT_SECRETS_FILENAME)

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_client_secrets(
    explicit_path: Path | None = None,
    *,
    credentials_dir: Path | None = None,
) -> tuple[OAuthClientConfig, Path]:
    """Load Google Cloud Desktop/Installed OAuth client secrets safely."""
    path = resolve_client_secrets_path(explicit_path, credentials_dir=credentials_dir)
    if path is None:
        creds_dir = (credentials_dir or resolve_youtube_credentials_dir()).resolve()
        raise YouTubeCredentialsMissingError(
            "YouTube OAuth client secrets file not found. Set STUDIO_YOUTUBE_CLIENT_SECRETS_FILE "
            f"or place your Google Cloud Desktop OAuth JSON at {creds_dir / DEFAULT_CLIENT_SECRETS_FILENAME}."
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise YouTubeOAuthError(f"Failed to read client secrets JSON at {path}: {exc}") from exc

    if isinstance(raw, dict) and "web" in raw and "installed" not in raw:
        raise YouTubeOAuthError(
            f"OAuth client at {path} is a 'Web application' client. The local loopback flow needs a "
            "'Desktop app' OAuth client; create one in Google Cloud Console."
        )
    block = raw.get("installed") or raw
    if not isinstance(block, dict) or not block.get("client_id"):
        raise YouTubeOAuthError(
            f"Invalid Google OAuth client secrets JSON at {path}: expected 'installed' client_id."
        )
    return (
        OAuthClientConfig(
            client_id=str(block["client_id"]),
            client_secret=str(block.get("client_secret") or ""),
            auth_uri=str(block.get("auth_uri") or "https://accounts.google.com/o/oauth2/v2/auth"),
            token_uri=str(block.get("token_uri") or "https://oauth2.googleapis.com/token"),
            revoke_uri=str(block.get("revoke_uri") or "https://oauth2.googleapis.com/revoke"),
            redirect_uris=[str(u) for u in (block.get("redirect_uris") or ["http://127.0.0.1"])],
        ),
        path,
    )


class YouTubeOAuthManager:
    """Manages local OAuth 2.0 installed-app authorization, token storage, and refresh."""

    def __init__(
        self,
        *,
        credentials_dir: Path | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.credentials_dir = (credentials_dir or resolve_youtube_credentials_dir()).resolve()
        self.credentials_file = self.credentials_dir / YOUTUBE_TOKEN_FILENAME
        self._http_client = http_client

    def _client(self) -> tuple[httpx.Client, bool]:
        if self._http_client is not None:
            return self._http_client, False
        return httpx.Client(timeout=30.0), True

    def load_token(self) -> OAuthTokenRecord | None:
        if not self.credentials_file.is_file():
            return None
        try:
            payload = json.loads(self.credentials_file.read_text(encoding="utf-8"))
            return OAuthTokenRecord.model_validate(payload)
        except Exception as exc:
            raise YouTubeOAuthError(
                f"Stored YouTube credentials at {self.credentials_file} are unreadable: {exc}"
            ) from exc

    def save_token(self, token: OAuthTokenRecord) -> Path:
        self.credentials_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.credentials_dir, 0o700)
        except OSError:
            pass
        # mkstemp creates the file 0600, so tokens are never briefly readable by others,
        # and the atomic replace keeps the old token if the process dies mid-write.
        fd, tmp_name = tempfile.mkstemp(dir=self.credentials_dir, prefix=".credentials-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token.model_dump_json(indent=2) + "\n")
            os.replace(tmp_name, self.credentials_file)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return self.credentials_file

    def _fetch_channel_with_token(self, access_token: str) -> YouTubeChannelInfo | None:
        client, should_close = self._client()
        try:
            resp = client.get(
                "https://www.googleapis.com/youtube/v3/channels",
                params={"part": "snippet", "mine": "true"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if resp.status_code != 200:
                return None
            items = resp.json().get("items") or []
            if len(items) != 1:  # none, or ambiguous: never guess the upload destination
                return None
            first = items[0]
            snippet = first.get("snippet") or {}
            return YouTubeChannelInfo(
                channel_id=str(first["id"]),
                title=str(snippet.get("title") or first["id"]),
                custom_url=snippet.get("customUrl"),
            )
        except Exception:
            return None
        finally:
            if should_close:
                client.close()

    def connect(
        self,
        *,
        client_secrets_path: Path | None = None,
        scopes: tuple[str, ...] = DEFAULT_YOUTUBE_SCOPES,
        open_browser: bool = True,
        timeout_seconds: int = 180,
        auth_code_provider: Callable[[str, str], str] | None = None,
        prompt_url_callback: Callable[[str], None] | None = None,
    ) -> YouTubeAccountStatus:
        """Execute local loopback OAuth 2.0 PKCE authorization flow and store tokens."""
        client_cfg, secrets_path = load_client_secrets(
            client_secrets_path,
            credentials_dir=self.credentials_dir,
        )
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = _pkce_challenge(verifier)

        if auth_code_provider is not None:
            redirect_uri = "http://127.0.0.1:0"
            auth_url = self._build_auth_url(
                client_cfg=client_cfg,
                redirect_uri=redirect_uri,
                scopes=scopes,
                state=state,
                code_challenge=challenge,
            )
            if prompt_url_callback:
                prompt_url_callback(auth_url)
            raw_code = auth_code_provider(auth_url, state)
            auth_code = self._extract_code_or_raise(raw_code, expected_state=state)
        else:
            auth_code, redirect_uri = self._run_loopback_consent(
                client_cfg=client_cfg,
                scopes=scopes,
                state=state,
                code_challenge=challenge,
                open_browser=open_browser,
                timeout_seconds=timeout_seconds,
                prompt_url_callback=prompt_url_callback,
            )

        token_payload = self._exchange_code_for_tokens(
            client_cfg=client_cfg,
            code=auth_code,
            code_verifier=verifier,
            redirect_uri=redirect_uri,
            requested_scopes=list(scopes),
        )
        # Google's consent screen lets users untick individual scopes.
        missing = sorted(set(scopes) - set(token_payload.scopes))
        if missing:
            raise YouTubeAuthorizationRejectedError(
                "Google did not grant every required permission; reconnect and tick all boxes. "
                f"Missing: {', '.join(missing)}"
            )
        self.save_token(token_payload)
        return self.status(client_secrets_path=secrets_path)

    @staticmethod
    def _build_auth_url(
        *,
        client_cfg: OAuthClientConfig,
        redirect_uri: str,
        scopes: tuple[str, ...],
        state: str,
        code_challenge: str,
    ) -> str:
        params = {
            "client_id": client_cfg.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{client_cfg.auth_uri}?{urlencode(params)}"

    @staticmethod
    def _extract_code_or_raise(callback_url_or_code: str, *, expected_state: str) -> str:
        text = callback_url_or_code.strip()
        if not text:
            raise YouTubeAuthorizationRejectedError("Empty authorization response received.")
        if "://" in text or text.startswith("?"):
            qs = parse_qs(urlparse(text).query)
            if "error" in qs:
                err = qs["error"][0]
                raise YouTubeAuthorizationRejectedError(f"YouTube OAuth authorization denied: {err}")
            returned_state = (qs.get("state") or [None])[0]
            if returned_state != expected_state:
                raise YouTubeAuthorizationRejectedError("OAuth state mismatch; authorization aborted.")
            codes = qs.get("code") or []
            if not codes:
                raise YouTubeAuthorizationRejectedError("Missing authorization code in OAuth callback.")
            return codes[0]
        raise YouTubeAuthorizationRejectedError(
            "OAuth state mismatch; provide the full callback URL so its state can be verified."
        )

    def _run_loopback_consent(
        self,
        *,
        client_cfg: OAuthClientConfig,
        scopes: tuple[str, ...],
        state: str,
        code_challenge: str,
        open_browser: bool,
        timeout_seconds: int,
        prompt_url_callback: Callable[[str], None] | None,
    ) -> tuple[str, str]:
        result: dict[str, str] = {}
        done_event = threading.Event()

        class _CallbackHandler(BaseHTTPRequestHandler):
            timeout = 10  # drop idle speculative browser connections

            def log_message(self, format: str, *args: object) -> None:
                return None

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != "/" or done_event.is_set():
                    # e.g. /favicon.ico: must not overwrite the real callback's result
                    self.send_error(404)
                    return
                qs = parse_qs(parsed.query)
                if "error" in qs:
                    result["error"] = str(qs["error"][0])
                    msg = f"Authorization rejected ({html.escape(result['error'])}). You may close this tab."
                    self._send_html(400, msg)
                elif (qs.get("state") or [None])[0] != state:
                    result["error"] = "state_mismatch"
                    self._send_html(400, "Invalid OAuth state. Authorization aborted.")
                elif qs.get("code"):
                    result["code"] = str(qs["code"][0])
                    self._send_html(
                        200,
                        "Beyond the Unknown Studio authorized cleanly. You may close this browser window.",
                    )
                else:
                    result["error"] = "missing_code"
                    self._send_html(400, "Missing authorization code.")
                done_event.set()

            def _send_html(self, status_code: int, message: str) -> None:
                body = (
                    "<!doctype html><html><body style='font-family:sans-serif;padding:2rem;'>"
                    f"<h2>{message}</h2></body></html>"
                ).encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        # Threaded so a browser's idle preconnect cannot block the real callback.
        server = ThreadingHTTPServer(("127.0.0.1", 0), _CallbackHandler)
        server.daemon_threads = True
        redirect_uri = f"http://127.0.0.1:{server.server_port}/"
        auth_url = self._build_auth_url(
            client_cfg=client_cfg,
            redirect_uri=redirect_uri,
            scopes=scopes,
            state=state,
            code_challenge=code_challenge,
        )

        serve_thread = threading.Thread(target=server.serve_forever, daemon=True)
        serve_thread.start()
        try:
            if prompt_url_callback:
                prompt_url_callback(auth_url)
            if open_browser:
                webbrowser.open(auth_url)
            if not done_event.wait(timeout=timeout_seconds):
                raise YouTubeAuthorizationRejectedError(
                    f"Timed out after {timeout_seconds}s waiting for local OAuth callback."
                )
        finally:
            server.shutdown()
            server.server_close()

        if "error" in result:
            raise YouTubeAuthorizationRejectedError(
                f"YouTube authorization rejected: {result['error']}"
            )
        code = result.get("code")
        if not code:
            raise YouTubeAuthorizationRejectedError("OAuth callback completed without an authorization code.")
        return code, redirect_uri

    def _exchange_code_for_tokens(
        self,
        *,
        client_cfg: OAuthClientConfig,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        requested_scopes: list[str],
    ) -> OAuthTokenRecord:
        client, should_close = self._client()
        data = {
            "client_id": client_cfg.client_id,
            "code": code,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
        if client_cfg.client_secret:
            data["client_secret"] = client_cfg.client_secret

        try:
            resp = client.post(client_cfg.token_uri, data=data)
        except httpx.RequestError as exc:
            raise YouTubeOAuthError(
                redact_secrets(
                    f"Network error contacting Google OAuth token endpoint: {exc}",
                    extra_secrets=(client_cfg.client_secret, code, code_verifier),
                )
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code != 200:
            raise YouTubeOAuthError(
                redact_secrets(
                    f"OAuth token exchange failed (HTTP {resp.status_code}): {resp.text[:300]}",
                    extra_secrets=(client_cfg.client_secret, code, code_verifier),
                )
            )

        payload = resp.json()
        access_token = payload.get("access_token")
        if not access_token:
            raise YouTubeOAuthError("OAuth token response missing access_token.")

        expires_in = int(payload.get("expires_in", 3600))
        now = utc_now()
        granted_scopes = str(payload.get("scope") or "").split() or requested_scopes
        channel = self._fetch_channel_with_token(str(access_token))

        return OAuthTokenRecord(
            access_token=str(access_token),
            refresh_token=payload.get("refresh_token"),
            token_type=str(payload.get("token_type") or "Bearer"),
            scopes=granted_scopes,
            expires_at=now + timedelta(seconds=expires_in),
            client_id=client_cfg.client_id,
            token_uri=client_cfg.token_uri,
            revoke_uri=client_cfg.revoke_uri,
            channel=channel,
            connected_at=now,
        )

    def refresh_access_token(
        self,
        token: OAuthTokenRecord,
        *,
        client_secrets_path: Path | None = None,
    ) -> OAuthTokenRecord:
        """Refresh an expired OAuth access token using its refresh token."""
        if not token.refresh_token:
            raise YouTubeTokenRevokedError(
                "Stored OAuth token has expired and contains no refresh_token; run 'studio youtube connect'."
            )
        client_cfg, _ = load_client_secrets(
            client_secrets_path,
            credentials_dir=self.credentials_dir,
        )
        client, should_close = self._client()
        data = {
            "client_id": client_cfg.client_id,
            "refresh_token": token.refresh_token,
            "grant_type": "refresh_token",
        }
        if client_cfg.client_secret:
            data["client_secret"] = client_cfg.client_secret

        try:
            resp = client.post(token.token_uri, data=data)
        except httpx.RequestError as exc:
            raise YouTubeOAuthError(
                redact_secrets(
                    f"Network error refreshing YouTube OAuth token: {exc}",
                    extra_secrets=(token.refresh_token, client_cfg.client_secret),
                )
            ) from exc
        finally:
            if should_close:
                client.close()

        if resp.status_code in (400, 401):
            err_body = resp.text[:300]
            if "invalid_grant" in err_body or "revoked" in err_body:
                raise YouTubeTokenRevokedError(
                    "YouTube OAuth refresh token was expired or revoked; reconnect via 'studio youtube connect'."
                )
        if resp.status_code != 200:
            raise YouTubeOAuthError(
                redact_secrets(
                    f"Failed to refresh YouTube OAuth token (HTTP {resp.status_code}): {resp.text[:300]}",
                    extra_secrets=(token.refresh_token, client_cfg.client_secret),
                )
            )

        payload = resp.json()
        new_access = payload.get("access_token")
        if not new_access:
            raise YouTubeOAuthError("OAuth refresh response missing access_token.")
        expires_in = int(payload.get("expires_in", 3600))
        refreshed = token.model_copy(
            update={
                "access_token": str(new_access),
                "refresh_token": payload.get("refresh_token") or token.refresh_token,
                "expires_at": utc_now() + timedelta(seconds=expires_in),
                "channel": self._fetch_channel_with_token(str(new_access)) or token.channel,
            }
        )
        self.save_token(refreshed)
        return refreshed

    def get_valid_access_token(
        self,
        *,
        client_secrets_path: Path | None = None,
    ) -> tuple[str, OAuthTokenRecord]:
        """Return a valid Bearer access token, refreshing if within 60s of expiry."""
        token = self.load_token()
        if token is None:
            raise YouTubeCredentialsMissingError(
                "No YouTube account connected. Run 'studio youtube connect' first."
            )
        if token.expires_at <= utc_now() + timedelta(seconds=60):
            token = self.refresh_access_token(token, client_secrets_path=client_secrets_path)
        return token.access_token, token

    def status(
        self,
        *,
        client_secrets_path: Path | None = None,
        verify_live: bool = False,
    ) -> YouTubeAccountStatus:
        """Return non-sensitive connection status for display and doctor checks."""
        secrets_path = resolve_client_secrets_path(
            client_secrets_path,
            credentials_dir=self.credentials_dir,
        )
        token_error: str | None = None
        token: OAuthTokenRecord | None = None
        try:
            token = self.load_token()
        except YouTubeOAuthError as exc:
            token_error = str(exc)

        if token is None:
            return YouTubeAccountStatus(
                connected=False,
                credentials_dir=str(self.credentials_dir),
                credentials_file=str(self.credentials_file),
                client_secrets_configured=secrets_path is not None,
                client_secrets_path=str(secrets_path) if secrets_path else None,
                error=token_error,
            )

        needs_refresh = token.expires_at <= utc_now() + timedelta(seconds=60)
        channel = token.channel
        if verify_live:
            try:
                access_token, refreshed_token = self.get_valid_access_token(
                    client_secrets_path=client_secrets_path
                )
                token = refreshed_token
                needs_refresh = False
                # Never present the cached channel as if it had just been verified live.
                channel = self._fetch_channel_with_token(access_token)
                if channel is None:
                    token_error = "Live channel lookup did not return exactly one YouTube channel."
            except YouTubeOAuthError as exc:
                channel = None
                token_error = str(exc)

        return YouTubeAccountStatus(
            connected=True,
            credentials_dir=str(self.credentials_dir),
            credentials_file=str(self.credentials_file),
            client_secrets_configured=secrets_path is not None,
            client_secrets_path=str(secrets_path) if secrets_path else None,
            scopes=token.scopes,
            token_expires_at=token.expires_at,
            needs_refresh=needs_refresh,
            channel=channel,
            error=token_error,
        )

    def disconnect(self, *, revoke_remote: bool = True) -> dict[str, object]:
        """Remove locally stored YouTube tokens and optionally revoke them with Google."""
        revoked = False
        existed = self.credentials_file.is_file()
        token: OAuthTokenRecord | None = None
        if existed:
            try:
                token = self.load_token()
            except YouTubeOAuthError:
                token = None

        if revoke_remote and token is not None:
            target_tok = token.refresh_token or token.access_token
            client, should_close = self._client()
            try:
                resp = client.post(token.revoke_uri, params={"token": target_tok})
                revoked = resp.status_code == 200
            except Exception:
                revoked = False
            finally:
                if should_close:
                    client.close()

        if existed:
            self.credentials_file.unlink(missing_ok=True)

        return {
            "disconnected": True,
            "removed_local_credentials": existed,
            "remote_token_revoked": revoked,
            "credentials_file": str(self.credentials_file),
        }
