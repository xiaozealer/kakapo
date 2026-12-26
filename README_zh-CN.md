![Kakapo · AI 原生音频工作室](docs/media/readme/banner-zh.svg)

<p align="center"><strong>Kakapo 是一款开源音频工作室。你可以接入自己的大语言模型和音频模型，用日常语言剪辑音频。</strong></p>

<p align="center"><a href="https://github.com/xiaozealer/kakapo/releases"><strong>下载 Kakapo</strong></a> · <a href="#快速开始">安装指南</a> · <a href="#试着混一段">试用示例项目，无需下载模型</a> · <a href="README.md">English</a></p>

<a href="docs/media/studio-timeline-zh.png"><img width="54%" src="docs/media/studio-timeline-zh.png" alt="《末班车》的多轨时间线和 AI Kakapo 提供的钢琴音量调整试听"></a> <a href="docs/media/readme/plugin-installed.png"><img width="45%" src="docs/media/readme/plugin-installed.png" alt="工作室设置中的模型和已安装插件，包括语音合成模型和有声书工作流"></a>

<table>
<tr>
<td width="33%" valign="top"><strong>剪辑音频</strong><br>“剪掉说错的那句，保留开场白和提问。”先听听剪辑处是否自然，再把修改应用到时间线。<br><br><a href="docs/PROJECTS_zh-CN.md#field-notes">跟着剪一段播客 →</a></td>
<td width="34%" valign="top"><strong>创作音频</strong><br>导入 EPUB，给每个角色分配声音。让配乐戛然而止，再响起三声敲门声。<br><br><a href="#three-knocks">试听《三声敲门声》 · 0:56 →</a></td>
<td width="33%" valign="top"><strong>扩展 Kakapo</strong><br>用插件接入新模型，或写个滤镜，去掉访谈人声里的低频噪声，保留原来的配乐。<br><br><a href="docs/PLUGINS.md#podcast-rescue">动手写第一个插件 →</a></td>
</tr>
</table>

<p align="center"><a href="#预告片">预告片</a> · <a href="#工作室演示">工作室演示</a> · <a href="#音频试听">音频试听</a> · <a href="#接入自己的音频模型">模型</a> · <a href="#扩展工作室">插件</a> · <a href="#mcp-服务器">MCP</a> · <a href="docs/USAGE.md">使用指南</a></p>

## 预告片

GitHub 默认静音。请点击播放器中的扬声器图标开启声音。

https://github.com/user-attachments/assets/57fd45c9-b19a-45d9-952a-fe3d5f088064

## 工作室演示

完整演示共 10 分 17 秒。展开下列章节，打开声音即可观看。

<details>
<summary><strong>1 · 用 AI Kakapo 剪辑播客、设计音效和配乐 · 3:24</strong></summary>

https://github.com/user-attachments/assets/7c693997-27e8-4d03-bef9-3e36ba726625

</details>

<details>
<summary><strong>2 · 导入 EPUB、分配角色、指导表演并混音《三声敲门声》 · 3:54</strong></summary>

https://github.com/user-attachments/assets/fea11b44-56a8-483c-ba85-d13288e675ed

</details>

<details>
<summary><strong>3 · 生成歌曲、转换歌声、使用插件和模型 · 2:59</strong></summary>

https://github.com/user-attachments/assets/89251cc8-f95d-47e0-a7f7-bc9803f80966

</details>

## 音频试听

展开示例并取消静音。完整广播剧请听[《三声敲门声》](#three-knocks)。

<details>
<summary><strong>表演指导 · 原声与指导后对比</strong></summary>

伊莱亚斯先说“把那东西关掉！”，玛拉接着说“可你已经死了。”听听两人的语气有什么变化。

**指导前 · 原声**

https://github.com/user-attachments/assets/a1883cec-f553-47d3-9153-3c6198d61966

**指导后 · 喊声与耳语**

https://github.com/user-attachments/assets/866415b9-ec4c-43a3-bc63-26d42bdf3dbf

</details>

<details>
<summary><strong>歌声转换 · 原唱与 Zealer 对比</strong></summary>

先听原唱，再听 Zealer 在同一段伴奏下降低一个八度演唱。

**转换前 · 原唱**

https://github.com/user-attachments/assets/4de5a347-dc64-4def-975b-60d8b95f8cb5

**转换后 · Zealer**

https://github.com/user-attachments/assets/166f31fe-2f23-4b92-aedc-12bae685d225

</details>

<details>
<summary><strong>Field Notes · 播客 · 0:32</strong></summary>

https://github.com/user-attachments/assets/37f4c1be-8a72-4e09-b220-fba7b2d1840a

</details>

<details>
<summary><strong>After Hours · 原创歌曲 · 0:19</strong></summary>

https://github.com/user-attachments/assets/9a28cbcd-52cf-4fdb-a325-e6f9ceafcc25

</details>

<details>
<summary><strong>Nightfall · 插件音效 · 0:13</strong></summary>

https://github.com/user-attachments/assets/00a88f06-bb94-4a50-a78c-8cd6d9e7cca9

</details>

<a id="three-knocks"></a>

## 《灯塔》· 从 EPUB 到广播剧

**三声敲门声** · 第二章 · 完整立体声混音 · 0:56

https://github.com/user-attachments/assets/33a80265-9109-496d-a4da-618d7f07f49d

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

## 快速开始

在 [GitHub Releases](https://github.com/xiaozealer/kakapo/releases) 下载 macOS、Windows 或 Linux 预览版安装包，其中包括无需 WSL2 和 NVIDIA 显卡的 Windows 与 Linux 桌面应用（实验版）。首次启动和校验下载文件的步骤见[安装指南](docs/USAGE.md#packaged-previews)。

如果想从源码安装，需要 Apple 芯片的 Mac，或配有 NVIDIA 显卡的 x86-64 Linux 或 WSL2。Linux 和 WSL2 仍处于实验阶段。[环境要求](docs/USAGE.md#requirements)

在 Linux 或 WSL2 中，请先安装系统工具：

| Ubuntu 或 Debian | Fedora |
| --- | --- |
| `sudo apt-get update && sudo apt-get install git curl build-essential` | `sudo dnf install git curl tar procps-ng gcc gcc-c++ make` |

然后在任一平台运行：

```bash
git clone https://github.com/xiaozealer/kakapo.git
cd kakapo
KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

打开 [localhost:8770](http://localhost:8770)。基础安装在 Mac 上约下载 2 GB，在 Linux 上约 6 GB。安装时可以比较这台电脑可用的语音合成模型，查看下载大小和预计内存占用，也可以跳过模型下载，先试用编辑器。[安装选项与更新](docs/USAGE.md#setup)

已有模型？可直接使用支持的对话、Whisper 和 VITS 模型目录（包括 Hugging Face 缓存快照）。在**模型 → 添加模型 → 使用本地文件**（或**使用本地文件或服务**）中[选择本地目录或缓存](docs/MODELS.md#reuse-a-model-you-already-have)。在 NVIDIA 上使用 Drama 3 时，可直接[连接本地 SGLang-Omni 服务](docs/MODELS.md#local-speech-server)。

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

Transformers、Diffusers、audio.cpp 等运行环境各自支持多种模型。Windows 和 Linux 提供相同的内置模型，尚未在你的系统上完整测试的会标为**实验性**。没有 NVIDIA 显卡时，大模型运行较慢。基于 Apple MLX 的模型只能在 Mac 上运行。[各系统支持的模型](docs/MODELS.md#windows-and-linux)

每个[角色](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)都能独立选模型。全新的架构可以通过[插件](docs/PLUGINS.md#quick-start)接入。

| AI 智能体 | 导演 | 审听 |
| --- | --- | --- |
| 读取时间线，调用工具 | 拆分剧本、选角、指导表演 | 使用兼容的适配器检查预览 |

## 扩展工作室

在**设置 → 插件**中查看已安装的插件，或到**插件市场**搜索[社区注册表](https://github.com/xiaozealer/kakapo-registry)中的插件。也可以点**添加插件…**，粘贴公开的 GitHub 仓库地址或 ZIP 文件的 HTTPS 下载链接。安装前请核实来源。

[电影感有声书插件](https://github.com/xiaozealer/kakapo-cinematic-audiobook)单独发布。该插件和插件市场都需要包含[这次更新](https://github.com/xiaozealer/kakapo/pull/17)的工作室版本，v0.5.5 尚不支持。

**“录音结束时加三秒雷声。”** 安装 [Nightfall](docs/COMMUNITY.md#nightfall) 后，AI Kakapo 可以读取录音结束时间并找到对应的插件，无需在提示中指定插件名。

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

在自己的仓库中开发 [Podcast Rescue](docs/PLUGINS.md#podcast-rescue)，加入滤镜、菜单命令和[技能](docs/PLUGINS.md#teach-ai-kakapo)。运行插件前请检查代码。Nightfall 和插件模板将另行发布。

## MCP 服务器

连接 Claude Code 或其他 MCP 客户端。[配置与权限 →](docs/ASSISTANT.md#connecting-an-outside-agent-mcp)

| 用途 | 服务 | 示例 |
| --- | --- | --- |
| 生成本地音频 | `mcp-audio` | “列出可用模型，再生成一声钟响。” |
| 提议修改片段 | `mcp --context …` | “让这个片段淡出。”在工作室里确认。 |
| 查找插件 | `mcp` | “列出已安装的插件，再到插件市场搜索有声书工作流。” |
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
