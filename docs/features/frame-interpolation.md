# Frame interpolation

Clean-room frame interpolation for xrai. It multiplies the frame rate by 2, 3, 4, or 5, can keep those frames as slow motion, and can refuse to blend across a hard cut.

This is original pipeline code. It does not ship Winxvideo AI weights, decompiled source, or branded assets. The neural path loads the RIFE v4.6 model already stored under `tools/rife/` (MIT, nihui `rife-ncnn-vulkan`).

## What the commercial app does

Observed from the installed Winxvideo AI build (strings, Qt `en.qm` text, export names, and the `models/film` header). Ghidra did not finish importing `Winxvideo AI.exe` within its 330s startup limit, so this is not a decompilation.

| Control | Observed behavior |
| --- | --- |
| Section | Title **Frame Interpolation**, with an enable flag (`DgInterpolationParam`, log line `isEnabled`). |
| Set FPS | Buttons `btn2X` `btn3X` `btn4X` `btn5X`. `en.qm` source strings are `2X` `3X` `4X` `5X` and `Set FPS`. The same context also carries the label `FPS Multiple`. |
| Slow Motion | `btnSlowMotion` / `on_btnSlowMotion_clicked`. Source strings `Slow Motion` and `Slow Down`. Worker token `SlowMotion`. |
| Skip scene changes | Source string `Skip Scene Changes` (`BtnSkip`, `skipTransitionsLabel`). Tooltip: when enabled, detect scene changes and stop interpolating across them so the blend does not ghost. A higher threshold treats more pairs as cuts and interpolates fewer gaps. |
| Model | Worker looks for `./models/film`. On disk that is `flownet.p` / `flownet.m`: NCNN magic `7767517`, inputs `in0` `in1` `in2`, output `out0`, custom op `rife.Warp`. Those two files are byte-identical to the open `rife-v4.6` `flownet.param` / `flownet.bin` already in `tools/rife/` (SHA-256 `28df14d5…` and `f334ed22…`). The pipeline loads the open copy, not the install copy. |
| Pull model | `DgAIInsertFrame::process(AVFrame*)`, `getNextFrame`, `currentStep` (float timestep), `currentPts`, `initStep`, `stop`. `insertFrameProcessing` is its own product call, on a worker thread (`insertFrameWorkThread`), with `InsertFrameGpuIndex`. |
| Audio | Export copy says interpolated video keeps audio and subtitles. That matches a same-duration FPS increase. |

`slotSetCurrentInsertFrameParam(int, int)` takes two integers. Which integer is the multiple, and which is the scene threshold, was not decompiled.

Practical job order for the shell, from the existing architecture note: stabilization, then interpolation, then super-resolution. Interpolation changes the frame count, so it has to run before a per-frame upscaler.

## xrai behavior

```python
from xraienhance.frame_interpolation import interpolate

interpolate(
    input_path,
    output_path,
    factor=2,
    slow_motion=False,
    skip_scene_changes=True,
    progress_cb=None,
)
```

`factor` is `2`, `3`, `4`, or `5`. Defaults match the inner controls: **2X, slow motion off, skip scene changes on**. The section enable checkbox stays in the UI. When it is off, do not call `interpolate`.

| Mode | Pictures | Output frame rate | Duration |
| --- | --- | --- | --- |
| `slow_motion=False` | `factor` pictures per input frame | `input_fps * factor` | unchanged |
| `slow_motion=True` | the same pictures | stays at the input frame rate | `duration * factor` |

Frame count target is `input_frames * factor`. That is what makes those two duration rules true.

### Scene cuts

A gap is a hard cut when the mean absolute RGB difference, divided by 255, is at least **0.30**. `skip_scene_changes=True` does not synthesize a frame from both sides of that gap. The shot before the cut and the shot after it are interpolated separately, then concatenated, so the join stays a cut.

`skip_scene_changes=False` interpolates every gap, including cuts.

The commercial threshold slider is not a separate xrai control. The checkbox uses this fixed 0.30 floor. Their tooltip's "higher value" means "more pairs count as cuts", which is the opposite direction from a difference floor. We do not expose that slider.

### Engines

1. **RIFE v4.6** through `tools/rife/.../rife-ncnn-vulkan.exe` and `-m rife-v4.6`. `-n` is the target frame count (`shot_frames * factor`). GPU id `0` (this machine: RTX 5080 Vulkan). If that process fails, the same command is retried with `-g -1` (CPU). Shots of one frame are repeated, not sent to the model. Heights at or above 1080p pass `-u` (UHD mode).
2. **ffmpeg `minterpolate`** if the RIFE executable or model is missing, or both RIFE runs fail. `mi_mode=mci`, `mc_mode=aobmc`. Skip on uses `scd=fdiff` and `scd_threshold=10` (the filter default). Skip off uses `scd=none`. Slow motion multiplies timestamps with `setpts=factor*PTS` and writes the original frame rate.

The catalog ONNX `rife_v426_x2.onnx` is midpoint-only (`img0`, `img1` → `middle`). It cannot place a 1/3 or 1/5 timestep, so this feature does not call it.

### Audio

| Mode | Policy |
| --- | --- |
| No audio stream | Video only. |
| Slow motion off | Stream copy. If the container rejects the codec, re-encode AAC, 128 kbps, 44100 Hz, stereo, same as `ffmpeg_io`. |
| Slow motion on | Stretch so the sound lasts `factor` times longer and stays lined up with the picture. **First choice:** ffmpeg `rubberband=tempo=1/factor:pitch=1` (this GPL build has the `rubberband` filter; pitch stays put, so the track slows without shifting pitch). **If rubberband fails at runtime:** a chain of `atempo` filters, each stage inside `[0.5, 2.0]`, product `1/factor`. |

Same-duration exports use `-shortest`, matching the rest of the pipeline. Slow motion does not: `-shortest` would stop on the original audio and drop the new pictures. The stretched track is padded or trimmed to the video duration (`apad`, then `atrim`). Subtitles are not rewritten.

### Encode

Video is H.264. Try `h264_nvenc` (fast, VBR CQ 21), then `libx264` (veryfast, CRF 18). Interpolation cost is the synthesized frames; this does not reuse the super-resolution "slow" preset.

### Progress

`progress_cb` receives one dict per event, same idea as the worker's stderr events:

- `open` — input size, fps, factor, flags, target fps
- `detect` — input frame count and cut count
- `synthesize` — `engine` is `rife` or `minterpolate`
- `encode` — encoder name
- `done` — output path, frame count, `engine`, `audio` (`copy`, `aac`, `rubberband`, `atempo`, or `none`)

## UI shell wiring

Do not call this until the Frame Interpolation checkbox is on. Suggested job fields:

```json
{
  "interpolate": {
    "enabled": false,
    "factor": 2,
    "slow_motion": false,
    "skip_scene_changes": true
  }
}
```

| Widget | Default |
| --- | --- |
| Frame Interpolation enable | off |
| Set FPS | 2X |
| Slow Motion | off |
| Skip Scene Changes | on |

Run order when several features are enabled: stabilization, then `interpolate`, then super-resolution. Pass the interpolation output into the next stage. Map `2X`…`5X` to `factor` 2…5.

```python
from xraienhance.frame_interpolation import interpolate

interpolate(
    job["input"],
    interpolated_path,
    factor=int(block["factor"]),
    slow_motion=bool(block["slow_motion"]),
    skip_scene_changes=bool(block["skip_scene_changes"]),
    progress_cb=progress,
)
```
