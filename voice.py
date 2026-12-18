"""Local voice generation. Samples and model inputs live only for this request."""
import json
import os
from pathlib import Path
from studio_paths import DATA
import subprocess
import sys
import tempfile
import threading
import wave

import numpy as np
from fastapi import File, Form, HTTPException, UploadFile, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

import pipeline
import separation_worker
from voice_worker import SCRIPT_LIMIT, MOODS, SOUNDS, plan, role_voices

ROOT = Path(__file__).resolve().parent
MODELS = DATA/"voice_data"/"models"
SPEAKERS = ["Ryan", "Aiden", "Serena", "Vivian", "Dylan", "Eric", "Uncle_Fu", "Ono_Anna", "Sohee"]
LANGUAGES = ["English", "Auto", "Chinese", "Japanese", "Korean", "French", "German",
             "Spanish", "Italian", "Portuguese", "Russian"]
_busy = threading.Lock()
_progress_file = None


def interpreter():
    custom = os.getenv("MVS_QWEN_PYTHON")
    if custom:
        return Path(custom) if Path(custom).is_file() else None
    for path in (ROOT/".voice-env"/"Scripts"/"python.exe", ROOT/".voice-env"/"bin"/"python",
                 Path(sys.executable)):
        if path.is_file() and (path.parent.parent/"Lib/site-packages/qwen_tts").is_dir() or (path.is_file() and any(path.parent.parent.glob("lib/python*/site-packages/qwen_tts"))):
            return path
    return None


def ready(kind):
    folder = MODELS/("Lure-TTS-0.6B" if kind=="roleplay" else "Qwen3-TTS-12Hz-0.6B-"+kind)
    return all((folder/f).is_file() for f in ("config.json", "model.safetensors",
               "speech_tokenizer/model.safetensors", "tokenizer_config.json", "vocab.json"))


def status():
    progress = None
    path = _progress_file
    if path:
        try:
            progress = json.loads(path.read_text())
        except (OSError, ValueError):
            pass  # Worker is loading or updating its progress.
    return dict(runtime=bool(interpreter()), presets=ready("CustomVoice"), clone=ready("Base"),
                busy=_busy.locked(), speakers=SPEAKERS, languages=LANGUAGES,
                separator=separation_worker.MODEL.is_file(),
                roleplay=ready("roleplay"), cast=role_voices(), moods=list(MOODS), sounds=SOUNDS,
                script_limit=SCRIPT_LIMIT, progress=progress)


def prepare_reference(upload, folder, role=False):
    source = folder/"input"
    data = upload.file.read(32*1024*1024+1)
    if len(data) > 32*1024*1024:
        raise HTTPException(413, "Choose a recording under 32 MB.")
    source.write_bytes(data)
    dest = folder/"reference.wav"
    result = subprocess.run([pipeline.FFMPEG_BIN, "-nostdin", "-v", "error", "-protocol_whitelist",
                             "file,pipe", "-format_whitelist", "wav,mp3,flac,ogg,mov,matroska,webm,aac",
                             "-i", str(source), "-vn", "-ac", "1", "-ar", "24000", "-t", "31",
                             "-c:a", "pcm_s16le", str(dest)], capture_output=True, timeout=30)
    if result.returncode:
        raise HTTPException(400, "Could not read your reference. Try WAV, MP3, FLAC, M4A or WebM.")
    with wave.open(str(dest)) as wav:
        seconds = wav.getnframes()/wav.getframerate()
        if role and not 3 <= seconds <= 12:
            raise HTTPException(400, "Use 3–12 seconds of clean speech for Roleplay.")
        if not 3 <= seconds <= 30:
            raise HTTPException(400, "Use 3–30 seconds of clear speech from one person.")
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(float)
        if np.sqrt(np.mean(samples**2)) < 32:
            raise HTTPException(400, "The reference is silent or too quiet. Try another recording.")


def decode_media(upload, folder, start, duration):
    path=folder/"media"
    with path.open("wb") as out:
        for block in iter(lambda:upload.file.read(1024*1024),b""):
            if out.tell()+len(block)>2*1024**3:
                raise HTTPException(413,"Choose a video or audio file up to 2 GiB.")
            out.write(block)
    result=subprocess.run([pipeline.FFMPEG_BIN,"-nostdin","-v","error",
        "-protocol_whitelist","file,pipe","-format_whitelist",
        "wav,mp3,flac,ogg,mov,matroska,webm,aac,avi,mpeg,mpegts,asf,flv",
        "-ss",str(start),"-i",str(path),"-map","0:a:0","-vn","-t",str(duration or 1801),
        "-ac","2","-ar","44100","-c:a","pcm_s16le",str(folder/"source.wav")],
        capture_output=True,timeout=300)
    if result.returncode:
        raise HTTPException(400,"Could not read an audio track. Choose a video with sound or an audio file.")
    with wave.open(str(folder/"source.wav")) as src:
        if src.getnframes()<src.getframerate()//2:
            raise HTTPException(400,"Choose a start time with at least half a second of audio remaining.")
        if src.getnframes()>1800*src.getframerate():
            raise HTTPException(400,"Choose a section of up to 30 minutes using the length field.")


def separate(media: UploadFile = File(...), device: str = Form("auto"),
             start: float = Form(0,ge=0,allow_inf_nan=False),
             duration: float = Form(0,ge=0,le=1800,allow_inf_nan=False)):
    global _progress_file
    if device not in ("auto","gpu","cpu"):
        raise HTTPException(400,"Select Auto, GPU or CPU.")
    exe=interpreter()
    if not exe or not separation_worker.MODEL.is_file():
        raise HTTPException(503,"The Studio audio runtime or Hybrid Demucs model is missing.")
    if not _busy.acquire(blocking=False):
        raise HTTPException(409,"Voice Studio is busy. Wait for the current task to finish.")
    tmp=None
    handed_off=False
    try:
        tmp=tempfile.TemporaryDirectory(prefix="mvs-separate-")
        folder=Path(tmp.name)
        decode_media(media,folder,start,duration)
        _progress_file=folder/"progress.json"
        for mode in (["auto","cpu"] if device=="auto" else [device]):
            result=subprocess.run([str(exe),"-u",str(ROOT/"separation_worker.py"),str(folder),mode],
                cwd=ROOT,capture_output=True,timeout=7200,env={**os.environ,"PYTHONUTF8":"1","PYTHONNOUSERSITE":"1"})
            if result.returncode==0:
                break
            err=result.stderr.decode("utf8",errors="replace").strip()
            if mode=="auto" and "out of memory" in err.lower():
                continue
            detail=err.splitlines()[-1][:250] if err else "Check your selected device."
            raise HTTPException(500,"Vocal separation failed. "+detail)
        paths=[folder/"voices.wav",folder/"background.wav"]
        length=paths[0].stat().st_size
        if length<=44 or paths[1].stat().st_size!=length:
            raise HTTPException(500,"The two audio tracks have different lengths.")

        # Concatenate two complete WAVs. The client slices the blob without copying it.
        def stream():
            for path in paths:
                with path.open("rb") as f:
                    yield from iter(lambda:f.read(1024*1024),b"")
        response=StreamingResponse(stream(),media_type="application/octet-stream",
            headers={"X-Voice-Device":(folder/"device.txt").read_text(),"X-Stem-Bytes":str(length),
                     "Content-Length":str(length*2),"Cache-Control":"no-store"},
            background=BackgroundTask(tmp.cleanup))
        handed_off=True
        return response
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504,"Audio processing timed out. Try a shorter section.") from exc
    finally:
        _progress_file=None
        _busy.release()
        if tmp and not handed_off:
            tmp.cleanup()


def generate(text: str = Form(...), language: str = Form("English"),
             speaker: str = Form("Ryan"), transcript: str = Form("", max_length=1500),
             engine: str = Form("qwen"), direction: str = Form("", max_length=300),
             device: str = Form("auto"), reference: UploadFile | None = File(None),
             permitted: bool = Form(False)):
    global _progress_file
    # Browsers submit textarea newlines as CRLF. Keep offsets aligned with the editor.
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > SCRIPT_LIMIT:
        raise HTTPException(422, f"Use up to {SCRIPT_LIMIT:,} characters per take.")
    if not text.strip() or language not in LANGUAGES or device not in ("auto","gpu","cpu"):
        raise HTTPException(400, "Check the script, language and device.")
    role = engine == "roleplay"
    if engine not in ("qwen","roleplay") or (role and language != "English"):
        raise HTTPException(400, "Choose a voice engine. Roleplay supports English only.")
    if reference and not permitted:
        raise HTTPException(400, "Confirm you have permission to use this voice.")
    if role and reference and not transcript.strip():
        raise HTTPException(400, "Roleplay needs the exact words in your reference recording.")
    if not reference and speaker not in SPEAKERS:
        raise HTTPException(400, "Select a Qwen speaker.")
    exe = interpreter()
    if not exe or not ready("roleplay" if role else "Base" if reference else "CustomVoice"):
        raise HTTPException(503, "The local Qwen runtime or selected voice model is missing.")
    task = dict(text=text.strip(), language=language, speaker=speaker, engine=engine,
                direction=direction.strip(), transcript=transcript.strip(), device=device)
    try:
        timeout = 900 * len(plan(task, bool(reference)))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not _busy.acquire(blocking=False):
        raise HTTPException(409, "Voice Studio is busy. Wait for the current task to finish.")
    try:
        with tempfile.TemporaryDirectory(prefix="mvs-voice-") as tmp:
            folder = Path(tmp)
            if reference:
                prepare_reference(reference, folder, role)
            _progress_file = folder/"progress.json"
            for attempt in range(2):
                result = subprocess.run([str(exe), "-u", str(ROOT/"voice_worker.py"), tmp],
                    cwd=ROOT, input=json.dumps(task).encode(), capture_output=True, timeout=timeout,
                    env={**os.environ, "PYTHONUTF8":"1", "PYTHONNOUSERSITE":"1"})
                if not result.returncode:
                    break
                err = result.stderr.decode("utf-8", errors="replace").strip()
                if attempt == 0 and device == "auto" and "out of memory" in err.lower():
                    task["device"] = "cpu"
                    _progress_file.write_text("null")
                    continue
                if device == "gpu" and "out of memory" in err.lower():
                    raise HTTPException(503, "GPU memory is full. Free some VRAM or choose Auto or CPU.")
                detail = err.splitlines()[-1][:300] if err else f"Worker exited with {result.returncode}."
                raise HTTPException(500, "Could not generate speech. "+detail)
            return Response((folder/"voice.wav").read_bytes(), media_type="audio/wav",
                            headers={"X-Voice-Device":(folder/"device.txt").read_text(),
                                     "X-Voice-Sections":(folder/"sections.json").read_text(),
                                     "Cache-Control":"no-store"})
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "Speech generation timed out. Try a shorter take.") from exc
    finally:
        _progress_file = None
        _busy.release()
