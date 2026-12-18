#!/usr/bin/env python3
"""
Singularity Studio — FastAPI web server for automated AI music video creation.
"""

from __future__ import annotations

import asyncio
import re
from studio_paths import DATA
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi import Request
import base64
import copy
import json
import os
import tempfile
import queue
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

import draft
import director
import song_edit
import storyboard
import board_stills
import h3_image
import face_review
import precision_edit
import voice
import blender_tools
import pipeline
import render_guard as guard
import h3_cinema as cinema
import h3_identity


APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
JOBS_DIR = DATA / "jobs"
STAGES_DIR = DATA / "stages"
PREVIS_DIR = DATA / "previs"
CONFIG_PATH = DATA / "config.json"
JOBS_DIR.mkdir(parents=True, exist_ok=True)
STAGES_DIR.mkdir(parents=True, exist_ok=True)
PREVIS_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_CONFIG: dict[str, Any] = {
    "comfy_url": pipeline.DEFAULT_COMFY_URL,
    "prompt_ai_mode": "comfy_vlm",
    "llm_base_url": pipeline.DEFAULT_LLM_URL,
    "llm_model": "",
    "preserve_nsfw": True,
    "auto_lyrics": True,
    "upscale_mode": "relayvsr_2x",
    "blender_finish_preset": "none",
    "blender_beat_reactive": True,
    "ref_image_size": "match",
    "chain_frames": 5,
    "ref_binding_strength": 1.25,
    "fun_controlnet_patch": "",
    "fun_controlnet_strength": 0.75,
    **guard.CLEAN,
    "relayvsr_chunk_len": 16,
    "aspect_ratio": "auto",
    "image_mode": "sections",
    "clip_seconds": 12.0,
    "keep_workflow_loras": False,
    "unet_model": pipeline.DEFAULT_H3_MODEL,
    "custom_loras": copy.deepcopy(pipeline.DEFAULT_WORKFLOW_LORAS),
}

app = FastAPI(title="Singularity Studio", version="1.0.0", docs_url=None, redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


@app.middleware("http")
async def local_browser(request: Request, call_next):
    host = request.headers.get("host", "")
    origin = request.headers.get("origin")
    peer = request.client.host if request.client else ""
    is_test = peer == "testclient" and host == "testserver"
    if not is_test and (peer not in {"127.0.0.1", "::1"} or
                        not re.fullmatch(r"(localhost|127[.]0[.]0[.]1)(:[0-9]+)?", host)):
        return Response(status_code=403)
    if (origin is not None and origin != f"{request.url.scheme}://{host}") or request.headers.get(
            "sec-fetch-site") in {"same-site","cross-site"}:
        return Response(status_code=403)
    for name, address in request.query_params.multi_items():
        if name in {"url","base_url"} and address:
            try:
                pipeline.service_address(address)
            except ValueError:
                return Response("Invalid service address", status_code=400)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; "
        "form-action 'self'; img-src 'self' data: blob:; media-src 'self' blob: data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self' blob: data:"
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response

app.get("/api/voice/status")(voice.status)
app.post("/api/voice/generate")(voice.generate)
app.post("/api/voice/separate")(voice.separate)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

_job_lock = threading.Lock()
_config_lock = threading.Lock()
_job_queue: queue.Queue[tuple[str, str]] = queue.Queue()
_cancel_events: dict[str, threading.Event] = {}


def _retry_file_access(operation):
    """Give a Windows reader or scanner time to release its file handle."""
    delays = iter((.01, .025, .05, .1, .2, .4, .6, .8))
    while True:
        try:
            return operation()
        except OSError as exc:
            if not isinstance(exc, PermissionError) and getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            delay = next(delays, None)
            if delay is None:
                raise
            time.sleep(delay)


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    """Replace only after a complete write. Never truncate the last valid file."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.stem}-", suffix=".tmp", delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(json.dumps(data, indent=2))
        _retry_file_access(lambda: os.replace(tmp, path))
        tmp = None
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass  # Keep the original save error if the scanner also holds the temp file.


def _load_config() -> dict[str, Any]:
    with _config_lock:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        if CONFIG_PATH.exists():
            try:
                stored = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    for k in DEFAULT_CONFIG:
                        if k in stored:
                            cfg[k] = stored[k]
            except Exception:
                pass
        return {**cfg, **guard.CLEAN}


def _check_services(**addresses):
    try:
        for value in addresses.values():
            if value != "":
                pipeline.service_address(value)
    except ValueError as exc:
        raise HTTPException(400, "Use HTTP(S) server URLs without credentials, query strings or fragments.") from exc


def _save_config(updates: dict[str, Any]) -> dict[str, Any]:
    _check_services(**{key: updates[key] for key in ("comfy_url", "llm_base_url") if key in updates})
    with _config_lock:
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        if CONFIG_PATH.exists():
            try:
                stored = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(stored, dict):
                    cfg.update({k: stored[k] for k in DEFAULT_CONFIG if k in stored})
            except Exception:
                pass
        for k in DEFAULT_CONFIG:
            if k in updates:
                cfg[k] = updates[k]
        cfg.update(guard.CLEAN)
        _atomic_json(CONFIG_PATH, cfg)
        return cfg


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _child_dir(root: Path, identifier: str) -> Path:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", identifier):
        raise HTTPException(404, "Invalid project identifier")
    path = (root / identifier).resolve()
    if path.parent != root.resolve() or path.name != identifier:
        raise HTTPException(404, "Invalid project directory")
    return path


def _job_file(job_id: str) -> Path:
    return _child_dir(JOBS_DIR, job_id) / "job.json"



def _read_job_locked(job_id: str) -> dict[str, Any]:
    path = _job_file(job_id)
    try:
        return json.loads(_retry_file_access(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc


def _load_job(job_id: str) -> dict[str, Any]:
    # Windows may refuse a replace while another request has job.json open.
    with _job_lock:
        return _read_job_locked(job_id)


def _write_job_locked(job_id: str, job: dict[str, Any]) -> None:
    job["updated_at"] = _now_iso()
    _atomic_json(_job_file(job_id), job)


def _save_job(job: dict[str, Any]) -> None:
    with _job_lock:
        _write_job_locked(job["job_id"], job)


def _append_log(job_id: str, msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(f"[{job_id}] {line}", flush=True)
    with _job_lock:
        if not _job_file(job_id).exists():
            return
        job = _read_job_locked(job_id)
        logs: list[str] = job.get("logs", [])
        logs.append(line)
        job["logs"] = logs[-250:]
        _write_job_locked(job_id, job)


def _update_job(job_id: str, **fields: Any) -> dict[str, Any]:
    with _job_lock:
        job = _read_job_locked(job_id)
        job.update(fields)
        _write_job_locked(job_id, job)
        return job


def _mark_stale_jobs_on_boot() -> None:
    for d in JOBS_DIR.iterdir():
        jf = d / "job.json"
        if not d.is_dir() or not jf.exists():
            continue
        try:
            job = _load_job(d.name)
            if job.get("status") in ("running", "queued"):
                _update_job(d.name, status="interrupted", phase="interrupted",
                            error="Server restarted while job was in progress. Click Resume to continue.")
        except Exception:
            pass


def _finish_source(job_dir, job):
    """Always grade the checked source, even when auditioning another look."""
    master = job_dir / "assembled_24fps.mp4"
    upscaled = job_dir / (job.get("upscaled_file") or "final_upscaled.mp4")
    for path, related in ((upscaled, (master,)), (master, ())):
        if guard.verified(path, *related):
            probe = pipeline.ffprobe_info(path)
            if probe:
                return path, probe
    raise FileNotFoundError("No verified video found. Resume in Clean before applying a finish.")


def _run_job_pipeline(job_id: str, task_kind: str) -> None:
    job_dir = JOBS_DIR / job_id
    cancel_ev = _cancel_events.setdefault(job_id, threading.Event())
    cancel_ev.clear()

    job = _load_job(job_id)
    settings = {**job["settings"], **guard.job_profile(job)}
    comfy_url = settings["comfy_url"]
    upscale_mode = settings["upscale_mode"]
    image_paths = [job_dir / "inputs" / name for name in job.get("input_images", [])]
    char_ref_paths = [job_dir / "inputs" / name for name in job.get("character_refs", [])]
    motion_ref_name = str(job.get("motion_ref_video") or "").strip()
    motion_ref_path = (job_dir / "inputs" / motion_ref_name) if motion_ref_name else None
    ctrl_vid_name = str(job.get("control_video") or "").strip()
    control_video_path = (job_dir / "inputs" / ctrl_vid_name) if ctrl_vid_name else None
    audio_path = job_dir / "inputs" / job["input_audio"]
    guide_path = job_dir / "inputs" / (job.get("vocal_guide") or job["input_audio"])
    timeline = job["timeline"]
    opts = director.Options.model_validate(job.get("director", {"refine":"serial","warm":False}))
    opts.adaptive = False
    fade = opts.fade and timeline[-1].get("end_image") is None and not opts.test
    upcoming = None

    def log_fn(msg: str) -> None:
        _append_log(job_id, msg)

    try:
        if task_kind == "full":
            # Never display a prior run as progress while the new clips are being checked.
            job["completed_clips"] = {k:v for k,v in job.get("completed_clips", {}).items()
                                      if v.get("clean_check") == guard.VERSION}
            _update_job(job_id, completed_clips=job["completed_clips"], final_file=None,
                        assembled_file=None, upscaled_file=None, blender_finished_file=None, contact_sheet_file=None)
        _update_job(job_id, status="running", settings=settings, director=opts.model_dump(),
                    error=None, started_at=job.get("started_at") or _now_iso())

        if task_kind in ("full", "plan_only"):
            # Phase 0: VLM character matching + Whisper lyrics transcription
            if not job.get("analysis_done"):
                _update_job(job_id, phase="analyzing", current_clip=0, total_clips=len(timeline))
                prompt_ai_mode = settings.get("prompt_ai_mode", "comfy_vlm")
                preserve_nsfw = bool(settings.get("preserve_nsfw", True))
                auto_lyrics = bool(settings.get("auto_lyrics", True))
                llm_base_url = settings.get("llm_base_url", pipeline.DEFAULT_LLM_URL)
                llm_model = settings.get("llm_model", "")
                llm_api_key = ""

                image_descriptions: list[str] = []
                character_descriptions: list[str] = []
                if prompt_ai_mode != "off":
                    for cr_idx, cr_p in enumerate(char_ref_paths[:4]):
                        cr_desc = director.cached(pipeline.describe_reference_image,cr_p,opts,
                            image_path=cr_p,
                            comfy_url=comfy_url,
                            job_id=job_id,
                            img_idx=100 + cr_idx,
                            prompt_ai_mode=prompt_ai_mode,
                            llm_base_url=llm_base_url,
                            llm_model=llm_model,
                            llm_api_key=llm_api_key,
                            preserve_nsfw=preserve_nsfw,
                            log_fn=log_fn,
                            cancel_event=cancel_ev,
                        )
                        if cr_desc:
                            log_fn(f"Character Reference #{cr_idx + 1} lock: {cr_desc}")
                        character_descriptions.append(cr_desc)

                    used_images = {c["image_index"] for c in timeline}
                    for img_idx, img_p in enumerate(image_paths):
                        if img_idx not in used_images:
                            image_descriptions.append("")
                            continue
                        desc = director.cached(pipeline.describe_reference_image,img_p,opts,
                            image_path=img_p,
                            comfy_url=comfy_url,
                            job_id=job_id,
                            img_idx=img_idx,
                            prompt_ai_mode=prompt_ai_mode,
                            llm_base_url=llm_base_url,
                            llm_model=llm_model,
                            llm_api_key=llm_api_key,
                            preserve_nsfw=preserve_nsfw,
                            log_fn=log_fn,
                            cancel_event=cancel_ev,
                        )
                        image_descriptions.append(desc)

                ref_plan = h3_identity.resolve(opts.reference_roles, len(char_ref_paths),
                                               opts.identity_notes, character_descriptions)
                char_desc_joined = " ".join(d.strip() for d in character_descriptions if d.strip())
                combined_descs = character_descriptions + image_descriptions
                if ref_plan:
                    log_fn("H3 Director · " + ref_plan["summary"])
                    char_desc_joined = ref_plan["definition"]
                    combined_descs = [char_desc_joined] + image_descriptions

                transcript_segments: list[dict[str, Any]] = []
                if auto_lyrics and not opts.speech and not job.get("timed_lyrics") and not settings.get("lyrics_notes", "").strip():
                    transcript_segments = director.cached(pipeline.transcribe_audio_with_whisper,guide_path,opts,
                        audio_path=guide_path,
                        comfy_url=comfy_url,
                        job_id=job_id,
                        log_fn=log_fn,
                        cancel_event=cancel_ev,
                    )

                story_prompt = str(settings.get("story_prompt", "")).strip()
                story_beats: list[str] | None = None
                if story_prompt and not all(c.get("board_action") for c in timeline):
                    if prompt_ai_mode == "openai_vlm" and llm_base_url.strip() and llm_model.strip():
                        try:
                            log_fn(f"Planning {len(timeline)} sequential story beats via local AI ({llm_model})...")
                            story_beats = pipeline.plan_story_beats_openai(
                                story_prompt=story_prompt,
                                nsfw_mode=opts.nsfw_mode,
                                timeline=timeline,
                                image_descriptions=combined_descs,
                                base_url=llm_base_url,
                                model=llm_model,
                                api_key=llm_api_key,
                                preserve_nsfw=preserve_nsfw,
                            )
                            log_fn(f"Planned {len(story_beats)} story beats across the video.")
                        except Exception as e:
                            log_fn(f"Local AI story planner failed ({e}); mapping story beats deterministically.")
                            story_beats = pipeline.split_story_beats_deterministic(story_prompt, len(timeline))
                    else:
                        story_beats = pipeline.split_story_beats_deterministic(story_prompt, len(timeline))
                        log_fn(f"Mapped story direction beats across {len(timeline)} clips.")

                timeline = pipeline.recompile_timeline_prompts(
                    timeline=timeline,
                    image_descriptions=image_descriptions,
                    transcript_segments=transcript_segments,
                    vibe_prompt=settings.get("vibe_prompt", ""),
                    manual_lyrics_notes=settings.get("lyrics_notes", ""),
                    preserve_nsfw=preserve_nsfw,
                    story_prompt=story_prompt,
                    story_beats=story_beats,
                    character_descriptions=character_descriptions,
                    num_char_refs=len(char_ref_paths),
                    has_motion_ref=bool(motion_ref_path and motion_ref_path.exists()),
                )

                h3_identity.bind_timeline(timeline, ref_plan, len(char_ref_paths), bool(motion_ref_path))
                if opts.nsfw_mode:
                    # Freeze the final beats before the background or serial writer can touch them.
                    for shot in timeline:
                        storyboard.approve(shot)
                    log_fn("NSFW mode · storyboard actions take priority over prompt rewrites.")
                # The song-specific refiners can rewrite spoken cues as singing.
                use_text_ai = not opts.speech and prompt_ai_mode == "openai_vlm" and llm_base_url.strip() and llm_model.strip()
                if use_text_ai and all(c.get("board_locked") or c.get("cutaway") for c in timeline):
                    use_text_ai = False
                if use_text_ai and opts.refine == "batch":
                    log_fn(f"Preparing {len(timeline)} shot directions in batches of five.")
                    upcoming = director.Lookahead(timeline,image_descriptions,char_desc_joined,settings,log_fn,cancel_ev)
                    if task_kind=="plan_only":
                        for shot in timeline:
                            upcoming.wait(shot)
                if use_text_ai and opts.refine == "serial":
                    log_fn(f"Refining {len(timeline)} clip prompts via local AI ({llm_model})...")
                    for item in timeline:
                        if item.get("board_locked") or item.get("cutaway"):
                            continue
                        if cancel_ev.is_set():
                            raise InterruptedError("Cancelled by user")
                        img_idx = int(item.get("image_index", 0))
                        scene_desc = (
                            image_descriptions[img_idx]
                            if img_idx < len(image_descriptions)
                            else (image_descriptions[0] if image_descriptions else "")
                        )
                        ref_desc = (
                            f"CHARACTER REFERENCE SHEET: {char_desc_joined}\nSCENE FRAME: {scene_desc}".strip()
                            if char_desc_joined
                            else scene_desc
                        )
                        compiled_prompt = item["prompt"]
                        try:
                            item["prompt"] = pipeline.refine_clip_prompt_openai(
                                nsfw_mode=opts.nsfw_mode,
                                deterministic_prompt=item["prompt"],
                                image_description=ref_desc,
                                clip_lyrics=item.get("lyrics", ""),
                                base_url=llm_base_url,
                                model=llm_model,
                                api_key=llm_api_key,
                                preserve_nsfw=preserve_nsfw,
                                story_prompt=story_prompt,
                                story_beat=item.get("story_beat", ""),
                            )
                            h3_identity.bind(item, ref_plan, len(char_ref_paths), bool(motion_ref_path))
                        except Exception as e:
                            item["prompt"] = compiled_prompt
                            log_fn(f"Prompt refine skipped for Clip {item['idx']:02d} ({e}); using compiled prompt.")

                for shot in timeline:
                    storyboard.approve(shot)
                if any(c.get("board_locked") for c in timeline):
                    log_fn(f"Storyboard · verified {sum(bool(c.get('board_locked')) for c in timeline)} locked shot prompts.")
                _update_job(
                    job_id,
                    analysis_done=True,
                    character_descriptions=character_descriptions,
                    image_descriptions=image_descriptions,
                    transcript_segments=transcript_segments,
                    timeline=timeline,
                )

            if task_kind == "plan_only":
                _update_job(job_id, status="awaiting_approval", phase="storyboard", eta_sec=0)
                log_fn("Storyboard planned & ready! Review/edit any clip, then click Start Rendering.")
                return

            # Phase 1: Slice audio
            _update_job(job_id, phase="slicing", current_clip=0, total_clips=len(timeline))
            log_fn(f"Slicing audio into {len(timeline)} segments...")
            if opts.sync_vocals:
                log_fn("Segmented lip-sync · native audio lock required · " +
                       ("isolated vocal guide" if job.get("vocal_guide") else "full mix"))
                song_edit.slice_guide(guide_path, timeline, job_dir / "audio_slices")
            else:
                pipeline.slice_audio_clips(audio_path, timeline, job_dir / "audio_slices")

            # Phase 2: Generate 24fps clips
            _update_job(job_id, phase="rendering", current_clip=0, total_clips=len(timeline))
            clip_times: list[float] = []
            generated = []

            def on_clip_done(clip_idx: int, info: dict[str, Any]) -> None:
                if info.get("elapsed_sec"):
                    clip_times.append(float(info["elapsed_sec"]))
                # Estimate from generated frames, excluding cached clips on resume.
                previous = job.get("completed_clips", {})
                remaining = sum(c["frames"] for c in timeline if c["idx"]>clip_idx and str(c["idx"]) not in previous)
                if info.get("elapsed_sec"):
                    generated.append(timeline[clip_idx-1]["frames"])
                rate = sum(generated)/sum(clip_times) if sum(clip_times) else 0
                eta_sec = round(remaining/rate,1) if rate else None
                with _job_lock:
                    j = _read_job_locked(job_id)
                    done_map = j.get("completed_clips", {})
                    if info.get("skipped"):
                        info = {**done_map.get(str(clip_idx),{}),**info}
                    done_map[str(clip_idx)] = info
                    j["timeline"][clip_idx-1] = timeline[clip_idx-1]
                    if rate:
                        j["generation_fps"] = round(rate,2)
                    j["completed_clips"] = done_map
                    j["current_clip"] = clip_idx
                    j["eta_sec"] = eta_sec
                    _write_job_locked(job_id, j)

            audio_mode = pipeline.generate_clips(
                job_dir=job_dir,
                image_paths=image_paths,
                timeline=timeline,
                comfy_url=comfy_url,
                aspect_ratio=job["aspect_ratio"],
                keep_workflow_loras=bool(settings.get("keep_workflow_loras", False)),
                log_fn=log_fn,
                on_clip_done=on_clip_done,
                cancel_event=cancel_ev,
                custom_loras=settings.get("custom_loras"),
                unet_model=settings.get("unet_model", ""),
                character_ref_paths=char_ref_paths,
                ref_image_size=settings.get("ref_image_size", "match"),
                motion_ref_path=motion_ref_path,
                chain_frames=int(settings.get("chain_frames", 5)),
                ref_binding_strength=float(settings.get("ref_binding_strength", 1.25)),
                fun_controlnet_patch=str(settings.get("fun_controlnet_patch", "")),
                fun_controlnet_strength=float(settings.get("fun_controlnet_strength", 0.85)),
                control_video_path=control_video_path,
                director_options=opts,
                prepare_clip=upcoming.wait if upcoming else None,
            )
            _update_job(job_id, audio_lock_mode=audio_mode, timeline=timeline)

            for spec in timeline:
                if not guard.verified(job_dir / "clips" / f"clip_{spec['idx']:02d}_24fps.mp4"):
                    raise RuntimeError(f"Clip {spec['idx']} failed Clean verification. Resume to regenerate.")
            # Phase 3: Assemble 24fps complete video
            _update_job(job_id, phase="assembling", eta_sec=15.0)
            log_fn("Stitching 24fps clips + master audio...")
            assembled_path, contact_sheet, assembled_probe = pipeline.assemble_24fps(
                job_dir=job_dir,
                audio_path=audio_path,
                timeline=timeline,
                log_fn=log_fn, fade=fade, hardware=opts.nvenc,
            )
            guard.certify(assembled_path)
            _update_job(
                job_id,
                assembled_file=assembled_path.name,
                contact_sheet_file=contact_sheet.name,
                assembled_probe=assembled_probe,
            )

        if task_kind in ("full", "upscale_only"):
            if task_kind == "upscale_only":
                assembled_path = job_dir / "assembled_24fps.mp4"
                if not guard.verified(assembled_path):
                    raise RuntimeError("Resume this job in Clean before upscaling.")

            # Phase 4: Upscale complete video at the end
            _update_job(job_id, phase="upscaling", eta_sec=None)
            log_fn(f"Upscaling complete video (mode={upscale_mode})...")
            final_path, final_probe = pipeline.upscale_complete_video(
                job_dir=job_dir,
                assembled_path=assembled_path,
                audio_path=audio_path,
                timeline=timeline,
                mode=upscale_mode,
                comfy_url=comfy_url,
                log_fn=log_fn,
                cancel_event=cancel_ev,
                relayvsr_chunk_len=int(settings.get("relayvsr_chunk_len", 16)),
                fade=fade, hardware=opts.nvenc,
            )
            guard.certify(final_path, assembled_path)
            _update_job(job_id, upscaled_file=final_path.name)
        else:
            final_path, final_probe = _finish_source(job_dir, job)

        # Phase 5 (Option A): Automated Blender 5.2 Cinematic Finishing Pass
        blender_preset = str(settings.get("blender_finish_preset", "none") or "none")
        if task_kind == "blender_finish_only" and blender_preset == "none":
            blender_preset = "cinematic_agx"
        if blender_preset != "none":
            _update_job(job_id, phase="finishing", eta_sec=None)
            final_path, final_probe = blender_tools.run_blender_finish(
                job_dir=job_dir,
                input_video=final_path,
                audio_path=audio_path,
                preset=blender_preset,
                drops=job.get("drops"),
                beat_reactive=bool(settings.get("blender_beat_reactive", True)),
                log_fn=log_fn,
                cancel_event=cancel_ev,
            )
            _update_job(job_id, blender_finished_file=final_path.name)

        if opts.pin:
            final_path = director.pin_frames(final_path,timeline,image_paths,opts.nvenc,log_fn)
            final_probe = pipeline.ffprobe_info(final_path)
        _update_job(
            job_id,
            status="completed",
            phase="completed",
            final_file=final_path.name,
            final_probe=final_probe,
            eta_sec=0,
            finished_at=_now_iso(),
        )
        log_fn("Music video generation complete!")

    except InterruptedError as e:
        log_fn(str(e))
        _update_job(job_id, status="cancelled", phase="cancelled", error="Cancelled by user")
    except Exception as e:
        log_fn(f"ERROR: {e}")
        _update_job(job_id, status="failed", phase="failed", error=str(e))
    finally:
        if upcoming:
            upcoming.close()


def _worker_loop() -> None:
    while True:
        job_id, task_kind = _job_queue.get()
        try:
            _run_job_pipeline(job_id, task_kind)
        except Exception as e:
            print(f"[worker] Unhandled error for {job_id}: {e}", flush=True)
        finally:
            _job_queue.task_done()


@app.on_event("startup")
def on_startup() -> None:
    _mark_stale_jobs_on_boot()
    t = threading.Thread(target=_worker_loop, daemon=True, name="mv-studio-worker")
    t.start()


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/api/comfy/status")
def comfy_status(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)) -> dict[str, Any]:
    try:
        return pipeline.check_comfy_status(url)
    except Exception as e:
        return {"online": False, "error": str(e)}


@app.get("/api/comfy/loras")
def comfy_loras(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)) -> dict[str, Any]:
    return pipeline.fetch_comfy_loras(url)


@app.get("/api/comfy/models")
def comfy_models(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)) -> dict[str, Any]:
    return pipeline.fetch_comfy_diffusion_models(url)


@app.get("/api/comfy/patches")
def comfy_patches(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)) -> dict[str, Any]:
    return pipeline.fetch_comfy_model_patches(url)


@app.get("/api/comfy/capabilities")
def comfy_capabilities(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)) -> dict[str, Any]:
    return pipeline.fetch_comfy_capabilities(url)


@app.get("/api/comfy/cinema")
def cinema_capabilities(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)):
    return cinema.capabilities(url)


@app.post("/api/comfy/free")
def comfy_free_memory(url: str = Query(default=pipeline.DEFAULT_COMFY_URL)) -> dict[str, Any]:
    pipeline.free_comfy_memory(url)
    try:
        st = pipeline.check_comfy_status(url)
    except Exception:
        st = {"online": False}
    return {"ok": True, "status": st}


@app.post("/api/library/rescan")
def library_rescan(
    scope: str = Query(default="all"),
    full_blender: bool = Query(default=False),
) -> dict[str, Any]:
    return blender_tools.trigger_inventory_rescan(scope=scope, full_blender=full_blender)


@app.get("/api/library/rescan/status")
def library_rescan_status() -> dict[str, Any]:
    return blender_tools.get_inventory_rescan_status()


@app.post("/api/comfy/photorealize")
async def comfy_photorealize(
    image: UploadFile = File(...),
    character_ref: UploadFile | None = File(default=None),
    comfy_url: str = Form(default=pipeline.DEFAULT_COMFY_URL),
    aspect_ratio: str = Form(default="auto"),
    vibe_prompt: str = Form(default=""),
    preserve_nsfw: bool = Form(default=True),
    keep_workflow_loras: bool = Form(default=False),
    unet_model: str = Form(default=""),
    custom_loras: str = Form(default=""),
) -> dict[str, Any]:
    _check_services(comfy=comfy_url)
    session_id = "photoreal_" + datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    out_dir = STAGES_DIR / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = Path(image.filename or "src.png").suffix.lower() or ".png"
    src_path = out_dir / f"source{ext}"
    with src_path.open("wb") as f:
        shutil.copyfileobj(image.file, f)

    char_path: Path | None = None
    if character_ref and character_ref.filename:
        cext = Path(character_ref.filename).suffix.lower() or ".png"
        char_path = out_dir / f"charref{cext}"
        with char_path.open("wb") as f:
            shutil.copyfileobj(character_ref.file, f)

    parsed_loras: list[dict[str, Any]] | None = None
    if custom_loras.strip():
        try:
            raw = json.loads(custom_loras)
            if isinstance(raw, list):
                parsed_loras = raw
        except Exception:
            parsed_loras = None
    cfg = _load_config()
    resolved_unet = unet_model.strip() or cfg.get("unet_model", pipeline.DEFAULT_H3_MODEL)
    out_png = out_dir / "photoreal.png"
    try:
        await asyncio.to_thread(
            pipeline.photorealize_image_with_h3,
            source_path=src_path,
            out_path=out_png,
            comfy_url=comfy_url,
            character_ref_path=char_path,
            vibe_prompt=vibe_prompt,
            preserve_nsfw=preserve_nsfw,
            aspect_ratio=aspect_ratio,
            unet_model=resolved_unet,
            custom_loras=parsed_loras,
            keep_workflow_loras=keep_workflow_loras,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Photoreal restyle failed: {e}") from e

    return {
        "ok": True,
        "session_id": session_id,
        "filename": out_png.name,
        "url": f"/api/blender/stages/{session_id}/{out_png.name}",
    }


@app.get("/api/llm/models")
def llm_models(
    base_url: str = Query(default=pipeline.DEFAULT_LLM_URL),
) -> dict[str, Any]:
    return pipeline.fetch_openai_models(base_url=base_url)


@app.get("/api/settings")
def get_settings() -> dict[str, Any]:
    return _load_config()


@app.post("/api/settings")
def save_settings(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    saved = _save_config(payload)
    return {"ok": True, "settings": saved}


@app.get("/api/blender/status")
def blender_status() -> dict[str, Any]:
    return blender_tools.get_blender_status()


@app.get("/api/blender/library/characters")
def blender_library_characters(include_broken: bool = Query(default=False)) -> dict[str, Any]:
    return blender_tools.list_blender_characters(include_broken=include_broken)


@app.get("/api/blender/library/preview/{asset_id}")
def blender_library_preview(asset_id: str) -> FileResponse:
    p = blender_tools.get_blender_preview_path(asset_id)
    if not p:
        raise HTTPException(status_code=404, detail="Character preview not found")
    return FileResponse(p)


@app.get("/api/blender/library/poses")
def blender_library_poses(
    q: str = Query(default=""),
    limit: int = Query(default=80),
) -> dict[str, Any]:
    poses = blender_tools.list_mustard_poses(query=q, limit=max(1, min(300, limit)))
    return {"ok": True, "poses": poses}


@app.get("/api/daz/library")
def daz_library_search(
    q: str = Query(default=""),
    figure: str = Query(default=""),
    asset_type: str = Query(default=""),
    limit: int = Query(default=40),
) -> dict[str, Any]:
    return blender_tools.search_daz_library(
        query=q,
        figure=figure,
        asset_type=asset_type,
        limit=max(1, min(120, limit)),
    )


@app.get("/api/daz/preview/{product_id}")
def daz_library_preview(product_id: str) -> FileResponse:
    p = blender_tools.get_daz_preview_path(product_id)
    if not p:
        raise HTTPException(status_code=404, detail="DAZ preview not found")
    return FileResponse(p)


@app.post("/api/daz/stage")
async def daz_library_stage(product_id: str = Form(...)) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(blender_tools.stage_daz_product, product_id=product_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"DAZ stage failed: {e}") from e


@app.post("/api/blender/character-sheet")
async def create_blender_character_sheet(
    character_id: str = Form(...),
    collections: str = Form(default=""),
    pose_name: str = Form(default=""),
    samples: int = Form(default=24),
) -> dict[str, Any]:
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    out_dir = PREVIS_DIR / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    col_list: list[str] = []
    if collections.strip():
        try:
            parsed = json.loads(collections)
            if isinstance(parsed, list):
                col_list = [str(x) for x in parsed if str(x).strip()]
        except Exception:
            col_list = [c.strip() for c in collections.split(",") if c.strip()]

    try:
        res = await asyncio.to_thread(
            blender_tools.render_character_turnaround_sheet,
            out_dir=out_dir,
            character_id=character_id,
            collections=col_list or None,
            pose_name=pose_name,
            samples=int(samples),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Character sheet render failed: {e}") from e

    return {
        "ok": True,
        "session_id": session_id,
        "character_id": res["character_id"],
        "width": res["width"],
        "height": res["height"],
        "sheet_url": f"/api/blender/previs/{session_id}/{res['sheet_file']}",
        "sheet_file": res["sheet_file"],
        "blend_url": f"/api/blender/previs/{session_id}/{res['blend_file']}" if res.get("blend_file") else "",
        "views": [
            {
                "filename": v["filename"],
                "label": v["label"],
                "url": f"/api/blender/previs/{session_id}/{v['filename']}",
            }
            for v in res["views"]
        ],
    }


@app.post("/api/blender/previs")
async def create_blender_previs(
    preset: str = Form(default="neon_stage"),
    camera_move: str = Form(default="orbit_arc"),
    aspect_ratio: str = Form(default="1:1 (Square)"),
    duration_sec: float = Form(default=5.0),
    accent_color: str = Form(default="#00d4ff"),
    character_id: str = Form(default=""),
    collections: str = Form(default=""),
    pose_name: str = Form(default=""),
    end_pose_name: str = Form(default=""),
    export_passes: bool = Form(default=True),
    samples: int = Form(default=12),
) -> dict[str, Any]:
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    out_dir = PREVIS_DIR / session_id
    out_dir.mkdir(parents=True, exist_ok=True)
    col_list: list[str] = []
    if collections.strip():
        try:
            parsed = json.loads(collections)
            if isinstance(parsed, list):
                col_list = [str(x) for x in parsed if str(x).strip()]
        except Exception:
            col_list = [c.strip() for c in collections.split(",") if c.strip()]

    resolved_ar = "1:1 (Square)" if aspect_ratio.lower() == "auto" else aspect_ratio
    try:
        res = await asyncio.to_thread(
            blender_tools.render_blender_previs_clip,
            out_dir=out_dir,
            preset=preset,
            camera_move=camera_move,
            aspect_ratio=resolved_ar,
            duration_sec=float(duration_sec),
            accent_color=accent_color,
            character_id=character_id,
            character_collections=col_list or None,
            pose_name=pose_name,
            end_pose_name=end_pose_name,
            export_passes=bool(export_passes),
            samples=int(samples),
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Pre-Vis render failed: {e}") from e

    return {
        "ok": True,
        "session_id": session_id,
        "preset": res["preset"],
        "camera_move": res["camera_move"],
        "width": res["width"],
        "height": res["height"],
        "frames": res["frames"],
        "video_url": f"/api/blender/previs/{session_id}/{res['video_file']}",
        "video_file": res["video_file"],
        "first_frame_url": f"/api/blender/previs/{session_id}/{res['first_frame_file']}",
        "first_frame_file": res["first_frame_file"],
        "blend_url": f"/api/blender/previs/{session_id}/{res['blend_file']}" if res.get("blend_file") else "",
        "depth_video_url": f"/api/blender/previs/{session_id}/{res['depth_video_file']}" if res.get("depth_video_file") else "",
        "normal_video_url": f"/api/blender/previs/{session_id}/{res['normal_video_file']}" if res.get("normal_video_file") else "",
    }


@app.get("/api/blender/previs/{session_id}/{filename}")
def serve_blender_previs_file(session_id: str, filename: str) -> FileResponse:
    pdir = _child_dir(PREVIS_DIR, session_id)
    target = (pdir / filename).resolve()
    if not pdir.is_relative_to(PREVIS_DIR.resolve()) or not target.is_relative_to(pdir) or not target.is_file():
        raise HTTPException(status_code=404, detail="Pre-Vis file not found")
    if target.suffix.lower() not in {".jpg",".jpeg",".png",".webp",".bmp",".gif",".mp4",".mkv",
                                     ".mov",".webm",".wav",".mp3",".aac",".m4a",".ogg",".flac",".blend",".zip"}:
        raise HTTPException(404, "Media file required")
    return FileResponse(target)


@app.post("/api/blender/stage")
async def create_blender_stage(
    preset: str = Form(default="neon_stage"),
    aspect_ratio: str = Form(default="1:1 (Square)"),
    num_angles: int = Form(default=4),
    accent_color: str = Form(default="#00d4ff"),
    stage_mode: str = Form(default="empty_stage"),
    character_id: str = Form(default=""),
    character_collections: str = Form(default=""),
    pose_name: str = Form(default=""),
    subject_image: UploadFile | None = File(default=None),
) -> dict[str, Any]:
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    stage_dir = STAGES_DIR / session_id
    stage_dir.mkdir(parents=True, exist_ok=True)

    subj_path: Path | None = None
    if subject_image and subject_image.filename:
        ext = Path(subject_image.filename).suffix.lower() or ".png"
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            ext = ".png"
        subj_path = stage_dir / f"subject{ext}"
        with subj_path.open("wb") as f:
            shutil.copyfileobj(subject_image.file, f)

    col_list: list[str] = []
    if character_collections.strip():
        try:
            parsed = json.loads(character_collections)
            if isinstance(parsed, list):
                col_list = [str(x) for x in parsed if str(x).strip()]
        except Exception:
            col_list = [c.strip() for c in character_collections.split(",") if c.strip()]

    resolved_ar = aspect_ratio
    if resolved_ar.lower() == "auto":
        resolved_ar = pipeline.detect_aspect_ratio(subj_path) if subj_path else "1:1 (Square)"

    try:
        res = await asyncio.to_thread(
            blender_tools.render_blender_stage_anchors,
            out_dir=stage_dir,
            preset=preset,
            aspect_ratio=resolved_ar,
            num_angles=int(num_angles),
            accent_color=accent_color,
            stage_mode=stage_mode,
            subject_image=subj_path,
            character_id=character_id,
            character_collections=col_list or None,
            pose_name=pose_name,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Blender stage render failed: {e}") from e

    return {
        "ok": True,
        "session_id": session_id,
        "preset": res["preset"],
        "aspect_ratio": res["aspect_ratio"],
        "width": res["width"],
        "height": res["height"],
        "blend_url": f"/api/blender/stages/{session_id}/{res['blend_file']}" if res.get("blend_file") else "",
        "images": [
            {
                "filename": item["filename"],
                "label": item["label"],
                "url": f"/api/blender/stages/{session_id}/{item['filename']}",
            }
            for item in res["images"]
        ],
    }


@app.get("/api/blender/stages/{session_id}/{filename}")
def serve_blender_stage_file(session_id: str, filename: str) -> FileResponse:
    stage_dir = _child_dir(STAGES_DIR, session_id)
    target = (stage_dir / filename).resolve()
    if not stage_dir.is_relative_to(STAGES_DIR.resolve()) or not target.is_relative_to(stage_dir) or not target.is_file():
        raise HTTPException(status_code=404, detail="Stage file not found")
    if target.suffix.lower() not in {".jpg",".jpeg",".png",".webp",".bmp",".gif",".mp4",".mkv",
                                     ".mov",".webm",".wav",".mp3",".aac",".m4a",".ogg",".flac",".blend",".zip"}:
        raise HTTPException(404, "Media file required")
    return FileResponse(target)


app.post("/api/storyboard/preview")(draft.preview)
app.post("/api/storyboard/scenes")(song_edit.analyze_scenes)


@app.get("/api/storyboard/capabilities")
def storyboard_capabilities():
    return {"nsfw_mode": True}


@app.post("/api/storyboard/write")
def write_board(payload: storyboard.Request):
    try:
        return {"actions": storyboard.write(payload, _load_config())}
    except (ValueError,KeyError,TypeError,IndexError) as exc:
        raise HTTPException(422,"AI returned an incomplete board. Check the story and saved model settings.") from exc
    except (OSError,RuntimeError) as exc:
        raise HTTPException(502,"Cannot reach the saved text model. Check AI Engine or use one line per shot.") from exc


@app.post("/api/jobs/{job_id}/clips/{idx}/compare")
def compare_shot(job_id: str, idx: int):
    job=_load_job(job_id)
    shot=next((c for c in job["timeline"] if c["idx"]==idx),None)
    path=JOBS_DIR/job_id/"clips"/f"clip_{idx:02d}_24fps.mp4"
    if not shot or shot.get('needs_render') or not shot.get("story_beat") or not guard.verified(path):
        raise HTTPException(409,"Choose a Clean clip with a storyboard action.")
    cfg=_load_config()
    if not cfg.get("llm_base_url") or not cfg.get("llm_model"):
        raise HTTPException(400,"Save a vision-capable AI model in AI Engine first.")
    try:
        return storyboard.compare(path,shot,cfg)
    except (OSError,ValueError,RuntimeError,KeyError,IndexError,TypeError,subprocess.SubprocessError) as exc:
        raise HTTPException(502,"Could not compare this clip. Check that the saved AI model accepts images.") from exc


@app.get("/api/director")
def director_status():
    return {"fps":pipeline.FPS, "version":2,"nvenc":director.nvenc_available()}


@app.post("/api/jobs")
def create_job(
    direction: str = Form("{}"),
    project_title: str = Form(default=""),
    images: list[UploadFile] = File(default=[]),
    character_refs: list[UploadFile] = File(default=[]),
    motion_ref_video: UploadFile | None = File(default=None),
    control_video: UploadFile | None = File(default=None),
    audio: UploadFile = File(...),
    vocal_stem: UploadFile | None = File(default=None),
    comfy_url: str = Form(default=pipeline.DEFAULT_COMFY_URL),
    upscale_mode: str = Form(default="relayvsr_2x"),
    blender_finish_preset: str = Form(default="none"),
    blender_beat_reactive: bool = Form(default=True),
    ref_image_size: str = Form(default="match"),
    chain_frames: int = Form(default=5),
    ref_binding_strength: float = Form(default=1.25),
    plan_only: bool = Form(default=False),
    fun_controlnet_patch: str = Form(default=""),
    fun_controlnet_strength: float = Form(default=0.85),
    aspect_ratio: str = Form(default="auto"),
    clip_seconds: float = Form(default=12.0),
    image_mode: str = Form(default="sections"),
    story_prompt: str = Form(default=""),
    vibe_prompt: str = Form(default=""),
    lyrics_notes: str = Form(default=""),
    keep_workflow_loras: bool = Form(default=False),
    prompt_ai_mode: str = Form(default="comfy_vlm"),
    preserve_nsfw: bool = Form(default=True),
    auto_lyrics: bool = Form(default=True),
    llm_base_url: str = Form(default=pipeline.DEFAULT_LLM_URL),
    llm_model: str = Form(default=""),
    custom_loras: str = Form(default=""),
    unet_model: str = Form(default=""),
    relayvsr_chunk_len: int = Form(default=16),
) -> dict[str, Any]:
    _check_services(comfy=comfy_url, llm=llm_base_url)
    try:
        opts = director.Options.model_validate_json(direction)
    except ValueError as exc:
        raise HTTPException(400, "Invalid director settings. Check the range and images.") from exc
    opts.adaptive = False
    if opts.steppe:
        # Steppe doubles both dimensions inside each shot. Avoid a second upscale.
        upscale_mode = "none"
    if vocal_stem and vocal_stem.filename:
        opts.sync_vocals=True
    blender_finish_preset = blender_finish_preset.strip() or "none"
    if blender_finish_preset not in blender_tools.BLENDER_FINISH_PRESETS:
        raise HTTPException(400, "Unknown Blender finish.")
    valid_images = [u for u in images if u and u.filename]
    valid_char_refs = [u for u in character_refs if u and u.filename][:4]
    try:
        ref_plan = h3_identity.resolve(opts.reference_roles, len(valid_char_refs), opts.identity_notes)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not valid_images and not valid_char_refs:
        raise HTTPException(
            status_code=400,
            detail="Please upload at least one picture or a character reference sheet.",
        )
    if not audio or not audio.filename:
        raise HTTPException(status_code=400, detail="Please upload an audio track.")

    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    job_dir = JOBS_DIR / job_id
    inputs_dir = job_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)

    saved_images: list[str] = []
    for idx, up in enumerate(valid_images):
        ext = Path(up.filename or "image.png").suffix.lower() or ".png"
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            ext = ".png"
        fname = f"img_{idx + 1:02d}{ext}"
        dest = inputs_dir / fname
        with dest.open("wb") as f:
            shutil.copyfileobj(up.file, f)
        saved_images.append(fname)

    saved_char_refs: list[str] = []
    for idx, up in enumerate(valid_char_refs):
        ext = Path(up.filename or "charref.png").suffix.lower() or ".png"
        if ext not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
            ext = ".png"
        fname = f"charref_{idx + 1:02d}{ext}"
        dest = inputs_dir / fname
        with dest.open("wb") as f:
            shutil.copyfileobj(up.file, f)
        saved_char_refs.append(fname)

    saved_motion_ref = ""
    if motion_ref_video and motion_ref_video.filename:
        m_ext = Path(motion_ref_video.filename).suffix.lower() or ".mp4"
        if m_ext not in (".mp4", ".mov", ".webm", ".mkv", ".avi"):
            m_ext = ".mp4"
        saved_motion_ref = f"motion_ref{m_ext}"
        m_dest = inputs_dir / saved_motion_ref
        with m_dest.open("wb") as f:
            shutil.copyfileobj(motion_ref_video.file, f)

    saved_control_video = ""
    if control_video and control_video.filename:
        c_ext = Path(control_video.filename).suffix.lower() or ".mp4"
        if c_ext not in (".mp4", ".mov", ".webm", ".mkv", ".avi"):
            c_ext = ".mp4"
        saved_control_video = f"control_pass{c_ext}"
        c_dest = inputs_dir / saved_control_video
        with c_dest.open("wb") as f:
            shutil.copyfileobj(control_video.file, f)

    audio_ext = Path(audio.filename).suffix.lower() or ".mp3"
    audio_fname = f"song{audio_ext}"
    audio_dest = inputs_dir / audio_fname
    with audio_dest.open("wb") as f:
        shutil.copyfileobj(audio.file, f)

    try:
        audio_info = director.audio_analysis(audio_dest) if opts.warm else pipeline.analyze_audio(audio_dest)
    except Exception as e:
        shutil.rmtree(job_dir, ignore_errors=True)
        raise HTTPException(status_code=400, detail=f"Could not decode audio file: {e}") from e

    try:
        timeline = director.plan(audio_info,len(saved_images),clip_seconds,image_mode,chain_frames,opts)
        timed=song_edit.timed_text(lyrics_notes,audio_info["duration"],opts.sync_vocals)
        guide_name=""
        begin, end = director.window(opts,audio_info["duration"])
        if timed:
            song_edit.assign_cues(timeline,timed,begin/24)
            lyrics_notes=""
        if vocal_stem and vocal_stem.filename:
            stem=inputs_dir/"vocal_source"
            with stem.open("wb") as dest:
                shutil.copyfileobj(vocal_stem.file,dest)
            if abs(pipeline.probe_audio_duration(stem)-audio_info["duration"])>.25:
                raise ValueError("Use a vocal stem exported from 0:00 with the same length as the full mix (within 0.25 s).")
            guide_name="vocal_guide.wav"
            director.cut_audio(stem,inputs_dir/guide_name,begin,end)
        if begin or end != round(audio_info["duration"]*pipeline.FPS):
            audio_fname = "selection.wav"
            selected_path = inputs_dir/audio_fname
            director.cut_audio(audio_dest,selected_path,begin,end)
            audio_info = pipeline.analyze_audio(selected_path)
            story_prompt = director.selected_text(story_prompt,timeline)
            lyrics_notes = director.selected_text(lyrics_notes,timeline)
            project_title = f"{project_title.strip() or Path(audio.filename).stem} [{begin/24:.2f}–{end/24:.2f}s]"
        if aspect_ratio.lower()=="auto":
            first = opts.first if opts.mode in {"anchors","loop","cuts"} else 0
            resolved_ar = pipeline.detect_aspect_ratio(inputs_dir / saved_images[first]) if saved_images else "1:1 (Square)"
        else:
            resolved_ar = aspect_ratio
        pipeline.recompile_timeline_prompts(timeline, vibe_prompt=vibe_prompt,
            manual_lyrics_notes=lyrics_notes, preserve_nsfw=preserve_nsfw,
            story_prompt=story_prompt,num_char_refs=len(saved_char_refs),has_motion_ref=bool(saved_motion_ref))
        h3_identity.bind_timeline(timeline, ref_plan, len(saved_char_refs), bool(saved_motion_ref))
    except Exception as exc:
        shutil.rmtree(job_dir,ignore_errors=True)
        raise HTTPException(400,str(exc)) from exc

    parsed_loras: list[dict[str, Any]] | None = None
    if custom_loras.strip():
        try:
            raw_loras = json.loads(custom_loras)
            if isinstance(raw_loras, list):
                parsed_loras = [
                    {
                        "on": bool(x.get("on", True)),
                        "lora": str(x.get("lora", "")).strip(),
                        "strength": float(x.get("strength", 1.0)),
                    }
                    for x in raw_loras
                    if isinstance(x, dict) and str(x.get("lora", "")).strip()
                ]
        except Exception as e:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise HTTPException(status_code=400, detail=f"Invalid custom_loras JSON: {e}") from e
    if parsed_loras is None:
        parsed_loras = _load_config().get("custom_loras", copy.deepcopy(pipeline.DEFAULT_WORKFLOW_LORAS))
    resolved_unet = unet_model.strip() or _load_config().get("unet_model", pipeline.DEFAULT_H3_MODEL)

    resolved_unet, parsed_loras = pipeline.sampling_inputs(opts.sampling, resolved_unet, parsed_loras)
    if opts.sampling in ("ref2v_4step", cinema.PI):
        keep_workflow_loras = False

    job_data: dict[str, Any] = {
        "job_id": job_id,
        "title": project_title.strip()[:100] or Path(audio.filename).stem,
        "status": "queued",
        "phase": "queued",
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "input_images": saved_images,
        "character_refs": saved_char_refs,
        "motion_ref_video": saved_motion_ref,
        "control_video": saved_control_video,
        "input_audio": audio_fname,
        "vocal_guide": guide_name,
        "timed_lyrics": bool(timed),
        "original_audio_name": audio.filename,
        "director": opts.model_dump(),
        "selection": [begin/24,end/24],
        "aspect_ratio": resolved_ar,
        "audio_duration": audio_info["duration"],
        "waveform": audio_info["waveform"],
        "drops": audio_info["drops"],
        "analysis_done": False,
        "plan_only": plan_only,
        "character_descriptions": [],
        "image_descriptions": [],
        "transcript_segments": [],
        "timeline": timeline,
        "total_clips": len(timeline),
        "current_clip": 0,
        "completed_clips": {},
        "eta_sec": None,
        "settings": {
            "comfy_url": comfy_url.rstrip("/"),
            "upscale_mode": upscale_mode,
            "blender_finish_preset": blender_finish_preset,
            "blender_beat_reactive": blender_tools.finish_beats(blender_finish_preset, blender_beat_reactive),
            "ref_image_size": "max" if ref_image_size.strip().lower() == "max" else "match",
            "chain_frames": 5 if int(chain_frames) >= 5 else 1,
            "ref_binding_strength": float(ref_binding_strength),
            "fun_controlnet_patch": fun_controlnet_patch.strip(),
            "fun_controlnet_strength": float(fun_controlnet_strength),
            "aspect_ratio": aspect_ratio,
            "clip_seconds": clip_seconds,
            **guard.profile(opts.sampling),
            "image_mode": image_mode,
            "story_prompt": story_prompt.strip(),
            "vibe_prompt": vibe_prompt,
            "lyrics_notes": lyrics_notes,
            "keep_workflow_loras": keep_workflow_loras,
            "prompt_ai_mode": prompt_ai_mode,
            "preserve_nsfw": preserve_nsfw,
            "auto_lyrics": auto_lyrics,
            "llm_base_url": llm_base_url.strip(),
            "llm_model": llm_model.strip(),
            "unet_model": resolved_unet,
            "custom_loras": parsed_loras,
            "relayvsr_chunk_len": max(8, min(32, int(relayvsr_chunk_len))),
        },
        "logs": [
            f"[{datetime.now().strftime('%H:%M:%S')}] Job created: {len(saved_images)} scene picture(s), "
            f"{len(saved_char_refs)} character ref(s), "
            f"{audio_info['duration']:.1f}s track, {len(timeline)} fast 24fps clips ({resolved_ar}), "
            f"upscale={upscale_mode}."
        ],
    }
    _save_job(job_data)
    _job_queue.put((job_id, "plan_only" if plan_only else "full"))
    return job_data


@app.get("/api/jobs")
def list_jobs() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for d in sorted(JOBS_DIR.iterdir(), reverse=True):
        jf = d / "job.json"
        if d.is_dir() and jf.exists():
            try:
                j = _load_job(d.name)
                completed = {k:v for k,v in (j.get("completed_clips") or {}).items() if v.get("clean_check") == guard.VERSION}
                first_clip_thumb = None
                if isinstance(completed, dict) and completed:
                    for ck in sorted(completed.keys(), key=lambda x: int(x) if str(x).isdigit() else 9999):
                        cd = completed.get(ck) or {}
                        first_clip_thumb = cd.get("thumb") or cd.get("lastframe")
                        if first_clip_thumb:
                            break
                settings = j.get("settings") or {}
                items.append(
                    {
                        "job_id": j["job_id"],
                        "title": j.get("title", j["job_id"]),
                        "status": j.get("status"),
                        "phase": j.get("phase"),
                        "plan_only": bool(j.get("plan_only")),
                        "created_at": j.get("created_at"),
                        "finished_at": j.get("finished_at"),
                        "audio_duration": j.get("audio_duration"),
                        "current_clip": j.get("current_clip", 0),
                        "total_clips": j.get("total_clips", 0),
                        "completed_count": len(completed) if isinstance(completed, dict) else 0,
                        "aspect_ratio": j.get("aspect_ratio"),
                        "upscale_mode": settings.get("upscale_mode"),
                        "blender_finish_preset": settings.get("blender_finish_preset"),
                        "unet_model": settings.get("unet_model"),
                        "story_prompt": (settings.get("story_prompt") or "")[:180],
                        "thumb_image": j["input_images"][0] if j.get("input_images") else (j["character_refs"][0] if j.get("character_refs") else None),
                        "first_clip_thumb": first_clip_thumb,
                        "final_file": j.get("final_file"),
                        "assembled_file": j.get("assembled_file"),
                        "upscaled_file": j.get("upscaled_file"),
                        "blender_finished_file": j.get("blender_finished_file"),
                        "contact_sheet_file": j.get("contact_sheet_file"),
                        "has_char_refs": bool(j.get("character_refs")),
                        "has_motion_ref": bool(j.get("motion_ref_video")),
                        "favorite": bool(j.get("favorite", False)),
                    }
                )
            except Exception:
                pass
    return items[:200]


@app.get("/api/gallery/assets")
def list_gallery_assets() -> dict[str, Any]:
    previs_items: list[dict[str, Any]] = []
    image_items: list[dict[str, Any]] = []

    if PREVIS_DIR.exists():
        for d in sorted(PREVIS_DIR.iterdir(), reverse=True)[:60]:
            if not d.is_dir():
                continue
            sid = d.name
            created_at = datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")
            mp4 = d / "previs_motion.mp4"
            ff = d / "previs_first_frame.png"
            if mp4.is_file():
                cfg: dict[str, Any] = {}
                cfg_p = d / "previs_cfg.json"
                if cfg_p.is_file():
                    try:
                        cfg = json.loads(cfg_p.read_text(encoding="utf-8"))
                    except Exception:
                        cfg = {}
                previs_items.append(
                    {
                        "session_id": sid,
                        "preset": str(cfg.get("preset") or "neon_stage"),
                        "camera_move": str(cfg.get("camera_move") or "orbit_arc"),
                        "frames": int(cfg.get("frames") or 120),
                        "created_at": created_at,
                        "video_file": mp4.name,
                        "video_url": f"/api/blender/previs/{sid}/{mp4.name}",
                        "first_frame_file": ff.name if ff.is_file() else "",
                        "first_frame_url": f"/api/blender/previs/{sid}/{ff.name}" if ff.is_file() else "",
                        "depth_video_url": f"/api/blender/previs/{sid}/previs_depth.mp4" if (d / "previs_depth.mp4").is_file() else "",
                        "normal_video_url": f"/api/blender/previs/{sid}/previs_normal.mp4" if (d / "previs_normal.mp4").is_file() else "",
                        "blend_url": f"/api/blender/previs/{sid}/previs_scene.blend" if (d / "previs_scene.blend").is_file() else "",
                    }
                )
            sheet = d / "character_sheet.png"
            if sheet.is_file():
                blend_name = next((p.name for p in d.glob("*.blend")), "")
                image_items.append(
                    {
                        "session_id": sid,
                        "filename": sheet.name,
                        "kind": "character_sheet",
                        "preset": "character_turnaround",
                        "label": "3D Turnaround Sheet (2x2)",
                        "url": f"/api/blender/previs/{sid}/{sheet.name}",
                        "blend_url": f"/api/blender/previs/{sid}/{blend_name}" if blend_name else "",
                        "created_at": created_at,
                    }
                )

    if STAGES_DIR.exists():
        for d in sorted(STAGES_DIR.iterdir(), reverse=True)[:60]:
            if not d.is_dir():
                continue
            sid = d.name
            created_at = datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")
            cfg_s: dict[str, Any] = {}
            cfg_sp = d / "stage_cfg.json"
            if cfg_sp.is_file():
                try:
                    cfg_s = json.loads(cfg_sp.read_text(encoding="utf-8"))
                except Exception:
                    cfg_s = {}
            preset = str(cfg_s.get("preset") or "")
            blend_url = f"/api/blender/stages/{sid}/stage_scene.blend" if (d / "stage_scene.blend").is_file() else ""
            for p in sorted(d.glob("*.png")):
                if p.name == "subject.png" or p.name.startswith("charref"):
                    continue
                if p.name == "photoreal.png":
                    kind = "photoreal"
                    label = "Photoreal H3 Restyle"
                elif p.name == "character_sheet.png":
                    kind = "character_sheet"
                    label = "Character Turnaround Sheet"
                else:
                    kind = "stage"
                    label = p.stem.replace("_", " ").title()
                image_items.append(
                    {
                        "session_id": sid,
                        "filename": p.name,
                        "kind": kind,
                        "preset": preset or kind,
                        "label": label,
                        "url": f"/api/blender/stages/{sid}/{p.name}",
                        "blend_url": blend_url,
                        "created_at": created_at,
                    }
                )

    image_items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return {"ok": True, "previs": previs_items[:48], "images": image_items[:120]}


@app.post("/api/jobs/{job_id}/favorite")
def set_job_favorite(job_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _load_job(job_id)
    fav = bool(payload.get("favorite", True)) if isinstance(payload, dict) else True
    _update_job(job_id, favorite=fav)
    return {"ok": True, "job_id": job_id, "favorite": fav}


@app.post("/api/jobs/{job_id}/rename")
def rename_job(job_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    _load_job(job_id)
    title = str(payload.get("title", "")).strip()[:120] if isinstance(payload, dict) else ""
    if not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty.")
    _update_job(job_id, title=title)
    return {"ok": True, "job_id": job_id, "title": title}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str) -> dict[str, Any]:
    job = _load_job(job_id)
    if job.get("status") in ("running", "queued"):
        raise HTTPException(status_code=409, detail="Cannot delete an active queued or running job.")
    job_dir = _child_dir(JOBS_DIR, job_id)
    if not job_dir.is_relative_to(JOBS_DIR.resolve()) or not job_dir.exists():
        raise HTTPException(status_code=404, detail="Job folder not found")
    shutil.rmtree(job_dir)
    return {"ok": True, "job_id": job_id}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    return _load_job(job_id)


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str) -> dict[str, Any]:
    job = _load_job(job_id)
    ev = _cancel_events.setdefault(job_id, threading.Event())
    ev.set()
    pipeline.interrupt_comfy(job["settings"]["comfy_url"])
    _append_log(job_id, "Cancellation requested...")
    return {"ok": True, "job_id": job_id}


@app.post("/api/jobs/{job_id}/resume")
def resume_job(job_id: str, plan_only: bool = False) -> dict[str, Any]:
    job = _load_job(job_id)
    if job.get("status") in ("running", "queued"):
        return {"ok": True, "message": "Job is already queued or running."}
    if job.get("status") == "awaiting_approval":
        raise HTTPException(409, "Review and approve the storyboard before rendering.")
    plan_only = plan_only or bool(job.get("plan_only"))
    cfg = _load_config()
    settings = dict(job.get("settings", {}))
    for k in (
        "prompt_ai_mode",
        "llm_base_url",
        "llm_model",
        "preserve_nsfw",
        "auto_lyrics",
        "unet_model",
        "custom_loras",
        "blender_finish_preset",
        "blender_beat_reactive",
        "ref_image_size",
        "chain_frames",
        "ref_binding_strength",
        "vae_mode",
        "low_vram_mode",
        "attention_accel",
        "diffusion_cache",
        "speed_preset",
        "free_vram_before_vae",
        "adaln_lora_fix",
        "torch_compile",
        "relayvsr_chunk_len",
    ):
        if k not in settings or (k == "llm_model" and not settings.get(k) and cfg.get(k)):
            settings[k] = cfg[k]
    _update_job(job_id, status="queued", phase="queued", error=None, plan_only=plan_only,
                settings={**settings, **guard.job_profile(job)})
    _append_log(job_id, "Resuming storyboard planning only." if plan_only else "Resuming job from last completed step...")
    _job_queue.put((job_id, "plan_only" if plan_only else "full"))
    return {"ok": True, "job_id": job_id, "plan_only": plan_only}


@app.get("/api/images/status")
def image_readiness(engine: str = "image"):
    url = _load_config()["comfy_url"]
    try:
        if engine=="clean":
            status=pipeline.check_comfy_status(url)
            return dict(ready=True, url=url, gpu=status["gpu"], vram=status["vram_total_gb"],
                        missing=[],files={"diffusion_models":_load_config()["unet_model"]})
        return {**h3_image.inventory(url,engine), "url":url}
    except Exception as exc:
        raise HTTPException(502, f"Cannot check the saved ComfyUI server. {str(exc)[:180]}") from exc


@app.post("/api/images/generate")
def generate_image(prompt: str = Form(..., max_length=3000), options: str = Form(...),
                   aspect: str = Form(...), reference: UploadFile | None = File(None),
                   mask: UploadFile | None = File(None)):
    settings = _load_config()
    try:
        direction = h3_image.Direction.model_validate_json(options)
        if not prompt.strip():
            raise ValueError("Describe a character or a shot first.")
        h3_image.dimensions(aspect, direction.size)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            refs = []
            if reference:
                refs.append(root/"master.png")
                h3_image.save_reference(reference.file, refs[0], preserve_alpha=direction.edit_mode!="shot")
            cropped=False
            if (refs and direction.face_crop and direction.edit_mode!="recolor"
                    and direction.engine!="clean" and face_review.crop(refs[0],root/"detail.png")):
                refs.append(root/"detail.png")
                cropped=True
            if direction.edit_mode!="shot":
                result=precision_edit.apply(settings["comfy_url"],prompt,direction,refs,
                                            mask.file if mask else None,root)
            elif direction.engine!="clean":
                text = ("Use <Picture 1> as the original lead reference. " if refs and direction.engine=="image" else "")
                text += prompt.strip() + " " + direction.instructions(bool(refs))
                if cropped:
                    text += " Use "+("<Picture 2>" if direction.engine=="image" else "image 2")+" only as a close-up of the same face."
                result = h3_image.generate(settings["comfy_url"], text, refs, aspect, direction.size, root, direction.engine)
            else:
                if not refs:
                    raise ValueError("Clean stills need an uploaded reference. Choose H3 Image for text to image.")
                job = dict(settings={**settings,"keep_workflow_loras":False,"custom_loras":[]},
                           job_id=uuid.uuid4().hex[:12], aspect_ratio=aspect, character_refs=["master.png"])
                result = board_stills.generate(job, dict(idx=1, story_beat=prompt), root, direction)
                cropped=result.get("face_crop",False)
            output = root/result["file"]
            review = face_review.check(refs[0], output) if refs else "none"
            if direction.strict and refs:
                _require_face(review)
            return Response(output.read_bytes(), media_type="image/png",
                            headers={"X-Image-Seed": str(result["seed"]), "Cache-Control":"no-store",
                                     "X-Face-Crop":"yes" if cropped else "no",
                                     "X-Face-Review":review})
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)[:500]) from exc
    except Exception as exc:
        raise HTTPException(502, f"Image generation failed. {str(exc)[:400]}") from exc


def _require_face(review):
    if review!="similar":
        reason={"drift":"the face differs from the master","manual":"one clear face could not be found in both images",
                "unavailable":"the local face checker is unavailable"}
        raise HTTPException(409, "Strict identity rejected this take because "+reason.get(review,"the face could not be checked")+".")


_making_stills: set[str] = set()


def _review_shot(job, idx, interior=False):
    if job.get("status") != "awaiting_approval" or job.get("completed_clips"):
        raise HTTPException(409, "Make stills during storyboard review, before rendering clips.")
    shot = next((s for s in job["timeline"] if s["idx"] == idx), None)
    if not shot:
        raise HTTPException(404, "Shot not found.")
    if shot.get("pin_start") and not interior:
        raise HTTPException(409, "This shot has a pinned start frame.")
    return shot


@app.post("/api/jobs/{job_id}/clips/{idx}/still")
def generate_still(job_id: str, idx: int, direction: h3_image.Direction | None = None):
    with _job_lock:
        job = _read_job_locked(job_id)
        shot = _review_shot(job, idx)
        if direction and direction.edit_mode!="shot":
            raise HTTPException(400,"Painted edits are available in Image Studio.")
        if job_id in _making_stills:
            raise HTTPException(409, "A still is already being made for this storyboard.")
        _making_stills.add(job_id)
    try:
        # ComfyUI can take minutes. Never hold the job storage lock while waiting.
        draft = board_stills.generate(job, shot, JOBS_DIR/job_id/"inputs", direction)
        refs = job.get("character_refs", [])
        if refs and not shot.get("cutaway"):
            lead = (shot.get("reference_plan") or {}).get("primary",1)-1
            folder = JOBS_DIR/job_id/"inputs"
            if (folder/refs[lead]).is_file():
                draft["face_review"] = face_review.check(folder/refs[lead],folder/draft["file"])
            if direction and direction.strict:
                _require_face(draft.get("face_review"))
        with _job_lock:
            current = _read_job_locked(job_id)
            if _review_shot(current, idx) != shot:
                raise HTTPException(409, "This shot changed. Make a fresh still.")
            entry = current.setdefault("board_stills", {}).setdefault(str(idx), {})
            entry["draft"] = draft
            _write_job_locked(job_id, current)
            return entry
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"Shot {idx} still failed. {str(exc)[:500]}") from exc
    finally:
        with _job_lock:
            _making_stills.discard(job_id)


@app.post("/api/jobs/{job_id}/clips/{idx}/still/selection")
def select_still(job_id: str, idx: int, payload: dict[str, Any] = Body(...)):
    with _job_lock:
        job = _read_job_locked(job_id)
        choice = payload.get("action")
        shot = _review_shot(job, idx, interior=choice in ("guide","remove_guide"))
        entry = job.setdefault("board_stills", {}).setdefault(str(idx), {})
        if choice in ("guide","remove_guide"):
            if job_id in _making_stills:
                raise HTTPException(409,"Wait for this storyboard's still to finish.")
            frame = payload.get("frame")
            name = payload.get("file")
            guides = entry.setdefault("guides", [])
            if type(frame) is not int or not 0 < frame < shot["visible_frames"]-1:
                raise HTTPException(400,"Choose a time inside the shot, away from both endpoints.")
            if choice == "remove_guide":
                item = next((g for g in guides if g["frame"]==frame and g["file"]==name), None)
                if not item:
                    raise HTTPException(409,"Guide changed. Reopen this shot.")
                guides.remove(item)
            else:
                if len(guides)>=3 or any(g["frame"]==frame for g in guides):
                    raise HTTPException(409,"Choose up to three different times per shot.")
                draft = entry.get("draft")
                candidate = draft if draft and draft["file"]==name else None
                if not candidate and name not in job.get("input_images", []):
                    raise HTTPException(409,"Select a current draft or an existing scene.")
                path = JOBS_DIR/job_id/"inputs"/name
                if not path.is_file():
                    raise HTTPException(409,"The selected guide image is missing.")
                review = (candidate or {}).get("face_review")
                if payload.get("strict") is True and job.get("character_refs") and not shot.get("cutaway"):
                    if not candidate:
                        lead = (shot.get("reference_plan") or {}).get("primary",1)-1
                        review = face_review.check(path.parent/job["character_refs"][lead],path)
                    _require_face(review)
                if review=="drift" and payload.get("accept_drift") is not True:
                    raise HTTPException(409,"Review the possible face change before using this guide.")
                fingerprint = guard.fingerprint(path)
                if candidate:
                    if fingerprint != candidate["sha256"]:
                        raise HTTPException(409,"The draft changed. Make a fresh still.")
                    entry.pop("draft")
                guides.append(dict(frame=frame,file=name,sha256=fingerprint))
                guides.sort(key=lambda g:g["frame"])
            _write_job_locked(job_id,job)
            return entry
        key = "approved" if choice == "restore" else "draft"
        if not entry.get(key) or entry[key]["file"] != payload.get("file"):
            raise HTTPException(409, "This still changed. Reopen the storyboard.")
        if choice == "use":
            if payload.get("strict") is True and job.get("character_refs") and not _review_shot(job,idx).get("cutaway"):
                _require_face(entry["draft"].get("face_review"))
            if entry["draft"].get("face_review")=="drift" and payload.get("accept_drift") is not True:
                raise HTTPException(409, "Possible face drift. Compare the original and confirm this take first.")
            if payload.get("bridge") is True:
                prev = next((s for s in job["timeline"] if s["idx"] == idx-1), None)
                if not prev or prev.get("pin_end") or prev.get("end_image") is not None:
                    raise HTTPException(409, "The previous shot has no free end frame.")
                entry["draft"]["bridge"] = True
            else:
                entry["draft"].pop("bridge", None)
            entry["approved"] = entry.pop("draft")
        elif choice in ("restore", "discard"):
            removed = entry.pop(key)
            if choice == "restore":
                entry.setdefault("draft", removed)
        else:
            raise HTTPException(400, "Unknown still selection.")
        _write_job_locked(job_id, job)
        return entry


@app.post("/api/jobs/{job_id}/start-render")
def start_render_storyboard(job_id: str) -> dict[str, Any]:
    with _job_lock:
        job = _read_job_locked(job_id)
        if job.get("status") in ("running", "queued"):
            return {"ok": True, "message": "Job is already queued or running."}
        if job_id in _making_stills:
            raise HTTPException(409, "Wait for the current still to finish first.")
        if job.get("plan_only") and job.get("status") != "awaiting_approval":
            raise HTTPException(409, "Finish storyboard planning before approving it.")
        if job.get("status") == "awaiting_approval":
            try:
                board_stills.commit(job, JOBS_DIR/job_id/"inputs")
                for shot in job["timeline"]:
                    storyboard.approve(shot)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
        job.update(status="queued", phase="queued", error=None, plan_only=False,
                   settings={**job.get("settings", {}), **guard.job_profile(job)})
        _write_job_locked(job_id, job)
    _append_log(job_id, "Approved storyboard — starting clip rendering...")
    _job_queue.put((job_id, "full"))
    return {"ok": True, "job_id": job_id}


def _protect_shot(job, shot):
    try:
        h3_identity.bind(shot, shot.get("reference_plan"), len(job.get("character_refs", [])),
                         bool(job.get("motion_ref_video")))
        storyboard.approve(shot)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def _edit_targets(job, shot, changes):
    """Changing an incoming guide must preserve the visible duration."""
    try:
        storyboard.validate_edit(shot,changes)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    count = len(job.get("input_images", []))
    def scene(value):
        if not str(value).isdigit() or not 0 <= int(value) < count:
            raise HTTPException(400,"Select an existing scene image.")
        return int(value)
    if "end_image" in changes:
        value = changes["end_image"]
        shot["end_image"] = scene(value) if value not in (None, "") else None
        shot["pin_end"] = bool(job.get("director",{}).get("pin") and shot["end_image"] is not None)
    if changes.get("first_override") not in (None,""):
        shot["image_index"]=scene(changes["first_override"])
        shot["start_source"]="image"
        shot["pin_start"]=bool(job.get("director",{}).get("pin"))
        if shot.get("overlap"):
            shot["overlap"]=0
            shot["frames"]=pipeline.snap_h3_frames(shot["visible_frames"]/24)


@app.post("/api/jobs/{job_id}/timeline")
def update_job_timeline(job_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    with _job_lock:
        return _edit_timeline_locked(job_id, payload)


def _edit_timeline_locked(job_id, payload):
    job = _read_job_locked(job_id)
    if job.get("status") in ("running", "queued"):
        raise HTTPException(status_code=409, detail="Cannot edit timeline while job is running.")

    updates = payload.get("clips") if isinstance(payload, dict) else None
    if not isinstance(updates, list):
        raise HTTPException(status_code=400, detail="Payload must include 'clips' list.")

    timeline = job.get("timeline", [])
    by_idx = {int(c["idx"]): c for c in timeline}
    settings = job.get("settings", {})
    char_descs = job.get("character_descriptions", [])
    char_joined = " ".join(str(d).strip() for d in char_descs if str(d).strip())
    descs = job.get("image_descriptions", [])

    before = copy.deepcopy(timeline)
    for upd in updates:
        if not isinstance(upd, dict) or "idx" not in upd:
            continue
        c = by_idx.get(int(upd["idx"]))
        if not c:
            continue
        _edit_targets(job,c,upd)
        beat_or_lyrics_changed = upd.get("first_override") not in (None,"")
        if "story_beat" in upd and upd["story_beat"] != c.get("story_beat"):
            c["story_beat"] = str(upd["story_beat"]).strip()
            beat_or_lyrics_changed = True
        if "lyrics" in upd and upd["lyrics"] != c.get("lyrics"):
            c["lyrics"] = str(upd["lyrics"]).strip()
            beat_or_lyrics_changed = True
        if "start_source" in upd and upd["start_source"] in ("image", "prev_lastframe", "ref_only"):
            c["start_source"] = upd["start_source"]
            beat_or_lyrics_changed = True
        if "image_index" in upd:
            c["image_index"] = int(upd["image_index"])
            beat_or_lyrics_changed = True
        if "prompt" in upd and str(upd["prompt"]).strip():
            c["prompt"] = str(upd["prompt"]).strip()
        elif beat_or_lyrics_changed:
            img_idx = int(c.get("image_index", 0))
            img_desc = descs[img_idx] if img_idx < len(descs) else (descs[0] if descs else "")
            c["prompt"] = pipeline.generate_clip_prompt(
                nsfw_mode=c.get("nsfw_mode", False),
                idx=int(c["idx"]),
                total=len(timeline),
                energy=float(c.get("energy", 0.5)),
                camera=director.camera_text(c),
                speech=c.get("speech", ""),
                speech_language=c.get("speech_language", "English"),
                vibe_prompt=settings.get("vibe_prompt", ""),
                lyric_hint="" if c.get("cutaway") else c.get("lyrics", ""),
                image_description=img_desc,
                preserve_nsfw=bool(settings.get("preserve_nsfw", True)),
                is_chained=(c.get("start_source") == "prev_lastframe"),
                story_prompt=settings.get("story_prompt", ""),
                story_beat=("Cutaway with no singing or lip movement. " if c.get("cutaway") else "") + c.get("story_beat", ""),
                character_description=char_joined,
                num_char_refs=len(job.get("character_refs", [])),
                has_start_frame=(c.get("start_source") != "ref_only"),
                has_motion_ref=bool(job.get("motion_ref_video")),
            )

        _protect_shot(job, c)
    opts=director.Options.model_validate(job.get("director") or {})
    song_edit.set_transitions(timeline,opts.transition,opts.transition_frames)
    done = dict(job.get("completed_clips", {}))
    dirty = False
    for old, shot in zip(before, timeline):
        if old != shot:
            job.get("board_stills", {}).pop(str(shot["idx"]), None)
        dirty = ((dirty and shot.get("start_source") == "prev_lastframe") or
                 any(old.get(k) != shot.get(k) for k in
                     ("prompt", "story_beat", "lyrics", "start_source", "image_index", "end_image")))
        if dirty:
            shot["needs_render"] = True
            done.pop(str(shot["idx"]), None)
    job.update(timeline=timeline, completed_clips=done)
    _write_job_locked(job_id, job)
    return {"ok": True, "timeline": timeline}


@app.post("/api/jobs/{job_id}/clips/{clip_idx}/reroll")
def reroll_single_clip(job_id: str, clip_idx: int, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    job = _load_job(job_id)
    if job.get("status") in ("running", "queued"):
        raise HTTPException(status_code=409, detail="Job is currently running.")

    timeline = job.get("timeline", [])
    target = next((c for c in timeline if int(c["idx"]) == int(clip_idx)), None)
    if not target:
        raise HTTPException(status_code=404, detail=f"Clip #{clip_idx} not found")

    if job.get("plan_only") or job.get("status") == "awaiting_approval":
        raise HTTPException(409, "Edit the storyboard and approve it before re-rolling clips.")
    _edit_targets(job,target,payload)
    # Apply optional edits for this clip before re-rolling
    if isinstance(payload, dict):
        if "story_beat" in payload:
            target["story_beat"] = str(payload["story_beat"]).strip()
        if "lyrics" in payload:
            target["lyrics"] = str(payload["lyrics"]).strip()
        if "prompt" in payload and str(payload["prompt"]).strip():
            target["prompt"] = str(payload["prompt"]).strip()
        elif not target.get("board_locked") and ("story_beat" in payload or "lyrics" in payload):
            settings = job.get("settings", {})
            descs = job.get("image_descriptions", [])
            char_joined = " ".join(str(d).strip() for d in job.get("character_descriptions", []) if str(d).strip())
            img_idx = int(target.get("image_index", 0))
            img_desc = descs[img_idx] if img_idx < len(descs) else (descs[0] if descs else "")
            target["prompt"] = pipeline.generate_clip_prompt(
                nsfw_mode=target.get("nsfw_mode", False),
                idx=int(target["idx"]),
                total=len(timeline),
                energy=float(target.get("energy", 0.5)),
                camera=director.camera_text(target),
                speech=target.get("speech", ""),
                speech_language=target.get("speech_language", "English"),
                vibe_prompt=settings.get("vibe_prompt", ""),
                lyric_hint="" if target.get("cutaway") else target.get("lyrics", ""),
                image_description=img_desc,
                preserve_nsfw=bool(settings.get("preserve_nsfw", True)),
                is_chained=(target.get("start_source") == "prev_lastframe"),
                story_prompt=settings.get("story_prompt", ""),
                story_beat=("Cutaway with no singing or lip movement. " if target.get("cutaway") else "") + target.get("story_beat", ""),
                character_description=char_joined,
                num_char_refs=len(job.get("character_refs", [])),
                has_start_frame=(target.get("start_source") != "ref_only"),
                has_motion_ref=bool(job.get("motion_ref_video")),
            )

    _protect_shot(job, target)
    opts=director.Options.model_validate(job.get("director") or {})
    song_edit.set_transitions(timeline,opts.transition,opts.transition_frames)
    rechain = bool(payload.get("rechain_following", False)) if isinstance(payload, dict) else False
    clips_dir = JOBS_DIR / job_id / "clips"
    done_map = dict(job.get("completed_clips", {}))
    indices_to_clear = [int(clip_idx)]
    if rechain:
        for c in timeline:
            ci = int(c["idx"])
            if ci > int(clip_idx):
                if c.get("start_source") == "prev_lastframe":
                    indices_to_clear.append(ci)
                else:
                    break

    for ci in indices_to_clear:
        spec_c = next((x for x in timeline if int(x["idx"]) == ci), None)
        if spec_c:
            spec_c["seed_offset"] = int(spec_c.get("seed_offset", 0) or 0) + 1
        done_map.pop(str(ci), None)
        for suffix in ("24fps.mp4", "lastframe.png", "tail5.mp4", "thumb.jpg"):
            (clips_dir / f"clip_{ci:02d}_{suffix}").unlink(missing_ok=True)
        (clips_dir / "postproc_48fps" / f"clip_{ci:02d}_48fps_up.mp4").unlink(missing_ok=True)

    _update_job(
        job_id,
        status="queued",
        phase="queued",
        error=None,
        timeline=timeline,
        completed_clips=done_map,
        settings={**job.get("settings", {}), **guard.job_profile(job)},
    )
    _append_log(job_id, f"Re-rolling Clip #{clip_idx:02d} (cleared {len(indices_to_clear)} clip(s)) and re-stitching...")
    _job_queue.put((job_id, "full"))
    return {"ok": True, "job_id": job_id, "rerolled_clips": indices_to_clear}


@app.post("/api/jobs/{job_id}/upscale")
def reupscale_job(
    job_id: str,
    upscale_mode: str = Form(default="relayvsr_2x"),
) -> dict[str, Any]:
    job = _load_job(job_id)
    assembled = JOBS_DIR / job_id / "assembled_24fps.mp4"
    if not assembled.exists():
        raise HTTPException(status_code=400, detail="24fps assembled video does not exist yet.")
    if job.get("status") in ("running", "queued"):
        raise HTTPException(status_code=409, detail="Job is currently running.")

    if not guard.verified(assembled):
        raise HTTPException(409, "This video predates Clean verification or has changed. Resume the job to rebuild it in Clean.")
    job["settings"]["upscale_mode"] = upscale_mode
    job["status"] = "queued"
    job["phase"] = "queued"
    job["error"] = None
    _save_job(job)
    _append_log(job_id, f"Queued end-of-pipeline upscale ({upscale_mode})...")
    _job_queue.put((job_id, "upscale_only"))
    return {"ok": True, "job_id": job_id, "upscale_mode": upscale_mode}


_preview_lock = threading.Lock()


@app.post("/api/jobs/{job_id}/blender-preview")
def preview_blender_finish(job_id: str, blender_finish_preset: str = Form(...),
                           seconds: float = Form(ge=0, le=86400),
                           blender_beat_reactive: bool = Form(default=False)):
    job = _load_job(job_id)
    if job["status"] in ("running", "queued"):
        raise HTTPException(409, "Wait for this job to finish before previewing a look.")
    if blender_finish_preset == "none" or blender_finish_preset not in blender_tools.BLENDER_FINISH_PRESETS:
        raise HTTPException(400, "Choose an available Blender finish.")
    if not _preview_lock.acquire(blocking=False):
        raise HTTPException(409, "Blender is already rendering a preview.")
    try:
        video, _ = _finish_source(JOBS_DIR/job_id, job)
        frame, before, after = blender_tools.preview_finish(
            video, blender_finish_preset, seconds, job.get("drops"), blender_beat_reactive)
        return dict(frame=frame, source=video.name,
                    before=base64.b64encode(before).decode("ascii"),
                    after=base64.b64encode(after).decode("ascii"))
    except FileNotFoundError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(500, f"Blender preview failed. {str(exc)[:300]}") from exc
    finally:
        _preview_lock.release()


@app.post("/api/jobs/{job_id}/blender-finish")
def re_blender_finish_job(
    job_id: str,
    blender_finish_preset: str = Form(default="cinematic_agx"),
    blender_beat_reactive: bool = Form(default=True),
) -> dict[str, Any]:
    job = _load_job(job_id)
    job_dir = JOBS_DIR / job_id
    upscaled_name = job.get("upscaled_file") or "final_upscaled.mp4"
    if not (job_dir / upscaled_name).exists() and not (job_dir / "assembled_24fps.mp4").exists():
        raise HTTPException(status_code=400, detail="No assembled or upscaled video exists yet.")
    if job.get("status") in ("running", "queued"):
        raise HTTPException(status_code=409, detail="Job is currently running.")

    if not guard.verified(job_dir / "assembled_24fps.mp4"):
        raise HTTPException(409, "This video predates Clean verification or has changed. Resume the job to rebuild it in Clean.")
    preset = blender_finish_preset.strip() or "cinematic_agx"
    if preset == "none":
        preset = "cinematic_agx"
    if preset not in blender_tools.BLENDER_FINISH_PRESETS:
        raise HTTPException(400, "Unknown Blender finish.")
    job["settings"]["blender_finish_preset"] = preset
    job["settings"]["blender_beat_reactive"] = blender_tools.finish_beats(preset, blender_beat_reactive)
    job["status"] = "queued"
    job["phase"] = "queued"
    job["error"] = None
    _save_job(job)
    _append_log(job_id, f"Queued Blender 5.2 finishing pass ({preset})...")
    _job_queue.put((job_id, "blender_finish_only"))
    return {"ok": True, "job_id": job_id, "blender_finish_preset": preset}


@app.get("/api/jobs/{job_id}/files/{subpath:path}")
def serve_job_file(job_id: str, subpath: str) -> FileResponse:
    job_dir = _child_dir(JOBS_DIR, job_id)
    target = (job_dir / subpath).resolve()
    if not target.is_relative_to(job_dir) or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    if target.suffix.lower() not in {".jpg",".jpeg",".png",".webp",".bmp",".gif",".mp4",".mkv",
                                     ".mov",".webm",".wav",".mp3",".aac",".m4a",".ogg",".flac",".blend",".zip"}:
        raise HTTPException(404, "Media file required")
    return FileResponse(target)
