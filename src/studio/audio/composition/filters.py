"""FFmpeg audio filter-graph builders for narration, ducking, fades, and loudness."""

from __future__ import annotations

from studio.audio.models import AudioMixSpec, AudioTimelinePlan, VolumeAutomationPoint


def build_volume_expression(points: list[VolumeAutomationPoint], base_volume: float) -> str:
    """Build an FFmpeg volume filter expression from automation keyframes."""
    if not points:
        return f"{base_volume:.4f}"
    ordered = sorted(points, key=lambda p: p.time_seconds)
    expr = f"{ordered[-1].volume:.4f}"
    for idx in range(len(ordered) - 2, -1, -1):
        curr = ordered[idx]
        nxt = ordered[idx + 1]
        dt = max(0.001, nxt.time_seconds - curr.time_seconds)
        dv = nxt.volume - curr.volume
        slope = f"({curr.volume:.4f}+({dv:.4f})*(t-{curr.time_seconds:.4f})/{dt:.4f})"
        expr = f"if(lt(t,{nxt.time_seconds:.4f}),{slope},{expr})"
    first = ordered[0]
    expr = f"if(lt(t,{first.time_seconds:.4f}),{first.volume:.4f},{expr})"
    return f"'({expr})*{base_volume:.4f}'"


def build_audio_filter_graph(
    *,
    plan: AudioTimelinePlan,
    mix_spec: AudioMixSpec,
) -> tuple[list[tuple[str, bool]], str]:
    """Construct safe FFmpeg inputs and a filter_complex graph producing `[out]`."""
    inputs: list[tuple[str, bool]] = []
    filters: list[str] = []
    sr = mix_spec.sample_rate
    ch_layout = "stereo" if mix_spec.channels == 2 else "mono"
    total_dur = plan.total_duration_seconds

    mix_labels: list[str] = []

    # 1. Narration clips -> unified narration bus
    narr_labels: list[str] = []
    for idx, clip in enumerate(plan.narration_clips):
        in_idx = len(inputs)
        inputs.append((clip.audio_path, False))
        lbl = f"[narr_{idx}]"
        delay_ms = max(0, round(clip.start_seconds * 1000))
        parts = [
            f"aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts={ch_layout}",
            f"volume={mix_spec.narration_volume:.4f}",
        ]
        if delay_ms > 0:
            parts.append(f"adelay={delay_ms}|{delay_ms}" if mix_spec.channels == 2 else f"adelay={delay_ms}")
        filters.append(f"[{in_idx}:a]{','.join(parts)}{lbl}")
        narr_labels.append(lbl)

    has_narration = len(narr_labels) > 0
    if has_narration:
        if len(narr_labels) == 1:
            narr_raw = narr_labels[0]
        else:
            narr_raw = "[narr_sum]"
            filters.append(
                f"{''.join(narr_labels)}amix=inputs={len(narr_labels)}:duration=longest:normalize=0{narr_raw}"
            )
        auto_parts = [f"apad=whole_dur={total_dur:.4f}", f"atrim=0:{total_dur:.4f}", "asetpts=PTS-STARTPTS"]
        if mix_spec.narration_automation:
            vol_expr = build_volume_expression(mix_spec.narration_automation, 1.0)
            auto_parts.append(f"volume={vol_expr}:eval=frame")

        if plan.music_clip is not None and plan.music_clip.ducking_enabled:
            filters.append(f"{narr_raw}{','.join(auto_parts)}[narr_bus]")
            filters.append("[narr_bus]asplit=2[narr_mix][narr_sc]")
            mix_labels.append("[narr_mix]")
        else:
            filters.append(f"{narr_raw}{','.join(auto_parts)}[narr_mix]")
            mix_labels.append("[narr_mix]")

    # 2. Music clip (with optional loop, trim, fades, and sidechain ducking)
    if plan.music_clip is not None:
        m = plan.music_clip
        in_idx = len(inputs)
        inputs.append((m.audio_path, m.loop))
        parts = [
            f"atrim=start={m.trim_start_seconds:.4f}:duration={m.duration_seconds:.4f}",
            "asetpts=PTS-STARTPTS",
            f"aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts={ch_layout}",
            f"volume={m.volume:.4f}",
        ]
        if m.fade_in_seconds > 0:
            fi = min(m.fade_in_seconds, m.duration_seconds * 0.45)
            parts.append(f"afade=t=in:st=0:d={fi:.4f}")
        if m.fade_out_seconds > 0:
            fo = min(m.fade_out_seconds, m.duration_seconds * 0.45)
            fo_start = max(0.0, m.duration_seconds - fo)
            parts.append(f"afade=t=out:st={fo_start:.4f}:d={fo:.4f}")
        if m.start_seconds > 0:
            delay_ms = round(m.start_seconds * 1000)
            parts.append(f"adelay={delay_ms}|{delay_ms}" if mix_spec.channels == 2 else f"adelay={delay_ms}")
        parts.extend([f"apad=whole_dur={total_dur:.4f}", f"atrim=0:{total_dur:.4f}", "asetpts=PTS-STARTPTS"])
        filters.append(f"[{in_idx}:a]{','.join(parts)}[music_prep]")

        if m.ducking_enabled and has_narration:
            filters.append(
                f"[music_prep][narr_sc]sidechaincompress="
                f"threshold={m.duck_threshold:.4f}:ratio={m.duck_ratio:.2f}:attack=40:release=350:makeup=1"
                f"[music_out]"
            )
        else:
            filters.append("[music_prep]anull[music_out]")
        mix_labels.append("[music_out]")

    # 3. Multiple SFX clips
    for idx, sfx in enumerate(plan.sfx_clips):
        in_idx = len(inputs)
        inputs.append((sfx.audio_path, False))
        lbl = f"[sfx_{idx}]"
        parts = [
            f"atrim=start={sfx.trim_start_seconds:.4f}:duration={sfx.duration_seconds:.4f}",
            "asetpts=PTS-STARTPTS",
            f"aformat=sample_fmts=fltp:sample_rates={sr}:channel_layouts={ch_layout}",
            f"volume={sfx.volume:.4f}",
        ]
        if sfx.fade_in_seconds > 0:
            fi = min(sfx.fade_in_seconds, sfx.duration_seconds * 0.45)
            parts.append(f"afade=t=in:st=0:d={fi:.4f}")
        if sfx.fade_out_seconds > 0:
            fo = min(sfx.fade_out_seconds, sfx.duration_seconds * 0.45)
            fo_start = max(0.0, sfx.duration_seconds - fo)
            parts.append(f"afade=t=out:st={fo_start:.4f}:d={fo:.4f}")
        if sfx.start_seconds > 0:
            delay_ms = round(sfx.start_seconds * 1000)
            parts.append(f"adelay={delay_ms}|{delay_ms}" if mix_spec.channels == 2 else f"adelay={delay_ms}")
        filters.append(f"[{in_idx}:a]{','.join(parts)}{lbl}")
        mix_labels.append(lbl)

    # 4. Final mix + loudness normalization + exact duration/sample-rate framing
    if len(mix_labels) == 1:
        pre_norm = mix_labels[0]
    else:
        pre_norm = "[pre_norm]"
        filters.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:normalize=0{pre_norm}"
        )

    filters.append(
        f"{pre_norm}loudnorm=I={mix_spec.target_lufs:.1f}:TP={mix_spec.true_peak_db:.1f}:LRA=11,"
        f"aresample={sr},aformat=sample_fmts=s16:sample_rates={sr}:channel_layouts={ch_layout},"
        f"apad=whole_dur={total_dur:.4f},atrim=0:{total_dur:.4f},asetpts=PTS-STARTPTS[out]"
    )

    return inputs, ";".join(filters)
