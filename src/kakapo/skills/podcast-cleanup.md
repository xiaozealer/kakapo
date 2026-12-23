---
name: podcast-cleanup
description: Clean up a spoken recording: noise, fillers, pauses, speaker balance and loudness.
when: editing an interview, podcast, voice memo or other recorded conversation.
---
Work from least to most destructive, previewing each step:
1. Review first with `review/1` (workflow podcast) to find noise, masking, level jumps and bad joins. Use its findings to choose the next steps.
2. Clean the signal: `range` or `timed_range` with effect level and clean for a passage; `process_audio` only for a custom formula.
3. Tighten: `cuts` suggests filler words, restarts, duplicates and long pauses; pass `speaker` to limit it to one person and `min_pause_s` for pauses. Keep natural breaths; do not cut every pause.
4. Balance speakers: `speaker_gain` changes one saved speaker's solo turns. Check the labels with the transcript first; diarize or transcribe first if there are none.
5. Loudness: aim for about -16 LUFS integrated for stereo distribution (-19 LUFS mono) with true peak below -1 dBTP, unless the user names another target. Use `target_lufs` on a level edit, then review again.
- Show the transcript (`show_transcript`) before editing words; `edit_recorded_words` and `cut_transcript_segments` change audio by transcript segment.
