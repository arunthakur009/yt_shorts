"""Comprehensive mocked tests for YouTube integration and controlled publishing."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import yaml
from PIL import Image
from pydantic import ValidationError
from typer.testing import CliRunner

from studio.cli import app
from studio.config import (
    PROJECT_CONFIG_FILENAME,
    PUBLISHING_METADATA_FILENAME,
    QUALITY_REPORT_FILENAME,
    StudioPaths,
)
from studio.publishing import PublishingRejectedError, compute_sha256
from studio.registry import ProjectRegistry
from studio.schemas import (
    LifecycleStage,
    ProjectConfig,
    QualityReport,
    SceneSpec,
    Storyboard,
    YouTubeMetadata,
    YouTubeVisibility,
    utc_now,
)
from studio.youtube import (
    DuplicateUploadPreventedError,
    UploadState,
    VerificationState,
    YouTubeAPIError,
    YouTubeAuthorizationRejectedError,
    YouTubeCredentialsMissingError,
    YouTubeDataClient,
    YouTubeOAuthManager,
    YouTubePublishingError,
    YouTubePublishingService,
    YouTubeTokenRevokedError,
    YouTubeUploadUncertainError,
    validate_thumbnail_file,
)


def _write_client_secret(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "test-client-id.apps.googleusercontent.com",
                    "client_secret": "super-secret-value-999",
                    "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["http://127.0.0.1"],
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _prepare_review_project(
    paths: StudioPaths,
    *,
    qa_passed: bool = True,
    video_bytes: bytes = b"A" * 2048,
) -> tuple[str, Path, Path]:
    from studio.project import ProjectEngine

    engine = ProjectEngine(paths=paths)
    rec, _, _ = engine.create_project("Mystery of the Antikythera Mechanism")
    pdir = rec.project_dir

    # Advance cleanly to review stage with valid evidence
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RESEARCH)
    (pdir / "research" / "notes.md").write_text("# Evidence\n- Fact 1\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.SCRIPT)
    (pdir / "script" / "script.md").write_text("Hook -> Mystery -> Reveal\n", encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.STORYBOARD)
    sb = Storyboard(
        project_id=rec.id,
        fps=24,
        total_duration=25.0,
        scenes=[SceneSpec(scene_id="s1", order=1, title="Hook", start_time=0.0, duration=25.0)],
    )
    (pdir / "storyboard" / "storyboard.json").write_text(sb.model_dump_json(indent=2), encoding="utf-8")
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.ASSETS)
    (pdir / "production" / "plan.txt").write_text("plan\n", encoding="utf-8")

    def _set_prod(**kw: object) -> None:
        cfg_p = pdir / PROJECT_CONFIG_FILENAME
        c = ProjectConfig.model_validate(yaml.safe_load(cfg_p.read_text(encoding="utf-8")))
        for k, v in kw.items():
            setattr(c.production, k, v)
        cfg_p.write_text(yaml.safe_dump(c.model_dump(mode="json"), sort_keys=False), encoding="utf-8")

    _set_prod(assets_generated=True)
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.PRODUCTION)

    from studio.audio import AUDIO_MANIFEST_FILENAME, AudioProjectManifest

    (pdir / AUDIO_MANIFEST_FILENAME).write_text(
        AudioProjectManifest(
            project_id=rec.id,
            updated_at=utc_now(),
            audio_mode="video_only",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.AUDIO_GENERATION)

    video_path = pdir / "renders" / "final_v1.mp4"
    video_path.write_bytes(video_bytes)
    _set_prod(render_completed=True)
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.RENDERING)
    engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.QUALITY_CHECK)

    qa = QualityReport(
        project_id=rec.id,
        video_path="renders/final_v1.mp4",
        video_checksum=compute_sha256(video_path),
        checked_at=utc_now(),
        passed=qa_passed,
        summary="QA passed" if qa_passed else "QA failed",
    )
    (pdir / QUALITY_REPORT_FILENAME).write_text(qa.model_dump_json(indent=2), encoding="utf-8")
    _set_prod(qa_passed=qa_passed)
    if qa_passed:
        engine.lifecycle.transition(project_id=rec.id, target_stage=LifecycleStage.REVIEW)

    return rec.id, pdir, video_path


class FakeYouTubeBackend:
    """Deterministic in-memory mock transport for OAuth2 + YouTube Data API v3."""

    def __init__(self) -> None:
        self.channel_id = "UC-TEST-001"
        self.channel_title = "Beyond the Unknown Test Channel"
        self.videos: dict[str, dict] = {}
        self.upload_sessions: dict[str, dict] = {}
        self.insert_calls = 0
        self.playlist_inserts: list[tuple[str, str]] = []
        self.fail_next_chunk_with_timeout = False
        self.fail_next_chunk_status: int | None = None
        self.fail_probe_with_timeout = False
        self.thumbnail_error_status: int | None = None
        self.schedule_error_status: int | None = None
        self.refresh_revoked = False
        self.refresh_calls = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)

        # OAuth token endpoint
        if url.startswith("https://oauth2.googleapis.com/token"):
            body = request.content.decode("utf-8")
            if "grant_type=refresh_token" in body:
                self.refresh_calls += 1
                if self.refresh_revoked:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(
                    200,
                    json={
                        "access_token": f"access-refreshed-{self.refresh_calls}",
                        "expires_in": 3600,
                        "token_type": "Bearer",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "access-initial-token",
                    "refresh_token": "refresh-secret-token",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.force-ssl",
                },
            )

        if url.startswith("https://oauth2.googleapis.com/revoke"):
            return httpx.Response(200, json={"ok": True})

        # Channels.list
        if url.startswith("https://www.googleapis.com/youtube/v3/channels"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": self.channel_id,
                            "snippet": {
                                "title": self.channel_title,
                                "customUrl": "@btu_test",
                            },
                        }
                    ]
                },
            )

        # Initiate resumable upload
        if url.startswith("https://youtube.googleapis.com/upload/youtube/v3/videos"):
            self.insert_calls += 1
            payload = json.loads(request.content.decode("utf-8"))
            total_len = int(request.headers.get("X-Upload-Content-Length", "0"))
            session_id = f"sess-{self.insert_calls}"
            session_uri = f"https://youtube.googleapis.com/upload-session/{session_id}"
            self.upload_sessions[session_uri] = {
                "meta": payload,
                "total": total_len,
                "received": 0,
                "video_id": None,
            }
            return httpx.Response(200, headers={"Location": session_uri})

        # Resumable upload PUT or status probe
        if url.startswith("https://youtube.googleapis.com/upload-session/"):
            sess = self.upload_sessions.get(url)
            if sess is None:
                return httpx.Response(404, json={"error": {"message": "Session expired"}})

            cr = request.headers.get("Content-Range", "")
            if cr.startswith("bytes */"):
                if self.fail_probe_with_timeout:
                    raise httpx.ReadTimeout("Simulated probe timeout", request=request)
                if sess["video_id"] is not None:
                    return httpx.Response(200, json=self.videos[sess["video_id"]])
                if sess["received"] > 0:
                    return httpx.Response(308, headers={"Range": f"bytes=0-{sess['received'] - 1}"})
                return httpx.Response(308)

            if self.fail_next_chunk_with_timeout:
                self.fail_next_chunk_with_timeout = False
                raise httpx.ReadTimeout("Simulated socket drop", request=request)
            if self.fail_next_chunk_status is not None:
                code = self.fail_next_chunk_status
                self.fail_next_chunk_status = None
                return httpx.Response(code, json={"error": {"message": "Backend transient error"}})

            # Parse "bytes start-end/total"
            span = cr.split()[1].split("/")[0]
            _, end_s = span.split("-")
            end_byte = int(end_s)
            sess["received"] = end_byte + 1
            if sess["received"] < sess["total"]:
                return httpx.Response(308, headers={"Range": f"bytes=0-{end_byte}"})

            vid = f"ytvid-{len(self.videos) + 1:03d}"
            meta = sess["meta"]
            self.videos[vid] = {
                "id": vid,
                "snippet": {**meta["snippet"], "channelId": self.channel_id},
                "status": {**meta["status"], "uploadStatus": "processed"},
                "processingDetails": {"processingStatus": "succeeded"},
            }
            sess["video_id"] = vid
            return httpx.Response(200, json=self.videos[vid])

        # Thumbnails.set
        if url.startswith("https://youtube.googleapis.com/upload/youtube/v3/thumbnails/set"):
            if self.thumbnail_error_status is not None:
                return httpx.Response(
                    self.thumbnail_error_status,
                    json={"error": {"message": "Custom thumbnails require verified account", "errors": [{"reason": "forbidden"}]}},
                )
            return httpx.Response(200, json={"items": [{"default": {"url": "https://i.ytimg.com/thumb.jpg"}}]})

        # PlaylistItems.insert
        if url.startswith("https://www.googleapis.com/youtube/v3/playlistItems"):
            body = json.loads(request.content.decode("utf-8"))
            pl_id = body["snippet"]["playlistId"]
            vid = body["snippet"]["resourceId"]["videoId"]
            self.playlist_inserts.append((pl_id, vid))
            return httpx.Response(200, json={"id": "pli-1", "snippet": body["snippet"]})

        # Videos.list / Videos.update
        if url.startswith("https://www.googleapis.com/youtube/v3/videos"):
            if request.method == "GET":
                vid = request.url.params.get("id", "")
                if vid not in self.videos:
                    return httpx.Response(200, json={"items": []})
                return httpx.Response(200, json={"items": [self.videos[vid]]})
            if request.method == "PUT":
                body = json.loads(request.content.decode("utf-8"))
                vid = body["id"]
                new_status = body["status"]
                if "publishAt" in new_status and self.schedule_error_status is not None:
                    return httpx.Response(
                        self.schedule_error_status,
                        json={"error": {"message": "Scheduling not permitted", "errors": [{"reason": "forbidden"}]}},
                    )
                self.videos[vid]["status"] = new_status
                return httpx.Response(200, json=self.videos[vid])

        return httpx.Response(404, json={"error": {"message": f"Unhandled URL: {url}"}})

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))


def test_oauth_connect_refresh_disconnect_and_failure_modes(tmp_path: Path) -> None:
    backend = FakeYouTubeBackend()
    creds_dir = tmp_path / "user_creds"
    oauth = YouTubeOAuthManager(credentials_dir=creds_dir, http_client=backend.client())

    # 1. Missing client secrets -> clear actionable error
    with pytest.raises(YouTubeCredentialsMissingError, match="STUDIO_YOUTUBE_CLIENT_SECRETS_FILE"):
        oauth.connect(open_browser=False)

    secrets_path = _write_client_secret(tmp_path / "client_secret.json")

    # 2. Rejected consent & state mismatch
    with pytest.raises(YouTubeAuthorizationRejectedError, match="access_denied"):
        oauth.connect(
            client_secrets_path=secrets_path,
            auth_code_provider=lambda _url, st: f"http://127.0.0.1:0/?error=access_denied&state={st}",
        )
    with pytest.raises(YouTubeAuthorizationRejectedError, match="state mismatch"):
        oauth.connect(
            client_secrets_path=secrets_path,
            auth_code_provider=lambda _url, _st: "http://127.0.0.1:0/?code=abc&state=wrong-state",
        )

    # 3. Clean loopback/PKCE connect stores file cleanly outside project dirs
    status = oauth.connect(
        client_secrets_path=secrets_path,
        auth_code_provider=lambda _url, st: f"http://127.0.0.1:0/?code=auth-code-123&state={st}",
    )
    assert status.connected is True
    assert status.channel is not None
    assert status.channel.channel_id == "UC-TEST-001"
    assert creds_dir.joinpath("credentials.json").is_file()

    # 4. Expired token auto-refreshes cleanly
    tok = oauth.load_token()
    assert tok is not None
    oauth.save_token(tok.model_copy(update={"expires_at": utc_now() - timedelta(minutes=5)}))
    new_access, new_rec = oauth.get_valid_access_token(client_secrets_path=secrets_path)
    assert new_access == "access-refreshed-1"
    assert new_rec.expires_at > utc_now()

    # 5. Revoked refresh token surfaces YouTubeTokenRevokedError cleanly
    backend.refresh_revoked = True
    oauth.save_token(new_rec.model_copy(update={"expires_at": utc_now() - timedelta(minutes=5)}))
    with pytest.raises(YouTubeTokenRevokedError, match="revoked"):
        oauth.get_valid_access_token(client_secrets_path=secrets_path)

    # 6. Disconnect removes stored token file cleanly
    disc = oauth.disconnect(revoke_remote=True)
    assert disc["removed_local_credentials"] is True
    assert not creds_dir.joinpath("credentials.json").exists()


def test_youtube_metadata_and_thumbnail_validation(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        YouTubeMetadata(title="   ", description="ok")
    with pytest.raises(ValidationError, match="<"):
        YouTubeMetadata(title="Bad <Title>", description="ok")
    with pytest.raises(ValidationError, match="5,000-byte"):
        YouTubeMetadata(title="Valid", description="é" * 3000)
    with pytest.raises(ValidationError, match="500-character"):
        YouTubeMetadata(title="Valid", description="ok", tags=[f"tag{i:03d}abcdef" for i in range(45)])
    with pytest.raises(ValidationError, match="timezone"):
        YouTubeMetadata(title="Valid", description="ok", publish_at=datetime(2027, 1, 1, 12, 0))

    # Defaults strictly private
    meta = YouTubeMetadata(title="Short Title", description="Short Desc")
    assert meta.visibility == YouTubeVisibility.PRIVATE

    # Thumbnail checks: escape, wrong format, too small, valid 1080x1920 PNG
    pdir = tmp_path / "proj"
    pdir.mkdir()
    outside = tmp_path / "outside.png"
    Image.new("RGB", (1080, 1920), "navy").save(outside, format="PNG")
    assert not validate_thumbnail_file(project_dir=pdir, thumbnail_rel_path="../outside.png").valid

    tiny = pdir / "assets" / "tiny.png"
    tiny.parent.mkdir()
    Image.new("RGB", (100, 100), "red").save(tiny, format="PNG")
    assert not validate_thumbnail_file(project_dir=pdir, thumbnail_rel_path="assets/tiny.png").valid

    valid_thumb = pdir / "assets" / "thumb.png"
    Image.new("RGB", (1080, 1920), "gold").save(valid_thumb, format="PNG")
    t_res = validate_thumbnail_file(project_dir=pdir, thumbnail_rel_path="assets/thumb.png")
    assert t_res.valid is True
    assert t_res.mime_type == "image/png"
    assert (t_res.width, t_res.height) == (1080, 1920)


def _setup_connected_service(
    tmp_path: Path,
    *,
    backend: FakeYouTubeBackend,
    chunk_size: int = 1024,
) -> tuple[StudioPaths, YouTubePublishingService, Path]:
    paths = StudioPaths.resolve(
        base_dir=tmp_path / "studio",
        templates_dir=StudioPaths.resolve().templates_dir,
    )
    secrets_path = _write_client_secret(tmp_path / "user_creds" / "client_secret.json")
    oauth = YouTubeOAuthManager(
        credentials_dir=tmp_path / "user_creds",
        http_client=backend.client(),
    )
    oauth.connect(
        client_secrets_path=secrets_path,
        auth_code_provider=lambda _url, st: f"http://127.0.0.1:0/?code=ok&state={st}",
    )
    svc = YouTubePublishingService(
        registry=ProjectRegistry(paths.db_path),
        oauth_manager=oauth,
        api_client=YouTubeDataClient(http_client=backend.client(), sleep=lambda _s: None),
        chunk_size=chunk_size,
    )
    return paths, svc, secrets_path


def test_resumable_upload_gates_thumbnail_playlist_verify_and_history_persistence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STUDIO_YOUTUBE_CLIENT_SECRETS_FILE", str(tmp_path / "user_creds" / "client_secret.json"))
    backend = FakeYouTubeBackend()
    paths, svc, _ = _setup_connected_service(tmp_path, backend=backend, chunk_size=1024)
    pid, pdir, video_path = _prepare_review_project(paths, qa_passed=True, video_bytes=b"V" * 2560)

    # Thumbnail asset
    thumb = pdir / "assets" / "poster.png"
    Image.new("RGB", (1080, 1920), "navy").save(thumb, format="PNG")

    # 1. Refuses upload without approvals
    svc.prepare(pid, thumbnail_path="assets/poster.png", playlist_id="PL-123")
    with pytest.raises(PublishingRejectedError, match="final_video"):
        svc.upload(pid)

    # 2. Invalid render path (outside project and preview render) rejected
    preview = pdir / "renders" / "preview_v1.mp4"
    preview.write_bytes(b"prev")
    with pytest.raises(YouTubePublishingError, match="inside project directory"):
        svc._resolve_inside_project(pdir, "../outside.mp4")
    preview_qa = QualityReport(
        project_id=pid,
        video_path="renders/preview_v1.mp4",
        video_checksum=compute_sha256(preview),
        checked_at=utc_now(),
        passed=True,
        summary="preview",
    )
    orig_qa = (pdir / QUALITY_REPORT_FILENAME).read_text(encoding="utf-8")
    (pdir / QUALITY_REPORT_FILENAME).write_text(preview_qa.model_dump_json(indent=2), encoding="utf-8")
    with pytest.raises(YouTubePublishingError, match="Preview render"):
        svc.resolve_render_artifact(pdir)
    (pdir / QUALITY_REPORT_FILENAME).write_text(orig_qa, encoding="utf-8")

    # 3. Approve upload cleanly, then mutate metadata -> stale approval blocks upload
    svc.approve_upload(pid, approved_by="arun")
    svc.update_metadata(pid, title="Updated Antikythera Mystery")
    with pytest.raises(PublishingRejectedError, match="metadata"):
        svc.upload(pid)

    # 4. Re-approve and attempt direct public upload -> blocked without separate PUBLIC_RELEASE approval
    svc.approve_upload(pid, approved_by="arun")
    with pytest.raises(PublishingRejectedError, match="public_release"):
        svc.upload(pid, privacy=YouTubeVisibility.PUBLIC)

    # 5. Upload defers the thumbnail until processing succeeds; API rejection is then non-fatal
    record = svc.upload(pid, privacy=YouTubeVisibility.PRIVATE)
    assert record.upload_state == UploadState.COMPLETED
    assert record.privacy_status == YouTubeVisibility.PRIVATE
    assert record.youtube_video_id == "ytvid-001"
    assert record.thumbnail_applied is None
    assert "Deferred" in (record.thumbnail_note or "")
    backend.thumbnail_error_status = 403
    record = svc.apply_thumbnail(pid)
    assert record.upload_state == UploadState.COMPLETED
    assert record.thumbnail_applied is False
    assert "Non-fatal thumbnail rejection" in (record.thumbnail_note or "")
    assert backend.playlist_inserts == [("PL-123", "ytvid-001")]

    # 6. Verify matches intended metadata -> UploadState.VERIFIED
    ver = svc.verify(pid)
    assert ver.verified is True
    assert ver.upload_state == UploadState.VERIFIED
    assert ver.actual_privacy_status == YouTubeVisibility.PRIVATE

    # 7. Fresh registry instance preserves complete publishing history across restarts
    restarted_svc = YouTubePublishingService(
        registry=ProjectRegistry(paths.db_path),
        oauth_manager=svc.oauth_manager,
        api_client=svc.api_client,
    )
    hist = restarted_svc.list_history(pid)
    assert len(hist) == 1
    assert hist[0].youtube_video_id == "ytvid-001"
    assert hist[0].verification_state == VerificationState.VERIFIED

    # 8. QA failure refuses approval & upload cleanly (both at quality_check and review)
    pid_bad, pdir_bad, _ = _prepare_review_project(paths, qa_passed=False)
    with pytest.raises(PublishingRejectedError, match="quality_check|QA report"):
        svc.approve_upload(pid_bad, approved_by="arun")
    # Even if a review-stage project later gets a failing QA report, upload refuses it
    qa_bad_obj = QualityReport(
        project_id=pid,
        video_path="renders/final_v1.mp4",
        video_checksum=compute_sha256(video_path),
        checked_at=utc_now(),
        passed=False,
        summary="Audio clipping detected",
    )
    (pdir / QUALITY_REPORT_FILENAME).write_text(qa_bad_obj.model_dump_json(indent=2), encoding="utf-8")
    with pytest.raises(PublishingRejectedError, match="QA"):
        svc.upload(pid, force_new=True)
    assert pdir_bad.is_dir()


def test_interrupted_upload_retry_uncertain_recovery_and_duplicate_prevention(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STUDIO_YOUTUBE_CLIENT_SECRETS_FILE", str(tmp_path / "user_creds" / "client_secret.json"))
    backend = FakeYouTubeBackend()
    paths, svc, _ = _setup_connected_service(tmp_path, backend=backend, chunk_size=1024)

    # Scenario A: Transient 503 during chunk 0 triggers probe & transparent retry
    pid1, _, _ = _prepare_review_project(paths, qa_passed=True, video_bytes=b"Y" * 2048)
    svc.prepare(pid1)
    svc.approve_upload(pid1, approved_by="arun")
    backend.fail_next_chunk_status = 503
    rec1 = svc.upload(pid1)
    assert rec1.upload_state == UploadState.COMPLETED
    assert rec1.retry_count == 1
    assert rec1.youtube_video_id == "ytvid-001"

    # Scenario B: Final chunk drops response after server receives bytes + probe times out -> UNCERTAIN
    pid2, _, _ = _prepare_review_project(paths, qa_passed=True, video_bytes=b"X" * 2048)
    svc.prepare(pid2)
    svc.approve_upload(pid2, approved_by="arun")
    backend.fail_probe_with_timeout = True

    orig_handler = backend.handler
    chunk_puts = {"count": 0}

    def _drop_final_chunk(req: httpx.Request) -> httpx.Response:
        if "/upload-session/" in str(req.url) and not req.headers.get("Content-Range", "").startswith("bytes */"):
            chunk_puts["count"] += 1
            if chunk_puts["count"] == 2:
                # Server actually received & finalized video, but client lost HTTP response!
                orig_handler(req)
                raise httpx.ReadTimeout("Lost response after final chunk", request=req)
        return orig_handler(req)

    svc.api_client = YouTubeDataClient(
        http_client=httpx.Client(transport=httpx.MockTransport(_drop_final_chunk)),
        sleep=lambda _s: None,
    )
    with pytest.raises(YouTubeUploadUncertainError):
        svc.upload(pid2)

    hist_uncertain = svc.list_history(pid2)
    assert hist_uncertain[-1].upload_state == UploadState.UNCERTAIN
    inserts_before_resume = backend.insert_calls

    # Blind retry without --resume is blocked to prevent duplicate uploads
    with pytest.raises(DuplicateUploadPreventedError):
        svc.upload(pid2, resume=False)

    # Resuming recovers completion from server probe WITHOUT a new videos.insert!
    backend.fail_probe_with_timeout = False
    svc.api_client = YouTubeDataClient(http_client=backend.client())
    recovered = svc.upload(pid2, resume=True)
    assert backend.insert_calls == inserts_before_resume
    assert recovered.upload_state == UploadState.COMPLETED
    assert recovered.youtube_video_id == "ytvid-002"

    # Subsequent duplicate upload of same checksum without force_new is blocked
    with pytest.raises(DuplicateUploadPreventedError):
        svc.upload(pid2)


def test_public_release_and_scheduling_require_separate_approvals_and_preserve_privacy_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STUDIO_YOUTUBE_CLIENT_SECRETS_FILE", str(tmp_path / "user_creds" / "client_secret.json"))
    backend = FakeYouTubeBackend()
    paths, svc, _ = _setup_connected_service(tmp_path, backend=backend)
    pid, pdir, _ = _prepare_review_project(paths, qa_passed=True)

    svc.prepare(pid)
    svc.approve_upload(pid, approved_by="arun")
    svc.upload(pid, privacy=YouTubeVisibility.PRIVATE)

    # 1. Public release refused without separate PUBLIC_RELEASE approval
    with pytest.raises(PublishingRejectedError, match="public_release"):
        svc.publish_visibility(pid, visibility=YouTubeVisibility.PUBLIC)

    # 2. Scheduling refused without separate SCHEDULED_PUBLICATION approval & naive tz rejected
    with pytest.raises(PublishingRejectedError, match="timezone"):
        svc.approve_schedule(pid, publish_at=datetime(2028, 1, 1, 12, 0))

    future_ts = (utc_now() + timedelta(days=2)).replace(microsecond=0)
    with pytest.raises(PublishingRejectedError, match="scheduled_publication"):
        svc.schedule_publication(pid, publish_at=future_ts)

    # 3. Scheduling API failure keeps privacy_status == PRIVATE cleanly
    svc.approve_schedule(pid, publish_at=future_ts, approved_by="arun")
    backend.schedule_error_status = 403
    with pytest.raises(YouTubeAPIError, match="Scheduling not permitted"):
        svc.schedule_publication(pid, publish_at=future_ts)
    latest_after_fail = svc.get_latest_attempt(pid)
    assert latest_after_fail is not None
    assert latest_after_fail.privacy_status == YouTubeVisibility.PRIVATE
    assert "Scheduling failed" in (latest_after_fail.error_message or "")

    # 4. Scheduling succeeds once API allows -> verified SCHEDULED
    backend.schedule_error_status = None
    sched_rec = svc.schedule_publication(pid, publish_at=future_ts)
    assert sched_rec.upload_state == UploadState.SCHEDULED
    assert sched_rec.privacy_status == YouTubeVisibility.PRIVATE
    assert sched_rec.verification_state == VerificationState.VERIFIED

    # 5. Editing metadata invalidates SCHEDULED_PUBLICATION & PUBLIC_RELEASE cascade cleanly
    svc.approve_publication(pid, visibility=YouTubeVisibility.PUBLIC, approved_by="arun")
    svc.update_metadata(pid, title="Edited Post Approval")
    assert Path(pdir / PUBLISHING_METADATA_FILENAME).is_file()
    with pytest.raises(PublishingRejectedError, match="public_release"):
        svc.publish_visibility(pid, visibility=YouTubeVisibility.PUBLIC)

    # 6. Verification mismatch detection
    backend.videos[sched_rec.youtube_video_id]["snippet"]["title"] = "Tampered Remote Title"
    ver_mismatch = svc.verify(pid)
    assert ver_mismatch.verified is False
    assert ver_mismatch.verification_state == VerificationState.MISMATCH


def test_database_migration_v2_and_rollback_safety(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "studio.db"
    registry = ProjectRegistry(db_path)

    # Simulate a v1 database schema with existing project row
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        conn.execute(
            """
            CREATE TABLE projects (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, project_dir TEXT NOT NULL UNIQUE,
                format TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                lifecycle_status TEXT NOT NULL, failed_stage TEXT, config_version TEXT NOT NULL,
                manifest_path TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE lifecycle_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, timestamp TEXT NOT NULL,
                from_stage TEXT, to_stage TEXT NOT NULL, event_type TEXT NOT NULL, notes TEXT,
                error_message TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO schema_migrations VALUES (1, 'initial_projects_and_lifecycle', '2026-01-01T00:00:00+00:00')"
        )
        conn.execute(
            "INSERT INTO projects VALUES ('legacy-01', 'Legacy', '/tmp/legacy-01', 'youtube_short', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', 'review', NULL, '1.0', '/tmp/legacy-01/project_manifest.json')"
        )

    assert registry.get_schema_version() == 2
    assert registry.get_project("legacy-01").title == "Legacy"

    # Simulate failing migration v3 -> must roll back atomically without partial DDL or migration row
    with patch(
        "studio.registry.MIGRATIONS",
        (
            *__import__("studio.registry", fromlist=["MIGRATIONS"]).MIGRATIONS,
            (
                3,
                "broken_migration",
                (
                    "CREATE TABLE temp_partial_table (x TEXT)",
                    "THIS IS INVALID SQL TO TRIGGER ROLLBACK",
                ),
            ),
        ),
    ):
        with pytest.raises(sqlite3.OperationalError):
            registry.initialize()

    with sqlite3.connect(db_path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "temp_partial_table" not in tables
        ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        assert ver == 2


def test_cli_youtube_json_outputs_confirmation_and_exit_codes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base_dir = tmp_path / "ws"
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(StudioPaths.resolve().templates_dir))
    paths = StudioPaths.resolve(base_dir=base_dir)
    pid, _, _ = _prepare_review_project(paths, qa_passed=True)
    runner = CliRunner()

    creds_dir = tmp_path / "user_creds"
    monkeypatch.setenv("STUDIO_YOUTUBE_CREDENTIALS_DIR", str(creds_dir))
    secrets_path = _write_client_secret(creds_dir / "client_secret.json")

    # 1. Offline status --json reports disconnected cleanly (no secrets leaked)
    res_status = runner.invoke(app, ["youtube", "status", "--json"])
    assert res_status.exit_code == 0, res_status.output
    st_json = json.loads(res_status.output)
    assert st_json["connected"] is False
    assert "super-secret-value-999" not in res_status.output

    # 2. Missing project -> exit code 5
    res_missing = runner.invoke(
        app, ["youtube", "prepare", "missing-proj", "--base-dir", str(base_dir), "--json"]
    )
    assert res_missing.exit_code == 5

    # 3. Prepare --json creates default private metadata cleanly
    res_prep = runner.invoke(
        app, ["youtube", "prepare", pid, "--base-dir", str(base_dir), "--json"]
    )
    assert res_prep.exit_code == 0, res_prep.output
    prep_json = json.loads(res_prep.output)
    assert prep_json["metadata"]["visibility"] == "private"
    assert prep_json["qa_passed"] is True

    # 4. Sensitive approve without --yes in --json mode exits 2 cleanly
    res_no_yes = runner.invoke(
        app, ["youtube", "approve", pid, "--base-dir", str(base_dir), "--json"]
    )
    assert res_no_yes.exit_code == 2

    # 5. Approve with --yes succeeds, then upload without connected account exits 3 cleanly
    res_apr = runner.invoke(
        app, ["youtube", "approve", pid, "--base-dir", str(base_dir), "--yes", "--json"]
    )
    assert res_apr.exit_code == 0, res_apr.output

    res_unauth = runner.invoke(
        app, ["youtube", "upload", pid, "--base-dir", str(base_dir), "--yes", "--json"]
    )
    assert res_unauth.exit_code == 3

    # 6. History --json empty list exits 0
    res_hist = runner.invoke(
        app, ["youtube", "history", pid, "--base-dir", str(base_dir), "--json"]
    )
    assert res_hist.exit_code == 0, res_hist.output
    assert json.loads(res_hist.output)["attempts"] == []
    assert secrets_path.is_file()
