# Plugin template: a `speak/1` tone

To start a plugin of your own, `kakapo plugins new <id> --op <operation>` makes a folder that passes the
conformance kit as it is, for any of the studio's fifteen operations (`plugins new --list`; for speak/1, `--voice
preset` makes one that speaks in its own voices instead of cloning). Write its "fill in" values, then follow the steps
it prints ([docs/PLUGINS.md](../../docs/PLUGINS.md), Quick start). This folder is a complete `speak/1` example: it
"speaks" a test tone as long as the text would take to say, using only the standard library.

```
plugin.toml        the manifest: who you are, the licences, how to start the worker, what it can do
worker.py          the worker: two methods, load and run_item
_vs_worker.py      the SDK shim, copied unchanged from sdk/kakapo_plugin/ (it speaks the protocol for you)
LICENSE            the licence of this folder's code
MODEL_LICENSE      the licence text of the weights, shown to the user to read (nothing asks them to accept it)
locks/             pinned requirements, one file per variant (empty here: no packages)
                   (lock against the baseline to share disk with the studio's models: docs/PLUGINS.md, section 7)
recipes/           tone.toml: a task this plugin adds to the studio's menus, named for example.tone
                   (optional; docs/PLUGINS.md section 6; delete it if you copy this folder and add no tasks)
tests/             golden.json (three speak/1 requests the kit sends) and a test that runs the kit
```

What it honours and drops, as the manifest says:

- `strength`: how deep the tone's tremolo is (native).
- `takes`: makes that many takes and keeps the best one (native).
- `style_text`, `mood`, `exemplar`, `events`: not supported, so listed under `lowering.dropped` in every result.

Run the kit on it from the repository root:

```
PYTHONPATH=sdk/conformance python -m vs_conformance sdk/template
```

Hear what it makes (this starts its worker, with the studio's own Python for a folder not added):

```
kakapo plugins try sdk/template --text "Hello there." -o tone.wav
```

What a speak/1 plugin declares and what the studio does with it: [docs/PLUGINS.md](../../docs/PLUGINS.md#speak1).
