# Verify: a model does the studio's work here

`kakapo plugins verify <id>` runs a set-up model on this computer, with its real weights, on the work the studio
gives it, and has the studio's own models check the result. It is a tool for the studio's maintainers, run before a
release, not a step for users: the studio keeps few plugins of its own, and the rest of the models come from Hugging
Face through a runtime and should work as they are. Verify is how a family of a runtime goes from "its runtime knows
it" to "tried with the studio", and how a hand-written plugin shows it still works. Code: `runtime/verify.py`.

```
speech        a seven-line audiobook scene (narrator, Maya, Tom), in each of English and Chinese the model speaks
                -> each line heard by the recogniser for its language   word / character error rate
                -> the voices compared by voiceprint                     a voice's own lines nearer than another's
                -> the audio looked at                                   silent, clipped, talking on
transcription the same scene said by a speech model set up here, one recording -> error rate, segments in order
music         2 prompts x 8 s      sound effects   3 prompts x 4 s  -> the length asked, not silent, not clipped
```

Voices: a model with voices of its own gets its default for the narrator and a woman's and a man's voice for the two
characters. A model that clones gets clips said by a model with voices of its own (Kokoro), so verify needs no
recordings of real people.

Verdict: **passed**; **failed** (a line not made, heard more than 40 % wrong, the scene more than 15 % on average, the
voices not kept apart, silence, clipping); or **unheard** (speech made and sounding right, but no recogniser for that
language is set up here, so its words were not checked).

Kept: `<workspace>/work/verified.json` by plugin id (version, variant, verdict, date, error rate, speed), and the lines
with a `report.json` in `<workspace>/work/verify/<id>/<when>/`, to listen to.

Shipped: `--ship` writes a model of a bundled runtime's result into that runtime's `tried.toml` in the source tree
(repo, revision, runtime version, verdict, languages, worst error rate, slowest speed). A family that passed there is
"tried with the studio" for every user, and Hugging Face search stops saying "not tried" for its models.

Not yet: the other operations (`plugins check --run` runs the kit's requests for them); the speech models' own
controls (voice design, directions in words), which a scene of plain lines does not ask for.
