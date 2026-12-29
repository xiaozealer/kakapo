![Kakapo · 接入你的大语言模型和音频模型，用 AI Kakapo 创作、剪辑和混音。「去掉对白里的杂音，加上雨声，让背景音乐淡入。」](docs/media/readme/banner-zh.svg)

<p align="center"><strong>用自己的话说出想怎么改。先试听，满意后再将改动应用到时间线。</strong></p>

<p align="center">
<a href="#预告片"><img width="32%" src="docs/media/readme/trailer-zh.svg" alt="预告片 · 1:28"></a> <a href="#工作室演示"><img width="32%" src="docs/media/readme/tour-zh.svg" alt="完整演示 · 10:17"></a> <a href="#音频试听"><img width="32%" src="docs/media/readme/gallery-zh.svg" alt="音频试听 · 6 个示例"></a>
</p>

<table>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/mic.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#ai-kakapo">AI Kakapo</a></strong><br>读取当前时间线。说出想改的地方，试听后再应用。</td>
<td width="50%" valign="top"><img src="docs/media/readme/fx.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#扩展工作室">技能与插件</a></strong><br>用 Markdown 分享剪辑方法，用插件添加音效或接入新模型。</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="docs/media/readme/pod.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#mcp-服务器">MCP 服务</a></strong><br>让 Claude Code 等智能体生成音频，或对选中的片段提出修改建议。</td>
<td width="50%" valign="top"><img src="docs/media/readme/sound.svg" width="24" height="24" align="middle" alt=""> &nbsp;<strong><a href="#接入自己的音频模型">接入自己的模型</a></strong><br>为智能体选择大语言模型，为语音、音乐和音效分别选择音频模型。</td>
</tr>
</table>

<p align="center"><a href="#快速开始"><strong>安装 Kakapo</strong></a> · <a href="#音频试听">音频试听</a> · <a href="docs/USAGE.md">使用指南</a> · <a href="README.md">English</a></p>

## 预告片

GitHub 默认静音。请点击播放器中的扬声器图标开启声音。

https://github.com/user-attachments/assets/57fd45c9-b19a-45d9-952a-fe3d5f088064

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

展开示例并取消静音。完整广播剧请听[《三声敲门声》](#灯塔-从-epub-到广播剧)。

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

## 快速开始

在 [GitHub Releases](https://github.com/xiaozealer/kakapo/releases) 下载 macOS、Windows 或 Linux 预览版安装包，其中包括无需 WSL2 和 NVIDIA 显卡的 Windows 与 Linux 桌面应用（实验版）。首次启动和校验下载文件的步骤见[安装指南](docs/USAGE.md#packaged-previews)。

**我需要哪个版本？** 扫描模型目录、技能分享、场景计划和可选的云端对话需要 v0.6.0 或更高版本。如果你使用的是 v0.5.5 或更早版本，请手动安装一次新版桌面应用，之后即可使用[应用内更新](docs/design/DESKTOP_UPDATES.md)。各版本的设置方法见[版本说明](docs/USAGE.md#feature-availability)。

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

已有模型？选择**模型 → 扫描模型目录**，即可[直接使用 ComfyUI、audio.cpp 或 Hugging Face 目录中的兼容权重](docs/MODELS.md#reuse-a-model-you-already-have)。在 NVIDIA 上使用 Drama 3 时，可直接[连接本地 SGLang-Omni 服务](docs/MODELS.md#local-speech-server)。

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

**编排场景。** 在已保存的章节中打开**场景计划**，试试“争吵时雨声不要停，等最后一句说完再打雷。”调整音效的入点，对比初版和优化后的试听效果，满意后再[继续制作其他章节](docs/ASSISTANT.md#produce-scenes-from-a-book)。

## 接入自己的音频模型

**模型 → 添加模型 → 搜索 Hugging Face**。选择任务，粘贴模型 ID，检查兼容性。更换音乐模型时可以保留原来的旁白。[查看运行环境和内存要求](docs/MODELS.md)。

Transformers、Diffusers、audio.cpp 等运行环境各自支持多种模型。Windows 和 Linux 提供相同的内置模型，尚未在你的系统上完整测试的会标为**实验性**。没有 NVIDIA 显卡时，大模型运行较慢。基于 Apple MLX 的模型只能在 Mac 上运行。[各系统支持的模型](docs/MODELS.md#windows-and-linux)

大语言模型可使用[本地模型目录或对话服务](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)。如果还要同时运行其他应用，可以[调低模型内存预算](docs/MODELS.md#reserving-memory-for-other-applications)。

每个[角色](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)都能独立选模型。全新的架构可以通过[插件](docs/PLUGINS.md#quick-start)接入。

| AI 智能体 | 导演 | 审听 |
| --- | --- | --- |
| 读取时间线，调用工具 | 拆分剧本、选角、指导表演 | 使用兼容的适配器检查预览 |

**可选云端对话。** 你可以用自己的 OpenAI 或 Anthropic API 密钥开启[一次对话](docs/ASSISTANT.md#start-a-cloud-chat)。[指导片段](docs/ASSISTANT.md#direct-a-passage-with-the-chat-model) 可为选中的台词生成声音建议或场景草稿。音频仍在本地渲染。[查看会发给服务商的文本](docs/USAGE.md#feature-availability)。

## 扩展工作室

打开**设置 → 技能与插件 → 社区**浏览[公共目录](docs/COMMUNITY.md#community-registry)。

- **技能**告诉 AI Kakapo 如何处理任务。[创建或导入 Markdown 技能](docs/ASSISTANT.md#share-a-skill)，检查并启用后，在对话里输入 `/` 选择技能。
- **插件**提供新工具。AI Kakapo 能根据请求找到可自动选择的操作。有些插件需要指名使用，例如“用 [Nightfall](docs/COMMUNITY.md#nightfall) 在 0:12 加入八秒雨声。”

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

在自己的仓库中开发 [Podcast Rescue](docs/PLUGINS.md#podcast-rescue)，加入滤镜、菜单命令和[技能](docs/PLUGINS.md#teach-ai-kakapo)。运行插件前请检查代码。Nightfall 和 Chimes 模板需另备本地副本。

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
