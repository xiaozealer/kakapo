![Kakapo · AI 原生音频工作室](docs/media/readme/banner-zh.svg)

<p align="center">
在本机设计声音、剪辑播客、制作有声书和音乐。<br><strong>为接入任意音频模型而设计。</strong>从 Hugging Face 下载兼容模型，或通过<a href="#扩展工作室">插件 SDK</a> 接入自己的模型。
</p>

<p align="center">
<a href="#快速开始"><img src="docs/media/readme/quick-zh.svg" width="130" alt="快速开始"></a> &nbsp; <a href="#试着混一段"><img src="docs/media/readme/scene-zh.svg" width="130" alt="试听示例"></a>
</p>

<p align="center">
<a href="#你想做什么">功能</a> · <a href="#接入自己的音频模型">模型</a> · <a href="#mcp-服务器">MCP</a> · <a href="#扩展工作室">社区插件</a> · <a href="README.md">English</a>
</p>

## 工作室实景

<p align="center">
<a href="docs/PROJECTS_zh-CN.md#field-notes"><img src="docs/media/readme/ice-zh-card.svg" width="32%" alt="播客 · 剪辑播客"></a> <a href="docs/PROJECTS_zh-CN.md#the-lighthouse"><img src="docs/media/readme/beacon-zh-card.svg" width="32%" alt="有声书 · 导演有声书"></a> <a href="docs/PROJECTS_zh-CN.md#change-the-singer"><img src="docs/media/readme/record-zh-card.svg" width="32%" alt="音乐 · 更换歌手"></a>
</p>

![《灯塔》第二章。左侧是角色和章节，中间是对白，底部是旁白、两轨音效和配乐。](docs/media/readme/lighthouse.jpg)

**《灯塔》第二章** · 选中一句台词，试听表演，再对照下方的时间线检查雷声和弦乐的入点。 [查看三个项目的操作步骤和截图](docs/PROJECTS_zh-CN.md)

## 你想做什么？

<table>
<tr>
<td width="50%" valign="top"><strong><img src="docs/media/readme/mic.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#design-a-voice">声音设计</a></strong><br><br>描述音色、音高和语速，试听后加入角色表。获得本人同意后，也可以用录音克隆声音。</td>
<td width="50%" valign="top"><strong><img src="docs/media/readme/book.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#books">有声书</a></strong><br><br>导入 EPUB、PDF 或文本，拆分旁白和对白，分配角色声音。让导演逐句指导表演，哪句不满意就重录哪句。</td>
</tr>
<tr>
<td width="50%" valign="top"><strong><img src="docs/media/readme/pod.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/ASSISTANT.md#adjust-a-clip-and-undo-the-edit">播客剪辑</a></strong><br><br>减少噪声和房间回声，按说话人转写，试听删掉语气词的效果。单独调高嘉宾独自发言时的音量。</td>
<td width="50%" valign="top"><strong><img src="docs/media/readme/film.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#projects-and-the-timeline">配音与对白</a></strong><br><br>替换念错的词，翻译对白，对照画面试听新配音的语气与节奏。</td>
</tr>
<tr>
<td width="50%" valign="top"><strong><img src="docs/media/readme/song.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/ASSISTANT.md#generating-music-with-a-local-model">音乐与演唱</a></strong><br><br>把歌词变成歌曲，分离人声和伴奏，或者用已获授权的声音试唱，保留原来的演唱节奏。</td>
<td width="50%" valign="top"><strong><img src="docs/media/readme/fx.svg" width="26" height="26" align="middle" alt=""> &nbsp;<a href="docs/USAGE.md#enhance-with-ai">声音场景</a></strong><br><br>让雷声落在指定的字上，给对白铺上风声，最后加入弦乐。可以单听背景，也可以试听完整混音。</td>
</tr>
</table>

在[多轨时间线](docs/USAGE.md#projects-and-the-timeline)上，可以对比不同版本、修剪片段、调整声像或单听伴奏。将工程打包为 `.vsproj`，或导出 WAV 和 MP3 混音。用 [iPhone 伴侣应用](docs/IPHONE.md) 可以让 Mac 生成后续章节，下载到手机后离线收听。

语音合成、转写、配音和音乐生成各有对应的模型。这里介绍的声音设计模型仅限在 Apple 芯片的 Mac 上用于非商业用途。可用功能取决于硬件、语言和插件。下载大小和内存要求见[模型目录](docs/MODELS.md)。

[脚本模板](docs/USAGE.md#templates) · [替换台词](docs/ASSISTANT.md#model-proposals-and-scope) · [更换歌手](docs/ASSISTANT.md#choose-a-voice-reference)

## AI 怎么参与剪辑？

AI Kakapo 每轮对话都会读取当前时间线。问一句**“这个项目里有什么？”**就能了解音轨、片段和时长。把一条音轨静音后，接着问**“现在哪些内容静音了？”**，它能区分整条音轨和单个片段的静音状态。

装好兼容的本地对话模型和 [Nightfall](docs/COMMUNITY.md#nightfall) 后，试试**“在这段录音结束时加三秒雷声。”** AI Kakapo 可以自己找到插件，并根据时间线确定起点。先试听，再决定是否应用。

> “把钢琴调低 6 分贝，让我听清脚步声。”

![《末班车》的四轨时间线。通过工作室操作把钢琴调低 6 分贝，试听调整前后的混音。](docs/media/studio-timeline-zh.png)

《末班车》里，站台提示音响起，脚步声踏上楼梯，雨点打在顶棚上。钢琴是不是有点响？
图中用[工作室操作](docs/ASSISTANT.md#work-with-editor-controls)把钢琴调低了 6 分贝。[打开示例项目](#试着混一段)，听听两个版本里脚步声有什么不同。

<details>
<summary><strong>让助手剪辑、比较版本或分步完成任务</strong></summary>

你和 AI Kakapo 编辑的是同一条时间线。选中钢琴片段，试着说“把这段调低 6 分贝”。配好支持工具调用的本地对话模型后，助手可以把这句话变成具体的混音方案。改哪一段、音量从多少调到多少，都能在试听前看清楚。

- **改一小段。** 按住 Shift 在波形上拖出选区，右键选择 **智能编辑…**，输入“只把这一段静音”。确认方案里标出的起止时间，再试听效果。
- **多试几个版本。** 可以让助手再做一版更轻的配乐，也可以在应用前补一句“再把雨声静音”。能一起执行的修改可以放在同一个草稿里试听，一次应用，也能一起撤销。
- **把一串任务交给助手。** 比如“给这段采访降噪，转成文字，再检查一下适不适合做播客”。你可以逐步查看方案，也可以选择[自动草稿](docs/ASSISTANT.md#give-the-assistant-a-goal)，让助手在草稿上连续工作几轮。是否应用由你决定。

模型提出方案，工作室核对选区、可用工具和项目权限，再生成试听版本。你随时可以回到时间线上，手动修剪片段、移动音效或微调音量。

</details>

## 快速开始

**源码预览版** · 已在 Apple 芯片的 Mac 上测试。x86-64 Linux 需要 NVIDIA 显卡和 580 或更新版本的驱动。Windows 需要 NVIDIA 的 WSL 驱动和 WSL2。Linux 和 WSL2 的全新安装仍待验证。详见[环境要求](docs/USAGE.md#requirements)。

在仓库根目录运行以下命令。安装时需要联网下载依赖，下面的命令会跳过模型下载，保留已有的桌面启动器。

```bash
KAKAPO_MODELS=none KAKAPO_APP=none bash scripts/install.sh
bash scripts/launch.sh start
```

打开 [localhost:8770](http://localhost:8770)。如果弹出语音模型安装提示，点 **取消** 就可以先试混音。
如果已有工作室在运行，可以先执行 `export KAKAPO_PORT=8771`，再启动预览版并访问相应端口。
Kakapo 使用 `kakapo` 命令和 `KAKAPO_*` 环境变量。

### 试着混一段

1. 点 **项目** 旁的 **+ → 新建项目… → 打开项目文件…**，选择仓库里的 [`docs/media/last-train-zh.vsproj`](docs/media/last-train-zh.vsproj)。这段 16 秒的声音场景由四条音轨、六段合成音频组成。
2. **选中钢琴片段。** 在 Mac 上按 **⌘K**，其他平台按 **Ctrl+K**。搜索 **编辑片段**，在 **调整量 (dB)** 中填入 `-6`，点 **在工作室中预览**。这一步无需模型。
3. **对比两个版本。** 分别播放 **原混音** 和 **试听混音**。满意就点 **应用到时间线**，也可以点 **放弃**。应用后点 **撤销** 能恢复原来的混音。
4. **换用一句话来调音。** [配置本地智能助手](#配置本地-ai)并恢复原混音后，按 **⌘J** 或 **Ctrl+J** 打开 **AI Kakapo**，试着输入“把钢琴音量降低 6 分贝”。应用前核对方案里的片段和音量。

想用自己的素材？新建一个空白项目，拖入音频或视频。混好后点 **导出**，可以保存为 WAV 或 MP3。

<details>
<summary>常用命令、硬件和存储空间</summary>

| 操作 | 命令 |
| --- | --- |
| 查看运行状态 | `bash scripts/launch.sh status` |
| 停止工作室 | `bash scripts/launch.sh stop` |
| 查看模型与硬件要求 | `./.venv/bin/kakapo models` |
| 查看插件 | `./.venv/bin/kakapo plugins list` |

安装依赖时，Mac 约需下载 2 GB，Linux 约需下载 6 GB。语音模型另计。
内存 48 GB 及以上的 Mac 推荐 Fish Audio Drama 3（下载量 22.7 GB），其他受支持的 Mac 和 NVIDIA 设备推荐 VoxCPM2（5 GB）。
安装前可查看[显存要求](docs/MODELS.md#nvidia-gpus)。

移除工作室目录前请备份[工作区](docs/USAGE.md#the-workspace)。用 **保存项目文件…** 可以将项目打包，选择只保留正在用的版本，或把备选版本一起带走。

</details>

<details>
<summary>制作多角色有声书</summary>

先配置导演和语音合成模型。在 **演员表** 里选择 **从文件添加…**，导入已获授权的录音。点 **项目 → + → 打开一本书…**，选一个章节。

1. 点 **拆分成句**，检查每句台词由谁来读。同一角色在不同章节会沿用同一个声音。
2. 先试听几句，调整语气，再点 **全部生成**。不满意的句子可以单独重做。
3. 可以先为章节[添加配乐和音效](docs/USAGE.md#enhance-with-ai)，再点 **导出 MP3**，选择保留当前混音或只导出人声。

![用文字描述设计声音](docs/media/readme/voice-design.jpg)

</details>

## 接入自己的音频模型

**每项任务都能单独选模型。** 旁白、转写、配乐可以分别交给不同的模型。想换个模型重做一声雷，角色的声音、配乐和智能助手都可以保持原样。

- [**从 Hugging Face 下载**](docs/USAGE.md#models-as-plugins) — 打开 **模型 → 添加模型 → 搜索 Hugging Face**，选择音频任务，输入名称、`owner/model` 或仓库链接。筛选兼容的版本即可看到能直接安装的模型。关闭筛选可以查看其他版本缺少什么运行环境或文件格式。
- **安装现有插件** — 通过 **添加插件…** 选择可信的文件夹或 ZIP 压缩包，确认运行要求后再安装。插件会在你的电脑上执行代码。
- **接入自研模型** — 如果现有运行环境已支持该模型，可以直接使用。遇到新架构时，用[插件 SDK](#扩展工作室) 编写 Python 程序，将模型的输入输出对应到工作室支持的操作。

[**对比两个模型的效果。**](docs/ASSISTANT.md#changing-the-model-for-a-draft) 装好两个兼容的模型后，可以在试听草稿时请助手换一个模型再试。支持这一功能的操作会保留原来的提示词、时间和参数，方便你听出两个模型的区别。

### 配置本地 AI

打开 **模型**，可以为[三个角色](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)分别选择模型。

| 角色 | 怎么选 |
| --- | --- |
| **智能助手** | 选择支持工具调用的本地对话模型。可以把兼容的模型文件夹放到 `work/models/chat/` 后在这里选用，也可以[接入本地服务](docs/ASSISTANT_MODELS.md#choose-an-adapter)。理解指令的效果取决于模型。 |
| **导演** | 负责拆分脚本、选角和指导表演。请选择[兼容的本地导演模型](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)。 |
| **审听** | 解读试听版本的检测结果。要让模型直接听音频，还需要兼容的音频适配器。 |

**选择本地智能助手。** 打开 **设置 → 模型库 → 搜索 Hugging Face**，选择用途，按模型名称或仓库 ID 搜索。确认大小和许可条款，下载兼容的模型并指定用途。切换智能助手时，项目中角色的声音保持不变。工具调用和音频输入的要求见[运行环境与适配器说明](docs/ASSISTANT_MODELS.md#choose-local-models-by-role)。

需要语音合成、配乐、音效或降噪时，在 **模型 → 管理模型…** 中按需安装插件。
使用本地模型时，录音留在你的电脑上。下载依赖和模型需要联网。启用可选的[在线语音服务](docs/USAGE.md#a-hosted-model-with-your-own-key)后，请求会发给你配置的服务商。

## MCP 服务器

通过模型上下文协议（MCP），外部智能体可以针对工作室里的选区提出编辑方案。选区不同，可用工具也不同。

| 选区 | 试着这样说 | 可用工具示例 |
| --- | --- | --- |
| 时间线片段 | “把钢琴调低 6 分贝，让我听清脚步声。” | `studio_timeline_clip`、`studio_mix`、`studio_choose_take` |
| 书中一段 | “念到‘暴风雨’时加一声雷，等这句说完再让弦乐进来。” | `studio_cues`、`studio_music_1`、`studio_performance` |

<details>
<summary><strong>将 MCP 客户端连接到一个片段</strong></summary>

先启动工作室。在支持 **stdio** 的客户端中，用下面的命令从仓库根目录启动 MCP 服务器。桌面客户端请填写可执行文件的完整路径。打开工作区内的 `studio/projects/<项目编号>/project.json`，把示例中的两个编号换成项目的 `id` 和 `clips` 中对应片段的键。

```bash
./.venv/bin/kakapo mcp --url http://127.0.0.1:8770 \
  --context '{"workspace":"timeline","project":"p-123456","clip":"c1"}'
```

1. 告诉智能体想怎么改。它可以通过 `tools/list` 查看当前选区支持的操作。
2. 在十分钟内回到工作室，选中同一个片段，按 **⌘K** 或 **Ctrl+K**，打开外部提案（**External proposal**）。
3. 核对目标和参数，在工作室里试听，然后决定应用或放弃。

</details>

**注意权限范围。** 指定 `--context` 后，智能体只能在指定范围内提出方案，无法自行批准。省略这个参数还会开放导入文件、执行编辑、导出混音等项目管理工具。请只向可信的客户端开放这些权限。

[客户端配置和项目管理工具](docs/ASSISTANT.md#connecting-an-outside-agent-mcp) · [本地对话 API](docs/ASSISTANT.md#local-conversation-api)

## 扩展工作室

**接入音频模型、制作乐器，或把多个编辑步骤变成一条菜单命令。** 一个 Python 程序可以实现 Kakapo [15 种操作](docs/PLUGINS.md#the-operations)中的一种或多种，支持 CPU、Apple 芯片、CUDA，也可以[连接远程服务](docs/PLUGINS.md#8-models-that-run-somewhere-else)。

| 可以做什么 | 在 Kakapo 中如何使用 |
| --- | --- |
| [**换个歌手**](docs/COMMUNITY.md#change-the-singer) | 用 `convert_voice/1` 转换分离出的人声，保持演唱时长，让新歌声与原伴奏同步。 |
| [**播客修复**](docs/PLUGINS.md#podcast-rescue) | 添加一条菜单命令，先分离语音和音乐，再单独清理语音。 |
| [**Nightfall 环境音**](docs/COMMUNITY.md#nightfall) | 选择「添加夜晚森林…」，在时间线上合成风雨声和鸮鹦鹉的低鸣，无需下载模型。 |
| [**给 AI Kakapo 添加技能**](docs/PLUGINS.md#teach-ai-kakapo) | 用一份简短的 Markdown 文件告诉助手何时使用插件、处理后要检查什么。 |

**配套示例** · Nightfall、Chimes 模板和社区注册表将单独发布。本仓库已包含 [SDK](sdk/README.md) 和插件生成器。

**在对话中调用插件。** AI Kakapo 会自动发现已安装插件的[兼容菜单操作](docs/PLUGINS.md#which-recipes-can-the-assistant-call)。试试「用 Nightfall 从第 12 秒开始添加 8 秒雨声」。先查看计划并试听，再决定是否应用。应用后也可以撤销。

[**试用 Chimes 风铃模板**](docs/COMMUNITY.md#plugin-template)，或在工作室源码目录中创建一个音频清理插件。

```bash
./.venv/bin/kakapo plugins new me.rescue --op enhance/1 --backend cpu
```

初始代码只读写音频。[添加滤波器和菜单命令](docs/PLUGINS.md#podcast-rescue)后，可以向[社区插件目录](docs/COMMUNITY.md#community-registry)提交条目。独立插件由你在自己的仓库中维护，自行选择许可证和发布时间，无需签署工作室的贡献者许可协议。

[Apache-2.0 SDK](sdk/README.md) · [更多开发示例](docs/COMMUNITY.md#what-to-build) · [AI Kakapo 和 MCP 共用的编辑操作](docs/ACTIONS.md)

[使用指南](docs/USAGE.md) · [架构](docs/ARCHITECTURE.md) · [验证记录](docs/VERIFIED.md) · [iPhone 伴侣应用](docs/IPHONE.md) · [参与贡献](.github/CONTRIBUTING.md)（详细文档为英文）

[AI Kakapo 指南](docs/ASSISTANT.md) · [模型目录](docs/MODELS.md) · [插件 SDK](docs/PLUGINS.md)

## 模型与许可证

[Kakapo Studio](LICENSE) 采用 **AGPL-3.0-only**，[插件 SDK](sdk/LICENSE) 采用 **Apache-2.0**。
各组件的适用范围和例外见[许可说明](docs/LICENSING-SCOPE.md)。向 Studio 提交实质性贡献时，需接受允许商业再许可的[贡献者许可协议](docs/CLA.md)。
仅向 SDK 提交贡献时适用 Apache-2.0，无需签署该协议。详见[贡献指南](.github/CONTRIBUTING.md)。

模型权重需单独下载，请查看各模型及其输出的[许可说明](docs/LICENSING.md)。
IndexTTS 通过[独立的可选组件](docs/OPTIONAL-WORKERS.md)提供，需另行安装并遵守其许可协议。

**Built with Fish Audio**。[Fish Audio Drama 3](https://huggingface.co/fishaudio/drama-3) 和 [MLX 转换版](https://huggingface.co/zealerx/drama-3-mlx-4bit) 适用 [Fish Audio Community License](https://huggingface.co/fishaudio/drama-3/blob/main/LICENSE)。
电子书读取功能部分改编自 [ebook2audiobook](https://github.com/DrewThomasson/ebook2audiobook)。第三方署名见 [NOTICE](NOTICE)。

克隆声音前请征得说话人同意。发布经过编辑的语音时，请明确说明。
