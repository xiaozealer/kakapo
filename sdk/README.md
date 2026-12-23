# Kakapo plugin SDK

Build and test a model worker independently of Kakapo Studio. The SDK, including the worker shim,
conformance kit, schemas, examples and starter template, is licensed under [Apache-2.0](LICENSE).
Copyright 2026 Zile Xiao. No Studio contributor agreement is required for SDK-only work.

## Choose a starting point

| Goal | Start here |
| --- | --- |
| Run a worker with Python alone | [Timing Tone](template/worker.py) uses `speak/1` to turn text length into a tone. Its [recipe](template/recipes/tone.toml) adds a menu task. |
| Process an existing clip | [Podcast Rescue](../docs/PLUGINS.md#podcast-rescue) builds a high-pass filter, connects a separator and adds a skill for AI Kakapo. |
| Integrate a model | Find the [request and response](../docs/PLUGINS.md#the-operations) for your operation and its [JSON schema](conformance/vs_conformance/schemas/). See [singing voice conversion](../docs/COMMUNITY.md#change-the-singer) for an example design. |
| Create an instrument | [Chimes and Nightfall](../docs/COMMUNITY.md#try-the-local-examples) show how to make sound effects without downloading a model. |

## Test a worker

From this directory, use Python 3.13 and its standard library. The conformance kit starts the worker, so run it only on code you trust.

```sh
PYTHONPATH=conformance python3 -m vs_conformance template
```

The kit checks the protocol, generated files, invalid requests and cancellation. Listen to the output separately. For a preset instrument, provide three supported prompts in `tests/golden.json` so the kit exercises real sounds.

Copy `template/` for a working example. Replace the example implementation, identify your changes,
retain the Apache license and notices for SDK material, and document the terms for your code and
model separately. A local Studio install also provides `kakapo plugins new`.

See the [protocol guide](../docs/PLUGINS.md) and [license map](../docs/LICENSING-SCOPE.md).
Using the SDK does not grant additional rights to Studio internals, third-party code or weights.
