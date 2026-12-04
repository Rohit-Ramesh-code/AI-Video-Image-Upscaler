# Export

The RUN button writes `xrai-job.json` and starts the worker. The final file uses the Export Settings column. Earlier stages write temporary videos; only the last step applies these knobs.

## Stage order

1. **Deinterlace** — ffmpeg `yadif=mode=0:parity=auto:deint=0`, before any upscale. `Auto` runs only when ffprobe reports an interlaced field order (`tt`, `bb`, `tb`, `bt`). `Off` skips. `Force` always inserts that graph. Older jobs may still say `yadif` (same as Force) or `bob` (yadif mode 1).
2. **Stabilize** — `xraienhance.stabilization.stabilize`, when the section is checked and the module imports. Otherwise the worker logs `stabilization skipped: ...` and continues.
3. **Interpolate** — `xraienhance.frame_interpolation.interpolate`, same rule. This runs after stabilization because it changes the frame count, and before super resolution.
4. **Super resolution** — the existing tile and model loop when Super Resolution is checked. The model runs at Scale `2`, `3`, or `4`. In Resolution mode the export then scales those frames to the chosen width and height. Keep Original Color keeps the source chroma and takes luminance from the model. Uncheck Super Resolution and the worker scales with ffmpeg and does not load a model.
5. **Export** — mux with the codec, audio mode, container, quality, and GOP below.

## Fields

| Control | Job field | Default | What RUN does |
| --- | --- | --- | --- |
| Video Codec | `export.video_codec` plus top-level `encoder` | H264 | NVIDIA → `h264_nvenc` / `hevc_nvenc`. Intel → QSV. AMD → AMF. Anything else → `libx264`, `libx265`, or `libsvtav1`. AV1 is `libsvtav1`. |
| Audio Codec | `export.audio` | Passthrough | `passthrough` copies the original audio, then AAC 128 kbps / 44.1 kHz / stereo if the container refuses it. `AAC` encodes AAC immediately. |
| Format | `export.format` and the output suffix | MP4 | `mp4`, `mkv`, or `mov`. |
| Quality Level | `export.quality` and top-level `quality` | High | `fast`, `medium`, `high`, or `lossless`. High is NVENC CQ 21 or libx264 CRF 19. The High Quality Mode and Fast Mode boxes stay in sync with this list. |
| GOP | `export.gop` | 30 | Written as `-g` at every resolution. Omitting GOP keeps the older 4K profile of 250. |
| Output Folder | `export.folder` | `Videos\XRAI Enhance` under the user profile, or the home folder if Videos is missing | The file name is `<stem>-xrai.<format>`. |

The GPU row chooses the encoder family from the adapter name. Inference still uses the DirectML default adapter.

Deinterlacing is `auto`, `off`, `yadif`, or `bob`.

Super resolution stores `enabled`, `style`, `high_quality`, `fast`, `scale_mode` (`resolution` or `enhance`), `scale`, `target_width`, `target_height`, and `keep_original_color`. Display names are Gen Detail v3 (`detail`), Real Smooth v2 (`smooth`), Anime (`anime`), and No AI (`copy`). Those names label the open-weight catalog; they are not commercial model files.

Frame interpolation stores `enabled` (default off), `factor` 2–5, `slow_motion`, and `skip_scene_changes` (default on).

Stabilization stores `enabled` (default off), `mode`, `preset`, `border_color`, `crop_type`, `crop_ratio` (0–100, default 10), and `analysis_path` when Analyze has produced one. Labels match `docs/features/stabilization.md`: Two Pass (Recommended), Best Stability, Default, Dynamic (Auto).

Apply to All stays disabled until two clips are in the strip. After it is clicked, RUN processes every clip with the current settings. One clip runs only the selected clip.
