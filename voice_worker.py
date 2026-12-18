"""Run a single Qwen take in its own interpreter and release GPU memory on exit."""
import json
import os
from pathlib import Path
from studio_paths import DATA
import re
import sys
import wave

SCRIPT_LIMIT = 10_000
SECTION_LIMIT = 320
PRESET_DIR = DATA/"voice_data"/"roleplay"
ROLE_VOICES = ("Ryan", "Serena", "Aiden", "Vivian")
SOUNDS = ("gasp", "laugh", "sigh", "chuckle", "nervous laugh", "sharp inhale", "pause",
          "giggle", "wheezing laugh", "laughs while talking", "frustrated sigh", "relieved sigh",
          "exhale", "inhale", "happy gasp", "yawn", "voice breaking", "sob", "whimper", "sniff",
          "sniffle", "cough", "clears throat", "swallow", "gulp", "lip smack", "tsk", "snort",
          "grunt", "groan", "hum", "hmm", "ugh", "pfft", "scoff", "ow")
MOODS = {
    "panicked": "Panic rising. Quick breathless words, voice trembling with fear.",
    "whisper": "A close, quiet whisper, careful not to be overheard.",
    "relieved": "Tension melts into quiet relief. Let the pace slow down.",
    "angry": "Controlled anger. Tight jaw, clipped words, barely holding back.",
    "sad": "Quiet, heavy sadness, trying to hold back tears.",
    "happy": "Warm, genuinely pleased, a smile in the voice.",
    "surprised": "Suddenly surprised, pitch lifting then settling.",
    "fearful": "Frightened, hesitant and hushed. Listen between phrases.",
    "excited": "Quick, bright and eager, almost interrupting.",
    "tired": "Worn out, soft and slow, with little energy left.",
    "gentle": "Speak gently and reassuringly, with warmth.",
    "neutral": "",
}
_TAG = re.compile(r"\[([^\[\]\n]*)\]")


def role_voices():
    return [s for s in ROLE_VOICES if all((PRESET_DIR/(s+ext)).is_file() for ext in (".wav", ".txt"))]

_BREAKS = (
    re.compile(r"\n\s*\n"),
    re.compile(r"""(?:[.!?…]+(?=["'”’)\]]*(?:\s|$))|[。！？]+)["'”’)\]]*|\n"""),
    re.compile(r"[,;:，；、]|\s[—–]\s"),
    re.compile(r"\s+"),
)


def split_script(text, limit=SECTION_LIMIT, protect_tags=False):
    """Return speech and original end offsets for timing cues, in reading order."""
    sections = []
    start = 0
    while start < len(text):
        end = min(start + limit, len(text))
        if end < len(text):
            # Prefer a complete thought, but don't make tiny sections for short lines.
            for pattern in _BREAKS:
                cuts = [m.end() for m in pattern.finditer(text, start, end + 1)
                        if start + limit // 2 <= m.end() <= end]
                if cuts:
                    end = cuts[-1]
                    break
            if protect_tags:
                opening = text.rfind("[", start, end)
                if opening > start and opening > text.rfind("]", start, end):
                    end = opening
        part = text[start:end].strip()
        if part:
            sections.append((part, end))
        start = end
        while start < len(text) and text[start].isspace():
            start += 1
    return sections


def plan(task, clone):
    """Keep original script offsets so acting cues can be removed from subtitles."""
    text = task["text"]
    if task.get("engine") != "roleplay":
        return [(part, end, None, "") for part,end in split_script(text)]
    cast = {name.lower(): name for name in role_voices()}
    speaker = None if clone else task["speaker"]
    if not clone and speaker not in cast.values():
        raise ValueError("Choose an installed Roleplay voice.")
    result = []
    start = 0
    mood = ""

    def emit(stop):
        context = " ".join(filter(None, (task.get("direction", "").strip(), mood)))
        for part, end in split_script(text[start:stop], 220, protect_tags=True):
            spoken = _TAG.sub(lambda m: "("+m[1].strip().lower()+")", part)
            result.append((spoken, start+end, speaker, context))

    if "[" in _TAG.sub("", text) or "]" in _TAG.sub("", text):
        raise ValueError("Close each Roleplay tag with a matching bracket.")
    for match in _TAG.finditer(text):
        tag = match[1].strip().lower()
        if tag in SOUNDS:
            continue
        emit(match.start())
        start = match.end()
        if tag in MOODS:
            mood = MOODS[tag]
        elif tag in cast:
            if clone:
                raise ValueError("Switch to built-in voices to use character tags.")
            speaker, mood = cast[tag], ""
        else:
            raise ValueError(f"Unknown Roleplay tag [{tag[:50]}]. Pick a tag from the menu.")
    emit(len(text))
    if not result or (start and not text[start:].strip()):
        raise ValueError("Add dialogue after the last character or emotion tag.")
    if len(result) > 128:
        raise ValueError("This take has over 128 sections. Split the scene into two takes.")
    return result


def select_device(requested, torch):
    if requested == "cpu":
        return "cpu"
    if not torch.cuda.is_available():
        if requested == "gpu":
            raise RuntimeError("CUDA is unavailable in the local Qwen environment. Choose Auto or CPU.")
        return "cpu"
    if requested == "auto" and torch.cuda.mem_get_info()[0] < 4 * 1024**3:
        return "cpu"
    return "cuda:0"


def synthesize(model, task, folder, device):
    import numpy as np

    reference = folder/"reference.wav"
    role = task.get("engine") == "roleplay"
    sections = plan(task, reference.exists())
    prompts = {}

    def get_prompt(speaker):
        if speaker in prompts:
            return prompts[speaker]
        source = PRESET_DIR/(speaker+".wav") if speaker else reference
        transcript = (PRESET_DIR/(speaker+".txt")).read_text(encoding="utf-8") if speaker else task["transcript"]
        # prepare_reference always supplies mono, signed 16-bit PCM.
        with wave.open(str(source), "rb") as wav:
            rate = wav.getframerate()
            samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32)/32768
        prompts[speaker] = model.create_voice_clone_prompt(ref_audio=(samples, rate),
            ref_text=transcript or None, x_vector_only_mode=not transcript)
        return prompts[speaker]

    timings = []
    with wave.open(str(folder/"voice.wav"), "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", ""))
        for i, (part, end, speaker, direction) in enumerate(sections, 1):
            (folder/"progress.json").write_text(json.dumps(
                dict(current=i, total=len(sections), device=device)))
            options = dict(text=part, language=task["language"],
                           max_new_tokens=min(2048, max(240, len(part)*7)))
            if role:
                options.update(non_streaming_mode=True, temperature=.9, top_k=50, top_p=1.,
                               repetition_penalty=1.05, subtalker_temperature=.9,
                               subtalker_top_k=50, subtalker_top_p=1.)
                if direction:
                    # Lure was trained with a user turn before the reference. The clone
                    # wrapper forwards tokenized direction IDs to the underlying talker.
                    options["instruct_ids"] = model._tokenize_texts([model._build_instruct_text(direction)])
            if role or reference.exists():
                waves, sr = model.generate_voice_clone(**options, voice_clone_prompt=get_prompt(speaker))
            else:
                waves, sr = model.generate_custom_voice(**options, speaker=task["speaker"])
            audio = np.asarray(waves[0], dtype=np.float32).reshape(-1)
            if len(audio) < sr//10 or not np.isfinite(audio).all() or np.max(np.abs(audio)) < .001:
                raise RuntimeError(f"Empty or invalid speech in section {i}. Try revising that passage.")
            if i == 1:
                output.setframerate(sr)
            elif sr != output.getframerate():
                raise RuntimeError("Qwen changed sample rates between sections.")
            audio = audio / max(1.0, float(np.abs(audio).max()) / .96)
            if len(sections) > 1:
                ramp = np.linspace(0, 1, max(1, sr//200), dtype=np.float32)
                audio[:len(ramp)] *= ramp
                audio[-len(ramp):] *= ramp[::-1]
            output.writeframesraw((audio * 32767).round().astype("<i2").tobytes())
            if i < len(sections):
                output.writeframesraw(bytes(2*round(sr*.08)))
            timings.append([end, round(output.tell()/sr, 3)])
    (folder/"sections.json").write_text(json.dumps(timings, separators=(",", ":")))


def main():
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    import torch
    from qwen_tts import Qwen3TTSModel

    task = json.load(sys.stdin)
    folder = Path(sys.argv[1])
    reference = folder/"reference.wav"
    model_name = "Base" if reference.exists() else "CustomVoice"
    folder_name = "Lure-TTS-0.6B" if task.get("engine")=="roleplay" else "Qwen3-TTS-12Hz-0.6B-"+model_name
    model_dir = DATA/"voice_data"/"models"/folder_name
    torch.set_num_threads(min(8, max(1, (os.cpu_count() or 4)//2)))
    device = select_device(task["device"], torch)
    cuda = device == "cuda:0"
    dtype = torch.bfloat16 if cuda and torch.cuda.is_bf16_supported() else (
        torch.float16 if cuda else torch.float32)
    model = Qwen3TTSModel.from_pretrained(str(model_dir), device_map=device, dtype=dtype,
                                         attn_implementation="sdpa", local_files_only=True)
    with torch.inference_mode():
        synthesize(model, task, folder, "GPU" if cuda else "CPU")
    (folder/"device.txt").write_text("GPU" if cuda else "CPU")


if __name__ == "__main__":
    main()
