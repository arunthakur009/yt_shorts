"""Mocked YouTube failure-injection, recovery, and secret-handling tests. No network access."""

from __future__ import annotations

import json
import re
import socket
import stat
import threading
from datetime import timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from PIL import Image
from typer.testing import CliRunner

from studio.cli import app
from studio.publishing import PublishingRejectedError, compute_sha256
from studio.registry import ProjectRegistry
from studio.schemas import QualityReport, YouTubeVisibility, utc_now
from studio.youtube import (
    DuplicateUploadPreventedError,
    UploadState,
    VerificationState,
    YouTubeAPIError,
    YouTubeAuthorizationRejectedError,
    YouTubeDataClient,
    YouTubeOAuthError,
    YouTubeOAuthManager,
    YouTubePublishingError,
    YouTubePublishingService,
    YouTubeTokenRevokedError,
    YouTubeUploadUncertainError,
)
from studio.youtube.oauth import _pkce_challenge, redact_secrets
from test_youtube_publishing import (
    FakeYouTubeBackend,
    _prepare_review_project,
    _setup_connected_service,
    _write_client_secret,
)

Handler = Callable[[httpx.Request], httpx.Response]


class Env:
    """A connected service with one review-stage project approved for private upload."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, size: int = 4096) -> None:
        secrets = tmp_path / "user_creds" / "client_secret.json"
        monkeypatch.setenv("STUDIO_YOUTUBE_CLIENT_SECRETS_FILE", str(secrets))
        self.backend = FakeYouTubeBackend()
        self.paths, self.svc, _ = _setup_connected_service(tmp_path, backend=self.backend)
        self.pid, self.pdir, self.video = _prepare_review_project(self.paths, video_bytes=b"Z" * size)
        self.svc.prepare(self.pid)
        self.svc.approve_upload(self.pid, approved_by="tester")

    def use(self, handler: Handler | None = None) -> None:
        """Route API traffic through `handler`, or back to the plain backend."""
        transport = httpx.MockTransport(handler or self.backend.handler)
        self.svc.api_client = YouTubeDataClient(
            http_client=httpx.Client(transport=transport), sleep=lambda _s: None
        )

    def restart(self) -> None:
        """Rebuild the service from disk, as a new process would."""
        self.svc = YouTubePublishingService(
            registry=ProjectRegistry(self.paths.db_path),
            oauth_manager=self.svc.oauth_manager,
            chunk_size=1024,
        )
        self.use()

    @property
    def latest(self):
        return self.svc.get_latest_attempt(self.pid)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Env:
    return Env(tmp_path, monkeypatch)


def _is_chunk(req: httpx.Request, start: int | None = None) -> bool:
    content_range = req.headers.get("Content-Range", "")
    return content_range.startswith("bytes " if start is None else f"bytes {start}-") and "*" not in content_range


def _is_probe(req: httpx.Request) -> bool:
    return req.headers.get("Content-Range", "").startswith("bytes */")


# --- OAuth -----------------------------------------------------------------------------------


def _loopback_connect(tmp_path: Path, on_url: Callable[[str], None], backend: FakeYouTubeBackend):
    oauth = YouTubeOAuthManager(credentials_dir=tmp_path / "creds", http_client=backend.client())
    _write_client_secret(tmp_path / "creds" / "client_secret.json")

    def _callback(url: str) -> None:
        threading.Thread(target=on_url, args=(url,), daemon=True).start()

    return oauth, lambda: oauth.connect(open_browser=False, timeout_seconds=15, prompt_url_callback=_callback)


def test_real_loopback_flow_pkce_and_stray_browser_requests(tmp_path: Path) -> None:
    backend = FakeYouTubeBackend()
    seen: dict[str, str] = {}
    orig = backend.handler

    def _capture(req: httpx.Request) -> httpx.Response:
        if "/token" in str(req.url):
            seen.update({k: v[0] for k, v in parse_qs(req.content.decode()).items()})
        return orig(req)

    backend.handler = _capture  # type: ignore[method-assign]
    idle: list[socket.socket] = []

    def _browser(url: str) -> None:
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        seen["challenge"], seen["method"], seen["redirect"] = (
            q["code_challenge"],
            q["code_challenge_method"],
            q["redirect_uri"],
        )
        port = urlparse(q["redirect_uri"]).port
        idle.append(socket.create_connection(("127.0.0.1", port)))  # speculative preconnect
        assert httpx.get(f"{q['redirect_uri']}favicon.ico").status_code == 404
        httpx.get(q["redirect_uri"], params={"code": "real-code", "state": q["state"]})

    oauth, connect = _loopback_connect(tmp_path, _browser, backend)
    assert connect().connected is True
    idle[0].close()

    assert seen["method"] == "S256"
    assert _pkce_challenge(seen["code_verifier"]) == seen["challenge"]
    assert seen["redirect_uri"] == seen["redirect"]
    assert stat.S_IMODE(oauth.credentials_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(oauth.credentials_dir.stat().st_mode) == 0o700
    assert [p.name for p in oauth.credentials_dir.glob(".credentials-*")] == []


def test_loopback_rejects_forged_state_and_bare_codes(tmp_path: Path) -> None:
    def _forged(url: str) -> None:
        redirect = parse_qs(urlparse(url).query)["redirect_uri"][0]
        httpx.get(redirect, params={"code": "evil", "state": "forged"})

    oauth, connect = _loopback_connect(tmp_path, _forged, FakeYouTubeBackend())
    with pytest.raises(YouTubeAuthorizationRejectedError, match="state_mismatch"):
        connect()
    with pytest.raises(YouTubeAuthorizationRejectedError, match="state"):
        oauth.connect(auth_code_provider=lambda _u, _s: "bare-code")
    assert oauth.load_token() is None


def test_partial_scope_grant_and_web_client_are_rejected(tmp_path: Path) -> None:
    backend = FakeYouTubeBackend()
    orig = backend.handler

    def _partial(req: httpx.Request) -> httpx.Response:
        resp = orig(req)
        if "/token" in str(req.url):
            return httpx.Response(200, json={**resp.json(), "scope": "https://www.googleapis.com/auth/youtube.upload"})
        return resp

    backend.handler = _partial  # type: ignore[method-assign]
    secrets = _write_client_secret(tmp_path / "client_secret.json")
    oauth = YouTubeOAuthManager(credentials_dir=tmp_path / "creds", http_client=backend.client())
    with pytest.raises(YouTubeAuthorizationRejectedError, match="youtube.force-ssl"):
        oauth.connect(client_secrets_path=secrets, auth_code_provider=lambda _u, s: f"http://x/?code=c&state={s}")
    assert oauth.load_token() is None

    secrets.write_text(json.dumps({"web": {"client_id": "x"}}), encoding="utf-8")
    with pytest.raises(YouTubeOAuthError, match="Desktop app"):
        oauth.connect(client_secrets_path=secrets, open_browser=False)


def test_expired_token_refreshes_during_upload_and_revoked_token_blocks_it(env: Env) -> None:
    oauth = env.svc.oauth_manager
    token = oauth.load_token()
    assert token is not None
    oauth.save_token(token.model_copy(update={"expires_at": utc_now() - timedelta(minutes=1)}))

    env.backend.refresh_revoked = True
    with pytest.raises(YouTubeTokenRevokedError):
        env.svc.upload(env.pid)
    assert env.backend.insert_calls == 0
    live = oauth.status(verify_live=True)
    assert live.channel is None and "revoked" in (live.error or "")

    env.backend.refresh_revoked = False
    assert env.svc.upload(env.pid).upload_state == UploadState.COMPLETED
    refreshed = oauth.load_token()
    assert refreshed is not None
    assert refreshed.expires_at > utc_now()
    assert refreshed.refresh_token == token.refresh_token  # Google omits it on refresh


# --- Channel and approval binding -----------------------------------------------------------


def test_wrong_or_ambiguous_channel_blocks_upload(env: Env) -> None:
    env.backend.channel_id = "UC-SOMEONE-ELSE"
    with pytest.raises(PublishingRejectedError, match="UC-TEST-001"):
        env.svc.upload(env.pid)

    orig = env.backend.handler

    def _two_channels(req: httpx.Request) -> httpx.Response:
        if "/channels" in str(req.url):
            return httpx.Response(200, json={"items": [{"id": "UC-A"}, {"id": "UC-B"}]})
        return orig(req)

    env.use(_two_channels)
    with pytest.raises(YouTubeAPIError, match="several YouTube channels"):
        env.svc.upload(env.pid)
    assert env.backend.insert_calls == 0


def test_approval_without_channel_or_for_other_render_does_not_authorize_upload(env: Env) -> None:
    from studio.schemas import ApprovalStage

    env.svc.approval_manager.approve_artifact(
        project_dir=env.pdir, stage=ApprovalStage.FINAL_VIDEO, artifact_rel_path="renders/final_v1.mp4"
    )
    with pytest.raises(PublishingRejectedError, match="bound to channel 'none'"):
        env.svc.upload(env.pid)

    env.svc.approve_upload(env.pid)
    v2 = env.pdir / "renders" / "final_v2.mp4"
    v2.write_bytes(b"different render")
    qa = QualityReport(
        project_id=env.pid,
        video_path="renders/final_v2.mp4",
        video_checksum=compute_sha256(v2),
        checked_at=utc_now(),
        passed=True,
        summary="ok",
    )
    (env.pdir / "quality" / "qa_report.json").write_text(qa.model_dump_json(), encoding="utf-8")
    with pytest.raises(PublishingRejectedError, match="different render"):
        env.svc.upload(env.pid)
    assert env.backend.insert_calls == 0


# --- Resume and duplicate prevention ---------------------------------------------------------


def test_network_failure_then_restart_resumes_same_session(env: Env) -> None:
    orig = env.backend.handler

    def _offline_after_first_chunk(req: httpx.Request) -> httpx.Response:
        if _is_probe(req) or _is_chunk(req, 1024):
            raise httpx.ConnectError("network down", request=req)
        return orig(req)

    env.use(_offline_after_first_chunk)
    with pytest.raises(YouTubeAPIError, match="Network"):
        env.svc.upload(env.pid)

    env.restart()
    assert env.latest.upload_state == UploadState.IN_PROGRESS
    assert env.latest.bytes_uploaded == 1024
    starts: list[str] = []

    def _record(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req):
            starts.append(req.headers["Content-Range"])
        return orig(req)

    env.use(_record)
    done = env.svc.upload(env.pid)
    assert starts[0].startswith("bytes 1024-")
    assert done.upload_state == UploadState.COMPLETED
    assert env.backend.insert_calls == 1 and len(env.backend.videos) == 1


def test_process_kill_mid_upload_keeps_resumable_progress(env: Env) -> None:
    orig = env.backend.handler

    def _killed(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req, 2048):
            raise KeyboardInterrupt
        return orig(req)

    env.use(_killed)
    with pytest.raises(KeyboardInterrupt):
        env.svc.upload(env.pid)
    env.restart()
    assert (env.latest.upload_state, env.latest.bytes_uploaded) == (UploadState.IN_PROGRESS, 2048)
    env.svc.upload(env.pid)
    assert env.backend.insert_calls == 1 and len(env.backend.videos) == 1


@pytest.mark.parametrize("probe_status", [None, 503])
def test_lost_final_response_is_uncertain_then_recovered_without_duplicate(
    env: Env, probe_status: int | None
) -> None:
    orig = env.backend.handler

    def _final_lost(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req, 3072):
            orig(req)  # the server finished; only the answer is lost
            return httpx.Response(503)
        if _is_probe(req):
            if probe_status is None:
                raise httpx.ReadTimeout("probe timeout", request=req)
            return httpx.Response(probe_status)
        return orig(req)

    env.use(_final_lost)
    with pytest.raises(YouTubeUploadUncertainError):
        env.svc.upload(env.pid)
    assert env.latest.upload_state == UploadState.UNCERTAIN

    env.restart()
    recovered = env.svc.upload(env.pid)
    assert recovered.youtube_video_id == "ytvid-001"
    with pytest.raises(DuplicateUploadPreventedError):
        env.svc.upload(env.pid)
    assert env.backend.insert_calls == 1 and len(env.backend.videos) == 1


def test_expired_session_after_possible_completion_stops(env: Env) -> None:
    orig = env.backend.handler

    def _final_lost(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req, 3072) or _is_probe(req):
            raise httpx.ReadTimeout("lost", request=req)
        return orig(req)

    env.use(_final_lost)
    with pytest.raises(YouTubeUploadUncertainError):
        env.svc.upload(env.pid)
    env.backend.upload_sessions.clear()
    env.restart()
    for _ in range(2):  # it stays blocked on every later attempt
        with pytest.raises(DuplicateUploadPreventedError):
            env.svc.upload(env.pid)
        assert env.latest.upload_state == UploadState.UNCERTAIN
    assert env.backend.insert_calls == 1


def test_expired_session_that_provably_never_finished_starts_fresh(env: Env) -> None:
    orig = env.backend.handler

    def _killed(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req, 1024):
            raise KeyboardInterrupt
        return orig(req)

    env.use(_killed)
    with pytest.raises(KeyboardInterrupt):
        env.svc.upload(env.pid)
    env.backend.upload_sessions.clear()
    env.restart()
    assert env.svc.upload(env.pid).upload_state == UploadState.COMPLETED
    states = [a.upload_state for a in env.svc.list_history(env.pid)]
    assert states == [UploadState.FAILED, UploadState.COMPLETED]
    assert len(env.backend.videos) == 1


def test_changed_metadata_cannot_resume_the_old_session(env: Env) -> None:
    orig = env.backend.handler

    def _killed(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req, 1024):
            raise KeyboardInterrupt
        return orig(req)

    env.use(_killed)
    with pytest.raises(KeyboardInterrupt):
        env.svc.upload(env.pid)
    env.restart()
    env.svc.update_metadata(env.pid, title="A different title")
    env.svc.approve_upload(env.pid)
    with pytest.raises(DuplicateUploadPreventedError, match="different metadata"):
        env.svc.upload(env.pid)
    assert env.backend.videos == {}


def test_rate_limit_backoff_and_missing_range_header(env: Env) -> None:
    orig = env.backend.handler
    sleeps: list[float] = []
    calls = {"n": 0}

    def _flaky(req: httpx.Request) -> httpx.Response:
        if _is_chunk(req):
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "7"}, json={"error": {"message": "slow"}})
            if calls["n"] == 2:
                return httpx.Response(308)  # no Range: nothing stored, so byte 0 must be re-sent
        return orig(req)

    env.svc.api_client = YouTubeDataClient(
        http_client=httpx.Client(transport=httpx.MockTransport(_flaky)), sleep=sleeps.append
    )
    received: list[int] = []
    rec = env.svc.upload(env.pid, on_chunk_progress=lambda done, _t: received.append(done))
    assert rec.upload_state == UploadState.COMPLETED
    assert sleeps == [7.0, 2.0]
    assert received[-4:] == [1024, 2048, 3072, 4096]


def test_quota_error_is_not_retried(env: Env) -> None:
    orig = env.backend.handler

    def _quota(req: httpx.Request) -> httpx.Response:
        if "/upload/youtube/v3/videos" in str(req.url):
            return httpx.Response(403, json={"error": {"message": "q", "errors": [{"reason": "quotaExceeded"}]}})
        return orig(req)

    env.use(_quota)
    with pytest.raises(YouTubeAPIError) as info:
        env.svc.upload(env.pid)
    assert info.value.is_quota_exceeded and not info.value.is_retryable


# --- Secrets ---------------------------------------------------------------------------------


def test_session_uri_is_never_exposed(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    orig = env.backend.handler

    def _leaky(req: httpx.Request) -> httpx.Response:
        if _is_probe(req) or _is_chunk(req, 1024):
            raise httpx.ConnectError(f"cannot reach {req.url}?upload_id=SECRET", request=req)
        return orig(req)

    env.use(_leaky)
    with pytest.raises(YouTubeAPIError) as info:
        env.svc.upload(env.pid)
    rec = env.latest
    assert rec.session_uri and "upload-session" in rec.session_uri  # still resumable
    cli = CliRunner().invoke(
        app, ["youtube", "history", env.pid, "--json", "--base-dir", str(env.paths.base_dir)]
    )
    assert json.loads(cli.output)["attempts"][0]["bytes_uploaded"] == 1024
    exposed = "\n".join(
        [
            str(info.value),
            repr(rec),
            rec.model_dump_json(),
            rec.error_message or "",
            cli.output,
            (env.pdir / "publishing" / "history.json").read_text(encoding="utf-8"),
        ]
    )
    assert not re.search(r"upload-session|SECRET|upload_id=", exposed)
    assert stat.S_IMODE(env.paths.db_path.stat().st_mode) == 0o600

    env.restart()
    env.svc.upload(env.pid)
    assert env.latest.session_uri is None


def test_redaction_patterns() -> None:
    text = (
        "PUT https://www.googleapis.com/upload/youtube/v3/videos?upload_id=AAA failed; "
        "Bearer ya29.BBB; refresh_token=1//0CCC-dd&client_secret=GOCSPX-DDD; "
        'http://127.0.0.1:1/?code=4/EEE&state=s; {"access_token": "FFF"} (HTTP 403)'
    )
    clean = redact_secrets(text)
    assert not re.search(r"AAA|BBB|CCC|DDD|EEE|FFF", clean)
    assert "(HTTP 403)" in clean


# --- Verification and thumbnails --------------------------------------------------------------


def test_verification_reports_wrong_privacy_and_channel(env: Env) -> None:
    rec = env.svc.upload(env.pid)
    remote = env.backend.videos[rec.youtube_video_id]
    remote["status"]["privacyStatus"] = "public"
    remote["snippet"]["channelId"] = "UC-OTHER"
    res = env.svc.verify(env.pid)
    assert res.verified is False and res.verification_state == VerificationState.MISMATCH
    assert "Privacy mismatch" in " ".join(res.mismatches) and "Channel mismatch" in " ".join(res.mismatches)


def test_insert_response_with_wrong_privacy_is_flagged_immediately(env: Env) -> None:
    orig = env.backend.handler

    def _public(req: httpx.Request) -> httpx.Response:
        resp = orig(req)
        if _is_chunk(req, 3072):
            return httpx.Response(200, json={**resp.json(), "status": {"privacyStatus": "public"}})
        return resp

    env.use(_public)
    rec = env.svc.upload(env.pid)
    assert rec.privacy_status == YouTubeVisibility.PRIVATE
    assert "PRIVACY MISMATCH" in (rec.error_message or "")


@pytest.mark.parametrize(
    ("processing", "upload_status", "expected"),
    [
        ("processing", "uploaded", VerificationState.PROCESSING),
        (None, "uploaded", VerificationState.PENDING),
        ("failed", "uploaded", VerificationState.FAILED),
        ("terminated", "uploaded", VerificationState.FAILED),
        ("succeeded", "rejected", VerificationState.FAILED),
        ("succeeded", "processed", VerificationState.VERIFIED),
    ],
)
def test_processing_states_are_distinct_and_never_reopen_upload(
    env: Env, processing: str | None, upload_status: str, expected: VerificationState
) -> None:
    rec = env.svc.upload(env.pid)
    remote = env.backend.videos[rec.youtube_video_id]
    remote["processingDetails"] = {"processingStatus": processing} if processing else {}
    remote["status"]["uploadStatus"] = upload_status
    res = env.svc.verify(env.pid)
    assert res.verification_state == expected
    assert res.verified is (expected == VerificationState.VERIFIED)
    with pytest.raises(DuplicateUploadPreventedError):
        env.svc.upload(env.pid)
    assert env.backend.insert_calls == 1


def test_thumbnail_missing_waits_for_processing_and_survives_verify(env: Env) -> None:
    env.svc.upload(env.pid)
    with pytest.raises(YouTubePublishingError, match="without a selected thumbnail"):
        env.svc.apply_thumbnail(env.pid)

    pid, pdir, _ = _prepare_review_project(env.paths, video_bytes=b"T" * 2048)
    Image.new("RGB", (1080, 1920), "navy").save(pdir / "assets" / "t.png")
    env.svc.prepare(pid, thumbnail_path="assets/t.png")
    env.svc.approve_upload(pid)
    rec = env.svc.upload(pid)
    remote = env.backend.videos[rec.youtube_video_id]
    remote["processingDetails"]["processingStatus"] = "processing"
    with pytest.raises(YouTubePublishingError, match="wait for 'succeeded'"):
        env.svc.apply_thumbnail(pid)

    remote["processingDetails"]["processingStatus"] = "succeeded"
    assert env.svc.apply_thumbnail(pid).thumbnail_applied is True
    env.svc.verify(pid)
    history = json.loads((pdir / "publishing" / "history.json").read_text(encoding="utf-8"))
    assert history["attempts"][-1]["thumbnail_applied"] is True


def test_upload_cli_shows_full_summary_and_required_notice(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STUDIO_YOUTUBE_CREDENTIALS_DIR", str(env.svc.oauth_manager.credentials_dir))
    out = CliRunner().invoke(
        app, ["youtube", "upload", env.pid, "--base-dir", str(env.paths.base_dir)], input="n\n"
    )
    assert out.exit_code == 2  # declined
    text = out.output
    for expected in (compute_sha256(env.video), "UC-TEST-001", "PRIVATE", "Description:", "Tags:"):
        assert expected in text
    assert "you certify that the content you are uploading complies" in text
    assert env.backend.insert_calls == 0
