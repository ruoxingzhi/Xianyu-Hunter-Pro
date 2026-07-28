# Release Guide

项目版本由根目录 `VERSION` 管理。发布产物写入 `artifacts/`，该目录不会提交到 Git。

## 构建 Windows 包

安装依赖：

```powershell
python -m pip install -r requirements.txt
```

构建不含 APK 的 Windows 发布包：

```powershell
python .\build_release.py --apk-mode skip
```

也可以使用 PowerShell 入口：

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\scripts\build_release.ps1
```

输出：

```text
artifacts\release\XianyuHunterPro-<version>\
artifacts\release\XianyuHunterPro-<version>.zip
```

## 使用已有 APK

已有 HBuilderX APK 时，可以把它放入完整包：

```powershell
python .\build_release.py `
  --apk-mode existing `
  --existing-apk "C:\path\to\app.apk"
```

脚本会拒绝使用早于 App 源码的 APK。`--allow-stale-apk` 只用于本地诊断，不应生成正式版本。

## 自行构建 APK

Android 证书参数只能通过环境变量或命令行传入，禁止写入源码：

```powershell
$env:HUNTER_HBUILDERX_CLI = "C:\path\to\HBuilderX\cli.exe"
$env:HUNTER_ANDROID_KEYSTORE = "C:\private\release.keystore"
$env:HUNTER_ANDROID_CERT_ALIAS = "your-alias"
$env:HUNTER_ANDROID_CERT_PASSWORD = "your-password"
$env:HUNTER_ANDROID_STORE_PASSWORD = "your-password"

python .\build_release.py --apk-mode build
```

构建脚本会在临时目录生成 HBuilderX 配置并在结束后删除，不会把证书密码写入仓库或发布包。

## 发布资产命名

GitHub Release 使用以下命名：

```text
XianyuHunterPro-v<project-version>-Windows-x64.zip
XianyuHunterPro-v<project-version>-Android-v<app-version>.apk
SHA256SUMS.txt
```

项目版本与 Android `manifest.json` 中的应用版本分别管理，资产名必须如实标注两者。

## 发布前验证

```powershell
python -m unittest discover -s tests -v
python -m compileall -q src/server tests
ruff check src/server tests --select F
node --check src/browser_extension/content.js
node --check src/browser_extension/background.js
node --check src/browser_extension/launch_bridge.js
node --check src/browser_extension/close_bridge.js
```

还需要检查：

- ZIP 内存在 `XianyuHunterPro.exe`、`browser_extension/`、`README.txt`、`使用教程.md`、`LICENSE` 和 `VERSION.txt`。
- ZIP 内不存在 `.py`、`.db`、日志、缓存、开发 Profile、模型下载临时文件或签名证书。
- EXE 能完成最短启动检查，首次运行能够创建独立的 `data/` 和 `profiles/`。
- APK 非空、比 App 源码新，并且文件名标明真实应用版本。
- 对全部发布资产生成 `SHA256SUMS.txt`。

## GitHub Release

正式发布使用带 `v` 的标签，例如 `v1.11.0`。Release 说明至少包含功能摘要、安装步骤、升级提示、校验方式和安全声明。只上传经过上述检查的 ZIP、APK 和校验文件。
