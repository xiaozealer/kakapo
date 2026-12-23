# 三个工作室项目

[← 返回首页](../README_zh-CN.md) · [播客](#field-notes) · [有声书](#the-lighthouse) · [音乐](#change-the-singer) · [English](PROJECTS.md)

以下截图展示了 Kakapo 编辑器的英文界面。你可以用自己的素材试试这些步骤。可用功能取决于硬件和[已安装的模型](MODELS.md)。

## Field Notes

**给播客开场留一段空白。** 主持人问，冰川听起来是什么样的？让冰层开裂的声音先回答，再接下一句旁白。

![五条音轨分别包含主持人、冰裂声、环境声、心跳和主题音乐](media/readme/podcast.jpg)

1. 导入录音，选中片段，请助手转写。对照文字稿检查剪辑建议，试听衔接是否自然。
2. 请助手在问题之后加一声清脆的冰裂声，在最后一句之后加入心跳。试听时核对两个音效的入点。
3. 在心跳上叠加轻柔的钢琴曲。逐轨单听，再试听混音。如果音效盖过人声，调低音量后再比较一次。

[剪辑录音](ASSISTANT.md#adjust-a-clip-and-undo-the-edit) · [混音与导出](USAGE.md#projects-and-the-timeline)

## The Lighthouse

**为守塔人设计声音。** 先描述他的年龄、音色和语速。试听一句，再把声音分配给 Elias。

![通过文字描述一位六十多岁、嗓音低沉沙哑的守塔人](media/readme/voice-design.jpg)

1. 打开 EPUB、PDF 或文本文件，选择章节并拆分台词。核对说话人，为每个角色分配声音。
2. 对比普通朗读和导演建议的语气。逐句调整后，再生成整章。
3. 请助手在念到“暴风雨”时加上雷声，再安排三声敲门声。检查入点，先单听背景，再配合对白试听。

![四个声音的《灯塔》剧本和下方的多轨配乐](media/readme/lighthouse.jpg)

[设计声音](USAGE.md#design-a-voice) · [指导表演](ASSISTANT.md#direct-a-book-from-script) · [通过 MCP 连接智能体](ASSISTANT.md#connecting-an-outside-agent-mcp)

## Change the singer

**保留伴奏，换一个声音演唱。** 在《Leave the Lights On》中，原曲已静音，分离出的人声和伴奏同步播放。

![原曲已静音，下方是独立的人声与伴奏轨道](media/readme/vocal.jpg)

1. 导入歌曲或从歌词生成歌曲。分离音轨，单听人声，检查是否还混有伴奏。
2. 选中人声，在片段工具中选择更换声音。选用已获得授权的参考声音。
3. 先保留原调试听。想听更低的音区，可以手动降调。配上同一条伴奏比较不同版本。

![选择已保存的参考声音并调整音高](media/readme/conversion.jpg)

[生成歌曲](ASSISTANT.md#generating-music-with-a-local-model) · [更换歌手](USAGE.md#sing-with-a-saved-voice) · [模型使用条款](LICENSING.md)
