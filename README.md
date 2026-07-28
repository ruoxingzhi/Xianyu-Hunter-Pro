<p align="center">
  <img src="src/mobile_app/static/logo.png" width="96" alt="Xianyu Hunter Pro logo">
</p>

<h1 align="center">Xianyu Hunter Pro</h1>

<p align="center">
  Windows 本地闲鱼商品监控工具，包含管理后台、浏览器 Profile、Android 客户端和可选的本地图片相似度筛选。
</p>

> [!IMPORTANT]
> 本项目与闲鱼、阿里巴巴集团及其关联公司无关。请遵守所在地法律法规、平台服务协议和访问频率限制，仅监控你有权访问的数据。项目不会提供账号、Cookie 或绕过平台安全机制的服务。

## 功能

- 按关键词、价格区间、排除词和匹配模式筛选商品。
- 每条规则最多配置 10 张参考图，使用本地 ONNX CLIP 模型进行相似度筛选。
- 管理多个独立 Chromium Profile，并按账号顺序循环轮换。
- 账号心跳、登录状态、运行时长和异常状态集中显示。
- 管理后台提供规则、统计、日志、收藏、账号和视觉模型管理。
- Android 客户端通过一次性配对码连接后端，接收实时状态与商品通知。
- Windows 单文件启动器负责后端启动、管理页打开和项目进程的安全退出。

## 架构

```mermaid
flowchart LR
    A["Chromium Profile + 扩展"] -->|心跳与商品数据| B["FastAPI 本地后端"]
    B --> C["SQLite 本地数据"]
    B --> D["Web 管理后台"]
    B <-->|WebSocket / HTTP| E["Android App"]
    B --> F["可选 ONNX 图片模型"]
```

所有账号状态、规则、收藏和运行数据默认保存在发布目录的 `data/` 与 `profiles/` 中，不需要云端数据库。

## 下载与使用

请从 [GitHub Releases](https://github.com/ruoxingzhi/Xianyu-Hunter-Pro/releases) 下载：

- `XianyuHunterPro-v1.11.0-Windows-x64.zip`：Windows 主程序和浏览器扩展。
- `XianyuHunterPro-v1.11.0-Android-v4.0.1.apk`：Android 客户端。
- `SHA256SUMS.txt`：发布文件校验值。

Windows 端首次使用：

1. 完整解压 ZIP，不要单独拖出 EXE。
2. 双击 `XianyuHunterPro.exe`。没有 READY 账号时会先打开账号配置中心。
3. 创建 Profile 并完成闲鱼登录，等待状态变为 `READY`。
4. 再次运行主程序，后端、管理后台和一个 READY Profile 会自动启动。
5. 在管理后台点击顶部的 App 配对码，在 Android 客户端中完成连接。

默认服务端口为 `8000`。手机与电脑需要能够互相访问；不要把该端口直接暴露到公网。

## 从源码运行

### 环境

- Windows 10/11 x64
- Python 3.11 或更高版本
- Chrome、Edge 或其他 Chromium 浏览器
- Node.js（仅用于扩展脚本语法检查）
- HBuilderX（仅在自行构建 Android App 时需要）

### 启动

```powershell
git clone https://github.com/ruoxingzhi/Xianyu-Hunter-Pro.git
cd Xianyu-Hunter-Pro
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python .\src\server\launcher.py
```

首次启动会在 `runtime/data/` 和 `runtime/profiles/` 创建本地运行数据。这些目录已被 Git 忽略。

## 图片识别模型

图片识别是可选功能。进入管理后台的“监控规则 -> 视觉模型”，点击“一键配置模型”即可从国内镜像下载并验证模型。模型不可用、图片下载失败或推理超时时，系统会明确显示降级状态，并继续使用关键词和价格规则，避免阻断普通监控。

## Android 源码

uni-app 项目位于 `src/mobile_app/`，实际页面入口是：

```text
src/mobile_app/pages/index/index.vue
```

使用 HBuilderX 导入 `src/mobile_app/` 后，可以使用自己的 Android 证书构建。证书文件和密码不得提交到仓库。

## 构建 Windows 发布包

```powershell
python .\build_release.py --apk-mode skip
```

版本默认读取根目录的 `VERSION`。输出位置：

```text
artifacts/release/XianyuHunterPro-<version>/
artifacts/release/XianyuHunterPro-<version>.zip
```

完整构建参数和 Android 打包方式见 [RELEASE.md](RELEASE.md)。

## 验证

```powershell
python -m unittest discover -s tests -v
python -m compileall -q src/server tests
ruff check src/server tests --select F
node --check src/browser_extension/content.js
```

## 安全与隐私

- 管理后台和 App 使用本机生成的令牌与短时配对码。
- Cookie、数据库、Profile、日志、模型和证书均不应提交到 Git。
- 迁移或反馈问题前，请先删除日志中的账号信息、局域网地址和商品隐私数据。
- 安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开敏感复现信息。

## 参与贡献

版本变化见 [CHANGELOG.md](CHANGELOG.md)。提交问题或代码前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。本项目采用 [MIT License](LICENSE)。
