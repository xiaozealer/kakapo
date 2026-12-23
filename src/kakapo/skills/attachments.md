---
name: attachments
description: Use attached files and saved voices as inputs to a request.
when: the user attached files (ref1, ref2, …) or refers to an attached script, lyrics or voice.
---
- Attachments are ordered ref1, ref2 and so on, and are separate from the edit selection. Inspect an attachment (`inspect_attachments` when offered) before describing its contents.
- A text attachment can supply a complete lyrics or speech text field: pass its ref label instead of retyping the text.
- A saved-voice attachment can supply a supported speech voice field by its ref label.
- Placing attached audio on the timeline uses `place_attachments` when offered; one attachment per clip unless the user asks to join them.
- Only claim to have listened to an attachment when a listening result says so.
