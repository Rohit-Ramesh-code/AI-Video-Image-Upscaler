# XRAIENHANCE architecture

Clean-room blueprint for a video and image enhancement application. The observations below come from the shipped Winxvideo AI install at `C:\Program Files (x86)\Digiarty\Winxvideo AI`. They describe module boundaries, file formats, and static call surfaces. They are not a license to copy that product's models, weights, or decompiled routines.

XRAIENHANCE should implement the same *kind* of pipeline with its own code and its own models.

## Evidence boundary

| Kind | What was used | What it can prove |
| --- | --- | --- |
| Observed, static | REA `inspect_desktop_application`, `inspect_pe_imports`, `inspect_native_exports` | Directory membership, PE import/export names, SHA-256 of those images |
| Observed, file text | Install JSON catalogs, NCNN `.p` headers, this machine's `config.ini`, `hardware3.txt`, and a startup log | Catalog keys, param-file magic, configured paths, a cached hardware probe |
| Ghidra 12.1.4 decompilation | Targeted `trace_feature`, `trace_call_path`, and `analyze_function` on `aiproc.exe`, `DgAIModules.dll`, and `Winxvideo AI.exe` | The five contracts in section 8. Pseudocode is Ghidra output, not original source, and it was not copied into XRAIENHANCE. |

Ghidra 12.1.4 analyzed those three images after `GHIDRA_INSTALL_DIR` was set. The formal REA ledger file is still **open**: it requires native-ABI fixture and verifier proofs, which this pass did not mint. Section 8 records what the decompiler actually showed.

The session Evidence bundle is `rea-winxvideo-evidence.json` (25 records, 3,717,359 bytes). The fail-closed reconstruction ledger is `XRAIENHANCE_OBLIGATION_LEDGER.json`.

Ledger id: `rol_ee5f9da02f442dd9e79a54f1958150ab9121b56f50e56415cea01e17a21b575e`

Status: **open**. Coverage of the ledger itself is complete. Five obligations are required and none are verified. The install inventory is `implemented` and still lacks a native-ABI fixture and verifier. The four obligations that depend on it are `blocked` until that inventory obligation is verified. The feature call-trace obligation is also `blocked` because no PE disassembler is configured. Licensing and DRM are `out-of-scope` and were not inspected.

## 1. Install inventory

`inspect_desktop_application` examined 5,128 entries and probed 244 files (80,624 header bytes). The directory snapshot SHA-256 is `39100461b307027b14196321f9a1e4fb47d8d56b9cdb1e3a4cf0e30af6a849b6`. That digest covers examined metadata and read ranges, not every file byte. The scanner's framework candidates (Electron, Unity, Unreal, Godot, .NET) were empty. The UI stack is identified from the Qt binaries below, not from that candidate list.

### Processes

| File | Size | SHA-256 | Role from its import or export table |
| --- | --- | --- | --- |
| `Winxvideo AI.exe` | 36,991,448 | `49e81f2bc3c7e229a4b47bc787bf36a55907da23428f175fe432a9afb59ced54` | Qt 5 Widgets UI. Imports `DgAIModules.dll` (93 symbols) and FFmpeg decode (`avformat_open_input`, `av_read_frame`, `avcodec_send_packet`, `avcodec_receive_frame`). Does not import `avcodec_send_frame` or `avcodec_find_encoder`. |
| `aiproc.exe` | 3,533,272 | `fc89c524eebc62488c2702c6fa38157a96fd70e58284249e7257ff808a110d0d` | Qt 5 worker. Imports `DgAIModules.dll` (92 symbols) plus decode and encode: `avcodec_find_encoder_by_name`, `avcodec_get_hw_config`, `avcodec_send_frame`, `avcodec_receive_packet`, `av_interleaved_write_frame`, `av_write_trailer`. |
| `ffmpeg.exe`, `ffprobe.exe`, `mediainfo.exe` | small companions | not hashed here | External media tools beside the linked libav DLLs. |

`Winxvideo AI.exe` does not import `CreateProcessA` or `CreateProcessW`. Section 8 shows it starts `aiproc.exe` with `QProcess` instead.

### UI and media libraries present in the install

- **UI:** Qt 5 (`Qt5Core`, `Qt5Gui`, `Qt5Widgets`, `Qt5Network`, `Qt5Multimedia`, `Qt5OpenGL`, `Qt5Sql`, `Qt5Svg`, `Qt5Xml`, `Qt5WinExtras`) and `platforms\qwindows.dll`. Translation catalogs are `translation\*.qm`. This is a Qt Widgets application, not Electron.
- **Playback helper:** `QtAV1.dll`, `QtAVWidgets1.dll` are on disk. Their import from the main executable was not separately queried.
- **Decode and scale:** FFmpeg 6-era libs `avcodec-60`, `avformat-60`, `avfilter-9`, `avdevice-60`, `avutil-58`, `swscale-7`, `swresample-4`, `postproc-57`.
- **Software encoders and codecs on disk:** `libx264-164`, `libx265`, `libaom`, `libSvtAv1Enc`, `libSvtAv1Dec`, `rav1e`, `libvpx-1`, `libvpl` (Intel oneVPL).
- **Recorder sibling, not the enhancement path:** `obs.dll`, `libobs-d3d11.dll`, `libobs-opengl.dll`, and `rec-data\plugins\*`. The main executable imports `obs.dll` (213 symbols).
- **Image IO used by `aiproc.exe`:** `exiv2.dll`, `heif.dll`, `dy_png16.dll`.

### Compute libraries present in the install

| Piece | Evidence |
| --- | --- |
| ONNX Runtime | `onnxruntime.dll` (20,181,696 bytes, SHA-256 `b264feabb5112b215c764264fe683baffb0632180ea6f6978dc18c83ba892ddd`). Delay-loads `DirectML.dll` ordinal 2, `d3d12.dll`, `dxgi.dll` `CreateDXGIFactory2`, and `dxcore.dll`. |
| DirectML | `DirectML.dll` (18,527,776 bytes) shipped next to ONNX Runtime. |
| TensorRT | `nvinfer.dll` (211,135,528 bytes), `cudart64_110.dll`, `cudart64_12.dll`. `InferenceTensorRT.dll` imports `nvinfer.dll!createInferRuntime_INTERNAL` and CUDA 11 runtime calls `cudaMallocAsync`, `cudaMemcpyAsync`, `cudaStreamCreate`, `cudaSetDevice`. |
| OpenVINO | `openvino.dll` plus CPU, GPU, NPU, hetero, and auto plugins, and `openvino_onnx_frontend.dll`. `InferenceOpenVINO.dll` imports `ov::Core::read_model`, `compile_model`, `CompiledModel::create_infer_request`, `InferRequest::set_input_tensor`, `start_async`, and `wait`. |
| Vulkan | Bundled `vulkan-1.dll`. `DgAIModules.dll` imports `vkCreateInstance`, `vkEnumerateInstanceExtensionProperties`, and `vkGetInstanceProcAddr`. |
| D3D11 | `DgAIModules.dll` imports `D3D11CreateDevice` and `CreateDXGIFactory`. |
| OpenGL | `DgAIModules.dll` imports `wglGetProcAddress`. `opengl32sw.dll` and `libGLESV2.dll` are on disk. |
| OpenMP | `DgAIModules.dll` imports `VCOMP140.DLL`. |
| NCNN | No `ncnn.dll` import. The API still exposes `setNcnnGPUIndex`, `ncnnModelLoadInfo`, and `initOpenCL`. Weight pairs on disk use the NCNN param magic `7767517`. |
| OpenCV | No OpenCV DLL in the install listing. |

`InferenceOnnx.dll`, `InferenceTensorRT.dll`, and `InferenceOpenVINO.dll` are thin backends. Each exports only `InitModule` and `ReleaseModule`. `InferenceOnnx.dll` (78,296 bytes) imports `onnxruntime.dll` by ordinal 1 and also imports `LoadLibraryW` and `GetProcAddress`. `DgAIModules.dll` does not statically import those three backends, ONNX Runtime, or `nvinfer.dll`, so the backend DLL is chosen by a dynamic load that was not traced.

Capability probes shipped beside the app: `NvidiaCheck.exe`, `AMDCheck.exe`, `IntelCheck.exe`, `VulkanCheck.exe`, `OpenCLCheck.exe`, `OpenVINOCheck.exe`, `TensorRTCheck.exe`, `DisplayDrivers.exe`.

## 2. AI module boundary

`DgAIModules.dll` is 20,556,248 bytes, SHA-256 `ae809f87b1848cd27fe7186b110e342f524bb53b69ef71061c40ed3d7326b467`, amd64, 376 exports, 478 imports across 32 DLLs. Import hash `c3136aa655938b251047e5bf0f66400a`.

The export names are the product boundary. XRAIENHANCE can use the same separation without reusing these decorated symbols.

### Products

Each product is a `DgAIProduct` with a parameter object, a result object, `process`, `setParameter`, `getParameter`, and `result`. `DgAIFactory::createProduct` / `createParam` take a C++ `type_info`.

| Class | Job |
| --- | --- |
| `DgAISuperResolution` | Spatial enhancement. `prepare`, `inference(VideoPreprocData)`, `processing`, `processPicture`, `isTileSizeSupport`, `fitScale`, `breakInference`. |
| `DgAIInsertFrame` | Frame insertion. `process(AVFrame*)`, `getNextFrame`, `currentStep`, `currentPts`, `stop`. |
| `DgAIVideoStabilizer` | Stabilization. `needAnalyze`, `onePassProcess`, `twoPassProcess`, `addAnalyzedResult`, `nextAnalyzedResult`, trim-ratio getters and setters. |
| `DgAIImageRestoration` | Still-image path. Face check/fuse, colorization, NCNN and ONNX GPU index setters. |
| `DgAIAudio` | Audio denoise and separation. Separate from the video features below. |
| `DgAIMotionTrack` | Motion track product. Not further identified. |

`DgAIProcessing` is the session object the UI and `aiproc.exe` both import. Relevant methods:

- `processing(AVFrame*, AVFrame**, bool)` and `processing(const char*)`
- `sprtProc`, `stabProc`, `instProc`, `audioProc` — per-feature frame calls returning `ProcError`
- `superResolutionProcessing`, `insertFrameProcessing`, `stabilizerProcessing`
- `videoPrepare(width, height, DgAISuperResolutionParam*) -> VideoPreprocData`
- `setParam(ProcAIType, DgAIParamter*, callback)`, `setSaveParam(SaveConfig)`, `saveVideo`, `savePicture`
- `setTileSize` lives on `DgAISuperResolutionParam`; the processing object also has `setNotifyTileValidCallback`
- `clearGPUCache`, `breakProcessing`, `lock` / `unlock`

Frame pointers in these signatures are FFmpeg `AVFrame`. That is the handoff type between libav and the AI module.

`DgAIModules.dll` itself links `avutil-58` (`av_frame_alloc`, `av_frame_get_buffer`, `av_image_copy_to_buffer`, `av_image_fill_linesizes`) and `swscale-7` (`sws_getContext`, `sws_scale`, `sws_freeContext`). It also links Media Foundation (`MFCreateSourceReaderFromURL`, `MFCreateSinkWriterFromURL`). So the DLL can convert frames with swscale and has a second reader/writer path. Which path a given job uses was not traced.

`DgAIFactory` device setup, imported by both executables: `initEnvironment`, `initOpenCL`, `canUseGPUCompute`, `setGPU`, `getCurrentGPU`, `getDeviceInfo` returning `DgAIVectorWrapper<SupportVkDeviceInfo>`, `releaseEnvironment`.

### Inference facade inside the DLL

`ImageAI` / `IImageAI::Instance` is the model runner:

- `Init(ImageAIPlatform, ModelInfo, paths, flags, MacDeviceType)`
- `LoadModel(ModelSource)` and `LoadModel(bytes, size, int)`
- `GetInputShape` / `GetOutputShape` (unsigned index and `int64` dimension pointers)
- `CalculateTileSize` and `CalculateTileSize_video`, writing a `TilesInfo`
- `DoInference` overloads whose MSVC decoration uses `float*` and `float**` arguments
- `GetModelKey`, `ModelInWidth`, `ModelInHeight`, `ModelScaleRatio`, `ModelStyle`, `Platform`
- `ReleaseModel`

`ModelKey` carries platform, GPU index, style string, scale, and input width/height. `ModelSource` holds a `ModelKey` and a `weak_ptr<ModelFile>`.

Alignment helpers `align2`, `align8`, `align16`, and `align32` are exported. Tile edges are aligned; the exact alignment chosen per model was not traced.

## 3. Feature map

Marketing names were matched only where a file or symbol says so.

| Requested feature | Observed handle | Execution surface |
| --- | --- | --- |
| Gen Detail | Catalog styles `moreDetail`, `VIDEO-MoDetail`, `superVIDEO-MoDetail`. Image filenames contain `moreDetail` and `S2GAN`. | `DgAISuperResolution` plus an ONNX or TensorRT file selected by style, scale, and resolution. |
| Real Smooth | Catalog styles `smooth`, `VIDEO-smooth`. Image filenames contain `aigcsmooth`. | Same super-resolution runner, different catalog key. |
| Anime | Bundled `models\sr_ani\pro\up2x-denoise3x`, `up3x-denoise3x`, and `models\sr_ani\se\up4x-denoise3x` (`.p` + `.m`). | NCNN param/bin pair. No ONNX catalog key named anime was found. |
| Zyxt | No match in `models\**\*.json`, the startup log lines searched, or the exported symbol list. | Unresolved. Likely a UI string inside `Winxvideo AI.exe`, which was not string-searched because no disassembler is configured. |
| Frame interpolation | `DgAIInsertFrame`. Bundled `models\film\flownet.p` / `flownet.m`. | The param file's magic is NCNN `7767517`. It declares three inputs (`in0`, `in1`, `in2`), one output (`out0`), 215 layers, and a custom operator named `rife.Warp`. The folder name is `film`. |
| Stabilization | `DgAIVideoStabilizer` | Analyze pass, then `onePassProcess` or `twoPassProcess`. `nextAnalyzedResult` and `addAnalyzedResult` take `std::array<float, 9>` (a 3×3 matrix) plus a timestamp. No stabilizer model file was identified. |

`models\sr\x4.p` is also NCNN (`7767517`, 72 layers). Its last stages are a `PixelShuffle` with parameter `0=4`, an `Interp` with scales `4` and `4`, and a residual `BinaryOp` into `output`. That is an x4 residual network. The layer list is not repeated here; XRAIENHANCE should train or import its own weights.

Audio denoise is a neighboring product: `deepfilter.dll`, `models\df\dfn30.m` (7,983,136 bytes), `models\df\dfn31.m` (36,359,660 bytes), and `DgAIAudioParam::setDenoiseModelPath`.

## 4. Model catalog and tensors

Two generations of catalogs live under `models\ontr` and `models\ontr\v3`. Each `models.json` lists separate URL groups for image, video, and contrib packs. The v3 file is version `"3.0"`. Those catalogs name download locations. The ONNX and `.engine` files they name are **not** in the install. The user cache configured for this machine is empty:

`config.ini` key `AI/model` = `%AppData%\Digiarty\Winxvideo AI\models`

`AI/ModelVersion2` = `3`. `AI/TileValue` = `1024`. `AI/VideoSize` = `5000*4000`. `AI/PictureSize` = `10000*10000`. `base/useHw` = `true`.

A startup log on this machine looks for a TensorRT 10 runtime under `models\runtime\runtime50\` (`InferenceTensorRT_V10.dll`, `cudart64_110.dll`, `nvinfer_10.dll`), reports those files missing, and then logs `onnxDLL true`. That is one machine's log, not proof that every install prefers ONNX.

`hardware3.txt` on this machine records an NVIDIA GeForce RTX 5080 with H.264 and HEVC decode and encode flags, an OpenVINO CPU device (BF16, FP32, FP16, INT8) and an Intel NPU device (FP16, INT8), and a TensorRT record with `computeCap` 12. Treat that file as a capability cache, not as the encoder implementation.

### How a model is chosen

`models\ontr\v3\video\super_resolution\onnx\config.json` selects by `style` (`superVIDEO-MoDetail`, `VIDEO-MoDetail`, `VIDEO-smooth`) and `scale` (`x1`, `x2`, `x4`). Each entry is a filename plus a 32-hex digest. Video ONNX names in that file include the token `_768`.

`models\ontr\v3\image\super_resolution\onnx\config.json` adds a `resolution` axis: `256x256`, `320x320`, `384x384`, `576x576`, `768x768`. Smooth models are fixed-shape. `moreDetail` entries are named `dynamic`.

TensorRT catalogs (`tensorrt861-rt601`, `rt705`, `rt806`, `rt809`, and `tensorrt1090-rt1200` plus a `-compatible` variant) use the same style and scale keys, and for video they add a long `resolution` list of fixed `WxH` engines, including 720p, 1080p-class sizes padded to multiples such as `1920x1088`, and 4K-class sizes such as `3840x2176` and `4096x2304`. Engine filenames observed in the v3 TensorRT 10.9 / RT 12.0 catalog include `FP16`.

`updateinfo.json` beside each catalog repeats the digest and a second shorter hex token. The second token's meaning was not decoded.

### Tensor contract that is actually known

| Fact | Source | Confidence |
| --- | --- | --- |
| Input and output ranks are queried, not hardcoded in the exported API | `ImageAI::GetInputShape` / `GetOutputShape` take an index and `int64` slots | Symbol decoration |
| Inference buffers in that API are floating point | `DoInference` decorations use `float*` / `float**` | Symbol decoration, not a dumped tensor |
| Video ONNX tiles of 768 and image tiles of 256–768 are catalogued | ONNX `config.json` keys and filenames | File text |
| A user tile of 1024 is configured here | `AI/TileValue` | This machine's ini |
| Spatial scale is `x1`, `x2`, or `x4` | Catalog `scale` arrays and `ModelScaleRatio` | File text and symbol |
| Color conversion exists before or after inference | `DgAIFactory::RGBA2RGB` and `sws_scale` | Symbols. NCHW versus NHWC, and RGB versus YUV at the tensor, are unknown |
| Anime and interpolation weights shipped here are NCNN param/bin pairs | `.p` first line `7767517`, sibling `.m` | File header. `inspect_model_artifact` rejected `flownet.m` because it is not GGUF or safetensors |

XRAIENHANCE should not download or embed those ONNX, engine, or `.m` files. Use permissively licensed weights, and keep the catalog as data: style, scale, tile, backend, filename, content digest.

## 5. Decode, infer, encode

This is a static import graph, not a traced execution.

```mermaid
flowchart LR
  subgraph ui [Winxvideo AI.exe]
    Qt[Qt 5 Widgets]
    DecUI[avformat_open_input / av_read_frame / avcodec_send_packet / avcodec_receive_frame]
  end
  subgraph worker [aiproc.exe]
    Dec[demux and decode]
    Flt[avfilter graph buffersrc to buffersink]
    Enc[avcodec_find_encoder_by_name / send_frame / receive_packet]
    Mux[av_interleaved_write_frame / av_write_trailer]
  end
  subgraph ai [DgAIModules.dll]
    Proc[DgAIProcessing]
    SR[DgAISuperResolution]
    FI[DgAIInsertFrame]
    ST[DgAIVideoStabilizer]
    Run[ImageAI DoInference]
    Sws[sws_scale and AVFrame]
  end
  subgraph backends [Dynamically selected]
    ORT[InferenceOnnx to onnxruntime and DirectML]
    TRT[InferenceTensorRT to nvinfer and CUDA]
    OV[InferenceOpenVINO]
    NCNN[NCNN param and bin via OpenCL or Vulkan]
  end
  Qt --> Proc
  DecUI --> Proc
  Dec --> Proc
  Proc --> SR
  Proc --> FI
  Proc --> ST
  SR --> Sws
  SR --> Run
  FI --> Run
  Run --> ORT
  Run --> TRT
  Run --> OV
  Run --> NCNN
  Proc --> Flt
  Flt --> Enc
  Enc --> Mux
```

Observed order constraints:

1. The UI can demux and decode. Encode symbols (`avcodec_send_frame`, `avcodec_find_encoder`, `avformat` write calls) are on `aiproc.exe`, not on the UI import list that was recovered.
2. Both processes pass `AVFrame*` into `DgAIProcessing`.
3. Super-resolution prepares a `VideoPreprocData`, checks tile support, and calls `ImageAI`.
4. `ImageAI` loads a `ModelSource`, asks the model for shapes, computes tiles, and runs float buffers.
5. Backend DLLs expose `InitModule` / `ReleaseModule`. TensorRT's static CUDA usage is async malloc, memcpy, and a stream. OpenVINO's static usage is read, compile, set tensors, `start_async`, `wait`. ONNX Runtime delay-loads DirectML and D3D12.
6. `aiproc.exe` can name an encoder (`avcodec_find_encoder_by_name`), query hardware configs (`avcodec_get_hw_config`), encode, and mux. An avfilter graph is also linked (`avfilter_graph_parse_ptr`, `av_buffersrc_add_frame`, `av_buffersink_get_frame`).
7. Profile JSON such as `profile\mp4_hevc.json` describes the container choice: codec `hevc`, audio `aac`, GOP 250, bitrate mode `CBR`, frame-rate presets. It does not name `h264_nvenc`, `hevc_qsv`, or `hevc_amf`. Those encoder ids were not found in the import tables. `libvpl.dll` and `obs-amf-test.exe` are on disk, so QSV and AMF are available to some component, but the component that selects them was not identified.

Stabilization is a two-pass transform on `AVFrame` with a 3×3 float matrix, not a catalogued ONNX model. Frame insertion exposes `getNextFrame` and a step value, which fits a model that emits one or more in-between frames from a pair. The bundled three-input NCNN net is the only interpolation weight found in the install.

## 6. Clean-room plan for XRAIENHANCE

Build these modules in this workspace. Do not link `DgAIModules.dll`, do not ship the `.m` / `.onnx` / `.engine` files from the install, and do not copy the NCNN layer lists.

### Processes

- `xraienhance-ui`: Qt 6 Widgets, or another UI. It edits a job description and does not own the GPU context.
- `xraienhance-worker`: one job process. The UI starts it explicitly. The worker owns FFmpeg decode, the inference session, and encode, so a driver reset does not take down the UI.

### Job record

```text
Job
  input path, output path
  features[]: super-resolution | interpolate | stabilize
  style, scale (1|2|4), tile (pixels, default 512 or 768, aligned to 8)
  backend preference: auto | directml | cuda | openvino | cpu
  encode: container, codec, encoder name, bitrate mode, gop, fps
```

`ProcAIType` in the original is an integer enum used as the map key for parameters. XRAIENHANCE should use a named enum with one parameter object per feature, not a shared untyped parameter.

### Media pipeline

1. `avformat_open_input`, `avformat_find_stream_info`, `av_read_frame`.
2. `avcodec_find_decoder` and, when the selected device supports it, a hardware pixel format from `avcodec_get_hw_config`. Download the frame to a CPU or GPU buffer the inference backend can read. swscale converts to planar RGB float.
3. Feature chain, in an order the job record fixes. A practical default is stabilize, then interpolate, then super-resolve, because interpolation and super-resolution change frame count and resolution.
4. Tile the frame with overlap. Run `DoInference` equivalents. Blend overlaps. Notify the UI once a tile is valid.
5. `avcodec_find_encoder_by_name` for the selected encoder (`libx264`, `libx265`, `h264_nvenc`, `hevc_nvenc`, `h264_qsv`, `hevc_qsv`, `h264_amf`, `hevc_amf`, chosen by a capability probe). `avcodec_send_frame` / `avcodec_receive_packet`, then `av_interleaved_write_frame`.

Hardware encode stays behind the encoder name. The capability probe writes a small JSON cache equivalent to `hardware3.txt`: device name, decode flags, encode flags. It does not embed a driver version check into the inference code.

### Inference backends

One interface:

```text
load(path, style, scale, tile) -> ModelHandle
shapes(handle) -> input and output int64 dimensions
run(handle, input float tensor, output float tensor)
release(handle)
```

Implementations:

- **ONNX Runtime + DirectML** as the default Windows GPU path. The shipped `onnxruntime.dll` already delay-loads DirectML and D3D12.
- **ONNX Runtime + CUDA**, or TensorRT, only when an NVIDIA device is present. Keep the engine cache per compute capability the way the install splits `tensorrt861-*` and `tensorrt1090-*`, but generate engines from XRAIENHANCE's own ONNX.
- **OpenVINO** for Intel CPU, GPU, and NPU, using `read_model` / `compile_model` / async infer requests.
- **CPU** fallback. OpenMP or a small thread pool is enough; the original links `VCOMP140`.

NCNN is optional and only worth adding if a chosen open model is published as ncnn param/bin. The original's anime and interpolation weights happen to be in that format.

### Models XRAIENHANCE should own

| Feature | Suggested public family | I/O to match the observed contract |
| --- | --- | --- |
| Detail enhancement | A residual super-resolution network trained or licensed for this project | RGB float in, RGB float out, scales 1, 2, and 4. Fixed tiles at 256, 384, 512, and 768, plus one dynamic model. |
| Smooth enhancement | A second training recipe or a milder residual network | Same tensor contract, different catalog style id. |
| Anime | A line-preserving network at 2×, 3×, and 4× | Separate catalog entries. Do not reuse `sr_ani\*.m`. |
| Interpolation | A two- or three-frame flow network | Two or three RGB inputs, one RGB output, a timestep. The observed net has three inputs and a warp operator; that is a design hint, not a graph to copy. |
| Stabilization | Classical feature tracking and a smoothed 3×3 transform, applied in two passes | No neural weight is required unless a later experiment says otherwise. |

Catalog file, one per backend:

```json
{
  "style": ["detail", "smooth"],
  "scale": ["x1", "x2", "x4"],
  "tile": [256, 384, 512, 768],
  "models": {
    "detail_x2_768": ["detail_x2_768.onnx", "<sha256>"]
  }
}
```

Store downloaded or generated files under the user cache, keyed by the digest, the way `AI/model` points at a roaming `models` directory. Keep the install directory free of weights.

### Suggested workspace layout

```text
apps/ui
apps/worker
media/decode
media/color
media/encode
media/tiles
infer/session
infer/onnx
infer/openvino
infer/catalog
features/super_resolution
features/interpolate
features/stabilize
probe/devices
```

`features/*` depend on `infer/session` and `media/tiles`. They do not include FFmpeg headers except through `media/decode` and `media/encode`. That matches the original split: `DgAIModules.dll` sees `AVFrame` and swscale, while `aiproc.exe` sees mux and encode.

## 8. Ghidra verification of the five open questions

Provider: Ghidra 12.1.4. These are decompiler observations. They do not prove a particular job ran.

### 8.1 How the UI starts `aiproc.exe`

`trace_feature` on `Winxvideo AI.exe` finds one string `aiproc.exe` at `0x140fff028`, referenced from `FUN_140a6cea0` (`0x140a6cea0`). That function is the constructor of `DgProgressOutPutThread` (`..\function\AIProcess\Ui\VPC\Threads\DgProgressOutPutThread.cpp`). Evidence `ev_7d18e4141885ad8609e6238dfdc44ea7049945bce5260148619ae2cb7b210a4c` and `ev_a26214027133c5dcb7605594a7fde65e94bcb986e31e7eacb476d1fd37048f15`.

The constructor:

- Allocates a `QProcess` and stores it on the thread object.
- Assigns the program string `"aiproc.exe"`.
- Copies `QProcessEnvironment::systemEnvironment()` through `QProcess::setProcessEnvironment`.
- Connects `QProcess::finished` and `QProcess::readyReadStandardError`.
- Owns a `QFile`, a `QFileSystemWatcher`, a `QMutex`, and a `QWaitCondition`.
- References the literal `json file is not exists` next to `QFile::exists`.

So the UI channel is a Qt process plus a JSON file and stderr, not a Win32 `CreateProcess` import and not a raw stdin pipe. The exact JSON schema and the `setProgram`/`start` call that consumes the `"aiproc.exe"` string sit later in the same 7,300-unit function and were not fully paged.

Inside `aiproc.exe`, `QProcess::setProgram` is used by `FUN_140062db0` (`0x140062db0`, evidence `ev_cf3642b0be4c5b09d0ba2bde1cc911a1ec488c6993d195a70d4186583ae9f3b4`) to launch `"ffmpeg.exe"`, pass a `QStringList`, `waitForFinished(-1)`, and `readAllStandardOutput` into a `QPixmap`. That is a thumbnail helper, not the UI-to-worker channel. `trace_call_path` backward from `QProcess::setProgram` reaches `main` at `0x1400b6d10` (evidence `ev_8660ff0de21a98298feda7f7d102acbbfd2afc0d318b9e2884be84362a7a9118`).

### 8.2 Tensor layout at `ImageAI::DoInference`

Two exports, both mutex wrappers. Neither divides samples by 255 or reorders channels. Each forwards only the two `unsigned int` dimensions to a backend object at `this+0xa8`:

| Address | Signature | Vtable slot |
| --- | --- | --- |
| `0x180076670` | `(uint, uint, float*, float**, uint64*, uint64*, uint64*)` | `+0x20` |
| `0x180076910` | `(uint, uint, float*, void*, uint, uint, float*)` | `+0x28` |

Evidence `ev_c939ec626a3aa9dc0ffb07a221bd303805a9004094de5c8b2b76d3cf67a7002e` and `ev_64fe7a5af09d1875054cce43d4ee5ab6d9adec3290df7e8be475ec1933c0195e`. If the model string is empty they throw `DoInference Error: Model Released`. Two calls in each body have no resolved destination, so a hidden buffer handoff is still possible.

The color step that *is* decompiled is `DgAIFactory::RGBA2RGB` at `0x18004bae0` (evidence `ev_e50fc3fc0e839d9b78afe3f081aaf8ba1944feac84394d262d44b1e3b58824e8`):

- Pixel format `0x1a` is used as-is. That number is FFmpeg `AV_PIX_FMT_RGBA` (26).
- Any other format is converted with `sws_scale` to format `0x1a`, flag `0x40` (`SWS_BICUBLIN`).
- The output frame format is `2`, which is `AV_PIX_FMT_RGB24`.
- Each pixel is packed RGB, not BGR. Alpha is `byte3 / 255.0`, and R, G, and B are multiplied by that alpha before they are stored as bytes.

So the frame handed onward from this function is packed RGB24 with premultiplied alpha, not an NCHW float tensor. No Ghidra string hit for `NCHW` or `NHWC`. The float conversion that `DoInference`'s signature implies is outside these three functions.

### 8.3 Tile size

`DgAISuperResolutionParam::setTileSize` at `0x18003d670` (evidence `ev_a1a419f1ca1f7217e7ba3fdaf29d905ac21ab225cecd8a5a9d8fbaf9b5426272`) stores the integer in the static `tile_size`. It does not compute overlap.

`ImageAI::CalculateTileSize_video` at `0x180076180` (evidence `ev_c1babd3526645614dfe25b18b5e607775e2234dbbb8c786129e81ed120b8aae2`) takes `ImageAIPlatform`, a `Size_F`, a vector of `(width, height)` pairs, and writes two ints plus `vector<array<int,4>>` and `TilesInfo`. If the platform is not 2 or 3, or the pair vector is not exactly one element, it searches the pair whose width is closest to the frame width. A single catalog pair is used as-is. The image `CalculateTileSize` at `0x180074950` is 33,896 pseudocode units and was not fully read, so the overlap and blend formula is still unknown.

### 8.4 Backend selection

`ImageAI::Init` at `0x18007b3f0` (evidence `ev_01ac381b59e8c9e2a1b636ed47cc4b98547d6e52fd4504e4562c06e540ecbfb9`) references, in this address order:

1. `/InferenceTensorRT.dll` at `0x18007b686`
2. `/InferenceTensorRT_V10.dll` at `0x18007b6d1`
3. `/InferenceOnnx.dll` at `0x18007b716`
4. `/InferenceOpenVINO.dll` at `0x18007b75e`

It then resolves `InitModule` and `ReleaseModule` through `DynamicLoading::GetFunction`. Failure strings are `ImageAI Error: Init with none plugin.` and `Switch platform to %s`. The branch predicate that picks among those four paths is inside a 37,089-unit function and was not fully paged. The names and the `InitModule` lookup are observed.

### 8.5 Encoder names passed toward `avcodec_find_encoder_by_name`

`FUN_14003f1e0` at `0x14003f1e0` in `aiproc.exe` (evidence `ev_7c6ec2867616c27ad902bf9fb8b85c86ce3ceba7eb4496f48e167b43f0a320d5`) returns:

| Codec argument | Hardware argument | Name |
| --- | --- | --- |
| `0x1b` (27, FFmpeg `AV_CODEC_ID_H264`) | 1 | `h264_nvenc` |
| `0x1b` | 2 | `h264_qsv` |
| `0x1b` | 3 | `h264_amf` |
| `0x1b` | 4 | `h264_videotoolbox` |
| `0xad` (173, `AV_CODEC_ID_HEVC`) | 1 | `hevc_nvenc` |
| `0xad` | 2 | `hevc_qsv` |
| `0xad` | 3 | `hevc_amf` |
| `0xad` | 4 | `hevc_videotoolbox` |
| `0x93` (147, `AV_CODEC_ID_PRORES`) | any | `prores` |
| `0xe2` | any | `libsvtav1` |
| other | | empty string |

`trace_call_path` from the caller `FUN_14003bf50` (`0x14003bf50`) reaches the thunk `avcodec_find_encoder_by_name` at `0x14020477e` in one edge (evidence `ev_6b21471a0b3ed7e32726a9f97a1521181cdbb3ca176b38da6ecd6500e7bbfd07`). The same function also calls `avcodec_find_encoder`, `avcodec_alloc_context3`, and `avcodec_open2`. A defined-string search for `libx264` in `aiproc.exe` returned zero rows. Decoder-only names also exist (`h264_cuvid`, `hevc_cuvid`, `av1_cuvid`) and are not this selector's return values.

## 9. What XRAIENHANCE implements from this

The workspace package follows the verified contracts and leaves the unread formulas alone:

- The UI starts `xrai-worker` with `subprocess` (the same role as `QProcess`), passes a JSON job path, and reads progress from stderr.
- Frames are decoded to packed RGB24. Alpha, when present, is premultiplied by `A/255` before the RGB bytes are kept. Float tensors for ONNX are NCHW in `0..1`, which is a clean-room choice because `DoInference` itself does not show that conversion.
- `setTileSize` is a stored integer. Tiles are square and aligned to 8. Overlap defaults to 16 pixels because the blend loop in `CalculateTileSize` was not extracted.
- Backend order is TensorRT, then ONNX, then a no-model copy. NCNN is a catalog slot only.
- Hardware encode tries `h264_nvenc`, `hevc_nvenc`, `h264_qsv`, `hevc_qsv`, `h264_amf`, or `hevc_amf`, then `libx264` if that encoder fails to open.

## 10. Unknowns that still block a verified reconstruction

1. The signed ledger `XRAIENHANCE_OBLIGATION_LEDGER.json` was not regenerated. REA marks an obligation verified only after a native-ABI fixture and a passing verifier. This pass added decompiler evidence, not those proofs, so the ledger status stays **open**. The answers are in section 8 and in `XRAIENHANCE_OBLIGATION_UPDATE.json`.
2. Zyxt has no catalog key and no exported symbol.
3. `DoInference` does not itself reorder channels or divide by 255. `RGBA2RGB` produces packed premultiplied RGB24. The later float NCHW or NHWC packing, if it exists, was not in the functions that were decompiled.
4. `ImageAI::Init` names the four backend DLLs and looks up `InitModule`. The branch that chooses one for a given GPU was not paged out of the 37,089-unit function.
5. Overlap and blend inside `CalculateTileSize` (`0x180074950`) were not extracted. `setTileSize` only stores an int.
6. The JSON file schema passed to `aiproc.exe`, and the exact `QProcess::start` arguments, were not fully paged inside `DgProgressOutPutThread`.
7. Whether stabilization calls `ImageAI` at all is unknown. Its exports describe a two-pass matrix transform.
8. `extension.dll` and `extension-cpu.dll` were not export-inspected.
