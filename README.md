# XRAIENHANCE

A small Windows desktop app that makes a video sharper, cleaner, or bigger with AI models. It runs on your own PC. Nothing is uploaded.

It was built as a **clean-room rebuild** of the ideas inside a commercial AI video enhancer (Winxvideo AI). We studied how that app is put together. We did not copy its code or its models. See [Reverse engineering](#reverse-engineering).

---

## Works with video or image?

| Type | Supported? | Details |
| --- | --- | --- |
| **Video** | **Yes. This is what the app is made for.** | `.mp4 .mkv .mov .avi` show in the file picker. Any format FFmpeg can read should work. |
| **Image** | **No, not as a real feature.** | There is no image mode. A PNG or JPG is read as a 1-frame video. The result is a 1-frame **H.264 video**. If you name the output `.png`, it is still H.264 data inside a wrongly named file. It is not a real PNG. I tested this. |
| **Audio** | **Yes.** | The source audio is copied. If the player cannot take that codec inside MP4, it is re-encoded as AAC, 128 kbps, 44.1 kHz, stereo. |

Output is always an **MP4-style video** made with the encoder you pick.

---

## The UI, option by option

![UI](assets/ui.png)

> The window is the enhance screen: an Original pane and a Preview pane, then **Gen Detail v2**, **Real Smooth v2**, **Anime**, **1× / 2× / 4×**, **Fast Mode**, and **High Quality Mode**. The log under the buttons shows progress.

The Preview line `4K (3840 × 2160) · coded 3840 × 2176` means the picture was scaled by 2 from a 1920×1088 frame. The coded frame is the larger one. It is not a smaller video.

### Input
The video you want to enhance.
- Click **Browse** or paste a path.
- **Video only.** See the table above.
- Picking an input also fills in **Output** for you.

### Output
Where the new video is saved.
- Auto-filled as `<input name>-xrai.mp4` in the same folder.
- Keep the `.mp4` ending.
- Existing files with the same name are overwritten.

### Encoder
How the finished video is compressed and saved. It is a **speed and compatibility** choice. It does **not** change how the AI looks.

| Option | Needs | In simple words |
| --- | --- | --- |
| `h264_nvenc` | NVIDIA GPU | **Default.** Very fast. Plays almost everywhere. |
| `hevc_nvenc` | NVIDIA GPU | Fast. Smaller file than H.264 at similar quality. Some old players can't open it. |
| `h264_qsv` | Intel GPU / iGPU | Fast on Intel graphics. Plays almost everywhere. Not tested here. |
| `hevc_qsv` | Intel GPU / iGPU | Smaller files on Intel graphics. Not tested here. |
| `h264_amf` | AMD GPU | Fast on AMD graphics. Not tested here. |
| `hevc_amf` | AMD GPU | Smaller files on AMD graphics. Not tested here. |
| `libx264` | Nothing (CPU only) | Slowest. Works on every PC. Used as the **automatic backup**. |

- If your chosen encoder fails to start, the app **retries with `libx264`**. The log shows which one was used.
- Pick the one that matches your graphics card. When unsure, pick `libx264`.
- **High Quality Mode** (the default) sets a real target: NVIDIA `CQ 21` with preset `slow`, or CPU `CRF 19` with preset `slow`. A 2× file stays larger than the source. **Fast Mode** uses the faster preset and does not set that target.

### Style
Which kind of AI model cleans up the picture.

| Option | In simple words | Best for |
| --- | --- | --- |
| `detail` | Brings back fine detail. Sharper look. | Real-life footage, AI-generated video, general use. |
| `smooth` | Removes noise. Softer, calmer look. | Grainy or noisy video. |
| `anime` | Keeps clean lines and flat colors. | Cartoons and anime. |
| `copy` | **No AI at all.** Only stretches the picture. | Testing, or just changing size fast. |

Which scales each style supports:

| Style | Scale 1 | Scale 2 | Scale 3 | Scale 4 |
| --- | --- | --- | --- | --- |
| `detail` | Yes (clean-up only) | Yes | No | Yes |
| `smooth` | Yes (clean-up only) | No | No | Yes |
| `anime` | No | No | No | Yes |
| `copy` | Yes (no change) | Yes (blocky stretch) | Yes (blocky stretch) | Yes (blocky stretch) |

If you pick a pair marked **No**, the job stops right away. The log lists the pairs that do work.

### Scale
How many times bigger the output is. `2` turns a coded 1920×1088 frame into a coded **3840×2176** frame. That is four times the pixels. The name “4K (3840×2160)” is the label Winxvideo shows; the encoder does not crop 2176 back to 2160. 2176 is the 16-pixel-aligned height (1088×2), so the picture is larger than the source, not smaller.

- `1` keeps the size. The AI only cleans the picture.
- `2` and `4` make it bigger. At High Quality, bigger means **slower** and a **bigger file**.
- `3` is command-line only, and only with `--style copy`.
- **With `copy` / No AI the picture is just stretched (nearest-neighbor).** It looks blocky and has no AI.

### Tile
The AI can't always handle a whole frame at once. It would run out of graphics memory. So the frame is cut into **square pieces**. Each piece is enhanced alone, then put back together.

- Default is `768` pixels.
- **Bigger number:** faster, uses more memory.
- **Smaller number:** slower, uses less memory. Try `512` or `384` if you get memory errors.
- The tile is never bigger than the frame. It is rounded up to a multiple of 8.
- Pieces overlap by 16 pixels. They are simply placed side by side, **not blended**. You might see a faint seam in rare cases.

### Backend
Which engine runs the AI model.

| Option | In simple words |
| --- | --- |
| `auto` | **Recommended.** Picks ONNX Runtime when it is installed. |
| `onnx` | Uses **ONNX Runtime with DirectML**. It runs on your GPU (NVIDIA, AMD or Intel). It falls back to CUDA, then CPU, if DirectML is missing. |
| `openvino` | Uses **Intel OpenVINO**. Best for Intel chips. Pick the device in the next box. |

- Backend is **ignored with `copy` style**, because there is no AI to run.
- `auto` never picks OpenVINO while ONNX Runtime is installed.
- TensorRT is not in the UI. It is not built.

### OpenVINO (device)
Which Intel hardware OpenVINO should use. **Only matters when Backend is `openvino`.** Otherwise it does nothing.

| Option | In simple words |
| --- | --- |
| `CPU` | Works on any PC. Slowest. Default. |
| `GPU` | Intel graphics. Usually faster than CPU. |
| `NPU` | Intel AI chip. Low power. Needs a supported Intel CPU. |
| `AUTO` | Lets OpenVINO choose. |

- The first tile is slow. OpenVINO prepares ("compiles") the model for that tile size once.
- OpenVINO is **not** installed by `pip`. Unzip the OpenVINO toolkit and set `XRAIENHANCE_OPENVINO` to that folder. Or leave it in `Downloads`, where the app looks by default.

### Start job / Stop
- **Start job** saves your choices to `xrai-job.json` and starts the worker in the background. The window stays responsive.
- **Stop** ends the worker right away. Nothing is saved from a stopped job.
- The log shows these events: `open`, `decoded`, `frame`, `done`, `error`.

### Handy recipes

| Goal | Style | Scale | Encoder | Backend |
| --- | --- | --- | --- | --- |
| Sharper real footage, 2x bigger | `detail` | 2 | `h264_nvenc` | `auto` |
| Clean up noise, same size | `smooth` | 1 | `h264_nvenc` | `auto` |
| Anime to 4x | `anime` | 4 | `hevc_nvenc` | `auto` |
| Test the pipeline quickly (no AI) | `copy` | 2 | `libx264` | `auto` |
| No dedicated GPU, Intel CPU | `detail` | 2 | `libx264` | `openvino` + `CPU` |

### Extra options (job file or command line only)
These are not in the UI.

| Key | What it does |
| --- | --- |
| `model` | Path to any ONNX model. Overrides Style. For example `models/onnx/realesr-general-x4v3.onnx` (faster 4x) or `RealESRGAN_x4plus_anime_6B.onnx` (anime art 4x). The model must take one RGB input. |
| `overlap` | Tile overlap in pixels. Default 16. |
| `codec_id`, `hardware` | Pick the encoder by number instead of by name. |

### Known limits
- **All frames are kept in RAM** before saving. Long or high-resolution videos can use a lot of memory.
- It is **not fast**. Frames are handled one by one and some steps run in plain Python.
- Audio is copied into the MP4, or re-encoded as AAC 128 kbps when copy is refused.
- Frame interpolation and stabilization are in the window. Notes are in `docs/features/`. There is no separate audio-denoise stage.
- QSV and AMF encoders are listed but not tested. They fall back to `libx264` if they fail.
- Output will **not** match Winxvideo AI. The models are different.

---

## Install on Windows

Clone the project, paste the install command, then double-click the shortcut. Later fixes come from `git pull`. There is no separate installer to rebuild.

You need Python 3.14, Git, and FFmpeg (`ffmpeg` and `ffprobe`). The script does not download them. If one is missing it prints the `winget` command and stops.

| Program | If it is missing |
| --- | --- |
| Python 3.14 | `winget install --id Python.Python.3.14 -e` |
| Git | `winget install --id Git.Git -e` |
| FFmpeg | `winget install --id Gyan.FFmpeg -e` |

Close that window and open a new PowerShell after a `winget` install so PATH is fresh.

A clone includes the ONNX models in `models/onnx/`, the original `.pth` weights in `models/weights/`, and the NCNN tools under `tools/`. An enhance job uses the files listed in `models/catalog.json`.

FFmpeg is found in this order: `XRAIENHANCE_FFMPEG`, a build under `tools/ffmpeg-591/` or `tools/ffmpeg/`, then `ffmpeg` on PATH. `ffprobe` has to be next to that `ffmpeg`, on PATH, or in `XRAIENHANCE_FFPROBE`. Two-pass stabilization needs a build that includes the `vidstab` filters. The copy in `tools/ffmpeg-591/` and the Gyan full build both do.

GitHub rejects a normal file over 100 MB. `ffmpeg.exe`, `ffprobe.exe`, and `ffplay.exe` in `tools/ffmpeg-591/` are each about 187 MB, so those three files are stored with Git LFS. The model files are ordinary git files. Install Git LFS once, then use the clone commands below. `git lfs pull` downloads those three programs.

If `git lfs pull` cannot fetch them, install FFmpeg on PATH instead. Close that window, open a new PowerShell, and continue with the install command below.

```powershell
winget install --id Gyan.FFmpeg -e
```

The same build that lives in this repo is also at:

https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-01-31-12-57/ffmpeg-N-122607-g50bcc96a75-win64-gpl.zip

Unzip it so `bin\ffmpeg.exe` and `bin\ffprobe.exe` sit under `tools\ffmpeg-591\`.

### Clone

```powershell
git lfs install
git clone https://github.com/Rohit-Ramesh-code/AI-Video-Image-Upscaler.git
cd AI-Video-Image-Upscaler
git lfs pull
```

### Install

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

That creates `.venv` in this folder, installs `requirements.txt`, checks Python, Git, and FFmpeg, and adds shortcuts. Run it again any time. An existing `.venv` is reused, not deleted.

### Launch

Double-click **XRAI Enhance** on the Desktop or in the Start Menu. The window opens and no console stays open.

From PowerShell, in this folder:

```powershell
.\.venv\Scripts\pythonw.exe apps\xrai-ui.py
```

Use `python.exe` instead of `pythonw.exe` when you want errors printed in the terminal. `launch.vbs` does the same no-console start as the shortcut.

Command line (no UI):

```powershell
.\.venv\Scripts\python.exe -m xraienhance --input in.mp4 --output out.mp4 --style detail --scale 2 --tile 768 --encoder h264_nvenc --backend auto
# or with a job file written by the UI
.\.venv\Scripts\python.exe -m xraienhance --job xrai-job.json
```

Website jobs are accepted while the XRAI Enhance window is open. Leave the app running in the background. It listens on `0.0.0.0` port 8765. Closing the window stops listening and cancels a website job that is still enhancing. A local RUN and a website job share one enhance, so each waits until the other finishes.

Set `XRAIENHANCE_API_TOKEN` to require `Authorization: Bearer`. Leave it empty for the same open local use as the CLI. `XRAIENHANCE_API_HOST` and `XRAIENHANCE_API_PORT` override the listen address. The router machine has to be able to reach that port. Do not also run the standalone server while the app is open; both want port 8765. The standalone server is only for a session with no window:

```powershell
.\.venv\Scripts\python.exe -m xraienhance.job_api --host 0.0.0.0 --port 8765
```

`GET /health` checks the process. `POST /v1/jobs` takes a multipart `video` file and an optional `settings` JSON object with the same fields the window saves (model, scale, resolution or enhance, deinterlace, interpolation, stabilization, export, trim). `GET /v1/jobs/{id}` returns status. `GET /v1/jobs/{id}/output` returns the finished video. `POST /v1/jobs/{id}/cancel` stops a job. The API runs one job at a time and does not replace `xrai-job.json`.

Self-check (no video needed):

```powershell
.\.venv\Scripts\python.exe -m xraienhance.selfcheck
```

### Update

Double-click **Update XRAI Enhance** in the Start Menu, or run this in the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\update.ps1
```

That is `git pull --ff-only` plus a refresh of the packages in `.venv`. If you move the folder, run `install.ps1` again so the shortcuts point at the new path.

### Remove the shortcuts

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall.ps1
```

That deletes the Desktop and Start Menu shortcuts only. The folder and `.venv` stay. Delete the folder when you want the app gone.

---

## Tech stack

| Layer | Tool | Why |
| --- | --- | --- |
| Language | **Python 3.14** | Fast to build and change. |
| UI | **Tkinter / ttk** | Ships with Python. No extra install. |
| Video decode and encode | **FFmpeg** (`N-122607` GPL win64 build) | Reads almost any video. Has NVENC, QSV, AMF and x264. |
| AI runtime (default) | **ONNX Runtime DirectML** `1.24.4` | Runs on any DirectX 12 GPU. |
| AI runtime (Intel) | **OpenVINO** `2026.4.1` toolkit | Runs on Intel CPU, GPU and NPU. |
| Math | **NumPy** `>=2.5` | Fast pixel conversion. |
| Model files | **ONNX** | One format that works in both runtimes. |

`requirements.txt` has only `onnxruntime-directml==1.24.4` and `numpy>=2.5`.

### How the pieces fit

The UI and the worker are **two separate processes**. If the GPU driver crashes, the UI stays alive.

```mermaid
flowchart LR
  UI[UI - Tkinter] -- writes --> Job[xrai-job.json]
  UI -- starts --> W[Worker]
  Job --> W
  W -- progress JSON on stderr --> UI
  W --> D[FFmpeg decode to RGB24]
  D --> T[Cut into tiles]
  T --> I[Backend: ONNX or OpenVINO]
  I --> P[Paste tiles back]
  P --> E[FFmpeg encode]
  E --> O[Output MP4]
```

For each frame:
1. FFmpeg decodes it to raw RGB.
2. The frame is cut into square tiles.
3. Each tile becomes a float tensor (`NCHW`, values `0..1`).
4. The model runs. The output goes back to bytes.
5. Tiles are pasted onto a bigger canvas.
6. All frames go to FFmpeg, which encodes them.

### Models

These are **open-weight substitutes**. They have their own licenses. They are **not** Winxvideo AI models.

| Style | Scale | Model | License | Does what |
| --- | --- | --- | --- | --- |
| `detail` | 1 | SCUNet color real GAN | MIT | Denoise, keeps detail. |
| `detail` | 2 | Real-ESRGAN x2plus | BSD-3 | General 2x upscale. |
| `detail` | 4 | Real-ESRGAN x4plus | BSD-3 | General 4x upscale. |
| `smooth` | 1 | SCUNet color real PSNR | MIT | Denoise, smoother look. |
| `smooth` | 4 | Real-ESRGAN general WDN x4v3 | BSD-3 | 4x with stronger noise removal. |
| `anime` | 4 | Real-ESRGAN anime video v3 | BSD-3 | 4x for anime video. |
| (via `model`) | 4 | Real-ESRGAN general x4v3 | BSD-3 | Faster general 4x. |
| (via `model`) | 4 | Real-ESRGAN x4plus anime 6B | BSD-3 | 4x for anime art. |

**Not runnable yet**
- `rife_v426_x2.onnx` is a frame-interpolation model. It needs two input frames. The single-frame runner can't use it.
- `cugan_up{2,3,4}x-denoise3x.onnx` (Real-CUGAN) are rejected by ONNX Runtime 1.24 (`ReduceMean` axes).

The ONNX files are in `models/onnx/`. The `.pth` files in `models/weights/` are the original PyTorch weights. Checksums and upstream sources are in [`models/catalog.json`](models/catalog.json).

---

## Reverse engineering

**Target:** the Winxvideo AI install from Digiarty (`C:\Program Files (x86)\Digiarty\Winxvideo AI`). Only the files on this PC were studied.

**Tools:** REA (an MCP reverse-engineering toolkit) and **Ghidra 12.1.4**.

**What was learned**

| Area | Finding |
| --- | --- |
| UI | A **Qt 5 Widgets** app (`Winxvideo AI.exe`). Not Electron. |
| Worker | A separate `aiproc.exe`. The UI starts it with `QProcess`. They talk through a JSON file and stderr. |
| AI core | `DgAIModules.dll` holds the products: super resolution, frame insertion, stabilizer, image restoration, audio. |
| Video I/O | **FFmpeg 6** libraries. The worker does the encoding. |
| Backends | ONNX Runtime + DirectML, TensorRT, OpenVINO and NCNN. `ImageAI::Init` names them in the order TensorRT, ONNX, OpenVINO. |
| Models | Chosen by **style**, **scale** and **tile or resolution**. Tiles of 256 to 768 are catalogued. |
| Color | `RGBA2RGB` makes packed RGB24 and premultiplies by alpha. |
| Encoders | `h264`/`hevc` with `nvenc`, `qsv`, `amf`. Also `prores` and `libsvtav1`. |
| Tile size | `setTileSize` only stores an integer. |

**What was reused here:** the *ideas* only. These are the two-process split, the style/scale/tile/backend/encoder knobs, the backend order, the encoder names, and the packed-RGB handoff.

**What was not copied:** no code, no decompiled routines, no model files, no weights. Licensing and DRM were not looked at.

**Still unknown** (see `XRAIENHANCE_ARCHITECTURE.md`, section 10)
- What "Zyxt" means. No match was found.
- The exact tile overlap and blend formula.
- The branch that picks one backend for a given GPU.
- The exact JSON schema the UI gives `aiproc.exe`.
- Whether stabilization uses a model.

The formal REA obligation ledger is still **open**. It needs native-ABI fixtures that were not built. The decompiler notes are in `XRAIENHANCE_OBLIGATION_UPDATE.json`.

---

## Project layout

```text
install.ps1                 create .venv, install packages, add shortcuts
update.ps1                  git pull and refresh packages
uninstall.ps1               remove Desktop and Start Menu shortcuts
launch.vbs                  open the UI with no console window
apps/
  xrai-ui.py              start the desktop UI
  xrai-worker.py          start the worker from the command line
xraienhance/
  ui.py                   Tkinter form
  worker.py               job runner: decode, tile, infer, encode
  job_api.py              HTTP job API; the desktop app starts it while the window is open
  infer.py                ONNX Runtime and OpenVINO backends
  ffmpeg_io.py            FFmpeg probe, decode, encode, encoder fallback
  tiles.py                tile math, cut and paste
  color.py                RGB <-> float tensor conversion
  catalog.py              picks a model by style and scale
  contracts.py            encoder names and constants from Ghidra
  super_resolution.py     scale, deinterlace, and GPU choice
  frame_interpolation.py  2x-5x interpolation, RIFE or ffmpeg fallback
  stabilization.py        ffmpeg vidstab or deshake
  player_logic.py         timeline and trim decisions
  preview_decode.py       small preview frames
  win_drop.py             Explorer file drop onto the window
  selfcheck.py            quick tests, no video needed
docs/features/            notes for the newer stages
models/
  catalog.json            model list, licenses, checksums
  onnx/                   ONNX models (included in git)
  weights/                original .pth weights (included in git)
tools/                    NCNN tools, plus FFmpeg (the three large exe files use Git LFS)
XRAIENHANCE_ARCHITECTURE.md        full reverse-engineering notes
XRAIENHANCE_OBLIGATION_LEDGER.json REA ledger (open)
XRAIENHANCE_OBLIGATION_UPDATE.json Ghidra follow-up answers
rea-winxvideo-evidence.json        raw evidence bundle
```

Environment variables: `XRAIENHANCE_FFMPEG`, `XRAIENHANCE_FFPROBE`, `XRAIENHANCE_OPENVINO`.

## License note

Our code is original. Each model keeps its own license (MIT or BSD-3, see the table above). FFmpeg here is a GPL build. Winxvideo AI belongs to Digiarty. This project is not affiliated with it.
