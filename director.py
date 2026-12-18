"""Frame-accurate planning and finishing shared by draft and production."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import threading

import math
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel, Field
import pipeline
import storyboard
import song_edit

FPS = pipeline.FPS


class Marker(BaseModel):
    time: float = Field(ge=0, allow_inf_nan=False)
    image: int = Field(ge=0)


class Options(BaseModel):
    mode: Literal["auto", "anchors", "loop", "sequence", "cuts"] = "auto"
    first: int = Field(0, ge=0)
    last: int | None = Field(None, ge=0)
    markers: list[Marker] = Field(default_factory=list, max_length=100)
    pin: bool = False
    fade: bool = True
    beat: bool = False
    camera: Literal["auto", "music", "still", "push", "orbit", "pull"] = "auto"
    adaptive: bool = False
    nvenc: bool = False
    warm: bool = True
    refine: Literal["batch", "serial", "skip"] = "batch"
    start: float = Field(0, ge=0, allow_inf_nan=False)
    stop: float | None = Field(None, gt=0, allow_inf_nan=False)
    test: bool = False
    sync_vocals: bool = False
    speech: Literal["", "dialogue", "narration"] = ""
    speech_language: str = Field("English", pattern=r"^[A-Za-z]{2,16}$")
    sampling: Literal["clean", "ref2v_4step", "pi_h3_4step"] = "clean"
    steppe: bool = False
    nsfw_mode: bool = False
    transition: Literal["cut","dissolve","black","white"] = "cut"
    transition_frames: int = Field(8,ge=2,le=24)
    board: list[storyboard.Shot] = Field(default_factory=list,max_length=500)
    reference_roles: list[str] = Field(default_factory=list, max_length=4)
    identity_notes: str = Field("", max_length=300)


def window(opts, duration):
    total = max(1, round(duration * FPS))
    start = round(opts.start * FPS)
    stop = round(opts.stop * FPS) if opts.stop is not None else total
    if opts.test:
        stop = min(total, start + 5 * FPS)
    if stop > total + 1 or min(total, stop) - start < 2:
        raise ValueError("Choose a range inside the track with at least two frames.")
    return start, min(stop, total)


def cut_audio(song, dest, start, stop):
    subprocess.run([pipeline.FFMPEG_BIN, "-nostdin", "-v", "error", "-y", "-ss", str(start/FPS),
                    "-i", str(song), "-t", str((stop-start)/FPS), "-vn", "-ar", "48000",
                    "-ac", "2", "-c:a", "pcm_s16le", str(dest)], check=True)


def _markers(options, total, count):
    if options.mode == "auto":
        return {}
    if not count:
        raise ValueError("Add a scene image for keyframe direction.")
    if options.mode == "sequence":
        if count < 2:
            raise ValueError("Add two or more scenes to connect them.")
        points = [(round(total*i/(count-1)), i) for i in range(count)]
    else:
        points = [(0, options.first)]
        points.extend((round(m.time*FPS), m.image) for m in options.markers)
        last = options.first if options.mode == "loop" else options.last
        if last is not None:
            points.append((total, last))
    if any(i >= count or t > total for t, i in points):
        raise ValueError("Choose existing images and place markers inside the song.")
    keys = dict(points)
    times = sorted(set(keys) | {total})
    if len(keys) != len(points) or any(b-a < 2 for a,b in zip(times,times[1:])):
        raise ValueError("Place the markers at least two frames apart.")
    return keys


def _onsets(audio):
    # Local peaks of a positive energy difference, on a 24 Hz grid.
    envelope = np.asarray(audio.get("onsets", []))
    if not len(envelope):
        return []
    threshold = max(0.015, np.percentile(envelope, 78))
    return [i for i in range(2, len(envelope)-2)
            if envelope[i] >= threshold and envelope[i] >= max(envelope[i-2:i+3])]


def plan(audio, count, seconds, mode, chain, opts):
    total = round(audio["duration"] * FPS)
    start, stop = window(opts, audio["duration"])
    anchors = _markers(opts, total, count)
    beats = _onsets(audio) if opts.beat else []
    overlap = 5 if chain >= 5 else 1
    board = {entry.at:entry for entry in opts.board}
    if len(board)!=len(opts.board):
        raise ValueError("Duplicate storyboard shot times.")
    nominal = pipeline.snap_h3_frames(max(4, min(5 if opts.sync_vocals else 12.25, seconds)))
    # Keep intentional boundaries fixed. Account for overlap before choosing each cut.
    boundaries = sorted(set(anchors) | {0, total})
    spans = []
    for lo, hi in zip(boundaries, boundaries[1:]):
        pos = lo
        while pos < hi:
            seam = overlap if pos != lo and (anchors or not count or mode != "every_clip") else 0
            capacity = pipeline.MAX_H3_FRAMES - seam
            target = nominal - seam
            rem = hi-pos
            if rem <= min(capacity, target+8):
                cut = hi
            else:
                cut = pos + target
                # Do not create a tiny standalone H3 job at the end of a shot.
                if rem-target < 3*FPS:
                    cut = pos + rem//2
                candidates = [round(d*FPS) for d in audio.get("drops", [])
                              if pos+5.5*FPS <= d*FPS <= pos+capacity and
                              abs(d*FPS-cut) <= 2.9*FPS and hi-d*FPS >= 3*FPS]
                if candidates and not opts.sync_vocals:
                    cut = min(candidates, key=lambda d:abs(d-cut))
                if beats:
                    close = [t for t in beats if abs(cut-t)<=7 and t<=pos+capacity and hi-t>=2*FPS]
                    if close:
                        cut = min(close, key=lambda t:abs(t-cut))
            spans.append((pos, cut, lo))
            pos = cut
    rms = audio.get("rms_1s") or [0.5]
    shots = []
    previous = None
    last_reset = 0
    scene_source = 0
    for i,(lo,hi,anchor) in enumerate(spans):
        if anchors:
            image = anchors[anchor]
            reset = lo == anchor
        elif not count or mode=="chain_only":
            image, reset = 0, i==0
        elif mode=="every_clip":
            image, reset = i%count, True
        else:
            image = min(count-1, i*count//len(spans))
            reset = image!=previous or (i-last_reset >= (2 if count==1 else 3) and
                                         any(abs(d*FPS-lo)<FPS for d in audio.get("drops", [])))
        previous = image
        if reset:
            last_reset = i
        entry = board.pop(lo,None)
        # A continued shot inherits the most recent explicit scene, even when rendering a range.
        if reset:
            scene_source = image
        if entry and entry.scene is not None:
            if entry.scene >= count:
                raise ValueError("Select an existing scene in the storyboard.")
            if opts.pin and lo in anchors and entry.scene != image:
                raise ValueError("A shot conflicts with a pinned frame. Use the planned image.")
            scene_source = entry.scene
        image = scene_source
        if hi <= start or lo >= stop:
            continue
        a,b = max(start,lo), min(stop,hi)
        reset = reset or not shots
        chain_n = 0 if reset else min(overlap, shots[-1]["visible_frames"])
        if 1 < chain_n < 5:
            chain_n = 1
        visible = b-a
        generated = pipeline.snap_h3_frames((visible+chain_n)/FPS)
        assert generated >= visible+chain_n
        energy = rms[a//FPS:max(a//FPS+1, math.ceil(b/FPS))]
        shot = dict(idx=len(shots)+1, start_frame=a-start, visible_frames=visible,
                    frames=generated, overlap=chain_n, start_sec=round((a-start)/FPS,6),
                    end_sec=round((b-start)/FPS,6), dur_sec=round(visible/FPS,6),
                    start_source=("image" if count else "ref_only") if reset else "prev_lastframe",
                    image_index=image, energy=round(float(np.mean(energy)),3) if energy else .5,
                    end_image=None if opts.mode=="cuts" else anchors.get(b), pin_start=opts.pin and a in anchors,
                    pin_end=opts.mode!="cuts" and opts.pin and b in anchors, lyrics="", story_beat="", prompt="",
                    camera=opts.camera, source_start=a/FPS, source_index=i, source_count=len(spans))
        storyboard.apply(shot,entry,count)
        if opts.nsfw_mode:
            shot["nsfw_mode"] = True
            if shot.get("board_action"):
                shot["board_locked"] = True
        if opts.speech:
            shot.update(speech=opts.speech, speech_language=opts.speech_language)
        shots.append(shot)
    if board:
        raise ValueError("The timeline changed. Review the storyboard and remap its shots.")
    song_edit.set_transitions(shots, opts.transition, opts.transition_frames)
    if not shots:
        raise ValueError("No frames in the selected range.")
    return shots


def camera_text(shot):
    move = shot.get("camera", "auto")
    if move=="music":
        move = ("pull" if shot.get("end_image") is not None else
                "orbit" if shot["energy"]>.72 else "push" if shot["energy"]>.35 else "still")
    return {"orbit":"A smooth controlled arc around the subject, keeping the face framed.",
            "push":"A slow, continuous dolly toward the subject.",
            "pull":"An unhurried dolly out to reveal the surroundings.",
            "still":"Locked tripod framing, with motion inside the frame."}.get(move,"")


def visible(shot):
    return shot.get("visible_frames", shot["frames"] - int(shot.get("chain_frames_used") or 1)
                    if shot["start_source"]=="prev_lastframe" else shot["frames"])


def video_filters(fps, duration, fade, timeline=()):
    n = max(1, round(fps*duration))
    filters = f"fps={fps},tpad=stop_mode=clone:stop={n},trim=end_frame={n},setpts=PTS-STARTPTS"
    transitions=song_edit.transition_filter(timeline,fps)
    if transitions:
        filters+=f",format=yuv420p,{transitions},tpad=stop_mode=clone:stop=1,trim=end_frame={n},setpts=PTS-STARTPTS"
    if fade:
        filters += f",fade=t=out:st={max(0,duration-1):.6f}:d={min(1,duration):.6f}"
    return filters


@lru_cache(maxsize=1)
def nvenc_available():
    try:
        return subprocess.run([pipeline.FFMPEG_BIN,"-v","error","-f","lavfi","-i","color=s=320x240",
                               "-frames:v","1","-c:v","h264_nvenc","-f","null","-"],
                              capture_output=True,timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def encode(cmd, hardware, log):
    if hardware and nvenc_available():
        hw = cmd.copy()
        hw[hw.index("libx264")] = "h264_nvenc"
        hw[hw.index("-preset")+1] = "p5"
        hw[hw.index("-crf")] = "-cq"
        if not subprocess.run(hw, stdin=subprocess.DEVNULL, capture_output=True).returncode:
            return
        log("NVENC failed. Retrying with libx264.")
    elif hardware:
        log("NVENC unavailable on the studio computer. Using libx264.")
    result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[-1200:]
        if not detail and result.returncode == 255:
            detail = "FFmpeg stopped before completion. Keep the Studio server open and resume."
        raise RuntimeError(f"FFmpeg failed writing {Path(cmd[-1]).name} (exit {result.returncode}): "
                           f"{detail or 'No diagnostic output.'}")


def pin_frames(source, timeline, paths, hardware, log):
    """Apply source stills after any interpolation, upscale and Blender finish."""
    pins = {}
    for shot in timeline:
        if shot.get("pin_start"):
            pins[shot["start_frame"]] = shot["image_index"]
        if shot.get("pin_end"):
            pins[shot["start_frame"]+visible(shot)-1] = shot["end_image"]
    if not pins:
        return source
    stream = next(s for s in pipeline.ffprobe_info(source)["streams"] if s["codec_type"]=="video")
    width,height = stream["width"],stream["height"]
    num,den = map(int,stream["avg_frame_rate"].split("/"))
    ratio = num/den/FPS
    n = int(stream.get("nb_frames") or round(float(stream["duration"])*num/den))
    out = source.parent / "final_directed.mp4"
    with tempfile.TemporaryDirectory(dir=source.parent) as folder:
        cmd = [pipeline.FFMPEG_BIN,"-v","error","-y","-i",str(source)]
        graph = []
        previous = "0:v"
        for j,idx in enumerate(sorted(set(pins.values())),1):
            target = Path(folder)/f"{j}.png"
            with Image.open(paths[idx]) as im:
                ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"),(width,height),
                             method=Image.Resampling.LANCZOS).save(target)
            cmd += ["-i",str(target)]
            times = [t for t,k in pins.items() if k==idx]
            expr = "+".join(f"between(n,{min(n-1,round(t*ratio))},{min(n-1,round((t+1)*ratio)-1)})"
                            for t in times)
            graph.append(f"[{previous}][{j}:v]overlay=enable='{expr}'[v{j}]")
            previous = f"v{j}"
        script = Path(folder)/"pins.txt"
        script.write_text(";".join(graph),encoding="ascii")
        cmd += ["-filter_complex_script",str(script),"-map",f"[{previous}]","-map","0:a?",
                "-c:a","copy","-c:v","libx264","-preset","fast","-crf","15","-pix_fmt","yuv420p",
                "-movflags","+faststart",str(out)]
        encode(cmd,hardware,log)
    return out


def normalize_clip(shot, clip, last, reference_size, hardware, log):
    """Remove H3 grid padding before extracting momentum or stitching shots."""
    stream = next(s for s in pipeline.ffprobe_info(clip)["streams"] if s["codec_type"]=="video")
    size = (stream["width"], stream["height"])
    target = reference_size or size
    if "visible_frames" not in shot:
        return target
    expected = visible(shot) + shot["overlap"]
    actual = int(stream.get("nb_frames") or round(float(stream["duration"])*FPS))
    if abs(expected-actual)>18:
        raise RuntimeError(f"Clip {shot['idx']} returned {actual} frames, expected {shot['frames']}.")
    if expected != actual or size != target:
        tmp = clip.with_suffix(".normalized.mp4")
        vf = (f"fps=24,tpad=stop_mode=clone:stop={expected},trim=end_frame={expected},"
              f"scale={target[0]}:{target[1]}:flags=lanczos,setsar=1")
        encode([pipeline.FFMPEG_BIN,"-y","-v","error","-i",str(clip),"-vf",vf,"-an","-c:v",
                "libx264","-preset","fast","-crf","15","-pix_fmt","yuv420p",str(tmp)],hardware,log)
        tmp.replace(clip)
        subprocess.run([pipeline.FFMPEG_BIN,"-y","-v","error","-ss",str((expected-1)/FPS),
                        "-i",str(clip),"-frames:v","1",str(last)],check=True)
    return target


def selected_text(text, timeline):
    """Preserve full-song line assignments when generating a range."""
    lines=[s.strip() for s in text.splitlines() if s.strip()]
    if len(lines)<2 or len(timeline)==timeline[0]["source_count"]:
        return text
    return "\n".join(lines[c["source_index"]*len(lines)//c["source_count"]] for c in timeline)


def batch_prompts(timeline, descriptions, characters, settings, log, cancel):
    """Request only the changing cinematic paragraph. Keep all tags and lyrics locally."""
    import json
    import urllib.request
    for first in range(0, len(timeline), 5):
        if cancel.is_set():
            return
        items = timeline[first:first+5]
        if all(c.get("board_locked") or c.get("cutaway") for c in items):
            continue
        data = [{"clip":c["idx"], "action":c.get("story_beat",""), "energy":c["energy"],
                 "scene":descriptions[c["image_index"]][:500] if c["image_index"]<len(descriptions) else "",
                 "camera":camera_text(c),"singing":bool(c["lyrics"]),"target":c.get("end_image") is not None}
                for c in items]
        payload = dict(model=settings["llm_model"],temperature=.25,max_tokens=240*len(items)+300,
                       messages=[{"role":"system","content":
                          "Plan a coherent music video. Return a JSON array of exactly one short visual action "
                          "and camera direction string per clip, in order. Preserve subject identity and setting. "
                          "Keep lips visible for singing. Do not write dialogue, lyrics, tags or markdown."
                          + (pipeline.ADULT_WRITER if any(c.get("nsfw_mode") for c in items) else "")},
                        {"role":"user","content":json.dumps(dict(style=settings.get("vibe_prompt",""),
                         cast=characters[:900],shots=data))}])
        try:
            url = pipeline._normalize_openai_base(settings["llm_base_url"])+"/chat/completions"
            req = pipeline._llm_request(url, data=json.dumps(payload).encode())
            with urllib.request.urlopen(req,timeout=60) as response:
                raw=pipeline._strip_reasoning_tags(json.load(response)["choices"][0]["message"]["content"])
            lines=json.loads(raw[raw.index("["):raw.rindex("]")+1])
            if not isinstance(lines,list) or len(lines)!=len(items) or not all(
                    isinstance(s,str) and s.strip() and "<" not in s and len(s)<1500 for s in lines):
                raise ValueError("Unexpected number or format of directions")
            for item, line in zip(items,lines):
                if item.get("board_locked") or item.get("cutaway"):
                    continue
                item["prompt"]=item["prompt"].replace("detailed_description: ",
                                                       "detailed_description: "+" ".join(line.split())+" ",1)
            log(f"Refined shots {first+1}–{first+len(items)} together.")
        except Exception as exc:
            log(f"Batch refinement unavailable ({exc}). Retaining compiled prompts.")
            return


# Keep the last 64 successful analyses in this process, keyed by content and backend.
_cache = OrderedDict()
_cache_lock = threading.Lock()


def audio_analysis(path):
    # Changing a keyframe or the clip length shouldn't re-run FFmpeg.
    with path.open("rb") as stream:
        key = ("audio",hashlib.file_digest(stream,"sha256").digest())
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    info=pipeline.analyze_audio(path,detailed=True)
    with _cache_lock:
        _cache[key]=info
        while len(_cache)>64:
            _cache.popitem(last=False)
    return info


def cached(fn, path, options, **kwargs):
    cancel = kwargs.get("cancel_event")
    if cancel and cancel.is_set():
        raise InterruptedError("Cancelled by user")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream,"sha256").digest()
    key = (fn.__name__, digest, *(kwargs.get(k) for k in
           ("comfy_url","prompt_ai_mode","llm_base_url","llm_model","preserve_nsfw")))
    if options.warm:
        with _cache_lock:
            if key in _cache:
                kwargs["log_fn"](f"Reused analysis of {path.name}.")
                _cache.move_to_end(key)
                return copy.deepcopy(_cache[key])
    result = fn(**kwargs)
    if result and options.warm:
        with _cache_lock:
            _cache[key] = copy.deepcopy(result)
            if len(_cache)>64:
                _cache.popitem(last=False)
    return result


class Lookahead:
    """Use one local text request at a time while ComfyUI renders earlier clips."""
    def __init__(self, timeline, descriptions, characters, settings, log, cancel):
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.futures={}
        self.cancel=cancel
        for offset in range(0,len(timeline),5):
            group=timeline[offset:offset+5]
            self.futures[group[0]["idx"]]=self.pool.submit(
                batch_prompts,group,descriptions,characters,settings,log,cancel)

    def wait(self,shot):
        task=self.futures.get(shot["idx"])
        if task:
            task.result()
        if self.cancel.is_set():
            raise InterruptedError("Cancelled by user")

    def close(self):
        self.pool.shutdown(wait=True,cancel_futures=True)
