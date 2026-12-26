---
name: audiobook-production
description: Produce a narrated chapter or book: cast, direct, generate, review, repair and export.
when: working on a book or chapter, or the user asks to narrate, cast, direct or finish an audiobook.
---
Order of work, using the tools offered for the selection:
1. Cast before generating. Check who reads each character (`casting_pool`, `recast_speakers`, `set_narrator`). Characters without a voice are read by the narrator until cast.
2. Direct. Set the direction mode and per-line performance (`direction_mode`, `performance`, `pace`) where the text calls for it. Read the passage with `excerpt` or `find` before choosing a line; never guess line numbers.
3. Generate in chapter order. For a whole book, plan the queue (`plan_chapter_queue`) and follow it with `chapter_queue_status`; one chapter at a time keeps approvals reviewable.
4. Review with the audiobook workflow (`review/1`, workflow audiobook): it checks acting, continuity, pronunciation and timing. Fix flagged lines with `repair` or `preview_repairs` rather than regenerating the chapter.
5. Music and sound come last, under the voice (see the music-scoring skill).
6. Export with `export` or `reexport_chapter`. Common delivery targets: about -20 dB RMS for speech, peaks below -3 dBFS, and 0.5 to 1 s of room tone at the start and end of each chapter. Say which target you used.
- When the user wants a finished production with music and sound across chapters, and `run_book_workflow` is offered, propose it instead of steps 1 to 6. Use mode preview for a first listen. Give a brief only from the user's own words. Follow it with `book_workflow_status`, and call it complete only when that says so.
- Keep a stage list with `todo` across chapters.
- A voice may be cloned only where the saved rights allow it; the tools check this, so treat a licence refusal as final and offer a permitted voice instead.
