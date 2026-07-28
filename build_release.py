#!/usr/bin/env python
# -*- coding: utf-8 -*-
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parent
VERSION_FILE = ROOT / "VERSION"
SRC = ROOT / "src"
SERVER_SRC = SRC / "server"
EXTENSION_SRC = SRC / "browser_extension"
MOBILE_APP = SRC / "mobile_app"
PACKAGING = ROOT / "packaging"
PYINSTALLER_DIR = PACKAGING / "pyinstaller"
RELEASE_ASSETS = PACKAGING / "release_assets"
ICON_DIR = PACKAGING / "icons"
ARTIFACTS = ROOT / "artifacts"
BUILD_ROOT = ARTIFACTS / "build"
DIST_ROOT = ARTIFACTS / "dist"
DEFAULT_RELEASE_ROOT = ARTIFACTS / "release"
RELEASE_ROOT = DEFAULT_RELEASE_ROOT
OBFUSCATED_EXTENSION_DIR = BUILD_ROOT / "browser_extension_obfuscated"

PACKAGE_PREFIX = "XianyuHunterPro"
MAIN_EXE = DIST_ROOT / "XianyuHunterPro.exe"
APK_RELEASE_NAME = "XianyuHunterPro-Android.apk"
DEFAULT_RELEASE_VERSION = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.is_file() else "1.0.0"
EXTENSION_FILES = (
    "manifest.json",
    "content.js",
    "background.js",
    "close_bridge.js",
    "launch_bridge.js",
)

VISUAL_RUNTIME_MODULES = (
    ("PIL", "Pillow"),
    ("numpy", "numpy"),
    ("onnxruntime", "onnxruntime"),
)

def detect_hbuilderx_cli() -> Path:
    configured = str(os.environ.get("HUNTER_HBUILDERX_CLI") or "").strip()
    if configured:
        return Path(configured).expanduser()
    candidates = [
        Path.home() / "Desktop" / "HBuilderX" / "cli.exe",
        Path(r"C:\Program Files\HBuilderX\cli.exe"),
        Path(r"C:\Program Files (x86)\HBuilderX\cli.exe"),
    ]
    discovered = shutil.which("cli.exe")
    if discovered:
        candidates.insert(0, Path(discovered))
    return next((path for path in candidates if path.is_file()), candidates[0])


DEFAULT_HBUILDERX_CLI = detect_hbuilderx_cli()
DEFAULT_UNIAPP_PROJECT = MOBILE_APP
# Android 签名相关默认值——绝不硬编码敏感信息。
# 必须通过环境变量或命令行参数传入，否则脚本在需要打包 APK 时会报错。
DEFAULT_KEYSTORE = Path(os.environ.get("HUNTER_ANDROID_KEYSTORE", "")) if os.environ.get("HUNTER_ANDROID_KEYSTORE") else None
DEFAULT_CERT_ALIAS = os.environ.get("HUNTER_ANDROID_CERT_ALIAS", "")
DEFAULT_CERT_PASSWORD = os.environ.get("HUNTER_ANDROID_CERT_PASSWORD", "")
DEFAULT_STORE_PASSWORD = os.environ.get("HUNTER_ANDROID_STORE_PASSWORD", DEFAULT_CERT_PASSWORD)
DEFAULT_ANDROID_PACKAGE = os.environ.get("HUNTER_ANDROID_PACKAGE", "xianyu.xianyujiankong")

APP_REQUIRED_FILES = (
    "manifest.json",
    "pages.json",
    "App.vue",
    "main.js",
    "pages/index/index.vue",
)

APP_REQUIRED_DIRS = (
    "pages",
    "pages/index",
    "static",
)

APP_GITIGNORE_LINES = (
    "node_modules/",
    "unpackage/cache/",
    "unpackage/dist/",
    "unpackage/release/",
    ".hbuilderx/",
    ".DS_Store",
)

TEXT_SUFFIXES = {
    ".py",
    ".js",
    ".json",
    ".html",
    ".md",
    ".txt",
    ".bat",
    ".ps1",
    ".spec",
    ".vue",
    ".scss",
    ".css",
}

MOJIBAKE_MARKERS = tuple(
    chr(codepoint)
    for codepoint in (
        0xFFFD,
        0x95C2,
        0x7490,
        0x9983,
        0x5A34,
        0x941A,
        0x95B0,
        0x951B,
        0x6D63,
    )
)


class BuildError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, flush=True)


def normalize_version(version: str) -> str:
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_")
    if not version or any(char not in allowed for char in version):
        raise BuildError("Version may only contain letters, numbers, dot, dash, and underscore.")
    return version


def require_file(path: Path, label: str | None = None) -> None:
    if not path.is_file():
        raise BuildError(f"Missing {label or 'file'}: {path}")


def require_dir(path: Path, label: str | None = None) -> None:
    if not path.is_dir():
        raise BuildError(f"Missing {label or 'directory'}: {path}")


def safe_reset_dir(path: Path, parent: Path) -> None:
    parent_resolved = parent.resolve()
    path_resolved = path.resolve()
    try:
        path_resolved.relative_to(parent_resolved)
    except ValueError as exc:
        raise BuildError(f"Refusing to remove directory outside {parent_resolved}: {path_resolved}") from exc
    last_error: Exception | None = None
    for attempt in range(8):
        try:
            if path.exists():
                if not path.is_dir():
                    raise BuildError(f"Build path exists but is not a directory: {path}")
                shutil.rmtree(path)
            path.mkdir(parents=True, exist_ok=True)
            return
        except BuildError:
            raise
        except PermissionError as exc:
            last_error = exc
            time.sleep(0.25 * (attempt + 1))
        except OSError as exc:
            last_error = exc
            time.sleep(0.25 * (attempt + 1))
    raise BuildError(f"Cannot reset build directory after retries: {path}: {last_error}") from last_error


def clean_parent_for(path: Path) -> Path:
    path_resolved = path.resolve()
    artifacts_resolved = ARTIFACTS.resolve()
    try:
        path_resolved.relative_to(artifacts_resolved)
        return ARTIFACTS
    except ValueError:
        return path_resolved.parent


def copy_file(src: Path, dst: Path) -> None:
    require_file(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def display_cmd(cmd: Sequence[object], hidden: Iterable[str] = ()) -> str:
    hidden_values = {value for value in hidden if value}
    parts: list[str] = []
    for part in map(str, cmd):
        shown = "******" if part in hidden_values else part
        if " " in shown or "\t" in shown:
            shown = f'"{shown}"'
        parts.append(shown)
    return " ".join(parts)


def run_command(
    cmd: Sequence[object],
    *,
    cwd: Path = ROOT,
    hidden: Iterable[str] = (),
    check: bool = True,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    log(f"\n> {display_cmd(cmd, hidden)}")
    completed = subprocess.run(
        [str(part) for part in cmd],
        cwd=str(cwd),
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.STDOUT if capture else None,
    )
    if capture and completed.stdout:
        print(completed.stdout.rstrip(), flush=True)
    if check and completed.returncode != 0:
        raise BuildError(f"Command failed with exit code {completed.returncode}: {display_cmd(cmd, hidden)}")
    return completed


def clean_artifacts(*, keep_dist: bool = False) -> None:
    paths = (BUILD_ROOT, RELEASE_ROOT) if keep_dist else (BUILD_ROOT, DIST_ROOT, RELEASE_ROOT)
    for path in paths:
        safe_reset_dir(path, clean_parent_for(path))
    for cache_name in ("__pycache__", ".pytest_cache"):
        for cache in ROOT.rglob(cache_name):
            if ARTIFACTS in cache.parents:
                continue
            if cache.is_dir():
                try:
                    shutil.rmtree(cache)
                except OSError as exc:
                    raise BuildError(f"Cannot remove cache directory: {cache}: {exc}") from exc


def ensure_icon() -> Path:
    ICON_DIR.mkdir(parents=True, exist_ok=True)
    ico_path = ICON_DIR / "xianyu_hunter.ico"
    sizes = [16, 24, 32, 48, 64, 128, 256]
    images: list[Image.Image] = []
    for size in sizes:
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle(
            (1, 1, size - 2, size - 2),
            radius=max(3, size // 5),
            fill=(18, 24, 38, 255),
        )
        draw.ellipse(
            (size * 0.18, size * 0.16, size * 0.82, size * 0.74),
            fill=(31, 184, 120, 255),
        )
        draw.polygon(
            [
                (size * 0.32, size * 0.73),
                (size * 0.52, size * 0.92),
                (size * 0.62, size * 0.70),
            ],
            fill=(31, 184, 120, 255),
        )
        font_size = max(8, int(size * 0.42))
        try:
            font = ImageFont.truetype("arialbd.ttf", font_size)
        except OSError:
            font = ImageFont.load_default()
        text = "X"
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text(
            ((size - (bbox[2] - bbox[0])) / 2, (size - (bbox[3] - bbox[1])) / 2 - size * 0.05),
            text,
            font=font,
            fill=(255, 255, 255, 255),
        )
        images.append(img)
    images[-1].save(ico_path, sizes=[(s, s) for s in sizes], append_images=images[:-1])
    return ico_path


def prepare_extension(mode: str) -> Path:
    safe_reset_dir(OBFUSCATED_EXTENSION_DIR, BUILD_ROOT)
    for name in ("manifest.json", "background.js", "close_bridge.js", "launch_bridge.js"):
        copy_file(EXTENSION_SRC / name, OBFUSCATED_EXTENSION_DIR / name)
    source_bytes = (EXTENSION_SRC / "content.js").read_bytes()
    output = OBFUSCATED_EXTENSION_DIR / "content.js"

    if mode == "source":
        output.write_bytes(source_bytes)
        run_command(["node", "--check", output])
        if output.read_bytes() != source_bytes:
            raise BuildError("Browser extension source copy mismatch.")
        log("Browser extension packaged as byte-for-byte source copy to preserve runtime behavior.")
        return OBFUSCATED_EXTENSION_DIR

    payload = base64.b64encode(source_bytes).decode("ascii")
    wrapped = (
        "(function(){'use strict';"
        f"const p='{payload}';"
        "const s=decodeURIComponent(Array.prototype.map.call(atob(p),"
        "c=>'%'+('00'+c.charCodeAt(0).toString(16)).slice(-2)).join(''));"
        "(0,eval)(s);"
        "})();\n"
    )
    output.write_text(wrapped, encoding="utf-8")
    run_command(["node", "--check", output])
    roundtrip = base64.b64decode(payload)
    if roundtrip != source_bytes:
        raise BuildError("Browser extension pack round-trip mismatch.")
    return OBFUSCATED_EXTENSION_DIR


def validate_text_encoding(paths: Sequence[Path]) -> None:
    issues: list[str] = []
    ignored_parts = {"artifacts", "__pycache__", "runtime"}
    for root in paths:
        if root.is_file():
            candidates = [root]
        else:
            candidates = [p for p in root.rglob("*") if p.is_file()]
        for path in candidates:
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            if any(part in ignored_parts for part in path.parts):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            markers = [marker for marker in MOJIBAKE_MARKERS if marker in text]
            if markers:
                issues.append(f"{path}: {', '.join(markers)}")
    if issues:
        raise BuildError("Mojibake or invalid UTF-8 markers found:\n" + "\n".join(issues[:80]))


def validate_backend_inputs() -> None:
    require_file(ROOT / "LICENSE", "open-source license")
    require_file(PYINSTALLER_DIR / "hunter_pro.spec", "PyInstaller spec")
    require_file(SERVER_SRC / "launcher.py", "unified launcher")
    require_file(SERVER_SRC / "admin.html", "admin HTML")
    require_file(EXTENSION_SRC / "manifest.json", "browser extension manifest")
    require_file(EXTENSION_SRC / "content.js", "browser extension content script")
    require_file(EXTENSION_SRC / "launch_bridge.js", "browser extension launch bridge")
    for name in ("Start-Backend.bat", "Account-Setup.bat", "README.txt", "使用教程.md"):
        require_file(RELEASE_ASSETS / name, "release asset")


def validate_visual_runtime_dependencies() -> None:
    missing = [package for module, package in VISUAL_RUNTIME_MODULES if importlib.util.find_spec(module) is None]
    if missing:
        raise BuildError(
            "Missing visual inference build dependencies: "
            + ", ".join(missing)
            + ". Run `python -m pip install -r requirements.txt` in the same Python environment used for packaging, "
            + "then rebuild the release."
        )


def validate_pyinstaller_warnings() -> None:
    warn_file = BUILD_ROOT / "pyinstaller" / "hunter_pro" / "warn-hunter_pro.txt"
    if not warn_file.is_file():
        return
    text = warn_file.read_text(encoding="utf-8", errors="replace")
    missing_modules = {
        match.group("module")
        for match in re.finditer(
            r"^missing module named (?P<quote>['\"]?)(?P<module>[^'\"\s]+)(?P=quote)\s+-",
            text,
            flags=re.MULTILINE,
        )
    }
    required_missing: list[str] = []
    for module, package in VISUAL_RUNTIME_MODULES:
        if module in missing_modules:
            required_missing.append(package)
    if required_missing:
        raise BuildError(
            "PyInstaller did not bundle required visual inference dependencies: "
            + ", ".join(sorted(set(required_missing)))
            + f". See {warn_file}"
        )


def build_backend_exe() -> None:
    validate_backend_inputs()
    validate_visual_runtime_dependencies()
    ensure_icon()
    build_work = BUILD_ROOT / "pyinstaller"
    build_work.mkdir(parents=True, exist_ok=True)
    DIST_ROOT.mkdir(parents=True, exist_ok=True)
    run_command(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--clean",
            "--noconfirm",
            "--distpath",
            DIST_ROOT,
            "--workpath",
            build_work,
            PYINSTALLER_DIR / "hunter_pro.spec",
        ]
    )
    require_file(MAIN_EXE, "built executable")
    validate_pyinstaller_warnings()


def apply_binary_packing(pack_mode: str) -> None:
    if pack_mode == "off":
        log("Binary packing disabled by --pack-mode off.")
        return
    upx = shutil.which("upx")
    if not upx:
        message = "UPX not found; PyInstaller still built a one-file executable without external source files."
        if pack_mode == "required":
            raise BuildError(message)
        log(message)
        return
    run_command([upx, "--best", "--lzma", MAIN_EXE])


def validate_app_project(project: Path) -> None:
    require_dir(project, "HBuilderX app project")
    for relative in APP_REQUIRED_DIRS:
        require_dir(project / relative, f"HBuilderX app project directory {relative}")
    missing = [relative for relative in APP_REQUIRED_FILES if not (project / relative).is_file()]
    if missing:
        raise BuildError(f"HBuilderX app project is not complete. Missing: {', '.join(missing)}")
    ensure_app_gitignore(project)


def ensure_app_gitignore(project: Path) -> None:
    gitignore = project / ".gitignore"
    lines = gitignore.read_text(encoding="utf-8", errors="ignore").splitlines() if gitignore.exists() else []
    lines = [line for line in lines if line.strip() != "unpackage/"]
    normalized = {line.strip() for line in lines if line.strip()}
    changed = False
    for line in APP_GITIGNORE_LINES:
        if line not in normalized:
            lines.append(line)
            changed = True
    if changed:
        gitignore.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def sync_mobile_index(project: Path) -> None:
    source = MOBILE_APP / "index.vue"
    target = project / "pages" / "index" / "index.vue"
    require_file(source, "current mobile_app/index.vue")
    require_file(target, "HBuilderX pages/index/index.vue")
    if source.resolve() != target.resolve():
        shutil.copy2(source, target)


def write_hbuilder_pack_config(
    *,
    project: Path,
    keystore: Path,
    cert_alias: str,
    cert_password: str,
    store_password: str,
    android_package: str,
) -> Path:
    require_file(keystore, "Android keystore")
    config = {
        "project": str(project),
        "platform": "android",
        "iscustom": False,
        "safemode": False,
        "isconfusion": False,
        "splashads": False,
        "rpads": False,
        "pushads": False,
        "exchange": False,
        "android": {
            "packagename": android_package,
            "androidpacktype": "0",
            "certalias": cert_alias,
            "certfile": str(keystore),
            "certpassword": cert_password,
            "storepassword": store_password,
        },
    }
    config_path = Path(tempfile.gettempdir()) / "xianyu_hbuilderx_pack_config.json"
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    return config_path


def newest_apk(apk_dir: Path) -> Path | None:
    apks = [path for path in apk_dir.glob("*.apk") if path.is_file() and path.stat().st_size > 0]
    return max(apks, key=lambda path: path.stat().st_mtime) if apks else None


def find_new_apk(apk_dir: Path, started_at: float) -> Path | None:
    candidates = [
        path
        for path in apk_dir.glob("*.apk")
        if path.is_file() and path.stat().st_size > 0 and path.stat().st_mtime >= started_at - 2
    ]
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None


def wait_for_new_apk(apk_dir: Path, started_at: float, timeout_seconds: int) -> Path:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        candidate = find_new_apk(apk_dir, started_at)
        if candidate:
            size = candidate.stat().st_size
            time.sleep(2)
            if candidate.exists() and candidate.stat().st_size == size:
                return candidate
        time.sleep(5)
    raise BuildError(f"APK build timed out, and no new APK was found in {apk_dir}")


def extract_download_url(output: str) -> str | None:
    urls = re.findall(r"https?://[^\s\"'<>）)]+", output)
    for url in urls:
        cleaned = url.rstrip("，。,.")
        if "service.dcloud.net.cn/build/download" in cleaned or ".apk" in cleaned.lower():
            return cleaned
    return urls[0].rstrip("，。,.") if urls else None


def download_apk(url: str, apk_dir: Path) -> Path:
    apk_dir.mkdir(parents=True, exist_ok=True)
    target = apk_dir / f"__UNI__F19CB29__{datetime.now().strftime('%Y%m%d%H%M%S')}.apk"
    temp_target = target.with_suffix(".apk.download")
    log(f"Downloading APK from HBuilderX CLI URL: {url}")
    with urllib.request.urlopen(url, timeout=300) as response:
        with temp_target.open("wb") as file:
            shutil.copyfileobj(response, file)
    if temp_target.stat().st_size <= 0:
        temp_target.unlink(missing_ok=True)
        raise BuildError("Downloaded APK is empty.")
    temp_target.replace(target)
    return target


def open_hbuilderx(cli: Path, wait_seconds: int) -> None:
    require_file(cli, "HBuilderX CLI")
    run_command([cli, "open"], capture=True, check=False)
    if wait_seconds > 0:
        time.sleep(wait_seconds)


def build_apk(
    *,
    cli: Path,
    project: Path,
    keystore: Path,
    cert_alias: str,
    cert_password: str,
    store_password: str,
    android_package: str,
    timeout_seconds: int,
    open_before_pack: bool,
    open_wait_seconds: int,
    sync_index: bool,
) -> Path:
    validate_app_project(project)
    if sync_index:
        sync_mobile_index(project)
    apk_dir = project / "unpackage" / "release" / "apk"
    apk_dir.mkdir(parents=True, exist_ok=True)
    started_at = time.time()
    if open_before_pack:
        open_hbuilderx(cli, open_wait_seconds)

    config_path = write_hbuilder_pack_config(
        project=project,
        keystore=keystore,
        cert_alias=cert_alias,
        cert_password=cert_password,
        store_password=store_password,
        android_package=android_package,
    )
    try:
        completed = run_command([cli, "pack", "--config", config_path], hidden=(cert_password, store_password), capture=True)
    finally:
        config_path.unlink(missing_ok=True)
    local_apk = find_new_apk(apk_dir, started_at)
    if local_apk:
        return local_apk
    url = extract_download_url(completed.stdout or "")
    if url:
        return download_apk(url, apk_dir)
    return wait_for_new_apk(apk_dir, started_at, timeout_seconds)


def use_existing_apk(project: Path) -> Path:
    validate_app_project(project)
    apk = newest_apk(project / "unpackage" / "release" / "apk")
    if apk is None:
        raise BuildError("No existing APK found. Use --apk-mode build to create one with HBuilderX CLI.")
    return apk


def newest_app_source_mtime(project: Path) -> float:
    ignored_parts = {"unpackage", "node_modules", ".hbuilderx"}
    newest = 0.0
    for path in project.rglob("*"):
        if not path.is_file():
            continue
        if any(part in ignored_parts for part in path.parts):
            continue
        if path.suffix.lower() in {".vue", ".js", ".json", ".scss", ".css", ".html"}:
            newest = max(newest, path.stat().st_mtime)
    return newest


def validate_existing_apk_fresh(apk: Path, project: Path, allow_stale: bool) -> None:
    if allow_stale:
        return
    newest_source = newest_app_source_mtime(project)
    if newest_source and apk.stat().st_mtime + 2 < newest_source:
        raise BuildError(
            "Existing APK is older than the mobile app source. "
            "Use --apk-mode build to rebuild it, or pass --allow-stale-apk only for local diagnostics."
        )


def use_existing_apk_file(apk: Path) -> Path:
    require_file(apk, "existing APK")
    if apk.suffix.lower() != ".apk":
        raise BuildError(f"Existing APK path must end with .apk: {apk}")
    if apk.stat().st_size <= 0:
        raise BuildError(f"Existing APK is empty: {apk}")
    return apk


def create_release_tree(package_dir: Path, apk: Path | None, extension_dir: Path, version: str) -> None:
    safe_reset_dir(package_dir, RELEASE_ROOT)
    (package_dir / "data").mkdir(parents=True, exist_ok=True)
    (package_dir / "profiles").mkdir(parents=True, exist_ok=True)
    (package_dir / "data" / ".keep").write_text("", encoding="utf-8")
    (package_dir / "profiles" / ".keep").write_text("", encoding="utf-8")
    copy_file(MAIN_EXE, package_dir / MAIN_EXE.name)
    copy_file(ROOT / "LICENSE", package_dir / "LICENSE")
    (package_dir / "VERSION.txt").write_text(f"{version}\n", encoding="utf-8")
    for name in ("Start-Backend.bat", "Account-Setup.bat", "README.txt", "使用教程.md"):
        copy_file(RELEASE_ASSETS / name, package_dir / name)
    for name in EXTENSION_FILES:
        copy_file(extension_dir / name, package_dir / "browser_extension" / name)
    if apk:
        copy_file(apk, package_dir / APK_RELEASE_NAME)


def zip_release(package_dir: Path, zip_path: Path) -> None:
    if zip_path.exists():
        if zip_path.is_dir():
            raise BuildError(f"Zip output path is a directory: {zip_path}")
        try:
            zip_path.unlink()
        except OSError as exc:
            raise BuildError(f"Cannot remove old zip: {zip_path}: {exc}") from exc
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for path in sorted(package_dir.rglob("*")):
                if path.is_file():
                    archive.write(path, (Path(package_dir.name) / path.relative_to(package_dir)).as_posix())
    except OSError as exc:
        raise BuildError(f"Cannot create release zip: {zip_path}: {exc}") from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build Xianyu Hunter Pro release zip.")
    parser.add_argument(
        "--version",
        default=DEFAULT_RELEASE_VERSION,
        help=f"Release version suffix. Default: {DEFAULT_RELEASE_VERSION} from VERSION.",
    )
    parser.add_argument("--release-root", type=Path, default=DEFAULT_RELEASE_ROOT, help="Directory used for release tree and zip.")
    parser.add_argument("--skip-exe", action="store_true", help="Reuse existing artifacts/dist/XianyuHunterPro.exe.")
    parser.add_argument(
        "--pack-mode",
        choices=("auto", "required", "off"),
        default="auto",
        help="auto: use UPX when available; required: fail if UPX is missing; off: skip binary packing.",
    )
    parser.add_argument(
        "--apk-mode",
        choices=("build", "existing", "skip"),
        default="build",
        help="build: run HBuilderX CLI; existing: copy latest existing APK; skip: omit APK.",
    )
    parser.add_argument(
        "--extension-mode",
        choices=("source", "wrapped"),
        default="source",
        help="source: byte-for-byte content.js copy; wrapped: base64 eval wrapper with round-trip check.",
    )
    parser.add_argument("--hbuilderx-cli", type=Path, default=DEFAULT_HBUILDERX_CLI)
    parser.add_argument("--uniapp-project", type=Path, default=DEFAULT_UNIAPP_PROJECT)
    parser.add_argument("--existing-apk", type=Path, help="Use this exact APK when --apk-mode existing is selected.")
    parser.add_argument(
        "--keystore",
        type=Path,
        default=DEFAULT_KEYSTORE,
        help="Path to Android keystore. Defaults to HUNTER_ANDROID_KEYSTORE env var. Required when --apk-mode build is used.",
    )
    parser.add_argument(
        "--cert-alias",
        default=DEFAULT_CERT_ALIAS,
        help="Certificate alias. Defaults to HUNTER_ANDROID_CERT_ALIAS env var.",
    )
    parser.add_argument(
        "--cert-password",
        default=DEFAULT_CERT_PASSWORD,
        help="Certificate password. Defaults to HUNTER_ANDROID_CERT_PASSWORD env var.",
    )
    parser.add_argument(
        "--store-password",
        default=DEFAULT_STORE_PASSWORD,
        help="Keystore password. Defaults to HUNTER_ANDROID_STORE_PASSWORD env var.",
    )
    parser.add_argument("--android-package", default=DEFAULT_ANDROID_PACKAGE)
    parser.add_argument("--apk-timeout", type=int, default=1800)
    parser.add_argument("--allow-stale-apk", action="store_true", help="Allow --apk-mode existing when APK is older than app source.")
    parser.add_argument("--no-open-hbuilderx", action="store_true")
    parser.add_argument("--open-wait", type=int, default=8)
    parser.add_argument("--no-sync-mobile-index", action="store_true")
    parser.add_argument("--skip-clean", action="store_true", help="Do not clear artifacts before building.")
    parser.add_argument(
        "--skip-encoding-audit",
        action="store_true",
        help="Skip UTF-8/mojibake audit. Use only for emergency local diagnostics.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        global RELEASE_ROOT
        RELEASE_ROOT = args.release_root.resolve()
        version = normalize_version(args.version)
        if not args.skip_clean:
            clean_artifacts(keep_dist=args.skip_exe)
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        BUILD_ROOT.mkdir(parents=True, exist_ok=True)
        DIST_ROOT.mkdir(parents=True, exist_ok=True)
        if RELEASE_ROOT.exists() and not RELEASE_ROOT.is_dir():
            raise BuildError(f"Release root exists but is not a directory: {RELEASE_ROOT}")
        RELEASE_ROOT.mkdir(parents=True, exist_ok=True)

        if not args.skip_encoding_audit:
            validate_text_encoding([SRC, PACKAGING, ROOT / "RELEASE.md", ROOT / "build_release.py"])

        extension_dir = prepare_extension(args.extension_mode)

        if args.skip_exe:
            validate_visual_runtime_dependencies()
            require_file(MAIN_EXE, "existing executable")
            validate_pyinstaller_warnings()
        else:
            build_backend_exe()
            apply_binary_packing(args.pack_mode)

        if args.apk_mode == "build":
            apk = build_apk(
                cli=args.hbuilderx_cli,
                project=args.uniapp_project,
                keystore=args.keystore,
                cert_alias=args.cert_alias,
                cert_password=args.cert_password,
                store_password=args.store_password,
                android_package=args.android_package,
                timeout_seconds=args.apk_timeout,
                open_before_pack=not args.no_open_hbuilderx,
                open_wait_seconds=args.open_wait,
                sync_index=not args.no_sync_mobile_index,
            )
        elif args.apk_mode == "existing":
            apk = use_existing_apk_file(args.existing_apk) if args.existing_apk else use_existing_apk(args.uniapp_project)
            validate_existing_apk_fresh(apk, args.uniapp_project, args.allow_stale_apk)
        else:
            apk = None

        package_dir = RELEASE_ROOT / f"{PACKAGE_PREFIX}-{version}"
        zip_path = RELEASE_ROOT / f"{PACKAGE_PREFIX}-{version}.zip"
        create_release_tree(package_dir, apk, extension_dir, version)
        zip_release(package_dir, zip_path)

        log("\nRelease package created:")
        # 用 as_posix() 把 Windows 反斜杠改成正斜杠，避免某些 shell（git bash 等）
        # 把 "artifacts\release_xxx" 中的 \r 当成回车控制符吃掉，导致输出错乱。
        log(package_dir.as_posix())
        log(zip_path.as_posix())
        if apk:
            log(f"Included APK: {Path(apk).as_posix()}")
        return 0
    except BuildError as exc:
        print(f"\nBuild failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
