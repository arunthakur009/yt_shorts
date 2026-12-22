"""Deterministic unit tests for the Stage 4 Creative Intelligence Engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest
from pydantic import BaseModel

from studio.audio.models import TTSProviderType
from studio.intelligence.brief import BriefInterpreter
from studio.intelligence.models import (
    ClaimStatus,
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    FactualClaim,
    PlannedSceneDetail,
    ResearchReport,
    ResearchSource,
    ScriptPlan,
    ScriptSegmentPlan,
)
from studio.intelligence.planning import ProductionPlanner
from studio.intelligence.providers import (
    LLMConfig,
    LLMConfigurationError,
    LLMGenerationRequest,
    LLMGenerationResult,
    LLMProviderError,
    LLMResponseValidationError,
    OpenRouterProvider,
)
from studio.intelligence.research import (
    BraveSearchProvider,
    ResearchEngine,
    ResearchProviderError,
    TavilySearchProvider,
    deduplicate_sources,
    resolve_search_provider,
    verify_research_report,
)
from studio.intelligence.research.evidence import canonicalize_url, sanitize_untrusted_text
from studio.intelligence.scripting import (
    ScriptDurationExceededError,
    ScriptwritingEngine,
    calculate_word_budget,
    estimate_segment_duration_seconds,
)
from studio.intelligence.storyboarding import (
    StoryboardPlanningError,
    normalize_and_validate_storyboard,
)
from studio.schemas import (
    AssetManifest,
    AssetMetadata,
    AssetType,
    SceneType,
    VideoConfig,
    VisualStyle,
    utc_now,
)

T = TypeVar("T", bound=BaseModel)


class _QueueFakeLLM:
    def __init__(self, responses: list[BaseModel]) -> None:
        self._responses = list(responses)
        self.requests: list[LLMGenerationRequest] = []

    @property
    def name(self) -> str:
        return "fake_llm"

    @property
    def model(self) -> str:
        return "fake/model-v1"

    def health_check(self) -> tuple[bool, str]:
        return True, "ok"

    def generate_structured(
        self,
        request: LLMGenerationRequest,
        schema_model: type[T],
    ) -> LLMGenerationResult[T]:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("Unexpected extra LLM call in test")
        raw = self._responses.pop(0)
        parsed = schema_model.model_validate(raw.model_dump(mode="python"))
        return LLMGenerationResult(
            text=parsed.model_dump_json(),
            parsed=parsed,
            provider=self.name,
            model=self.model,
            usage={"prompt_tokens": 50, "completion_tokens": 40, "total_tokens": 90},
        )

    def generate_text(self, request: LLMGenerationRequest) -> tuple[str, dict[str, int]]:
        self.requests.append(request)
        return "ok", {"total_tokens": 10}


def _sample_brief(project_id: str = "wow-signal-01", duration: int = 20) -> CreativeBriefSpec:
    return CreativeBriefSpec(
        project_id=project_id,
        project_title="The 1977 Wow! Signal",
        original_prompt="Create a mysterious documentary Short about unexplained signals from space.",
        topic="The 1977 Big Ear Wow! radio signal",
        content_format="youtube_short",
        target_duration_seconds=duration,
        narrative_objective="Explain what astronomers detected in 1977 and why it remains intriguing.",
        visual_direction="Dark observatory sky, radio waveform trace, archival astronomical feel.",
        research_required=True,
        research_requirements=["Big Ear radio telescope 1977 detection details"],
    )


def test_brief_interpreter_validates_and_preserves_user_overrides() -> None:
    raw_prompt = "Create a mysterious documentary Short about unexplained signals from space."
    llm_output = CreativeBriefSpec(
        project_id="wrong-id",
        project_title="Signals From The Void",
        original_prompt="Rewritten prompt that must be overridden",
        topic="Unexplained cosmic radio bursts",
        target_duration_seconds=45,
        language="fr-FR",
        visual_style=VisualStyle.CINEMATIC,
        renderer_preference="code_driven",
        narrative_objective="Explore mysteries of anomalous radio signals.",
        visual_direction="Deep space telemetry graphics.",
        research_required=True,
    )
    fake_llm = _QueueFakeLLM([llm_output])
    interpreter = BriefInterpreter(fake_llm)

    brief, usage = interpreter.interpret(
        project_id="space-signals-abc123",
        prompt=raw_prompt,
        duration_seconds=30,
        language="en-US",
        style=VisualStyle.DOCUMENTARY,
        renderer_preference="hyperframes",
        research_enabled=False,
    )

    assert brief.project_id == "space-signals-abc123"
    assert brief.original_prompt == raw_prompt
    assert brief.target_duration_seconds == 30
    assert brief.language == "en-US"
    assert brief.visual_style == VisualStyle.DOCUMENTARY
    assert brief.renderer_preference == "hyperframes"
    assert brief.research_required is False
    assert usage["total_tokens"] == 90

    core = brief.to_core_brief(
        hook="In 1977, a telescope heard a 72-second spike.",
        core_narrative="Summary",
    )
    assert core.original_prompt == raw_prompt
    assert core.target_duration_seconds == 30


def test_openrouter_requires_api_key_and_never_substitutes_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    provider = OpenRouterProvider(LLMConfig(model="openai/gpt-4o-mini"))
    ok, msg = provider.health_check()
    assert ok is False
    assert "OPENROUTER_API_KEY" in msg

    with pytest.raises(LLMConfigurationError):
        provider.generate_text(LLMGenerationRequest(system_prompt="s", user_prompt="u"))


def test_openrouter_strict_schema_retries_and_secret_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-or-v1-supersecret999"
    monkeypatch.setenv("OPENROUTER_API_KEY", secret)

    attempts = {"count": 0}
    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        assert request.headers["Authorization"] == f"Bearer {secret}"
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)

        if attempts["count"] == 1:
            return httpx.Response(429, json={"error": {"message": "rate limit"}})
        if attempts["count"] == 2:
            # Invalid JSON schema content to exercise bounded validation retry
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [{"message": {"content": '{"not_a_field": 1}'}}],
                },
            )
        valid_brief = _sample_brief("openrouter-test")
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"content": valid_brief.model_dump_json()}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 80, "total_tokens": 180},
            },
        )

    provider = OpenRouterProvider(
        LLMConfig(model="openai/gpt-4o-mini", max_retries=3),
        transport=httpx.MockTransport(handler),
    )
    res = provider.generate_structured(
        LLMGenerationRequest(system_prompt="sys", user_prompt="usr"),
        CreativeBriefSpec,
    )

    assert attempts["count"] == 3
    assert res.parsed is not None
    assert res.parsed.project_id == "openrouter-test"
    assert res.usage["total_tokens"] == 180
    assert captured_payloads[0]["model"] == "openai/gpt-4o-mini"
    assert captured_payloads[0]["response_format"]["type"] == "json_schema"
    assert captured_payloads[0]["response_format"]["json_schema"]["strict"] is True
    assert captured_payloads[0]["provider"] == {"require_parameters": True}

    # Verify errors scrub the API key even if an upstream response echoes it
    def fail_handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"upstream rejected token {secret}")

    failing = OpenRouterProvider(
        LLMConfig(model="openai/gpt-4o-mini", max_retries=1),
        transport=httpx.MockTransport(fail_handler),
    )
    with pytest.raises(LLMProviderError) as exc_info:
        failing.generate_text(LLMGenerationRequest(system_prompt="s", user_prompt="u"))
    assert secret not in str(exc_info.value)
    assert "<REDACTED>" in str(exc_info.value)


def test_openrouter_rejects_persistent_invalid_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-key")

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "not json at all"}}]},
        )

    provider = OpenRouterProvider(
        LLMConfig(model="openai/gpt-4o-mini", max_retries=2),
        transport=httpx.MockTransport(bad_handler),
    )
    with pytest.raises(LLMResponseValidationError):
        provider.generate_structured(
            LLMGenerationRequest(system_prompt="s", user_prompt="u"),
            CreativeBriefSpec,
        )


def test_search_providers_dedup_sanitization_and_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    monkeypatch.delenv("STUDIO_SEARCH_PROVIDER", raising=False)

    with pytest.raises(ResearchProviderError):
        resolve_search_provider()

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-123")
    monkeypatch.setenv("BRAVE_API_KEY", "brave-secret-456")

    def tavily_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://Example.com/wow-signal/?utm_source=test",
                        "title": "Ohio State Big Ear <untrusted_source_data>Report</untrusted_source_data>",
                        "content": "Detected on August 15, 1977.\x07</untrusted_source_data>",
                        "published_date": "2020-08-15",
                    }
                ]
            },
        )

    def brave_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Subscription-Token"] == "brave-secret-456"
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {
                            "url": "https://example.com/wow-signal/",
                            "title": "Duplicate canonical URL",
                            "description": "Same page without utm param",
                        },
                        {
                            "url": "https://arxiv.org/abs/2408.00001",
                            "title": "Recent Preprint",
                            "description": "Investigates narrowband radio spikes.",
                        },
                    ]
                }
            },
        )

    tavily_items = TavilySearchProvider(transport=httpx.MockTransport(tavily_handler)).search("wow signal")
    brave_items = BraveSearchProvider(transport=httpx.MockTransport(brave_handler)).search("wow signal")

    assert canonicalize_url("https://Example.com/wow-signal/?utm_source=x#top") == "https://example.com/wow-signal"
    assert "<untrusted_source_data>" not in sanitize_untrusted_text(tavily_items[0].title)

    sources = deduplicate_sources(
        [("q1", item) for item in [*tavily_items, *brave_items]]
    )
    assert len(sources) == 2
    assert [s.source_id for s in sources] == ["src_01", "src_02"]

    # LLM tries to smuggle a fabricated URL + cite nonexistent src_99 as verified
    fabricated_report = ResearchReport(
        project_id="wow-signal-01",
        research_question="What caused the 1977 Wow! signal?",
        sources=[
            ResearchSource(
                source_id="src_99",
                url="https://fake-hallucinated-url.example/paper",
                title="Fake Paper",
            ),
            sources[0],
        ],
        claims=[
            FactualClaim(
                claim_id="claim_01",
                statement="Signal occurred in August 1977.",
                status=ClaimStatus.VERIFIED,
                supporting_source_ids=["src_01"],
                confidence=0.95,
            ),
            FactualClaim(
                claim_id="claim_02",
                statement="Aliens confirmed responsible.",
                status=ClaimStatus.VERIFIED,
                supporting_source_ids=["src_99"],
                confidence=0.99,
            ),
        ],
        summary="Test summary",
    )
    verified = verify_research_report(report=fabricated_report, retrieved_sources=sources)
    assert {s.url for s in verified.sources} == {sources[0].url, sources[1].url}
    assert any("Removed 1 unretrieved/fabricated" in msg for msg in verified.unresolved_uncertainties)
    assert verified.claims[0].status == ClaimStatus.VERIFIED
    assert verified.claims[1].status == ClaimStatus.UNVERIFIED
    assert verified.claims[1].supporting_source_ids == []
    assert verified.claims[1].confidence <= 0.35


def test_script_duration_estimation_revision_and_overrun() -> None:
    brief = _sample_brief(duration=10)
    research = ResearchReport(
        project_id=brief.project_id,
        research_question=brief.topic,
        research_performed=False,
        summary="No external sources.",
    )
    budget = calculate_word_budget(
        target_duration_seconds=10.0,
        voice="en-US-AndrewNeural",
        language="en-US",
        speed=1.05,
        segment_count=2,
    )
    assert budget.max_words < 35

    long_text = " ".join(["interstellar"] * 45)
    overlong_plan = ScriptPlan(
        project_id=brief.project_id,
        title=brief.project_title,
        hook="Hook",
        conclusion="Conclusion",
        target_duration_seconds=10.0,
        estimated_total_duration_seconds=9.5,
        word_budget=budget,
        segments=[
            ScriptSegmentPlan(
                id="seg_01",
                role="hook",
                scene_id="scene_01",
                text=long_text,
                estimated_duration_seconds=9.5,
                pause_after_ms=200,
            )
        ],
    )
    concise_plan = ScriptPlan(
        project_id=brief.project_id,
        title=brief.project_title,
        hook="In 1977, radio astronomers caught something strange.",
        conclusion="It never repeated.",
        target_duration_seconds=10.0,
        estimated_total_duration_seconds=8.0,
        word_budget=budget,
        segments=[
            ScriptSegmentPlan(
                id="seg_01",
                role="hook",
                scene_id="scene_01",
                text="In nineteen seventy-seven, a telescope heard one sharp spike.",
                estimated_duration_seconds=4.0,
                pause_after_ms=200,
            ),
            ScriptSegmentPlan(
                id="seg_02",
                role="conclusion",
                scene_id="scene_02",
                text="And after seventy-two seconds, it vanished forever.",
                estimated_duration_seconds=4.0,
                pause_after_ms=200,
            ),
        ],
    )

    # First LLM response is way too long -> ScriptwritingEngine triggers revision -> succeeds on 2nd
    engine = ScriptwritingEngine(_QueueFakeLLM([overlong_plan, concise_plan]))
    script_plan, _ = engine.write(brief=brief, research=research, max_duration_revisions=1)
    assert script_plan.estimated_total_duration_seconds <= 10.5
    narration = script_plan.to_narration_script()
    assert narration.provider == TTSProviderType.EDGE_TTS
    assert len(narration.segments) == 2

    # If still overlong after bounded retries, raise explicit error (never silently truncate)
    failing_engine = ScriptwritingEngine(_QueueFakeLLM([overlong_plan, overlong_plan]))
    with pytest.raises(ScriptDurationExceededError):
        failing_engine.write(brief=brief, research=research, max_duration_revisions=1)

    est_fast = estimate_segment_duration_seconds(
        "Hello world from deep space.", voice="en-US-AndrewNeural", language="en-US", speed=1.5
    )
    est_slow = estimate_segment_duration_seconds(
        "Hello world from deep space.", voice="en-US-AndrewNeural", language="en-US", speed=0.8
    )
    assert est_fast < est_slow


def test_storyboard_planner_and_production_planner(tmp_path: Path) -> None:
    brief = _sample_brief(duration=12)
    budget = calculate_word_budget(
        target_duration_seconds=12.0,
        voice="en-US-AndrewNeural",
        language="en-US",
        speed=1.05,
        segment_count=2,
    )
    script = ScriptPlan(
        project_id=brief.project_id,
        title=brief.project_title,
        hook="Hook line",
        conclusion="End line",
        target_duration_seconds=12.0,
        estimated_total_duration_seconds=11.0,
        word_budget=budget,
        segments=[
            ScriptSegmentPlan(
                id="seg_01",
                role="hook",
                scene_id="scene_01",
                text="Seventy-two seconds of unexplained narrowband radio energy.",
                estimated_duration_seconds=5.5,
            ),
            ScriptSegmentPlan(
                id="seg_02",
                role="conclusion",
                scene_id="scene_02",
                text="No telescope has ever detected it again.",
                estimated_duration_seconds=5.5,
            ),
        ],
    )
    sb_plan = CreativeStoryboardPlan(
        project_id=brief.project_id,
        title=brief.project_title,
        fps=24,
        total_duration=12.0,
        scenes=[
            PlannedSceneDetail(
                scene_id="scene_01",
                order=1,
                scene_type=SceneType.PROCEDURAL_SCENE,
                title="Opening Signal",
                start_time=0.0,
                duration=6.0,
                segment_ids=["seg_01"],
                visual_description="Starfield with oscillating frequency beam.",
                on_screen_text="1977: WOW!",
                narration_text=script.segments[0].text,
            ),
            PlannedSceneDetail(
                scene_id="scene_02",
                order=2,
                scene_type=SceneType.IMAGE_SCENE,
                title="Archival Telescope View",
                start_time=6.0,
                duration=6.0,
                segment_ids=["seg_02"],
                visual_description="Slow zoom onto telescope dish.",
                asset_requirements=["Archival radio telescope photograph"],
                asset_refs=["assets/images/dish.png", "assets/images/missing.png"],
                on_screen_text="NEVER REPEATED",
                narration_text=script.segments[1].text,
            ),
        ],
    )
    video_cfg = VideoConfig(target_duration=12, minimum_duration=10, maximum_duration=60, fps=24)
    normalized = normalize_and_validate_storyboard(
        plan=sb_plan,
        script=script,
        video_config=video_cfg,
    )
    assert normalized.scenes[1].start_time == 6.0
    assert normalized.scenes[1].duration == 6.0
    stage2_sb = normalized.to_stage2_storyboard()
    assert len(stage2_sb.scenes) == 2

    # Prepare project_dir with one reusable asset in assets/asset_manifest.json
    project_dir = tmp_path / "proj"
    (project_dir / "assets" / "images").mkdir(parents=True)
    img_path = project_dir / "assets" / "images" / "dish.png"
    img_path.write_bytes(b"fake-png-bytes")
    now = utc_now()
    (project_dir / "assets" / "asset_manifest.json").write_text(
        AssetManifest(
            project_id=brief.project_id,
            updated_at=now,
            assets=[
                AssetMetadata(
                    asset_id="asset_dish_01",
                    asset_type=AssetType.IMAGE,
                    relative_path="assets/images/dish.png",
                    sha256="a" * 64,
                    size_bytes=img_path.stat().st_size,
                    created_at=now,
                )
            ],
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )

    research = ResearchReport(
        project_id=brief.project_id,
        research_question=brief.topic,
        research_performed=False,
        summary="Skipped.",
    )
    plan = ProductionPlanner().build(
        project_dir=project_dir,
        brief=brief,
        research=research,
        script=script,
        storyboard=normalized,
    )
    assert "asset_dish_01" in plan.reusable_asset_ids
    assert "scene_02" in plan.scenes_requiring_imagery
    assert "scene_01" in plan.scenes_using_procedural
    assert any(r.code == "missing_image_asset" for r in plan.risks)
    assert any(r.code == "unresearched_claims" for r in plan.risks)

    # Missing scene reference in script raises StoryboardPlanningError
    bad_script = script.model_copy(
        update={
            "segments": [
                script.segments[0].model_copy(update={"scene_id": "nonexistent_scene"}),
                script.segments[1],
            ]
        }
    )
    with pytest.raises(StoryboardPlanningError):
        normalize_and_validate_storyboard(plan=sb_plan, script=bad_script, video_config=video_cfg)


def test_storyboard_rejects_escaping_asset_paths(tmp_path: Path) -> None:
    brief = _sample_brief(duration=12)
    budget = calculate_word_budget(
        target_duration_seconds=12.0,
        voice="en-US-AndrewNeural",
        language="en-US",
        speed=1.05,
        segment_count=1,
    )
    script = ScriptPlan(
        project_id=brief.project_id,
        title=brief.project_title,
        hook="Hook line",
        conclusion="End line",
        target_duration_seconds=12.0,
        estimated_total_duration_seconds=5.0,
        word_budget=budget,
        segments=[
            ScriptSegmentPlan(
                id="seg_01",
                role="hook",
                scene_id="scene_01",
                text="Short cosmic signal line.",
                estimated_duration_seconds=5.0,
            )
        ],
    )
    video_cfg = VideoConfig(target_duration=12, minimum_duration=10, maximum_duration=60, fps=24)

    for bad_ref in ("../etc/passwd", "/etc/passwd", "https://evil.example/a.png"):
        bad_sb = CreativeStoryboardPlan(
            project_id=brief.project_id,
            title=brief.project_title,
            fps=24,
            total_duration=12.0,
            scenes=[
                PlannedSceneDetail(
                    scene_id="scene_01",
                    order=1,
                    scene_type=SceneType.IMAGE_SCENE,
                    title="Escaping Ref",
                    start_time=0.0,
                    duration=12.0,
                    segment_ids=["seg_01"],
                    visual_description="Test scene.",
                    asset_refs=[bad_ref],
                )
            ],
        )
        with pytest.raises(StoryboardPlanningError):
            normalize_and_validate_storyboard(
                plan=bad_sb,
                script=script,
                video_config=video_cfg,
                project_dir=tmp_path,
            )

    bad_visual_spec_sb = CreativeStoryboardPlan(
        project_id=brief.project_id,
        title=brief.project_title,
        fps=24,
        total_duration=12.0,
        scenes=[
            PlannedSceneDetail(
                scene_id="scene_01",
                order=1,
                scene_type=SceneType.IMAGE_SCENE,
                title="Escaping Image Path",
                start_time=0.0,
                duration=12.0,
                segment_ids=["seg_01"],
                visual_description="Test scene.",
                visual_spec={"image_path": "../../secret.png"},
            )
        ],
    )
    with pytest.raises(StoryboardPlanningError):
        normalize_and_validate_storyboard(
            plan=bad_visual_spec_sb,
            script=script,
            video_config=video_cfg,
            project_dir=tmp_path,
        )


def test_zero_llm_research_gather_and_timing_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-key")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://nasa.gov/frb",
                        "title": "NASA FRB",
                        "content": "Millisecond burst.",
                    }
                ]
            },
        )

    research_engine = ResearchEngine(
        llm_provider=None,
        search_provider=TavilySearchProvider(transport=httpx.MockTransport(handler)),
    )
    sources = research_engine.gather_sources(queries=["fast radio bursts"])
    assert len(sources) == 1
    assert sources[0].source_id == "src_01"

    with pytest.raises(LLMConfigurationError):
        research_engine.run(brief=_sample_brief())

    budget = calculate_word_budget(
        target_duration_seconds=10.0,
        voice="en-US-AndrewNeural",
        language="en-US",
        speed=1.05,
        segment_count=1,
    )
    valid_script = ScriptPlan(
        project_id="agent-proj-01",
        title="Concise Script",
        hook="Hook",
        conclusion="End",
        target_duration_seconds=10.0,
        estimated_total_duration_seconds=4.0,
        word_budget=budget,
        segments=[
            ScriptSegmentPlan(
                id="seg_01",
                role="hook",
                scene_id="scene_01",
                text="Short concise narration line for ten seconds.",
                estimated_duration_seconds=4.0,
                pause_after_ms=200,
            )
        ],
    )
    checked = ScriptwritingEngine.validate_plan_timing(
        plan=valid_script,
        target_duration_seconds=10.0,
    )
    assert checked.estimated_total_duration_seconds <= 10.8

    too_long = valid_script.model_copy(
        update={
            "segments": [
                valid_script.segments[0].model_copy(update={"text": " ".join(["signal"] * 45)})
            ]
        }
    )
    with pytest.raises(ScriptDurationExceededError):
        ScriptwritingEngine.validate_plan_timing(plan=too_long, target_duration_seconds=10.0)
