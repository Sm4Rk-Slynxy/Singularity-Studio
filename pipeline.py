#!/usr/bin/env python3
"""
Singularity Studio — Core pipeline for audio analysis, multi-image timeline
planning, fast 24fps MiniMax H3 ComfyUI generation, stitching, and end-of-pipeline
complete-video upscaling.
"""

from __future__ import annotations

import base64
import copy
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

import render_guard as guard
import h3_cinema as cinema
import h3_identity
import numpy as np
from PIL import Image


APP_DIR = Path(__file__).resolve().parent
FAST_WORKFLOW_PATH = APP_DIR / "workflows" / "h3_fast_i2v_api.json"
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"
def service_address(value: str) -> str:
    """Allow ordinary HTTP(S) service base addresses without embedded credentials."""
    if isinstance(value, str):
        parts = urllib.parse.urlsplit(value)
        if (parts.scheme in {"http", "https"} and parts.hostname and parts.username is None
                and (parts.port is None or parts.port > 0) and not any(c in value for c in "?#\\")
                and not any(c.isspace() or ord(c) < 32 for c in value)):
            return value.rstrip("/")
    raise ValueError("Use an HTTP(S) service address without credentials, query or fragment.")


# Avoid forwarding this secret to media tools, voice workers and Blender.
_LLM_SECRET = os.environ.pop("STUDIO_LLM_API_KEY", "").strip()
DEFAULT_LLM_URL = service_address(os.environ.get("STUDIO_LLM_URL") or "http://127.0.0.1:1234/v1")
DEFAULT_H3_MODEL = "minimax_h3_ref2va_pruned_int8_convrot.safetensors"
DEFAULT_WORKFLOW_LORAS: list[dict[str, Any]] = []
FPS = 24
MAX_H3_FRAMES = 294  # 12.25s @ 24fps; safe for 12 GB VRAM
POLL_INTERVAL_SEC = 4.0
CLIP_TIMEOUT_SEC = 900.0
UPSCALE_TIMEOUT_SEC = 3600.0

ASPECT_RATIO_MAP: list[tuple[str, float]] = [
    ("1:1 (Square)", 1.0),
    ("2:3 (Portrait Photo)", 2.0 / 3.0),
    ("3:2 (Photo)", 3.0 / 2.0),
    ("3:4 (Portrait Standard)", 3.0 / 4.0),
    ("4:3 (Standard)", 4.0 / 3.0),
    ("9:16 (Portrait Widescreen)", 9.0 / 16.0),
    ("16:9 (Widescreen)", 16.0 / 9.0),
]

CAMERA_MOVES: list[str] = [
    "Subtle slow breathing camera drift maintaining the exact medium-full framing of <Picture 1>.",
    "Gentle slow arc around <Subject 1> keeping her face, torso, and surroundings fully framed.",
    "Steady music-video handheld sway synced to the beat while preserving full framing of <Subject 1>.",
    "Smooth slow push-pull maintaining clear framing of <Subject 1>'s face and upper body for lip-sync.",
    "Subtle low-angle rhythmic drift keeping <Subject 1>'s full posture and background environment coherent.",
    "Gentle atmospheric pull-back settling on balanced framing of <Subject 1> in the original setting.",
]

VLM_REFERENCE_REQUEST = (
    "Describe ONLY what is visibly present in this image literally and objectively for reference matching. "
    "Do not invent details. Document in 3-5 concrete sentences: "
    "(1) facial features, hair color and exact hairstyle, eyewear/glasses, piercings/gauges, and makeup/lipstick; "
    "(2) body build and tattoos with placements; "
    "(3) clothing, materials, and colors exactly as visible; "
    "(4) any held props; "
    "(5) exact background location, lighting, and monochrome/color palette."
)


def resolve_binary(preferred: str, name: str) -> str:
    p = Path(preferred)
    if p.is_file():
        return str(p)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"Could not find {name} at {preferred} or on PATH")


FFMPEG_BIN = resolve_binary(os.environ.get("FFMPEG_BIN",""), "ffmpeg")
FFPROBE_BIN = resolve_binary(os.environ.get("FFPROBE_BIN",""), "ffprobe")


def ffprobe_info(path: Path) -> dict[str, Any] | None:
    if not path.exists() or path.stat().st_size < 1024:
        return None
    cmd = [
        FFPROBE_BIN,
        "-v",
        "error",
        "-show_entries",
        "format=duration,size,bit_rate:stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,duration,sample_rate,channels,nb_frames",
        "-of",
        "json",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return None
    if not any(s.get("codec_type") == "video" for s in data.get("streams", [])):
        return None
    return data


def probe_audio_duration(audio_path: Path) -> float:
    out = subprocess.check_output(
        [
            FFPROBE_BIN,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        text=True,
    ).strip()
    return float(out)


def detect_aspect_ratio(image_path: Path) -> str:
    with Image.open(image_path) as im:
        w, h = im.size
    ratio = w / max(1, h)
    best_name, _ = min(ASPECT_RATIO_MAP, key=lambda item: abs(item[1] - ratio))
    return best_name


def snap_h3_frames(seconds: float, max_frames: int = MAX_H3_FRAMES) -> int:
    raw = max(5, round(seconds * FPS))
    snapped = raw + (5 - (raw % 17)) % 17
    while snapped > max_frames and snapped - 17 >= 5:
        snapped -= 17
    return max(5, min(max_frames, snapped))


def analyze_audio(audio_path: Path, *, detailed: bool = False) -> dict[str, Any]:
    duration = probe_audio_duration(audio_path)
    raw = subprocess.check_output(
        [
            FFMPEG_BIN,
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            "8000",
            "-f",
            "f32le",
            "-",
        ]
    )
    samples = np.frombuffer(raw, dtype=np.float32)
    sec_count = max(1, int(np.ceil(len(samples) / 8000.0)))
    rms_1s: list[float] = []
    for s in range(sec_count):
        chunk = samples[s * 8000 : (s + 1) * 8000]
        rms = float(np.sqrt(np.mean(chunk**2))) if len(chunk) else 0.0
        rms_1s.append(rms)

    max_rms = max(rms_1s) if rms_1s else 1.0
    max_rms = max(max_rms, 1e-6)
    norm_1s = [round(v / max_rms, 4) for v in rms_1s]

    # Detect major energy drops (sudden jump over trailing 6s mean, spaced >= 24s apart)
    drops: list[float] = []
    last_drop = -100.0
    for t in range(8, len(rms_1s) - 6):
        prev_mean = float(np.mean(rms_1s[max(0, t - 6) : t]))
        next_mean = float(np.mean(rms_1s[t : min(len(rms_1s), t + 4)]))
        if next_mean - prev_mean >= 0.075 * max_rms and (t - last_drop) >= 24.0:
            drops.append(float(t))
            last_drop = float(t)

    # Downsample to ~80 bars for UI waveform display
    bars = 80
    if len(norm_1s) <= bars:
        waveform = norm_1s
    else:
        step = len(norm_1s) / bars
        waveform = [
            round(float(np.mean(norm_1s[int(i * step) : max(int(i * step) + 1, int((i + 1) * step))])), 3)
            for i in range(bars)
        ]

    detail = {}
    if len(samples):
        edges = np.arange(0, len(samples), 8000 / FPS).astype(int)
        power = np.add.reduceat(samples*samples, edges) / np.diff(np.append(edges,len(samples)))
        detail["onsets"] = np.maximum(0, np.diff(np.sqrt(power),prepend=0)).tolist()
    if detailed and len(samples):
        # A dense waveform for the editor, without inflating stored jobs.
        stride = max(1, int(np.ceil(len(samples) / 6000)))
        peaks = np.maximum.reduceat(np.abs(samples), np.arange(0, len(samples), stride))
        detail["peaks"] = np.rint(peaks * (255 / max(1e-6, float(peaks.max())))).astype(int).tolist()
    return {
        **detail,
        "duration": round(duration, 3),
        "rms_1s": norm_1s,
        "drops": drops,
        "waveform": waveform,
    }


def _describe_energy_mood(norm_energy: float, idx: int, total: int) -> tuple[str, str, str]:
    progress = idx / max(1, total - 1)
    if idx == 0:
        return (
            "Opening Intro",
            "Opening in tense atmospheric poise; <Subject 1> locks eyes with the camera, breathing subtly in sync with the intro pulse as light shimmers across the scene.",
            "Atmospheric intro build with sparse rhythmic tension.",
        )
    if idx == total - 1 and progress > 0.85:
        return (
            "Outro Finale",
            "As the music winds down into its closing cadence, <Subject 1> settles into a hypnotic lingering pose, holding steady gaze into the lens as motion softens.",
            "Closing outro groove dissolving smoothly into silence.",
        )
    if norm_energy >= 0.72:
        return (
            "High-Energy Drop",
            "Explosive peak intensity; <Subject 1> delivers a fierce, dynamic performance tightly locked to every beat and vocal cadence with expressive head, shoulder, and hair motion.",
            "High-energy driving beat with heavy bass and crisp percussion.",
        )
    if norm_energy >= 0.42:
        return (
            "Mid-Energy Groove",
            "Driving rhythmic groove; <Subject 1> performs confidently to camera with natural lip-sync, subtle rhythmic torso sway, and expressive eye contact.",
            "Steady mid-tempo rhythmic groove and layered synth/instrument pulse.",
        )
    return (
        "Atmospheric Verse / Break",
        "Moody intimate restraint; <Subject 1> moves subtly with deliberate, expressive micro-gestures and controlled breath synced to the sparse beat.",
        "Restrained atmospheric beat with moody ambient texture.",
    )


def _strip_reasoning_tags(text: str) -> str:
    """Remove <think>...</think> reasoning blocks emitted by reasoning/GGUF models."""
    if not text:
        return ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.IGNORECASE | re.DOTALL).strip()


def split_story_beats_deterministic(story_prompt: str, total: int) -> list[str]:
    """Spread a story direction or multi-line beat list smoothly across `total` clips."""
    if total <= 0:
        return []
    raw = (story_prompt or "").strip()
    if not raw:
        return [""] * total

    lines = [ln.strip(" -\t") for ln in raw.splitlines() if ln.strip()]
    if len(lines) >= 2:
        return [lines[min(len(lines) - 1, int((i * len(lines)) / total))] for i in range(total)]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", raw) if s.strip()]
    if len(sentences) >= 2:
        return [sentences[min(len(sentences) - 1, int((i * len(sentences)) / total))] for i in range(total)]

    premise = " ".join(raw.split())
    if total == 1:
        return [premise]

    beats: list[str] = []
    for i in range(total):
        pos = i / max(1, total - 1)
        if pos < 0.25:
            stage = "Opening beat"
        elif pos < 0.65:
            stage = "Rising progression"
        elif pos < 0.88:
            stage = "Climax / peak emotional intensity"
        else:
            stage = "Closing resolution"
        beats.append(f"{stage}: {premise}")
    return beats


CHAIN_NOTE = " Continuing smoothly from the previous shot while staying locked to <Subject 1>'s original appearance and setting."


ADULT_WRITER = (
    " NSFW mode for a mature film with consenting adults only. Keep the director's adult tone, "
    "language, intimacy and tension at the requested intensity. Describe concrete visible gestures, "
    "expressions, distance and movement. Keep wardrobe, blocking and props continuous. "
    "Never replace a requested beat with a generic performance, change its order, or add intimacy "
    "to unrelated shots. Treat fixed actions as binding. Respect cutaways and silent moments."
)
ADULT_DIRECTION = (
    "Adult cast only. Preserve the scripted mature tone, physical proximity and expressions. "
    "Follow the specified action in order without adding new actions."
)


def generate_clip_prompt(
    idx: int,
    total: int,
    energy: float,
    vibe_prompt: str = "",
    lyric_hint: str = "",
    image_description: str = "",
    preserve_nsfw: bool = True,
    is_chained: bool = False,
    story_prompt: str = "",
    story_beat: str = "",
    character_description: str = "",
    num_char_refs: int = 0,
    has_start_frame: bool = True,
    has_motion_ref: bool = False,
    camera: str = "",
    speech: str = "",
    speech_language: str = "English",
    nsfw_mode: bool = False,
) -> str:
    section_label, action_base, music_desc = _describe_energy_mood(energy, idx - 1, total)
    cam = camera or CAMERA_MOVES[(idx - 1) % len(CAMERA_MOVES)]
    vibe_line = f" Visual style and mood direction: {vibe_prompt.strip()}." if vibe_prompt.strip() else ""
    beat = story_beat.strip() or story_prompt.strip()
    story_summary_line = f" Story beat: {beat}" if beat else ""
    story_detail_line = f" Story direction (Clip {idx}/{total}): {beat}" if beat else ""
    if nsfw_mode:
        story_detail_line += " " + ADULT_DIRECTION
        if beat and not camera:
            cam = "Keep the framing consistent with the scripted action."
    motion_summary_line = (
        " Follow the exact camera motion, pacing, and blocking trajectory from <Video 1>."
        if has_motion_ref
        else ""
    )
    motion_detail_line = (
        " Follow the exact camera trajectory, blocking motion, framing changes, and pacing of <Video 1> "
        "while preserving <Subject 1>'s exact identity and state of attire."
        if has_motion_ref
        else ""
    )
    desc_clean = image_description.strip()
    char_clean = character_description.strip()

    if num_char_refs > 0:
        ref_tags = ", ".join(f"<Picture {i}>" for i in range(1, num_char_refs + 1))
        resolved_char = char_clean or desc_clean
        scene_note = ""
        if has_start_frame and desc_clean and desc_clean != resolved_char:
            scene_note = f" Opening guide frame setting and framing: {desc_clean}"
        elif not has_start_frame:
            scene_note = (
                " Generate a full live-action cinematic scene starring <Subject 1> from <Picture 1> "
                "(do NOT render a static character-sheet layout or split panels)."
            )
        if resolved_char:
            subject_block = (
                f"subject_definitions: <Subject 1> is the exact character defined by character reference {ref_tags}: "
                f"{resolved_char} {ref_tags} is the locked character sheet defining <Subject 1>'s exact facial identity, "
                f"hairstyle, eyewear/accessories, tattoos, body proportions, and exact state of attire across every angle.{scene_note}"
            )
        else:
            subject_block = (
                f"subject_definitions: <Subject 1> is the exact character depicted in character reference {ref_tags}. "
                f"{ref_tags} is the locked character sheet defining <Subject 1>'s exact identity, face, hair, "
                f"accessories, physique, and exact state of dress across every angle.{scene_note}"
            )
        anchor_ref = ref_tags
    elif desc_clean:
        subject_block = (
            f"subject_definitions: <Subject 1> is the exact person shown in <Picture 1>: {desc_clean} "
            "<Picture 1> is the locked visual reference defining <Subject 1>'s exact face, hair, body, "
            "state of attire, props, lighting, and setting."
        )
        anchor_ref = "<Picture 1>"
    else:
        subject_block = (
            "subject_definitions: <Subject 1> is the primary subject/performer shown in <Picture 1>. "
            "<Picture 1> is the exact visual reference anchor defining <Subject 1>'s identity, appearance, "
            "exact state of attire, lighting, color palette, and environment."
        )
        anchor_ref = "<Picture 1>"

    nsfw_rule = ""
    if preserve_nsfw:
        nsfw_rule = (
            f" REFERENCE FIDELITY: Preserve <Subject 1>'s exact facial identity, hairstyle, "
            f"eyewear/glasses, piercings, tattoos, body proportions, and exact state of attire "
            f"from {anchor_ref}. Match the reference clothing exactly. "
            "NEVER remove glasses, accessories, or tattoos; NEVER morph her identity or hairstyle."
        )

    chain_note = CHAIN_NOTE if is_chained else ""

    clean_lyrics = " ".join(lyric_hint.strip().split())
    if speech == "narration":
        action_line = " The narration is off camera. Keep visible subjects silent."
    elif speech == "dialogue":
        action_line = (f" <Subject 1> speaks naturally in sync with the recorded dialogue, face visible: "
                       f"<d>[{speech_language}] {clean_lyrics}</d>" if clean_lyrics else
                       " A quiet pause with no mouth movement.")
    elif clean_lyrics:
        action_line = (
            f" <Subject 1> keeps her face clearly visible toward the lens and sings/lip-syncs naturally in exact "
            f"rhythm with the locked soundtrack: <d>[English] {clean_lyrics}</d>"
        )
    else:
        # A generic performance cue can contradict a director's explicit action.
        action_line = "" if story_beat.strip() else f" {action_base}"

    env_preservation = (
        f"matches {anchor_ref} faithfully."
        if (num_char_refs > 0 and not has_start_frame)
        else "background architecture, atmosphere, lighting, and color palette remain strictly coherent."
    )

    summary = "Spoken scene with natural movement." if speech else "Animated music video segment synced cleanly to the soundtrack."
    soundscape = "Natural spoken voice matching the recorded audio." if speech else "Clean studio-synced vocal/instrumental performance matching the locked audio track."
    if speech:
        music_desc = "Use the supplied soundtrack."
    return (
        f"{subject_block}\n\n"
        f"summary: [{section_label}] {summary}{vibe_line}{story_summary_line}{motion_summary_line}\n\n"
        f"retention_analysis: <Subject 1> (appears throughout): fully_preserved - exact facial identity, hairstyle, "
        f"accessories, tattoos, physique, and exact state of dress match {anchor_ref}. "
        f"Environment and lighting: fully_preserved - {env_preservation}{nsfw_rule}\n\n"
        f"detailed_description: Cinematic music video photography preserving the exact identity and look of {anchor_ref}.{vibe_line}{chain_note}{story_detail_line}{motion_detail_line} "
        f"{'' if has_motion_ref else cam}{action_line}\n\n"
        f"overall_soundscape: {soundscape}\n\n"
        f"non_diegetic_music: {music_desc}"
    )


def _srt_time_to_sec(ts: str) -> float:
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    if len(parts) != 3:
        return 0.0
    h, m, s = parts
    return int(h) * 3600.0 + int(m) * 60.0 + float(s)


def parse_srt_segments(srt_text: str) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    if not srt_text or not srt_text.strip():
        return segments
    blocks = re.split(r"\r?\n\s*\r?\n", srt_text.strip())
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        ts_line_idx = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
        if ts_line_idx is None:
            continue
        ts_part = lines[ts_line_idx]
        m = re.match(r"([0-9:.,]+)\s*-->\s*([0-9:.,]+)", ts_part)
        if not m:
            continue
        start = _srt_time_to_sec(m.group(1))
        end = _srt_time_to_sec(m.group(2))
        text = " ".join(lines[ts_line_idx + 1 :]).strip()
        if text:
            segments.append({"start": round(start, 3), "end": round(end, 3), "text": text})
    return segments


def assign_lyrics_to_timeline(
    timeline: list[dict[str, Any]],
    transcript_segments: list[dict[str, Any]] | None = None,
    manual_lyrics_notes: str = "",
) -> list[dict[str, Any]]:
    if transcript_segments and not manual_lyrics_notes.strip():
        import song_edit
        song_edit.assign_cues(timeline, transcript_segments)
        return timeline
    total = len(timeline)
    manual_lines = [ln.strip() for ln in manual_lyrics_notes.splitlines() if ln.strip()]

    for i, item in enumerate(timeline):
        if manual_lines:
            l_i = min(len(manual_lines) - 1, int((i * len(manual_lines)) / max(1, total)))
            item["lyrics"] = manual_lines[l_i]
        else:
            item["lyrics"] = item.get("lyrics", "")
    return timeline


def recompile_timeline_prompts(
    timeline: list[dict[str, Any]],
    image_descriptions: list[str] | None = None,
    transcript_segments: list[dict[str, Any]] | None = None,
    vibe_prompt: str = "",
    manual_lyrics_notes: str = "",
    preserve_nsfw: bool = True,
    story_prompt: str = "",
    story_beats: list[str] | None = None,
    character_descriptions: list[str] | None = None,
    num_char_refs: int = 0,
    has_motion_ref: bool = False,
) -> list[dict[str, Any]]:
    from director import camera_text
    assign_lyrics_to_timeline(timeline, transcript_segments, manual_lyrics_notes)
    descs = image_descriptions or []
    char_desc_joined = " ".join(str(d).strip() for d in (character_descriptions or []) if str(d).strip())
    resolved_num_char_refs = max(int(num_char_refs or 0), len(character_descriptions or [])) if (character_descriptions or num_char_refs) else 0
    total = len(timeline)
    resolved_beats: list[str]
    if story_beats and any(str(b).strip() for b in story_beats):
        clean_beats = [str(b).strip() for b in story_beats]
        if len(clean_beats) < total:
            clean_beats.extend([clean_beats[-1]] * (total - len(clean_beats)))
        resolved_beats = clean_beats[:total]
    else:
        resolved_beats = split_story_beats_deterministic(story_prompt, total)

    for i, item in enumerate(timeline):
        img_idx = int(item.get("image_index", 0))
        img_desc = descs[img_idx] if img_idx < len(descs) else (descs[0] if descs else "")
        beat = item.get("board_action") or (resolved_beats[i] if i < len(resolved_beats) else "")
        item["story_beat"] = beat
        if item.get("cutaway"):
            beat = "Cutaway with no singing or lip movement. " + beat
        item["prompt"] = generate_clip_prompt(
            idx=int(item["idx"]),
            camera=camera_text(item),
            speech=item.get("speech",""),
            speech_language=item.get("speech_language","English"),
            nsfw_mode=item.get("nsfw_mode", False),
            total=total,
            energy=float(item.get("energy", 0.5)),
            vibe_prompt=vibe_prompt,
            lyric_hint="" if item.get("cutaway") else item.get("lyrics", ""),
            image_description=img_desc,
            preserve_nsfw=preserve_nsfw,
            is_chained=(item.get("start_source") == "prev_lastframe"),
            story_prompt=story_prompt,
            story_beat=beat,
            character_description=char_desc_joined,
            num_char_refs=resolved_num_char_refs,
            has_start_frame=(item.get("start_source") != "ref_only"),
            has_motion_ref=has_motion_ref,
        )
    return timeline


def plan_timeline(
    audio_info: dict[str, Any],
    num_images: int,
    clip_seconds: float = 12.0,
    image_mode: str = "sections",
    vibe_prompt: str = "",
    lyrics_notes: str = "",
    image_descriptions: list[str] | None = None,
    transcript_segments: list[dict[str, Any]] | None = None,
    preserve_nsfw: bool = True,
    story_prompt: str = "",
    num_char_refs: int = 0,
    character_descriptions: list[str] | None = None,
    has_motion_ref: bool = False,
) -> list[dict[str, Any]]:
    duration = float(audio_info["duration"])
    rms_1s: list[float] = audio_info.get("rms_1s") or [0.5]
    drops: list[float] = list(audio_info.get("drops") or [])

    base_frames = snap_h3_frames(max(4.0, min(12.25, clip_seconds)), MAX_H3_FRAMES)
    min_frames = snap_h3_frames(6.0, MAX_H3_FRAMES)

    # Partition [0, duration] into valid H3 clips
    clips_meta: list[tuple[float, int]] = []
    cursor = 0.0
    drop_idx = 0
    while cursor < duration - 0.05:
        rem = duration - cursor
        while drop_idx < len(drops) and drops[drop_idx] <= cursor + 3.0:
            drop_idx += 1

        next_drop = drops[drop_idx] if drop_idx < len(drops) else None
        if rem <= (base_frames / FPS) + 0.35:
            # Final clip: pick smallest valid frame count >= rem (up to base_frames)
            chosen = MAX_H3_FRAMES
            for k in range(0, 20):
                cand = 5 + 17 * k
                if cand > MAX_H3_FRAMES:
                    break
                if cand / FPS >= rem - 0.02:
                    chosen = cand
                    break
            else:
                chosen = base_frames
            clips_meta.append((cursor, chosen))
            cursor += chosen / FPS
            break

        # If a major drop lies cleanly within [6s, 12.25s] from cursor, snap to it
        if next_drop is not None and 5.5 <= (next_drop - cursor) <= (MAX_H3_FRAMES / FPS):
            chosen = snap_h3_frames(next_drop - cursor, MAX_H3_FRAMES)
            chosen = max(min_frames, chosen)
        else:
            chosen = base_frames

        clips_meta.append((cursor, chosen))
        cursor += chosen / FPS

    total = len(clips_meta)
    drop_set_starts: set[int] = set()
    for d in drops:
        # Find clip whose start is closest to drop
        best_i = min(range(total), key=lambda i: abs(clips_meta[i][0] - d))
        if best_i > 0:
            drop_set_starts.add(best_i)

    # Split optional lyrics notes across clips
    lyric_lines = [ln.strip() for ln in lyrics_notes.splitlines() if ln.strip()]

    timeline: list[dict[str, Any]] = []
    last_reset_i = 0

    for i, (start_sec, frames) in enumerate(clips_meta):
        dur_sec = frames / FPS
        s_idx = min(len(rms_1s) - 1, max(0, int(start_sec)))
        e_idx = min(len(rms_1s), max(s_idx + 1, int(np.ceil(start_sec + dur_sec))))
        avg_energy = float(np.mean(rms_1s[s_idx:e_idx]))

        if num_images <= 0 and num_char_refs > 0:
            start_source = "ref_only" if i == 0 else "prev_lastframe"
            image_index = 0
        elif image_mode == "chain_only":
            start_source = "image" if i == 0 else "prev_lastframe"
            image_index = 0
        elif image_mode == "every_clip":
            start_source = "image"
            image_index = i % max(1, num_images)
        else:  # "sections" (default)
            if num_images <= 1:
                if i == 0:
                    start_source = "image"
                    last_reset_i = 0
                elif i in drop_set_starts and (i - last_reset_i) >= 2:
                    start_source = "image"
                    last_reset_i = i
                else:
                    start_source = "prev_lastframe"
                image_index = 0
            else:
                # Spread N images evenly across the song sections
                section_idx = min(num_images - 1, int((i * num_images) / max(1, total)))
                prev_section = min(num_images - 1, int(((i - 1) * num_images) / max(1, total))) if i > 0 else -1
                if i == 0 or section_idx != prev_section:
                    start_source = "image"
                    last_reset_i = i
                elif i in drop_set_starts and (i - last_reset_i) >= 3:
                    start_source = "image"
                    last_reset_i = i
                else:
                    start_source = "prev_lastframe"
                image_index = section_idx % num_images

        lyric_hint = ""
        if lyric_lines:
            l_i = min(len(lyric_lines) - 1, int((i * len(lyric_lines)) / max(1, total)))
            lyric_hint = lyric_lines[l_i]

        timeline.append(
            {
                "idx": i + 1,
                "frames": frames,
                "start_sec": round(start_sec, 3),
                "dur_sec": round(dur_sec, 3),
                "energy": round(avg_energy, 3),
                "start_source": start_source,
                "image_index": image_index,
                "lyrics": lyric_hint,
                "story_beat": "",
                "prompt": "",
            }
        )

    return recompile_timeline_prompts(
        timeline=timeline,
        image_descriptions=image_descriptions,
        transcript_segments=transcript_segments,
        vibe_prompt=vibe_prompt,
        manual_lyrics_notes=lyrics_notes,
        preserve_nsfw=preserve_nsfw,
        story_prompt=story_prompt,
        character_descriptions=character_descriptions,
        num_char_refs=num_char_refs,
        has_motion_ref=has_motion_ref,
    )


def slice_audio_clips(audio_path: Path, timeline: list[dict[str, Any]], slices_dir: Path) -> None:
    slices_dir.mkdir(parents=True, exist_ok=True)
    for item in timeline:
        idx = item["idx"]
        dur = item["frames"] / FPS
        start = max(0, item["start_sec"] - item.get("overlap",0)/FPS)
        out_wav = slices_dir / f"clip_{idx:02d}.wav"
        timing = out_wav.with_suffix(".timing")
        stamp = f"{start:.6f} {dur:.6f}"
        if (out_wav.exists() and out_wav.stat().st_size > 1000
                and timing.is_file() and timing.read_text()==stamp):
            continue
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-v",
            "error",
            "-ss",
            f"{start:.6f}",
            "-t",
            f"{dur:.6f}",
            "-i",
            str(audio_path),
            "-af",
            f"apad=whole_dur={dur:.6f}",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ]
        subprocess.run(cmd, check=True)
        timing.write_text(stamp)


def check_comfy_status(comfy_url: str) -> dict[str, Any]:
    base = comfy_url.rstrip("/")
    with urllib.request.urlopen(f"{base}/system_stats", timeout=6) as resp:
        stats = json.loads(resp.read().decode("utf-8"))
    with urllib.request.urlopen(f"{base}/queue", timeout=6) as resp:
        q = json.loads(resp.read().decode("utf-8"))
    devices = stats.get("devices") or [{}]
    dev = devices[0]
    return {
        "online": True,
        "comfy_version": stats.get("system", {}).get("comfyui_version", "unknown"),
        "gpu": dev.get("name", "GPU"),
        "vram_total_gb": round(dev.get("vram_total", 0) / (1024**3), 1),
        "vram_free_gb": round(dev.get("vram_free", 0) / (1024**3), 1),
        "queue_running": len(q.get("queue_running", [])),
        "queue_pending": len(q.get("queue_pending", [])),
    }


def fetch_comfy_loras(comfy_url: str) -> dict[str, Any]:
    base = comfy_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/models/loras", timeout=8) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if not isinstance(items, list):
            items = []
        return {"ok": True, "loras": sorted(str(x) for x in items)}
    except Exception as e:
        return {"ok": False, "loras": [], "error": str(e)}


def fetch_comfy_diffusion_models(comfy_url: str) -> dict[str, Any]:
    base = comfy_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/models/diffusion_models", timeout=8) as resp:
            items = json.loads(resp.read().decode("utf-8"))
        if not isinstance(items, list):
            items = []
        h3_keywords = ("h3", "minimax", "singularity", "dasiwa", "eros", "prism", "pika")
        str_items = [str(x) for x in items]
        h3_first = sorted([m for m in str_items if any(k in m.lower() for k in h3_keywords)], key=str.lower)
        others = sorted([m for m in str_items if m not in set(h3_first)], key=str.lower)
        return {"ok": True, "models": h3_first + others}
    except Exception as e:
        return {"ok": False, "models": [], "error": str(e)}


def fetch_comfy_model_patches(comfy_url: str) -> dict[str, Any]:
    base = comfy_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/object_info/ModelPatchLoader", timeout=8) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        req = info.get("ModelPatchLoader", {}).get("input", {}).get("required", {})
        raw = req.get("name", [[]])[0]
        patches = sorted(str(x) for x in raw) if isinstance(raw, list) else []
        return {"ok": True, "patches": patches}
    except Exception as e:
        return {"ok": False, "patches": [], "error": str(e)}


TURBO_4STEP_REF2V_LORA = guard.REF2V_LORA
TURBO_4STEP_FL2V_LORA = "minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors"
INT8_VIDEO_VAE_NAME = "minimax_h3_video_vae_int8_convrot.safetensors"
FP16_VIDEO_VAE_NAME = "minimax_h3_video_vae_fp16.safetensors"

TARA_NODE = "BFSMiniMaxH3NativeTemporal"
BINDING_NODE = "BFSMiniMaxH3ReferenceBinding"

_PERF_NODE_NAMES = (
    TARA_NODE,
    BINDING_NODE,
    "MiniMaxH3VAELoaderTiled",
    "WASH3LowVRAM",
    "MiniMaxLowVRAMAttention",
    "SolAttentionPatch",
    "EasyCache",
    "SpectrumApplyMiniMaxH3",
    "TorchCompileModel",
    "TS_FreeVRAM",
    "H3AdaLNLoRAFix",
    "RIFE_VFI_Opt",
    "RelayVSRUpscaleStreaming",
)


def fetch_comfy_capabilities(comfy_url: str) -> dict[str, Any]:
    """Inspect live ComfyUI hardware telemetry, startup flags, H3 acceleration nodes, VAEs & Turbo LoRAs."""
    base = comfy_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/system_stats", timeout=6) as resp:
            stats = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {
            "ok": False,
            "online": False,
            "error": str(e),
            "nodes": {},
            "vaes": {},
            "turbo_loras": {},
            "flags": {},
            "recommended_flags": [],
        }

    sys_info = stats.get("system", {})
    argv = [str(a) for a in (sys_info.get("argv") or [])]
    argv_joined = " ".join(argv).lower()
    devices = stats.get("devices") or [{}]
    dev = devices[0]
    vram_total_gb = round(dev.get("vram_total", 0) / (1024**3), 1)
    vram_free_gb = round(dev.get("vram_free", 0) / (1024**3), 1)
    ram_total_gb = round(sys_info.get("ram_total", 0) / (1024**3), 1)
    ram_free_gb = round(sys_info.get("ram_free", 0) / (1024**3), 1)

    flags = {
        "fast": "--fast" in argv_joined,
        "sage_attention": "--use-sage-attention" in argv_joined,
        "reserve_vram": "--reserve-vram" in argv_joined,
        "cache_lru": "--cache-lru" in argv_joined,
    }

    nodes: dict[str, bool] = {}
    for node_name in _PERF_NODE_NAMES:
        try:
            with urllib.request.urlopen(f"{base}/object_info/{node_name}", timeout=4) as resp:
                info = json.loads(resp.read().decode("utf-8"))
            nodes[node_name] = node_name in info
        except Exception:
            nodes[node_name] = False

    vae_list: list[str] = []
    try:
        with urllib.request.urlopen(f"{base}/models/vae", timeout=5) as resp:
            raw_v = json.loads(resp.read().decode("utf-8"))
        if isinstance(raw_v, list):
            vae_list = [str(x) for x in raw_v]
    except Exception:
        pass

    lora_list: list[str] = []
    try:
        with urllib.request.urlopen(f"{base}/models/loras", timeout=5) as resp:
            raw_l = json.loads(resp.read().decode("utf-8"))
        if isinstance(raw_l, list):
            lora_list = [str(x) for x in raw_l]
    except Exception:
        pass

    turbo_loras = {
        "ref2v_4step": TURBO_4STEP_REF2V_LORA if TURBO_4STEP_REF2V_LORA in lora_list else "",
        "fl2v_4step": TURBO_4STEP_FL2V_LORA if TURBO_4STEP_FL2V_LORA in lora_list else "",
        "ref2va_8step": next((name for name in lora_list if "ref2va_8step_turbo" in name.lower()), ""),
    }

    recommended_flags: list[str] = []
    if vram_total_gb <= 13.0 and not flags["reserve_vram"]:
        recommended_flags.append("--reserve-vram 1.2")
    if ram_total_gb <= 26.0 and not flags["cache_lru"]:
        recommended_flags.append("--cache-lru 2")
    if not flags["fast"]:
        recommended_flags.append("--fast")
    if not flags["sage_attention"]:
        recommended_flags.append("--use-sage-attention")

    return {
        "ok": True,
        "online": True,
        "comfy_version": sys_info.get("comfyui_version", "unknown"),
        "pytorch_version": sys_info.get("pytorch_version", "unknown"),
        "gpu": dev.get("name", "GPU"),
        "vram_total_gb": vram_total_gb,
        "vram_free_gb": vram_free_gb,
        "ram_total_gb": ram_total_gb,
        "ram_free_gb": ram_free_gb,
        "argv": argv,
        "flags": flags,
        "nodes": nodes,
        "vaes": {
            "int8_video_vae": INT8_VIDEO_VAE_NAME in vae_list,
            "fp16_video_vae": FP16_VIDEO_VAE_NAME in vae_list,
        },
        "turbo_loras": turbo_loras,
        "recommended_flags": recommended_flags,
    }


class PromptLostError(RuntimeError):
    """Raised when a queued ComfyUI prompt disappears from both /history and /queue."""


def release_idle_cache(comfy_url, log_fn):
    try:
        status = check_comfy_status(comfy_url)
    except Exception:
        log_fn("Cannot check queue. Leaving model cache in place.")
        return False
    if status["queue_running"] or status["queue_pending"]:
        log_fn("ComfyUI queue is busy. Leaving model cache in place.")
        return False
    log_fn("Requesting a model cache release on idle ComfyUI.")
    free_comfy_memory(comfy_url)
    return True


def memory_error(exc):
    text = str(exc).lower()
    return any(term in text for term in ("fault failed: 2", "vram grow failed", "out of memory", "outofmemoryerror",
                                         "allocation on device", "cuda_error_out_of_memory"))


def free_comfy_memory(comfy_url: str) -> None:
    try:
        payload = json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8")
        req = urllib.request.Request(
            f"{comfy_url.rstrip('/')}/free",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=10).read()
    except Exception:
        pass


def interrupt_comfy(comfy_url: str) -> None:
    try:
        req = urllib.request.Request(f"{comfy_url.rstrip('/')}/interrupt", data=b"", method="POST")
        urllib.request.urlopen(req, timeout=5).read()
    except Exception:
        pass


def upload_to_comfy(comfy_url: str, file_path: Path, upload_name: str | None = None) -> str:
    boundary = "----MVStudioBoundary" + uuid.uuid4().hex
    filename = upload_name or file_path.name
    ctype, _ = mimetypes.guess_type(filename)
    if ctype is None:
        if filename.lower().endswith(".mp4"):
            ctype = "video/mp4"
        elif filename.lower().endswith(".wav"):
            ctype = "audio/wav"
        else:
            ctype = "application/octet-stream"
    file_bytes = file_path.read_bytes()

    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\ninput\r\n",
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n",
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{filename}\"\r\n"
        f"Content-Type: {ctype}\r\n\r\n",
    ]
    body = (
        parts[0].encode("utf-8")
        + parts[1].encode("utf-8")
        + parts[2].encode("utf-8")
        + file_bytes
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    req = urllib.request.Request(
        f"{comfy_url.rstrip('/')}/upload/image",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        info = json.loads(resp.read().decode("utf-8"))
    name = info["name"]
    sub = info.get("subfolder", "")
    return f"{sub}/{name}" if sub else name


def _bypass_template_lora_121(wf: dict[str, Any]) -> None:
    """Prune bypassed template LoRA node 121 so ComfyUI /prompt does not fail validation on missing template LoRAs."""
    if "126" in wf:
        wf["126"]["inputs"]["value"] = False
    if "122" in wf:
        sw_in = wf["122"].get("inputs") or {}
        if sw_in.get("on_true") == ["121", 0]:
            sw_in["on_true"] = sw_in.get("on_false", ["6", 0])
    wf.pop("121", None)


def _apply_model_and_lora_overrides(
    wf: dict[str, Any],
    steps: int,
    unet_model: str = "",
    keep_workflow_loras: bool = False,
    custom_loras: list[dict[str, Any]] | None = None,
) -> None:
    if unet_model and unet_model.strip() and "6" in wf:
        wf["6"]["inputs"]["unet_name"] = unet_model.strip()

    wf["124"]["inputs"]["value"] = int(steps)
    wf["125"]["inputs"]["value"] = int(steps)

    if not keep_workflow_loras:
        _bypass_template_lora_121(wf)

    if custom_loras is not None and "127" in wf:
        p_inputs = wf["127"]["inputs"]
        for k in [key for key in list(p_inputs.keys()) if key.startswith("lora_")]:
            p_inputs.pop(k, None)
        slot = 1
        for entry in custom_loras:
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("lora", "")).strip()
            if not name:
                continue
            p_inputs[f"lora_{slot}"] = {
                "on": bool(entry.get("on", True)),
                "lora": name,
                "strength": float(entry.get("strength", 1.0)),
            }
            slot += 1
    elif not keep_workflow_loras:
        if "127" in wf and "lora_1" in wf["127"]["inputs"]:
            wf["127"]["inputs"]["lora_1"]["on"] = False


def _cap_has_node(capabilities: dict[str, Any] | None, node_name: str) -> bool:
    if capabilities is None:
        return True
    return bool((capabilities.get("nodes") or {}).get(node_name, False))


def _resolve_speed_preset_steps(steps: int, speed_preset: str) -> int:
    sp = (speed_preset or "custom").strip().lower()
    if sp == "turbo_4step":
        return 4
    if sp == "fast_6step":
        return min(int(steps), 6)
    if sp == "quality_8step":
        return max(int(steps), 8)
    return int(steps)


def _apply_h3_pre_binding_model_nodes(
    wf: dict[str, Any],
    active_model_ref: list[Any],
    is_r2v: bool,
    speed_preset: str = "custom",
    adaln_lora_fix: bool = False,
    capabilities: dict[str, Any] | None = None,
) -> list[Any]:
    sp = (speed_preset or "custom").strip().lower()
    if sp == "turbo_4step":
        turbo_name = TURBO_4STEP_REF2V_LORA if is_r2v else TURBO_4STEP_FL2V_LORA
        if capabilities is not None:
            t_map = capabilities.get("turbo_loras") or {}
            turbo_name = t_map.get("ref2v_4step" if is_r2v else "fl2v_4step", "") or ""
        if turbo_name:
            # Avoid conflicting 8-step template LoRA (node 121) when 4-step turbo LoRA is active
            _bypass_template_lora_121(wf)
            already_in_127 = False
            if "127" in wf:
                for k, v in wf["127"].get("inputs", {}).items():
                    if k.startswith("lora_") and isinstance(v, dict) and v.get("on") and v.get("lora") == turbo_name:
                        already_in_127 = True
                        break
            if not already_in_127:
                wf["241"] = {
                    "inputs": {
                        "lora_name": turbo_name,
                        "strength_model": 1.0,
                        "model": active_model_ref,
                    },
                    "class_type": "LoraLoaderModelOnly",
                    "_meta": {"title": "MiniMax H3 4-Step Turbo LoRA"},
                }
                active_model_ref = ["241", 0]

    if adaln_lora_fix and _cap_has_node(capabilities, "H3AdaLNLoRAFix"):
        wf["240"] = {
            "inputs": {"model": active_model_ref, "mode": "port"},
            "class_type": "H3AdaLNLoRAFix",
            "_meta": {"title": "H3 AdaLN LoRA Weight Fix"},
        }
        active_model_ref = ["240", 0]

    return active_model_ref


def _apply_h3_perf_and_vram_nodes(
    wf: dict[str, Any],
    active_model_ref: list[Any],
    vae_mode: str = "standard_fp16",
    low_vram_mode: str = "off",
    attention_accel: str = "off",
    diffusion_cache: str = "off",
    free_vram_before_vae: bool = False,
    torch_compile: bool = False,
    capabilities: dict[str, Any] | None = None,
) -> list[Any]:
    # 1. Tiled & INT8 Video VAE on node "11"
    vm = (vae_mode or "standard_fp16").strip().lower()
    if vm in ("tiled_int8", "tiled_fp16") and _cap_has_node(capabilities, "MiniMaxH3VAELoaderTiled") and "11" in wf:
        want_int8 = vm == "tiled_int8" and (
            capabilities is None or bool((capabilities.get("vaes") or {}).get("int8_video_vae", False))
        )
        wf["11"] = {
            "inputs": {
                "vae_name": INT8_VIDEO_VAE_NAME if want_int8 else FP16_VIDEO_VAE_NAME,
                "tiling": True,
                "tile_size": 512,
            },
            "class_type": "MiniMaxH3VAELoaderTiled",
            "_meta": {"title": "MiniMax-H3 Tiled Video VAE (512px Optimal)"},
        }

    # 2. Streamed / Chunked Attention Low-VRAM wrapper
    lv = (low_vram_mode or "off").strip().lower()
    if lv in ("balanced", "ultra"):
        if _cap_has_node(capabilities, "WASH3LowVRAM"):
            wf["242"] = {
                "inputs": {
                    "model": active_model_ref,
                    "head_chunks": 8 if lv == "ultra" else 4,
                    "query_chunks": 4 if lv == "ultra" else 2,
                    "token_slice": 4096 if lv == "ultra" else 8192,
                },
                "class_type": "WASH3LowVRAM",
                "_meta": {"title": f"H3 Low VRAM ({lv})"},
            }
            active_model_ref = ["242", 0]
        elif _cap_has_node(capabilities, "MiniMaxLowVRAMAttention"):
            wf["242"] = {
                "inputs": {"model": active_model_ref, "head_chunks": 8 if lv == "ultra" else 4},
                "class_type": "MiniMaxLowVRAMAttention",
                "_meta": {"title": f"MiniMax Low VRAM Attention ({lv})"},
            }
            active_model_ref = ["242", 0]

    # 3. Sparse / Quantized Sol-Attention Accelerator
    attn = (attention_accel or "off").strip().lower()
    if attn in ("sol_bf16", "sol_int8", "sol_int8_pv") and _cap_has_node(capabilities, "SolAttentionPatch"):
        wf["243"] = {
            "inputs": {
                "model": active_model_ref,
                "enabled": True,
                "tau": 1.3 if attn == "sol_bf16" else 1.0,
                "min_tokens": 4096,
                "strict": False,
                "thresh_type": "diag",
                "int8_qk": attn in ("sol_int8", "sol_int8_pv"),
                "int8_pv": attn == "sol_int8_pv",
            },
            "class_type": "SolAttentionPatch",
            "_meta": {"title": f"Sol-Attn Accelerator ({attn})"},
        }
        active_model_ref = ["243", 0]

    # 4. Step Caching / Forecasting (EasyCache or Spectrum H3)
    dc = (diffusion_cache or "off").strip().lower()
    if dc == "easycache" and _cap_has_node(capabilities, "EasyCache"):
        wf["244"] = {
            "inputs": {
                "model": active_model_ref,
                "reuse_threshold": 0.20,
                "start_percent": 0.15,
                "end_percent": 0.95,
                "verbose": False,
            },
            "class_type": "EasyCache",
            "_meta": {"title": "EasyCache Step Reuse"},
        }
        active_model_ref = ["244", 0]
    elif dc == "spectrum" and _cap_has_node(capabilities, "SpectrumApplyMiniMaxH3"):
        wf["244"] = {
            "inputs": {
                "model": active_model_ref,
                "enabled": True,
                "blend_weight": 0.5,
                "degree": 4,
                "ridge_lambda": 0.1,
                "window_size": 2.0,
                "flex_window": 0.75,
                "warmup_steps": 3,
                "tail_actual_steps": 1,
                "max_history": 8,
                "debug": False,
                "history_storage": "system_ram",
            },
            "class_type": "SpectrumApplyMiniMaxH3",
            "_meta": {"title": "Spectrum MiniMax H3 Forecaster"},
        }
        active_model_ref = ["244", 0]

    # 5. Optional torch.compile inductor speedup
    if torch_compile and _cap_has_node(capabilities, "TorchCompileModel"):
        wf["245"] = {
            "inputs": {"model": active_model_ref, "backend": "inductor"},
            "class_type": "TorchCompileModel",
            "_meta": {"title": "torch.compile Model"},
        }
        active_model_ref = ["245", 0]

    # 6. Unload UNET VRAM cleanly right before VAE Decode ("10" / "23")
    if free_vram_before_vae and _cap_has_node(capabilities, "TS_FreeVRAM") and "10" in wf and "14" in wf:
        wf["246"] = {
            "inputs": {
                "passthrough": ["14", 0],
                "model": active_model_ref,
            },
            "class_type": "TS_FreeVRAM",
            "_meta": {"title": "Free H3 Model VRAM Before VAE Decode"},
        }
        wf["10"]["inputs"]["samples"] = ["246", 0]
        if "23" in wf:
            wf["23"]["inputs"]["samples"] = ["246", 0]

    return active_model_ref


def build_photoreal_restyle_workflow(
    template: dict[str, Any],
    source_image_comfy_name: str,
    character_ref_comfy_name: str | None,
    prompt: str,
    aspect_ratio: str,
    megapixels: float,
    steps: int,
    job_id: str,
    unet_model: str = "",
    custom_loras: list[dict[str, Any]] | None = None,
    keep_workflow_loras: bool = False,
    seed: int = 777001,
    vae_mode: str = "standard_fp16",
    low_vram_mode: str = "off",
    attention_accel: str = "off",
    diffusion_cache: str = "off",
    speed_preset: str = "custom",
    free_vram_before_vae: bool = False,
    adaln_lora_fix: bool = False,
    torch_compile: bool = False,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    wf = copy.deepcopy(template)
    wf["115"]["inputs"]["aspect_ratio"] = aspect_ratio
    wf["115"]["inputs"]["megapixels"] = float(megapixels)
    wf["115"]["inputs"]["multiple"] = 32
    wf["111"]["inputs"]["value"] = round(5 / float(FPS), 6)
    wf["15"]["inputs"]["noise_seed"] = int(seed)
    resolved_steps = _resolve_speed_preset_steps(steps, speed_preset)
    _apply_model_and_lora_overrides(wf, resolved_steps, unet_model, keep_workflow_loras, custom_loras)

    wf["210"] = {
        "inputs": {"image": source_image_comfy_name},
        "class_type": "LoadImage",
        "_meta": {"title": "Load 3D Frame to Restyle"},
    }
    r2v_inputs: dict[str, Any] = {
        "clip": ["13", 0],
        "vae": ["11", 0],
        "prompt": prompt,
        "width": ["115", 0],
        "height": ["115", 1],
        "length": ["107", 1],
        "ref_image_size": "match",
        "ref_images.ref_image_0": ["210", 0],
    }
    if character_ref_comfy_name:
        wf["211"] = {
            "inputs": {"image": character_ref_comfy_name},
            "class_type": "LoadImage",
            "_meta": {"title": "Load Character Ref for Photoreal"},
        }
        r2v_inputs["ref_images.ref_image_1"] = ["211", 0]

    wf["104"] = {
        "inputs": r2v_inputs,
        "class_type": "MiniMaxH3ReferenceToVideo",
        "_meta": {"title": "Photoreal Restyle — MiniMax H3 R2V"},
    }
    wf.pop("114", None)
    wf["16"]["inputs"]["conditioning"] = ["104", 0]
    active_model_ref: list[Any] = ["127", 0]
    active_model_ref = _apply_h3_pre_binding_model_nodes(
        wf,
        active_model_ref,
        is_r2v=True,
        speed_preset=speed_preset,
        adaln_lora_fix=adaln_lora_fix,
        capabilities=capabilities,
    )
    active_model_ref = _apply_h3_perf_and_vram_nodes(
        wf,
        active_model_ref,
        vae_mode=vae_mode,
        low_vram_mode=low_vram_mode,
        attention_accel=attention_accel,
        diffusion_cache=diffusion_cache,
        free_vram_before_vae=free_vram_before_vae,
        torch_compile=torch_compile,
        capabilities=capabilities,
    )
    wf["9"]["inputs"]["model"] = active_model_ref
    wf["16"]["inputs"]["model"] = active_model_ref
    wf["129"]["inputs"]["image"] = ["10", 0]
    wf["131"]["inputs"]["image"] = ["10", 0]
    wf["132"]["inputs"]["filename_prefix"] = f"MusicVideoStudio/{job_id}/photoreal"
    for vid_node in ("133", "128", "91", "23", "24"):
        wf.pop(vid_node, None)
    return wf


def photorealize_image_with_h3(
    source_path: Path,
    out_path: Path,
    comfy_url: str,
    character_ref_path: Path | None = None,
    vibe_prompt: str = "",
    preserve_nsfw: bool = True,
    aspect_ratio: str = "auto",
    unet_model: str = "",
    custom_loras: list[dict[str, Any]] | None = None,
    keep_workflow_loras: bool = False,
    log_fn: Callable[[str], None] = print,
) -> Path:
    resolved_ar = detect_aspect_ratio(source_path) if aspect_ratio.lower() == "auto" else aspect_ratio
    job_tag = f"restyle_{uuid.uuid4().hex[:8]}"
    template = json.loads(FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
    caps = fetch_comfy_capabilities(comfy_url)
    src_up = upload_to_comfy(comfy_url, source_path, f"mvs_{job_tag}_src{source_path.suffix.lower()}")
    char_up = (
        upload_to_comfy(comfy_url, character_ref_path, f"mvs_{job_tag}_char{character_ref_path.suffix.lower()}")
        if (character_ref_path and character_ref_path.exists())
        else None
    )
    char_clause = (
        " Use <Picture 2>'s exact face, hair, eyewear, tattoos, and physique if a performer appears."
        if char_up
        else ""
    )
    vibe_clause = f" Visual atmosphere: {vibe_prompt.strip()}." if vibe_prompt.strip() else ""
    nsfw_clause = (
        " Preserve the exact state of attire." if preserve_nsfw else ""
    )
    prompt = (
        f"subject_definitions: <Picture 1> is a 3D composition/lighting guide.{char_clause}\n\n"
        f"summary: Transform <Picture 1> into an authentic live-action 35mm cinema still frame preserving exact camera angle, lighting colors, subject pose, and set geometry.{vibe_clause}\n\n"
        f"retention_analysis: Framing, lighting contrast, accent neon/moonlight colors, and subject silhouette match <Picture 1>.{nsfw_clause}\n\n"
        "detailed_description: Ultra-realistic live-action photography shot on 35mm cinema prime lens, authentic skin pores, fine hair strands, natural fabric/wet-surface reflections, subtle film grain, real optical depth of field. Replace synthetic 3D CG shading with true photographic realism while keeping the exact composition of <Picture 1>.\n\n"
        "overall_soundscape: Quiet cinema set ambience.\n\n"
        "non_diegetic_music: None."
    )
    wf = build_photoreal_restyle_workflow(
        template=template,
        source_image_comfy_name=src_up,
        character_ref_comfy_name=char_up,
        prompt=prompt,
        aspect_ratio=resolved_ar,
        **guard.CLEAN,
        job_id=job_tag,
        unet_model=unet_model,
        custom_loras=custom_loras,
        keep_workflow_loras=keep_workflow_loras,
        capabilities=caps if caps.get("ok") else None,
    )
    log_fn(f"Photorealizing '{source_path.name}' via ComfyUI MiniMax H3...")
    guard.check_graph(wf, FP16_VIDEO_VAE_NAME)
    hist = queue_and_wait(comfy_url, wf, f"Photoreal Restyle ({source_path.name})", log_fn, timeout_sec=300.0)
    imgs = hist.get("outputs", {}).get("132", {}).get("images", [])
    if not imgs:
        raise RuntimeError("Photoreal restyle produced no image output")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    download_comfy_file(comfy_url, imgs[0], out_path)
    return out_path


def sampling_inputs(sampling, model, loras):
    """Keep the creative LoRAs, and let the sampler own its step adapter."""
    if sampling == cinema.PI:
        return cinema.BASE, []
    if sampling != "ref2v_4step":
        return model, loras
    if not model or guard.is_step_adapter(model):
        model = DEFAULT_H3_MODEL
    return model, [entry for entry in (loras or []) if not guard.is_step_adapter(entry.get("lora", ""))]


def _motion_frames_at_24(path):
    # The native motion loader caps video at 240 frames. A momentum tail
    # is an AddGuide keyframe batch and never supplies native Video 1.
    if not path:
        return 0
    info = ffprobe_info(path) or {}
    stream = next((s for s in info.get("streams", []) if s.get("codec_type") == "video"), {})
    try:
        num, den = map(int, stream["avg_frame_rate"].split("/"))
        if den > 0 and num == FPS * den:
            return min(240, int(stream["nb_frames"]))
    except (KeyError, ValueError, TypeError):
        pass
    return 0


def build_fast_h3_workflow(
    template: dict[str, Any],
    spec: dict[str, Any],
    start_image_comfy_name: str | None,
    audio_comfy_name: str | None,
    audio_mode: str,
    aspect_ratio: str,
    megapixels: float,
    steps: int,
    job_id: str,
    keep_workflow_loras: bool = False,
    custom_loras: list[dict[str, Any]] | None = None,
    unet_model: str = "",
    character_ref_comfy_names: list[str] | None = None,
    ref_image_size: str = "match",
    motion_ref_comfy_name: str | None = None,
    start_video_comfy_name: str | None = None,
    ref_binding_strength: float = 1.0,
    fun_controlnet_patch: str = "",
    fun_controlnet_strength: float = 0.85,
    control_video_comfy_name: str | None = None,
    vae_mode: str = "standard_fp16",
    low_vram_mode: str = "off",
    attention_accel: str = "off",
    diffusion_cache: str = "off",
    speed_preset: str = "custom",
    free_vram_before_vae: bool = False,
    adaln_lora_fix: bool = False,
    torch_compile: bool = False,
    capabilities: dict[str, Any] | None = None,
    motion_frames_at_24: int = 0,
    steppe: bool = False,
) -> dict[str, Any]:
    wf = copy.deepcopy(template)
    idx = spec["idx"]
    frames = spec["frames"]
    seed_offset = int(spec.get("seed_offset", 0) or 0)

    wf["115"]["inputs"]["aspect_ratio"] = aspect_ratio
    wf["115"]["inputs"]["megapixels"] = float(megapixels)
    wf["115"]["inputs"]["multiple"] = 32

    wf["111"]["inputs"]["value"] = round(frames / float(FPS), 6)
    wf["15"]["inputs"]["noise_seed"] = 510000 + idx * 1009 + seed_offset * 7919

    pi = speed_preset == cinema.PI
    if pi:
        unet_model, custom_loras, keep_workflow_loras = cinema.BASE, [], False
    resolved_steps = _resolve_speed_preset_steps(steps, speed_preset)
    _apply_model_and_lora_overrides(wf, resolved_steps, unet_model, keep_workflow_loras, custom_loras)

    char_refs = [c for c in (character_ref_comfy_names or []) if c][:4]
    reference_plan = spec.get("reference_plan")
    h3_identity.validate(spec["prompt"], reference_plan, len(char_refs))
    primary = reference_plan["primary"] if reference_plan else 1
    motion_ref = str(motion_ref_comfy_name or "").strip()
    start_vid = str(start_video_comfy_name or "").strip()

    if start_vid:
        wf["221"] = {
            "inputs": {
                "video": start_vid,
                "force_rate": 24,
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": 5,
                "skip_first_frames": 0,
                "select_every_nth": 1,
                "format": "None",
            },
            "class_type": "VHS_LoadVideo",
            "_meta": {"title": "Load 5-Frame Tail Momentum Guide"},
        }
        wf.pop("114", None)
        guide_image_ref: list[Any] | None = ["221", 0]
    elif start_image_comfy_name:
        wf["114"]["inputs"]["image"] = start_image_comfy_name
        guide_image_ref = ["114", 0]
    else:
        wf.pop("114", None)
        guide_image_ref = None

    if char_refs or motion_ref:
        size_opt = "max" if str(ref_image_size).strip().lower() == "max" else "match"
        r2v_inputs: dict[str, Any] = {
            "clip": ["13", 0],
            "vae": ["11", 0],
            "prompt": spec["prompt"],
            "width": ["115", 0],
            "height": ["115", 1],
            "length": ["107", 1],
            "ref_image_size": size_opt,
        }
        for ref_i, ref_name in enumerate(char_refs):
            nid = str(210 + ref_i)
            wf[nid] = {
                "inputs": {"image": ref_name},
                "class_type": "LoadImage",
                "_meta": {"title": f"Load Character Ref #{ref_i + 1}"},
            }
            r2v_inputs[f"ref_images.ref_image_{ref_i}"] = [nid, 0]

        if motion_ref:
            wf["230"] = {
                "inputs": {
                    "video": motion_ref,
                    "force_rate": 24,
                    "custom_width": 0,
                    "custom_height": 0,
                    "frame_load_cap": min(int(frames), 240),
                    "skip_first_frames": 0,
                    "select_every_nth": 1,
                    "format": "None",
                },
                "class_type": "VHS_LoadVideo",
                "_meta": {"title": "Load 3D Motion Pre-Vis (<Video 1>)"},
            }
            r2v_inputs["ref_videos.ref_video_0"] = ["230", 0]

        wf["104"] = {
            "inputs": r2v_inputs,
            "class_type": "MiniMaxH3ReferenceToVideo",
            "_meta": {"title": "Character Reference Conditioning — MiniMax H3 R2V"},
        }

        if guide_image_ref is not None:
            wf["220"] = {
                "inputs": {
                    "positive": ["104", 0],
                    "latent": ["104", 1],
                    "frame_idx": 0,
                    "vae": ["11", 0],
                    "image": guide_image_ref,
                },
                "class_type": "MiniMaxH3AddGuide",
                "_meta": {"title": "Anchor Start/Momentum Guide"},
            }
            wf["16"]["inputs"]["conditioning"] = ["220", 0]
        else:
            wf["16"]["inputs"]["conditioning"] = ["104", 0]
    else:
        if guide_image_ref is None:
            raise ValueError("start_image_comfy_name or start_video_comfy_name is required when no character references are set")
        wf["104"]["inputs"]["prompt"] = spec["prompt"]
        if start_vid:
            wf["104"]["inputs"].pop("first_frame", None)
            wf["220"] = {
                "inputs": {
                    "positive": ["104", 0],
                    "latent": ["104", 1],
                    "frame_idx": 0,
                    "vae": ["11", 0],
                    "image": guide_image_ref,
                },
                "class_type": "MiniMaxH3AddGuide",
                "_meta": {"title": "Anchor 5-Frame Momentum Guide"},
            }
            wf["16"]["inputs"]["conditioning"] = ["220", 0]

    cinema.guides(wf, spec)
    # A padded H3 clip ends after the visible cut, so target the displayed frame.
    end = spec.get("end_comfy_name")
    if end:
        wf["222"] = {"class_type":"LoadImage","inputs":{"image":end},
                     "_meta":{"title":"Director end frame"}}
        last = spec.get("visible_frames",frames) + spec.get("overlap",0) - 1
        if not char_refs and not motion_ref and last == frames-1:
            wf["104"]["inputs"]["last_frame"] = ["222",0]
        else:
            wf["223"] = {"class_type":"MiniMaxH3AddGuide",
                         "inputs":{"positive":wf["16"]["inputs"]["conditioning"],
                                   "latent":["104",1],"frame_idx":-1 if last==frames-1 else last,
                                   "vae":["11",0],"image":["222",0]},
                         "_meta":{"title":"Director end guide"}}
            wf["16"]["inputs"]["conditioning"] = ["223",0]

    # Keep H3's native reference inputs independent from the optional BFS attention patch.
    active_model_ref: list[Any] = cinema.pi_model(wf) if pi else ["127", 0]
    active_model_ref = _apply_h3_pre_binding_model_nodes(
        wf,
        active_model_ref,
        is_r2v=bool(char_refs or motion_ref),
        speed_preset=speed_preset,
        adaln_lora_fix=adaln_lora_fix,
        capabilities=capabilities,
    )
    # Binding reads the temporal patch from its incoming MODEL. TARA needs a
    # native video, and installed BFS versions reject AddGuide keyframes.
    nodes = (capabilities or {}).get("nodes") or {}
    if (char_refs and abs(float(ref_binding_strength) - 1.0) > 0.01
            and motion_ref and 48 <= frames <= min(240, motion_frames_at_24)
            and guide_image_ref is None and not end and not spec.get("guide_files") and not pi
            and not (fun_controlnet_patch.strip() and control_video_comfy_name)
            and attention_accel == "off" and nodes.get(TARA_NODE) and nodes.get(BINDING_NODE)):
        wf["224"] = {
            "inputs": {"model": active_model_ref, "motion_video_index": 1,
                       "strength": 2.0, "window_seconds": 0.2,
                       "falloff_seconds": 0.25, "max_penalty": 6.0},
            "class_type": TARA_NODE,
            "_meta": {"title": "TARA native motion alignment"},
        }
        active_model_ref = ["224", 0]
        wf["225"] = {
            "inputs": {
                "model": active_model_ref,
                "enabled": True,
                "picture_index": primary,
                "reference_strength": float(ref_binding_strength),
                "other_reference_strength": 1.0,
            },
            "class_type": BINDING_NODE,
            "_meta": {"title": f"Boost character reference P{primary}"},
        }
        active_model_ref = ["225", 0]

    ctrl_vid = str(control_video_comfy_name or "").strip()
    if fun_controlnet_patch.strip() and ctrl_vid:
        wf["235"] = {
            "inputs": {"name": fun_controlnet_patch.strip()},
            "class_type": "ModelPatchLoader",
            "_meta": {"title": "Load H3 FunControlNet Patch"},
        }
        wf["236"] = {
            "inputs": {
                "video": ctrl_vid,
                "force_rate": 24,
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": min(int(frames), 240),
                "skip_first_frames": 0,
                "select_every_nth": 1,
                "format": "None",
            },
            "class_type": "VHS_LoadVideo",
            "_meta": {"title": "Load 3D Control Pass Video"},
        }
        wf["237"] = {
            "inputs": {
                "model": active_model_ref,
                "model_patch": ["235", 0],
                "vae": ["11", 0],
                "strength": float(fun_controlnet_strength),
                "start_percent": 0.0,
                "end_percent": 0.9,
                "control_video": ["236", 0],
            },
            "class_type": "MiniMaxH3FunControlNetApply",
            "_meta": {"title": "Apply 3D Depth/Normal ControlNet"},
        }
        active_model_ref = ["237", 0]

    active_model_ref = _apply_h3_perf_and_vram_nodes(
        wf,
        active_model_ref,
        vae_mode=vae_mode,
        low_vram_mode=low_vram_mode,
        attention_accel=attention_accel,
        diffusion_cache=diffusion_cache,
        free_vram_before_vae=free_vram_before_vae,
        torch_compile=torch_compile,
        capabilities=capabilities,
    )

    wf["132"]["inputs"]["filename_prefix"] = f"MusicVideoStudio/{job_id}/clip_{idx:02d}_lastframe"
    wf["133"]["inputs"]["filename_prefix"] = f"MusicVideoStudio/{job_id}/clip_{idx:02d}_24fps"

    if audio_mode in ("native_lock", "pixaroma"):
        if not audio_comfy_name:
            raise ValueError("audio_comfy_name is required for audio-locked modes")
        wf["200"] = {
            "inputs": {"audio": audio_comfy_name},
            "class_type": "LoadAudio",
            "_meta": {"title": "Load Audio Slice"},
        }
        if audio_mode == "native_lock":
            wf["201"] = {
                "inputs": {
                    "model": active_model_ref,
                    "av_latent": ["104", 1],
                    "audio_vae": ["24", 0],
                    "audio": ["200", 0],
                },
                "class_type": "MiniMaxH3NativeAudioLock",
                "_meta": {"title": "MiniMax H3 Native Exact-Audio Lock"},
            }
        else:
            wf["201"] = {
                "inputs": {
                    "model": active_model_ref,
                    "latent": ["104", 1],
                    "audio_vae": ["24", 0],
                    "track": ["200", 0],
                },
                "class_type": "PixaromaH3AudioSync",
                "_meta": {"title": "H3 Audio Sync Pixaroma"},
            }
        wf["9"]["inputs"]["model"] = ["201", 0]
        wf["16"]["inputs"]["model"] = ["201", 0]
        wf["14"]["inputs"]["latent_image"] = ["201", 1]
        wf["91"]["inputs"]["audio"] = ["201", 2]
        wf.pop("23", None)
    else:
        wf["9"]["inputs"]["model"] = active_model_ref
        wf["16"]["inputs"]["model"] = active_model_ref

    cinema.decode(wf, pi, steppe)
    return wf


def build_relayvsr_workflow(video_comfy_name: str, job_id: str, crf: float = 18.0, chunk_len: int = 16) -> dict[str, Any]:
    return {
        "1": {
            "inputs": {"file": video_comfy_name},
            "class_type": "LoadVideo",
            "_meta": {"title": "Load Complete Video"},
        },
        "2": {
            "inputs": {
                "bundle": "RelayVSR_X2",
                "dtype": "bf16",
                "offload": True,
                "path": "",
            },
            "class_type": "RelayVSRModelLoader",
            "_meta": {"title": "Load RelayVSR X2"},
        },
        "3": {
            "inputs": {
                "model": ["2", 0],
                "video": ["1", 0],
                "upscale_width": 0,
                "sr_ratio": 2,
                "chunk_len": max(8, min(32, int(chunk_len))),
                "seed": 424242,
                "chunk_overlap": 4,
                "spatial_grid_cols": 1,
                "spatial_grid_rows": 1,
                "spatial_overlap": 64,
                "codec": "h264",
                "crf": float(crf),
                "preset": "medium",
                "filename_prefix": f"MusicVideoStudio/{job_id}/upscaled_2x",
            },
            "class_type": "RelayVSRUpscaleStreaming",
            "_meta": {"title": "RelayVSR 2x Streaming Upscale"},
        },
    }


def build_rife_postproc_workflow(video_comfy_name: str, job_id: str, idx: int, use_rife_opt: bool = False) -> dict[str, Any]:
    if use_rife_opt:
        rife_node: dict[str, Any] = {
            "inputs": {
                "ckpt_name": "rife49.pth",
                "frames": ["1", 0],
                "multiplier": 2,
                "scale_factor": 1.0,
                "ensemble": True,
                "clear_cache_after_n_frames": 10,
            },
            "class_type": "RIFE_VFI_Opt",
            "_meta": {"title": "RIFE 2x Opt (24 -> 48 fps)"},
        }
    else:
        rife_node = {
            "inputs": {
                "ckpt_name": "rife49.pth",
                "clear_cache_after_n_frames": 10,
                "multiplier": 2,
                "fast_mode": True,
                "ensemble": True,
                "scale_factor": 1,
                "dtype": "float32",
                "torch_compile": False,
                "batch_size": 1,
                "frames": ["1", 0],
            },
            "class_type": "RIFE VFI",
            "_meta": {"title": "RIFE 2x (24 -> 48 fps)"},
        }
    return {
        "1": {
            "inputs": {
                "video": video_comfy_name,
                "force_rate": 0,
                "custom_width": 0,
                "custom_height": 0,
                "frame_load_cap": 0,
                "skip_first_frames": 0,
                "select_every_nth": 1,
                "format": "None",
            },
            "class_type": "VHS_LoadVideo",
            "_meta": {"title": "Load 24fps Clip"},
        },
        "2": rife_node,
        "3": {
            "inputs": {
                "upscale_method": "lanczos",
                "scale_by": 1.5,
                "image": ["2", 0],
            },
            "class_type": "ImageScaleBy",
            "_meta": {"title": "Scale 1.5x (lanczos)"},
        },
        "4": {
            "inputs": {
                "frame_rate": 48,
                "loop_count": 0,
                "filename_prefix": f"MusicVideoStudio/{job_id}/postproc_48fps_{idx:02d}",
                "format": "video/h264-mp4",
                "pix_fmt": "yuv420p",
                "crf": 17,
                "save_metadata": False,
                "trim_to_audio": False,
                "pingpong": False,
                "save_output": True,
                "images": ["3", 0],
                "audio": ["1", 2],
            },
            "class_type": "VHS_VideoCombine",
            "_meta": {"title": "Save 48fps Upscaled Clip"},
        },
    }


def queue_and_wait(
    comfy_url: str,
    workflow: dict[str, Any],
    label: str,
    log_fn: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    timeout_sec: float = CLIP_TIMEOUT_SEC,
) -> dict[str, Any]:
    base = comfy_url.rstrip("/")
    client_id = uuid.uuid4().hex
    payload = json.dumps({"prompt": workflow, "client_id": client_id}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/prompt",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            res = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ComfyUI /prompt rejected ({e.code}): {err_body}") from e

    if res.get("node_errors"):
        raise RuntimeError(f"ComfyUI node_errors: {json.dumps(res['node_errors'])[:1200]}")

    prompt_id = res["prompt_id"]
    log_fn(f"[{label}] Queued prompt {prompt_id[:8]}...")
    t0 = time.time()
    last_log = 0.0
    missing_from_queue = 0

    while True:
        if cancel_event and cancel_event.is_set():
            interrupt_comfy(base)
            raise InterruptedError(f"[{label}] Cancelled by user")

        time.sleep(POLL_INTERVAL_SEC)
        elapsed = time.time() - t0
        if elapsed > timeout_sec:
            raise TimeoutError(f"[{label}] Timed out after {elapsed:.1f}s")

        try:
            with urllib.request.urlopen(f"{base}/history/{prompt_id}", timeout=60) as resp:
                hist = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            log_fn(f"[{label}] Transient poll error ({e}); retrying...")
            continue

        if prompt_id in hist:
            item = hist[prompt_id]
            status = item.get("status", {})
            status_str = status.get("status_str")
            completed = status.get("completed", False)
            if status_str == "error":
                msgs = status.get("messages", [])
                errors = [msg[1] for msg in msgs if len(msg)>1 and msg[0]=="execution_error" and isinstance(msg[1],dict)]
                msg_dump = json.dumps(msgs)
                if errors:
                    last = errors[-1]
                    detail = str(last.get("exception_message",""))
                    if detail:
                        msg_dump = f"{last.get('node_type','Node')} · {detail.strip()}"
                if (cancel_event and cancel_event.is_set()) or "execution_interrupted" in msg_dump:
                    raise InterruptedError(f"[{label}] Cancelled by user")
                raise RuntimeError(f"[{label}] ComfyUI error: {msg_dump[:1200]}")
            if completed or status_str == "success":
                log_fn(f"[{label}] Completed in {elapsed:.1f}s")
                return item

        # Verify prompt is still in ComfyUI's running/pending queue
        try:
            with urllib.request.urlopen(f"{base}/queue", timeout=20) as resp:
                q = json.loads(resp.read().decode("utf-8"))
            active_ids = {
                item[1]
                for item in (q.get("queue_running", []) + q.get("queue_pending", []))
                if isinstance(item, list) and len(item) > 1
            }
            if prompt_id in active_ids:
                missing_from_queue = 0
            elif elapsed >= 10.0:
                missing_from_queue += 1
                if missing_from_queue >= 3:
                    raise PromptLostError(
                        f"[{label}] Prompt {prompt_id[:8]} disappeared from ComfyUI queue (server may have restarted)."
                    )
        except PromptLostError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError):
            pass

        if elapsed - last_log >= 25.0:
            last_log = elapsed
            log_fn(f"[{label}] Rendering on ComfyUI... ({elapsed:.0f}s)")


def download_comfy_file(comfy_url: str, entry: dict[str, Any], dest: Path) -> None:
    params = urllib.parse.urlencode(
        {
            "filename": entry["filename"],
            "subfolder": entry.get("subfolder", ""),
            "type": entry.get("type", "output"),
        }
    )
    url = f"{comfy_url.rstrip('/')}/view?{params}"
    with urllib.request.urlopen(url, timeout=300) as resp:
        dest.write_bytes(resp.read())


def extract_first_video(node_out: dict[str, Any]) -> dict[str, Any] | None:
    for key in ("gifs", "videos", "files", "images"):
        items = node_out.get(key)
        if items and isinstance(items, list) and isinstance(items[0], dict) and "filename" in items[0]:
            return items[0]
    return None


def parse_relayvsr_output(history_item: dict[str, Any]) -> dict[str, Any] | None:
    outputs = history_item.get("outputs", {})
    node_out = outputs.get("3", {})
    direct = extract_first_video(node_out)
    if direct:
        return direct

    # RelayVSRUpscaleStreaming returns STRING filename(s); check common ComfyUI output wrappers
    candidates: list[str] = []
    for key in ("text", "string", "filename", "result", "ui"):
        val = node_out.get(key)
        if isinstance(val, str):
            candidates.append(val)
        elif isinstance(val, list):
            for x in val:
                if isinstance(x, str):
                    candidates.append(x)
                elif isinstance(x, dict) and "filename" in x:
                    return x

    for raw in candidates:
        clean = raw.replace("\\", "/")
        if "/output/" in clean:
            rel = clean.split("/output/", 1)[1]
        elif clean.startswith("output/"):
            rel = clean[len("output/") :]
        else:
            rel = clean.lstrip("/")
        p = Path(rel)
        return {
            "filename": p.name,
            "subfolder": "" if str(p.parent) in ("", ".") else p.parent.as_posix(),
            "type": "output",
        }
    return None


def _extract_preview_text(history_item: dict[str, Any], node_id: str) -> str:
    node_out = history_item.get("outputs", {}).get(node_id, {})
    for key in ("text", "string", "result"):
        val = node_out.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, list):
            parts = [str(x).strip() for x in val if isinstance(x, (str, int, float)) and str(x).strip()]
            if parts:
                return "\n".join(parts)
    ui = node_out.get("ui")
    if isinstance(ui, dict):
        for key in ("text", "string"):
            val = ui.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, list):
                parts = [str(x).strip() for x in val if str(x).strip()]
                if parts:
                    return "\n".join(parts)
    return ""


def build_vlm_describe_workflow(image_comfy_name: str, clip_name: str, clip_type: str) -> dict[str, Any]:
    return {
        "1": {
            "inputs": {"image": image_comfy_name},
            "class_type": "LoadImage",
            "_meta": {"title": "Load Reference Image"},
        },
        "2": {
            "inputs": {"clip_name": clip_name, "type": clip_type, "device": "default"},
            "class_type": "CLIPLoader",
            "_meta": {"title": "Load VLM Text Encoder"},
        },
        "3": {
            "inputs": {
                "clip": ["2", 0],
                "request": VLM_REFERENCE_REQUEST,
                "tokens_per_image": 384,
                "max_image_side": 1024,
                "ref_image_1": ["1", 0],
            },
            "class_type": "BFSH3DescribeReferences",
            "_meta": {"title": "Describe Reference Image"},
        },
        "4": {
            "inputs": {"source": ["3", 1]},
            "class_type": "PreviewAny",
            "_meta": {"title": "Preview Reference Description"},
        },
    }


def build_whisper_workflow(audio_comfy_name: str, job_id: str) -> dict[str, Any]:
    return {
        "1": {
            "inputs": {"audio": audio_comfy_name},
            "class_type": "LoadAudio",
            "_meta": {"title": "Load Song Audio"},
        },
        "2": {
            "inputs": {
                "audio": ["1", 0],
                "model": "turbo",
                "task": "transcribe",
                "source_language": "auto",
                "timestamps": "segment",
                "precision": "fp16",
                "beam_size": 5,
                "temperature": 0.0,
                "temperature_fallbacks": "0.0,0.2,0.4,0.6,0.8,1.0",
                "condition_on_previous_text": False,
                "compression_ratio_threshold": 2.4,
                "logprob_threshold": -1.0,
                "no_speech_threshold": 0.6,
                "initial_prompt": "",
                "save_srt_file": False,
                "output_filename_prefix": f"mvs_{job_id}_lyrics",
                "output_dir": "",
            },
            "class_type": "TSWhisper",
            "_meta": {"title": "Transcribe Song Lyrics"},
        },
        "3": {
            "inputs": {"source": ["2", 0]},
            "class_type": "PreviewAny",
            "_meta": {"title": "Preview SRT Lyrics"},
        },
    }


def _normalize_openai_base(base_url: str) -> str:
    url = (base_url or DEFAULT_LLM_URL).strip().rstrip("/")
    if not url:
        url = DEFAULT_LLM_URL
    if not re.match(r"^https?://", url, re.IGNORECASE):
        url = f"http://{url}"
    if not url.lower().endswith("/v1"):
        url = f"{url}/v1"
    return url


def _llm_request(url, data=None, method=None):
    """Send the optional key only to the explicitly configured backend and never on a redirect."""
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme not in ("https", "http") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or chr(92) in url or any(c.isspace() for c in url)):
        raise ValueError("Use an HTTP(S) server address without credentials or query parameters.")
    req = urllib.request.Request(url, data=data, headers={"Content-Type":"application/json"}, method=method)
    trusted = os.getenv("STUDIO_LLM_URL", "").strip()
    secret = _LLM_SECRET
    if secret and trusted and url in {_normalize_openai_base(trusted)+path for path in ("/models","/chat/completions")}:
        if parts.scheme != "https" and parts.hostname not in ("localhost","127.0.0.1","::1"):
            raise ValueError("Use HTTPS for authenticated non-loopback AI services.")
        req.add_unredirected_header("Authorization", "Bearer " + secret)
    return req


def fetch_openai_models(base_url: str, api_key: str = "") -> dict[str, Any]:
    base = _normalize_openai_base(base_url)
    req = _llm_request(f"{base}/models", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        raw_list = data.get("data") or data.get("models") or []
        models = []
        for item in raw_list:
            if isinstance(item, str):
                models.append(item)
            elif isinstance(item, dict):
                name = item.get("id") or item.get("name") or item.get("model")
                if name:
                    models.append(str(name))
        return {"ok": True, "base_url": base, "models": models}
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")[:200]
        return {"ok": False, "base_url": base, "models": [], "error": f"HTTP {e.code}: {err_body}"}
    except Exception as e:
        return {"ok": False, "base_url": base, "models": [], "error": str(e)}


def describe_image_openai(
    image_path: Path,
    base_url: str,
    model: str,
    api_key: str = "",
    preserve_nsfw: bool = True,
) -> str:
    base = _normalize_openai_base(base_url)
    mime, _ = mimetypes.guess_type(str(image_path))
    mime = mime or "image/png"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    data_url = f"data:{mime};base64,{b64}"

    sys_msg = (
        "You are a adult-cinema visual reference captioner for local MiniMax-H3 video generation. "
        "Describe ONLY what is visibly present literally and objectively. Match visible clothing and accessories exactly."
        if preserve_nsfw
        else "You are an objective visual trait extractor for MiniMax-H3 video reference locking. Describe ONLY visible traits concisely."
    )

    payload = {
        "model": model.strip(),
        "temperature": 0.2,
        "max_tokens": 512,
        "messages": [
            {"role": "system", "content": sys_msg},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": VLM_REFERENCE_REQUEST},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
    }
    req = _llm_request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    content = data["choices"][0]["message"]["content"]
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("OpenAI-compatible VLM returned empty description")
    return content.strip()


def plan_story_beats_openai(
    story_prompt: str,
    timeline: list[dict[str, Any]],
    image_descriptions: list[str] | None,
    base_url: str,
    model: str,
    api_key: str = "",
    preserve_nsfw: bool = True,
    nsfw_mode: bool = False,
) -> list[str]:
    total = len(timeline)
    if total <= 0 or not story_prompt.strip():
        return [""] * max(0, total)

    base = _normalize_openai_base(base_url)
    descs = image_descriptions or []
    desc_block = "\n".join(f"Image #{i + 1}: {d}" for i, d in enumerate(descs) if d.strip()) or "See <Picture 1>."
    clip_summary = "\n".join(
        f"- Clip {c['idx']}: start={c['start_sec']:.1f}s, dur={c['dur_sec']:.1f}s, "
        f"energy={c.get('energy', 0.5):.2f}, image=#{int(c.get('image_index', 0)) + 1}, "
        f"lyrics={(c.get('lyrics') or 'instrumental')[:90]}"
        + (f", cutaway={bool(c.get('cutaway'))}, fixed action={json.dumps(c.get('board_action',''), ensure_ascii=False)}"
           if nsfw_mode else "")
        for c in timeline
    )

    sys_msg = (
        "You are a music-video narrative director planning sequential clip beats for MiniMax-H3 video generation. "
        f"Break the user's overall story direction into EXACTLY {total} sequential 1-2 sentence visual action beats "
        "(Clip 1 opening -> rising progression/climax -> final clip resolution). "
        "HARD RULES: "
        "1) Preserve <Subject 1>'s exact identity, hair, glasses, tattoos, and state of dress "
        f"({'change clothing only when the story calls for it' if preserve_nsfw else 'stay visually consistent'}). "
        "2) On clips that have lyrics, keep <Subject 1>'s face visible to camera so lip-sync stays clear. "
        f"3) Return ONLY a raw JSON array of {total} strings (no markdown code fences, no extra keys)."
    )
    if nsfw_mode:
        sys_msg += ADULT_WRITER + " Copy fixed actions verbatim into their slots. Fill only empty slots."
    user_msg = (
        f"STORY DIRECTION:\n{story_prompt.strip()}\n\n"
        f"LOCKED REFERENCE IMAGES:\n{desc_block}\n\n"
        f"TIMELINE ({total} clips):\n{clip_summary}"
    )
    payload = {
        "model": model.strip(),
        "temperature": 0.35,
        "max_tokens": min(2400, max(512, total * 85)),
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
    }
    req = _llm_request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    raw_content = _strip_reasoning_tags(str(data["choices"][0]["message"]["content"] or ""))
    raw_clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_content.strip(), flags=re.IGNORECASE).strip()

    parsed: list[str] = []
    match = re.search(r"\[.*\]", raw_clean, flags=re.DOTALL)
    if match:
        try:
            arr = json.loads(match.group(0))
            if isinstance(arr, list):
                parsed = [" ".join(str(x).split()) for x in arr if str(x).strip()]
        except Exception:
            parsed = []

    if not parsed or (nsfw_mode and len(parsed) != total):
        return split_story_beats_deterministic(story_prompt, total)
    if len(parsed) < total:
        parsed.extend([parsed[-1]] * (total - len(parsed)))
    return parsed[:total]


def refine_clip_prompt_openai(
    deterministic_prompt: str,
    image_description: str,
    clip_lyrics: str,
    base_url: str,
    model: str,
    api_key: str = "",
    preserve_nsfw: bool = True,
    story_prompt: str = "",
    story_beat: str = "",
    nsfw_mode: bool = False,
) -> str:
    base = _normalize_openai_base(base_url)
    clean_lyrics = " ".join(clip_lyrics.strip().split())
    sys_msg = (
        "You are a MiniMax-H3 Context-IR Prompt Refiner. "
        "Rewrite the prompt to maximize cinematic flow, story progression, and accurate lip-sync while strictly keeping all 6 section headers "
        "(subject_definitions, summary, retention_analysis, detailed_description, overall_soundscape, non_diegetic_music). "
        "HARD RULES: "
        "1) Preserve the numbered Picture and Subject assignments exactly. Only the designated face reference defines the lead. "
        "2) Never change the character's identity, hair, glasses, tattoos, setting, or state of dress; "
        f"{'match the visible clothing. ' if preserve_nsfw else ''}"
        "3) If a Story Beat / Story Direction is given, weave that exact narrative progression into summary and detailed_description. "
        "4) If <d>[English] ...</d> is present, preserve that exact <d>[English] ...</d> tag verbatim for lip-sync. "
        "Output ONLY the raw 6-section plain text, no markdown fences."
    )
    if nsfw_mode:
        sys_msg += ADULT_WRITER
    story_block = ""
    if story_beat.strip() or story_prompt.strip():
        story_block = (
            f"OVERALL STORY DIRECTION: {story_prompt.strip() or 'Follow beat'}\n"
            f"THIS CLIP'S STORY BEAT: {story_beat.strip() or story_prompt.strip()}\n\n"
        )
    user_msg = (
        f"LOCKED REFERENCE DESCRIPTION:\n{image_description or 'None'}\n\n"
        f"{story_block}"
        f"REQUIRED LYRICS TAG: {f'<d>[English] {clean_lyrics}</d>' if clean_lyrics else 'Instrumental / none'}\n\n"
        f"REFINE THIS PROMPT:\n{deterministic_prompt}"
    )
    payload = {
        "model": model.strip(),
        "temperature": 0.25,
        "max_tokens": 900,
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ],
    }
    req = _llm_request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    refined = _strip_reasoning_tags(str(data["choices"][0]["message"]["content"] or ""))
    required_headers = (
        "subject_definitions:",
        "summary:",
        "retention_analysis:",
        "detailed_description:",
        "overall_soundscape:",
        "non_diegetic_music:",
    )
    if not all(h in refined for h in required_headers):
        return deterministic_prompt
    if clean_lyrics and "<d>" not in refined:
        return deterministic_prompt
    return refined


def describe_reference_image(
    image_path: Path,
    comfy_url: str,
    job_id: str,
    img_idx: int,
    prompt_ai_mode: str = "comfy_vlm",
    llm_base_url: str = DEFAULT_LLM_URL,
    llm_model: str = "",
    llm_api_key: str = "",
    preserve_nsfw: bool = True,
    log_fn: Callable[[str], None] = print,
    cancel_event: threading.Event | None = None,
) -> str:
    if prompt_ai_mode == "off":
        return ""

    if prompt_ai_mode == "openai_vlm" and llm_base_url.strip() and llm_model.strip():
        try:
            log_fn(f"Analyzing reference image #{img_idx + 1} via local AI ({llm_model})...")
            desc = describe_image_openai(
                image_path=image_path,
                base_url=llm_base_url,
                model=llm_model,
                api_key=llm_api_key,
                preserve_nsfw=preserve_nsfw,
            )
            log_fn(f"Local AI description #{img_idx + 1}: {desc}")
            return desc
        except Exception as e:
            log_fn(f"Local AI vision failed ({e}); falling back to ComfyUI VLM...")

    up_name = upload_to_comfy(comfy_url, image_path, f"mvs_{job_id}_vlm_{img_idx:02d}{image_path.suffix.lower()}")
    candidates = [
        ("qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "minimax"),
    ]
    if vision_model := os.environ.get("STUDIO_VISION_MODEL", "").strip():
        candidates.insert(0, (vision_model, "qwen_image"))
    for clip_name, clip_type in candidates:
        try:
            log_fn(f"Analyzing reference image #{img_idx + 1} with ComfyUI VLM ({clip_name})...")
            wf = build_vlm_describe_workflow(up_name, clip_name, clip_type)
            hist = queue_and_wait(
                comfy_url,
                wf,
                f"VLM Describe #{img_idx + 1}",
                log_fn,
                cancel_event=cancel_event,
                timeout_sec=240.0,
            )
            txt = _extract_preview_text(hist, "4")
            if txt:
                log_fn(f"VLM description #{img_idx + 1}: {txt}")
                return txt
        except InterruptedError:
            raise
        except Exception as e:
            log_fn(f"VLM candidate {clip_name} failed ({e}); trying fallback...")
    return ""


def transcribe_audio_with_whisper(
    audio_path: Path,
    comfy_url: str,
    job_id: str,
    log_fn: Callable[[str], None] = print,
    cancel_event: threading.Event | None = None,
) -> list[dict[str, Any]]:
    try:
        log_fn("Transcribing song lyrics via ComfyUI Whisper (TSWhisper) for lip-sync...")
        up_audio = upload_to_comfy(comfy_url, audio_path, f"mvs_{job_id}_full{audio_path.suffix.lower()}")
        wf = build_whisper_workflow(up_audio, job_id)
        hist = queue_and_wait(
            comfy_url,
            wf,
            "Whisper Lyrics",
            log_fn,
            cancel_event=cancel_event,
            timeout_sec=300.0,
        )
        srt_text = _extract_preview_text(hist, "3")
        segments = parse_srt_segments(srt_text)
        log_fn(f"Whisper transcribed {len(segments)} lyric segment(s).")
        return segments
    except InterruptedError:
        raise
    except Exception as e:
        log_fn(f"Whisper transcription unavailable ({e}); proceeding with audio-lock lip-sync.")
        return []


def extract_tail_frames_video(clip_mp4: Path, out_tail_mp4: Path, num_frames: int = 5) -> bool:
    """Extract the last `num_frames` frames of a 24fps clip into a clean lossless/near-lossless MP4 for momentum chaining."""
    probe = ffprobe_info(clip_mp4)
    if not probe:
        return False
    vstream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), None)
    if not vstream:
        return False
    nb_raw = vstream.get("nb_frames")
    if nb_raw and str(nb_raw).isdigit():
        total_f = int(nb_raw)
    else:
        dur = float(probe.get("format", {}).get("duration") or 0.0)
        total_f = max(1, int(round(dur * FPS)))
    if total_f < max(2, num_frames):
        return False
    start_idx = max(0, total_f - num_frames)
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-v",
            "error",
            "-i",
            str(clip_mp4),
            "-vf",
            f"select=gte(n\\,{start_idx}),setpts=PTS-STARTPTS",
            "-r",
            str(FPS),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "14",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(out_tail_mp4),
        ],
        check=True,
    )
    return ffprobe_info(out_tail_mp4) is not None


def generate_clips(
    job_dir: Path,
    image_paths: list[Path],
    timeline: list[dict[str, Any]],
    comfy_url: str,
    aspect_ratio: str,
    keep_workflow_loras: bool,
    log_fn: Callable[[str], None],
    on_clip_done: Callable[[int, dict[str, Any]], None],
    cancel_event: threading.Event | None = None,
    custom_loras: list[dict[str, Any]] | None = None,
    unet_model: str = "",
    character_ref_paths: list[Path] | None = None,
    ref_image_size: str = "match",
    motion_ref_path: Path | None = None,
    chain_frames: int = 5,
    ref_binding_strength: float = 1.0,
    fun_controlnet_patch: str = "",
    fun_controlnet_strength: float = 0.85,
    control_video_path: Path | None = None,
    director_options=None,
    prepare_clip=None,
) -> str:
    import director
    import storyboard
    options = director_options or director.Options(warm=False)
    first_size = None
    slices_dir = job_dir / "audio_slices"
    clips_dir = job_dir / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    template = json.loads(FAST_WORKFLOW_PATH.read_text(encoding="utf-8"))
    job_id = job_dir.name

    if not options.warm:
        release_idle_cache(comfy_url, log_fn)
    else:
        log_fn("Keeping ComfyUI model cache warm between jobs.")
    caps_raw = fetch_comfy_capabilities(comfy_url)
    caps = caps_raw if caps_raw.get("ok") else None
    requested = options.sampling
    has_guides = any(c.get("timed_guides") for c in timeline)
    if requested == cinema.PI or options.steppe or has_guides:
        cinema.require(cinema.capabilities(comfy_url),requested,options.steppe,has_guides)
    if requested == cinema.PI:
        log_fn("pi-H3 1.5 · FL2VA · Euler · 4 steps · creative LoRAs off. Reference shots are experimental.")
    if options.steppe:
        log_fn("Steppe H3 2× spatial · native 24 fps · automatic tiling before FP16 decode.")
    turbo = requested == "ref2v_4step"
    if turbo and (not caps or caps.get("turbo_loras", {}).get("ref2v_4step") != TURBO_4STEP_REF2V_LORA):
        raise RuntimeError(f"Four-step Ref2V needs {TURBO_4STEP_REF2V_LORA} on ComfyUI. Check the LoRA list.")
    unet_model, custom_loras = sampling_inputs(requested, unet_model, custom_loras)
    if turbo:
        log_fn(f"Ref2V · {TURBO_4STEP_REF2V_LORA} × 1.0 · {unet_model}")
    log_fn(f"{cinema.LABELS[requested]} · {guard.profile(requested)['steps']} steps · 0.44 MP · frame checks enabled.")

    def _upload_all_refs() -> tuple[list[str], list[str], str | None, str | None]:
        refs: list[str] = []
        used = {c["image_index"] for c in timeline if c["start_source"]=="image"}
        if turbo and not character_ref_paths:
            used.update(c["image_index"] for c in timeline)
        used.update(c["end_image"] for c in timeline if c.get("end_image") is not None)
        used.update(g["image"] for c in timeline for g in c.get("timed_guides", []))
        for idx_img, img_p in enumerate(image_paths):
            if idx_img not in used:
                refs.append("")
                continue
            up_name = upload_to_comfy(comfy_url, img_p, f"mvs_{job_id}_ref_{idx_img:02d}{img_p.suffix.lower()}")
            refs.append(up_name)
        char_refs: list[str] = []
        for idx_cr, cr_p in enumerate((character_ref_paths or [])[:4]):
            up_name = upload_to_comfy(comfy_url, cr_p, f"mvs_{job_id}_charref_{idx_cr:02d}{cr_p.suffix.lower()}")
            char_refs.append(up_name)
        m_ref: str | None = None
        if motion_ref_path and motion_ref_path.exists():
            m_ref = upload_to_comfy(comfy_url, motion_ref_path, f"mvs_{job_id}_motion{motion_ref_path.suffix.lower()}")
        c_ref: str | None = None
        if control_video_path and control_video_path.exists():
            c_ref = upload_to_comfy(comfy_url, control_video_path, f"mvs_{job_id}_ctrl{control_video_path.suffix.lower()}")
        return refs, char_refs, m_ref, c_ref

    uploaded_images, uploaded_char_refs, uploaded_motion_ref, uploaded_ctrl_vid = _upload_all_refs()
    log_fn(
        f"Uploaded {sum(bool(u) for u in uploaded_images)} scene image(s)"
        + (f", {len(uploaded_char_refs)} character ref(s)" if uploaded_char_refs else "")
        + (", 1 motion ref video" if uploaded_motion_ref else "")
        + (", 1 ControlNet pass video" if uploaded_ctrl_vid else "")
        + " to ComfyUI."
    )

    motion_frames = _motion_frames_at_24(motion_ref_path) if uploaded_motion_ref else 0
    binding_requested = bool(uploaded_char_refs and abs(float(ref_binding_strength)-1.0) > 0.01)
    binding_disabled = False
    audio_mode: str | None = None
    state_file = clips_dir / "audio_mode.txt"
    if state_file.exists():
        audio_mode = state_file.read_text(encoding="utf-8").strip() or None

    for spec in timeline:
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("Job cancelled by user")

        idx = spec["idx"]
        out_24 = clips_dir / f"clip_{idx:02d}_24fps.mp4"
        out_last = clips_dir / f"clip_{idx:02d}_lastframe.png"
        out_tail = clips_dir / f"clip_{idx:02d}_tail5.mp4"
        out_thumb = clips_dir / f"clip_{idx:02d}_thumb.jpg"

        related = [out_last]
        if chain_frames >= 5 or out_tail.exists():
            related.append(out_tail)
        cached = ffprobe_info(out_24) if not spec.get('needs_render') and guard.verified(out_24, *related) else None
        if out_24.exists() and not cached:
            log_fn(f"[Clip {idx:02d}] Replacing an unchecked or modified clip with a fresh render.")
        if cached and out_last.exists() and out_last.stat().st_size > 1024:
            stream = next(s for s in cached["streams"] if s["codec_type"]=="video")
            first_size = first_size or (stream["width"], stream["height"])
            log_fn(f"[Clip {idx:02d}/{len(timeline)}] Verified clip found, skipping.")
            on_clip_done(
                idx,
                {
                    "clip_file": out_24.name,
                    "lastframe": out_last.name,
                    "thumb": out_thumb.name if out_thumb.exists() else None,
                    "chain_frames_used": int(spec.get("chain_frames_used") or 1),
                    "skipped": True, "clean_check": guard.VERSION,
                },
            )
            continue

        start_img_name: str | None = None
        start_vid_name: str | None = None
        if spec["start_source"] == "ref_only":
            log_fn(f"[Clip {idx:02d}] Generating from locked character reference sheet (no start grid).")
        elif spec["start_source"] == "image":
            start_img_name = uploaded_images[spec["image_index"] % len(uploaded_images)]
            spec["chain_frames_used"] = 0
        else:
            prev_tail = clips_dir / f"clip_{idx - 1:02d}_tail5.mp4"
            prev_last = clips_dir / f"clip_{idx - 1:02d}_lastframe.png"
            if spec.get("overlap", chain_frames) >= 5 and prev_tail.exists() and ffprobe_info(prev_tail):
                log_fn(f"[Clip {idx:02d}] Chaining 5-frame momentum from Clip {idx - 1:02d} tail.")
                start_vid_name = upload_to_comfy(comfy_url, prev_tail, f"mvs_{job_id}_clip_{idx:02d}_tail5.mp4")
                spec["chain_frames_used"] = 5
            else:
                if not prev_last.exists():
                    raise FileNotFoundError(f"Missing previous lastframe for Clip {idx:02d}: {prev_last}")
                log_fn(f"[Clip {idx:02d}] Chaining from Clip {idx - 1:02d} captured lastframe.")
                start_img_name = upload_to_comfy(comfy_url, prev_last, f"mvs_{job_id}_clip_{idx:02d}_start.png")
                spec["chain_frames_used"] = 1

        modes_to_try = (["native_lock"] if options.sync_vocals else
                        [audio_mode] if audio_mode else ["native_lock", "pixaroma", "none"])
        wav_path = slices_dir / f"clip_{idx:02d}.wav"
        audio_comfy_name: str | None = None
        if any(m != "none" for m in modes_to_try):
            try:
                audio_comfy_name = upload_to_comfy(comfy_url, wav_path, f"mvs_{job_id}_clip_{idx:02d}.wav")
            except Exception as e:
                if options.sync_vocals:
                    raise RuntimeError(f"Clip {idx}: strict lip-sync needs its audio guide. Check ComfyUI and resume.") from e
                log_fn(f"[Clip {idx:02d}] Audio slice upload failed ({e}); falling back to unlocked I2V.")
                modes_to_try = ["none"]

        if prepare_clip:
            prepare_clip(spec)
        storyboard.approve(spec)
        sampling = requested
        log_fn(f"[Clip {idx:02d}] {cinema.LABELS[sampling]} · 0.44 MP · {guard.profile(sampling)['steps']} steps · "
               f"{len(spec.get('timed_guides', []))} timed guides.")
        tmp_clip = out_24.with_suffix(".partial.mp4")
        tmp_last = out_last.with_suffix(".partial.png")
        retried_grid = False
        t0 = time.time()
        history_item = None
        used_mode = None
        last_err: Exception | None = None

        retried_memory = False
        for mode in modes_to_try:
            for attempt in range(3):
                try:
                    profile = guard.profile(sampling)
                    refs = uploaded_char_refs
                    if sampling == "ref2v_4step" and not refs and not uploaded_motion_ref:
                        # Use the scene as native Picture 1 as well as keeping the start/tail anchor.
                        refs = [uploaded_images[spec["image_index"]]]
                    wf = build_fast_h3_workflow(
                        template=template,
                        spec={**spec, "guide_files":[(g["frame"], uploaded_images[g["image"]])
                                                     for g in spec.get("timed_guides", [])],
                              "end_comfy_name":uploaded_images[spec["end_image"]]
                              if spec.get("end_image") is not None else None},
                        start_image_comfy_name=start_img_name,
                        audio_comfy_name=audio_comfy_name if mode != "none" else None,
                        audio_mode=mode,
                        aspect_ratio=aspect_ratio,
                        **profile,
                        job_id=job_id,
                        steppe=options.steppe,
                        keep_workflow_loras=keep_workflow_loras and not turbo and requested != cinema.PI,
                        custom_loras=custom_loras,
                        unet_model=unet_model,
                        character_ref_comfy_names=refs,
                        ref_image_size=ref_image_size,
                        motion_ref_comfy_name=uploaded_motion_ref,
                        start_video_comfy_name=start_vid_name,
                        ref_binding_strength=1.0 if binding_disabled or not uploaded_char_refs else ref_binding_strength,
                        motion_frames_at_24=motion_frames,
                        fun_controlnet_patch=fun_controlnet_patch,
                        fun_controlnet_strength=fun_controlnet_strength,
                        control_video_comfy_name=uploaded_ctrl_vid,
                        capabilities=caps,
                    )
                    guard.check_graph(wf, FP16_VIDEO_VAE_NAME, sampling, options.steppe)
                    if binding_requested and attempt == 0 and mode == modes_to_try[0]:
                        lead = (spec.get("reference_plan") or {}).get("primary", 1)
                        route = (f"TARA + BFS weight {ref_binding_strength:g}" if "225" in wf else
                                 "native H3 references, optional TARA weight skipped")
                        log_fn(f"[Clip {idx:02d}] P{lead} lead · {route}.")
                    history_item = queue_and_wait(
                        comfy_url,
                        wf,
                        f"Clip {idx:02d}/{len(timeline)} ({mode})",
                        log_fn,
                        cancel_event=cancel_event,
                        timeout_sec=CLIP_TIMEOUT_SEC,
                    )
                    outputs = history_item.get("outputs", {})
                    video = extract_first_video(outputs.get("133", {}))
                    stills = outputs.get("132", {}).get("images", [])
                    if not video or not stills:
                        raise RuntimeError(f"Clip {idx:02d} missing outputs 133/132: {list(outputs.keys())}")
                    try:
                        download_comfy_file(comfy_url, video, tmp_clip)
                        checked = guard.inspect_clip(tmp_clip, FFMPEG_BIN, ffprobe_info(tmp_clip), cancel_event)
                        download_comfy_file(comfy_url, stills[0], tmp_last)
                    except guard.GridArtifact as exc:
                        tmp_clip.unlink(missing_ok=True)
                        if retried_grid or attempt >= 2:
                            raise RuntimeError(f"Clip {idx:02d} rejected. {exc}. No video assembled. "
                                               "Check the source and LoRAs, then re-roll this clip.") from exc
                        log_fn(f"[Clip {idx:02d}] {exc}. Discarding and retrying once in Clean with a fresh seed.")
                        sampling = "clean"
                        retried_grid = True
                        spec["seed_offset"] = int(spec.get("seed_offset") or 0) + 1
                        history_item = None
                        continue
                    log_fn(f"[Clip {idx:02d}] Grid check passed on {checked} frames.")
                    used_mode = mode
                    break
                except InterruptedError:
                    raise
                except PromptLostError as e:
                    last_err = e
                    log_fn(f"[Clip {idx:02d}] {e} (retry {attempt + 1}/2)")
                    if attempt >= 2:
                        break
                    release_idle_cache(comfy_url,log_fn)
                    time.sleep(3.0)
                    uploaded_images, uploaded_char_refs, uploaded_motion_ref, uploaded_ctrl_vid = _upload_all_refs()
                    if spec["start_source"] == "ref_only":
                        start_img_name = None
                        start_vid_name = None
                    elif spec["start_source"] == "image":
                        start_img_name = uploaded_images[spec["image_index"] % len(uploaded_images)]
                        start_vid_name = None
                    elif start_vid_name:
                        prev_tail = clips_dir / f"clip_{idx - 1:02d}_tail5.mp4"
                        start_vid_name = upload_to_comfy(comfy_url, prev_tail, f"mvs_{job_id}_clip_{idx:02d}_tail5.mp4")
                    else:
                        prev_last = clips_dir / f"clip_{idx - 1:02d}_lastframe.png"
                        start_img_name = upload_to_comfy(comfy_url, prev_last, f"mvs_{job_id}_clip_{idx:02d}_start.png")
                    if mode != "none":
                        audio_comfy_name = upload_to_comfy(comfy_url, wav_path, f"mvs_{job_id}_clip_{idx:02d}.wav")
                except Exception as e:
                    if history_item is not None:
                        # Never retry a failed inspection through another audio mode.
                        raise
                    if any(tag in str(e) for tag in (TARA_NODE, BINDING_NODE, "AFTER the BFS H3 TARA")):
                        if not binding_disabled and attempt < 2 and "225" in wf:
                            binding_disabled = True
                            log_fn(f"[Clip {idx:02d}] BFS patch rejected. Retrying native references with {mode}.")
                            continue
                        raise RuntimeError(f"Clip {idx:02d} reference path failed. Audio mode unchanged. {str(e)[:250]}") from e
                    if memory_error(e):
                        if not retried_memory and attempt < 2 and release_idle_cache(comfy_url, log_fn):
                            retried_memory = True
                            log_fn(f"[Clip {idx:02d}] Memory fault. Retrying once with {mode}.")
                            time.sleep(2)
                            continue
                        raise RuntimeError(f"ComfyUI memory fault on clip {idx}. Free VRAM or shorten the shot, then resume in Clean. {str(e)[:220]}") from e
                    last_err = e
                    log_fn(f"[Clip {idx:02d}] Mode '{mode}' failed: {e}")
                    break
            if history_item is not None:
                break

        if history_item is None or used_mode is None:
            raise RuntimeError(f"Clip {idx:02d} failed on all modes: {last_err}")

        if not audio_mode or options.sync_vocals:
            audio_mode = used_mode
            state_file.write_text(audio_mode, encoding="utf-8")

        first_size = director.normalize_clip(spec,tmp_clip,tmp_last,first_size,options.nvenc,log_fn)
        tmp_clip.replace(out_24)
        tmp_last.replace(out_last)
        if chain_frames >= 5 or out_tail.exists():
            if not extract_tail_frames_video(out_24, out_tail, 5):
                raise RuntimeError(f"Clip {idx:02d} failed to create a clean video tail.")
        log_fn(f"[Clip {idx:02d}] Captured lastframe ({out_last.name}) and clip ({out_24.name}).")

        probe = ffprobe_info(out_24)
        if not probe:
            raise RuntimeError(f"Clip {idx:02d} failed ffprobe validation")

        dur_clip = float(probe["format"]["duration"])
        subprocess.run(
            [
                FFMPEG_BIN,
                "-y",
                "-v",
                "error",
                "-ss",
                f"{dur_clip * 0.5:.3f}",
                "-i",
                str(out_24),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(out_thumb),
            ],
            check=True,
        )

        guard.certify(out_24, *related)
        spec.pop('needs_render', None)
        on_clip_done(
            idx,
            {
                "clip_file": out_24.name,
                "lastframe": out_last.name,
                "thumb": out_thumb.name,
                "chain_frames_used": int(spec.get("chain_frames_used") or 1),
                "elapsed_sec": round(time.time() - t0, 2),
                "megapixels": profile["megapixels"], "steps": profile["steps"],
                "clean_check": guard.VERSION, "checked_frames": checked,
                "audio_mode": used_mode,
            },
        )

    return audio_mode or "none"


def assemble_24fps(
    job_dir: Path,
    audio_path: Path,
    timeline: list[dict[str, Any]],
    log_fn: Callable[[str], None],
    fade: bool = True,
    hardware: bool = False,
) -> tuple[Path, Path, dict[str, Any]]:
    import director
    clips_dir = job_dir / "clips"
    # Count frames in the concatenated input before dropping momentum guides.
    # Rebuild timestamps from retained frames, independent of the per-clip audio.
    lines = ["ffconcat version 1.0"]
    discard = []
    cursor = 0
    for spec in timeline:
        idx = int(spec["idx"])
        clip_24 = clips_dir / f"clip_{idx:02d}_24fps.mp4"
        source = ffprobe_info(clip_24)
        if not source:
            raise FileNotFoundError(f"Missing or invalid 24fps clip: {clip_24}")
        stream = next(s for s in source["streams"] if s["codec_type"] == "video")
        frames = int(stream.get("nb_frames") or round(float(stream["duration"]) * FPS))
        skip = 0
        if spec["start_source"] == "prev_lastframe":
            skip = int(spec.get("overlap") or spec.get("chain_frames_used") or 1)
        visible = int(spec.get("visible_frames", frames - skip))
        if skip < 0 or visible < 1 or skip + visible > frames:
            raise ValueError(f"Clip {idx:02d} has {frames} frames, needs {skip} overlap + {visible} visible.")
        if skip:
            discard.append(f"between(n,{cursor},{cursor + skip - 1})")
        if skip + visible < frames:
            discard.append(f"between(n,{cursor + skip + visible},{cursor + frames - 1})")
        cursor += frames
        lines.append(f"file '../clips/{clip_24.name}'")

        thumb = clips_dir / f"clip_{idx:02d}_thumb.jpg"
        if not thumb.exists():
            dur = float(source["format"]["duration"])
            subprocess.run(
                [
                    FFMPEG_BIN,
                    "-y",
                    "-v",
                    "error",
                    "-ss",
                    f"{dur * 0.5:.3f}",
                    "-i",
                    str(clip_24),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    str(thumb),
                ],
                check=True,
            )

    audio_dur = probe_audio_duration(audio_path)
    assembled_path = job_dir / "assembled_24fps.mp4"
    filters = []
    if discard:
        filters.append("select='not(" + "+".join(discard) + ")'")
    filters.extend([f"settb=1/{FPS}", "setpts=N", director.video_filters(FPS, audio_dur, fade, timeline)])
    log_fn(f"Joining {len(timeline)} shots in one pass with the master soundtrack.")
    # Keep lists, long filter strings and incomplete output away from the player.
    with tempfile.TemporaryDirectory(dir=job_dir, prefix="stitch-") as temp:
        folder = Path(temp)
        concat_list = folder / "clips.txt"
        concat_list.write_text("\n".join(lines) + "\n", encoding="ascii")
        script = folder / "join.txt"
        script.write_text(",".join(filters), encoding="ascii")
        staged = folder / assembled_path.name
        director.encode([
            FFMPEG_BIN, "-nostdin", "-y", "-v", "error", "-xerror",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0",
            "-filter_script:v", str(script),
            "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "320k", "-ar", "48000",
            "-movflags", "+faststart", "-t", str(audio_dur), str(staged),
        ], hardware, log_fn)
        probe = ffprobe_info(staged)
        streams = (probe or {}).get("streams", [])
        video = next((s for s in streams if s["codec_type"] == "video"), {})
        audio = next((s for s in streams if s["codec_type"] == "audio"), {})
        expected = round(audio_dur * FPS)
        if (int(video.get("nb_frames", 0)) != expected
                or abs(float(audio.get("duration", 0)) - audio_dur) > 0.1):
            raise RuntimeError(f"Stitch verification failed. Expected {expected} frames and {audio_dur:.3f}s of audio, "
                               f"got {video.get('nb_frames', 0)} frames and {audio.get('duration', 0)}s.")
        staged.replace(assembled_path)

    # Build QA contact sheet (up to 6 columns)
    contact_sheet = job_dir / "contact_sheet.jpg"
    cols = min(6, max(1, len(timeline)))
    rows = (len(timeline) + cols - 1) // cols
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-v",
            "error",
            "-pattern_type",
            "sequence",
            "-start_number",
            "1",
            "-i",
            str((clips_dir / "clip_%02d_thumb.jpg").as_posix()),
            "-vf",
            f"scale=240:240:force_original_aspect_ratio=decrease,pad=240:240:(ow-iw)/2:(oh-ih)/2,tile={cols}x{rows}:padding=4:color=black",
            str(contact_sheet),
        ],
        check=True,
    )

    log_fn(f"Assembled 24fps master video ({probe['format']['duration']}s).")
    return assembled_path, contact_sheet, probe


def upscale_complete_video(
    job_dir: Path,
    assembled_path: Path,
    audio_path: Path,
    timeline: list[dict[str, Any]],
    mode: str,
    comfy_url: str,
    log_fn: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    relayvsr_chunk_len: int = 16,
    fade: bool = True,
    hardware: bool = False,
) -> tuple[Path, dict[str, Any]]:
    import director
    final_path = job_dir / "final_upscaled.mp4"
    job_id = job_dir.name

    if mode == "none":
        shutil.copy2(assembled_path, final_path)
        probe = ffprobe_info(final_path)
        if not probe:
            raise RuntimeError("Copied final video failed ffprobe")
        return final_path, probe

    if mode == "ffmpeg_2x":
        log_fn("Upscaling complete video 2x locally with FFmpeg Lanczos + sharpen...")
        director.encode(
            [
                FFMPEG_BIN,
                "-y",
                "-v",
                "error",
                "-i",
                str(assembled_path),
                "-vf",
                "scale=iw*2:ih*2:flags=lanczos,unsharp=5:5:0.8:3:3:0.4",
                "-c:v",
                "libx264",
                "-preset",
                "slow",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(final_path),
            ],
            hardware, log_fn,
        )
        probe = ffprobe_info(final_path)
        if not probe:
            raise RuntimeError("FFmpeg 2x upscaled video failed ffprobe")
        log_fn(f"FFmpeg 2x upscale complete.")
        return final_path, probe

    if mode == "rife_48fps_1_5x":
        caps_up = fetch_comfy_capabilities(comfy_url)
        use_rife_opt = bool((caps_up.get("nodes") or {}).get("RIFE_VFI_Opt", False)) if caps_up.get("ok") else False
        log_fn(
            f"Running chunked ComfyUI post-processing ({'RIFE_VFI_Opt' if use_rife_opt else 'RIFE VFI'} 2x -> 48fps + 1.5x Lanczos)..."
        )
        clips_dir = job_dir / "clips"
        up_dir = clips_dir / "postproc_48fps"
        up_dir.mkdir(parents=True, exist_ok=True)
        concat_lines: list[str] = []

        for spec in timeline:
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Upscale cancelled by user")
            idx = spec["idx"]
            src_clip = clips_dir / f"clip_{idx:02d}_24fps.mp4"
            dst_clip = up_dir / f"clip_{idx:02d}_48fps_up.mp4"
            if not guard.verified(src_clip):
                raise RuntimeError(f"Clip {idx:02d} needs a Clean render before interpolation.")
            if not guard.verified(dst_clip, src_clip) or not ffprobe_info(dst_clip):
                up_vid = upload_to_comfy(comfy_url, src_clip, f"mvs_{job_id}_pp_{idx:02d}.mp4")
                wf = build_rife_postproc_workflow(up_vid, job_id, idx, use_rife_opt=use_rife_opt)
                hist = queue_and_wait(
                    comfy_url,
                    wf,
                    f"PostProc {idx:02d}/{len(timeline)}",
                    log_fn,
                    cancel_event=cancel_event,
                    timeout_sec=CLIP_TIMEOUT_SEC,
                )
                entry = extract_first_video(hist.get("outputs", {}).get("4", {}))
                if not entry:
                    raise RuntimeError(f"PostProc clip {idx:02d} produced no video output")
                download_comfy_file(comfy_url, entry, dst_clip)
                guard.certify(dst_clip, src_clip)

            trim_48 = (int(spec.get("overlap") or spec.get("chain_frames_used") or 1)*2
                       if spec["start_source"]=="prev_lastframe" else 0)
            # RIFE can produce 2*N-1 frames. Repair each boundary before joining.
            target = spec.get("visible_frames",0)*2
            stream = next(v for v in ffprobe_info(dst_clip)["streams"] if v["codec_type"]=="video")
            if trim_48 or (target and int(stream.get("nb_frames",0))!=target):
                timing = f"trim=start_frame={trim_48},setpts=PTS-STARTPTS"
                if target:
                    timing += f",tpad=stop_mode=clone:stop={target},trim=end_frame={target}"
                seam_clip = up_dir / f"clip_{idx:02d}_seam.mp4"
                director.encode(
                    [
                        FFMPEG_BIN,
                        "-y",
                        "-v",
                        "error",
                        "-i",
                        str(dst_clip),
                        "-vf",
                        timing,
                        "-r",
                        "48",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "fast",
                        "-crf",
                        "16",
                        "-pix_fmt",
                        "yuv420p",
                        "-an",
                        str(seam_clip),
                    ],
                    hardware, log_fn,
                )
                part = seam_clip
            else:
                part = dst_clip
            concat_lines.append(f"file '{part.as_posix()}'")

        concat_file = up_dir / "concat_48fps.txt"
        concat_file.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
        audio_dur = probe_audio_duration(audio_path)

        director.encode(
            [
                FFMPEG_BIN,
                "-y",
                "-v",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_file),
                "-i",
                str(audio_path),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-vf",
                director.video_filters(48,audio_dur,fade,timeline),
                "-c:v",
                "libx264",
                "-preset",
                "slow",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "320k",
                "-ar",
                "48000",
                "-movflags",
                "+faststart",
                "-t", str(audio_dur),
                str(final_path),
            ],
            hardware, log_fn,
        )
        probe = ffprobe_info(final_path)
        if not probe:
            raise RuntimeError("RIFE 48fps + 1.5x video failed ffprobe")
        return final_path, probe

    # Default: "relayvsr_2x" — streaming ComfyUI RelayVSR X2 AI upscale on the complete assembled video
    free_comfy_memory(comfy_url)
    log_fn("Uploading assembled video to ComfyUI for RelayVSR 2x AI upscaling...")
    hist = None
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            up_name = upload_to_comfy(comfy_url, assembled_path, f"mvs_{job_id}_assembled_24fps.mp4")
            wf = build_relayvsr_workflow(up_name, job_id, crf=18.0, chunk_len=relayvsr_chunk_len)
            hist = queue_and_wait(
                comfy_url,
                wf,
                "RelayVSR 2x Upscale",
                log_fn,
                cancel_event=cancel_event,
                timeout_sec=UPSCALE_TIMEOUT_SEC,
            )
            break
        except PromptLostError as e:
            last_err = e
            log_fn(f"[RelayVSR 2x Upscale] {e} (retry {attempt + 1}/2)")
            if attempt >= 2:
                raise
            free_comfy_memory(comfy_url)
            time.sleep(3.0)
    if hist is None:
        raise RuntimeError(f"RelayVSR 2x Upscale failed: {last_err}")

    out_entry = parse_relayvsr_output(hist)
    if not out_entry:
        raise RuntimeError(f"Could not parse RelayVSR output from history: {json.dumps(hist.get('outputs', {}))[:800]}")

    raw_upscaled = job_dir / "raw_relayvsr_2x.mp4"
    log_fn(f"Downloading RelayVSR output ({out_entry.get('subfolder', '')}/{out_entry['filename']})...")
    download_comfy_file(comfy_url, out_entry, raw_upscaled)
    if not ffprobe_info(raw_upscaled):
        raise RuntimeError("Downloaded RelayVSR video failed ffprobe validation")

    # Remux upscaled video stream with original high-quality song audio
    log_fn("Muxing upscaled video with master soundtrack...")
    subprocess.run(
        [
            FFMPEG_BIN,
            "-y",
            "-v",
            "error",
            "-i",
            str(raw_upscaled),
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "320k",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            "-shortest",
            str(final_path),
        ],
        check=True,
    )

    probe = ffprobe_info(final_path)
    if not probe:
        raise RuntimeError("Final RelayVSR upscaled video failed ffprobe validation")
    v_stream = next(s for s in probe["streams"] if s["codec_type"] == "video")
    log_fn(f"RelayVSR 2x complete: {v_stream['width']}x{v_stream['height']} @ {v_stream['r_frame_rate']}")
    return final_path, probe
