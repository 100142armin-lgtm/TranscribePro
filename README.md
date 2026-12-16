# TranscribePro2.0

开源的 Windows 双向实时语音转录与同声传译桌面软件。既可接入云端 API（Google Gemini / Groq 等）实现极速低延迟翻译，也支持一键切换 **100% 本机离线私密模式**（faster-whisper + Ollama + 离线神经网络人声），全程数据不出网。

**[下载最新版本（Windows x64）](https://github.com/100142armin-lgtm/TranscribePro/releases/latest)** · [全部历史版本](https://github.com/100142armin-lgtm/TranscribePro/releases) · [桌面端开发文档](TranscribePro%20Desktop/README.md)

> **安装说明**：前往 Releases 下载最新的 `TranscribePro-Setup-<版本号>.exe` 运行安装即可。安装后软件内置自动更新检测，后续有新版本时会收到弹窗提醒并支持一键升级。

---

## 核心功能

- **双向实时同声传译**
  - **听对方（接收）**：实时捕获电脑或通话软件中对方的外语声音，转为双语字幕并可开启中文语音播报；支持桌面悬浮双语字幕窗口。
  - **说给对方（发送）**：说出中文后自动翻译并合成为外语语音，通过虚拟声卡直接送入通话软件麦克风，实现跨语言实时对话。
- **云端 / 私密模式一键秒切**
  - 顶部内置 **`☁️ 云端 | 🔒 私密`** 快捷切换开关，随时按需切换并无损保留原配置。
  - **云端模式（一键配齐）**：在「设置 → 服务与模型」中直接粘贴 Google Gemini（`AIza...`）或 Groq（`gsk_...`）API Key，自动识别并配好推荐模型与默认参数，无需手动挑选。
  - **私密模式（100% 本机离线）**：面向内部保密沟通。自动检测电脑内存、显存与磁盘空间（配置不足时自动保护防卡死），软件内直接下载管理本地翻译与语音识别模型；内置中 / 英 / 欧葡 / 巴葡 / 法 / 西 / 德 / 意离线神经网络语音，无需配置 Windows 系统语音包。
- **精细语种支持**
  - 支持 40+ 语种互译，细分 **葡萄牙语（欧洲/非洲 `pt-PT`）** 与 **葡萄牙语（巴西 `pt-BR`）**，云端与离线模式口音和用词保持一致。
- **会议记录与协作工具**
  - 本地会话历史与可检索录音库（支持收藏与回放）
  - 自定义术语库（支持导入/导出）与常用短语快捷发送
  - AI 会议纪要生成，支持导出为 `TXT`、`SRT`、`JSON`、`DOCX`

---

## 适配虚拟声卡下载（双向语音通话必需）

要将翻译后的语音直接发给通话对方（Teams / Zoom / 微信 / Discord / Google Meet 等），需在电脑上安装一款虚拟声卡。**Windows 用户二选一即可**：

### 方案一：VB-CABLE 虚拟声卡（首选推荐）
- **官方下载**：[https://vb-audio.com/Cable/](https://vb-audio.com/Cable/)
- **特点**：轻量、延迟低、配置最简单，适合绝大多数 Windows 电脑。
- **安装与设置**：
  1. 下载 ZIP 压缩包并完整解压，右键以**管理员身份**运行 `VBCABLE_Setup_x64.exe` 安装驱动，完成后**重启电脑**。
  2. 在 TranscribePro2.0「说给对方」中，将播放设备选为 `CABLE Input`。
  3. 在通话软件的音频设置中，将麦克风选为 `CABLE Output`。

### 方案二：SteelSeries GG — Sonar（防蓝屏兼容替代）
- **官方下载**：[https://steelseries.com/gg](https://steelseries.com/gg)
- **特点**：若个别电脑安装 VB-CABLE 出现蓝屏或驱动冲突，请卸载 VB-CABLE 并改用本方案。TranscribePro2.0 已针对 Sonar 深度优化语音断句与音频路由。
- **安装与设置**：
  1. 安装并打开 SteelSeries GG → 左侧进入 **Sonar** → 开启 **主播模式（Streamer Mode）**。
  2. 在 Sonar 混音器中，确保 **辅助输入（Aux）** 通道仅开启推流输出（Stream），关闭个人耳机监听（避免自己听到回声）。
  3. 在 TranscribePro2.0「说给对方」中，将播放设备选为 `SteelSeries Sonar - Aux`。
  4. 在通话软件的音频设置中，将麦克风选为 `SteelSeries Sonar - Stream`。

### macOS（Apple Silicon）
- **BlackHole 虚拟声卡**：[官方下载](https://existential.audio/blackhole/download/?code=2015791001) · [GitHub](https://github.com/ExistentialAudio/BlackHole) · [macOS 配置指南](docs/MACOS_INSTALL_GUIDE.md)
- Homebrew 安装命令：`brew install blackhole-2ch blackhole-16ch`

---

## 私密模式运行环境（可选）

仅在使用 **🔒 私密模式（离线本地翻译）** 时需要安装 Ollama；若日常仅使用云端 API 可跳过此步：

- **Ollama 官方下载**：[https://ollama.com/download](https://ollama.com/download)
- **推荐硬件配置**（安装 Ollama 后，在软件内直接一键拉取对应模型，无需操作命令行）：
  - **6–8 GB 显存**：推荐 `Gemma 3 4B`（响应快、同传流畅）
  - **4 GB 显存**：推荐 `Gemma 2 2B`（轻量低占用）
  - **12 GB+ 显存**：可选 `Gemma 2 9B`（更高译文质量）

---

## 从源码运行

环境要求：Windows x64、Node.js 22。初始化脚本会自动准备所需的 Python 运行时。

```powershell
cd "TranscribePro Desktop"
npm ci
npm run prepare:python
npm run prepare:native
npm run dev
```

更多开发、测试与打包细节请参阅 [桌面端开发文档](TranscribePro%20Desktop/README.md)。

## 仓库结构

- `TranscribePro Desktop/` — 桌面客户端（Electron + React 前端，Python FastAPI 本地服务）
- `TranscribePro Live Extension/` — Chrome MV3 扩展及其 Fastify 网关

## 开源与安全

[贡献指南](CONTRIBUTING.md) · [安全反馈](SECURITY.md) · [Apache 2.0 许可证](LICENSE)
