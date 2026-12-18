#!/usr/bin/env python3
"""
Blender 5.2 integration for Singularity Studio:
  - Option A: Automated Blender Compositor Cinematic Finishing Pass (AgX, color grade,
    Fog Glow halation, optical lens dispersion, and beat-reactive bass-drop impulses).
  - Option B: Procedural 3D Stage & Multi-Angle Camera Anchor Generator for ComfyUI H3.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from PIL import Image

import pipeline


from studio_paths import DATA
BLENDER_LIBRARY_DIR = Path(os.environ.get("STUDIO_BLENDER_LIBRARY") or DATA/"libraries"/"blender")
DAZ_LIBRARY_DIR = Path(os.environ.get("STUDIO_DAZ_LIBRARY") or DATA/"libraries"/"daz")
DAZ_DEFAULT_STAGE_DEST = str(os.environ.get("STUDIO_DAZ_DEST") or DATA/"staged")
AI_SCENE_KIT_DIR = Path(os.environ.get("STUDIO_SCENE_KIT") or DATA/"scene-kit")

PREVIS_CAMERA_MOVES: dict[str, dict[str, str]] = {
    "orbit_arc": {
        "label": "75° Hero Orbit Arc",
        "description": "Smooth cinematic arc sweeping around the performer at eye-to-chest height.",
    },
    "dolly_push": {
        "label": "Cinematic Dolly Push-In",
        "description": "Slow dramatic push-in from wide establishing framing to medium close-up.",
    },
    "crane_reveal": {
        "label": "Low-Angle Crane Reveal",
        "description": "Rising camera sweep from low dramatic angle up to hero chest framing.",
    },
    "handheld_sway": {
        "label": "Music-Video Handheld Sway",
        "description": "Dynamic handheld push-pull sway keeping the subject centered.",
    },
}


def _natural_grade(label, gamma, gain):
    # Already rendered SDR footage. Keep the original framing and skip optical FX.
    return dict(label=label, natural=True, lift=[1.0]*4, gamma=[*gamma, 1.0],
                gain=[*gain, 1.0])


BLENDER_FINISH_PRESETS: dict[str, dict[str, Any]] = {
    "none": {
        "label": "None (Skip Blender Finish)",
        "lift": [1.0, 1.0, 1.0, 1.0],
        "gamma": [1.0, 1.0, 1.0, 1.0],
        "gain": [1.0, 1.0, 1.0, 1.0],
        "glare_threshold": 0.85,
        "glare_strength": 0.25,
        "glare_size": 7,
        "lens_distortion": 0.0,
        "lens_dispersion": 0.0,
        "pulse_scale": 1.025,
        "pulse_shake_px": 5.0,
    },
    "natural_realism": _natural_grade(
        "Natural Realism", (1.025,)*3, (0.977,)*3),
    "soft_portrait": _natural_grade(
        "Soft Portrait", (1.065, 1.055, 1.045), (0.99, 0.965, 0.94)),
    "daylight_documentary": _natural_grade(
        "Daylight Documentary", (0.966, 0.97, 0.979), (1.016, 1.028, 1.04)),
    "night_detail": _natural_grade(
        "Night Detail", (1.135, 1.135, 1.14), (0.975, 0.975, 0.975)),
    "cinematic_agx": {
        "label": "Cinematic AgX (Balanced Film + Halation)",
        "lift": [0.97, 0.985, 1.015, 1.0],
        "gamma": [0.995, 1.0, 1.005, 1.0],
        "gain": [1.04, 1.015, 0.98, 1.0],
        "glare_threshold": 0.78,
        "glare_strength": 0.38,
        "glare_size": 7,
        "lens_distortion": -0.008,
        "lens_dispersion": 0.004,
        "pulse_scale": 1.03,
        "pulse_shake_px": 6.0,
    },
    "neon_music_video": {
        "label": "Neon Music Video (High Contrast + Strong Glow)",
        "lift": [0.94, 0.98, 1.05, 1.0],
        "gamma": [0.98, 0.99, 1.03, 1.0],
        "gain": [1.06, 0.99, 1.07, 1.0],
        "glare_threshold": 0.65,
        "glare_strength": 0.55,
        "glare_size": 8,
        "lens_distortion": -0.014,
        "lens_dispersion": 0.008,
        "pulse_scale": 1.045,
        "pulse_shake_px": 9.0,
    },
    "noir_moody": {
        "label": "Moody Noir (Cool Shadows + Soft Glow)",
        "lift": [0.93, 0.955, 1.0, 1.0],
        "gamma": [0.96, 0.97, 0.99, 1.0],
        "gain": [1.01, 1.02, 1.04, 1.0],
        "glare_threshold": 0.72,
        "glare_strength": 0.42,
        "glare_size": 7,
        "lens_distortion": -0.006,
        "lens_dispersion": 0.003,
        "pulse_scale": 1.022,
        "pulse_shake_px": 4.5,
    },
    "warm_film": {
        "label": "Warm 35mm Film (Golden Highlights + Halation)",
        "lift": [0.98, 0.975, 0.95, 1.0],
        "gamma": [1.01, 1.0, 0.975, 1.0],
        "gain": [1.07, 1.02, 0.93, 1.0],
        "glare_threshold": 0.75,
        "glare_strength": 0.44,
        "glare_size": 7,
        "lens_distortion": -0.01,
        "lens_dispersion": 0.006,
        "pulse_scale": 1.028,
        "pulse_shake_px": 5.5,
    },
}

def finish_beats(preset: str, requested: bool) -> bool:
    return bool(requested and preset != "none" and not BLENDER_FINISH_PRESETS[preset].get("natural"))


BLENDER_STAGE_PRESETS: dict[str, dict[str, str]] = {
    "neon_stage": {
        "label": "Neon Concert Stage (Spotlights + Reflective Floor)",
        "description": "Dark glossy stage with vertical neon trusses, rim beams, and volumetric haze.",
    },
    "moonlit_water": {
        "label": "Moonlit River & Mist (Moon Backlight + Ripple Floor)",
        "description": "Reflective dark water surface framed by misty rocks and a glowing cool moon.",
    },
    "dark_studio_spotlights": {
        "label": "Dark Studio Spotlights (Key/Rim + Seamless Cyclorama)",
        "description": "Sleek curved dark studio backdrop lit by dramatic volumetric concert spots.",
    },
    "cyberpunk_rain": {
        "label": "Cyberpunk Neon Alley (Wet Street + Glowing Towers)",
        "description": "Reflective wet street flanked by dark monolithic buildings and neon signs.",
    },
}

STAGE_RESOLUTION_MAP: dict[str, tuple[int, int]] = {
    "1:1 (Square)": (1024, 1024),
    "2:3 (Portrait Photo)": (832, 1248),
    "3:2 (Photo)": (1248, 832),
    "3:4 (Portrait Standard)": (896, 1152),
    "4:3 (Standard)": (1152, 896),
    "9:16 (Portrait Widescreen)": (768, 1344),
    "16:9 (Widescreen)": (1344, 768),
}

_STATUS_CACHE: dict[str, Any] = {}


def _version_key(path: Path) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", path.parent.name)]
    return tuple(nums) if nums else (0,)


def find_blender_exe(custom_path: str = "") -> str | None:
    """Locate Blender executable, preferring custom path, env var, PATH, or Program Files."""
    candidates: list[Path] = []
    if custom_path.strip():
        candidates.append(Path(custom_path.strip()))
    env_bin = os.environ.get("BLENDER_BIN", "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    which_bin = shutil.which("blender")
    if which_bin:
        candidates.append(Path(which_bin))

    for c in candidates:
        if c.exists() and c.is_file():
            return str(c)

    pf_base = Path(os.environ.get("ProgramFiles", "/opt")) / "Blender Foundation"
    if pf_base.exists():
        found = sorted(pf_base.glob("Blender */blender.exe"), key=_version_key, reverse=True)
        for p in found:
            if p.is_file():
                return str(p)
    return None


def get_blender_status(custom_path: str = "") -> dict[str, Any]:
    """Return Blender availability, version string, and supported Option A / Option B presets."""
    exe = find_blender_exe(custom_path)
    if not exe:
        return {
            "available": False,
            "path": "",
            "version": "",
            "finish_presets": {k: v["label"] for k, v in BLENDER_FINISH_PRESETS.items()},
            "stage_presets": {k: v["label"] for k, v in BLENDER_STAGE_PRESETS.items()},
        }

    cached = _STATUS_CACHE.get(exe)
    if cached:
        return cached

    version_str = ""
    try:
        res = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=8)
        first_line = (res.stdout or "").strip().splitlines()[0] if res.stdout else ""
        version_str = first_line.strip()
    except Exception as e:
        return {
            "available": False,
            "path": exe,
            "version": "",
            "error": str(e),
            "finish_presets": {k: v["label"] for k, v in BLENDER_FINISH_PRESETS.items()},
            "stage_presets": {k: v["label"] for k, v in BLENDER_STAGE_PRESETS.items()},
        }

    info = {
        "available": True,
        "path": exe,
        "version": version_str or "Blender",
        "library_available": (BLENDER_LIBRARY_DIR / "asset_inventory.json").exists(),
        "daz_library_available": (DAZ_LIBRARY_DIR / "daz_inventory.json").exists(),
        "finish_presets": {k: v["label"] for k, v in BLENDER_FINISH_PRESETS.items()},
        "stage_presets": {k: v["label"] for k, v in BLENDER_STAGE_PRESETS.items()},
        "previs_moves": {k: v["label"] for k, v in PREVIS_CAMERA_MOVES.items()},
    }
    _STATUS_CACHE[exe] = info
    return info


_BLENDER_INV_CACHE: tuple[float, dict[str, Any]] | None = None
_DAZ_INV_CACHE: tuple[float, dict[str, Any]] | None = None


def _load_blender_inventory() -> dict[str, Any]:
    global _BLENDER_INV_CACHE
    inv_path = BLENDER_LIBRARY_DIR / "asset_inventory.json"
    if not inv_path.exists():
        return {}
    mtime = inv_path.stat().st_mtime
    if _BLENDER_INV_CACHE is None or _BLENDER_INV_CACHE[0] != mtime:
        try:
            data = json.loads(inv_path.read_text(encoding="utf-8"))
            _BLENDER_INV_CACHE = (mtime, data)
        except Exception:
            return _BLENDER_INV_CACHE[1] if _BLENDER_INV_CACHE else {}
    return _BLENDER_INV_CACHE[1]


def _load_daz_inventory() -> dict[str, Any]:
    global _DAZ_INV_CACHE
    inv_path = DAZ_LIBRARY_DIR / "daz_inventory.json"
    if not inv_path.exists():
        return {}
    mtime = inv_path.stat().st_mtime
    if _DAZ_INV_CACHE is None or _DAZ_INV_CACHE[0] != mtime:
        try:
            data = json.loads(inv_path.read_text(encoding="utf-8"))
            _DAZ_INV_CACHE = (mtime, data)
        except Exception:
            return _DAZ_INV_CACHE[1] if _DAZ_INV_CACHE else {}
    return _DAZ_INV_CACHE[1]


def list_blender_characters(include_broken: bool = False) -> dict[str, Any]:
    """Read the configured character inventory."""
    inv = _load_blender_inventory()
    if not inv:
        return {"ok": False, "characters": [], "pose_count": 0, "error": "Blender asset library not found."}

    chars: list[dict[str, Any]] = []
    pose_count = 0
    for a in inv.get("blend_assets", []):
        if a.get("error"):
            continue
        if a.get("category") == "pose_library":
            pose_count += len(a.get("pose_assets", []))
            continue
        tex = a.get("textures", {})
        tex_status = str(tex.get("status", "unknown"))
        ext_missing = int(tex.get("external_missing_count", 0) or 0)
        if not include_broken and tex_status == "missing_external" and ext_missing > 5:
            continue

        arms = a.get("armatures", [])
        arm0 = arms[0] if arms else {}
        rec = a.get("recommended_append", {})
        all_cols = a.get("collections", [])
        content_cols = [c["name"] for c in all_cols if not c.get("is_utility")]
        vis_cols = [
            c["name"]
            for c in all_cols
            if not c.get("is_utility")
            and not c.get("hidden_viewport")
            and not c.get("exclude_view_layer")
            and c.get("parent") is None
        ]
        default_cols = vis_cols or list(rec.get("primary_collections") or content_cols[:1])[:2]
        prev_rel = str(a.get("preview_image") or "").strip()
        prev_abs = BLENDER_LIBRARY_DIR / prev_rel.replace("/", os.sep) if prev_rel else None
        has_prev = bool(prev_abs and prev_abs.exists())

        chars.append(
            {
                "id": a["id"],
                "name": a["name"],
                "category": a.get("category", "character"),
                "size_mb": a.get("size_mb", 0),
                "texture_status": tex_status,
                "ext_missing": ext_missing,
                "rig_family": arm0.get("rig_family", "Unknown"),
                "mustard_pose_compatible": bool(arm0.get("compatible_with_mustard_poses", False)),
                "collections": content_cols,
                "default_collections": default_cols,
                "has_preview": has_prev,
            }
        )

    chars.sort(key=lambda c: (0 if c["texture_status"] in ("packed", "local_ok") else 1, c["name"].lower()))
    cat_counts: dict[str, int] = {}
    for c in chars:
        cat = c.get("category", "other")
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
    return {"ok": True, "characters": chars, "pose_count": pose_count, "category_counts": cat_counts}


_RESCAN_LOCK = threading.Lock()
_RESCAN_STATE: dict[str, Any] = {
    "running": False,
    "scope": "all",
    "started_at": None,
    "finished_at": None,
    "last_ok": None,
    "message": "Idle",
    "blender_count": None,
    "pose_count": None,
    "daz_count": None,
}


def get_inventory_rescan_status() -> dict[str, Any]:
    with _RESCAN_LOCK:
        return dict(_RESCAN_STATE)


def _run_inventory_rescan_worker(scope: str, full_blender: bool) -> None:
    global _BLENDER_INV_CACHE, _DAZ_INV_CACHE
    msgs: list[str] = []
    ok = True
    try:
        if scope in ("all", "daz"):
            daz_script = DAZ_LIBRARY_DIR / "scan_daz_inventory.py"
            if daz_script.exists():
                res = subprocess.run([sys.executable, str(daz_script)], capture_output=True, text=True, timeout=180)
                if res.returncode != 0:
                    ok = False
                    msgs.append(f"DAZ scan failed: {(res.stderr or res.stdout)[-300:]}")
                else:
                    msgs.append((res.stdout or "DAZ scan complete").strip().splitlines()[-1])
                _DAZ_INV_CACHE = None

        if scope in ("all", "blender"):
            blender_exe = find_blender_exe()
            blend_script = BLENDER_LIBRARY_DIR / "scan_inventory.py"
            if blender_exe and blend_script.exists():
                cmd = [
                    blender_exe,
                    "--background",
                    "--factory-startup",
                    "--python",
                    str(blend_script),
                    "--",
                ]
                cmd.append("--full" if full_blender else "--fast")
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                if res.returncode != 0:
                    ok = False
                    msgs.append(f"Blender scan failed: {(res.stderr or res.stdout)[-300:]}")
                else:
                    done_lines = [ln for ln in (res.stdout or "").splitlines() if "[scan_inventory]" in ln]
                    msgs.append(done_lines[-1] if done_lines else "Blender scan complete")
                _BLENDER_INV_CACHE = None

        b_inv = _load_blender_inventory()
        d_inv = _load_daz_inventory()
        b_assets = [a for a in b_inv.get("blend_assets", []) if not a.get("error") and a.get("category") != "pose_library"]
        p_count = sum(len(a.get("pose_assets", [])) for a in b_inv.get("blend_assets", []) if a.get("category") == "pose_library")
        d_count = len(d_inv.get("products", []))
        with _RESCAN_LOCK:
            _RESCAN_STATE["running"] = False
            _RESCAN_STATE["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _RESCAN_STATE["last_ok"] = ok
            _RESCAN_STATE["message"] = " | ".join(msgs) or "Inventory updated."
            _RESCAN_STATE["blender_count"] = len(b_assets)
            _RESCAN_STATE["pose_count"] = p_count
            _RESCAN_STATE["daz_count"] = d_count
    except Exception as e:
        with _RESCAN_LOCK:
            _RESCAN_STATE["running"] = False
            _RESCAN_STATE["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _RESCAN_STATE["last_ok"] = False
            _RESCAN_STATE["message"] = f"Rescan error: {e}"


def trigger_inventory_rescan(scope: str = "all", full_blender: bool = False) -> dict[str, Any]:
    with _RESCAN_LOCK:
        if _RESCAN_STATE["running"]:
            return dict(_RESCAN_STATE)
        _RESCAN_STATE["running"] = True
        _RESCAN_STATE["scope"] = scope
        _RESCAN_STATE["started_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        _RESCAN_STATE["finished_at"] = None
        _RESCAN_STATE["last_ok"] = None
        _RESCAN_STATE["message"] = "Scanning DAZ and Blender asset libraries..."
    t = threading.Thread(target=_run_inventory_rescan_worker, args=(scope, full_blender), daemon=True, name="mvs-rescan")
    t.start()
    return get_inventory_rescan_status()


def get_blender_preview_path(asset_id: str) -> Path | None:
    inv = _load_blender_inventory()
    q = asset_id.strip().lower()
    for a in inv.get("blend_assets", []):
        if str(a.get("id", "")).lower() == q:
            prev_rel = str(a.get("preview_image") or "").strip()
            if prev_rel:
                p = (BLENDER_LIBRARY_DIR / prev_rel.replace("/", os.sep)).resolve()
                if p.exists() and p.is_file():
                    return p
    direct = (BLENDER_LIBRARY_DIR / "_previews" / f"{asset_id}.png").resolve()
    return direct if direct.exists() and direct.is_file() else None


def list_mustard_poses(query: str = "", limit: int = 80) -> list[dict[str, Any]]:
    inv = _load_blender_inventory()
    flt = query.strip().lower()
    out: list[dict[str, Any]] = []
    for a in inv.get("blend_assets", []):
        for p in a.get("pose_assets", []):
            pname = str(p.get("name", ""))
            cat = str(p.get("catalog_name", ""))
            if not flt or flt in pname.lower() or flt in cat.lower():
                out.append({"name": pname, "catalog": cat, "bone_count": p.get("bone_count", 0)})
                if len(out) >= limit:
                    return out
    return out


def search_daz_library(
    query: str = "",
    figure: str = "",
    asset_type: str = "",
    limit: int = 40,
) -> dict[str, Any]:
    inv = _load_daz_inventory()
    if not inv:
        return {"ok": False, "products": [], "error": "DAZ library not found."}

    staged_ids: set[str] = set()
    manifest_p = Path(DAZ_DEFAULT_STAGE_DEST) / "_staged_manifest.json"
    if manifest_p.exists():
        try:
            m = json.loads(manifest_p.read_text(encoding="utf-8"))
            staged_ids = {str(k) for k in (m.get("staged", {}) if isinstance(m, dict) else {})}
        except Exception:
            pass

    terms = [t.lower() for t in query.strip().split() if t.strip()]
    fig_f = figure.strip().lower()
    type_f = asset_type.strip().lower()
    hits: list[dict[str, Any]] = []
    for p in inv.get("products", []):
        if fig_f and not any(fig_f == f.lower() for f in p.get("figures", [])):
            continue
        if type_f and not any(type_f == t.lower() for t in p.get("asset_types", [])):
            continue
        hay = " ".join(
            [
                str(p.get("id", "")),
                str(p.get("name", "")),
                str(p.get("pack", "")),
                " ".join(p.get("figures", [])),
                " ".join(p.get("asset_types", [])),
            ]
        ).lower()
        if all(t in hay for t in terms):
            previews = p.get("preview_images", []) or []
            hits.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "pack": p.get("pack", ""),
                    "figures": p.get("figures", []),
                    "asset_types": p.get("asset_types", []),
                    "size_mb": p.get("size_mb", 0),
                    "format": p.get("archive_format", "zip"),
                    "has_preview": bool(previews),
                    "staged": p["id"] in staged_ids,
                }
            )
            if len(hits) >= limit:
                break
    return {
        "ok": True,
        "total_products": inv.get("summary", {}).get("total_products", 0),
        "figure_counts": inv.get("figure_counts", {}),
        "products": hits,
    }


def get_daz_preview_path(product_id: str) -> Path | None:
    inv = _load_daz_inventory()
    q = product_id.strip().lower()
    root = DAZ_LIBRARY_DIR.resolve()
    for p in inv.get("products", []):
        if str(p.get("id", "")).lower() == q:
            for rel in p.get("preview_images", []) or []:
                cand = (root / str(rel).replace("/", os.sep)).resolve()
                if cand.is_relative_to(root) and cand.exists() and cand.is_file():
                    return cand
    return None


def stage_daz_product(product_id: str, dest: str = DAZ_DEFAULT_STAGE_DEST) -> dict[str, Any]:
    script = DAZ_LIBRARY_DIR / "daz_stage.py"
    if not script.exists():
        raise FileNotFoundError(f"daz_stage.py not found at {script}")
    cmd = [sys.executable if "sys" in globals() else "python", str(script), "stage", product_id, "--dest", dest]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "daz_stage failed").strip())
    return {"ok": True, "product_id": product_id, "dest": dest, "output": res.stdout.strip()}


def _parse_fps(probe: dict[str, Any]) -> tuple[int, int]:
    vstream = next((s for s in probe.get("streams", []) if s.get("codec_type") == "video"), None)
    if not vstream:
        return 24, 1
    rate = str(vstream.get("r_frame_rate") or "24/1")
    if "/" in rate:
        num_s, den_s = rate.split("/", 1)
        try:
            num, den = int(float(num_s)), max(1, int(float(den_s)))
            if num > 0:
                return num, den
        except ValueError:
            pass
    try:
        val = max(1, round(float(rate)))
        return val, 1
    except ValueError:
        return 24, 1


def _hex_to_rgb(hex_color: str) -> tuple[float, float, float]:
    s = (hex_color or "#00d4ff").strip().lstrip("#")
    if len(s) != 6:
        return 0.0, 0.83, 1.0
    try:
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        return r, g, b
    except ValueError:
        return 0.0, 0.83, 1.0


_FINISH_BLENDER_SCRIPT = r'''
import json
import sys
import bpy

argv = sys.argv
cfg_path = argv[argv.index("--") + 1]
with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

scene = bpy.context.scene

# Clear default objects so Blender skips 3D scene rasterization
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)

width = int(cfg["width"])
height = int(cfg["height"])
fps = int(cfg["fps"])
fps_base = float(cfg["fps_base"])
total_frames = max(1, int(cfg["total_frames"]))

scene.frame_start = 1
scene.frame_end = total_frames
scene.frame_step = 1
scene.render.engine = "BLENDER_EEVEE"
scene.render.resolution_x = width
scene.render.resolution_y = height
scene.render.resolution_percentage = 100
scene.render.fps = fps
scene.render.fps_base = fps_base
scene.render.use_compositing = True
scene.render.use_sequencer = False

natural = cfg.get("natural", False)
scene.view_settings.view_transform = "Standard" if natural else "AgX"
if natural:
    scene.view_settings.look = "None"
scene.view_settings.exposure = 0.0

scene.render.image_settings.media_type = "VIDEO"
scene.render.image_settings.file_format = "FFMPEG"
scene.render.ffmpeg.format = "MPEG4"
scene.render.ffmpeg.codec = "H264"
scene.render.ffmpeg.constant_rate_factor = "HIGH"
scene.render.ffmpeg.ffmpeg_preset = "GOOD"
scene.render.ffmpeg.gopsize = max(12, min(48, fps))
scene.render.ffmpeg.audio_codec = "NONE"
scene.render.filepath = cfg["video_only_out"]

ng = bpy.data.node_groups.new("MVSFinishComp", "CompositorNodeTree")
ng.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
scene.compositing_node_group = ng
nodes = ng.nodes
links = ng.links

img_node = nodes.new("CompositorNodeImage")
mov_img = bpy.data.images.load(cfg["input_video"], check_existing=False)
mov_img.source = "MOVIE"
img_node.image = mov_img
img_node.frame_duration = total_frames
img_node.frame_start = 1
img_node.frame_offset = 0
img_node.use_auto_refresh = True

cb = nodes.new("CompositorNodeColorBalance")
cb.inputs["Type"].default_value = "Lift/Gamma/Gain"
cb.inputs["Factor"].default_value = 1.0
lift_sock = next(i for i in cb.inputs if i.name == "Lift" and i.type == "RGBA")
gamma_sock = next(i for i in cb.inputs if i.name == "Gamma" and i.type == "RGBA")
gain_sock = next(i for i in cb.inputs if i.name == "Gain" and i.type == "RGBA")
lift_sock.default_value = tuple(cfg["lift"])
gamma_sock.default_value = tuple(cfg["gamma"])
gain_sock.default_value = tuple(cfg["gain"])

out_node = nodes.new("NodeGroupOutput")

if natural:
    links.new(img_node.outputs["Image"], cb.inputs["Image"])
    links.new(cb.outputs["Image"], out_node.inputs["Image"])
else:
    xform = nodes.new("CompositorNodeTransform")
    xform.inputs["Interpolation"].default_value = "Bilinear"
    xform.inputs["Extension X"].default_value = "Extend"
    xform.inputs["Extension Y"].default_value = "Extend"
    xform.inputs["X"].default_value = 0.0
    xform.inputs["Y"].default_value = 0.0
    xform.inputs["Scale"].default_value = 1.0

    glare = nodes.new("CompositorNodeGlare")
    glare.inputs["Type"].default_value = "Fog Glow"
    glare.inputs["Quality"].default_value = "Medium"
    glare.inputs["Threshold"].default_value = float(cfg["glare_threshold"])
    glare.inputs["Strength"].default_value = float(cfg["glare_strength"])
    glare.inputs["Size"].default_value = int(cfg["glare_size"])

    lens = nodes.new("CompositorNodeLensdist")
    lens.inputs["Type"].default_value = "Radial"
    lens.inputs["Distortion"].default_value = float(cfg["lens_distortion"])
    lens.inputs["Dispersion"].default_value = float(cfg["lens_dispersion"])
    lens.inputs["Fit"].default_value = True

    links.new(img_node.outputs["Image"], xform.inputs["Image"])
    links.new(xform.outputs["Image"], glare.inputs["Image"])
    links.new(glare.outputs["Image"], cb.inputs["Image"])
    links.new(cb.outputs["Image"], lens.inputs["Image"])
    links.new(lens.outputs["Image"], out_node.inputs["Image"])

# Keyframe beat-reactive scale & glow pulses on musical drops
if not natural and cfg.get("beat_reactive") and cfg.get("drop_frames"):
    base_glow = float(cfg["glare_strength"])
    pulse_scale = float(cfg.get("pulse_scale", 1.03))
    shake_px = float(cfg.get("pulse_shake_px", 5.0))
    scale_in = xform.inputs["Scale"]
    x_in = xform.inputs["X"]
    y_in = xform.inputs["Y"]
    glow_in = glare.inputs["Strength"]

    scale_in.keyframe_insert("default_value", frame=1)
    x_in.keyframe_insert("default_value", frame=1)
    y_in.keyframe_insert("default_value", frame=1)
    glow_in.keyframe_insert("default_value", frame=1)

    for idx_d, df in enumerate(cfg["drop_frames"]):
        f0 = max(2, min(total_frames - 2, int(df)))
        pre = max(1, f0 - 2)
        post = min(total_frames, f0 + 8)
        sign_x = 1.0 if idx_d % 2 == 0 else -1.0
        sign_y = -1.0 if idx_d % 3 == 0 else 1.0

        scale_in.default_value = 1.0
        x_in.default_value = 0.0
        y_in.default_value = 0.0
        glow_in.default_value = base_glow
        scale_in.keyframe_insert("default_value", frame=pre)
        x_in.keyframe_insert("default_value", frame=pre)
        y_in.keyframe_insert("default_value", frame=pre)
        glow_in.keyframe_insert("default_value", frame=pre)

        scale_in.default_value = pulse_scale
        x_in.default_value = shake_px * sign_x
        y_in.default_value = (shake_px * 0.6) * sign_y
        glow_in.default_value = min(1.0, base_glow + 0.22)
        scale_in.keyframe_insert("default_value", frame=f0)
        x_in.keyframe_insert("default_value", frame=f0)
        y_in.keyframe_insert("default_value", frame=f0)
        glow_in.keyframe_insert("default_value", frame=f0)

        scale_in.default_value = 1.0
        x_in.default_value = 0.0
        y_in.default_value = 0.0
        glow_in.default_value = base_glow
        scale_in.keyframe_insert("default_value", frame=post)
        x_in.keyframe_insert("default_value", frame=post)
        y_in.keyframe_insert("default_value", frame=post)
        glow_in.keyframe_insert("default_value", frame=post)

if "preview_frame" in cfg:
    scene.render.image_settings.media_type = "IMAGE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.frame_set(cfg["preview_frame"])
    scene.render.filepath = cfg["after"]
    bpy.ops.render.render(write_still=True)
    # Same decoded source frame, before the grade, shake and lens effects.
    links.new(img_node.outputs["Image"], out_node.inputs["Image"])
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.render.filepath = cfg["before"]
    bpy.ops.render.render(write_still=True)
else:
    bpy.ops.render.render(animation=True)
print("BLENDER_FINISH_DONE", cfg["video_only_out"], flush=True)
'''


_STAGE_SHARED_HELPERS = r'''
def build_stage_scene(scene, cfg):
    preset = cfg["preset"]
    accent = tuple(cfg["accent_rgb"])
    samples = int(cfg.get("samples", 24))
    width = int(cfg["width"])
    height = int(cfg["height"])

    scene.render.engine = "BLENDER_EEVEE"
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = samples
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.use_simplify = True
    scene.render.simplify_subdivision_render = 1
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.exposure = 0.1

    world = scene.world or bpy.data.worlds.new("MVSWorld")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    wnodes = world.node_tree.nodes
    wlinks = world.node_tree.links
    wnodes.clear()
    w_out = wnodes.new("ShaderNodeOutputWorld")
    w_bg = wnodes.new("ShaderNodeBackground")
    bg_col = (0.012, 0.016, 0.03, 1.0)
    w_bg.inputs["Color"].default_value = bg_col
    w_bg.inputs["Strength"].default_value = 0.75
    wlinks.new(w_bg.outputs["Background"], w_out.inputs["Surface"])

    w_vol = wnodes.new("ShaderNodeVolumeScatter")
    w_vol.inputs["Color"].default_value = (
        0.4 + 0.5 * accent[0],
        0.45 + 0.45 * accent[1],
        0.55 + 0.4 * accent[2],
        1.0,
    )
    w_vol.inputs["Density"].default_value = 0.014 if preset in ("neon_stage", "cyberpunk_rain", "moonlit_water") else 0.008
    w_vol.inputs["Anisotropy"].default_value = 0.55
    wlinks.new(w_vol.outputs["Volume"], w_out.inputs["Volume"])

    def make_mat(name, base_color=(0.04, 0.04, 0.05, 1.0), metallic=0.2, roughness=0.25, emission=(0, 0, 0, 1), emission_strength=0.0):
        m = bpy.data.materials.new(name)
        if m.node_tree is None:
            m.use_nodes = True
        bsdf = m.node_tree.nodes.get("Principled BSDF")
        bsdf.inputs["Base Color"].default_value = base_color
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = roughness
        bsdf.inputs["Emission Color"].default_value = emission
        bsdf.inputs["Emission Strength"].default_value = emission_strength
        return m

    def add_spot(name, loc, target, energy, color, spot_size_deg=48.0, blend=0.45):
        ldata = bpy.data.lights.new(name=name, type="SPOT")
        ldata.energy = energy
        ldata.color = color
        ldata.spot_size = math.radians(spot_size_deg)
        ldata.spot_blend = blend
        ldata.shadow_soft_size = 0.35
        lobj = bpy.data.objects.new(name, ldata)
        bpy.context.collection.objects.link(lobj)
        lobj.location = loc
        direction = Vector(target) - Vector(loc)
        lobj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        return lobj

    def add_area(name, loc, target, energy, color, size=3.5):
        ldata = bpy.data.lights.new(name=name, type="AREA")
        ldata.energy = energy
        ldata.color = color
        ldata.size = size
        lobj = bpy.data.objects.new(name, ldata)
        bpy.context.collection.objects.link(lobj)
        lobj.location = loc
        direction = Vector(target) - Vector(loc)
        lobj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        return lobj

    bpy.ops.mesh.primitive_plane_add(size=60.0, location=(0.0, 0.0, 0.0))
    floor = bpy.context.active_object
    floor.name = "StageFloor"
    if preset == "moonlit_water":
        floor_mat = make_mat("WaterFloor", base_color=(0.012, 0.024, 0.038, 1.0), metallic=0.15, roughness=0.05)
        nt = floor_mat.node_tree
        bsdf = nt.nodes.get("Principled BSDF")
        tex_coord = nt.nodes.new("ShaderNodeTexCoord")
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 9.0
        noise.inputs["Detail"].default_value = 4.0
        bump = nt.nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.08
        nt.links.new(tex_coord.outputs["Object"], noise.inputs["Vector"])
        nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
        nt.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    else:
        floor_mat = make_mat(
            "GlossyStageFloor",
            base_color=(0.025, 0.028, 0.036, 1.0),
            metallic=0.35,
            roughness=0.12 if preset != "dark_studio_spotlights" else 0.24,
        )
    floor.data.materials.append(floor_mat)

    accent_rgba = (accent[0], accent[1], accent[2], 1.0)
    comp_rgb = (max(0.15, 1.0 - accent[0] * 0.7), max(0.15, 0.45 + 0.3 * accent[1]), max(0.25, 1.0 - accent[2] * 0.5))
    comp_rgba = (comp_rgb[0], comp_rgb[1], comp_rgb[2], 1.0)

    dark_metal = make_mat("DarkMetal", base_color=(0.03, 0.035, 0.045, 1.0), metallic=0.8, roughness=0.28)
    neon_main = make_mat("NeonAccent", base_color=accent_rgba, emission=accent_rgba, emission_strength=14.0)
    neon_alt = make_mat("NeonAlt", base_color=comp_rgba, emission=comp_rgba, emission_strength=10.0)

    floor_z = 0.0
    if preset == "neon_stage":
        floor_z = 0.18
        bpy.ops.mesh.primitive_cylinder_add(vertices=48, radius=3.4, depth=0.18, location=(0, 0, 0.09))
        bpy.context.active_object.data.materials.append(dark_metal)
        bpy.ops.mesh.primitive_torus_add(major_radius=3.42, minor_radius=0.045, location=(0, 0, 0.18))
        bpy.context.active_object.data.materials.append(neon_main)
        for idx in range(7):
            ang = math.radians(-68 + idx * 22.6)
            x = 5.4 * math.sin(ang)
            y = 4.6 * math.cos(ang)
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(x, y, 2.7))
            col = bpy.context.active_object
            col.scale = (0.16, 0.16, 5.4)
            col.data.materials.append(dark_metal)
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(x * 0.96, y * 0.96, 2.7))
            strip = bpy.context.active_object
            strip.scale = (0.06, 0.06, 4.9)
            strip.data.materials.append(neon_main if idx % 2 == 0 else neon_alt)
        add_spot("KeySpot", (2.8, -4.6, 5.4), (0, 0, 1.4), 1800, (1.0, 0.94, 0.88), 44)
        add_spot("BackRimL", (-3.8, 3.8, 4.8), (0, 0, 1.5), 2200, accent, 42)
        add_spot("BackRimR", (3.8, 3.8, 4.8), (0, 0, 1.5), 2000, comp_rgb, 42)
    elif preset == "moonlit_water":
        moon_mat = make_mat("MoonDisc", base_color=(0.92, 0.96, 1.0, 1.0), emission=(0.78, 0.89, 1.0, 1.0), emission_strength=9.5)
        bpy.ops.mesh.primitive_uv_sphere_add(segments=36, ring_count=20, radius=2.3, location=(0.0, 22.0, 6.2))
        bpy.context.active_object.data.materials.append(moon_mat)
        rock_mat = make_mat("WetRock", base_color=(0.03, 0.035, 0.042, 1.0), metallic=0.1, roughness=0.22)
        for rx, ry, rz, rs in [(-4.8, 4.5, 0.5, 1.5), (5.2, 5.5, 0.6, 1.8), (-6.5, 9.2, 0.9, 2.2), (6.8, 10.5, 1.0, 2.4)]:
            bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=rs, location=(rx, ry, rz))
            r_obj = bpy.context.active_object
            r_obj.scale = (1.3, 1.0, 0.65)
            r_obj.data.materials.append(rock_mat)
        add_spot("MoonBack", (0.0, 14.0, 7.5), (0.0, 0.0, 1.3), 4200, (0.72, 0.86, 1.0), 58)
        add_spot("RimWater", (-3.5, -2.5, 3.8), (0.0, 0.0, 1.3), 900, accent, 55)
        add_area("MoonFill", (2.4, -4.5, 3.2), (0.0, 0.0, 1.4), 240, (0.78, 0.87, 1.0), 3.0)
    elif preset == "dark_studio_spotlights":
        bpy.ops.mesh.primitive_plane_add(size=24.0, location=(0, 5.6, 4.5), rotation=(math.radians(90), 0, 0))
        bpy.context.active_object.data.materials.append(make_mat("StudioWall", base_color=(0.03, 0.032, 0.042, 1.0), metallic=0.05, roughness=0.55))
        bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0, 4.9, 0.05))
        bar = bpy.context.active_object
        bar.scale = (7.2, 0.08, 0.08)
        bar.data.materials.append(neon_main)
        add_spot("StudioKey", (3.6, -4.2, 4.8), (0, 0, 1.4), 2000, (1.0, 0.92, 0.84), 40)
        add_spot("StudioRim", (-3.4, 3.5, 4.6), (0, 0, 1.5), 1800, accent, 38)
        add_area("SoftFill", (-3.0, -3.5, 2.5), (0, 0, 1.4), 180, (0.85, 0.92, 1.0), 4.0)
    else:
        bldg_mat = make_mat("WetConcrete", base_color=(0.025, 0.028, 0.038, 1.0), metallic=0.25, roughness=0.14)
        for tx, ty, tz, sx, sy, sz in [(-5.4, 3.8, 4.5, 2.2, 3.2, 9.0), (5.4, 4.2, 4.5, 2.2, 3.2, 9.0), (-4.6, 9.5, 5.0, 2.4, 3.4, 10.0), (4.6, 9.8, 5.0, 2.4, 3.4, 10.0)]:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(tx, ty, tz))
            b = bpy.context.active_object
            b.scale = (sx, sy, sz)
            b.data.materials.append(bldg_mat)
        for sx, sy, sz, use_main in [(-4.1, 2.8, 3.0, True), (4.1, 3.2, 2.6, False), (-3.3, 8.2, 3.8, False), (3.3, 8.6, 4.2, True)]:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=(sx, sy, sz))
            s_obj = bpy.context.active_object
            s_obj.scale = (0.12, 0.95, 2.2)
            s_obj.data.materials.append(neon_main if use_main else neon_alt)
        add_spot("AlleyKey", (2.6, -4.5, 5.2), (0, 0, 1.4), 1600, (0.95, 0.92, 1.0), 45)
        add_spot("AlleyNeonL", (-3.5, 5.0, 4.5), (0, 0, 1.4), 2200, accent, 52)
        add_spot("AlleyNeonR", (3.5, 5.0, 4.5), (0, 0, 1.4), 1900, comp_rgb, 52)

    comp = bpy.data.node_groups.new("MVSStageComp", "CompositorNodeTree")
    comp.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    scene.compositing_node_group = comp
    cn = comp.nodes
    cl = comp.links
    rl = cn.new("CompositorNodeRLayers")
    cg = cn.new("CompositorNodeGlare")
    cg.inputs["Type"].default_value = "Fog Glow"
    cg.inputs["Quality"].default_value = "Medium"
    cg.inputs["Threshold"].default_value = 0.75
    cg.inputs["Strength"].default_value = 0.35
    cg.inputs["Size"].default_value = 7
    cout = cn.new("NodeGroupOutput")
    cl.new(rl.outputs["Image"], cg.inputs["Image"])
    cl.new(cg.outputs["Image"], cout.inputs["Image"])
    return floor_z, make_mat


def place_library_character(char_id, cols, pose_name, floor_z, kit_dir):
    if kit_dir and kit_dir not in sys.path:
        sys.path.insert(0, kit_dir)
    import ai_scene_kit
    before_names = set(bpy.data.objects.keys())
    res = ai_scene_kit.load_character(char_id, collections=cols or None, clear_scene=False)
    if pose_name and res.get("primary_armature"):
        try:
            ai_scene_kit.apply_mustard_pose(res["primary_armature"], pose_name)
        except Exception as e:
            print(f"WARN pose apply failed: {e}", flush=True)
    bpy.context.view_layer.update()
    new_objs = [bpy.data.objects[n] for n in bpy.data.objects.keys() if n not in before_names]
    meshes = [o for o in new_objs if o.type == "MESH" and not o.hide_render]
    if not meshes:
        return None, 1.45, 1.75
    xs, ys, zs = [], [], []
    for o in meshes:
        mw = o.matrix_world
        for c in o.bound_box:
            p = mw @ Vector(c)
            xs.append(p.x); ys.append(p.y); zs.append(p.z)
    cx = (min(xs) + max(xs)) * 0.5
    cy = (min(ys) + max(ys)) * 0.5
    min_z = min(zs)
    h = max(0.3, max(zs) - min_z)
    for o in new_objs:
        if o.parent is None:
            o.location.x -= cx
            o.location.y -= cy
            o.location.z += (floor_z - min_z)
    bpy.context.view_layer.update()
    root_anchor = bpy.data.objects.get(res["primary_armature"]) if res.get("primary_armature") else (new_objs[0] if new_objs else None)
    return root_anchor, floor_z + h * 0.56, h
'''


_STAGE_BLENDER_SCRIPT = r'''
import json
import math
import sys
import bpy
from mathutils import Vector

argv = sys.argv
cfg_path = argv[argv.index("--") + 1]
with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

scene = bpy.context.scene
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
for mesh in list(bpy.data.meshes):
    bpy.data.meshes.remove(mesh)
for mat in list(bpy.data.materials):
    bpy.data.materials.remove(mat)

''' + _STAGE_SHARED_HELPERS + '''

scene.render.image_settings.media_type = "IMAGE"
scene.render.image_settings.file_format = "PNG"

floor_z, make_mat = build_stage_scene(scene, cfg)
target_z = 1.45

stage_mode = cfg.get("stage_mode", "empty_stage")
subj_path = cfg.get("subject_image", "")
char_id = (cfg.get("character_id") or "").strip()

if stage_mode == "character_3d" and char_id:
    _, target_z, _ = place_library_character(
        char_id,
        cfg.get("character_collections") or None,
        cfg.get("pose_name") or "",
        floor_z,
        cfg.get("ai_scene_kit_dir") or "",
    )
elif stage_mode == "photo_in_stage" and subj_path:
    img = bpy.data.images.load(subj_path, check_existing=False)
    iw, ih = max(1, img.size[0]), max(1, img.size[1])
    plane_h = 2.6
    plane_w = plane_h * (iw / ih)
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0.0, 0.0, floor_z + 1.35), rotation=(math.radians(90), 0, 0))
    hero = bpy.context.active_object
    hero.name = "SubjectFrame"
    hero.scale = (plane_w, plane_h, 1.0)
    hmat = bpy.data.materials.new("SubjectMat")
    if hmat.node_tree is None:
        hmat.use_nodes = True
    nt = hmat.node_tree
    bsdf = nt.nodes.get("Principled BSDF")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(tex.outputs["Color"], bsdf.inputs["Emission Color"])
    bsdf.inputs["Emission Strength"].default_value = 0.85
    bsdf.inputs["Roughness"].default_value = 0.35
    hero.data.materials.append(hmat)
    target_z = floor_z + 1.35

target_empty = bpy.data.objects.new("StageTarget", None)
bpy.context.collection.objects.link(target_empty)
target_empty.location = (0.0, 0.0, target_z)

cam_data = bpy.data.cameras.new("StageCamera")
cam_obj = bpy.data.objects.new("StageCamera", cam_data)
bpy.context.collection.objects.link(cam_obj)
scene.camera = cam_obj
track = cam_obj.constraints.new(type="TRACK_TO")
track.target = target_empty
track.track_axis = "TRACK_NEGATIVE_Z"
track.up_axis = "UP_Y"

for shot in cfg["shots"]:
    lx, ly, lz = shot["loc"]
    cam_obj.location = (lx, ly, max(0.35, lz + (target_z - 1.45) * 0.5))
    cam_data.lens = float(shot.get("lens", 35.0))
    scene.render.filepath = shot["out_path"]
    bpy.ops.render.render(write_still=True)

bpy.ops.wm.save_as_mainfile(filepath=cfg["blend_out"])
print("BLENDER_STAGE_DONE", len(cfg["shots"]), flush=True)
'''


_TURNAROUND_BLENDER_SCRIPT = r'''
import json
import sys
import bpy

argv = sys.argv
cfg_path = argv[argv.index("--") + 1]
with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

kit_dir = cfg.get("ai_scene_kit_dir") or ""
if kit_dir and kit_dir not in sys.path:
    sys.path.insert(0, kit_dir)

import ai_scene_kit

res = ai_scene_kit.load_character(
    cfg["character_id"],
    collections=cfg.get("collections") or None,
    clear_scene=True,
)
pose_name = (cfg.get("pose_name") or "").strip()
if pose_name and res.get("primary_armature"):
    try:
        ai_scene_kit.apply_mustard_pose(res["primary_armature"], pose_name)
    except Exception as e:
        print(f"WARN pose apply failed: {e}", flush=True)

scene = bpy.context.scene
scene.render.use_simplify = True
scene.render.simplify_subdivision_render = 1
scene.view_settings.view_transform = "AgX"
scene.view_settings.exposure = 0.05

vw = int(cfg["view_width"])
vh = int(cfg["view_height"])
samples = int(cfg.get("samples", 24))

for v in cfg["views"]:
    ai_scene_kit.frame_shot(
        style=v["style"],
        azimuth_deg=float(v["azimuth"]),
        elevation_deg=float(v["elevation"]),
        lens=float(v["lens"]),
        add_lights=True,
        aspect=vw / max(1, vh),
    )
    ai_scene_kit.quick_render(v["out_path"], width=vw, height=vh, engine="BLENDER_EEVEE", samples=samples)

bpy.ops.wm.save_as_mainfile(filepath=cfg["blend_out"])
print("BLENDER_TURNAROUND_DONE", len(cfg["views"]), flush=True)
'''


_PREVIS_BLENDER_SCRIPT = r'''
import json
import math
import sys
import bpy
from mathutils import Vector

argv = sys.argv
cfg_path = argv[argv.index("--") + 1]
with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = json.load(f)

scene = bpy.context.scene
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
for mesh in list(bpy.data.meshes):
    bpy.data.meshes.remove(mesh)
for mat in list(bpy.data.materials):
    bpy.data.materials.remove(mat)

''' + _STAGE_SHARED_HELPERS + '''

floor_z, make_mat = build_stage_scene(scene, cfg)
target_z = floor_z + 1.05
char_id = (cfg.get("character_id") or "").strip()
subj_root = None

if char_id:
    subj_root, target_z, _ = place_library_character(
        char_id,
        cfg.get("character_collections") or None,
        cfg.get("pose_name") or "",
        floor_z,
        cfg.get("ai_scene_kit_dir") or "",
    )
    end_pose = (cfg.get("end_pose_name") or "").strip()
    if end_pose and subj_root and subj_root.type == "ARMATURE":
        def _kf_arm(arm, frame_num):
            for pb in arm.pose.bones:
                pb.keyframe_insert("location", frame=frame_num)
                if pb.rotation_mode == "QUATERNION":
                    pb.keyframe_insert("rotation_quaternion", frame=frame_num)
                else:
                    pb.keyframe_insert("rotation_euler", frame=frame_num)
        try:
            import ai_scene_kit
            _kf_arm(subj_root, 1)
            ai_scene_kit.apply_mustard_pose(subj_root, end_pose)
            _kf_arm(subj_root, max(12, int(cfg["frames"])))
        except Exception as e:
            print(f"WARN end_pose choreography skipped: {e}", flush=True)
else:
    # Clean Flick-style 3D performer silhouette stand-in so motion/camera trajectory reads cleanly
    stand_mat = make_mat("PerformerSilhouette", base_color=(0.14, 0.16, 0.22, 1.0), metallic=0.15, roughness=0.35)
    parent_empty = bpy.data.objects.new("PerformerStandIn", None)
    bpy.context.collection.objects.link(parent_empty)
    parent_empty.location = (0.0, 0.0, floor_z)
    parts = [
        ("Legs", (0.0, 0.0, 0.45), (0.22, 0.14, 0.90), "CAPSULE"),
        ("Torso", (0.0, 0.0, 1.16), (0.28, 0.18, 0.56), "CUBE"),
        ("Head", (0.0, 0.0, 1.60), (0.13, 0.13, 0.13), "SPHERE"),
    ]
    for pname, loc, scl, kind in parts:
        if kind == "SPHERE":
            bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=16, radius=1.0, location=loc)
        else:
            bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
        ob = bpy.context.active_object
        ob.name = pname
        ob.scale = scl
        ob.data.materials.append(stand_mat)
        ob.parent = parent_empty
    subj_root = parent_empty
    target_z = floor_z + 1.15

total_frames = max(12, int(cfg["frames"]))
scene.frame_start = 1
scene.frame_end = total_frames
scene.render.fps = 24
scene.render.fps_base = 1.0

target_empty = bpy.data.objects.new("PrevisTarget", None)
bpy.context.collection.objects.link(target_empty)
target_empty.location = (0.0, 0.0, target_z)

cam_data = bpy.data.cameras.new("PrevisCamera")
cam_obj = bpy.data.objects.new("PrevisCamera", cam_data)
bpy.context.collection.objects.link(cam_obj)
scene.camera = cam_obj
track = cam_obj.constraints.new(type="TRACK_TO")
track.target = target_empty
track.track_axis = "TRACK_NEGATIVE_Z"
track.up_axis = "UP_Y"

move = cfg.get("camera_move", "orbit_arc")
key_frames = sorted(set([1, max(2, total_frames // 3), max(3, (2 * total_frames) // 3), total_frames]))
for f in key_frames:
    t = (f - 1) / max(1, total_frames - 1)
    ease = 0.5 - 0.5 * math.cos(math.pi * t)
    if move == "dolly_push":
        cam_obj.location = (0.25 * math.sin(ease * math.pi), -5.8 + 3.0 * ease, target_z + 0.35 - 0.25 * ease)
        cam_data.lens = 32.0 + 18.0 * ease
    elif move == "crane_reveal":
        ang = math.radians(-18 + 36 * ease)
        r = 4.6 - 0.8 * ease
        cam_obj.location = (r * math.sin(ang), -r * math.cos(ang), floor_z + 0.45 + 1.9 * ease)
        cam_data.lens = 34.0
    elif move == "handheld_sway":
        ang = math.radians(18 * math.sin(2.0 * math.pi * t))
        r = 3.8 + 0.45 * math.cos(2.0 * math.pi * t)
        cam_obj.location = (r * math.sin(ang), -r * math.cos(ang), target_z + 0.15 * math.sin(4.0 * math.pi * t))
        cam_data.lens = 42.0
    else:  # orbit_arc
        ang = math.radians(-38 + 76 * ease)
        r = 4.2 - 0.35 * math.sin(math.pi * ease)
        cam_obj.location = (r * math.sin(ang), -r * math.cos(ang), target_z + 0.28 + 0.15 * math.sin(math.pi * ease))
        cam_data.lens = 38.0
    cam_obj.keyframe_insert("location", frame=f)
    cam_data.keyframe_insert("lens", frame=f)

if subj_root is not None:
    base_rz = subj_root.rotation_euler.z
    for f in key_frames:
        t = (f - 1) / max(1, total_frames - 1)
        subj_root.rotation_euler.z = base_rz + math.radians(7.0 * math.sin(2.0 * math.pi * t))
        subj_root.keyframe_insert("rotation_euler", frame=f)

# Render First Frame PNG
scene.frame_set(1)
scene.render.image_settings.media_type = "IMAGE"
scene.render.image_settings.file_format = "PNG"
scene.render.filepath = cfg["first_frame_out"]
bpy.ops.render.render(write_still=True)

# Optional Z-Depth + Normal Pass export during 24fps animation render
if cfg.get("export_passes") and cfg.get("passes_dir"):
    vl = scene.view_layers[0]
    vl.use_pass_z = True
    vl.use_pass_normal = True
    ng = scene.compositing_node_group
    cn = ng.nodes
    cl = ng.links
    rl = next(n for n in cn if n.bl_idname == "CompositorNodeRLayers")
    norm_node = cn.new("CompositorNodeNormalize")
    out_file = cn.new("CompositorNodeOutputFile")
    out_file.directory = cfg["passes_dir"]
    if hasattr(out_file, "file_name"):
        out_file.file_name = ""
    out_file.format.media_type = "IMAGE"
    out_file.format.file_format = "PNG"
    out_file.file_output_items.clear()
    out_file.file_output_items.new("RGBA", "depth_")
    out_file.file_output_items.new("RGBA", "normal_")
    cl.new(rl.outputs["Depth"], norm_node.inputs["Value"])
    cl.new(norm_node.outputs["Value"], out_file.inputs["depth_"])
    cl.new(rl.outputs["Normal"], out_file.inputs["normal_"])

# Render 24fps Motion Pre-Vis MP4
scene.render.image_settings.media_type = "VIDEO"
scene.render.image_settings.file_format = "FFMPEG"
scene.render.ffmpeg.format = "MPEG4"
scene.render.ffmpeg.codec = "H264"
scene.render.ffmpeg.constant_rate_factor = "HIGH"
scene.render.ffmpeg.ffmpeg_preset = "REALTIME"
scene.render.ffmpeg.audio_codec = "NONE"
scene.render.filepath = cfg["video_out"]
bpy.ops.render.render(animation=True)

bpy.ops.wm.save_as_mainfile(filepath=cfg["blend_out"])
print("BLENDER_PREVIS_DONE", total_frames, flush=True)
'''


STAGE_CAMERA_SHOTS: list[dict[str, Any]] = [
    {"id": "wide", "label": "Wide Establishing", "loc": [0.0, -7.2, 2.2], "lens": 28.0},
    {"id": "medium", "label": "Medium Front", "loc": [0.35, -4.6, 1.65], "lens": 40.0},
    {"id": "low_hero", "label": "Low Hero Angle", "loc": [-1.4, -4.4, 0.72], "lens": 32.0},
    {"id": "left_orbit", "label": "Left 3/4 Orbit", "loc": [-4.2, -3.9, 1.85], "lens": 38.0},
    {"id": "right_orbit", "label": "Right 3/4 Orbit", "loc": [4.2, -3.9, 1.85], "lens": 38.0},
    {"id": "closeup", "label": "Tight Dramatic", "loc": [0.0, -2.9, 1.52], "lens": 55.0},
]


def _execute_blender_script(
    blender_exe: str,
    script_path: Path,
    cfg_path: Path,
    log_fn: Callable[[str], None],
    cancel_event: threading.Event | None = None,
    timeout_sec: float = 1800.0,
) -> None:
    cmd = [
        blender_exe,
        "--background",
        "--factory-startup",
        "--python",
        str(script_path),
        "--",
        str(cfg_path),
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output_lines: list[str] = []
    start = time.time()

    def _reader() -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip()
            if not line:
                continue
            output_lines.append(line)
            if "Fra:" in line or "Saved:" in line or "BLENDER_" in line or "Error" in line:
                log_fn(f"[Blender] {line[:180]}")

    t = threading.Thread(target=_reader, daemon=True)
    t.start()

    while proc.poll() is None:
        if cancel_event and cancel_event.is_set():
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            raise InterruptedError("Blender task cancelled by user")
        if time.time() - start > timeout_sec:
            proc.kill()
            raise TimeoutError(f"Blender timed out after {int(timeout_sec)}s")
        time.sleep(0.25)

    t.join(timeout=5)
    if proc.stdout is not None:
        try:
            proc.stdout.close()
        except Exception:
            pass
    if proc.returncode != 0:
        tail = "\n".join(output_lines[-15:])
        raise RuntimeError(f"Blender exited with code {proc.returncode}:\n{tail}")


def _render_finish(
    work_dir: Path,
    input_video: Path,
    preset: str,
    drops: list[float] | None,
    beat_reactive: bool,
    log_fn: Callable[[str], None],
    cancel_event: threading.Event | None,
    blender_path: str,
    preview_seconds: float | None = None,
) -> dict[str, Any]:
    """Use one compositor for a frame comparison and for full video output."""
    if preset not in BLENDER_FINISH_PRESETS or preset == "none":
        raise ValueError("Choose an available Blender finish.")
    preset_cfg = BLENDER_FINISH_PRESETS[preset]

    blender_exe = find_blender_exe(blender_path)
    if not blender_exe:
        raise FileNotFoundError("Blender executable was not found on this PC.")

    probe = pipeline.ffprobe_info(input_video)
    if not probe:
        raise RuntimeError(f"Cannot probe input video for Blender finishing: {input_video}")

    vstream = next(s for s in probe["streams"] if s.get("codec_type") == "video")
    width = int(vstream["width"])
    height = int(vstream["height"])
    fps_num, fps_den = _parse_fps(probe)
    fps_float = fps_num / max(1, fps_den)
    duration = float(probe["format"].get("duration") or 0.0)
    nb_frames_raw = vstream.get("nb_frames")
    if nb_frames_raw and str(nb_frames_raw).isdigit():
        total_frames = int(nb_frames_raw)
    else:
        total_frames = max(1, int(round(duration * fps_float)))

    beat_reactive = finish_beats(preset, beat_reactive)
    drop_frames = sorted(
        {max(2, min(total_frames - 1, int(round(float(d) * fps_float)) + 1)) for d in (drops or []) if float(d) > 0.1}
    ) if beat_reactive else []

    work_dir.mkdir(parents=True, exist_ok=True)
    video_only_out = work_dir / "finished_video_only.mp4"
    if video_only_out.exists():
        video_only_out.unlink()

    cfg = {
        "input_video": str(input_video.resolve()),
        "video_only_out": str(video_only_out.resolve()),
        "width": width,
        "height": height,
        "fps": fps_num,
        "fps_base": float(fps_den),
        "total_frames": total_frames,
        "beat_reactive": bool(beat_reactive),
        "drop_frames": drop_frames,
        **preset_cfg,
    }
    if preview_seconds is not None:
        cfg.update(preview_frame=min(total_frames, max(1, int(preview_seconds * fps_float) + 1)),
                   before=str((work_dir/"before.png").resolve()), after=str((work_dir/"after.png").resolve()))
    cfg_path = work_dir / "finish_cfg.json"
    script_path = work_dir / "run_finish.py"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    script_path.write_text(_FINISH_BLENDER_SCRIPT, encoding="utf-8")

    log_fn(
        f"Running Blender 5.2 finishing pass ({preset}, {width}x{height}, {total_frames} frames, "
        f"{len(drop_frames)} beat drop impulse(s))..."
    )
    _execute_blender_script(
        blender_exe=blender_exe,
        script_path=script_path,
        cfg_path=cfg_path,
        log_fn=log_fn,
        cancel_event=cancel_event,
        timeout_sec=90 if preview_seconds is not None else 1800,
    )
    return cfg


def preview_finish(input_video: Path, preset: str, seconds: float, drops, beat_reactive: bool):
    with tempfile.TemporaryDirectory(prefix="mvs-look-") as temp:
        cfg = _render_finish(Path(temp), input_video, preset, drops, beat_reactive,
                             lambda _: None, None, "", preview_seconds=seconds)
        if not all(Path(cfg[key]).is_file() for key in ("before", "after")):
            raise RuntimeError("Blender could not render the comparison frames.")
        return cfg["preview_frame"], Path(cfg["before"]).read_bytes(), Path(cfg["after"]).read_bytes()


def run_blender_finish(
    job_dir: Path,
    input_video: Path,
    audio_path: Path,
    preset: str = "cinematic_agx",
    drops: list[float] | None = None,
    beat_reactive: bool = True,
    log_fn: Callable[[str], None] = print,
    cancel_event: threading.Event | None = None,
    blender_path: str = "",
) -> tuple[Path, dict[str, Any]]:
    cfg = _render_finish(job_dir / "blender", input_video, preset, drops, beat_reactive,
                         log_fn, cancel_event, blender_path)
    video_only_out = Path(cfg["video_only_out"])
    if not pipeline.ffprobe_info(video_only_out):
        raise RuntimeError("Blender compositor did not produce a valid finished video.")

    final_path = job_dir / "final_blender.mp4"
    final_probe = mux_finish(video_only_out, audio_path, final_path, cfg["total_frames"], cfg["fps"]/cfg["fps_base"])

    log_fn(f"Blender 5.2 finish complete · {cfg['label']} ({final_path.name}).")
    return final_path, final_probe


def mux_finish(video_only_out: Path, audio_path: Path, final_path: Path,
               total_frames: int, fps: float) -> dict[str, Any]:
    # -shortest can end a stream copy one frame early at an AAC packet boundary.
    # Fit the audio to the video clock and pass every video packet through.
    seconds = total_frames / fps
    with tempfile.TemporaryDirectory(dir=final_path.parent, prefix="finish-") as tmp:
        staged = Path(tmp) / final_path.name
        subprocess.run([
            pipeline.FFMPEG_BIN, "-nostdin", "-v", "error", "-xerror",
            "-i", str(video_only_out), "-i", str(audio_path),
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
            "-af", f"apad,atrim=duration={seconds:.9f}", "-c:a", "aac",
            "-b:a", "320k", "-ar", "48000", "-movflags", "+faststart", str(staged),
        ], check=True)
        probe = pipeline.ffprobe_info(staged)
        streams = (probe or {}).get("streams", [])
        video = next((s for s in streams if s["codec_type"] == "video"), {})
        audio = next((s for s in streams if s["codec_type"] == "audio"), {})
        if (int(video.get("nb_frames", 0)) != total_frames
                or abs(float(audio.get("duration", 0)) - seconds) > 0.05):
            raise RuntimeError(f"Blender finish needs {total_frames} frames and {seconds:.3f}s of audio.")
        staged.replace(final_path)
        return probe


def render_blender_stage_anchors(
    out_dir: Path,
    preset: str = "neon_stage",
    aspect_ratio: str = "1:1 (Square)",
    num_angles: int = 4,
    accent_color: str = "#00d4ff",
    stage_mode: str = "empty_stage",
    subject_image: Path | None = None,
    character_id: str = "",
    character_collections: list[str] | None = None,
    pose_name: str = "",
    resolution_override: tuple[int, int] | None = None,
    samples: int = 32,
    log_fn: Callable[[str], None] = print,
    blender_path: str = "",
) -> dict[str, Any]:
    """Apply Option B: Render multi-angle 3D stage camera anchor images + .blend file."""
    blender_exe = find_blender_exe(blender_path)
    if not blender_exe:
        raise FileNotFoundError("Blender executable was not found on this PC.")

    if preset not in BLENDER_STAGE_PRESETS:
        preset = "neon_stage"

    out_dir.mkdir(parents=True, exist_ok=True)
    if resolution_override:
        width, height = int(resolution_override[0]), int(resolution_override[1])
    else:
        width, height = STAGE_RESOLUTION_MAP.get(aspect_ratio, (1024, 1024))

    count = max(1, min(len(STAGE_CAMERA_SHOTS), int(num_angles)))
    chosen_shots = STAGE_CAMERA_SHOTS[:count]
    shot_configs: list[dict[str, Any]] = []
    for idx, s in enumerate(chosen_shots, start=1):
        fname = f"angle_{idx:02d}_{s['id']}.png"
        shot_configs.append(
            {
                "filename": fname,
                "label": s["label"],
                "loc": s["loc"],
                "lens": s["lens"],
                "out_path": str((out_dir / fname).resolve()),
            }
        )

    blend_out = out_dir / "stage_scene.blend"
    cfg = {
        "preset": preset,
        "width": width,
        "height": height,
        "samples": max(4, int(samples)),
        "accent_rgb": list(_hex_to_rgb(accent_color)),
        "stage_mode": stage_mode,
        "subject_image": str(subject_image.resolve()) if (subject_image and subject_image.exists()) else "",
        "character_id": character_id.strip(),
        "character_collections": list(character_collections or []),
        "pose_name": pose_name.strip(),
        "ai_scene_kit_dir": str(AI_SCENE_KIT_DIR),
        "shots": shot_configs,
        "blend_out": str(blend_out.resolve()),
    }
    cfg_path = out_dir / "stage_cfg.json"
    script_path = out_dir / "render_stage.py"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    script_path.write_text(_STAGE_BLENDER_SCRIPT, encoding="utf-8")

    log_fn(f"Rendering {count} Blender 3D stage anchor(s) ({preset}, {width}x{height})...")
    _execute_blender_script(
        blender_exe=blender_exe,
        script_path=script_path,
        cfg_path=cfg_path,
        log_fn=log_fn,
        timeout_sec=600.0,
    )

    rendered_images: list[dict[str, str]] = []
    for sc in shot_configs:
        img_p = out_dir / sc["filename"]
        if not img_p.exists() or img_p.stat().st_size < 1000:
            raise RuntimeError(f"Blender stage render missing or empty: {img_p.name}")
        rendered_images.append({"filename": sc["filename"], "label": sc["label"]})

    return {
        "preset": preset,
        "aspect_ratio": aspect_ratio,
        "width": width,
        "height": height,
        "blend_file": blend_out.name if blend_out.exists() else "",
        "images": rendered_images,
    }


def render_character_turnaround_sheet(
    out_dir: Path,
    character_id: str,
    collections: list[str] | None = None,
    pose_name: str = "",
    view_size: tuple[int, int] = (640, 768),
    samples: int = 24,
    log_fn: Callable[[str], None] = print,
    blender_path: str = "",
) -> dict[str, Any]:
    """Load a 3D character via ai_scene_kit, render 4 turnaround angles, and stitch a 2x2 sheet."""
    blender_exe = find_blender_exe(blender_path)
    if not blender_exe:
        raise FileNotFoundError("Blender executable was not found on this PC.")
    if not character_id.strip():
        raise ValueError("character_id is required")

    out_dir.mkdir(parents=True, exist_ok=True)
    vw, vh = max(128, int(view_size[0])), max(128, int(view_size[1]))
    view_specs = [
        {"filename": "view_01_front.png", "label": "Front Full Body", "style": "full_body", "azimuth": 0.0, "elevation": 6.0, "lens": 55.0},
        {"filename": "view_02_three_quarter_l.png", "label": "3/4 Left", "style": "full_body", "azimuth": -38.0, "elevation": 7.0, "lens": 55.0},
        {"filename": "view_03_three_quarter_r.png", "label": "3/4 Right", "style": "full_body", "azimuth": 38.0, "elevation": 7.0, "lens": 55.0},
        {"filename": "view_04_portrait.png", "label": "Face Close-Up", "style": "portrait", "azimuth": 12.0, "elevation": 4.0, "lens": 65.0},
    ]
    for v in view_specs:
        v["out_path"] = str((out_dir / v["filename"]).resolve())

    blend_out = out_dir / "character_sheet.blend"
    cfg = {
        "character_id": character_id.strip(),
        "collections": list(collections or []),
        "pose_name": pose_name.strip(),
        "ai_scene_kit_dir": str(AI_SCENE_KIT_DIR),
        "view_width": vw,
        "view_height": vh,
        "samples": max(4, int(samples)),
        "views": view_specs,
        "blend_out": str(blend_out.resolve()),
    }
    cfg_path = out_dir / "turnaround_cfg.json"
    script_path = out_dir / "render_turnaround.py"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    script_path.write_text(_TURNAROUND_BLENDER_SCRIPT, encoding="utf-8")

    log_fn(f"Rendering 3D character turnaround sheet for '{character_id}' ({vw}x{vh} x4)...")
    _execute_blender_script(
        blender_exe=blender_exe,
        script_path=script_path,
        cfg_path=cfg_path,
        log_fn=log_fn,
        timeout_sec=600.0,
    )

    pad = 8
    sheet = Image.new("RGB", (vw * 2 + pad, vh * 2 + pad), (12, 14, 20))
    coords = [(0, 0), (vw + pad, 0), (0, vh + pad), (vw + pad, vh + pad)]
    rendered_views: list[dict[str, str]] = []
    for i, v in enumerate(view_specs):
        vp = out_dir / v["filename"]
        if not vp.exists() or vp.stat().st_size < 1000:
            raise RuntimeError(f"Character turnaround view missing: {vp.name}")
        with Image.open(vp) as im:
            sheet.paste(im.convert("RGB"), coords[i])
        rendered_views.append({"filename": v["filename"], "label": v["label"]})

    sheet_path = out_dir / "character_sheet.png"
    sheet.save(sheet_path)
    return {
        "character_id": character_id,
        "sheet_file": sheet_path.name,
        "blend_file": blend_out.name if blend_out.exists() else "",
        "width": sheet.width,
        "height": sheet.height,
        "views": rendered_views,
    }


def _encode_png_frames_to_mp4(frames: list[Path], out_mp4: Path, fps: int = 24) -> bool:
    if not frames:
        return False
    list_file = out_mp4.with_suffix(".concat.txt")
    dur = 1.0 / max(1, fps)
    lines = []
    for p in frames:
        lines.append(f"file '{p.as_posix()}'")
        lines.append(f"duration {dur:.6f}")
    lines.append(f"file '{frames[-1].as_posix()}'")
    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    subprocess.run(
        [
            pipeline.FFMPEG_BIN,
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_file),
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-preset",
            "fast",
            "-crf",
            "16",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(out_mp4),
        ],
        check=True,
    )
    list_file.unlink(missing_ok=True)
    return pipeline.ffprobe_info(out_mp4) is not None


def render_blender_previs_clip(
    out_dir: Path,
    preset: str = "neon_stage",
    camera_move: str = "orbit_arc",
    aspect_ratio: str = "1:1 (Square)",
    duration_sec: float = 5.0,
    accent_color: str = "#00d4ff",
    character_id: str = "",
    character_collections: list[str] | None = None,
    pose_name: str = "",
    end_pose_name: str = "",
    export_passes: bool = True,
    resolution_override: tuple[int, int] | None = None,
    samples: int = 12,
    log_fn: Callable[[str], None] = print,
    blender_path: str = "",
) -> dict[str, Any]:
    """Render a Flick-style 3D pre-vis camera/blocking motion video + first frame PNG + optional Depth/Normal passes."""
    blender_exe = find_blender_exe(blender_path)
    if not blender_exe:
        raise FileNotFoundError("Blender executable was not found on this PC.")

    if preset not in BLENDER_STAGE_PRESETS:
        preset = "neon_stage"
    if camera_move not in PREVIS_CAMERA_MOVES:
        camera_move = "orbit_arc"

    out_dir.mkdir(parents=True, exist_ok=True)
    if resolution_override:
        width, height = int(resolution_override[0]), int(resolution_override[1])
    else:
        raw_w, raw_h = STAGE_RESOLUTION_MAP.get(aspect_ratio, (1024, 1024))
        # Fast pre-vis resolution (divisible by 16) while matching exact aspect ratio
        width = max(256, int(round((raw_w * 0.65) / 16) * 16))
        height = max(256, int(round((raw_h * 0.65) / 16) * 16))

    frames = max(12, min(240, int(round(float(duration_sec) * 24))))
    first_frame_out = out_dir / "previs_first_frame.png"
    video_out = out_dir / "previs_motion.mp4"
    blend_out = out_dir / "previs_scene.blend"
    passes_dir = out_dir / "passes"
    if video_out.exists():
        video_out.unlink()
    if export_passes:
        passes_dir.mkdir(parents=True, exist_ok=True)

    cfg = {
        "preset": preset,
        "camera_move": camera_move,
        "width": width,
        "height": height,
        "frames": frames,
        "samples": max(4, int(samples)),
        "accent_rgb": list(_hex_to_rgb(accent_color)),
        "character_id": character_id.strip(),
        "character_collections": list(character_collections or []),
        "pose_name": pose_name.strip(),
        "end_pose_name": end_pose_name.strip(),
        "export_passes": bool(export_passes),
        "passes_dir": str(passes_dir.resolve()) if export_passes else "",
        "ai_scene_kit_dir": str(AI_SCENE_KIT_DIR),
        "first_frame_out": str(first_frame_out.resolve()),
        "video_out": str(video_out.resolve()),
        "blend_out": str(blend_out.resolve()),
    }
    cfg_path = out_dir / "previs_cfg.json"
    script_path = out_dir / "render_previs.py"
    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    script_path.write_text(_PREVIS_BLENDER_SCRIPT, encoding="utf-8")

    log_fn(f"Rendering Blender 3D Pre-Vis motion ({camera_move}, {preset}, {width}x{height}, {frames}f)...")
    _execute_blender_script(
        blender_exe=blender_exe,
        script_path=script_path,
        cfg_path=cfg_path,
        log_fn=log_fn,
        timeout_sec=600.0,
    )

    if not first_frame_out.exists() or first_frame_out.stat().st_size < 500:
        raise RuntimeError("Pre-vis first frame PNG missing or empty.")
    if not pipeline.ffprobe_info(video_out):
        raise RuntimeError("Pre-vis motion MP4 missing or failed ffprobe validation.")

    depth_file = ""
    normal_file = ""
    if export_passes and passes_dir.exists():
        d_pngs = sorted(passes_dir.glob("*depth*.png"))
        n_pngs = sorted(passes_dir.glob("*normal*.png"))
        d_out = out_dir / "previs_depth.mp4"
        n_out = out_dir / "previs_normal.mp4"
        if d_pngs and _encode_png_frames_to_mp4(d_pngs, d_out, 24):
            depth_file = d_out.name
        if n_pngs and _encode_png_frames_to_mp4(n_pngs, n_out, 24):
            normal_file = n_out.name

    return {
        "preset": preset,
        "camera_move": camera_move,
        "aspect_ratio": aspect_ratio,
        "width": width,
        "height": height,
        "frames": frames,
        "first_frame_file": first_frame_out.name,
        "video_file": video_out.name,
        "blend_file": blend_out.name if blend_out.exists() else "",
        "depth_video_file": depth_file,
        "normal_video_file": normal_file,
    }
