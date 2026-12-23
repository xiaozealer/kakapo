![Kakapo · AI 原生音频工作室](docs/media/readme/banner-zh.svg)

<p align="center"><strong>设计声音、指导表演、为场景配乐。用自然语言告诉 AI Kakapo 你想怎么混音。</strong></p>

<p align="center">
<a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Trailer.mp4"><img width="32%" src="docs/media/readme/trailer-zh.svg" alt="预告片 · 1:28"></a> <a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Tour.mp4"><img width="32%" src="docs/media/readme/tour-zh.svg" alt="完整演示 · 10:17"></a> <a href="#音频试听"><img width="32%" src="docs/media/readme/gallery-zh.svg" alt="音频试听 · 6 个示例"></a>
</p>

<table>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/mic.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#ai-kakapo">AI Kakapo</a></strong><br>读取当前时间线。说出想改的地方，试听后再应用。</td>
<td width="50%" valign="top"><img src="docs/media/readme/fx.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#扩展工作室">社区插件</a></strong><br>安装音效或菜单命令。描述想要的效果，AI Kakapo 就能找到合适的插件。</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/pod.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#mcp-服务器">MCP 服务</a></strong><br>让 Claude Code 等智能体生成音频，或对选中的片段提出修改建议。</td>
<td width="50%" valign="top"><img src="docs/media/readme/sound.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#接入自己的音频模型">接入任意音频模型</a></strong><br>按任务切换兼容的 Hugging Face 模型。其他架构可通过插件接入。</td>
</tr>
</table>

<p align="center"><a href="https://github.com/xiaozealer/kakapo/releases"><strong>下载安装包</strong></a> · <a href="#快速开始">快速开始</a> · <a href="#音频试听">音频试听</a> · <a href="docs/USAGE.md">使用指南</a> · <a href="README.md">English</a></p>

## 《灯塔》· 从 EPUB 到广播剧

<p align="center"><a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/three-knocks.wav"><img width="100%" src="docs/media/readme/three-knocks.svg" alt="播放第二章 · 三声敲门声 · 完整立体声混音 · 0:56"><br><strong>播放第二章 · 三声敲门声 · 完整立体声混音 · 0:56</strong></a></p>

**0:16**，收音机里传来母亲的声音。**0:32**，音乐停了，响起三声敲门声。到 **0:50**，听听她的声音从哪里传来。

### AI Kakapo

Kakapo 将 EPUB 拆成四个角色的台词。指导完表演后，我们让 AI Kakapo 按台词安排风声、收音机开关声、杂音、敲门声和脚步声，然后追加了一条指令。

> “给本章开头生成 32 秒的纯音乐。低沉、律动的大提琴，配上令人不安的持续低音，营造心理恐怖的氛围。不要旋律，不要人声。结尾不加音乐，保留已有的音效。”

[![AI Kakapo 对话展示五个音效的时间点和追加大提琴配乐的要求，旁边是剧本和多轨时间线。](docs/media/readme/lighthouse-ai.jpg)](docs/media/readme/lighthouse-ai.jpg)

截图中的五个音效由单独安装的 Sony Woosh 插件生成。该插件仅限非商业用途，未随 Kakapo 一起提供。

<details>
<summary>放大查看对话 · 五处定时音效和 32 秒配乐</summary>

<a href="docs/media/readme/lighthouse-cues.jpg"><img width="49%" src="docs/media/readme/lighthouse-cues.jpg" alt="请求并预览五处音效"></a> <a href="docs/media/readme/lighthouse-score.jpg"><img width="49%" src="docs/media/readme/lighthouse-score.jpg" alt="已应用的音效与配乐要求"></a>

</details>

## 音频试听

**[下载互动试听室 · 6 个示例 · 79 MB ZIP](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Gallery.zip)** · [预告片 · 1:28](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Trailer.mp4) · [完整工作室演示 · 10:17](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Tour.mp4)

### 指导表演

伊莱亚斯先说“把那东西关掉！”，玛拉接着说“可你已经死了。”听听两人的语气有什么变化。

<table>
<tr>
<td width="50%" align="center"><a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/director-before.wav"><img width="100%" src="docs/media/readme/director-before.svg" alt="处理前 · 原始台词"><br><strong>处理前 · 原始台词</strong></a></td>
<td width="50%" align="center"><a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/director-after.wav"><img width="100%" src="docs/media/readme/director-after.svg" alt="处理后 · 喊声与耳语"><br><strong>处理后 · 喊声与耳语</strong></a></td>
</tr>
</table>

### 歌声转换

先听原唱，再听 Zealer 在同一段伴奏下降低一个八度演唱。

<table>
<tr>
<td width="50%" align="center"><a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/singer-before.wav"><img width="100%" src="docs/media/readme/singer-before.svg" alt="转换前 · 原唱"><br><strong>转换前 · 原唱</strong></a></td>
<td width="50%" align="center"><a href="https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/singer-after.wav"><img width="100%" src="docs/media/readme/singer-after.svg" alt="转换后 · Zealer"><br><strong>转换后 · Zealer</strong></a></td>
</tr>
</table>

[▶ Field Notes · 播客](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/field-notes.mp3) · [▶ After Hours · 原创歌曲](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/song.mp3) · [▶ Nightfall · 插件音效](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/nightfall.mp3)

解压后用浏览器打开 `index.html`，即可播放八段音频，跳转到演示视频中的对应片段。 [预告片字幕](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Trailer.srt) · [完整演示字幕](https://github.com/xiaozealer/kakapo/releases/download/v0.4.0-preview/Kakapo-Tour.srt)

## 快速开始

在 [GitHub Releases](https://github.com/xiaozealer/kakapo/releases) 选择适合你设备的安装包。Mac（Apple 芯片）首次启动时可仅下载编辑器，之后再通过 **Kakapo → 下载 AI 工具…** 添加 AI 功能。模型在工作室内按需下载。

Linux x86-64 和 Windows x64（需 WSL2）安装包仍处于实验阶段，需要 NVIDIA 显卡。首次安装会下载约 6 GB 的依赖。[环境要求](docs/USAGE.md#requirements)

预览版尚未通过 Apple 公证，Windows 安装包未签名。安装前请对照发布页提供的 SHA-256 校验文件核对下载内容。

**从源码运行**

```bash
git clone https://github.com/xiaozealer/kakapo.git
cd kakapo
KAKAPO_MODELS=none KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

打开 [localhost:8770](http://localhost:8770)。以上命令只安装依赖，跳过模型下载。

### 试着混一段

**还没下载模型？** 在**项目 → + → 新建项目 → 打开项目文件**中选择[末班车](docs/media/last-train-zh.vsproj)。先单听脚步声，再加入音乐，对比混音效果。[剪辑指南](docs/USAGE.md#projects-and-the-timeline)

## 你想做什么？

<table>
<tr>
<td width="50%" valign="top"><a href="docs/PROJECTS_zh-CN.md#field-notes"><img src="docs/media/readme/podcast.jpg" width="100%" alt="剪辑播客"></a><br><strong><a href="docs/PROJECTS_zh-CN.md#field-notes">剪辑播客</a></strong><br>“剪掉说错的那句，保留开场白和提问。”</td>
<td width="50%" valign="top"><a href="docs/USAGE.md#design-a-voice"><img src="docs/media/readme/voice-design.jpg" width="100%" alt="设计声音"></a><br><strong><a href="docs/USAGE.md#design-a-voice">设计声音</a></strong><br>“六十多岁的守塔人，嗓音低沉沙哑，开口前总要停一停。”</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/ASSISTANT.md#generating-music-with-a-local-model"><img src="docs/media/readme/vocal.jpg" width="100%" alt="创作歌曲"></a><br><strong><a href="docs/ASSISTANT.md#generating-music-with-a-local-model">创作歌曲</a></strong><br>“把这四句歌词写成深夜听的灵魂乐，主唱的声音要温暖。”</td>
<td width="50%" valign="top"><a href="docs/PROJECTS_zh-CN.md#change-the-singer"><img src="docs/media/readme/conversion.jpg" width="100%" alt="更换歌手"></a><br><strong><a href="docs/PROJECTS_zh-CN.md#change-the-singer">更换歌手</a></strong><br>分离人声，用获得授权的声音重新演唱，保留原伴奏。</td>
</tr>
</table>

## 接入自己的音频模型

**模型 → 添加模型 → 搜索 Hugging Face**。选择任务，粘贴模型 ID，检查兼容性。更换音乐模型时可以保留原来的旁白。[查看运行环境和内存要求](docs/MODELS.md)。

每个[角色](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)都能独立选模型。全新的架构可以通过[插件](docs/PLUGINS.md#quick-start)接入。

| AI 智能体 | 导演 | 审听 |
| --- | --- | --- |
| 读取时间线，调用工具 | 拆分剧本、选角、指导表演 | 使用兼容的适配器检查预览 |

## 扩展工作室

**“录音结束时加三秒雷声。”** 安装 [Nightfall](docs/COMMUNITY.md#nightfall) 后，AI Kakapo 可以读取录音结束时间并找到对应的插件，无需在提示中指定插件名。

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

在自己的仓库中开发 [Podcast Rescue](docs/PLUGINS.md#podcast-rescue)，加入滤镜、菜单命令和[技能](docs/PLUGINS.md#teach-ai-kakapo)。运行插件前请检查代码。Nightfall、模板和社区注册表将单独发布。

## MCP 服务器

连接 Claude Code 或其他 MCP 客户端。[配置与权限 →](docs/ASSISTANT.md#connecting-an-outside-agent-mcp)

| 用途 | 服务 | 示例 |
| --- | --- | --- |
| 生成本地音频 | `mcp-audio` | “列出可用模型，再生成一声钟响。” |
| 提议修改片段 | `mcp --context …` | “让这个片段淡出。”在工作室里确认。 |
| 管理项目 | `mcp` | 执行编辑和导出混音，仅适用于可信客户端。 |

[使用指南](docs/USAGE.md) · [AI Kakapo](docs/ASSISTANT.md) · [iPhone](docs/IPHONE.md) · [SDK](sdk/README.md) · [社区](docs/COMMUNITY.md) · [架构](docs/ARCHITECTURE.md)

Breeze TTS 2 声音设计功能需要 Apple 芯片，仅限非商业用途。

## 模型与许可证

[Kakapo Studio](LICENSE) 采用 **AGPL-3.0-only**，[插件 SDK](sdk/LICENSE) 采用 **Apache-2.0**。
各组件的适用范围和例外见[许可说明](docs/LICENSING-SCOPE.md)。向 Studio 提交实质性贡献时，需接受允许商业再许可的[贡献者许可协议](docs/CLA.md)。
仅向 SDK 提交贡献时适用 Apache-2.0，无需签署该协议。详见[贡献指南](.github/CONTRIBUTING.md)。

模型权重需单独下载，请查看各模型及其输出的[许可说明](docs/LICENSING.md)。
IndexTTS 通过[独立的可选组件](docs/OPTIONAL-WORKERS.md)提供，需另行安装并遵守其许可协议。

**Built with Fish Audio**。[Fish Audio Drama 3](https://huggingface.co/fishaudio/drama-3) 和 [MLX 转换版](https://huggingface.co/zealerx/drama-3-mlx-4bit) 适用 [Fish Audio Community License](https://huggingface.co/fishaudio/drama-3/blob/main/LICENSE)。
电子书读取功能部分改编自 [ebook2audiobook](https://github.com/DrewThomasson/ebook2audiobook)。第三方署名见 [NOTICE](NOTICE)。

克隆声音前请征得说话人同意。发布经过编辑的语音时，请明确说明。
