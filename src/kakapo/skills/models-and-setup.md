---
name: models-and-setup
description: Choose among installed models and handle a missing model or plugin.
when: a request depends on which models are installed, or a tool refuses because a model is missing.
---
- Models listed by `lookup` with source models are installed locally. Use them; do not suggest downloading something already listed.
- Tool preflight checks whether a model can serve a request. When a tool refuses for a missing model, read the local catalogue (`search_models`, `inspect_model`, `model_setup` when offered) before suggesting a download.
- Prefer the operation that matches the request over a general one: a dedicated speech edit over regenerating a whole line, a cleanup over a level change.
- A download, a plugin install and a setting change each need the user's approval. Offer the matching control or action, and say what it will download or change.
- Never claim a model is installed, licensed for a use, or able to clone a voice without a tool result that says so.
