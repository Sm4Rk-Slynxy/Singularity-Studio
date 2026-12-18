"""Production H3 profile and checks on native-resolution frames."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess

import numpy as np
import h3_cinema as cinema

CLEAN = dict(steps=8, megapixels=0.44, vae_mode="standard_fp16",
             low_vram_mode="balanced", attention_accel="off", diffusion_cache="off",
             speed_preset="quality_8step", free_vram_before_vae=True,
             adaln_lora_fix=True, torch_compile=False)
VERSION = "clean-grid-v1"
REF2V_LORA = "minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors"


def profile(sampling):
    if sampling == cinema.PI:
        return {**CLEAN, "steps": 4, "speed_preset": cinema.PI, "adaln_lora_fix":False,
                "low_vram_mode":"off"}
    if sampling == "ref2v_4step":
        return {**CLEAN, "steps": 4, "speed_preset": "turbo_4step"}
    return CLEAN.copy()


def job_profile(job):
    return profile((job.get("director") or {}).get("sampling"))


def is_step_adapter(name):
    key = str(name).lower().replace("-", "").replace("_", "")
    return "4step" in key or "8step" in key



class GridArtifact(RuntimeError):
    pass


def check_graph(wf, vae_name, sampling='clean', steppe=False):
    """Fail closed if the template or an override changes the production graph."""
    steps = profile(sampling)["steps"]
    cinema.validate(wf, sampling, steppe)
    if sampling == "ref2v_4step":
        adapter = wf.get("241", {})
        inputs = adapter.get("inputs", {})
        # Require our exact adapter on the active model path, loaded once at unit strength.
        model = wf["16"]["inputs"]["model"]
        visited = set()
        while model and model[0] not in visited:
            visited.add(model[0])
            model = wf[model[0]]["inputs"].get("model")
        if ("241" not in visited or adapter.get("class_type") != "LoraLoaderModelOnly"
                or inputs.get("lora_name") != REF2V_LORA or inputs.get("strength_model") != 1.0
                or wf["126"]["inputs"]["value"] or wf["104"]["class_type"] != "MiniMaxH3ReferenceToVideo"
                or is_step_adapter(wf["6"]["inputs"]["unet_name"])):
            raise RuntimeError("Four steps require the Ref2V v0.1 adapter and a base H3 checkpoint.")
    vae = wf.get("11", {})
    if (vae.get("class_type") != "VAELoader"
            or vae.get("inputs", {}).get("vae_name") != vae_name
            or any(wf[k]["inputs"]["value"] != steps for k in ("124", "125"))
            or any(node["class_type"] in {"MiniMaxH3VAELoaderTiled", "SolAttentionPatch",
                    "EasyCache", "SpectrumApplyMiniMaxH3", "TorchCompileModel"}
                   for node in wf.values())):
        raise RuntimeError(f"Expected the standard H3 FP16 VAE and {steps} steps. Check the workflow.")
    for node in wf.values():
        inputs = node["inputs"]
        if node["class_type"] == "BFSMiniMaxH3ReferenceBinding":
            source = inputs.get("model")
            if (not isinstance(source, list) or len(source) != 2 or source[1] != 0
                    or wf.get(source[0], {}).get("class_type") != "BFSMiniMaxH3NativeTemporal"
                    or not wf.get("104", {}).get("inputs", {}).get("ref_videos.ref_video_0")
                    or any(n["class_type"] == "MiniMaxH3AddGuide" for n in wf.values())):
                raise RuntimeError("BFS reference binding requires TARA and an unanchored native motion video.")
        if node["class_type"] == "VAEDecode" and inputs.get("vae") != ["11", 0]:
            raise RuntimeError("Unexpected video decoder connection. Clean render stopped.")
        if sampling == "ref2v_4step" and node is wf["241"]:
            continue
        names = [inputs.get("lora_name", "")]
        names.extend(v.get("lora", "") for v in inputs.values() if isinstance(v, dict) and v.get("on"))
        for name in names:
            key = str(name).lower().replace("-", "").replace("_", "")
            if steps == 4 and is_step_adapter(name):
                raise RuntimeError("Remove extra step adapters from the four-step workflow.")
            if "turbo" in key and "4step" in key:
                raise RuntimeError("Remove the four-step Turbo LoRA before rendering in Clean.")


def grid_strength(gray):
    """Compare 16-pixel seams with other compression boundaries in both axes."""
    def strength(a):
        def jumps(offset):
            # A few sharp edges should not dominate a whole frame.
            d = np.subtract(a[:, offset::16], a[:, offset-1:-1:16], dtype=np.int16)
            return float(np.minimum(np.abs(d), 40).mean())
        baseline = (jumps(4) + jumps(8) + jumps(12)) / 3
        return (jumps(16) + 0.8) / (baseline + 0.8)
    return strength(gray), strength(gray.T)


def inspect_clip(path, ffmpeg, probe, cancel=None):
    """Stream luma, one frame at a time, before any resizing can hide the lattice."""
    stream = next((v for v in (probe or {}).get("streams", []) if v["codec_type"] == "video"), None)
    if not stream or min(stream["width"], stream["height"]) < 64:
        raise RuntimeError("Cannot verify the generated video dimensions.")
    w, h = stream["width"], stream["height"]
    count = streak = 0
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-i", str(path),
           "-map", "0:v:0", "-an", "-fps_mode", "passthrough", "-pix_fmt", "gray", "-f", "rawvideo", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
        try:
            while True:
                if cancel and cancel.is_set():
                    raise InterruptedError("Cancelled during grid check.")
                buf = proc.stdout.read(w*h)
                if not buf:
                    break
                if len(buf) != w*h:
                    raise RuntimeError("Incomplete frame during grid check.")
                count += 1
                x, y = grid_strength(np.frombuffer(buf, np.uint8).reshape(h, w))
                # Require persistent two-axis evidence unless one frame is severe.
                streak = streak + 1 if min(x,y) > 1.10 and x*y > 1.60 else 0
                if streak >= 3 or (min(x,y) > 1.4 and x*y > 2.45):
                    raise GridArtifact(f"Repeating 16 px grid at frame {count}")
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise
        if proc.wait() or not count or (stream.get("nb_frames") and count != int(stream["nb_frames"])):
            raise RuntimeError("Could not verify all video frames. Resume to render the clip again.")
    return count


def fingerprint(path: Path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def certify(path: Path, *related: Path):
    """Only files produced by the checked pipeline can enter the resume cache."""
    record = {"version": VERSION, "files": {p.name: fingerprint(p) for p in (path, *related)}}
    marker = path.with_suffix(".clean.json")
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(json.dumps(record), encoding="utf8")
    tmp.replace(marker)


def verified(path: Path, *related: Path):
    try:
        record = json.loads(path.with_suffix(".clean.json").read_text(encoding="utf8"))
        return record["version"] == VERSION and all(
            record["files"][p.name] == fingerprint(p) for p in (path, *related))
    except (OSError, KeyError, ValueError, TypeError):
        return False
