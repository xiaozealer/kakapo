# Adding a Studio action

A Studio action is a named capability with a public input schema, a selection
and a handler that can prepare a result. AI Kakapo, the Actions form and the
scoped MCP server discover the same registered operations. A button that opens
a local dialog can stay entirely in the editor.

For user instructions, see [Studio Actions](ASSISTANT.md#work-with-editor-controls).
For the language model interface, see [assistant/1](ASSISTANT_MODELS.md).

## Register a capability once

The host creates a copy of the [registry](../src/kakapo/studio/conversation/registry.py)
for each Studio instance. Trusted integration code can register an action after
mounting the conversation service. This example reads the saved timeline and
presents the selected clip’s start and duration in the requested units.

```python
from typing import Literal

from kakapo.studio.conversation.planning import Args


class Bounds(Args):
    unit: Literal["seconds", "milliseconds"] = "seconds"


def install(app):
    @app.state.studio_actions.action(
        "clip_bounds", Bounds, scope="clip", group="timeline",
        label="Show clip timing", label_zh="查看片段时间",
        description="Read the start and length of the selected clip.",
        read_only=True, external=False,
    )
    def bounds(chat, steps):
        store = chat.studio.workflow.plans.store
        start, duration = store.times(chat.project)[chat.ctx["clip"]]
        scale, unit = (1000, "ms") if steps[0]["unit"] == "milliseconds" else (1, "s")
        return dict(
            action="clip_bounds",
            title=chat.t("Clip timing", "片段时间"),
            detail=f"{start * scale:g} {unit} · {duration * scale:g} {unit}",
        )
```

Open a project, select a clip and search for **Show clip timing** in **⌘K** or
**Ctrl+K**. The form, in-app tool schema and help list come from this one
declaration. Register before serving requests. Registration is trusted Python
code and has the privileges of Studio. There is no HTTP endpoint for adding code.

For a built-in action use the `action` decorator in
[workflows.py](../src/kakapo/studio/conversation/workflows.py). A group
of related operations can supply a `catalog(chat)` provider. Register that
provider once. Recompute availability from the supplied selection whenever
the catalogue is requested. Discovery must stay read-only and work without
a running model. Keep expensive checks in the handler.

- `scope` is `studio`, `project`, `clip`, `book`, `line` or `range`.
  Studio scope is available across workspaces. Use `available` or a provider
  to enforce narrower conditions. A waveform range admits range actions only.
  The `direct` opt-in enables context-menu requests for a precise selection.
- Use closed `Args` models with bounded public data. The host supplies IDs,
  tracks, book state, selected voices and local paths. Exclude credentials,
  raw file locations, policy overrides and permissions. Use `Patch` when
  the model must pick a subset of optional settings. List real edit fields in
  `changes` so an empty patch or a target name alone cannot be submitted.
- Put machine-readable constraints on fields. The unit annotations in
  [quantities.py](../src/kakapo/studio/conversation/quantities.py) declare
  each field's unit and bounds; the model fills in the value and the preview
  shows it. Keep localized titles in `field_labels`.
- Never read the request's words in a handler. Everything a task needs is a
  typed field, so the same call has the same outcome in any wording
  ([test_wording_invariance.py](../tests/test_wording_invariance.py)).
  `needs_message` stays in the schema for the form, and no task sets it.
  Set `external=False` for host-only tasks,
  private catalogues and policy-sensitive actions. The scoped MCP server
  additionally filters unsupported field types, sensitive names and collisions.
- Use `read_only=True` for a standalone query. The model can discover it
  when a factual question needs local information. Such a query cannot return
  an approval, an editor command, an undo or a render callback.
  An edit prepares a proposal, with
  any render, apply and undo callbacks held in Studio. Recheck the original
  selection, rights, revision, locks and media when each callback runs.
  Never let a model approve a change, select a path or supply executable code.

## Combine operations

A plan has one to six steps. [Planner](../src/kakapo/studio/conversation/planning.py)
validates the sequence for every caller. Its compatibility rule also supplies
the **Add step** choices. Choose one of these execution patterns.

| Pattern | Intended use | Example |
| --- | --- | --- |
| Standalone | One operation with its own approval or read | A chapter score or an export |
| Transaction | Steps share a transaction name and the same handler. Stage the group on a private copy and apply it atomically | [Clip and track settings](../src/kakapo/studio/conversation/timeline_ops.py) |
| Chain | A shared handler runs compatible workers on a draft | [Clean up and transcribe a recording](../src/kakapo/studio/conversation/pipeline.py) |
| Last | A check on its own or a final check on a chain | Review the resulting podcast |

A chain or final step can declare `requires_previous=True` when the current
selection cannot supply its input. The catalogue includes this flag only
when needed. The form explains how to add that step after a compatible
source. Every caller must supply the source in the same approval group.
A separate read or an earlier approval cannot supply it.

A plugin implementing an existing operation can provide an eligible worker.
[Plugin recipes](../src/kakapo/studio/conversation/recipe_ops.py) can
combine known public operations using supported inputs. The host checks
provider identity, argument types and clip relationships. A new kind of
output still needs a public recipe with an executor binding or a trusted
workspace adapter. Internal worker schemas and arbitrary functions remain private.

## Share an editor control

For a visible, safe local button give the existing handler a stable name.

```html
<button data-studio-command="open_scene_copy" @click="open">
  Copy scene…
</button>
```

Use `data-requires-line` when a specific line must be selected. The
[host](../frontend/src/actions/host.ts) excludes hidden, disabled and modal
buttons. Dynamic controls can register through the same command map with
a guard that recomputes availability. The assistant can propose a registered
command. The editor resolves it again when the user clicks it. Dialog
acceptance, file grants, licence decisions and destructive confirmations
remain explicit user choices. Never annotate an approval button.

### Bind a guided action

A task that needs a file, microphone access or another local decision can still
take typed parameters. For an example, see
[the import operation](../src/kakapo/studio/conversation/project_ops.py) and
[the timeline handoff](../frontend/src/actions/timeline.ts).

1. Register an operation with `external=False`. Accept parameters such as the
   start time or a track name. A picker supplies the file after the user clicks.
2. Have the operation return a command and its validated arguments. A trusted
   handler in the editor binds them with `forProposal`. Set `proposalOnly` when
   calling the raw handler without arguments would skip a safeguard. The assistant
   cannot pass command arguments through the zero-argument `control` tool.
3. Recheck the active object, locks and saved revision after any wait, including
   a native picker or confirmation. Use `localGuard` for transient controls. Bind
   the current object and the values that invalidate an earlier approval. Keep
   paths, media keys and the values being compared inside the editor.
4. If a change can be reversed, bind Undo to the resulting state. A later edit
   must win over a stale Undo. When an audition is required, set
   `auditionRequired` to the number of clips the user must play before Apply.
   The playback gate concerns the editor UI. Server authorization still needs
   a valid single-use proposal and the same protected target.

For actions on saved names, bind the name to the affirmative part of the
request and check exclusions. Use the complete set of eligible labels with
`selection.names_in`. A longer saved title can include another title. Verify
that the match identifies one object before staging any destructive operation.
Re-resolve the object after confirmation.

## Exercise the interfaces

Use a disposable project. Post a JSON body such as
`{"context":{"workspace":"timeline","project":"p-123456","clip":"c1"}}`
to `/api/actions/list` with your own saved IDs. It returns available actions,
schemas, compatible successors, a revision and any matching queued proposals.
The wire contract is `studio.actions/1`, used alongside `assistant/1` and
`review/1`. The `schema_hash` is SHA-256 of the canonical UTF-8 JSON containing
`contract`, `max_steps` and the ordered `actions`, with sorted object keys,
unescaped Unicode and no whitespace. Language, selection kind and providers
can affect the menu. The separate `revision` binds the saved selection and
must never be reused as a schema version.
To stage a local edit, post the same context, the revision and a `steps` array
to `/api/actions/preview`. The regular assistant presents the result. A changed
selection or revision requires rediscovery.

[Scoped MCP](ASSISTANT.md#limit-an-agent-to-proposals-for-a-selection) calls
the proposal interface with `external: true`. A fixed launcher selection also limits
which targets a handler may resolve. Apply the same restriction at discovery and
when building a preview. If a task needs another selection, declare it local-only
or require a broader launcher selection. For example, a single-line context
cannot copy the line's settings onto the rest of the chapter. Keep this restriction
separate from local Studio chat, which can explicitly address a different passage.

Studio holds up to 32 requests for ten minutes. The client receives a receipt,
while Studio holds any private
audio and all approval handles. Opening a proposal revalidates the original
request before presenting it. This boundary applies to the scoped MCP process.
The local Studio HTTP API assumes a trusted client. Keep it on a trusted host.

1. Add a regression test for discovery, invalid values, changed selections
   and missing capabilities. A mutation also needs an exact undo test or a
   documented irreversible effect with explicit user review.
2. Add or update the relevant row in the [editor inventory](ACTION_INVENTORY.md)
   when changing UI handlers. Run `python scripts/audit_editor_actions.py --check`.
   The audit detects new handler keys, retired bindings and unknown routes.
   Tests must cover behavior that shares an existing key.
3. Run `python -m pytest tests/test_action_registry.py tests/test_action_values.py tests/test_mcp_actions_studio.py tests/test_external_selection.py tests/test_action_track_scope.py`.
   From `frontend`, run `npm run build`, `npm test` and
   `npm run e2e -- tests/actionRegistry.e2e.ts`. That browser test registers
   an extra operation, renders real audio and checks Apply and Undo.
