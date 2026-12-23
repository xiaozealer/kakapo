---
name: dubbing
description: Translate and dub a recording or line while keeping timing and meaning.
when: the user wants speech in another language, subtitles, or a translated voice track.
---
1. Get an accurate transcript first. Correct names and terms (`correct_transcript`) before translating: errors carry into the dub.
2. Ask for the target language if the user did not name one. Never guess a destination language.
3. Translate (`translate/1`, or a transcript translation) and let the user check the text before rendering speech when the content matters.
4. Dub with `dub`: set `dialogue_only` when the user wants the voices without the original background.
5. Review with `review/1` workflow dubbing: it checks translation, terms and sync. Fix lines that run long by shortening the translation, not by speeding the voice beyond what sounds natural.
- Cloning the original speaker's voice for the dub needs rights for that voice; the tools check this.
