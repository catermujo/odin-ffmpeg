# Catermujo FFmpeg vendor

The canonical entry points are:

- `python3 build.py` — macOS, Linux, Windows, Android, iOS, and iOS Simulator libraries.
  Supports `--target {host,android,ios,iossim}`, `--mode {all,shared,static}`, `--arch`, `--target-os`,
  `--android-api`, `--ios-min-os`, `--jobs`, `--prepare-only`, `--verify-only`, and `--dry-run`.
- `build_wasm.sh` — Emscripten static libraries in `*.wasm.a`; Web has no shared-library mode.

Native builds use the source revision pinned in `build.py` and the patches in `patches/`.
Run `python3 build.py --prepare-only` to prepare and patch `FFmpeg/` without compiling.
If the revision or patches change, the build prepares the source again before it compiles the libraries.
The build preserves the previous source commit under `refs/ffmpeg/previous/` and stops if tracked edits prevent a refresh.

Linux Vulkan builds need headers that define `VK_KHR_internally_synchronized_queues` when applications share
internally synchronized renderer queues with FFmpeg. Older builds retrieve those queues with incompatible flags.
`linux_x64/build_manifest.json` records the source revision, header version, configuration, and rebuilt library hashes.
Linux builds use Python 3 to record source revisions, patch hashes, and artifact hashes in the build manifest.
Linux builds also require CMake 3.25 or later. They build pinned Kvazaar for CPU HEVC encoding and include it in
both libavcodec variants. The runtime needs no separate Kvazaar library. Distribute `Kvazaar-LICENSE.txt` with
applications that bundle these Linux binaries.

The Web build stages one archive per FFmpeg library. Odin's WebAssembly branches import those archives, while the root
build system adds them automatically to Emscripten application links when `vendor/ffmpeg` is a dependency.
The build enables Emscripten pthread support because current FFmpeg requires a thread backend for its compatibility
API.

Run it from this directory after installing Emscripten:

```bash
./build_wasm.sh
```

## Windows build with D3D12VA, NVENC, QSV, and AMF

The vendor build enables D3D12VA H.264, NVIDIA NVENC, Intel QSV, and AMD AMF. GPU drivers are only needed when using the encoders;
the build needs their development headers and libraries.

Install the Windows build tools and SDK headers from PowerShell:

```powershell
scoop install git msys2 pkg-config vcpkg cmake
vcpkg install ffnvcodec:x64-windows amd-amf:x64-windows
```

Install the MSYS2 Make package from the MSYS2 shell.

```bash
pacman -S --needed make
```

The Windows build uses MSYS2 Bash when it is available. Set `FFMPEG_MSYS2_ROOT` for an MSYS2 installation
in a custom location. Make must support the MSYS drive paths in the generated dependency files. If several Make
executables are installed, set `FFMPEG_MAKE` to the full path of MSYS2 Make. Set `VCPKG_ROOT` to the vcpkg
installation if you do not install it with Scoop.
The build also checks `FFmpeg/.build-deps/oneVPL-install` for oneVPL. Use `FFmpeg/.build-deps/amf-headers`
as the parent directory of `AMF/core`.

QSV needs oneVPL development files. Check the package before building:

```powershell
pkg-config --modversion vpl
pkg-config --exists "vpl >= 2.6"
```

If that check fails, build and install oneVPL from source. The dispatcher is enough for the build; the Intel graphics
driver supplies the runtime implementation:

```powershell
git clone https://github.com/oneapi-src/oneVPL.git C:\deps\oneVPL
cmake -S C:\deps\oneVPL -B C:\deps\oneVPL-build -G "Visual Studio 17 2022" -A x64 `
  -DCMAKE_INSTALL_PREFIX=C:\deps\oneVPL-install -DINSTALL_EXAMPLES=OFF -DBUILD_TESTS=OFF -DBUILD_EXAMPLES=OFF
cmake --build C:\deps\oneVPL-build --config Release --target install --parallel
```

AMF needs headers version 1.5.2 or newer. The vcpkg package may be older than FFmpeg accepts. If configure reports
`amf requested but not found`, an AMF version error, or the package has no `AMF/core/*.h`, use the current AMF source:

```bat
git clone https://github.com/GPUOpen-LibrariesAndSDKs/AMF.git C:\deps\AMF
mklink /J C:\deps\AMF\amf\public\include\AMF C:\deps\AMF\amf\public\include
```

Run `mklink` from an elevated Command Prompt. Skip it when using an SDK that already has `include\AMF\core`;
in that case, replace `C:/deps/AMF/amf/public/include` below with that SDK's include directory.

Use the variables below for SDKs in other locations. Run these commands from an **x64 Native Tools Command Prompt
for VS 2022**.

```bat
cd /d C:\path\to\catermujo\vendor\ffmpeg
set "PATH=C:\Users\<you>\scoop\apps\pkg-config\current;C:\Users\<you>\scoop\apps\vcpkg\current;%PATH%"
set "PKG_CONFIG_PATH=C:\Users\<you>\scoop\apps\vcpkg\current\installed\x64-windows\lib\pkgconfig;C:\deps\oneVPL-install\lib\pkgconfig"
set "FFMPEG_EXTRA_CFLAGS=-IC:/deps/AMF/amf/public/include -IC:/Users/<you>/scoop/apps/vcpkg/current/installed/x64-windows/include"
pkg-config --modversion vpl
pkg-config --modversion ffnvcodec
python build.py --mode shared --arch x64
python build.py --mode static --arch x64
```

From the catermujo root, `.\tool.bat vendor build ffmpeg` builds both shared and static variants.
For Windows artifacts that include CUDA filters, set `FFMPEG_CUDA_CLANG` to an NVPTX-capable `clang.exe` before
building. Check for `nvptx64` in `clang --print-targets`. The build checks that FFmpeg enabled the CUDA compiler
before compiling the libraries. [MSYS2 Clang](https://packages.msys2.org/packages/mingw-w64-ucrt-x86_64-clang)

At runtime, keep `libvpl.dll` from `C:\deps\oneVPL-install\bin` beside the application or on `PATH` when using
QSV. NVIDIA and AMD GPU drivers provide the NVENC and AMF runtime components. D3D12VA uses the Windows D3D12 video
encode interfaces supplied by the graphics driver.
Set `FFMPEG_VPL_RUNTIME` when the oneVPL runtime lives outside `.build-deps/oneVPL-install/bin/libvpl.dll`.

The explicit `--enable-d3d12va` flag is required because FFmpeg's D3D12VA encoder is not enabled by every Windows
autodetection environment. The encoder is exposed at runtime as `h264_d3d12va` and consumes D3D12 NV12 frames.

For a D3D12-only build on a machine without the optional NVIDIA, AMD, or oneVPL SDKs, set
`FFMPEG_D3D12_ONLY=1` before running the Windows build. This keeps the D3D12 encoder while disabling those unrelated
hardware backends and their development-package checks.

### Missing dependency fixes

- `cl.exe`: install Visual Studio 2022 Desktop development with C++ and use its x64 Native Tools prompt.
- `bash.exe`: install MSYS2.
- `make`: install the MSYS2 `make` package.
- `pkg-config`: install `scoop install pkg-config` and put its Scoop directory on `PATH`.
- `vcpkg`: install `scoop install vcpkg`, or install vcpkg and put it on `PATH`.
- `ffnvcodec`: run `vcpkg install ffnvcodec:x64-windows`; add its `lib\pkgconfig` directory to `PKG_CONFIG_PATH`.
- `libvpl >= 2.6`: build oneVPL above and add its `lib\pkgconfig` directory to `PKG_CONFIG_PATH`.
- AMF: use AMF 1.5.2+ headers and add the directory containing `AMF/core/*.h` to `FFMPEG_EXTRA_CFLAGS`.

The native build scripts fetch the pinned FFmpeg revision if the source directory does not exist.
Set `FFMPEG_SRC_REMOTE` to select a mirror with that revision.
The scripts can also use an existing FFmpeg checkout.


## Windows Vulkan compute encoding

Windows shared/static builds explicitly enable Vulkan hardware contexts and `prores_ks_vulkan` while retaining
the existing D3D12VA/NVENC/AMF/oneVPL configuration. `build.py` locates and initializes Visual Studio even when
launched through the monorepo vendor workflow, then invokes `build_windows.sh`.

The build requires Vulkan headers >= 1.3.277 and a supported GLSL-to-SPIR-V compiler. It uses `VULKAN_SDK/Include`
or the sibling Slang checkout's Vulkan-Headers, and locates `glslc`, `glslang`, or `glslangValidator` on PATH.
When no shader compiler is available, it builds the sibling Slang checkout's official glslang sources with CMake
into `FFmpeg/.build-deps/glslang-build`; this does not install a system package. Override discovery with
`FFMPEG_VULKAN_INCLUDE`, `FFMPEG_GLSLC`, or `FFMPEG_GLSLANG_SOURCE` for standalone vendor builds.

The Vulkan loader and graphics driver are runtime requirements. ProRes Vulkan is a compute encoder: hardware
frames and planar image conversion must be supplied explicitly. Encoder availability does not prove D3D12 texture
import support or zero-readback application integration. Verify `prores_ks_vulkan` enumeration and actual Vulkan
frames/encoder initialization with the newly built DLLs before pinning or publishing them.

Windows builds require zlib to preserve PNG/APNG and compressed codecs. Put its headers/libraries in
FFMPEG_EXTRA_CFLAGS/FFMPEG_EXTRA_LDFLAGS or pkg-config. A local `.build-deps/zlib-install/bin/zlib.dll` is
staged automatically; set `FFMPEG_ZLIB_RUNTIME` for another runtime path. Configure fails if zlib is missing.

If bzip2 autodetection selects a shared library, set `FFMPEG_BZLIB_RUNTIME` to its DLL.
The default runtime path is `.build-deps/bzip2-install/bin/bz2.dll`.
The Windows build stages this DLL beside the FFmpeg libraries.

To retain `av1_d3d12va`, the Windows SDK must define `D3D12_VIDEO_ENCODER_CODEC_AV1`.
For older SDKs, add a recent DirectX-Headers `include/directx` directory to `FFMPEG_EXTRA_CFLAGS`.

With upstream CMake zlib headers on MSVC, zconf.h must treat HAVE_UNISTD_H as a boolean: use
`#if defined(HAVE_UNISTD_H) && HAVE_UNISTD_H` instead of `#ifdef HAVE_UNISTD_H` in the local build prefix.
FFmpeg defines the unavailable feature as 0; a presence-only check would incorrectly include unistd.h.
`windows_x64/build_manifest.json` records each variant's source revision, embedded configuration, artifact hashes,
codec inventory for native shared builds, and the exact local compatibility header hash used.


Windows builds keep zlib enabled for codecs but explicitly disable shader compression. FFmpeg's runtime shader
loader and its generated SPIR-V/PTX arrays must use the same encoding. Changing zlib availability can otherwise
change configure's compression default while Make reuses arrays generated under the previous setting.
The build removes only generated shader caches from FFmpeg library directories, verifies every generated array's
encoding, byte length, terminator, and source bytes before installing libraries, and records their hashes in the
build manifest. Run `python validate_shader_payloads.py verify FFmpeg` to repeat the payload/configuration check.

`build.py` applies the common patch stack in `patches/` on Linux, macOS, and Windows before configuration.
Repeated builds skip patches already present in the source.

The ProRes shader patch adds the missing shared-memory barrier before the first Vulkan DCT pass.
Each invocation loads one row, but that pass reads columns across other invocations.
The barrier completes those writes before the transform reads them. GPU encoding remains enabled.

The ProRes encoder updates each shader descriptor set before its first plane dispatch only.
Later planes share those descriptors and change push constants.
This prevents command-buffer invalidation during the startup probe and normal recording.

The ProRes slice-header patch extracts bytes with unsigned shifts instead of `unpack8` and a vector swizzle.
The RX 580 driver 31.0.21923.11000 miscompiles the scalar-to-byte-vector SPIR-V bitcast generated by both GLSL and
Slang. A GPU probe over all 65,536 unsigned 16-bit values found 65,266 failures with the bitcast and none with explicit
byte extraction. This corrupts plane lengths even when color conversion is correct. Rebuild shared and static payloads after the patch.
The application shader compiler does not change FFmpeg's embedded shader.

## Windows builds from Linux

The Linux host needs native tools for FFmpeg build helpers and MSVC for Windows libraries.
Configure MSVC with [msvc-wine](https://github.com/mstorsjo/msvc-wine).
The recipe enables cross compilation on Linux and keeps the Windows hardware encoders enabled.

Set `FFMPEG_GLSLC` to a compiler that passes FFmpeg's Vulkan 1.4 shader probe.
The glslang source in `vendor/slang/external/glslang` can supply that compiler.
Set `FFMPEG_WINDOWS_PYTHON` to a Windows Python executable for the codec inventory through Wine.
The Linux build used Windows Python 3.11.9 for this check.
The helper reads codec metadata without a hardware context or an initialized encoder.

```sh
export FFMPEG_GLSLC=/path/to/glslang
export FFMPEG_WINDOWS_PYTHON=/path/to/windows-python/python.exe
python3 build.py --target-os windows --mode shared --arch x64
python3 build.py --target-os windows --mode static --arch x64
```

The build stops before compilation if configuration disables a required feature.
Both variants require D3D12VA, zlib, Vulkan, and the ProRes Vulkan encoder.
The full build also requires NVENC, AMF, and oneVPL.
The manifest records codec names, shader payloads, source revisions, and artifact hashes.
