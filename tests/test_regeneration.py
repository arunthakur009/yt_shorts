"""Unit and end-to-end CLI tests for Stage 4.2 dependency-aware regeneration & contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from studio.cli import app
from studio.config import StudioPaths
from studio.intelligence import (
    BRIEF_JSON_REL,
    PRODUCTION_PLAN_JSON_REL,
    SCRIPT_JSON_REL,
    STORYBOARD_JSON_REL,
    ClaimStatus,
    CreativeBriefSpec,
    CreativeStoryboardPlan,
    FactualClaim,
    MissingDraftsError,
    PlannedSceneDetail,
    RegenerationCoordinator,
    ResearchReport,
    ResearchSource,
    ScriptPlan,
    ScriptSegmentPlan,
    StaleDependencyConflictError,
    ValidationFailureError,
    calculate_word_budget,
)
from studio.project import ProjectEngine
from studio.schemas import LifecycleStage, SceneType, VisualStyle


def _seed_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[ProjectEngine, str, Path]:
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(Path(__file__).resolve().parents[1] / "templates"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    paths = StudioPaths.resolve(base_dir=tmp_path)
    engine = ProjectEngine(paths=paths)
    prompt = "Create a mysterious documentary Short about unexplained signals from space."
    record, _, _ = engine.create_project(
        prompt,
        target_duration=20,
        renderer="hyperframes",
        visual_style=VisualStyle.DOCUMENTARY,
    )

    drafts = tmp_path / "seed_drafts"
    drafts.mkdir()
    budget = calculate_word_budget(
        target_duration_seconds=20.0,
        voice="en-US-AndrewNeural",
        language="en-US",
        speed=1.05,
        segment_count=2,
    )

    brief_p = drafts / "brief.json"
    research_p = drafts / "research.json"
    script_p = drafts / "script.json"
    storyboard_p = drafts / "storyboard.json"

    brief_p.write_text(
        CreativeBriefSpec(
            project_id=record.id,
            project_title="Cosmic Signals",
            original_prompt=prompt,
            topic="Fast radio bursts",
            target_duration_seconds=20,
            visual_style=VisualStyle.DOCUMENTARY,
            renderer_preference="hyperframes",
            narrative_objective="Explain fast radio bursts clearly.",
            visual_direction="Deep space telemetry and radio waves.",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    research_p.write_text(
        ResearchReport(
            project_id=record.id,
            research_question="What are fast radio bursts?",
            research_performed=True,
            search_queries=["fast radio bursts"],
            sources=[
                ResearchSource(
                    source_id="src_01",
                    url="https://science.nasa.gov/universe/fast-radio-bursts/",
                    title="Fast Radio Bursts",
                    domain="science.nasa.gov",
                    snippet="Millisecond radio pulses from distant galaxies.",
                    provider="tavily",
                )
            ],
            claims=[
                FactualClaim(
                    claim_id="claim_01",
                    statement="Fast radio bursts last only milliseconds.",
                    status=ClaimStatus.VERIFIED,
                    supporting_source_ids=["src_01"],
                    confidence=0.92,
                )
            ],
            summary="Millisecond radio pulses originating billions of light-years away.",
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    script_p.write_text(
        ScriptPlan(
            project_id=record.id,
            title="Cosmic Signals",
            hook="Every day, millisecond radio flashes cross the universe.",
            conclusion="Their engines remain one of astrophysics' deepest puzzles.",
            target_duration_seconds=20.0,
            estimated_total_duration_seconds=8.5,
            word_budget=budget,
            segments=[
                ScriptSegmentPlan(
                    id="seg_hook",
                    role="hook",
                    scene_id="scene_01",
                    text="Every day, sharp radio flashes hit Earth from distant galaxies.",
                    estimated_duration_seconds=4.2,
                    pause_after_ms=200,
                    supporting_claim_ids=["claim_01"],
                ),
                ScriptSegmentPlan(
                    id="seg_end",
                    role="conclusion",
                    scene_id="scene_02",
                    text="Astronomers are still decoding what cosmic cataclysms trigger them.",
                    estimated_duration_seconds=4.3,
                    pause_after_ms=200,
                    supporting_claim_ids=["claim_01"],
                ),
            ],
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )
    storyboard_p.write_text(
        CreativeStoryboardPlan(
            project_id=record.id,
            title="Cosmic Signals",
            fps=24,
            total_duration=20.0,
            renderer_preference="hyperframes",
            scenes=[
                PlannedSceneDetail(
                    scene_id="scene_01",
                    order=1,
                    scene_type=SceneType.TITLE_CARD,
                    title="Opening Hook",
                    start_time=0.0,
                    duration=10.0,
                    segment_ids=["seg_hook"],
                    visual_description="Starfield title reveal.",
                    on_screen_text="COSMIC SIGNALS",
                ),
                PlannedSceneDetail(
                    scene_id="scene_02",
                    order=2,
                    scene_type=SceneType.DIAGRAM_SCENE,
                    title="Pulse Diagram",
                    start_time=10.0,
                    duration=10.0,
                    segment_ids=["seg_end"],
                    visual_description="Waveform pulse diagram.",
                    on_screen_text="FAST RADIO BURSTS",
                ),
            ],
        ).model_dump_json(indent=2),
        encoding="utf-8",
    )

    res = engine.commit_creative_package(
        record.id,
        brief_file=brief_p,
        research_file=research_p,
        script_file=script_p,
        storyboard_file=storyboard_p,
        operator="coding_agent",
        operator_model="test-agent",
    )
    assert res.lifecycle_status == LifecycleStage.STORYBOARD
    return engine, record.id, record.project_dir


def test_regeneration_plan_examples_and_missing_detection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, project_id, project_dir = _seed_project(tmp_path, monkeypatch)

    # Example E — Fresh project: empty regeneration sequence + coherent no-op
    fresh_plan = engine.plan_creative_regeneration(project_id)
    assert fresh_plan.stale_artifacts == []
    assert fresh_plan.missing_artifacts == []
    assert fresh_plan.regeneration_sequence == []
    assert fresh_plan.ready_for_human_review is True
    assert fresh_plan.blocked is False
    noop_outcome = engine.regenerate_creative(project_id)
    assert noop_outcome.status == "coherent"
    assert noop_outcome.committed_artifacts == []

    # Example A — Renderer-only change: ONLY production_plan becomes stale
    engine.revise_creative(
        project_id,
        artifact="brief",
        updates={"renderer_preference": "code_driven"},
    )
    plan_a = engine.plan_creative_regeneration(project_id)
    assert [s.artifact for s in plan_a.regeneration_sequence] == ["production_plan"]
    assert set(plan_a.fresh_artifacts) == {"brief", "research", "script", "storyboard"}
    assert plan_a.ready_for_human_review is False

    # Check deterministic auto_plan fixes Example A while preserving fresh upstreams
    res_hash_before = plan_a.current_hashes["research"]
    script_hash_before = plan_a.current_hashes["script"]
    outcome_a = engine.regenerate_creative(project_id, auto_plan=True)
    assert outcome_a.status == "regenerated"
    assert outcome_a.committed_artifacts == ["production_plan"]
    assert outcome_a.plan.current_hashes["research"] == res_hash_before
    assert outcome_a.plan.current_hashes["script"] == script_hash_before
    assert outcome_a.plan.ready_for_human_review is True

    # Example B — Visual direction change: storyboard + production_plan only
    engine.revise_creative(
        project_id,
        artifact="brief",
        updates={"visual_direction": "Amber oscilloscope trace on obsidian sky."},
    )
    plan_b = engine.plan_creative_regeneration(project_id)
    assert [s.artifact for s in plan_b.regeneration_sequence] == ["storyboard", "production_plan"]
    assert set(plan_b.fresh_artifacts) == {"brief", "research", "script"}

    # Example C — Research revision: script -> storyboard -> production_plan
    res_payload = json.loads((project_dir / "creative" / "research.json").read_text(encoding="utf-8"))
    res_payload["summary"] = "Updated research summary with additional context."
    engine.revise_creative(project_id, artifact="research", new_payload=res_payload)
    plan_c = engine.plan_creative_regeneration(project_id)
    assert [s.artifact for s in plan_c.regeneration_sequence] == [
        "script",
        "storyboard",
        "production_plan",
    ]
    assert set(plan_c.fresh_artifacts) == {"brief", "research"}

    # Missing artifact detection: delete script -> missing=['script'], downstream blocked
    (project_dir / SCRIPT_JSON_REL).unlink()
    plan_missing = engine.plan_creative_regeneration(project_id)
    assert "script" in plan_missing.missing_artifacts
    assert plan_missing.blocked is True
    assert plan_missing.ready_for_human_review is False


def test_contracts_atomic_multi_commit_rollback_and_conflict_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, project_id, project_dir = _seed_project(tmp_path, monkeypatch)

    # Trigger script revision -> storyboard + production_plan stale (Example D)
    scr_payload = json.loads((project_dir / SCRIPT_JSON_REL).read_text(encoding="utf-8"))
    scr_payload["segments"][0]["text"] = "Every day, brief radio bursts echo from billions of light years."
    engine.revise_creative(project_id, artifact="script", new_payload=scr_payload)

    plan_d = engine.plan_creative_regeneration(project_id)
    assert [s.artifact for s in plan_d.regeneration_sequence] == ["storyboard", "production_plan"]

    # Fetch scoped contract for storyboard
    contract = engine.creative_contract(project_id, artifact="storyboard")
    assert set(contract.upstream_artifacts.keys()) == {"brief", "script"}
    assert "research" not in contract.upstream_artifacts
    assert "script" in contract.dependency_hashes
    assert "properties" in contract.output_json_schema

    # Stale dependency conflict rejection when expected hash mismatches
    valid_sb = json.loads((project_dir / STORYBOARD_JSON_REL).read_text(encoding="utf-8"))
    valid_sb["scenes"][0]["on_screen_text"] = "REVISED SIGNAL"
    with pytest.raises(StaleDependencyConflictError):
        engine.regenerate_creative(
            project_id,
            drafts={"storyboard": valid_sb},
            expected_hashes={"script": "0" * 64},
            auto_plan=True,
        )

    # Out-of-order downstream draft rejected (mark research revised -> try committing storyboard only)
    res_payload = json.loads((project_dir / "creative" / "research.json").read_text(encoding="utf-8"))
    res_payload["summary"] = "Research v2"
    engine.revise_creative(project_id, artifact="research", new_payload=res_payload)
    with pytest.raises(StaleDependencyConflictError):
        engine.regenerate_creative(
            project_id,
            drafts={"storyboard": valid_sb},
        )

    # Atomic multi-artifact failure: valid script + invalid storyboard -> NOTHING changes on disk!
    script_bytes_before = (project_dir / SCRIPT_JSON_REL).read_bytes()
    sb_bytes_before = (project_dir / STORYBOARD_JSON_REL).read_bytes()
    meta_bytes_before = (project_dir / "creative" / "generation_metadata.json").read_bytes()

    revised_script = dict(scr_payload)
    revised_script["segments"][1]["text"] = "Updated ending narration from v2 research."
    bad_sb = dict(valid_sb)
    bad_sb["scenes"] = [
        {**valid_sb["scenes"][0], "duration": 10.0, "asset_refs": ["../../etc/passwd"]},
        valid_sb["scenes"][1],
    ]
    with pytest.raises(ValidationFailureError):
        engine.regenerate_creative(
            project_id,
            drafts={"script": revised_script, "storyboard": bad_sb},
            auto_plan=True,
        )
    assert (project_dir / SCRIPT_JSON_REL).read_bytes() == script_bytes_before
    assert (project_dir / STORYBOARD_JSON_REL).read_bytes() == sb_bytes_before
    assert (project_dir / "creative" / "generation_metadata.json").read_bytes() == meta_bytes_before

    # Simulated mid-write crash rolls back all files cleanly
    def _boom(*args, **kwargs):
        raise OSError("disk full simulation")

    monkeypatch.setattr(RegenerationCoordinator, "analyze", _boom)
    # Wait: analyze runs before snapshot; patch sync_project_from_disk which runs mid-commit!
    monkeypatch.undo()
    monkeypatch.setattr(engine.registry, "sync_project_from_disk", _boom)
    with pytest.raises(Exception):
        engine.regenerate_creative(
            project_id,
            drafts={"script": revised_script, "storyboard": valid_sb},
            auto_plan=True,
        )
    assert (project_dir / SCRIPT_JSON_REL).read_bytes() == script_bytes_before
    assert (project_dir / STORYBOARD_JSON_REL).read_bytes() == sb_bytes_before

    # Restore monkeypatch & perform step-by-step partial -> complete regeneration
    monkeypatch.undo()
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(Path(__file__).resolve().parents[1] / "templates"))

    step1 = engine.regenerate_creative(
        project_id,
        drafts={"script": revised_script},
    )
    assert step1.status == "partially_regenerated"
    assert step1.committed_artifacts == ["script"]
    assert step1.plan.ready_for_human_review is False
    assert [s.artifact for s in step1.plan.regeneration_sequence] == ["storyboard", "production_plan"]
    assert (project_dir / "creative" / "history" / "v2_script.json").is_file()

    # Step 2: submit storyboard with optimistic hash lock + --auto-plan
    sb_contract = engine.creative_contract(project_id, artifact="storyboard")
    step2 = engine.regenerate_creative(
        project_id,
        drafts={"storyboard": valid_sb},
        expected_hashes=sb_contract.dependency_hashes,
        auto_plan=True,
    )
    assert step2.status == "regenerated"
    assert step2.committed_artifacts == ["storyboard", "production_plan"]
    assert step2.plan.ready_for_human_review is True
    assert step2.plan.regeneration_sequence == []
    assert engine.show_project(project_id).manifest.lifecycle_status == LifecycleStage.STORYBOARD
    assert list((project_dir / "renders").glob("*.mp4")) == []

    # Check MissingDraftsError carries the plan cleanly
    engine.revise_creative(
        project_id,
        artifact="brief",
        updates={"visual_direction": "Another direction update"},
    )
    with pytest.raises(MissingDraftsError) as missing_exc:
        engine.regenerate_creative(project_id)
    assert [s.artifact for s in missing_exc.value.plan.regeneration_sequence] == [
        "storyboard",
        "production_plan",
    ]


def test_cli_regeneration_workflow_exit_codes_and_e2e(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Offline CLI E2E test verifying exit codes 0, 1, 2, 3, 4, 5 and full regeneration loop."""
    monkeypatch.setenv("STUDIO_TEMPLATES_DIR", str(Path(__file__).resolve().parents[1] / "templates"))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    runner = CliRunner()

    # Exit 5: project not found
    r_not_found = runner.invoke(
        app,
        ["creative", "plan", "nonexistent-000", "--json", "--base-dir", str(tmp_path)],
    )
    assert r_not_found.exit_code == 5
    assert json.loads(r_not_found.stdout)["error_type"] == "project_not_found"

    # Exit 1: plain Stage 1 project missing creative metadata
    c_plain = runner.invoke(
        app,
        ["create", "Stage one only prompt", "--json", "--base-dir", str(tmp_path)],
    )
    plain_id = json.loads(c_plain.stdout)["project_id"]
    r_no_meta = runner.invoke(
        app,
        ["creative", "plan", plain_id, "--json", "--base-dir", str(tmp_path)],
    )
    assert r_no_meta.exit_code == 1
    assert json.loads(r_no_meta.stdout)["error_type"] == "internal_error"

    # Seed full creative project without OpenRouter
    engine, proj_id, project_dir = _seed_project(tmp_path / "ws", monkeypatch)
    ws_dir = tmp_path / "ws"

    # Revise visual_direction -> storyboard + production_plan stale
    rev_out = runner.invoke(
        app,
        [
            "revise",
            proj_id,
            "--artifact",
            "brief",
            "--visual-direction",
            "Minimalist vector telemetry grid",
            "--json",
            "--base-dir",
            str(ws_dir),
        ],
    )
    assert rev_out.exit_code == 0, rev_out.stdout

    # Exit 0: studio creative plan --json
    plan_out = runner.invoke(
        app,
        ["creative", "plan", proj_id, "--json", "--base-dir", str(ws_dir)],
    )
    assert plan_out.exit_code == 0
    plan_json = json.loads(plan_out.stdout)
    assert [s["artifact"] for s in plan_json["regeneration_sequence"]] == [
        "storyboard",
        "production_plan",
    ]
    assert plan_json["ready_for_human_review"] is False

    # Exit 3: --check-only detects pending regeneration without changing files
    chk_stale = runner.invoke(
        app,
        ["creative", "regenerate", proj_id, "--check-only", "--json", "--base-dir", str(ws_dir)],
    )
    assert chk_stale.exit_code == 3
    assert json.loads(chk_stale.stdout)["plan"]["ready_for_human_review"] is False

    # Exit 3: regenerate without drafts returns missing_required_drafts JSON
    miss_out = runner.invoke(
        app,
        ["creative", "regenerate", proj_id, "--json", "--base-dir", str(ws_dir)],
    )
    assert miss_out.exit_code == 3
    assert json.loads(miss_out.stdout)["error_type"] == "missing_required_drafts"

    # Exit 0: fetch authoring contract for storyboard
    contract_out = runner.invoke(
        app,
        ["creative", "contract", proj_id, "storyboard", "--json", "--base-dir", str(ws_dir)],
    )
    assert contract_out.exit_code == 0
    contract_json = json.loads(contract_out.stdout)
    assert set(contract_json["upstream_artifacts"].keys()) == {"brief", "script"}
    brief_hash = contract_json["dependency_hashes"]["brief"]

    # Exit 2: bad draft fails validation cleanly
    bad_sb_file = tmp_path / "bad_sb.json"
    sb_data = dict(contract_json["current_artifact"])
    sb_data["scenes"] = [{**sb_data["scenes"][0], "duration": 2.0}]  # duration sum diverges
    bad_sb_file.write_text(json.dumps(sb_data), encoding="utf-8")

    bad_reg = runner.invoke(
        app,
        [
            "creative",
            "regenerate",
            proj_id,
            "--draft",
            f"storyboard={bad_sb_file}",
            "--json",
            "--base-dir",
            str(ws_dir),
        ],
    )
    assert bad_reg.exit_code == 2
    assert json.loads(bad_reg.stdout)["error_type"] == "validation_failure"

    # Exit 4: stale expected-hash rejected cleanly
    good_sb_file = tmp_path / "good_sb.json"
    good_sb_data = dict(contract_json["current_artifact"])
    good_sb_data["scenes"][0]["visual_description"] = "Updated minimalist vector telemetry grid."
    good_sb_file.write_text(json.dumps(good_sb_data), encoding="utf-8")

    conflict_reg = runner.invoke(
        app,
        [
            "creative",
            "regenerate",
            proj_id,
            "--draft",
            f"storyboard={good_sb_file}",
            "--expected-hash",
            f"brief={'f' * 64}",
            "--json",
            "--base-dir",
            str(ws_dir),
        ],
    )
    assert conflict_reg.exit_code == 4
    assert json.loads(conflict_reg.stdout)["error_type"] == "stale_dependency_conflict"

    # Exit 0: valid draft + expected-hash + --auto-plan finishes regeneration coherently
    ok_reg = runner.invoke(
        app,
        [
            "creative",
            "regenerate",
            proj_id,
            "--draft",
            f"storyboard={good_sb_file}",
            "--expected-hash",
            f"brief={brief_hash}",
            "--auto-plan",
            "--operator",
            "coding_agent",
            "--operator-model",
            "antigravity",
            "--json",
            "--base-dir",
            str(ws_dir),
        ],
    )
    assert ok_reg.exit_code == 0, ok_reg.stdout + ok_reg.stderr
    ok_json = json.loads(ok_reg.stdout)
    assert ok_json["status"] == "regenerated"
    assert ok_json["committed_artifacts"] == ["storyboard", "production_plan"]
    assert ok_json["plan"]["ready_for_human_review"] is True

    # Exit 0: --check-only now passes coherently
    chk_ok = runner.invoke(
        app,
        ["creative", "regenerate", proj_id, "--check-only", "--json", "--base-dir", str(ws_dir)],
    )
    assert chk_ok.exit_code == 0
    assert json.loads(chk_ok.stdout)["plan"]["ready_for_human_review"] is True

    # Confirm brief/research/script remained untouched v1 (selective preservation) and review gate held
    meta_final = json.loads(
        (project_dir / "creative" / "generation_metadata.json").read_text(encoding="utf-8")
    )
    assert meta_final["artifacts"]["research"]["version"] == 1
    assert meta_final["artifacts"]["script"]["version"] == 1
    assert meta_final["artifacts"]["storyboard"]["version"] == 2
    assert engine.show_project(proj_id).manifest.lifecycle_status == LifecycleStage.STORYBOARD
    assert list((project_dir / "renders").glob("*.mp4")) == []
    assert (project_dir / BRIEF_JSON_REL).is_file()
    assert (project_dir / PRODUCTION_PLAN_JSON_REL).is_file()
