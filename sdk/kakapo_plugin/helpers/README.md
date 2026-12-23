# Shared helpers (next wave)

This package is empty on purpose. The adapters below live in the studio today and move here in the next wave, as
standard-library-only modules a plugin can import or copy. They are model-neutral knowledge that every speech plugin
would otherwise rewrite. Until they move, a plugin that needs one copies the idea, never the studio's import: a plugin
does not import `kakapo`.

What every worker needs already comes with the shim, `_vs_worker.py`: reading an item's recording (`read_audio`,
`input_path`), writing its output (`write_audio`, `output`), the weights' folder (`weights_dir`), the PyTorch device
(`torch_device`) and letting go of memory (`free_memory`). Their signatures: docs/PLUGINS.md, section 2.

| Helper | What it does | Where it is today |
|---|---|---|
| Sentence chunking | Splits a long text into pieces a model can say in one go, at sentence and clause breaks | `plugins/openbmb.voxcpm2/voxcpm_text.py` (`pieces`) |
| Runaway check | Tells a take that kept going (babble, a loop) from a good one, by its length against the text's expected length | `plugins/openbmb.voxcpm2/voxcpm_text.py` (`runaway`; Breeze TTS 2's plugin keeps a copy, `breeze_text.py`) |
| Silence trim | Cuts leading and trailing silence from a take so lines join evenly | `plugins/openbmb.voxcpm2/voxcpm_text.py` (`trim_silence`; copied in `breeze_text.py` too) |
| Degree softening | Turns `strength` into a degree word in the line's language ("slightly", "稍微") before the style words | `kakapo/tts/degree.py` (`soften`; the VoxCPM2 and Drama 3 lowerings import it) |
| Mood words | Turns a `mood` (primary, intensity, secondary, mix) into words a style-text model follows | the VoxCPM2 and Drama 3 plugins' `lowering.py` (`mood_words`, one copy each) and `kakapo/director.py` (`mood_words`) |

Each moves with its tests, takes a language tag, and does nothing (rather than something wrong) for a language it
does not know. Moving them is a refactor of the studio too (the studio then imports them from here), so it waits for
the wave that moves the lowering into plugins.
