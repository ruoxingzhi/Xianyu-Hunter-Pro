# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

try:
    from PyInstaller.utils.hooks import collect_dynamic_libs
except Exception:
    collect_dynamic_libs = None

ROOT = Path.cwd()
SRC = ROOT / "src"
SERVER = SRC / "server"
ICON = ROOT / "packaging" / "icons" / "xianyu_hunter.ico"

try:
    ONNXRUNTIME_BINARIES = collect_dynamic_libs("onnxruntime") if collect_dynamic_libs else []
except Exception:
    ONNXRUNTIME_BINARIES = []

a = Analysis(
    [str(SERVER / "launcher.py")],
    pathex=[str(SERVER), str(SRC)],
    binaries=ONNXRUNTIME_BINARIES,
    datas=[
        (str(SERVER / "admin.html"), "server"),
    ],
    hiddenimports=[
        "main",
        "database",
        "profile_launcher",
        "runtime_logging",
        "runtime_paths",
        "runtime_auth",
        "run_server",
        "account_setup",
        "start_monitor_profile",
        "service_watchdog",
        "safe_exit",
        "visual_matcher",
        "jieba",
        "psutil",
        "numpy",
        "onnxruntime",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "charset_normalizer",
        "charset_normalizer.cd",
        "charset_normalizer.md",
        "mypy",
    ],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="XianyuHunterPro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON) if ICON.exists() else None,
)
