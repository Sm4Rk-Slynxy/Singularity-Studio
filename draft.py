"""CPU-only storyboard previews. No queue entries or persistent uploads."""
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Literal

from fastapi import File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageOps
from starlette.background import BackgroundTask

import pipeline
import director
import song_edit


def preview(audio: UploadFile = File(...), scenes: int = Form(0, ge=0),
            clip_seconds: float = Form(12, ge=4, le=12.25),
            image_mode: Literal["sections", "chain_only", "every_clip"] = Form("sections"),
            images: list[UploadFile] = File(default=[]),
            chain_frames: int = Form(5),
            direction: str = Form("{}"), lyrics_notes: str = Form(""),
            aspect_ratio: str = Form("auto")):
    """Send only audio for a timeline, or include the source stills for an MP4."""
    folder = Path(tempfile.mkdtemp(prefix="mvs-draft-"))
    streaming = False
    try:
        song = folder / "song"
        with song.open("wb") as dest:
            shutil.copyfileobj(audio.file, dest)
        try:
            analysis = director.audio_analysis(song)
        except (subprocess.CalledProcessError, ValueError, OverflowError) as exc:
            raise HTTPException(400, "Cannot decode this track. Try a WAV or MP3 file.") from exc
        if analysis["duration"] <= .05:
            raise HTTPException(400, "The track is too short to preview.")
        try:
            opts=director.Options.model_validate_json(direction)
            timeline=director.plan(analysis,scenes,clip_seconds,image_mode,chain_frames,opts)
            timed=song_edit.timed_text(lyrics_notes,analysis["duration"],opts.sync_vocals)
            if timed:
                song_edit.assign_cues(timeline,timed,round(opts.start*24)/24)
            elif lyrics_notes.strip():
                pipeline.assign_lyrics_to_timeline(timeline,manual_lyrics_notes=lyrics_notes)
        except ValueError as e:
            raise HTTPException(400,str(e)) from e
        if not images:
            return dict(duration=analysis["duration"], peaks=analysis["peaks"],
                        drops=analysis["drops"], clips=[
                            dict(start=c["start_sec"], end=c["end_sec"], image=c["image_index"], pinned=c["pin_start"],
                                 target=c["end_image"], frames=c["visible_frames"],
                                 energy=c["energy"], lyrics=c["lyrics"], transition=c["transition"],
                                 transition_frames=c["transition_frames"],
                                 chained=c["start_source"]=="prev_lastframe") for c in timeline])
        begin,end=director.window(opts,analysis["duration"])
        if begin or end != round(analysis["duration"]*24):
            director.cut_audio(song,folder/"range.wav",begin,end)
            (folder/"range.wav").replace(song)
        if len(images) != (scenes or 1):
            raise HTTPException(400, "Scene count changed. Please export again.")
        try:
            first = opts.first if opts.mode in {"anchors","loop","cuts"} else 0
            size = output_size(images[first], aspect_ratio, scenes)
            used={c["image_index"] for c in timeline}
            used.update(c["end_image"] for c in timeline if c["end_image"] is not None)
            for i in used:
                with Image.open(images[i].file) as source:
                    frame = ImageOps.fit(ImageOps.exif_transpose(source).convert("RGB"), size,
                                         method=Image.Resampling.LANCZOS)
                    frame.save(folder / f"{i}.png")
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise HTTPException(400, "Cannot read a scene. Try a JPEG or PNG file.") from exc
        output = render(folder,timeline,(end-begin)/24)
        response = FileResponse(output, media_type="video/mp4", filename="storyboard.mp4",
                                background=BackgroundTask(shutil.rmtree, folder, ignore_errors=True))
        streaming = True
        return response
    finally:
        if not streaming:
            shutil.rmtree(folder, ignore_errors=True)


def output_size(first, aspect, scenes):
    ratios = dict(pipeline.ASPECT_RATIO_MAP)
    if aspect == "auto" and scenes:
        with Image.open(first.file) as source:
            w, h = ImageOps.exif_transpose(source).size
        aspect = min(ratios, key=lambda key: abs(ratios[key] - w / h))
    ratio = ratios.get(aspect, 1)
    return (1280, round(640 / ratio) * 2) if ratio >= 1 else (round(640 * ratio) * 2, 1280)


def render(folder, timeline, duration):
    # Keep input timestamps on the same frame grid as the generation pipeline.
    lines = ["ffconcat version 1.0"]
    def add(index, frames):
        if frames:
            lines.extend([f"file {index}.png", f"option framerate {pipeline.FPS}",
                          f"duration {frames/pipeline.FPS:.8f}"])

    for clip in timeline:
        frames=clip["visible_frames"]
        # Hold the destination long enough to judge the intended landing in the draft.
        hold=min(12,frames//2) if clip["end_image"] is not None else 0
        add(clip["image_index"], frames-hold)
        add(clip["end_image"], hold)
    lines.extend(lines[-3:-1])
    (folder / "shots.txt").write_text("\n".join(lines) + "\n", encoding="ascii")
    out = folder / "draft.mp4"
    # shots.txt contains only relative, internally generated numeric filenames.
    cmd = [pipeline.FFMPEG_BIN, "-v", "error", "-nostdin", "-f", "concat", "-safe", "0",
           "-i", "shots.txt", "-i", "song", "-map", "0:v:0", "-map", "1:a:0",
           "-vf", director.video_filters(pipeline.FPS,duration,False,timeline),
           "-t", str(duration), "-c:v", "libx264", "-threads", "4", "-preset", "veryfast",
           "-tune", "stillimage", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", out.name]
    result = subprocess.run(cmd, cwd=folder, capture_output=True)
    if result.returncode:
        raise HTTPException(500, "FFmpeg could not encode the storyboard.")
    return out
