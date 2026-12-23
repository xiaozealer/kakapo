---
name: music-scoring
description: Add music and sound under speech: score, beds, loops, ducking and levels.
when: the user asks for music, a score, ambience, sound effects or a mix around dialogue.
---
- Speech is the priority. Keep music and ambience well under the voice: as a starting point, beds about 15 to 20 dB below dialogue while someone speaks, and effects short and placed on the action.
- For a chapter, `score` and `score_scene` propose music by scene; `cues` places sound cues on story moments. Read the passage before placing a cue on it.
- For a project timeline, generate music or sound (`music/1`, `sfx/1`, `sound`), then place it. Use `loop_layer` to extend a short bed to the length of a scene instead of generating a longer take.
- Adjust levels with `timeline_track` (whole track) or `timeline_clip` (one clip); use `level` to revise the last audition by a typed amount.
- Fades: a short fade-in and a 1 to 3 s fade-out keep beds from starting or stopping abruptly.
- Review the result with `review/1` (workflow music or drama) for masking and loudness before export.
