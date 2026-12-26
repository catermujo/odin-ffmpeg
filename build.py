#!/usr/bin/env python3
"""Build FFmpeg native libraries for vendor/ffmpeg."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from validate_shader_payloads import validate_shader_payloads

DEFAULT_SRC_REMOTE = "https://github.com/FFmpeg/FFmpeg.git"
# Match the upstream base of the AMF and Vulkan ProRes patch stack.
SRC_REVISION = "9997fd060680d427bcc0c0715d163346da7ebd6f"

LIBS = (
    "avutil",
    "avcodec",
    "avformat",
    "avfilter",
    "swscale",
    "swresample",
    "avdevice",
)


def format_cmd(cmd: list[str]) -> str:
    return shlex.join(cmd)


def run_cmd(
    cmd: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    capture: bool = False,
    input_text: str | None = None,
    dry_run: bool = False,
) -> subprocess.CompletedProcess[str]:
    if dry_run:
        prefix = f"[dry-run] ({cwd}) " if cwd is not None else "[dry-run] "
        print(f"{prefix}{format_cmd(cmd)}")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
    try:
        return subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            check=True,
            text=True,
            capture_output=capture,
            input=input_text,
        )
    except FileNotFoundError as exc:
        raise SystemExit(f"Required executable not found: {cmd[0]}") from exc
    except subprocess.CalledProcessError as exc:
        details = ""
        if capture:
            stderr = (exc.stderr or "").strip()
            stdout = (exc.stdout or "").strip()
            details = f"\n{stderr or stdout}" if (stderr or stdout) else ""
        raise SystemExit(f"Command failed ({exc.returncode}): {format_cmd(cmd)}{details}") from exc


def detect_os() -> str:
    system = platform.system().lower()
    if system == "darwin":
        return "darwin"
    if system == "linux":
        return "linux"
    if system == "windows":
        return "windows"
    raise SystemExit(f"Unsupported host OS: {platform.system()}")


def normalize_arch(raw_arch: str, target: str) -> str:
    arch = raw_arch.strip().lower()
    if arch in {"x86_64", "amd64", "x64"}:
        return "x64"
    if arch in {"aarch64", "arm64", "arm64-v8a"}:
        return "arm64"
    if target == "windows" and arch == "x86":
        return "x64"
    raise SystemExit(f"Unsupported architecture: {raw_arch}")


def detect_arch(target: str, arch_override: str | None) -> str:
    if target in {"android", "ios", "iossim"}:
        arch = normalize_arch(arch_override, target) if arch_override else "arm64"
        if target == "ios" and arch != "arm64":
            raise SystemExit(f"Unsupported architecture for ios: {arch_override} (only arm64 is supported)")
        return arch
    if arch_override:
        return normalize_arch(arch_override, target)
    if target == "windows" and sys.platform == "win32":
        raw = os.environ.get("VSCMD_ARG_TGT_ARCH") or os.environ.get("PROCESSOR_ARCHITECTURE") or platform.machine()
    else:
        raw = platform.machine()
    return normalize_arch(raw, target)


def resolve_mode(target: str, mode_override: str | None) -> str:
    if target in {"ios", "iossim"}:
        mode = mode_override or "static"
        if mode != "static":
            raise SystemExit(
                f"Target '{target}' only supports --mode static (got --mode {mode})"
            )
        return mode
    return mode_override or "all"


def unix_ffmpeg_arch(target_os: str, arch: str) -> str:
    if arch == "x64":
        return "x86_64"
    if arch == "arm64":
        return "arm64" if target_os == "darwin" else "aarch64"
    raise SystemExit(f"Unsupported architecture: {arch}")


def git_try(repo_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        check=False,
        text=True,
        capture_output=True,
    )


def compute_patch_hashes(patches: list[Path]) -> str:
    hashes: list[str] = []
    for patch in patches:
        result = run_cmd(["git", "hash-object", str(patch)], capture=True)
        hashes.append(result.stdout.strip())
    return "\n".join(hashes)


def extract_patch_subject(patch: Path) -> str:
    for line in patch.read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.match(r"^Subject: \[PATCH\] (.*)$", line.rstrip("\r"))
        if match:
            return match.group(1)
    return ""


def apply_patches(src_dir: Path, patches: list[Path], dry_run: bool = False) -> None:
    for patch in patches:
        if dry_run:
            print(f"[dry-run] Apply patch {patch.name} to {src_dir}")
            continue
        # Check patch contents because upstream can already include the change.
        if git_try(src_dir, "apply", "--reverse", "--check", str(patch)).returncode == 0:
            continue
        subject = extract_patch_subject(patch)
        if subject:
            log_proc = git_try(src_dir, "log", "--format=%s", "HEAD")
            if log_proc.returncode == 0 and subject in log_proc.stdout.splitlines():
                continue
        am_proc = subprocess.run(
            ["git", "-C", str(src_dir), "am", "--3way", str(patch)],
            check=False,
            text=True,
        )
        if am_proc.returncode != 0:
            git_try(src_dir, "am", "--abort")
            raise SystemExit(f"Error: failed to apply FFmpeg patch {patch.name}")


def prepare_source(base_dir: Path, dry_run: bool = False) -> Path:
    src_dir = base_dir / "FFmpeg"
    src_remote = os.environ.get("FFMPEG_SRC_REMOTE") or DEFAULT_SRC_REMOTE
    patches = sorted(p for p in (base_dir / "patches").glob("*.patch") if p.is_file())
    patch_hashes = compute_patch_hashes(patches)

    if not (src_dir / ".git").exists():
        if src_dir.exists():
            raise SystemExit(f"Error: {src_dir} exists but is not a git repository")
        if dry_run:
            print(f"[dry-run] git init --quiet {src_dir}")
            print(f"[dry-run] git -C {src_dir} remote add origin {src_remote}")
            print(f"[dry-run] git -C {src_dir} fetch --depth=1 origin {SRC_REVISION}")
            print(f"[dry-run] git -C {src_dir} checkout --detach --no-overwrite-ignore {SRC_REVISION}")
            apply_patches(src_dir, patches, dry_run=True)
            return src_dir
        run_cmd(["git", "init", "--quiet", str(src_dir)])
        run_cmd(["git", "-C", str(src_dir), "remote", "add", "origin", src_remote])

    head_proc = git_try(src_dir, "rev-parse", "--verify", "--quiet", "HEAD")
    head = head_proc.stdout.strip() if head_proc.returncode == 0 else ""

    prepared_proc = git_try(src_dir, "config", "--local", "--get", "ffmpeg.preparedSource")
    prepared = prepared_proc.stdout.strip() if prepared_proc.returncode == 0 else ""

    if (src_dir / "configure").is_file() and prepared == f"{head} {SRC_REVISION} {patch_hashes}":
        if dry_run:
            print(f"[dry-run] FFmpeg source already prepared at {head} (base {SRC_REVISION})")
        return src_dir

    tracked_edits = git_try(src_dir, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if tracked_edits:
        raise SystemExit(
            "Error: FFmpeg source has tracked edits. Commit or stash them before the build."
        )

    if head != SRC_REVISION:
        has_commit = git_try(src_dir, "cat-file", "-e", f"{SRC_REVISION}^{{commit}}").returncode == 0
        if not has_commit:
            print(f"==> Fetching FFmpeg source at {SRC_REVISION}")
            run_cmd(
                ["git", "-C", str(src_dir), "fetch", "--depth=1", "origin", SRC_REVISION],
                dry_run=dry_run,
            )
        if head:
            # Keep the previous source commit reachable after checkout detaches HEAD.
            run_cmd(
                ["git", "-C", str(src_dir), "update-ref", f"refs/ffmpeg/previous/{head}", head],
                dry_run=dry_run,
            )

    run_cmd(
        ["git", "-C", str(src_dir), "checkout", "--detach", "--no-overwrite-ignore", SRC_REVISION],
        dry_run=dry_run,
    )

    apply_patches(src_dir, patches, dry_run=dry_run)

    if dry_run:
        print(f"[dry-run] Record ffmpeg.preparedSource in {src_dir}/.git/config")
        return src_dir

    new_head = run_cmd(["git", "-C", str(src_dir), "rev-parse", "HEAD"], capture=True).stdout.strip()
    run_cmd(
        [
            "git",
            "-C",
            str(src_dir),
            "config",
            "--local",
            "ffmpeg.preparedSource",
            f"{new_head} {SRC_REVISION} {patch_hashes}",
        ]
    )
    return src_dir


def version_sort_key(name: str) -> tuple[tuple[int, int | str], ...]:
    parts: list[tuple[int, int | str]] = []
    for token in re.split(r"[._-]+", name):
        if token.isdigit():
            parts.append((1, int(token)))
        else:
            parts.append((0, token))
    return tuple(parts)


def resolve_android_sdk() -> Path | None:
    for var in ("ODIN_ANDROID_SDK", "ANDROID_SDK_ROOT", "ANDROID_HOME"):
        val = os.environ.get(var)
        if val:
            candidate = Path(val)
            if candidate.is_dir():
                return candidate
    default_sdk = Path("/Volumes/gamedev/android/sdk")
    if default_sdk.is_dir():
        return default_sdk
    return None


def resolve_android_ndk() -> Path:
    for var in ("ODIN_ANDROID_NDK", "ANDROID_NDK_HOME", "ANDROID_NDK_ROOT"):
        val = os.environ.get(var)
        if val:
            candidate = Path(val)
            if candidate.is_dir():
                return candidate
            raise SystemExit(f"Android NDK from {var} does not exist: {candidate}")

    sdk = resolve_android_sdk()
    if sdk is not None:
        ndk_root = sdk / "ndk"
        if ndk_root.is_dir():
            versions = [p for p in ndk_root.iterdir() if p.is_dir()]
            if versions:
                versions.sort(key=lambda p: version_sort_key(p.name))
                return versions[-1]

    raise SystemExit(
        "Android NDK not found. Set ODIN_ANDROID_NDK, ANDROID_NDK_HOME, ANDROID_NDK_ROOT, "
        "or ODIN_ANDROID_SDK/ANDROID_SDK_ROOT/ANDROID_HOME."
    )


def resolve_android_llvm_prebuilt(ndk: Path) -> Path:
    prebuilt_root = ndk / "toolchains" / "llvm" / "prebuilt"
    if not prebuilt_root.is_dir():
        raise SystemExit(f"Android NDK LLVM prebuilt directory missing: {prebuilt_root}")
    candidates = sorted(
        p for p in prebuilt_root.iterdir() if p.is_dir() and (p / "bin").is_dir()
    )
    if not candidates:
        raise SystemExit(f"No prebuilt LLVM toolchain bin directory found under {prebuilt_root}")
    return candidates[0]


def ensure_fresh_sdk_build_dir(build_dir: Path, sdk_stamp: str, dry_run: bool) -> None:
    if dry_run:
        return
    stamp_file = build_dir / ".sdk-stamp"
    if build_dir.exists():
        previous = stamp_file.read_text(encoding="utf-8").strip() if stamp_file.is_file() else ""
        if previous != sdk_stamp:
            shutil.rmtree(build_dir)
    build_dir.mkdir(parents=True, exist_ok=True)
    stamp_file.write_text(sdk_stamp + "\n", encoding="utf-8")


def fix_darwin_dylibs(out_dir: Path, dry_run: bool = False) -> None:
    print("==> Fixing inter-library @rpath references...")
    for lib in LIBS:
        dst = out_dir / f"lib{lib}.dylib"
        if dry_run:
            print(f"[dry-run] Fix @rpath dependencies and check codesign on {dst}")
            continue
        if not dst.is_file():
            continue
        otool = run_cmd(["otool", "-L", str(dst)], capture=True)
        seen: set[str] = set()
        for line in otool.stdout.splitlines()[1:]:
            stripped = line.strip()
            if not stripped:
                continue
            dep_path = stripped.split()[0]
            if "@rpath" in dep_path or dep_path in seen:
                continue
            for dep in LIBS:
                if f"lib{dep}" in dep_path:
                    seen.add(dep_path)
                    run_cmd(
                        [
                            "install_name_tool",
                            "-change",
                            dep_path,
                            f"@rpath/lib{dep}.dylib",
                            str(dst),
                        ]
                    )
                    break

        verify = subprocess.run(
            ["codesign", "--verify", str(dst)],
            check=False,
            text=True,
            capture_output=True,
        )
        if verify.returncode != 0:
            run_cmd(["codesign", "--force", "--sign", "-", str(dst)])


def stage_unix_artifacts(
    base_dir: Path,
    src_dir: Path,
    build_dir: Path,
    out_dir: Path,
    target_os: str,
    mode: str,
    kvazaar_prefix: Path | None,
    dry_run: bool = False,
) -> None:
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    if target_os == "darwin" and mode == "shared":
        print(f"==> Copying shared libs to {out_dir}/...")
        for lib in LIBS:
            src = build_dir / "lib" / f"lib{lib}.dylib"
            dst = out_dir / f"lib{lib}.dylib"
            if dry_run:
                print(f"[dry-run] cp -L {src} {dst}")
                print(f"[dry-run] install_name_tool -id @rpath/lib{lib}.dylib {dst}")
                continue
            if not (src.is_file() or src.is_symlink()):
                raise SystemExit(f"Expected shared library missing: {src}")
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            shutil.copy2(src.resolve(), dst)
            run_cmd(["install_name_tool", "-id", f"@rpath/lib{lib}.dylib", str(dst)])
            print(f"    {out_dir.name}/lib{lib}.dylib")

        fix_darwin_dylibs(out_dir, dry_run=dry_run)
        print(f"==> Done. Shared libs written to {out_dir}/")
        print("    Build with: odin build . -define:FFMPEG_LINK=shared")
        print(f'    Add rpath:  -extra-linker-flags:"-rpath {out_dir}"')
        return

    if target_os == "darwin" and mode == "static":
        print(f"==> Copying static libs to {out_dir}/...")
        for lib in LIBS:
            src = build_dir / "lib" / f"lib{lib}.a"
            dst = out_dir / f"lib{lib}.darwin.a"
            if dry_run:
                print(f"[dry-run] cp {src} {dst}")
                continue
            if not src.is_file():
                raise SystemExit(f"Expected static library missing: {src}")
            shutil.copy2(src, dst)
            print(f"    {out_dir.name}/lib{lib}.darwin.a")
        print(f"==> Done. Static libs written to {out_dir}/")
        print("    Build with: odin build . -define:FFMPEG_LINK=static")
        return

    if target_os == "linux" and mode == "shared":
        print(f"==> Copying shared libs to {out_dir}/...")
        for lib in LIBS:
            if dry_run:
                print(f"[dry-run] cp -P {build_dir}/lib/lib{lib}.so* {out_dir}/")
                continue
            matches = sorted((build_dir / "lib").glob(f"lib{lib}.so*"))
            found = False
            for src in matches:
                if not (src.is_file() or src.is_symlink()):
                    continue
                dst = out_dir / src.name
                if dst.exists() or dst.is_symlink():
                    dst.unlink()
                if src.is_symlink():
                    os.symlink(os.readlink(src), dst)
                else:
                    shutil.copy2(src, dst)
                print(f"    {out_dir.name}/{src.name}")
                found = True
            if not found:
                raise SystemExit(f"Expected shared library missing: {build_dir / 'lib' / f'lib{lib}.so'}")

        print(f"==> Done. Shared libs written to {out_dir}/")
        print("    Build with: odin build . -define:FFMPEG_LINK=shared")
        print(f"    Runtime:    LD_LIBRARY_PATH={out_dir}:$LD_LIBRARY_PATH ./your_binary")
        run_cmd(
            [
                sys.executable,
                str(base_dir / "write_linux_manifest.py"),
                str(src_dir),
                str(build_dir),
                str(out_dir),
                "shared",
            ],
            dry_run=dry_run,
        )
        return

    if target_os == "linux" and mode == "static":
        print(f"==> Copying static libs to {out_dir}/...")
        assert kvazaar_prefix is not None
        lib_dir = build_dir / "lib"
        if dry_run:
            print(f"[dry-run] Bundle {kvazaar_prefix}/lib/libkvazaar.a into {lib_dir}/libavcodec.a via ar -M")
        else:
            # Keep the Odin static link self-contained, like the shared libavcodec.
            kvazaar_link = lib_dir / "libkvazaar.a"
            if kvazaar_link.exists() or kvazaar_link.is_symlink():
                kvazaar_link.unlink()
            os.symlink(kvazaar_prefix / "lib" / "libkvazaar.a", kvazaar_link)
            mri = (
                "CREATE libavcodec-bundled.a\n"
                "ADDLIB libavcodec.a\n"
                "ADDLIB libkvazaar.a\n"
                "SAVE\n"
                "END\n"
            )
            run_cmd(["ar", "-M"], cwd=lib_dir, input_text=mri)
            (lib_dir / "libavcodec-bundled.a").replace(lib_dir / "libavcodec.a")

        for lib in LIBS:
            src = lib_dir / f"lib{lib}.a"
            dst = out_dir / f"lib{lib}.linux.a"
            if dry_run:
                print(f"[dry-run] cp {src} {dst}")
                continue
            if not src.is_file():
                raise SystemExit(f"Expected static library missing: {src}")
            shutil.copy2(src, dst)
            print(f"    {out_dir.name}/lib{lib}.linux.a")

        run_cmd(
            [
                sys.executable,
                str(base_dir / "write_linux_manifest.py"),
                str(src_dir),
                str(build_dir),
                str(out_dir),
                "static",
            ],
            dry_run=dry_run,
        )
        print(f"==> Done. Static libs written to {out_dir}/")
        print("    Build with: odin build . -define:FFMPEG_LINK=static")
        return

    raise SystemExit(f"Unsupported Unix build combination: {target_os} {mode}")


def build_unix_variant(
    base_dir: Path,
    src_dir: Path,
    out_dir: Path,
    target_os: str,
    arch: str,
    mode: str,
    jobs: int,
    dry_run: bool = False,
) -> None:
    ffmpeg_arch = unix_ffmpeg_arch(target_os, arch)
    build_dir = src_dir / f"build_{mode}_{target_os}_{arch}"

    print(f"==> Configuring FFmpeg ({mode}): OS={target_os} arch={ffmpeg_arch} prefix={build_dir}")

    env = dict(os.environ)
    extra_cflags: list[str] = []
    extra_ldflags: list[str] = []
    platform_flags: list[str] = []
    kvazaar_prefix: Path | None = None

    if target_os == "darwin":
        sdk_path = run_cmd(["xcrun", "--sdk", "macosx", "--show-sdk-path"], capture=True).stdout.strip()
        ensure_fresh_sdk_build_dir(build_dir, f"macosx:{sdk_path}", dry_run=dry_run)
        host_arch = detect_arch("darwin", None)
        if arch != host_arch:
            extra_cflags.extend(["-arch", ffmpeg_arch])
            extra_ldflags.extend(["-arch", ffmpeg_arch])
        deployment_target = env.get("MACOSX_DEPLOYMENT_TARGET") or "12.0"
        env["MACOSX_DEPLOYMENT_TARGET"] = deployment_target
        extra_cflags.append(f"-mmacosx-version-min={deployment_target}")
        extra_ldflags.append(f"-mmacosx-version-min={deployment_target}")
        platform_flags = [
            "--disable-xlib",
            "--disable-libxcb",
            "--disable-libxcb-shm",
            "--disable-libxcb-xfixes",
            "--disable-libxcb-shape",
        ]
    elif target_os == "linux":
        if not dry_run:
            build_dir.mkdir(parents=True, exist_ok=True)
        kvazaar_prefix = build_dir / "kvazaar"
        run_cmd(
            ["sh", str(base_dir / "build_kvazaar.sh"), str(kvazaar_prefix), str(jobs)],
            env=env,
            dry_run=dry_run,
        )
        kvazaar_pc = str(kvazaar_prefix / "lib" / "pkgconfig")
        existing_pc = env.get("PKG_CONFIG_PATH", "")
        env["PKG_CONFIG_PATH"] = f"{kvazaar_pc}:{existing_pc}" if existing_pc else kvazaar_pc
        platform_flags = [
            "--enable-libkvazaar",
            "--disable-sndio",
            "--disable-indev=sndio",
            "--disable-outdev=sndio",
        ]

    mode_flags = (
        ["--disable-static", "--enable-shared"]
        if mode == "shared"
        else ["--enable-static", "--disable-shared"]
    )

    configure_cmd = [
        str(src_dir / "configure"),
        *platform_flags,
        f"--prefix={build_dir}",
        f"--arch={ffmpeg_arch}",
        *mode_flags,
        "--disable-programs",
        "--disable-doc",
        "--disable-debug",
        "--disable-avx",
        "--disable-avx2",
        "--disable-iconv",
        f"--extra-cflags={' '.join(extra_cflags)}",
        f"--extra-ldflags={' '.join(extra_ldflags)}",
    ]
    run_cmd(configure_cmd, cwd=build_dir, env=env, dry_run=dry_run)

    print(f"==> Building (using {jobs} cores)...")
    run_cmd(["make", f"-j{jobs}"], cwd=build_dir, env=env, dry_run=dry_run)

    print(f"==> Installing to {build_dir}...")
    run_cmd(["make", "install"], cwd=build_dir, env=env, dry_run=dry_run)

    stage_unix_artifacts(
        base_dir=base_dir,
        src_dir=src_dir,
        build_dir=build_dir,
        out_dir=out_dir,
        target_os=target_os,
        mode=mode,
        kvazaar_prefix=kvazaar_prefix,
        dry_run=dry_run,
    )


def build_android_variant(
    src_dir: Path,
    out_dir: Path,
    arch: str,
    mode: str,
    android_api: str,
    jobs: int,
    dry_run: bool = False,
) -> None:
    ndk = resolve_android_ndk()
    prebuilt = resolve_android_llvm_prebuilt(ndk)
    bin_dir = prebuilt / "bin"
    sysroot = prebuilt / "sysroot"

    ffmpeg_arch = "aarch64" if arch == "arm64" else "x86_64"
    triple = f"{ffmpeg_arch}-linux-android{android_api}"
    cc = bin_dir / f"{triple}-clang"
    cxx = bin_dir / f"{triple}-clang++"
    ar = bin_dir / "llvm-ar"
    ranlib = bin_dir / "llvm-ranlib"
    strip = bin_dir / "llvm-strip"
    nm = bin_dir / "llvm-nm"

    for tool in (cc, cxx, ar, ranlib, strip, nm):
        if not tool.is_file():
            raise SystemExit(f"Android NDK tool not found: {tool}")
    if not sysroot.is_dir():
        raise SystemExit(f"Android NDK sysroot not found: {sysroot}")

    build_dir = src_dir / f"build_{mode}_android_{arch}"
    ensure_fresh_sdk_build_dir(build_dir, f"android:{ndk}:{android_api}:{arch}", dry_run=dry_run)

    mode_flags = (
        ["--disable-static", "--enable-shared"]
        if mode == "shared"
        else ["--enable-static", "--disable-shared"]
    )
    arch_flags: list[str] = []
    if arch == "x64":
        arch_flags.append("--disable-x86asm")

    configure_cmd = [
        str(src_dir / "configure"),
        f"--prefix={build_dir}",
        "--enable-cross-compile",
        "--target-os=android",
        f"--arch={ffmpeg_arch}",
        f"--cc={cc}",
        f"--cxx={cxx}",
        f"--ar={ar}",
        f"--ranlib={ranlib}",
        f"--strip={strip}",
        f"--nm={nm}",
        f"--sysroot={sysroot}",
        *mode_flags,
        *arch_flags,
        "--disable-programs",
        "--disable-doc",
        "--disable-debug",
        "--disable-iconv",
        "--disable-vulkan",
    ]

    print(f"==> Configuring FFmpeg ({mode}): target=android arch={ffmpeg_arch} api={android_api} prefix={build_dir}")
    run_cmd(configure_cmd, cwd=build_dir, dry_run=dry_run)

    print(f"==> Building (using {jobs} cores)...")
    run_cmd(["make", f"-j{jobs}"], cwd=build_dir, dry_run=dry_run)

    print(f"==> Installing to {build_dir}...")
    run_cmd(["make", "install"], cwd=build_dir, dry_run=dry_run)

    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    if mode == "shared":
        print(f"==> Copying Android shared libs to {out_dir}/...")
        for lib in LIBS:
            src = build_dir / "lib" / f"lib{lib}.so"
            dst = out_dir / f"lib{lib}.so"
            if dry_run:
                print(f"[dry-run] cp -L {src} {dst}")
                continue
            if not (src.is_file() or src.is_symlink()):
                raise SystemExit(f"Expected Android shared library missing: {src}")
            if dst.exists() or dst.is_symlink():
                dst.unlink()
            shutil.copy2(src.resolve(), dst)
            print(f"    {out_dir.name}/lib{lib}.so")
    else:
        print(f"==> Copying Android static libs to {out_dir}/...")
        for lib in LIBS:
            src = build_dir / "lib" / f"lib{lib}.a"
            dst = out_dir / f"lib{lib}.android.a"
            if dry_run:
                print(f"[dry-run] cp {src} {dst}")
                continue
            if not src.is_file():
                raise SystemExit(f"Expected Android static library missing: {src}")
            shutil.copy2(src, dst)
            print(f"    {out_dir.name}/lib{lib}.android.a")


def build_ios_variant(
    src_dir: Path,
    out_dir: Path,
    target: str,
    arch: str,
    ios_min_os: str,
    jobs: int,
    dry_run: bool = False,
) -> None:
    if platform.system() != "Darwin":
        raise SystemExit(f"Target '{target}' requires macOS (host is {platform.system()})")

    sdk = "iphoneos" if target == "ios" else "iphonesimulator"
    sdk_path = run_cmd(["xcrun", "--sdk", sdk, "--show-sdk-path"], capture=True).stdout.strip()
    ffmpeg_arch = "arm64" if arch == "arm64" else "x86_64"
    min_flag = (
        f"-miphoneos-version-min={ios_min_os}"
        if target == "ios"
        else f"-mios-simulator-version-min={ios_min_os}"
    )
    extra_flags = f"-arch {ffmpeg_arch} {min_flag}"

    build_dir = src_dir / f"build_static_{target}_{arch}"
    ensure_fresh_sdk_build_dir(build_dir, f"{sdk}:{sdk_path}:{ios_min_os}:{ffmpeg_arch}", dry_run=dry_run)

    arch_flags: list[str] = []
    if arch == "x64":
        arch_flags.append("--disable-x86asm")

    configure_cmd = [
        str(src_dir / "configure"),
        f"--prefix={build_dir}",
        "--enable-cross-compile",
        "--target-os=darwin",
        f"--arch={ffmpeg_arch}",
        f"--cc=xcrun --sdk {sdk} clang",
        f"--sysroot={sdk_path}",
        f"--extra-cflags={extra_flags}",
        f"--extra-ldflags={extra_flags}",
        "--disable-programs",
        "--disable-doc",
        "--disable-debug",
        "--disable-iconv",
        "--disable-shared",
        "--enable-static",
        "--disable-xlib",
        "--disable-libxcb",
        "--disable-libxcb-shm",
        "--disable-libxcb-xfixes",
        "--disable-libxcb-shape",
        "--disable-vulkan",
        *arch_flags,
    ]

    print(
        f"==> Configuring FFmpeg (static): target={target} sdk={sdk} arch={ffmpeg_arch} "
        f"minOS={ios_min_os} prefix={build_dir}"
    )
    run_cmd(configure_cmd, cwd=build_dir, dry_run=dry_run)

    print(f"==> Building (using {jobs} cores)...")
    run_cmd(["make", f"-j{jobs}"], cwd=build_dir, dry_run=dry_run)

    print(f"==> Installing to {build_dir}...")
    run_cmd(["make", "install"], cwd=build_dir, dry_run=dry_run)

    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)

    print(f"==> Copying {target} static libs to {out_dir}/...")
    for lib in LIBS:
        src = build_dir / "lib" / f"lib{lib}.a"
        dst = out_dir / f"lib{lib}.{target}.a"
        if dry_run:
            print(f"[dry-run] cp {src} {dst}")
            continue
        if not src.is_file():
            raise SystemExit(f"Expected {target} static library missing: {src}")
        shutil.copy2(src, dst)
        print(f"    {out_dir.name}/lib{lib}.{target}.a")


def scoop_app(name: str) -> Path:
    scoop = Path(os.environ.get("SCOOP") or Path.home() / "scoop")
    return scoop / "apps" / name / "current"


def find_bash() -> Path | None:
    program_files = Path(os.environ.get("ProgramFiles", ""))
    msys2_roots = (
        program_files.parent / "msys64",
        program_files / "MSYS2",
        scoop_app("msys2"),
    )
    if msys2_root := os.environ.get("FFMPEG_MSYS2_ROOT"):
        msys2_roots = (Path(msys2_root), *msys2_roots)
    for candidate in (
        *(root / "usr" / "bin" / "bash.exe" for root in msys2_roots),
        program_files / "Git" / "bin" / "bash.exe",
    ):
        if candidate.exists():
            return candidate

    if bash_path := shutil.which("bash.exe"):
        return Path(bash_path)
    if bash_path := shutil.which("bash"):
        return Path(bash_path)
    return None


def bash_env(bash_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    path_entries = [str(bash_path.parent)]
    git_usr_bin = bash_path.parent.parent / "usr" / "bin"
    if git_usr_bin.exists():
        path_entries.append(str(git_usr_bin))

    existing = env.get("PATH", "")
    if existing:
        path_entries.append(existing)
    env["PATH"] = os.pathsep.join(path_entries)
    # VsDevCmd can restore its saved PATH. Keep the Make selected for this Bash explicitly.
    if make_path := shutil.which("make", path=env["PATH"]):
        env.setdefault("FFMPEG_MAKE", Path(make_path).as_posix())
    return env


def configure_windows_dependencies(base_dir: Path, env: dict[str, str], arch: str) -> None:
    windows_deps = base_dir / "FFmpeg" / ".build-deps"
    vcpkg = Path(env.get("VCPKG_ROOT") or scoop_app("vcpkg"))
    triplet = vcpkg / "installed" / f"{arch}-windows"
    vpl = windows_deps / "oneVPL-install"
    amf = windows_deps / "amf-headers"
    pkg_config = scoop_app("pkg-config")

    tools = (pkg_config, vpl / "bin", triplet / "bin")
    env["PATH"] = os.pathsep.join(
        [str(path) for path in tools if path.is_dir()] + [env["PATH"]]
    )
    package_dirs = (vpl / "lib" / "pkgconfig", triplet / "lib" / "pkgconfig")
    package_paths = [str(path) for path in package_dirs if path.is_dir()]
    if existing := env.get("PKG_CONFIG_PATH"):
        package_paths.insert(0, existing)
    if package_paths:
        env["PKG_CONFIG_PATH"] = os.pathsep.join(package_paths)

    include_flags = [
        f'-I"{path.as_posix()}"' for path in (amf, triplet / "include") if path.is_dir()
    ]
    env["FFMPEG_EXTRA_CFLAGS"] = " ".join(
        filter(None, (env.get("FFMPEG_EXTRA_CFLAGS"), *include_flags))
    )
    if (triplet / "lib").is_dir():
        lib_flag = f'-LIBPATH:"{(triplet / "lib").as_posix()}"'
        env["FFMPEG_EXTRA_LDFLAGS"] = " ".join(
            filter(None, (env.get("FFMPEG_EXTRA_LDFLAGS"), lib_flag))
        )
    for key, path in (
        ("FFMPEG_VPL_RUNTIME", vpl / "bin" / "libvpl.dll"),
        ("FFMPEG_ZLIB_RUNTIME", triplet / "bin" / "zlib1.dll"),
        ("FFMPEG_BZLIB_RUNTIME", triplet / "bin" / "bz2.dll"),
    ):
        if path.is_file():
            env.setdefault(key, path.as_posix())

    # MSVC must print English /showIncludes output for the Make dependency rule.
    env["VSLANG"] = "1033"


def find_vsdevcmd() -> Path | None:
    program_files_x86 = os.environ.get("ProgramFiles(x86)", "")
    if program_files_x86:
        vswhere = (
            Path(program_files_x86)
            / "Microsoft Visual Studio"
            / "Installer"
            / "vswhere.exe"
        )
        if vswhere.exists():
            proc = subprocess.run(
                [
                    str(vswhere),
                    "-latest",
                    "-products",
                    "*",
                    "-requires",
                    "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                    "-property",
                    "installationPath",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            install_path = proc.stdout.strip()
            if install_path:
                candidate = Path(install_path) / "Common7" / "Tools" / "VsDevCmd.bat"
                if candidate.exists():
                    return candidate

    for base in filter(None, (program_files_x86, os.environ.get("ProgramFiles", ""))):
        root = Path(base) / "Microsoft Visual Studio" / "2022"
        for edition in ("Community", "Professional", "Enterprise", "BuildTools"):
            candidate = root / edition / "Common7" / "Tools" / "VsDevCmd.bat"
            if candidate.exists():
                return candidate
    return None


def prepare_vulkan(base_dir: Path, env: dict[str, str], jobs: int, dry_run: bool = False) -> None:
    # Reuse the monorepo's verified headers and host shader compiler sources without a system SDK install.
    candidates = [
        Path(env["FFMPEG_VULKAN_INCLUDE"]) if env.get("FFMPEG_VULKAN_INCLUDE") else None,
        Path(env["VULKAN_SDK"]) / "Include" if env.get("VULKAN_SDK") else None,
        base_dir.parent / "slang" / "external" / "vulkan" / "include",
    ]
    headers = next(
        (p for p in candidates if p and (p / "vulkan" / "vulkan.h").is_file()),
        None,
    )
    if headers is None:
        raise SystemExit(
            "Vulkan headers missing: set FFMPEG_VULKAN_INCLUDE or VULKAN_SDK; Vulkan >= 1.3.277 required"
        )
    compiler = env.get("FFMPEG_GLSLC") or next(
        (
            path
            for name in ("glslc", "glslang", "glslangValidator")
            if (path := shutil.which(name, path=env.get("PATH")))
        ),
        None,
    )
    if compiler is None:
        source = Path(
            env.get(
                "FFMPEG_GLSLANG_SOURCE",
                str(base_dir.parent / "slang" / "external" / "glslang"),
            )
        )
        if not (source / "CMakeLists.txt").is_file():
            raise SystemExit(
                "GLSL compiler missing: set FFMPEG_GLSLC or FFMPEG_GLSLANG_SOURCE"
            )
        build = base_dir / "FFmpeg" / ".build-deps" / "glslang-build"
        run_cmd(
            [
                "cmake",
                "-S",
                str(source),
                "-B",
                str(build),
                "-G",
                "Visual Studio 17 2022",
                "-A",
                "x64",
                "-DENABLE_GLSLANG_BINARIES=ON",
                "-DENABLE_SPIRV=ON",
                "-DENABLE_OPT=OFF",
                "-DBUILD_TESTING=OFF",
            ],
            env=env,
            dry_run=dry_run,
        )
        run_cmd(
            [
                "cmake",
                "--build",
                str(build),
                "--config",
                "Release",
                "--target",
                "glslang-standalone",
                "--parallel",
                str(jobs),
            ],
            env=env,
            dry_run=dry_run,
        )
        compiler = str(build / "StandAlone" / "Release" / "glslang.exe")
        if not dry_run and not Path(compiler).is_file():
            raise SystemExit(f"GLSL compiler build did not produce {compiler}")
    env["FFMPEG_GLSLC"] = Path(compiler).as_posix()
    include_flag = f'-I"{headers.as_posix()}"'
    env["FFMPEG_EXTRA_CFLAGS"] = " ".join(
        filter(None, (env.get("FFMPEG_EXTRA_CFLAGS"), include_flag))
    )


def write_windows_manifest(base_dir: Path, mode: str, arch: str) -> None:
    output = base_dir / f"windows_{arch}"
    manifest_path = output / "build_manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
    source = base_dir / "FFmpeg"
    configuration = next(
        line.removeprefix("FFMPEG_CONFIGURATION=")
        for line in (source / "ffbuild" / "config.mak").read_text().splitlines()
        if line.startswith("FFMPEG_CONFIGURATION=")
    )
    artifacts = sorted(
        path
        for path in output.iterdir()
        if path.is_file()
        and (
            path.name.endswith("_static.lib")
            if mode == "static"
            else path.suffix in {".dll", ".lib"} and not path.name.endswith("_static.lib")
        )
    )
    shader_payloads = validate_shader_payloads(source)
    if shader_payloads["compression"]:
        raise SystemExit(
            "Windows Vulkan build must disable shader compression explicitly"
        )
    data: dict[str, object] = {
        "shaders": shader_payloads,
        "ffmpeg_source_revision": run_cmd(
            ["git", "rev-parse", "HEAD"], cwd=source, capture=True
        ).stdout.strip(),
        "configuration": configuration,
        "artifacts_sha256": {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in artifacts
        },
    }
    zconf = source / ".build-deps" / "zlib-install" / "include" / "zconf.h"
    if zconf.is_file():
        data["local_zconf_sha256"] = hashlib.sha256(zconf.read_bytes()).hexdigest()
    native_arch = normalize_arch(platform.machine(), "windows")
    if mode == "shared" and arch == native_arch:
        # Cross-host builds must inspect the Windows DLL through Wine, not load it into host Python.
        helper = base_dir / "codec_inventory_windows.py"
        codec_dll = next(output.glob("avcodec-*.dll"))
        if sys.platform == "win32":
            command = [sys.executable, str(helper), str(codec_dll)]
        else:
            windows_python = os.environ.get("FFMPEG_WINDOWS_PYTHON")
            if not windows_python:
                raise SystemExit(
                    "Set FFMPEG_WINDOWS_PYTHON to a Windows Python executable for Wine codec inventory"
                )
            paths = [Path(windows_python), helper, codec_dll]
            converted = [
                run_cmd(["winepath", "-w", str(path.resolve())], capture=True).stdout.strip()
                for path in paths
            ]
            command = ["wine", *converted]
        data.update(json.loads(run_cmd(command, capture=True).stdout))
    manifest[mode] = data
    # Keep generated manifests identical across host newline conventions.
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", newline="\n")


def run_windows_build(
    base_dir: Path,
    arch: str,
    modes: tuple[str, ...],
    jobs: int,
    dry_run: bool = False,
) -> None:
    bash_path = find_bash()
    if bash_path is None:
        raise SystemExit(
            "Error: bash.exe not found. Install Git for Windows or MSYS2 "
            "(scoop install git or scoop install msys2), then add bash to PATH."
        )

    env = bash_env(bash_path)
    if sys.platform == "win32":
        configure_windows_dependencies(base_dir, env, arch)
    prepare_vulkan(base_dir, env, jobs, dry_run=dry_run)
    env["FFMPEG_SOURCE_PREPARED"] = "1"
    env["NUMBER_OF_PROCESSORS"] = str(jobs)

    build_script = base_dir / "build_windows.sh"
    has_cl = shutil.which("cl.exe", path=env.get("PATH")) is not None
    vsdevcmd: Path | None = None
    if not has_cl:
        vsdevcmd = find_vsdevcmd()
        if vsdevcmd is None:
            raise SystemExit(
                "Error: cl.exe not found and VsDevCmd.bat could not be located. "
                "Install Visual Studio 2022 C++ tools or use an x64 Native Tools prompt."
            )

    for mode in modes:
        if has_cl:
            run_cmd(
                [str(bash_path), str(build_script), mode, arch],
                cwd=base_dir,
                env=env,
                dry_run=dry_run,
            )
        else:
            assert vsdevcmd is not None
            command = (
                f'call "{vsdevcmd}" -host_arch=x64 -arch={arch} >NUL '
                f'&& "{bash_path}" "{build_script}" {mode} {arch}'
            )
            if dry_run:
                print(f"[dry-run] ({base_dir}) {command}")
            else:
                result = subprocess.run(
                    command,
                    cwd=base_dir,
                    check=False,
                    env=env,
                    shell=True,
                )
                if result.returncode != 0:
                    raise SystemExit(f"Windows {mode} build failed ({result.returncode})")
        if dry_run:
            print(f"[dry-run] Write Windows manifest for {mode} ({arch})")
        else:
            write_windows_manifest(base_dir, mode, arch)


def verify_artifacts(output_dir: Path, target_label: str, mode: str) -> None:
    modes = ("shared", "static") if mode == "all" else (mode,)
    verified: list[Path] = []
    missing_or_empty: list[str] = []

    def check_file(path: Path) -> None:
        if path.is_file() and path.stat().st_size > 0:
            verified.append(path)
        else:
            missing_or_empty.append(str(path))

    for item in modes:
        if target_label == "darwin":
            if item == "shared":
                for lib in LIBS:
                    check_file(output_dir / f"lib{lib}.dylib")
            else:
                for lib in LIBS:
                    check_file(output_dir / f"lib{lib}.darwin.a")
        elif target_label == "linux":
            if item == "shared":
                for lib in LIBS:
                    check_file(output_dir / f"lib{lib}.so")
            else:
                for lib in LIBS:
                    check_file(output_dir / f"lib{lib}.linux.a")
        elif target_label == "android":
            if item == "shared":
                for lib in LIBS:
                    check_file(output_dir / f"lib{lib}.so")
            else:
                for lib in LIBS:
                    check_file(output_dir / f"lib{lib}.android.a")
        elif target_label in {"ios", "iossim"}:
            for lib in LIBS:
                check_file(output_dir / f"lib{lib}.{target_label}.a")
        elif target_label == "windows":
            if item == "shared":
                for lib in LIBS:
                    check_file(output_dir / f"{lib}.lib")
                    dlls = sorted(
                        p
                        for p in (
                            *output_dir.glob(f"{lib}-*.dll"),
                            *output_dir.glob(f"{lib}.dll"),
                            *output_dir.glob(f"lib{lib}-*.dll"),
                            *output_dir.glob(f"lib{lib}.dll"),
                        )
                        if p.is_file() and p.stat().st_size > 0
                    )
                    if dlls:
                        verified.append(dlls[0])
                    else:
                        missing_or_empty.append(str(output_dir / f"{lib}-*.dll"))
            else:
                for lib in LIBS:
                    check_file(output_dir / f"{lib}_static.lib")
        else:
            raise SystemExit(f"Unsupported target: {target_label}")

    if missing_or_empty:
        formatted = "\n".join(f"  - {item}" for item in missing_or_empty)
        raise SystemExit(f"Missing or empty artifacts:\n{formatted}")
    for path in verified:
        print(f"Verified {path} ({path.stat().st_size} bytes)")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build FFmpeg native libraries for vendor/ffmpeg.")
    parser.add_argument(
        "--target",
        choices=("host", "android", "ios", "iossim"),
        default="host",
        help="Target platform family (default: host).",
    )
    parser.add_argument(
        "--mode",
        choices=("all", "shared", "static"),
        default=None,
        help="Build mode to run or verify (default: all for host/android, static for ios/iossim).",
    )
    parser.add_argument(
        "--arch",
        default=None,
        help="Target architecture override (x64/x86_64 or arm64/aarch64; auto-detected for host, arm64 default for mobile).",
    )
    parser.add_argument(
        "--target-os",
        choices=("darwin", "linux", "windows"),
        default=None,
        help="Host target OS override when --target=host (supports windows from Linux via msvc-wine).",
    )
    parser.add_argument(
        "--android-api",
        default=os.environ.get("ANDROID_API", "34"),
        help="Android API level (default: ANDROID_API or 34).",
    )
    parser.add_argument(
        "--ios-min-os",
        default=os.environ.get("IOS_MIN_OS") or os.environ.get("IOS_SIM_MIN") or "18.0",
        help="Minimum iOS / iOS Simulator deployment target (default: IOS_MIN_OS/IOS_SIM_MIN or 18.0).",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=os.cpu_count() or 1,
        help="Number of parallel build jobs (default: CPU count).",
    )
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Clone/checkout pinned FFmpeg commit and apply patches without building.",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify expected artifacts exist and are non-empty without building.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned actions and commands without modifying files or building.",
    )
    args = parser.parse_args(argv)
    if args.jobs < 1:
        parser.error("--jobs must be at least 1")
    if args.prepare_only and args.verify_only:
        parser.error("--prepare-only and --verify-only cannot be combined")
    if args.target != "host" and args.target_os is not None:
        parser.error("--target-os can only be used with --target host")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    base_dir = Path(__file__).resolve().parent
    host_os = detect_os()
    target = args.target
    mode = resolve_mode(target, args.mode)

    if target == "host":
        target_label = args.target_os or host_os
        arch = detect_arch(target_label, args.arch)
    else:
        target_label = target
        arch = detect_arch(target, args.arch)

    output_dir = base_dir / f"{target_label}_{arch}"

    if args.verify_only:
        verify_artifacts(output_dir, target_label, mode)
        return 0

    src_dir = prepare_source(base_dir, dry_run=args.dry_run)
    if args.prepare_only:
        return 0

    modes = ("shared", "static") if mode == "all" else (mode,)
    if target == "android":
        for item in modes:
            build_android_variant(
                src_dir=src_dir,
                out_dir=output_dir,
                arch=arch,
                mode=item,
                android_api=args.android_api,
                jobs=args.jobs,
                dry_run=args.dry_run,
            )
    elif target in {"ios", "iossim"}:
        build_ios_variant(
            src_dir=src_dir,
            out_dir=output_dir,
            target=target,
            arch=arch,
            ios_min_os=args.ios_min_os,
            jobs=args.jobs,
            dry_run=args.dry_run,
        )
    elif target_label == "windows":
        if host_os not in {"windows", "linux"}:
            raise SystemExit(f"Unsupported cross-OS target: {host_os} -> {target_label}")
        run_windows_build(base_dir, arch, modes, args.jobs, dry_run=args.dry_run)
    else:
        if target_label != host_os:
            raise SystemExit(f"Unsupported cross-OS target: {host_os} -> {target_label}")
        for item in modes:
            build_unix_variant(
                base_dir=base_dir,
                src_dir=src_dir,
                out_dir=output_dir,
                target_os=target_label,
                arch=arch,
                mode=item,
                jobs=args.jobs,
                dry_run=args.dry_run,
            )

    if not args.dry_run:
        verify_artifacts(output_dir, target_label, mode)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
