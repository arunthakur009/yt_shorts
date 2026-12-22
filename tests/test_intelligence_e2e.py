"""End-to-end tests for Stage 4 Creative Intelligence pipeline, CLI, & dependency invalidation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

import httpx
import pytest
from pydantic import BaseModel
from typer.testing import CliRunner

from studio.audio.models import NarrationScript
from studio.cli import app
from studio.config import StudioPaths
from studio.intelligence.models import (
    ClaimStatus,
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    FactualClaim,
    PlannedSceneDetail,
    ResearchReport,
    ScriptPlan,
    ScriptSegmentPlan,
    WordBudget,
)
from studio.intelligence.providers import LLMGenerationRequest, LLMGenerationResult
from studio.intelligence.research import TavilySearchProvider
from studio.project import ProjectEngine
from studio.rendering import TimelineCalculator
from studio.schemas import LifecycleStage, SceneType, Storyboard, VideoConfig, VisualStyle

T = TypeVar("T", bound=BaseModel)


class _DeterministicPipelineLLM:
    """Mock LLM serving valid Stage 4 structured outputs keyed by stage metadata."""

    def __init__(self, target_duration: int = 20) -> None:
        self.target_duration = target_duration
        self.calls: list[str] = []
        self.last_project_id: str = "demo-001"

    @property
    def name(self) -> str:
        return "mock_openrouter"

    @property
    def model(self) -> str:
        return "openai/gpt-4o-mini"

    def health_check(self) -> tuple[bool, str]:
        return True, "mock ok"

    def generate_structured(
        self,
        request: LLMGenerationRequest,
        schema_model: type[T],
    ) -> LLMGenerationResult[T]:
        stage = str(request.metadata.get("stage", ""))
        if "project_id" in request.metadata:
            self.last_project_id = str(request.metadata["project_id"])
        project_id = str(request.metadata.get("project_id", self.last_project_id))
        self.calls.append(stage)

        if stage == "brief":
            payload: dict[str, object] = CreativeBriefSpec(
                project_id=project_id,
                project_title="Unexplained Signals From Space",
                original_prompt=request.user_prompt,
                topic="Fast radio bursts and narrowband cosmic signals",
                target_duration_seconds=self.target_duration,
                visual_style=VisualStyle.DOCUMENTARY,
                renderer_preference="hyperframes",
                narrative_objective="Explain why millisecond radio bursts baffle astronomers.",
                visual_direction="Deep space starfield with animated radio waveform diagrams.",
                research_required=True,
                research_requirements=["Astronomical radio burst origins"],
            ).model_dump(mode="python")
        elif stage == "research_queries":
            payload = {
                "research_question": "What do astronomers know about unexplained radio signals from space?",
                "queries": ["fast radio bursts unexplained space signals astronomy"],
            }
        elif stage == "research_synthesis":
            payload = ResearchReport(
                project_id=project_id,
                research_question="What do astronomers know about unexplained radio signals from space?",
                research_performed=True,
                search_queries=["fast radio bursts unexplained space signals astronomy"],
                sources=[],
                claims=[
                    FactualClaim(
                        claim_id="claim_01",
                        statement="Fast radio bursts last milliseconds and originate billions of light-years away.",
                        status=ClaimStatus.VERIFIED,
                        supporting_source_ids=["src_01"],
                        confidence=0.9,
                    )
                ],
                conflicting_evidence=[],
                unresolved_uncertainties=["Multiple astrophysical progenitor theories remain under study."],
                summary="Millisecond cosmic radio bursts carry enormous energy from distant galaxies.",
            ).model_dump(mode="python")
        elif stage in ("script", "scripting"):
            half = max(4.0, round(self.target_duration / 2.0, 2))
            budget = WordBudget(
                target_duration_seconds=float(self.target_duration),
                total_pause_seconds=0.5,
                available_speech_seconds=float(self.target_duration) - 1.0,
                effective_words_per_second=2.68,
                max_words=45,
                recommended_words=38,
            )
            payload = ScriptPlan(
                project_id=project_id,
                title="Signals From Deep Space",
                hook="Every day, flashes from deep space hit Earth for a millisecond.",
                conclusion="Each burst carries clues from billions of years ago.",
                target_duration_seconds=float(self.target_duration),
                estimated_total_duration_seconds=float(self.target_duration - 2),
                word_budget=budget,
                segments=[
                    ScriptSegmentPlan(
                        id="seg_hook",
                        role="hook",
                        scene_id="scene_01",
                        text="Every day, mysterious radio flashes reach Earth from distant galaxies.",
                        estimated_duration_seconds=half - 0.5,
                        pause_after_ms=200,
                        supporting_claim_ids=["claim_01"],
                    ),
                    ScriptSegmentPlan(
                        id="seg_end",
                        role="conclusion",
                        scene_id="scene_02",
                        text="Astronomers still debate what extreme cosmic engines create them.",
                        estimated_duration_seconds=half - 0.5,
                        pause_after_ms=200,
                        supporting_claim_ids=["claim_01"],
                    ),
                ],
            ).model_dump(mode="python")
        elif stage in ("storyboard", "storyboarding"):
            d1 = round(self.target_duration / 2.0, 2)
            d2 = round(float(self.target_duration) - d1, 2)
            payload = CreativeStoryboardPlan(
                project_id=project_id,
                title="Signals From Deep Space",
                fps=24,
                total_duration=float(self.target_duration),
                renderer_preference="hyperframes",
                scenes=[
                    PlannedSceneDetail(
                        scene_id="scene_01",
                        order=1,
                        scene_type=SceneType.TITLE_CARD,
                        title="Deep Space Hook",
                        start_time=0.0,
                        duration=d1,
                        segment_ids=["seg_hook"],
                        visual_description="Starfield with crisp title reveal.",
                        on_screen_text="COSMIC SIGNALS",
                        narration_text="Every day, mysterious radio flashes reach Earth from distant galaxies.",
                    ),
                    PlannedSceneDetail(
                        scene_id="scene_02",
                        order=2,
                        scene_type=SceneType.DIAGRAM_SCENE,
                        title="Signal Pulse Trace",
                        start_time=d1,
                        duration=d2,
                        segment_ids=["seg_end"],
                        visual_description="Animated waveform diagram showing millisecond spike.",
                        on_screen_text="FAST RADIO BURSTS",
                        narration_text="Astronomers still debate what extreme cosmic engines create them.",
                    ),
                ],
            ).model_dump(mode="python")
        else:
            raise AssertionError(f"Unknown stage '{stage}'")

        parsed = schema_model.model_validate(payload)
        return LLMGenerationResult(
            text=parsed.model_dump_json(),
            parsed=parsed,
            provider=self.name,
            model=self.model,
            usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        )

    def generate_text(self, request: LLMGenerationRequest) -> tuple[str, dict[str, int]]:
        return "ok", {"total_tokens": 1}


def _mock_tavily(monkeypatch: pytest.MonkeyPatch) -> TavilySearchProvider:
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://science.nasa.gov/universe/fast-radio-bursts/",
                        "title": "Fast Radio Bursts Overview",
                        "content": "Fast radio bursts are millisecond radio pulses from distant galaxies.",
                        "published_date": "2024-05-01",
                    }
                ]
            },
        )

    return TavilySearchProvider(transport=httpx.MockTransport(handler))


def test_end_to_end_create_from_prompt_compatibility_and_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(Path(__file__).resolve().parents[1] / "templates"))
    paths = StudioPaths.resolve(base_dir=tmp_path)
    engine = ProjectEngine(paths=paths)
    search_provider = _mock_tavily(monkeypatch)
    llm = _DeterministicPipelineLLM(target_duration=20)
    prompt = "Create a mysterious documentary Short about unexplained signals from space."

    result = engine.create_from_prompt(
        prompt,
        duration_seconds=20,
        renderer="hyperframes",
        llm_provider=llm,
        search_provider=search_provider,
    )

    project_dir = tmp_path / "projects" / result.project_id
    # Stops cleanly at storyboard for human review (no automatic render/publish)
    assert result.lifecycle_status == LifecycleStage.STORYBOARD
    assert (project_dir / "brief" / "original_prompt.txt").read_text(encoding="utf-8") == prompt
    assert not (project_dir / "renders").glob("*.mp4") or list((project_dir / "renders").glob("*.mp4")) == []

    # Persistence files exist
    for rel in (
        "creative/brief.json",
        "creative/research.json",
        "creative/research_sources.json",
        "creative/script.json",
        "creative/storyboard.json",
        "creative/production_plan.json",
        "creative/generation_metadata.json",
    ):
        assert (project_dir / rel).is_file(), f"Missing {rel}"

    # Verify compatibility with Stage 2 Storyboard + TimelineCalculator & Stage 3 NarrationScript
    stage2_sb = Storyboard.model_validate(
        json.loads((project_dir / "storyboard" / "storyboard.json").read_text(encoding="utf-8"))
    )
    TimelineCalculator.build(
        stage2_sb,
        VideoConfig(target_duration=20, minimum_duration=10, maximum_duration=60, fps=24),
    )
    stage3_ns = NarrationScript.model_validate(
        json.loads((project_dir / "audio" / "narration_script.json").read_text(encoding="utf-8"))
    )
    assert [seg.id for seg in stage3_ns.segments] == ["seg_hook", "seg_end"]

    # Passes project-level validation
    validation = engine.validate_project(result.project_id)
    assert validation.is_valid, f"Validation errors: {validation.errors}"

    # Selective invalidation 1: renderer_preference change invalidates ONLY production_plan
    meta_renderer = engine.revise_creative(
        result.project_id,
        artifact="brief",
        updates={"renderer_preference": "code_driven"},
    )
    assert meta_renderer.artifacts["brief"].version == 2
    assert (project_dir / "creative" / "history" / "v1_brief.json").is_file()
    assert meta_renderer.artifacts["production_plan"].stale is True
    assert meta_renderer.artifacts["research"].stale is False
    assert meta_renderer.artifacts["script"].stale is False
    assert meta_renderer.artifacts["storyboard"].stale is False

    # Selective invalidation 2: visual_direction change invalidates storyboard + production_plan only
    meta_visual = engine.revise_creative(
        result.project_id,
        artifact="brief",
        updates={"visual_direction": "Minimalist amber oscilloscope waveform."},
    )
    assert meta_visual.artifacts["storyboard"].stale is True
    assert meta_visual.artifacts["production_plan"].stale is True
    assert meta_visual.artifacts["research"].stale is False
    assert meta_visual.artifacts["script"].stale is False

    # On-disk checksum drift detection via check_creative_dependencies
    res_file = project_dir / "creative" / "research.json"
    res_data = json.loads(res_file.read_text(encoding="utf-8"))
    res_data["summary"] = "Manually edited research summary."
    res_file.write_text(json.dumps(res_data, indent=2), encoding="utf-8")

    checked = engine.check_creative_dependencies(result.project_id)
    assert checked.artifacts["script"].stale is True
    assert checked.artifacts["storyboard"].stale is True
    assert checked.artifacts["production_plan"].stale is True


def test_cli_creative_commands_and_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(Path(__file__).resolve().parents[1] / "templates"))
    runner = CliRunner()

    # Doctor checks Stage 4 package & env status cleanly without exposing secret values
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret-xyz")
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-xyz")
    doc_res = runner.invoke(app, ["doctor", "--base-dir", str(tmp_path)])
    assert doc_res.exit_code == 0, doc_res.stdout
    assert "httpx" in doc_res.stdout
    assert "OpenRouter API" in doc_res.stdout
    assert "sk-or-secret-xyz" not in doc_res.stdout
    assert "tvly-secret-xyz" not in doc_res.stdout

    # Unsupported LLM provider rejected cleanly
    bad_prov = runner.invoke(
        app,
        [
            "create-from-prompt",
            "Explain pulsars",
            "--provider",
            "unsupported_llm",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert bad_prov.exit_code == 1
    assert "Unsupported LLM provider" in bad_prov.stdout or bad_prov.stderr

    # Patch OpenRouterProvider & resolve_search_provider at ProjectEngine boundary for CLI E2E
    mock_search = _mock_tavily(monkeypatch)
    monkeypatch.setattr(
        "studio.project.OpenRouterProvider",
        lambda cfg=None: _DeterministicPipelineLLM(target_duration=15),
    )
    monkeypatch.setattr("studio.project.resolve_search_provider", lambda name=None: mock_search)

    create_res = runner.invoke(
        app,
        [
            "create-from-prompt",
            "Explain why pulsar stars tick like cosmic clocks.",
            "--duration",
            "15",
            "--renderer",
            "hyperframes",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert create_res.exit_code == 0, f"{create_res.stdout}\n{create_res.stderr}"
    assert "Creative intelligence plan generated." in create_res.stdout
    assert "storyboard (paused for human review)" in create_res.stdout

    # Extract project_id from output
    proj_id = ""
    for line in create_res.stdout.splitlines():
        if line.startswith("Project ID:"):
            proj_id = line.split(":", 1)[1].strip()
            break
    assert proj_id

    inspect_res = runner.invoke(
        app,
        ["inspect-creative", proj_id, "--base-dir", str(tmp_path)],
    )
    assert inspect_res.exit_code == 0, inspect_res.stdout
    assert "Fast Radio Bursts Overview" in inspect_res.stdout
    assert "production_plan" in inspect_res.stdout

    revise_res = runner.invoke(
        app,
        [
            "revise",
            proj_id,
            "--artifact",
            "brief",
            "--renderer",
            "code_driven",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert revise_res.exit_code == 0, revise_res.stdout
    assert "Revised 'brief' to v2." in revise_res.stdout
    assert "production_plan" in revise_res.stdout

    check_res = runner.invoke(
        app,
        ["revise", proj_id, "--check-only", "--base-dir", str(tmp_path)],
    )
    assert check_res.exit_code == 0, check_res.stdout
    assert "Stale artifacts detected:" in check_res.stdout


def test_agent_assisted_cli_workflow_zero_llm_and_json_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify full coding-agent-first workflow runs with OPENROUTER_API_KEY unset & --json outputs."""
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(Path(__file__).resolve().parents[1] / "templates"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    runner = CliRunner()

    # 1. Doctor succeeds cleanly without OpenRouter key and exposes creative agent readiness
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    doc_res = runner.invoke(app, ["doctor", "--json", "--base-dir", str(tmp_path)])
    assert doc_res.exit_code == 0, doc_res.stdout
    doc_json = json.loads(doc_res.stdout)
    assert doc_json["ok"] is True
    checks = {c["check"]: c for c in doc_json["checks"]}
    assert checks["Creative Mode"]["status"] == "OK"
    assert checks["OpenRouter API"]["status"] == "WARN"
    assert "optional" in checks["OpenRouter API"]["details"].lower()

    # Standalone create-from-prompt without OpenRouter fails actionably mentioning agent alternative
    missing_llm_res = runner.invoke(
        app,
        ["create-from-prompt", "Explain black holes", "--base-dir", str(tmp_path)],
    )
    assert missing_llm_res.exit_code == 1
    combined_err = " ".join((missing_llm_res.stdout + missing_llm_res.stderr).split())
    assert "OpenRouter is optional" in combined_err
    assert "studio creative" in combined_err

    # 2. Agent initializes project with --json
    prompt = "Create a mysterious documentary Short about deep ocean vents."
    create_res = runner.invoke(
        app,
        [
            "create",
            prompt,
            "--duration",
            "20",
            "--renderer",
            "hyperframes",
            "--json",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert create_res.exit_code == 0, create_res.stdout
    created = json.loads(create_res.stdout)
    proj_id = created["project_id"]
    project_dir = Path(created["project_dir"])
    assert created["status"] == "draft"

    # 3. Agent runs web search without LLM via `studio creative research --json`
    mock_search = _mock_tavily(monkeypatch)
    monkeypatch.setattr("studio.project.resolve_search_provider", lambda name=None: mock_search)
    res_cmd = runner.invoke(
        app,
        [
            "creative",
            "research",
            proj_id,
            "--query",
            "hydrothermal vents deep ocean telemetry",
            "--json",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert res_cmd.exit_code == 0, res_cmd.stdout + res_cmd.stderr
    res_payload = json.loads(res_cmd.stdout)
    assert len(res_payload["sources"]) == 1
    assert (project_dir / "creative" / "research_sources.json").is_file()

    # 4. Agent checks deterministic word budget via `studio creative budget --json`
    budget_cmd = runner.invoke(
        app,
        [
            "creative",
            "budget",
            proj_id,
            "--duration",
            "20",
            "--voice",
            "en-US-AndrewNeural",
            "--segments",
            "2",
            "--json",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert budget_cmd.exit_code == 0, budget_cmd.stdout + budget_cmd.stderr
    budget_json = json.loads(budget_cmd.stdout)
    assert budget_json["max_words"] > 20

    # 5. Agent authors creative JSON drafts cleanly and commits via `studio creative commit --json`
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    brief_file = drafts / "brief.json"
    research_file = drafts / "research.json"
    script_file = drafts / "script.json"
    storyboard_file = drafts / "storyboard.json"

    brief_file.write_text(
        CreativeBriefSpec(
            project_id=proj_id,
            project_title="Deep Ocean Hydrothermal Vents",
            original_prompt="Attempted overwrite must be ignored",
            topic="Deep sea hydrothermal ecosystems",
            target_duration_seconds=20,
            visual_style=VisualStyle.DOCUMENTARY,
            renderer_preference="hyperframes",
            narrative_objective="Show how life thrives without sunlight on the ocean floor.",
            visual_direction="Dark ocean gradient with rising thermal plume particles.",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    # Include a valid retrieved citation AND a fabricated citation to verify guardrails run on commit
    research_file.write_text(
        ResearchReport(
            project_id=proj_id,
            research_question="How do deep sea vents sustain life?",
            research_performed=True,
            search_queries=["hydrothermal vents deep ocean telemetry"],
            sources=[],
            claims=[
                FactualClaim(
                    claim_id="claim_01",
                    statement="Vents release mineral-rich superheated water on the ocean floor.",
                    status=ClaimStatus.VERIFIED,
                    supporting_source_ids=["src_01"],
                    confidence=0.9,
                ),
                FactualClaim(
                    claim_id="claim_fake",
                    statement="Unverified speculative claim.",
                    status=ClaimStatus.VERIFIED,
                    supporting_source_ids=["src_99"],
                    confidence=0.95,
                ),
            ],
            summary="Hydrothermal vents host ecosystems powered by chemosynthesis.",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    script_file.write_text(
        ScriptPlan(
            project_id=proj_id,
            title="Deep Ocean Vents",
            hook="Far below sunlight, boiling water feeds alien ocean life.",
            conclusion="Chemistry replaces sunlight at Earth's deepest edges.",
            target_duration_seconds=20.0,
            estimated_total_duration_seconds=10.0,
            word_budget=WordBudget.model_validate(budget_json),
            segments=[
                ScriptSegmentPlan(
                    id="seg_hook",
                    role="hook",
                    scene_id="scene_01",
                    text="Miles beneath the waves, total darkness hides thriving reefs.",
                    estimated_duration_seconds=4.5,
                    pause_after_ms=200,
                    supporting_claim_ids=["claim_01"],
                ),
                ScriptSegmentPlan(
                    id="seg_end",
                    role="conclusion",
                    scene_id="scene_02",
                    text="Superheated mineral plumes turn chemistry into life itself.",
                    estimated_duration_seconds=4.5,
                    pause_after_ms=200,
                    supporting_claim_ids=["claim_01"],
                ),
            ],
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    storyboard_file.write_text(
        CreativeStoryboardPlan(
            project_id=proj_id,
            title="Deep Ocean Vents",
            fps=24,
            total_duration=20.0,
            renderer_preference="hyperframes",
            scenes=[
                PlannedSceneDetail(
                    scene_id="scene_01",
                    order=1,
                    scene_type=SceneType.TITLE_CARD,
                    title="Abyssal Hook",
                    start_time=0.0,
                    duration=10.0,
                    segment_ids=["seg_hook"],
                    visual_description="Dark blue ocean gradient title reveal.",
                    on_screen_text="BELOW SUNLIGHT",
                ),
                PlannedSceneDetail(
                    scene_id="scene_02",
                    order=2,
                    scene_type=SceneType.PROCEDURAL_SCENE,
                    title="Thermal Plume",
                    start_time=10.0,
                    duration=10.0,
                    segment_ids=["seg_end"],
                    visual_description="Animated rising particle plume in deep water.",
                    on_screen_text="POWERED BY CHEMISTRY",
                ),
            ],
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )

    commit_cmd = runner.invoke(
        app,
        [
            "creative",
            "commit",
            proj_id,
            "--brief-file",
            str(brief_file),
            "--research-file",
            str(research_file),
            "--script-file",
            str(script_file),
            "--storyboard-file",
            str(storyboard_file),
            "--operator",
            "coding_agent",
            "--operator-model",
            "antigravity",
            "--json",
            "--base-dir",
            str(tmp_path),
        ],
    )
    assert commit_cmd.exit_code == 0, commit_cmd.stdout + commit_cmd.stderr
    commit_json = json.loads(commit_cmd.stdout)
    assert commit_json["lifecycle_status"] == "storyboard"
    assert commit_json["operator"] == "coding_agent"
    assert commit_json["operator_model"] == "antigravity"
    assert commit_json["ready_for_human_review"] is True
    assert list((project_dir / "renders").glob("*.mp4")) == []
    assert (project_dir / "brief" / "original_prompt.txt").read_text(encoding="utf-8") == prompt

    # Verify fabricated src_99 claim was downgraded on commit!
    saved_res = json.loads((project_dir / "creative" / "research.json").read_text(encoding="utf-8"))
    assert saved_res["claims"][1]["status"] == "unverified"

    # 6. All inspection/state commands produce valid machine-readable JSON
    for subcmd in (
        ["list", "--json", "--base-dir", str(tmp_path)],
        ["show", proj_id, "--json", "--base-dir", str(tmp_path)],
        ["status", proj_id, "--json", "--base-dir", str(tmp_path)],
        ["validate", proj_id, "--json", "--base-dir", str(tmp_path)],
        ["inspect-creative", proj_id, "--json", "--base-dir", str(tmp_path)],
        ["revise", proj_id, "--artifact", "brief", "--renderer", "code_driven", "--json", "--base-dir", str(tmp_path)],
    ):
        out = runner.invoke(app, subcmd)
        assert out.exit_code == 0, f"{subcmd}: {out.stdout}\n{out.stderr}"
        parsed = json.loads(out.stdout)
        if subcmd[0] == "revise":
            assert parsed["stale_artifacts"] == ["production_plan"]
        elif subcmd[0] == "validate":
            assert parsed["is_valid"] is True
        elif subcmd[0] == "status":
            assert parsed["current_stage"] == "storyboard"
