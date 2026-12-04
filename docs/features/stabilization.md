# Stabilization

Clean-room video stabilization for xrai. The controls match the Stabilization section in Winxvideo AI. The motion math is ffmpeg `vidstab` (two pass) and `deshake` (one pass). No Winxvideo weights, models, or decompiled routines are used.

The screenshot shows the section checkbox **clear**, with these values already filled in. The UI shell must display exactly these defaults:

| Control | Default shown |
| --- | --- |
| Section | Stabilization |
| Section checkbox | clear (off) |
| Mode | Two Pass (Recommended) |
| Preset | Best Stability |
| Border Color | Default |
| Crop Type | Dynamic (Auto) |
| Crop Ratio | 10 |

`analyze()` and `stabilize()` use the same defaults when a keyword is omitted.

## What was confirmed

Sources, in this order of weight:

- English Qt translation `translation\en.qm`, message context `DgStabParam`.
- The stabilizer string table inside `Winxvideo AI.exe` (labels sitting together: mode, then preset, then border, then crop).
- Exported symbols on `DgAIModules.dll` (export evidence `ev_c3ea5a3efdb4bc497bce6dbfa2e5ffbf8552d11eebcfbca863a38d51d2705774`). The DLL exports a video stabilizer with `needAnalyze`, `onePassProcess`, `twoPassProcess`, trim-ratio getters and setters, a trim-ratio **type** enum, and analyzed-result calls that carry a 9-float array (a 3×3 matrix) plus a timestamp. No stabilizer model file was found.
- A job-record template in the same executable names `twoPass`, `trimRatio`, `trimRatioType`, `borderType`, `radius`, `stdev`, and `feature_detector`.
- Bundled ffmpeg `N-122607` (GPL) reports `vidstabdetect`, `vidstabtransform`, and `deshake`.

Ghidra did not finish importing `Winxvideo AI.exe` inside its 330 second startup limit, so the numeric `radius` / `stdev` / `feature_detector` values for each preset were **not** recovered. The tables below are this project's mapping onto ffmpeg, not a claim that Winxvideo uses those integers.

### Mode

String-table order:

| UI label | Source string in the executable |
| --- | --- |
| One Pass | One-way Stabilizer |
| Two Pass (Recommended) | Double-way Stabilizer |

Selected default: **Two Pass (Recommended)**.

Two Pass is a real two-step ffmpeg path: `vidstabdetect` writes a transform file, then `vidstabtransform` reads that file. One Pass is a single `deshake` graph and does not read the transform file.

### Preset

String-table order, which is the order the shell should list:

| UI label | Source string |
| --- | --- |
| Best Stability | BestStability |
| Fastest | Fastest |
| Balanced | Balanced |
| Minimum Crop | MinCrop |

`Fastest` has no separate English translation (the translation record length is empty), so the label is the word Fastest. Selected default: **Best Stability**.

### Border Color

The section label's source string is `Crop Color`. The UI word is **Border Color**.

Confirmed choices:

| UI label | Source string | One Pass `deshake` edge | Two Pass `vidstabtransform` crop |
| --- | --- | --- | --- |
| Default | Default | `blank` (zeros, which encode as black) | `black` |
| Replicate | Nearest | `clamp` | `keep` |
| Reflect | Reflect | `mirror` | `black` |

Selected default: **Default**.

`Nearest` is the source string; the English translation shown to the user is **Replicate**. List order is uncertain: `Default` is its own string, while `Nearest` and `Reflect` sit immediately after the border label, in that order. A safe shell order is Default, Replicate, Reflect.

vidstab in this ffmpeg build can fill the empty edge with black or it can keep the existing edge (`keep`). It cannot mirror. Two Pass **Reflect** therefore uses the same black fill as Default. One Pass Reflect uses `deshake`'s mirror edge, which is a real reflection. The product's exact border kernel was not decompiled, and it was not shown whether Default is black or some other color. Black is the solid fill this ffmpeg build exposes.

### Crop Type

Nearby source strings, in file order:

| UI label | Source string | `vidstabtransform` `optzoom` | Extra `zoom` |
| --- | --- | --- | --- |
| Fixed (Auto) | Fixed(Auto) | 1 (one static zoom for the whole clip) | 0 |
| Dynamic (Auto) | Dynamic(Auto) | 2 (zoom may change per frame) | 0 |
| Customize | Customize | 0 (no automatic zoom) | the crop-ratio number, as percent |

Selected default: **Dynamic (Auto)**.

The DLL exports both a trim ratio and a separate fixed trim ratio, plus a type enum. That matches a dynamic value, a fixed value, and a third choice. Which enum integer is which label was not recovered. Customize is grouped with the crop-type strings, not with the preset strings.

### Crop Ratio

The screenshot shows **10**. The shell should show the integer 10.

The on-disk `trimRatio` scale (10 versus 0.10) was not recovered. This project treats the control as a **percent from 0 through 100**:

- Shift budget, in pixels: `round(min(width, height) * (crop_ratio / 100) * preset_shift_fraction)`, then clamped to `0..500` because that is `vidstabtransform`'s `maxshift` range. Python's half-even rounding is used.
- Dynamic zoom speed: `crop_ratio / 40`, in percent per frame. **10 → 0.25**, which is vidstab's own default speed, and the filter allows `0..5`.
- Customize zoom: the crop-ratio number itself, in percent (`zoom=10` means zoom in 10%).
- One Pass search radius: `16 * (crop_ratio / 10) * preset_shift_fraction`, rounded to a multiple of 16 and clamped to `0..64`. This ffmpeg build rejects any other `rx` / `ry`. **10** and a shift fraction of 1 give radius **16**, deshake's default. A positive budget that would round to 0 is raised to 16. Crop ratio 20 with fraction 1 gives **32**.

Values outside `0..100` are rejected. The product's spinner minimum and maximum were not recovered.

### Status strings (not dropdown items)

Also in `DgStabParam`: Analyze, Analyzing, Analysis done (source `Analysis completion`), Error, Memory Full (source `Overflowed`).

## Preset to ffmpeg parameters

`shift_fraction` scales the crop-ratio shift budget and the deshake radius. Detect settings are used by `analyze()`. Transform settings are used by Two Pass `stabilize()`, so a preset change between the two calls changes smoothing without redoing the detect file.

| Preset | shakiness | accuracy | stepsize | smoothing | optalgo | interpol | maxangle | shift fraction | deshake block | deshake search |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Best Stability | 10 | 15 | 6 | 48 | opt | bicubic | unlimited (`-1`) | 1.00 | 4 | exhaustive |
| Fastest | 1 | 1 | 12 | 6 | avg | linear | 0.2 rad | 0.50 | 16 | less |
| Balanced | 5 | 9 | 6 | 15 | opt | bilinear | 0.5 rad | 0.75 | 8 | exhaustive |
| Minimum Crop | 4 | 8 | 6 | 10 | gauss | bilinear | 0.05 rad | 0.25 | 8 | exhaustive |

`accuracy` is always greater than or equal to `shakiness`, which this ffmpeg build requires. `smoothing` is the vidstab window argument (the filter uses about `2 * smoothing + 1` frames).

Worked example for the screenshot defaults on a 1920×1080 frame:

- max shift = `round(1080 * 0.10 * 1)` = **108** pixels
- optzoom = **2**
- zoom speed = **0.25**
- crop fill = **black**
- smoothing = **48**

## API

```python
from xraienhance.stabilization import analyze, stabilize

analysis = analyze(input_path, mode="Two Pass (Recommended)", preset="Best Stability")
stabilize(
    input_path,
    output_path,
    mode="Two Pass (Recommended)",
    preset="Best Stability",
    border_color="Default",
    crop_type="Dynamic (Auto)",
    crop_ratio=10,
    analysis_path=analysis,
)
```

- `analyze` runs `vidstabdetect` and returns an `Analysis` (`path`, `mode`, `preset`). The file is ASCII transforms at `{input stem}.xrai-stab.trf` next to the input. That file is the first pass. It can be created before export.
- `stabilize` returns the output path.
- Two Pass with `analysis_path` set reads that file and does **not** write it again. `analysis_path` may be an `Analysis` or a filesystem path. When it is omitted, `stabilize` runs `analyze` first, then the transform.
- One Pass ignores `analysis_path` and runs `deshake` once.
- Odd frame sizes are rounded down to even width and height so `yuv420p` can be encoded.
- Audio is copied from the input. If the container refuses the codec, it is re-encoded as AAC, 128 kbps, 44.1 kHz, stereo, same as the rest of the pipeline. Video is H.264 (`libx264`, CRF 18, `veryfast`).
- `progress_cb`, when set, is called with a float from 0 to 1.

`MODES`, `PRESETS`, `BORDER_COLORS`, and `CROP_TYPES` are the confirmed labels in the list order described above.

## Uncertainties

- Preset integers above are a clean-room map. The product's `radius`, `stdev`, and `feature_detector` numbers were not read out of the binary.
- `AITrimRatioType` ordinals were not read. Crop-type order follows nearby strings, not a decoded switch.
- Border list order, and whether Default is black rather than another color, were not decoded. Two Pass Reflect cannot mirror with this vidstab build.
- Crop-ratio units are assumed to be percent because the control shows 10 and the job field is named `trimRatio`. The spinner's legal range was not recovered; xrai accepts 0 through 100.
- `analyzedScale`, `intervalFrame`, and `needGray` appear on the job record and are not separate controls in the screenshot, so they are not API arguments.
