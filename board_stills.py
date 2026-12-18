"""Generate independent stills from the original pictures for storyboard review."""
import json
import secrets
import tempfile
import uuid
from pathlib import Path

import numpy as np
from PIL import Image

import director
import h3_identity
import h3_image
import face_review
import pipeline
import render_guard as guard
import song_edit
import storyboard


def sources(job, shot):
    # Keep H3 picture slots stable, including a primary face other than Picture 1.
    refs = list(job.get("character_refs", []))
    scenes = job.get("input_images", [])
    if scenes and len(refs) < 4:
        refs.append(scenes[shot.get("image_index", 0)])
    if not refs:
        raise ValueError("Add a character reference or a scene before making stills.")
    return refs


def workflow(job, shot, uploaded, tag, seed, caps, direction=None, cropped=False):
    cfg = job["settings"]
    count = len(job.get("character_refs", []))
    plan = shot.get("reference_plan")
    action = (shot.get("story_beat") or shot.get("board_action") or "").strip()
    if not action:
        raise ValueError("Add an action in Edit Storyboard before making a still.")
    definition = plan["definition"] if plan else "<Subject 1> is the performer from <Picture 1>."
    if not plan and count > 1:
        definition += " Match the other character references for appearance and wardrobe."
    source_count=len(uploaded)-int(cropped)
    if count and source_count > count:
        definition += f" Use <Picture {source_count}> only for the set, lighting and props."
        if plan:
            plan = {**plan, "definition": definition, "roles": [*plan["roles"], "environment"]}
    if cropped:
        definition += f" <Picture {len(uploaded)}> is a close-up of <Subject 1> for facial detail only."
        if plan:
            plan = {**plan, "definition": definition, "roles": [*plan["roles"], "view"]}
    framing = ("Show the cutaway exactly as described. No singing."
               if shot.get("cutaway") else "Keep the performer's face clearly visible.")
    if shot.get("nsfw_mode"):
        framing += " " + pipeline.ADULT_DIRECTION
    retention = (direction.instructions() if direction else
                 "Match the original face, hair, body proportions, clothing and accessories.")
    prompt = (
        f"subject_definitions: {definition}\n\n"
        f"summary: One full-screen opening still just as this action begins. {action}\n\n"
        f"retention_analysis: {retention}\n\n"
        f"detailed_description: {framing} Opening composition for {director.camera_text(shot) or 'the shot'}. "
        f"{cfg.get('vibe_prompt', '')} Single cinematic frame, no captions, panels or text.\n\n"
        "overall_soundscape: Silent.\n\nnon_diegetic_music: None."
    )
    # Even a four-step video plan gets a Clean still. Keep its creative LoRAs.
    model = cfg.get("unet_model") or pipeline.DEFAULT_H3_MODEL
    loras = [item for item in (cfg.get("custom_loras") or [])
             if not guard.is_step_adapter(item.get("lora", ""))]
    wf = pipeline.build_fast_h3_workflow(
        template=json.loads(pipeline.FAST_WORKFLOW_PATH.read_text(encoding="utf-8")),
        spec=dict(idx=shot["idx"], frames=5, prompt=prompt, reference_plan=plan),
        start_image_comfy_name=None, audio_comfy_name=None, audio_mode="none",
        aspect_ratio=job["aspect_ratio"], job_id=tag, **guard.CLEAN,
        unet_model=model, custom_loras=loras,
        keep_workflow_loras=bool(cfg.get("keep_workflow_loras", False)),
        character_ref_comfy_names=uploaded, ref_image_size=cfg.get("ref_image_size", "match"),
        capabilities=caps)
    # H3 needs at least five frames. Decode once, save only frame zero.
    for key in ("23", "24", "91", "128", "129", "130", "133"):
        wf.pop(key, None)
    wf["15"]["inputs"]["noise_seed"] = seed
    wf["131"]["inputs"].update(image=["10", 0], batch_index=0, length=1)
    wf["132"]["inputs"]["filename_prefix"] = f"MusicVideoStudio/{tag}/opening"
    guard.check_graph(wf, pipeline.FP16_VIDEO_VAE_NAME)
    return wf


def image_shot(job, shot, inputs, direction, detail=None):
    action = (shot.get("story_beat") or shot.get("board_action") or "").strip()
    if not action:
        raise ValueError("Add a shot action in Edit Storyboard first.")
    refs = list(job.get("character_refs", []))
    plan = shot.get("reference_plan") or {}
    lead = plan.get("primary", 1)-1
    roles = plan.get("roles") or ["view"]*len(refs)
    # Native edits start with Picture 1. Move the lead and remap all roles locally.
    pictures = []
    labels = []
    if refs:
        pictures.append(refs[lead])
        labels.append("Use <Picture 1> as the original lead reference.")
        for i, name in enumerate(refs):
            if i != lead:
                pictures.append(name)
                labels.append(f"<Picture {len(pictures)}> is {h3_identity.ROLES[roles[i]][1]} only.")
    if job.get("input_images"):
        pictures.append(job["input_images"][shot["image_index"]])
        if refs:
            labels.append(f"Use <Picture {len(pictures)}> only for the setting and props.")
        else:
            labels.append("Use the original scene in <Picture 1> as the reference.")
    if not pictures:
        raise ValueError("Add a character or scene reference first.")
    if detail:
        pictures.append(detail)
        labels.append(f"<Picture {len(pictures)}> is a close-up of the same lead for facial detail only.")
    framing = "Show the cutaway as written." if shot.get("cutaway") else "Keep the lead's face visible."
    if shot.get("nsfw_mode"):
        framing += " " + pipeline.ADULT_DIRECTION
    prompt = " ".join([*labels, (job.get("director") or {}).get("identity_notes",""),
                       "Create the opening moment of this shot.", action, framing,
                       director.camera_text(shot) or "", job["settings"].get("vibe_prompt",""),
                       direction.instructions(bool(refs))])
    if direction.engine in h3_image.MOSS_ENGINES:
        for i in range(1,len(pictures)+1):
            prompt=prompt.replace(f"<Picture {i}>",f"image {i}")
    return h3_image.generate(job["settings"]["comfy_url"], prompt, [inputs/n for n in pictures],
                             job["aspect_ratio"], direction.size, inputs, direction.engine)


def generate(job, shot, inputs: Path, direction=None):
    with tempfile.TemporaryDirectory(dir=inputs) as tmp:
        detail=None
        refs=job.get("character_refs",[])
        if (direction and direction.face_crop and refs and not shot.get("cutaway")
                and (direction.engine!="clean" or len(sources(job,shot))<4)):
            lead=(shot.get("reference_plan") or {}).get("primary",1)-1
            candidate=Path(tmp).resolve()/"face_detail.png"
            if face_review.crop(inputs/refs[lead],candidate):
                detail=candidate
        if direction and direction.engine!="clean":
            draft=image_shot(job,shot,inputs,direction,detail)
        else:
            draft=clean_shot(job,shot,inputs,direction,detail)
        if detail:
            draft["face_crop"]=True
        return draft


def clean_shot(job,shot,inputs,direction,detail):
    url = job["settings"]["comfy_url"]
    tag = f"board_{shot['idx']:02d}_{uuid.uuid4().hex[:12]}"
    seed = secrets.randbits(48)
    refs = sources(job, shot)
    if detail:
        refs.append(detail)
    caps = pipeline.fetch_comfy_capabilities(url)
    names = [f"mvs_{job['job_id']}_board_{Path(name).name}" for name in refs]
    wf = workflow(job, shot, names, tag, seed, caps if caps.get("ok") else {}, direction, bool(detail))
    for i, name in enumerate(refs):
        wf[str(210+i)]["inputs"]["image"] = pipeline.upload_to_comfy(url, inputs/name, names[i])
    hist = pipeline.queue_and_wait(url, wf, f"Storyboard {shot['idx']}", print, timeout_sec=600)
    images = hist.get("outputs", {}).get("132", {}).get("images", [])
    if not images:
        raise RuntimeError("ComfyUI returned no still.")
    with tempfile.TemporaryDirectory(dir=inputs) as tmp:
        png = Path(tmp)/"still.png"
        pipeline.download_comfy_file(url, images[0], png)
        with Image.open(png) as im:
            if im.format != "PNG" or min(im.size) < 64:
                raise RuntimeError("ComfyUI returned an invalid still.")
            x, y = guard.grid_strength(np.asarray(im.convert("L")))
            if min(x,y) > 1.10 and x*y > 1.60:
                raise guard.GridArtifact("Grid detected in the still. Try another seed.")
            # Drop ComfyUI workflow metadata from the reviewed PNG.
            dest = inputs/(tag+".png")
            im.convert("RGB").save(dest)
    return dict(file=dest.name, seed=seed, sha256=guard.fingerprint(dest))


def commit(job, inputs):
    """Commit reviewed interior guides independently of start frames and reference roles."""
    if not any(entry.get("approved") or entry.get("guides") for entry in job.get("board_stills", {}).values()):
        return
    opts = director.Options.model_validate(job.get("director") or {})
    for i, shot in enumerate(job["timeline"]):
        entry = job["board_stills"].get(str(shot["idx"]), {})
        timed = []
        for guide in entry.get("guides", []):
            name, frame = guide["file"], guide["frame"]
            if (len(timed)>=3 or not (timed[-1]["frame"] if timed else 0) < frame < shot["visible_frames"]-1
                    or not (inputs/name).is_file() or guard.fingerprint(inputs/name) != guide["sha256"]):
                raise ValueError(f"Review the guide images and times for shot {shot['idx']} again.")
            pictures = job.setdefault("input_images", [])
            if name not in pictures:
                pictures.append(name)
                descriptions = job.setdefault("image_descriptions", [])
                descriptions.extend([""]*(len(pictures)-len(descriptions)))
            timed.append(dict(frame=frame,image=pictures.index(name)))
        if timed:
            shot["timed_guides"] = timed
        approved = entry.get("approved")
        if not approved:
            continue
        name = approved["file"]
        if shot.get("pin_start") or not (inputs/name).is_file() or guard.fingerprint(inputs/name) != approved["sha256"]:
            raise ValueError(f"Review the start image for shot {shot['idx']} again.")
        pictures = job.setdefault("input_images", [])
        shot.update(start_source="image", image_index=len(pictures), overlap=0,
                    frames=pipeline.snap_h3_frames(shot["visible_frames"]/pipeline.FPS))
        pictures.append(name)
        if approved.get("bridge") and i:
            previous = job["timeline"][i-1]
            if previous.get("pin_end") or previous.get("end_image") is not None:
                raise ValueError(f"Shot {previous['idx']} already has an end frame. Review its transition.")
            previous["end_image"] = shot["image_index"]
        descriptions = job.setdefault("image_descriptions", [])
        descriptions.extend([""] * (shot["image_index"] - len(descriptions)))
        descriptions.append(shot.get("story_beat", ""))
        shot["prompt"] = shot["prompt"].replace(pipeline.CHAIN_NOTE, "")
        h3_identity.bind(shot, shot.get("reference_plan"), len(job.get("character_refs", [])),
                         bool(job.get("motion_ref_video")))
        storyboard.approve(shot)
    song_edit.set_transitions(job["timeline"], opts.transition, opts.transition_frames)
