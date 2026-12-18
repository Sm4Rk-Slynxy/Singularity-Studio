"""Mask validation, fabric tinting, and source-resolution compositing for Image Studio."""
from pathlib import Path
import math

from PIL import Image, ImageColor

import h3_image


def read_mask(stream, size):
    if stream is None:
        raise ValueError("Paint the area to change first.")
    try:
        with Image.open(stream) as raw:
            if (raw.format!="PNG" or raw.width*raw.height>40000000 or
                    abs(raw.width*size[1]-raw.height*size[0])>max(size)):
                raise ValueError("The mask does not match the master. Paint a new mask.")
            mask=raw.convert("L")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("The mask must be a grayscale PNG.") from exc
    if not mask.getbbox():
        raise ValueError("Paint the area to change first.")
    if mask.getextrema()[0]>0:
        raise ValueError("Leave the parts of the master you want to preserve unpainted.")
    return mask.resize(size, Image.Resampling.NEAREST) if mask.size!=size else mask


def tint(source, mask, color):
    # Anchor the chosen hue to the selected fabric's median tone, retaining folds
    # and specular highlights even when starting from a very dark outfit.
    box=mask.getbbox()
    gray=source.crop(box).convert("L")
    hist=gray.histogram(mask.crop(box))
    half=sum(hist)/2
    for pivot, count in enumerate(hist):
        half-=count
        if half<=0:
            break
    pivot=max(12,min(240,pivot))
    rgb=ImageColor.getrgb(color)
    def ramp(v):
        return [round(v*(i+1)/(pivot+1) if i<=pivot else
                      v+(255-v)*((i-pivot)/(255-pivot))**1.5) for i in range(256)]
    colored=Image.merge(
        "RGB",tuple(gray.point(ramp(v)) for v in rgb))
    source.paste(colored,box,mask.crop(box))


def apply(url, prompt, direction, refs, mask_stream, folder: Path):
    if not refs:
        raise ValueError("Upload a master before painting a mask.")
    with Image.open(refs[0]) as raw:
        alpha=raw.getchannel("A") if "A" in raw.getbands() else None
        master=raw.convert("RGB")
    mask=read_mask(mask_stream,master.size)
    if direction.edit_mode=="recolor":
        tint(master,mask,direction.color)
        seed="local"
    else:
        if direction.engine not in h3_image.MOSS_ENGINES:
            raise ValueError("Choose MOSS Image or MOSS Realism for Precision Edit.")
        # The neural edit stays small. Only selected pixels are merged at original size.
        ratio=master.width/master.height
        if not .2<=ratio<=5:
            raise ValueError("Precision Edit supports aspect ratios from 1:5 through 5:1.")
        scale=math.sqrt(1024**2/(master.width*master.height))
        canvas=tuple(16*round(v*scale/16) for v in master.size)
        mask_file=folder/"work_mask.png"
        mask.resize(canvas,Image.Resampling.BOX).save(mask_file)
        instruction="Edit the marked region of image 1 only. "+prompt.strip()+". Keep all other details, framing, pose and lighting unchanged."
        if len(refs)>1:
            instruction+=" Image 2 is a close-up of the same face for identity only."
        result=h3_image.generate(url,instruction,refs,"1:1 (Square)",1,folder,direction.engine,
                                 precision=(mask_file,canvas,direction.strength))
        with Image.open(folder/result["file"]) as edited:
            master.paste(edited.resize(master.size,Image.Resampling.LANCZOS),(0,0),mask)
        seed=result["seed"]
    if alpha is not None:
        master.putalpha(alpha)
    master.save(folder/"edited.png")
    return dict(file="edited.png",seed=seed)
