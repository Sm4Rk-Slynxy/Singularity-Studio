"""Optional H3 video paths. Keep the base sampler, audio and guide policy independent."""
import json
import urllib.parse
import urllib.request

PI = "pi_h3_4step"
BASE = "minimax_h3_fl2va_pruned_int8_convrot.safetensors"
ADAPTER = "pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors"
STEPPE = "steppe_h3_video_259M_4step.safetensors"
PI_SCHEDULE = dict(steps=4, min_raw_t=0., max_raw_t=1., final_step_size_scale=.5)
LABELS = {"clean":"Clean", "ref2v_4step":"Ref2V Turbo", PI:"pi-H3 1.5"}


def capabilities(base):
    """A Steppe node alone can be a Wan-only release. Check its model menu and inputs."""
    def get(path):
        try:
            with urllib.request.urlopen(base.rstrip("/")+"/"+urllib.parse.quote(path), timeout=5) as r:
                return json.load(r)
        except (OSError, ValueError):
            return {}

    def fields(name):
        inputs = get("object_info/"+name).get(name, {}).get("input", {})
        return {**inputs.get("required", {}), **inputs.get("optional", {})}

    def choices(fields, key):
        field = fields.get(key) or [None]
        return field[0] if isinstance(field[0], list) else []

    pi, steppe = [], []
    adapter = fields("Load LakonLab Adapter")
    schedule = fields("pi-Flow Scheduler")
    if (not {"adapter_strength","model","adapter_name"} <= adapter.keys()
            or not PI_SCHEDULE.keys() <= schedule.keys() or not fields("DWD Decode")):
        pi.append("ComfyUI-piFlow 1.4.3+")
    if ADAPTER not in (choices(adapter, "adapter_name") if adapter else get("models/loras")):
        pi.append(ADAPTER)
    if BASE not in get("models/diffusion_models"):
        pi.append(BASE)
    loader = fields("SteppeLoadUpscaler")
    if not {"compile","h3_tiling"} <= loader.keys() or STEPPE not in choices(loader, "model_name") or not fields("SteppeUpscaleLatent"):
        steppe.append("ComfyUI-Steppe 1.4.1+ with H3 video support")
    if STEPPE not in get("models/latent_upscale_models"):
        steppe.append(STEPPE)
    if not fields("LTXVSeparateAVLatent"):
        steppe.append("LTXVSeparateAVLatent")
    return {"pi":pi, "steppe":steppe, "guides":bool(fields("MiniMaxH3AddGuide"))}


def require(status, sampling, steppe, guides=False):
    missing = []
    if sampling == PI:
        missing.extend(status.get("pi", ["pi-H3 server check"]))
    if steppe:
        missing.extend(status.get("steppe", ["Steppe server check"]))
    if guides and not status.get("guides"):
        missing.append("MiniMaxH3AddGuide")
    if missing:
        raise ValueError("ComfyUI needs "+", ".join(missing)+". Install the H3 transfer files and restart ComfyUI, or disable the affected options.")


def pi_model(wf):
    wf["250"] = dict(class_type="Load LakonLab Adapter",
                     inputs=dict(model=["6",0], adapter_name=ADAPTER, adapter_strength=1.))
    wf["251"] = dict(class_type="MiniMaxH3SigmaShift",
                     inputs=dict(model=["250",0], shift_video=12., shift_audio=3.))
    wf["9"] = dict(class_type="pi-Flow Scheduler", inputs=dict(model=["251",0], **PI_SCHEDULE))
    wf["17"]["inputs"]["sampler_name"] = "euler"
    return ["251",0]


def decode(wf, pi, steppe):
    if steppe:
        # Preserve the memory-release link, and leave the audio branch at its original rate.
        wf["252"] = dict(class_type="LTXVSeparateAVLatent",
                         inputs={"av_latent":wf["10"]["inputs"]["samples"]})
        wf["253"] = dict(class_type="SteppeLoadUpscaler",
                         inputs=dict(model_name=STEPPE, dtype="auto", compile=False, h3_tiling="auto"))
        wf["254"] = dict(class_type="SteppeUpscaleLatent",
                         inputs=dict(upscaler=["253",0], latent=["252",0], spatial=True,
                                     temporal=False, hff=-1., guidance=1., steps=0,
                                     seed=wf["15"]["inputs"]["noise_seed"]))
        wf["10"]["inputs"]["samples"] = ["254",0]
    elif pi:
        wf["10"] = dict(class_type="DWD Decode", inputs=dict(samples=["14",0]))


def guides(wf, spec):
    items = spec.get("guide_files", [])
    if len(items) > 3:
        raise ValueError("Use up to three timed guides per shot.")
    previous = 0
    for i, (frame, name) in enumerate(items):
        if not name or not previous < frame < spec["visible_frames"] - 1:
            raise ValueError("Check the order and timing of the storyboard guides.")
        previous = frame
        load, guide = str(260+2*i), str(261+2*i)
        wf[load] = dict(class_type="LoadImage", inputs=dict(image=name))
        conditioning = wf["16"]["inputs"]
        wf[guide] = dict(class_type="MiniMaxH3AddGuide",
                         inputs=dict(positive=conditioning["conditioning"], latent=["104",1],
                                     frame_idx=frame+spec.get("overlap",0), vae=["11",0], image=[load,0]))
        conditioning["conditioning"] = [guide,0]


def validate(wf, sampling, steppe):
    pi = sampling == PI
    if pi:
        model = wf["16"]["inputs"]["model"]
        visited = set()
        while model and model[0] not in visited:
            visited.add(model[0])
            model = wf[model[0]]["inputs"].get("model")
        if not ({"250","251","6"} <= visited and wf["6"]["inputs"]["unet_name"] == BASE
                and wf["250"]["class_type"] == "Load LakonLab Adapter"
                and wf["250"]["inputs"] == dict(model=["6",0], adapter_name=ADAPTER, adapter_strength=1.)
                and wf["251"]["class_type"] == "MiniMaxH3SigmaShift"
                and wf["251"]["inputs"] == dict(model=["250",0],shift_video=12.,shift_audio=3.)
                and wf["9"]["class_type"] == "pi-Flow Scheduler"
                and wf["9"]["inputs"] == dict(model=wf["16"]["inputs"]["model"],**PI_SCHEDULE)
                and wf["17"]["inputs"]["sampler_name"] == "euler"
                and wf["14"]["inputs"]["sigmas"] == ["9",0] and wf["14"]["inputs"]["sampler"] == ["17",0]
                and "241" not in wf and "121" not in wf):
            raise RuntimeError("Invalid pi-H3 1.5 model or sampler configuration.")
    elif any(n["class_type"] in {"Load LakonLab Adapter","pi-Flow Scheduler","DWD Decode"} for n in wf.values()):
        raise RuntimeError("Unexpected pi-H3 nodes in the standard render.")
    if steppe:
        up = wf["254"]["inputs"]
        if not (wf["10"]["class_type"]=="VAEDecode" and wf["10"]["inputs"]["samples"]==["254",0]
                and wf["253"]["inputs"]["model_name"]==STEPPE and up["upscaler"]==["253",0]
                and up["spatial"] and not up["temporal"] and up["latent"]==["252",0]
                and wf["252"]["class_type"]=="LTXVSeparateAVLatent"):
            raise RuntimeError("Expected spatial-only H3 Steppe 2x before VAE decode.")
    elif pi and wf["10"] != dict(class_type="DWD Decode",inputs=dict(samples=["14",0])):
        raise RuntimeError("Expected pi-H3 DWD video decode.")
    elif not steppe and any(n["class_type"]=="SteppeUpscaleLatent" for n in wf.values()):
        raise RuntimeError("Unexpected Steppe upscaler.")
