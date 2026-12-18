Singularity Studio

A local workspace for planning and editing music videos. Arrange shots against a soundtrack, capture reference frames, review clips, and stitch the finished sequence. ComfyUI handles image and video generation. Optional workers handle speech, stems and Blender scenes.

<img width="1440" height="960" alt="editor" src="https://github.com/user-attachments/assets/03591cb0-5d81-4dd5-97a3-440e311eccf8" />


[Run on Windows](#run-on-windows) | [First render](#first-render) | [Storyboard and keyframes](#storyboard-and-keyframes) | [Optional integrations](#optional-integrations)

## Run on Windows

Install Python 3.12 and FFmpeg with ffprobe. Put both media tools on PATH, or set `FFMPEG_BIN` and `FFPROBE_BIN` to their full executable paths. From the project directory in PowerShell run

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.bat
```

Open [Studio](http://127.0.0.1:8768) in a local browser. Press Ctrl+C in the server window to stop. To launch manually with the virtual environment activated, run

```sh
python -m uvicorn app:app --host 127.0.0.1 --port 8768 --no-access-log --no-proxy-headers
```

The included Event Horizon demo uses four synthetic illustrations and a synthesized soundtrack. You can explore the editor without a GPU. Rendering needs an independently configured ComfyUI server. The default is `http://127.0.0.1:8188`.

## First render

1. In Engine, set the address of a trusted ComfyUI server. Check its available models and nodes. The base graph is in [the H3 workflow](workflows/h3_fast_i2v_api.json). It expects MiniMax H3 video, audio and text components, plus nodes such as VHS VideoCombine, ResolutionSelector and the rgthree Power LoRA Loader. Extra modes require their own compatible nodes and models.
2. Choose an installed H3 checkpoint. Clean starts at 8 steps with no LoRAs selected. Four-step profiles need their own adapters. Test a short shot before committing to a full render.
3. Import a soundtrack and references, review the storyboard and start rendering. Inspect each shot before stitching.
4. Only submit material you have permission to use. See [Security and privacy](SECURITY.md) before configuring external services.

## Storyboard and keyframes

### Plan the shots

Open **Storyboard** and choose **Use one line per shot** to turn the demo brief into four actions. Choose a camera move for each shot, then lock the actions you want to keep when the AI revises the plan.

<img width="920" height="924" alt="storyboard" src="https://github.com/user-attachments/assets/8ed9724b-9c03-468d-bd44-0393de4571c7" />

### Guide the opening, cuts and ending

In **Director**, choose **Start & end frames** and select the opening and closing images. Move the playhead and choose **+ At playhead** to guide an intermediate shot. Here, the second image marks the first cut at 12.25 seconds.

<img width="1440" height="945" alt="keyframes" src="https://github.com/user-attachments/assets/375f19f2-1e27-4b88-af99-5685cccc49a3" />


## Optional integrations

- **Face review** runs locally. Run `python install_face_models.py` to download and verify the two OpenCV weights. A match score is a review aid. Check identity manually.
- **Language and vision** can use a trusted OpenAI-compatible endpoint. Set `STUDIO_LLM_URL` to the API base ending in `/v1` before launch. Supply `STUDIO_LLM_API_KEY` through the server environment if required. Use HTTPS off the local machine. For a custom ComfyUI Qwen Image vision encoder set `STUDIO_VISION_MODEL` to its filename.
- **Images** require the selected image engine on ComfyUI. The optional `install_h3_image.py` helper takes the ComfyUI models folder on the render host and downloads large H3 Image weights. Review disk usage and model terms first.
- **Voice** uses a separate `.voice-env` or `MVS_QWEN_PYTHON` interpreter with qwen-tts, NumPy, and compatible PyTorch and torchaudio builds. Under the Studio data folder place local models in `voice_data/models/Qwen3-TTS-12Hz-0.6B-Base` for cloning or `Qwen3-TTS-12Hz-0.6B-CustomVoice` for presets. The optional `python install_roleplay.py` helper downloads Lure weights. Vocal separation requires `voice_data/models/separation/hdemucs_high_trained.pt`. Only clone voices with permission.
- **3D** can use `BLENDER_BIN`, `STUDIO_BLENDER_LIBRARY`, `STUDIO_DAZ_LIBRARY`, `STUDIO_SCENE_KIT` and `STUDIO_DAZ_DEST`. Library inventory scripts and third-party assets are separate prerequisites for those integrations.

## Development

Install `requirements-dev.txt` and run `python -m unittest discover -s tests`. The Blender integration tests require an explicitly configured environment and `STUDIO_TEST_BLENDER=1`. Use a separate, empty `STUDIO_DATA_DIR` outside the checkout for tests. Run `python tools/check_release.py` after staging changes in Git.

The [director modules](vendor/obvpm_director/README.md) and [OpenCV notices](vendor/opencv_face/README.md) have separate license terms. Models, plugins, voice recordings and personal projects are excluded. No project-wide license has been selected.
