"""Local scene detection, musical phrasing and frame-clock transitions."""
from __future__ import annotations

import base64
import bisect
import wave
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from fastapi import File, Form, HTTPException, UploadFile
import numpy as np

import pipeline

FPS = pipeline.FPS
LIMIT = 60


def detect(path, threshold, spacing):
    """Score color changes on a 24 Hz proxy. Reject short flashes and rapid repeats."""
    cmd = [pipeline.FFMPEG_BIN, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
           "-i", str(path), "-map", "0:v:0", "-an", "-vf", "fps=24,scale=80:48:flags=area",
           "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    points = []
    n = 0
    prev = older = None
    last_delta = 0.
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                raw = proc.stdout.read(80*48*3)
                if not raw:
                    break
                frame = np.frombuffer(raw, np.uint8).astype(np.int16)
                if prev is not None:
                    delta = float(np.abs(frame-prev).mean())/255
                    if older is not None and last_delta >= threshold and n-1 >= spacing:
                        settled = float(np.abs(frame-older).mean())/255
                        strength = min(last_delta, settled) - delta*.5
                        if strength >= threshold*.8:
                            if not points or n-1-points[-1][0] >= spacing:
                                points.append((n-1,strength))
                            elif strength > points[-1][1]:
                                points[-1] = (n-1,strength)
                    last_delta = delta
                older, prev = prev, frame
                n += 1
        except BaseException:
            proc.kill()
            raise
        if proc.wait() or n < 2:
            raise ValueError("No usable frames found. Choose a readable video.")
    strong = sorted((p for p in points if n-p[0]>=spacing),key=lambda p:-p[1])
    return [0]+sorted(p[0] for p in strong[:LIMIT-1]), n, len(strong)>=LIMIT


def analyze_scenes(video: UploadFile = File(...), sensitivity: int = Form(50,ge=1,le=100),
                   gap: float = Form(1.5,ge=.5,le=10)):
    """Two streaming passes. Return only representative stills, never a persistent upload."""
    with tempfile.TemporaryDirectory(prefix="mvs-scenes-") as tmp:
        folder = Path(tmp)
        source = folder/"source"
        with source.open("wb") as f:
            shutil.copyfileobj(video.file, f)
        try:
            cuts, frames, limited = detect(source, .32-.0028*sensitivity, round(FPS*gap))
            picks = [a+min(8,(b-a)//3) for a,b in zip(cuts,cuts[1:]+[frames])]
            expr = "+".join(f"eq(n,{i})" for i in picks)
            subprocess.run([pipeline.FFMPEG_BIN,"-v","error","-nostdin","-protocol_whitelist","file,pipe",
                "-i",str(source),"-map","0:v:0","-an","-vf",
                f"fps=24,select='{expr}',scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease,setsar=1",
                "-fps_mode","passthrough","-q:v","3","-frames:v",str(len(cuts)),str(folder/"%03d.jpg")],
                check=True,stderr=subprocess.DEVNULL)
            result = [dict(frame=cut, sample=picks[i],
                           jpeg=base64.b64encode((folder/f"{i+1:03d}.jpg").read_bytes()).decode("ascii"))
                      for i,cut in enumerate(cuts)]
            return dict(scenes=result, frames=frames, fps=FPS, limited=limited)
        except (ValueError,FileNotFoundError,subprocess.CalledProcessError) as exc:
            raise HTTPException(400,"Could not analyze this video. Try an MP4 or MOV with a video track.") from exc


def timed_text(text, duration, segmented=False):
    """SRT and timestamped LRC use absolute song time, even for partial renders."""
    text = text.lstrip("\ufeff")
    if "-->" in text:
        cues = pipeline.parse_srt_segments(text)
        if not cues:
            raise ValueError("Check the subtitle timecodes. Use SRT or [mm:ss.xx] lyrics.")
        return [c for c in cues if c["end"]>c["start"]]
    stamps = re.compile(r"\[(\d{1,3}):(\d{2}(?:[.:]\d{1,3})?)\]")
    if not stamps.search(text):
        if segmented and text.strip():
            # Untimed transcription is an estimate. Never repeat a line across several shots.
            return [dict(start=0, end=duration, text=text)]
        return []
    lines=[]
    for line in text.splitlines():
        if line.strip() and not stamps.search(line) and not re.fullmatch(r"\s*\[[^]]+\]\s*",line):
            raise ValueError("Finish timing all lyric lines or remove the timestamps.")
        for m,sec in stamps.findall(line):
            lines.append((int(m)*60+float(sec.replace(":",".")), stamps.sub("",line).strip()))
    lines.sort(key=lambda x:x[0])
    if not any(line and t < duration for t,line in lines):
        raise ValueError("No timed lyrics inside this track. Check the timestamps.")
    return [dict(start=t,end=min(lines[i+1][0] if i+1<len(lines) else duration,t+8),text=line)
            for i,(t,line) in enumerate(lines) if line and t<duration]


def assign_cues(shots, cues, offset=0):
    """Approximate each word's midpoint. A word belongs to exactly one visible interval."""
    starts=[round(c["start_sec"]*FPS) for c in shots]
    for shot in shots:
        shot["lyrics"] = ""
        shot["vocal_cues"] = []
    for cue in sorted(cues,key=lambda c:c["start"]):
        words=cue["text"].split()
        start=cue["start"]-offset
        span=cue["end"]-cue["start"]
        if not words or span<=0:
            continue
        parts={}
        for i,word in enumerate(words):
            center=(start+span*(i+.5)/len(words))*FPS
            j=bisect.bisect_right(starts,center)-1
            if j>=0 and center<starts[j]+round(shots[j]["dur_sec"]*FPS):
                parts.setdefault(j,[]).append(word)
        for j,part in parts.items():
            shot=shots[j]
            relative=start-shot["start_sec"]
            shot["vocal_cues"].append(dict(start=round(max(0,relative),3),
                end=round(min(shot["dur_sec"],relative+span),3),text=" ".join(part)))
            shot["lyrics"]=" ".join(c["text"] for c in shot["vocal_cues"])


def set_transitions(shots, mode, frames):
    for i,shot in enumerate(shots):
        shot["transition"]="cut"
        shot["transition_frames"]=0
        if not i or mode=="cut" or shot["start_source"]=="prev_lastframe":
            continue
        prev=shots[i-1]
        if prev.get("pin_end") or shot.get("pin_start") or prev.get("end_image")==shot["image_index"]:
            continue
        half=min(frames//2, (prev["visible_frames"]-1)//2, (shot["visible_frames"]-1)//2)
        if half>=1:
            shot.update(transition=mode,transition_frames=half*2)


def transition_filter(shots, fps):
    """Render effects on the fixed master clock. Never advance the incoming shot."""
    result, dissolves = [], []
    for c in shots:
        kind = c.get("transition","cut")
        half = round(c.get("transition_frames",0)*fps/(2*FPS))
        if kind=="cut" or not half:
            continue
        n=round(c["start_frame"]*fps/FPS)
        if kind=="dissolve":
            dissolves.append(f"between(n,{n-half},{n+half-1})")
        elif kind in ("black","white"):
            result.extend([f"fade=t=out:s={n-half}:n={half}:color={kind}:enable='between(n,{n-half},{n-1})'",
                           f"fade=t=in:s={n}:n={half}:color={kind}:enable='between(n,{n},{n+half-1})'"])
    if dissolves:
        # Interpolate the two bookend frames only inside each short dissolve.
        result += ["select='not("+"+".join(dissolves)+")'",
                   f"framerate=fps={fps}:interp_start=0:interp_end=255:flags=0",
                   f"fps={fps}"]
    return ",".join(result)

def slice_guide(source, shots, folder):
    """Decode once and seek by samples. 48 kHz yields exactly 2,000 samples per frame."""
    folder.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        pcm=Path(tmp)/"guide.wav"
        subprocess.run([pipeline.FFMPEG_BIN,"-nostdin","-v","error","-i",str(source),
                        "-vn","-ar","48000","-ac","2","-c:a","pcm_s16le",str(pcm)],check=True)
        with wave.open(str(pcm),"rb") as inp:
            for shot in shots:
                start=max(0,shot["start_frame"]-shot.get("overlap",0))*2000
                length=shot["frames"]*2000
                if start>=inp.getnframes():
                    raise ValueError("Audio guide ends before the last shot.")
                inp.setpos(start)
                data=inp.readframes(length)
                dest=folder/f"clip_{shot['idx']:02d}.wav"
                with wave.open(str(dest),"wb") as output:
                    output.setparams((2,2,48000,0,"NONE","not compressed"))
                    output.writeframes(data.ljust(length*4,bytes(1)))
