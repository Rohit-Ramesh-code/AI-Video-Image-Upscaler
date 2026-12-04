# Super resolution, deinterlace, color, and GPU

The panel controls below are implemented on the open-weight models already in `models/catalog.json`. No Winxvideo AI weights, icons, or decompiled routines are in this repo.

## Gap list

Already present before this pass:

- Style and scale selection (`detail` / `smooth` / `anime`, scales 1, 2, and 4) through `catalog.resolve_onnx`
- High and fast encoder presets in `contracts.encoder_args` (NVENC CQ 21 / preset slow versus preset fast)
- ONNX Runtime provider order DirectML, then CUDA, then CPU
- Packed RGB tiling, overlap, and encode
- A later shell already drew GPU, deinterlace, super-resolution, resolution presets, High Quality, Fast, Keep Original Color, and Revert. Several of those controls did not change the model, the tile, or the filter.

Added in this pass:

- `list_gpus()` reads DXGI adapters (WMI if DXGI is unavailable) and always adds CPU. The default is the NVIDIA adapter with the most dedicated memory, otherwise the largest hardware GPU, otherwise CPU. The RTX 5080 name is not hardcoded.
- Deinterlace `off` / `auto` / `force` in the ffmpeg path before upscale. The filter is the one string found in `aiproc.exe` and `Winxvideo AI.exe`.
- `SuperResolutionSettings` with enable, model id, high quality, fast, scale **or** target resolution, keep-original-color, and `revert_defaults()`.
- Scale 2, 3, and 4. There is no runnable 3x ONNX file, so 3x runs a 4x network and resizes.
- Resolution mode aspect-fits inside the preset and pads. Scale mode (Enhance Video) multiplies width and height. The two modes do not apply at the same time.
- Keep Original Color replaces enhanced chroma with source chroma (BT.601). The network still runs.
- High Quality and Fast change tile size, overlap, denoise strength, the 4x model file, and an fp16/TF32 request. They are not stored as unused booleans.

## What the install showed

These are behavior notes from the installed files, not copied code.

| Observation | Where |
| --- | --- |
| Labels `Gen Detail v2`, `Gen Detail v3`, `Real Smooth v2`, `Real Smooth v3`, `Zyxt`, `Enhance Video(1x)`, `Enhance Image(1x)` | `Winxvideo AI.exe` string table next to `AI/ModelVersion2` |
| Video presets `480P (720 X 480)`, `720P (1280 X 720)`, `1080P (1920 X 1080)`, `2K (2560 X 1440)`, `4K (3840 X 2160)` | Same string table. Square `1K`/`2K`/`4K`/`8K` sizes in that blob are image presets and are not wired here. |
| English UI also says `Deinterlacing`, `Auto`, `Off`, `GPU`, `Keep Original Color`, `High Quality Mode`, `Fast Mode`, `Scale` | `translation\en.qm` |
| Helper stored for the detail control: more detail, clarity, sharpness, deblur, denoise, skin and hair, GAN | `en.qm`, context `DgSuperResolutionParam` |
| Helper stored for the smooth control calls it a diffusion model | `en.qm`. This project has no diffusion weights. Smooth maps to WDN and SCUNet PSNR. |
| One deinterlace graph: `yadif=mode=0:parity=auto:deint=0` on `DeinterlaceFilterTool`, separate from `DgScaleFilterTool` (`scale=%d:%d`) and from `DgAISuperResolution` | `aiproc.exe` and `Winxvideo AI.exe` |
| `Off` and `Auto` sit on `DgCommonParamWidget` with `Deinterlacing`. No `Force` label was in that table. | `en.qm` |
| `hardware3.txt` on this PC names NVIDIA GeForce RTX 5080 and also an Intel CPU and NPU | User AppData cache, not a hardcoded device list |
| REA `search_strings` on `Winxvideo AI.exe` (sha256 `49e81f2bc3c7e229a4b47bc787bf36a55907da23428f175fe432a9afb59ced54`) returned `provider_timeout` at the 330000 ms Ghidra startup deadline. The deadline was raised to 900000 ms for the next import. The option names and the yadif graph above were read from the shipped files after that timeout. | REA session on the installed exe |

Processing order used here, matching those separate tools:

1. Probe, including `field_order`.
2. Deinterlace with ffmpeg when the mode is not off. This is a file stage before stabilization, interpolation, and super-resolution.
3. Optional 1x denoise blend when High Quality asks for it.
4. Super-resolution tiles.
5. Resize to the scale-mode size or the aspect-fit size.
6. If Keep Original Color is on, put source chroma back on the enhanced luma.
7. Pad to the preset when resolution mode does not fill it.
8. Encode.

`auto` inserts the yadif graph only when `field_order` is `tt`, `bb`, `tb`, or `bt`. Progressive and unknown are left alone. `force` always inserts it. `yadif` in an older job is an alias of `force`. `bob` (`yadif` mode 1) is still accepted for an older job and was not the string in the super-resolution tool.

## Model mapping

| UI id | Label | Product label it stands in for | High Quality file | Fast Mode file |
| --- | --- | --- | --- | --- |
| `detail` | Detail GAN | Gen Detail v3 | Real-ESRGAN x2plus at 2x, x4plus at 4x, SCUNet GAN at 1x | Same 2x file. At 4x, `realesr-general-x4v3` |
| `smooth` | Smooth denoise | Real Smooth v3 | SCUNet PSNR at 1x, `realesr-general-wdn-x4v3` when enlarging | `realesr-general-x4v3` when enlarging |
| `anime` | Anime | Anime | `realesr-animevideov3` (4x only) | Same file. Fast still changes tile, overlap, and the fp16 request |
| `general` | General fast | Fast 4x variant | `realesr-general-x4v3` | Same file |

`Zyxt` is a name in the executable. There is no open-weight stand-in, so it is not a menu entry.

There is no separate fp16 copy of these ONNX files. They are FP32. Fast Mode sets `fp16=True` on the plan. If CUDA is an available ONNX provider, that request puts CUDA first with `use_tf32=1` and the reported precision is `tf32`. DirectML has no fp16 switch, so a DirectML run stays `fp32`. Tile, overlap, denoise, and the 4x file still change.

| High Quality | Fast | Tile | Overlap | Denoise blend | fp16 request | 4x variant |
| --- | --- | --- | --- | --- | --- | --- |
| on | off | 512 | 32 | 0.35, SCUNet before the upscale | no | heavier GAN / WDN |
| off | on | 1024 | 8 | 0 | yes | lighter general network when one exists |
| on | on | 768 | 16 | 0.35 | yes | lighter network, denoise kept |
| off | off | 768 | 16 | 0 | no | heavier network |

The shell's High Quality and Fast checkboxes clear each other and also follow Export quality. The settings object itself allows both to be true, and the table above is what the worker runs.

Scale 3 and any resolution factor above 2 use the 4x network, then a bilinear resize to the requested size. A factor of 2 or less uses Real-ESRGAN x2plus for Detail when not in Fast Mode.

## Defaults

`SuperResolutionSettings()` and `revert_defaults()`:

| Field | Default |
| --- | --- |
| `enabled` | `True` |
| `model_id` | `detail` |
| `high_quality` | `True` |
| `fast` | `False` |
| `mode` | `resolution` |
| `scale` | `2` (used only when `mode` is `scale`) |
| `target_width`, `target_height` | `1920`, `1080` |
| `keep_original_color` | `False` |
| `deinterlace` | `auto` |
| `gpu_index` | `None`, meaning `default_gpu_index()` at run time |

Resolution presets: 480P 720x480, 720P 1280x720, 1080P 1920x1080, 2K 2560x1440, 4K 3840x2160.

## Signatures

```python
def list_gpus() -> list[dict]:
    """Each dict: index, name, vendor, kind, default, dedicated_bytes.
    index is the DXGI adapter index, or -1 for CPU.
    """

def default_gpu_index() -> int: ...

def gpu_index_for_name(name: str) -> int | None: ...

def list_models() -> list[dict]:
    """Each dict: id, label, maps_from, description."""

def deinterlace_filter(mode: str, field_order: str | None) -> str | None: ...

def deinterlace_vf(mode: str, field_order: str | None, width: int, height: int) -> tuple[str | None, int, int]:
    """Filter for ffmpeg, and the RGB size decode will emit."""

def deinterlace_file(source: Path, dest: Path, mode: str) -> str | None:
    """In xraienhance.ffmpeg_io. Writes the deinterlaced file or returns None."""

class SuperResolutionSettings:
    enabled: bool
    model_id: str
    high_quality: bool
    fast: bool
    mode: str                 # "resolution" or "scale"
    scale: int                # 1, 2, 3, or 4. The panel offers 2, 3, 4.
    target_width: int
    target_height: int
    keep_original_color: bool
    deinterlace: str          # "off", "auto", or "force"
    gpu_index: int | None
    def revert_defaults(self) -> None: ...
    def to_dict(self) -> dict: ...
    @classmethod
    def from_dict(cls, payload: dict) -> SuperResolutionSettings: ...

def settings_from_job(job: dict) -> SuperResolutionSettings:
    """Also accepts the UI keys scale_mode=enhance|resolution and style."""

def build_plan(settings: SuperResolutionSettings, src_width: int, src_height: int) -> SuperResPlan: ...

def preserve_source_chroma(source: bytes, src_width: int, src_height: int, enhanced: bytes, dst_width: int, dst_height: int) -> bytes:
    """In xraienhance.color. Enhanced Y, source Cb/Cr."""

def resize_rgb(rgb: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int) -> bytes: ...
def pad_rgb(rgb: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int) -> bytes: ...
```

`run_tile(..., gpu_index: int | None = None, fp16: bool = False) -> tuple[bytes, str]` passes the selected adapter into ONNX Runtime. A negative index forces CPU.

The worker reads `job["super_resolution"]` plus `job["deinterlace"]` and `job["gpu_index"]`. Deinterlace runs before stabilization, interpolation, and the upscale.
