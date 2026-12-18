"""Native MiniMax H3 Image and MOSS Image graphs for Image Studio."""
import json
import math
import secrets
import urllib.request
import uuid
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

import pipeline
import render_guard as guard


MODELS = tuple(f"minimax_h3_image_pruned_{kind}.safetensors"
               for kind in ("w4a8", "nvfp4", "int8_convrot", "bf16"))
ENCODERS = ("qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
            "qwen3vl_32b_minimax_h3_int8_convrot.safetensors")
VAE = "minimax_h3_image_vae_fp16.safetensors"
MOSS_FILES = {"diffusion_models": ("moss_image_sft_int8_convrot.safetensors",),
              "text_encoders": ("qwen3.5_9b_w4a8_gptq.safetensors","qwen3.5_9b_int8_convrot.safetensors"),
              "vae": ("flux2-vae_small.safetensors",),
              "loras": ("moss_image_edit_lora_rank_64_bf16.safetensors",)}
REALISM = "MOSS_Realism_sft_bf16.safetensors"
MOSS_ENGINES = ("moss","realism")
TRAITS = {"hair": "hair and makeup", "build": "body proportions", "outfit": "clothes and accessories",
          "set": "setting", "style": "lighting and color palette"}


class Direction(BaseModel):
    engine: Literal["clean", "image", "moss", "realism"] = "clean"
    strict: bool = False
    face_crop: bool = False
    edit_mode: Literal["shot", "precision", "recolor"] = "shot"
    color: str = Field("#873ada", pattern=r"^#[0-9a-fA-F]{6}$")
    strength: float = Field(.55, ge=.1, le=1)
    keep: list[Literal["hair","build","outfit","set","style"]] = Field(
        default_factory=lambda: ["hair","build","outfit"], max_length=5)
    framing: str = Field("", max_length=100)
    lighting: str = Field("", max_length=100)
    notes: str = Field("", max_length=600)
    size: Literal[1, 2, 4, 9, 16] = 1

    def instructions(self, reference=True):
        parts = []
        if reference:
            fixed = ["the same person, facial structure and distinctive features"]
            fixed.extend(TRAITS[k] for k in self.keep)
            parts.append("Preserve " + ", ".join(fixed) + " from the original lead reference.")
        parts.extend((self.framing, self.lighting, self.notes,
                      "Natural photographic detail, realistic skin texture and believable light. "
                      "One full-frame photograph without panels, subtitles or watermarks."))
        return " ".join(s for s in parts if s)


def inventory(url, engine="image"):
    def fetch(path):
        with urllib.request.urlopen(url.rstrip("/") + "/" + path, timeout=12) as response:
            return json.load(response)

    def pick(folder, choices):
        names = {name.replace("\\","/").split("/")[-1]: name for name in fetch("models/"+folder)}
        return next((names[key] for key in choices if key in names), None)

    moss = engine in MOSS_ENGINES
    choices = MOSS_FILES if moss else {"diffusion_models": MODELS,"text_encoders": ENCODERS,"vae": (VAE,)}
    if engine=="realism":
        choices={**choices,"diffusion_models":(REALISM,)}
    nodes = ("TextEncodeMOSSImageEdit","SkipLayerGuidanceDiTSimple","EmptyFlux2LatentImage") if moss else ("MiniMaxH3ImageConditioning",)
    files = {folder:pick(folder, options) for folder, options in choices.items()}
    missing = [folder+"/"+options[0] for folder,options in choices.items() if not files[folder]]
    for name in nodes:
        if not fetch("object_info/"+name).get(name):
            missing.append(name+" node (update ComfyUI)")
    dev = (fetch("system_stats").get("devices") or [{}])[0]
    vram = round(dev.get("vram_total",0)/1024**3,1)
    compact = 0 < vram <= 12.5
    release = compact and bool(fetch("object_info/TS_FreeVRAM").get("TS_FreeVRAM"))
    return dict(ready=not missing, missing=missing, files=files, gpu=dev.get("name","GPU"),
                vram=vram, compact=compact, release=release)


def dimensions(aspect, size):
    ratio = dict(pipeline.ASPECT_RATIO_MAP).get(aspect)
    if not ratio:
        raise ValueError("Choose a supported aspect ratio.")
    side = math.sqrt(size)*1024
    return tuple(32*round(side*factor/32) for factor in (math.sqrt(ratio), 1/math.sqrt(ratio)))


def workflow(files, prompt, refs, aspect, size, seed, tag):
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}
    width, height = dimensions(aspect, size)
    wf = {
        "1": node("UNETLoader", unet_name=files["diffusion_models"], weight_dtype="default"),
        "2": node("CLIPLoader", clip_name=files["text_encoders"], type="minimax", device="default"),
        "3": node("VAELoader", vae_name=files["vae"]),
        "4": node("MiniMaxH3ImageConditioning", clip=["2",0], vae=["3",0],
                  width=width, height=height, prompt=prompt),
        "5": node("ConditioningZeroOut", conditioning=["4",0]),
        "6": node("KSampler", model=["1",0], positive=["4",0], negative=["5",0],
                  latent_image=["4",1], steps=6, cfg=1.0, sampler_name="euler",
                  scheduler="simple", seed=seed, denoise=1.0),
        "7": node("VAEDecode", samples=["6",0], vae=["3",0]),
        "8": node("SaveImage", images=["7",0], filename_prefix="MusicVideoStudio/"+tag+"/image"),
    }
    for i, name in enumerate(refs, 1):
        key = str(10+i)
        wf[key] = node("LoadImage", image=name)
        wf["4"]["inputs"][f"images.image_{i}"] = [key,0]
    return wf


def moss_workflow(files, prompt, refs, aspect, size, seed, tag):
    """Comfy-Org MOSS SFT text graph or edit graph with reference latents."""
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}
    width, height = dimensions(aspect, size)
    edit = bool(refs)
    wf = {
        "1": node("UNETLoader", unet_name=files["diffusion_models"], weight_dtype="default"),
        "2": node("CLIPLoader", clip_name=files["text_encoders"], type="moss_image", device="default"),
        "3": node("VAELoader", vae_name=files["vae"]),
        "6": node("KSampler", model=["10",0], positive=["4",0], negative=["5",0],
                  latent_image=["9",0], steps=30 if edit else 25, cfg=4.0 if edit else 2.5,
                  sampler_name="euler" if edit else "er_sde", scheduler="normal" if edit else "simple",
                  seed=seed, denoise=1.0),
        "7": node("VAEDecode", samples=["6",0], vae=["3",0]),
        "8": node("SaveImage", images=["7",0], filename_prefix="MusicVideoStudio/"+tag+"/image"),
        "9": node("EmptyFlux2LatentImage",width=width,height=height,batch_size=1),
        "10": node("SkipLayerGuidanceDiTSimple",model=["11" if edit else "1",0],
                   double_layers="",single_layers="22",start_percent=0.0,end_percent=1.0 if edit else .5),
    }
    if edit:
        wf["11"]=node("LoraLoaderModelOnly",model=["1",0],lora_name=files["loras"],strength_model=1.0)
        inputs=dict(clip=["2",0],vae=["3",0],edit_format="Moss-Image-Edit",image_strength=1.0)
        for i,name in enumerate(refs):
            load,scale=str(20+i*2),str(21+i*2)
            wf[load]=node("LoadImage",image=name)
            wf[scale]=node("ImageScaleToTotalPixels",image=[load,0],upscale_method="lanczos",
                           megapixels=1.0 if i==0 else .5,resolution_steps=16)
            inputs[f"images.image_{i}"]=[scale,0]
        wf["4"]=node("TextEncodeMOSSImageEdit",prompt=prompt,**inputs)
        wf["5"]=node("TextEncodeMOSSImageEdit",prompt="bad anatomy, watermark, jpeg artifacts, blurry",**inputs)
    else:
        wf["4"]=node("CLIPTextEncode",clip=["2",0],text=prompt)
        wf["5"]=node("CLIPTextEncode",clip=["2",0],text="")
    return wf


def generate(url, prompt, refs, aspect, size, folder: Path, engine="image", *,
             precision=None):
    status = inventory(url, engine)
    moss=engine in MOSS_ENGINES
    label="MOSS Realism BF16" if engine=="realism" else "MOSS Image" if moss else "H3 Image"
    if not status["ready"]:
        raise ValueError(label+" needs " + ", ".join(status["missing"]))
    if engine=="realism" and size>1:
        raise ValueError("Use 1 MP for MOSS Realism BF16.")
    if (moss and size>2) or (status.get("compact") and size>4):
        raise ValueError("Choose 1 or 2 MP for this engine and graphics card.")
    seed = secrets.randbits(48)
    tag = ("moss_" if moss else "h3i_") + uuid.uuid4().hex[:16]
    names = [pipeline.upload_to_comfy(url, path, f"{tag}_{i}{path.suffix}") for i,path in enumerate(refs)]
    build = moss_workflow if moss else workflow
    wf = build(status["files"], prompt, names, aspect, size, seed, tag)
    expected = dimensions(aspect, size)
    if precision:
        # Sample only the painted area of the encoded master at a 12 GB friendly size.
        path, expected, strength = precision
        mask_name=pipeline.upload_to_comfy(url,path,tag+"_mask.png")
        wf["21"]={"class_type":"ImageScale","inputs":{"image":["20",0],"upscale_method":"lanczos",
                  "width":expected[0],"height":expected[1],"crop":"disabled"}}
        wf["13"]={"class_type":"LoadImage","inputs":{"image":mask_name}}
        wf["14"]={"class_type":"ImageToMask","inputs":{"image":["13",0],"channel":"red"}}
        wf["15"]={"class_type":"VAEEncode","inputs":{"pixels":["21",0],"vae":["3",0]}}
        wf["9"]={"class_type":"SetLatentNoiseMask","inputs":{"samples":["15",0],"mask":["14",0]}}
        wf["6"]["inputs"]["denoise"]=strength
    if status.get("release"):
        wf["12"]={"class_type":"TS_FreeVRAM","inputs":{"passthrough":["6",0],"model":wf["6"]["inputs"]["model"]}}
        wf["7"]["inputs"]["samples"]=["12",0]
    try:
        history = pipeline.queue_and_wait(url, wf, label, print, timeout_sec=1200)
    except Exception as exc:
        if not pipeline.memory_error(exc) or not pipeline.release_idle_cache(url, print):
            raise
        history = pipeline.queue_and_wait(url, wf, label+" memory retry",print,timeout_sec=1200)
    images = history.get("outputs", {}).get("8", {}).get("images", [])
    if not images:
        raise RuntimeError("ComfyUI did not return a finished image.")
    path = folder/(tag+".png")
    raw = folder/(tag+".raw.png")
    try:
        pipeline.download_comfy_file(url, images[0], raw)
        with Image.open(raw) as im:
            if im.format != "PNG" or im.size != expected:
                raise RuntimeError(label+" returned an unexpected format or resolution.")
            x, y = guard.grid_strength(np.asarray(im.convert("L")))
            if min(x,y)>1.10 and x*y>1.60:
                raise guard.GridArtifact("Grid detected in the still. Try another seed.")
            im.convert("RGB").save(path)
    finally:
        raw.unlink(missing_ok=True)
    return dict(file=path.name, seed=seed, sha256=guard.fingerprint(path), engine=engine)


def save_reference(stream, dest, preserve_alpha=False):
    try:
        with Image.open(stream) as im:
            if im.format not in {"PNG","JPEG","WEBP","BMP"} or min(im.size)<64 or im.width*im.height>40000000:
                raise ValueError("Choose a PNG, JPEG, BMP or WebP between 64 px per side and 40 MP.")
            alpha=preserve_alpha and ("A" in im.getbands() or "transparency" in im.info)
            ImageOps.exif_transpose(im).convert("RGBA" if alpha else "RGB").save(dest)
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Could not read the reference image.") from exc
