# Connecting a local assistant

The same assistant can write a scene, answer a question, inspect saved material or propose a change.
The model interprets the request. Studio owns the target, available tools, local worker policy, preview,
confirmation and undo. For the user and HTTP interfaces see [AI Kakapo](ASSISTANT.md).

Free text goes to the configured provider first, including follow-ups and questions about
available capabilities. An explicit editor shortcut already selects an operation. When no
provider is available, the offline editor supports a smaller command vocabulary. A provider
that has already returned a decision or seen an observation cannot silently switch to the
offline editor on failure.

## Plugin constraints and failed previews

The assistant sees installed local workers by operation. The matching entry in
`model_controls_by_operation` includes declared capabilities, duration and text limits,
language support, sample rate, speaker and reference requirements, and any requirement
to select a worker explicitly. Omitted fields are unknown. Declare applicable limits
in the plugin manifest (for example `max_s` on a generation operation). A named model
that cannot satisfy the request returns its constraints to the planning loop.

For a limit known only at run time, return a protocol error with structured data such
as `{"reason":"too_long","most_s":12}`. Studio forwards recognized reason codes and
numeric bounds, never free-form worker messages or arbitrary fields. This works for
both a failed batch and an individual failed item.

After a verified private preview fails on invalid inputs, unsupported features or
memory exhaustion, the original model can propose one revision within the turn budget.
The receipt must show no changes or concurrent edits. A revised proposal needs fresh
approval even in autonomous mode. Studio never retries an apply on its own.

## Choose an adapter

Install the Studio extra when updating a development checkout. It includes the small
[PocketFlow](https://github.com/The-Pocket/PocketFlow) runtime used for the bounded read loop.

```sh
uv pip install -e '.[studio]'
```

- **Ordinary chat.** Select a local folder or an eligible `chat/1` plugin in Models. The
  [chat adapter](../src/kakapo/studio/conversation/agent.py) uses JSON schemas for the conversation
  decision, answer or tool choice, and any arguments. It classifies the request before exposing the tool menu.
  A provider has to support the supplied schemas. A plugin with a remote or network-at-run variant is ineligible.
- **Native turns.** A local completion implementation can expose `assistant_turn(frame, schema)` in process.
  Return one JSON-compatible object or Python's `NotImplemented` to use ordinary chat. The signature is a Python
  integration point. External `chat/1` plugin workers still use the ordinary adapter.
- **Standard function calling.** A pinned local completion can implement `tool_chat(*, messages, tools)`.
  [The adapter](../src/kakapo/studio/conversation/function_calls.py) sends Chat Completions function
  schemas and accepts an assistant message or a single completed choice. Studio binds `studio_*` functions
  to the same action identifiers as MCP, with the original request and selection supplied by the host.
  `assistant_*` functions cover context reads and editor helpers. A read becomes a paired assistant tool
  call and tool result on the next decision. Studio checks every argument again, keeps approvals local
  and treats prose as text even when it looks like JSON.
  On Apple silicon, eligible MLX folders with tool support use the tokenizer's chat template,
  MLX-LM state machine and native tool parser. Unsupported runtimes can decline before generation
  and use ordinary chat. A malformed or truncated response cannot fall through to a different edit.
  This adapter opens no network connections and starts no model server.
- **A folder trained for native turns.** A verified `.kakapo-director.json` profile can declare
  `tasks["assistant/1"] = true`. Kakapo then sends the serialized frame and output schema in a single model
  call per decision. Create this profile only after evaluating the exact model. Keep its other verified tasks and
  use [director_profile.fingerprint](../src/kakapo/director_profile.py) to bind it to the weights, tokenizer
  and template. This verified format takes precedence over tokenizer function support. Replacing the files
  disables the declaration. Folder names and parameter counts are immaterial.

Every adapter offers the same tools and holds them to the same mode. The staged path for models without
native tool calling (route, choose, outline, fill) and the schema-constrained `assistant_turn` path both pass
each decision through `Interface.permitted`, so a draft or commit call in `plan` mode is refused with
`unavailable_here` whether it came as a tool choice, an outlined plan or a tool without arguments, and the
refusal names the calls it refused. `tests/test_adapter_tools.py` drives every phase 3–5 tool (`todo`,
`job_status`, `job_cancel`, `ask_user`, `propose_plan`, `draft_fork`, `draft_switch`, `delegate`, `set_goal`,
`run_code`, `skill`, the primitives) through both adapters in each mode: each is callable or cleanly refused,
never a crash or a silent drop.

## Local assistant reasoning

Open **Kakapo → Settings…** (⌘,) or use Settings in the sidebar. General includes language and conversation memory. Speech groups the voice reference, direction, batching and idle controls available for the selected engine. Model library handles downloads. Model defaults keeps per-model presets and project overrides together.

On Apple silicon, open **Settings → AI models → AI agent** and pick a local folder. Compatible chat templates expose
a **Reasoning** menu. Kakapo reads template declarations without running model code. It saves
settings by resolved folder. Models with a boolean switch offer Off and On. Templates with a declared
list of effort levels expose the supported choices. Qwen4 defaults to Low. Open **Model settings** beside an active role to see where its controls come from.
Temperature, top p, top k and min p are shared MLX sampler controls. A local template declares
reasoning options. Plugins declare their own controls per operation and variant. New plugin
settings use the same form and validation as existing ones. Undeclared options retain model defaults.
Under **Model settings**
the advanced response limit counts both reasoning and the answer. These preferences affect native
assistant calls. Schema-only tasks, audio listening and other role assignments keep their own settings.

To install [Qwen4 35B A3B 4-bit text](https://huggingface.co/mlx-community/Qwen4-35B-A3B-4bit-text),
search for its exact repository ID in the language model browser and choose the AI agent role.
The Mac runtime pins the Qwen4-capable MLX-LM source at a specific commit pending a compatible release.
The weights require about 31 GB of disk space. Allow memory for the full model plus context.

## Staged audio and feedback

`arrange_audio` uses the chapter clock or project timeline. Give each event a source, prompt and
duration. A line number makes the start relative to that recorded line. Otherwise it is an absolute
time. Supply a unique verbatim quote from the line to anchor an event to its spoken words.
The preview marks estimates where word alignment is unavailable. A shared style applies only to music prompts. The model can select eligible local music and
effects providers. Individual assets keep their source lineage, and generated material lands on
editable tracks. Ducking follows the saved speech at preview time. Re-render if its timing changes.

The registry can partition a record list by an explicit stage field. Each group goes through the
normal preview queue in order of first appearance. Dependent operation chains remain atomic.
For a live, eligible single-operation stage, `revise_step` exposes fields derived from that operation.
Omitted values stay fixed. A supplied list replaces the full list. The server validates the merged
arguments against the original action, live selection, model identity and remaining tool schemas.
Resubmitting a single stage with the same operation and name also retains the queue.
A different ordinary operation starts a fresh proposal. No pending approvals are restored from disk.

`process_audio` and the synth source use bounded sample expressions. The host parses a numeric
expression with the Python AST and interprets a closed set of NumPy operations on fixed-size blocks.
Variables are x (input audio), t (local seconds), pi and reproducible noise. The grammar accepts
addition, subtraction, multiplication, division, negation, sin, cos, exp, abs and tanh. The formula
has no imports, object access, subscripting, loops, user-defined functions or I/O. Unsupported syntax
and invalid numeric results stop the proposal.

## Skills

Workflow know-how lives in skills, not in the core prompt. A skill is a markdown file with front matter
(`name`, `description`, `when`) and a body of at most 8000 characters. Studio ships eight in
[`src/kakapo/skills`](../src/kakapo/skills): `multi-step-plans`, `creative-edits`,
`models-and-setup`, `attachments`, `audiobook-production`, `podcast-cleanup`, `dubbing` and
`music-scoring`. A model plugin can add its own (see [PLUGINS.md](PLUGINS.md)); they are named
`<plugin id>:<name>` and cannot replace a bundled skill. A skill file larger than 16 KB, or anything but a
regular file, is refused before it is read. In the tool description a plugin skill's line is marked
`(from <plugin id>)` and cut to 120 characters, and plugin lines together are held to 1,600 characters.

The `skill` tool (`assistant_skill` for native function calling) lists every name and one-line
description in a fixed order, so the list stays in the cached prompt prefix. Loading one returns its
body, its `when` line and a note that it is advice only. The panel shows “Guidance · name” under
“Checked locally”, and a saved chat logs `skill/load`. The core prompt keeps only the contract: tool
use, approval, results, untrusted data and safety. Approvals, scope and Studio's checks do not change
with a skill.

## Dynamic tool discovery

All workspaces use the same [function adapter](../src/kakapo/studio/conversation/function_calls.py).
For a request with at least 16 eligible Studio operations, it shows the assistant helpers, the
edits already eligible for the selection, up to six matches for the user’s message and a
`tool_search` function listing the remaining names. A model can
ask for more definitions by exact name or by purpose. Each search is one call on its own. Its result
lists the added names, and the next model request includes their full schemas. Search results persist
across reads within this request. A direct call to a deferred function also reveals its definition
on the next read or retry. A rejected call carries a code and a host-written reason. Unknown names
and functions outside the selection both return `unavailable_tool` to avoid advertising hidden actions.

A step marked `requires_previous` consumes an earlier step's output in
the same plan. For example, with no clip selected, a plugin can generate
audio and the following step can set its pan. Calling the second step
alone returns `missing_input` with `requires: "previous_output"` before
any worker runs. The model can choose a different function or ask a
question within the same turn. Studio never adds a source
on the model's behalf.

The next turn binds a fresh menu. Studio can show up to six recent operation names from preview
cards and proposed controls in the last three conversation entries, alongside the new matches.
Only names that still resolve in this menu qualify. Earlier arguments, media, targets and permissions
are never imported into the tool definitions.

[Discovery](../src/kakapo/studio/conversation/discovery.py) uses an in-memory SQLite FTS5 index.
BM25 ranks public function names, English and Mandarin labels, purposes and argument descriptions.
New registered operations participate automatically. No embeddings, online searches or persisted
project index are involved. Small menus, a missing FTS5 extension, searches with no new matches
and reaching the eighth search all expose the complete eligible menu.

Compare menus by setting `KAKAPO_TOOL_DISCOVERY` in the Studio process environment.

| Value | First request |
| --- | --- |
| Unset or `selection` | Eligible edit functions for the current project, clip, book, line or range, plus ranked matches, recent tools, references and helpers. Studio-wide actions, navigation and inspections remain searchable. |
| `on` | Smaller menu with ranked matches, recent tools, references and helpers |
| `off` | All eligible functions, with no search step |

Scope describes where an action is available. A selection-scoped action can include a removal.
Every mode uses the same validation and approval checks. Measure wrong proposals and latency
alongside successful edits when comparing modes.

The function list is a prompt optimization. Studio accepts an exact function call for a deferred name
only when the **current** bound registry permits it and the normal argument checks pass. An operation
removed from the current selection immediately becomes unavailable. Tool search cannot access media,
execute a command, grant consent, re-enable closed reads or extend a review menu.
Direct UI forms, MCP, verified single-frame profiles and ordinary schema-only chat keep their existing
interfaces.

### Modes and plan review

Every tool declares an effect tier: `read` (lookups, inspections, read-only plan operations), `control`
(`ask_user`, `todo`, `job_status`, `job_cancel`, `propose_plan`, `set_goal`), `draft` (a private render or
preview: `run_code`, `sound`, `level`, `task`, `review`; `delegate` with `kind: "chapter"`, while a
`reviewer` delegation is `read`) or `commit` (any plan operation that is not read-only;
it reaches the user as an approval card). The frame carries `mode`, with `name` (`plan`,
`interactive` or `autonomous`) and a one-sentence `rules`. A mode changes only which tier asks
([`modes.py`](../src/kakapo/studio/conversation/modes.py)); the loop and the prompt are the same:

* `plan`: the tool list is unchanged. A draft or commit call returns `refused` with code
  `unavailable_here`, `mode: "plan"` and a reason that names plan mode; a speculative edit after
  leading reads is dropped. The model presents its work with `propose_plan` (`summary`, and `stages`
  each with a `title` and a `detail`). The next turn's frame carries `proposed_plan` with its `status`.
  When the user approves, the stages become the `stages` list (the first `in_progress`), the mode
  becomes `interactive`, and `status` says to start the first stage. Approval of a plan approves no
  proposal. A cancelled plan appears in `history` with outcome `declined`.
* `interactive`: today's behaviour. Each render and each apply waits for a click.
* `autonomous`: when the model's proposal is a private render, Studio starts it as if the user had
  clicked, through `Turns.start`, so `before_action` guards and `PreToolUse` hooks for `studio_render`
  run and can refuse. The render's measurements return to the model in the same turn (the
  `phase: "review"` frame) and it can propose a replacement. The apply card that follows still
  waits for a click. `AUTONOMOUS_RENDERS_PER_TURN` (1) caps renders without a click per message.

`propose_plan` is offered in every mode, so a model can also ask for review of a long job in
Interactive. Changes of mode are logged as `mode/change` events, plan approval as `plan/approved`,
cancellation as `plan/cancelled`, and a render started without a click as `mode/draft_without_click`.
The request field `mode` is optional; omitted, a chat keeps its own mode, else `interactive`.
`planDecision: "approve"` answers the previous turn's plan card; `POST /api/assistant/plan/cancel`
with `turn` and `context` cancels it.

### Goals

`set_goal` (`objective`, `status`: `active` or `done`, `note`) sets the conversation's goal or marks it
done ([`goals.py`](../src/kakapo/studio/conversation/goals.py)). The goal travels in the turn state
beside `stages`, which is its plan, and the frame carries `goal` with `objective`, `status` (`active`,
`paused`, `done`, `stopped`), `rounds`, a `reason` when paused or stopped, and `rules` for the mode. A
reply carries the public `goal` and `continue`.

A round is one turn. After each round of an active goal Studio decides:

* `continue: true` only in `autonomous` mode when the round left nothing for the user: no approval card
  (`confirm`), no chapter drafts, no question (`ask_user`, `clarify`) and no plan card. The panel then sends
  the next round with `goalRound: true`; its `user` text is a fixed host sentence. A goal round is refused
  with 409 before anything on the previous card is retired unless the goal is active in `autonomous` mode.
* A card that asks the user pauses the goal (`reason`: `awaiting approval` or `awaiting the user's
  answer`). Approving it (`Turns.start`), dismissing it, or sending a message answers it: the goal resumes,
  unless the result asks again, such as a rendered preview's Apply.
* It stops on `set_goal` with `done`, on the user's **Stop**, when a soft budget has nothing left or a call
  was refused with `budget_exceeded`, and after `IDLE_ROUNDS` (3) rounds without a new `done` stage or a new
  draft.
* In `interactive` and `plan` the goal only persists; `continue` is always false.

`POST /api/assistant/goal` with `turn`, `context` and `command` (`pause`, `resume`, `stop`) is the user's
control; resuming is refused while the card still holds an approval. The model cannot resume a goal the
user paused (`set_goal` returns `refused`, `paused_by_user`). An approved action's result keeps the
conversation's `_chain`, `mode`, `stages` and `goal` (`Turns.CARRY`). Every change is logged as `goal/set`,
`goal/progress`, `goal/paused`, `goal/resumed`, `goal/done` or `goal/stopped` with the goal's snapshot;
`todo/write` events are now held until a new chat has its id. On restore (`Sessions.bind`) an unfinished
goal and the last stage list come back with `status: "paused"` and the restart reason.

### Subagents

`delegate` (`kind`, `task`, `chapters`, `parallel`) hands a self-contained task to a subagent and returns
one result ([`subagents.py`](../src/kakapo/studio/conversation/subagents.py)). A subagent is a fresh
`Dialogue` and `harness.Loop` with the same adapters and its own small frame: `user` is the task, `history`
is empty, `subagent` carries `id`, `kind`, `rules` (and `chapter`), and there is no `mode` entry. Its tools
are the reads (`plan` with read-only operations or, for a chapter, the chapter's operations; `inspect`,
`lookup`, `find`, `excerpt`) and `finish` (`summary`, `findings` with `title`, `detail`, `severity`, and
`handles`). It never has `delegate`, `set_goal`, `todo`, `ask_user`, job tools or `run_code`, so the depth
is 1; a call to one is `invalid` with `unavailable_tool`. Its native tool list is its own (`chain.subN`).

* **reviewer**: read-only, on the selection (and its pending draft, as `draft` in its frame) or one chapter.
  The result is `status: "ok"`, `code: "delegated"`, with `subagent`, `summary`, `findings`, `handles` (only
  handles that appear in its reads, with or without `@rev`) and `reads`.
* **chapter**: one subagent per chapter of the open book (`chapters`, or all of them; at most 12). Its
  proposal goes through the same guarded dispatch as the parent's and becomes an approval card. The
  parent's result lists `chapters`, each with `status` (`draft`, `no_draft`, `ok`, `refused`, `failed`),
  `title`, `changes` and `awaiting`; it never contains an approval. The reply carries `chapterDrafts`
  (`subagent`, `chapters`, `scope`, `subjects`, `title`, `detail`, `confirm`, `token`, `turn`, `context`) for
  the panel.

**Scope.** A subagent runs inside a scope root narrowed from its parent's with the same
`Turns.narrow(..., parent=chain)` every caller uses (see [Scope root and receipts](#scope-root-and-receipts)):
a chapter subagent to `("book", id, "chapter", n)`, a reviewer to the parent's root (it is read-only; a
chapter outside the parent's root is refused before it starts). The offer-time check therefore refuses any
proposal that claims another chapter, the whole book, a line of another chapter or a new project, and the
refusal (`refused` / `outside_scope` with `scope` and `outside`) goes back to the subagent, which may retry
inside its chapter, as any refused call goes back to a model. A draft card's `chapters` and `scope` line come
from the subjects Studio computed for it (`commits.chapters_of`, `commits.where`), never from the
subagent's assignment or prose, and the commit postcondition still undoes and refuses anything that changes
records outside the card's claims.

**Approval.** Each row is approved with the same single approval as any card (`POST /api/assistant/confirm`
with its token; one ticket at a time, no batch endpoint). The panel's **Approve all** is only those
approvals in order ([`chapterDrafts.ts`](../frontend/src/features/assistant/chapterDrafts.ts)). Each row
keeps its own reply: its preview (played against its own turn and chapter, with a required audition still
required), measurements, warning, the receipt's `outcome` (`applied`, `unknown`, `refused`, `failed`) with
the `changed` records, and its own Undo, which undoes only that row's records. A row that asks again (a
rendered preview's Apply) stays pending in its row, and a failed row does not stop or hide the others.

Each subagent's budget is `budgets.carve(parent, key, share)`: a `Carved` ledger with `share` of what the
parent has left of each soft budget (`SHARE`: a quarter for a reviewer, half split across a chapter
fan-out); every charge also counts for the parent. A subagent takes at most `DECISIONS` (16) decisions. At
most `MAX_CONCURRENT` (2) subagents run at once in the process; another is `refused` with
`subagent_busy`. Chapter subagents run one after another unless `parallel` is true, the runtime declares
`parallel` calls (`Director.parallel_calls`) and the parent has `DECISIONS` decisions left per chapter.

Events go to the parent chat's log, each tagged `subagent: "subN"`: `subagent/started` (`kind`, `task`,
`chapter`), the subagent's `tool/result`, `tool/refused`, `budget/charge` and hook events,
`subagent/draft`, `subagent/finished` (`status`, `summary`). Its draft cards log `action/started` and
`action/finished` tagged the same way, so an approval interrupted by a restart is reported as unknown;
their turn history is never the chat's. Guards and user hooks run inside a subagent as in the parent.

### One tool list per conversation

The native function list is fixed for a conversation (`function_calls.fixed`): every function
shown so far, in the order first shown. A later turn on the same selection sends the same tool
definitions byte for byte, so a provider's prompt cache keeps them. A new function, for example
one loaded by `tool_search` or offered by another selection after `historyFrom`, is appended at
the end; a function shown once is never deferred again. A function the current selection or state
cannot run stays listed under a neutral description with no parameters, so no earlier selection's
text (speaker labels, choices) lingers: calling it returns `refused` with code `unavailable_here` and
nothing runs. A changed definition (a field that depends on the selection) replaces the old one in place. The
written-answer round at the step limit still sends no tools. The list lives in memory, keyed by
the conversation id, for the 64 most recent conversations. The staged JSON adapter and the
single-frame profiles are unchanged.

`tool_search` lists the deferred names in its own description, so that one definition changes
when a search loads more; set `KAKAPO_TOOL_DISCOVERY=off` for a fully stable list.

This follows the deferred tool patterns in
[Codex](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/tool_search_spec.rs)
and [Claude Code](https://code.claude.com/docs/en/mcp#scale-with-mcp-tool-search).
The initial local ranking and search budget are Studio choices.

## Choose local models by role

The Director handles production tasks. You can use the same model across roles or choose separate
models for conversation and review. Tool failures go back to the agent for replanning.

| Role | Setting | What it does |
| --- | --- | --- |
| Director | `llm_path`, `KAKAPO_LLM_PATH` | Script, casting, direction, translation and any verified profile task |
| Assistant | `assistant`, `KAKAPO_ASSISTANT` | Holds the conversation and calls tools. Follows the Director until set |
| Reviewer | `reviewer_path`, `KAKAPO_REVIEWER_PATH` | Assesses measured results on preview. Listening also requires a verified local audio adapter |

Use the compact **Models** panel to set the **AI agent**, **Director** and **Reviewer** independently.
An agent or reviewer set to **Follow Director** tracks future Director changes. A named selection stays pinned.
In an agent-only workspace without a Director, the agent can assess measured checks.
Studio protects selected models from removal.

### Local Director names

The picker displays local chat folders named `MOSS 4B` and `MOSS 12B` as **Director 4B** and
**Director 12B**. The original folder stays in settings. Neither label installs a model, enables a
capability or changes its license. The bundled audio adapter still verifies the specific
OpenMOSS MOSS-Audio 4B export. A 12B label alone does not establish audio support.

### Testing a local listening pair

For an example on Apple silicon, choose Gemma 4 12B IT as AI agent and a compatible local
Director 4B export as Reviewer. The Director can stay unchanged. If it already uses
that export, choose Follow Director. Studio switches models on its serial MLX worker. Model swaps
can cost seconds per turn. No model weights or recordings ship with this code.

For a personal project, select a short scripted take and request an audiobook review with a delivery
goal. Approve the local checks. Look for **Director 4B listening estimate** and the `listening` entry in
`review/1`. A model's name on a chat reply alone does not establish that audio was reviewed.

* The adapter reads the selected take or trimmed excerpt, or a chapter line during its performance
  review. It accepts non-silent audio lasting 0.32–30 seconds. A script enables four-way emotion
  and word-agreement estimates. A direction adds an emotional fit check. Recording, podcast,
  cleanup and dubbing reviews can check for background voices by half.
* The encoder runs once per take. The local text model scores short choices using the encoded audio.
  Tied scores are unclear. Categorical results remain uncertain and cannot approve a repair, prove
  a transcript correct or authorize a retry. Direct human audition and existing specialist checks
  remain available. Whole mixes and ordinary edit previews may supply measurements alone.
* The audio input badge identifies a supported export layout. Before inference Studio checks the
  pinned identity and the export's language and encoder hashes. A missing or unusable encoder
  supplies no acoustic estimate. This adapter is disabled outside personal projects. A model's
  license still governs its use.

In **Settings → Model library → Search Hugging Face**, choose the destination role and enter a model name,
repository ID or URL. You can also click an example to start a search. Studio checks each visible result.
Check its license and size, click **Download**, then click **Use as AI agent**, **Use as Director** or
**Use as Reviewer** on the same result. Downloads leave existing selections intact.
In **Model library**, the **Local language models** section lists discovered folders even when
they have no plugin. Filter by name or assigned role, expand **Folder** to see the location, or
choose **Use as…** to assign a model. **Refresh local models** checks for folders added on disk.
**Active models** shows the same selections and lets the agent and Reviewer follow the Director.
Weight sizes count the top-level safetensors files. The footer estimates plugin downloads separately. The library filter only searches the local catalog.
Studio uses the installed MLX or Transformers runtime directly. No separate model server is required.
An architecture check does not guarantee a compatible chat template, function calls, memory fit or audio input.
Only root safetensors and supporting data are downloaded, pinned to the checked revision. No repository code runs.
The **AI agent** control also accepts a local model folder. Click **Use model** to confirm it.

The assistant's choice is written `<kind>:<target>`.

| Choice | Runs | Tool calls |
| --- | --- | --- |
| `folder:/path/to/model`, or a bare path | In Studio, sharing one loaded model with the Director | The adapter order above |
| `plugin:<plugin id>` | An installed `chat/1` plugin on its own worker | Ordinary chat |
| `endpoint:http://127.0.0.1:1234/v1#<model>`, or a bare address | An optional loopback Chat Completions endpoint configured explicitly through the API | Standard function calling |

Set it with `POST /api/model` and `{"assistant": "<choice>"}`, or ask the assistant to switch the assistant
model to a listed one by name. The switch uses the same approval and undo as the other roles. An empty choice,
or a bare path matching the Director, hands the conversation back. Use the explicit `folder:` prefix to pin it. `GET /api/models` lists the choices under `assistant`:
model folders, chat plugins that are set up, and a chosen server. Models shows the assistant's model beside the chat model.

A folder can stay where another app keeps it. Its siblings then appear as choices. A server is named by its
address. Choosing one asks it for its models once and names them if yours is missing. Studio sends it the same
messages and function schemas as any other adapter, keeps only the function name and arguments from its reply,
and follows no proxy or redirect. The server manages its own memory and chat template.

Nothing chosen here may leave this computer. A plugin with a remote or network-at-run variant and a server
that is not on a loopback address are refused. A model without a verified licence holds the conversation in
personal projects only, and other projects keep it on the chat model. A reply names the model that wrote it.

[One module](../src/kakapo/llm_providers.py) owns the kinds. A new kind states its choices, checks one and
returns a completion: a callable for a prompt and schema, with optional `tool_chat` or `assistant_turn`.

[Local selection](../src/kakapo/llm.py) still enforces project permissions. Unverified model folders
are eligible for personal projects only. Changing a model mid-turn invalidates the request. No adapter may
fall back to a hosted provider. Switching the conversational model does not change the renderer or grant it
access to audio.

The registry exposes public fields to all adapters. For example, `translate/1` produces a written
transcript translation and `dub` previews an entire recording with its background and original voices.
Both accept the language field `to`, which the model sets from the request. An unknown destination
stops the draft before a worker starts.
For direct clip editing, `music/1` and `sfx/1` can place a new layer within the clicked clip.
Studio validates the proposed placement and checks the rendered result before offering Apply.

## Writing tool descriptions

Define each operation's purpose and its public argument descriptions where the action is registered.
The editor, agent and registry replay read these fields together. Describe what the caller gets back,
which selection is affected and when a similar tool is a better choice. Keep navigation separate
from retrieval. A function that opens a view cannot supply the text shown there.

For each argument, describe units, reference points, the meaning of omission and any interactions
with other fields. Keep ranges, choices and required fields in the schema. Some local chat templates
strip numeric limits. Include important limits such as the page size in the description too,
using the same constant as the validator. For a list of records,
describe both the list and its item fields. [Plugin recipes](PLUGINS.md#which-recipes-can-the-assistant-call) inherit host descriptions.
Discovery indexes public provider names and validated preset choices. A tool binds to the recipe
declaration, so changing or removing it invalidates pending renders and approvals. Studio resolves
output references internally and validates the returned tracks before offering a mix.
Keep private paths, user content and third-party instructions out of the descriptions.

Use the [function adapter tests](../tests/test_function_calls.py) to check the provider payload,
then [replay the registry](../scripts/director/registry_examples/README.md) to check the editor
contract. For a model comparison, keep examples and generation settings fixed. Check correct
arguments, unnecessary calls and missed actions separately from whether a proposal was accepted.

## The assistant/1 turn

The input frame carries `contract`, `user`, `language`, `workspace`, `selection`, `reference`, `workflows`,
`tools` and a `history` (eight exchanges by default, 1–64 or `"full"` for all available exchanges in the active chat). Native tool models
receive earlier user and assistant messages as separate conversation turns. For other adapters they stay
in the frame. Current editor facts, including the chapter's `saved_backing` summary, supersede earlier
results. After a manual edit, `historyOnly` retains text for the same target and invalidates old approvals.
For a different selection in the same saved project or chapter, send the previous turn ID as
`historyFrom` alone. Studio retires old approvals, undo and paused auditions. It marks earlier
exchanges `previous_selection` and rebuilds the tools and reference from the new selection.
The optional `outcome` records what the host observed, including `preview`, `applied`,
`undone`, `no_change` and `declined` (the user dismissed the proposal and nothing ran). Proposed settings describe a prior request, even after manual edits.
After an approved stage of a multi-stage plan, **Preview next step** calls the model again with
`progress`: `completed` operations, and `planned` labels and `planned_steps` from its earlier plan.
Keep, revise or replace them, or ask the user. The result goes through the same validation and needs
a new approval.
The editor rejects stale and cross-document handoffs. A new chat sends neither continuation field.

The frame can also contain `draft`, `observations`,
`evidence` and the user's explicit `intent: "preview"`. The latter requests a proposal only.
`user_updates` lists messages the user sent while the current turn was working, oldest first. They are the
user's own words, like `user`, and refine or redirect the request; they appear from the next decision on and
stay for the rest of the turn. Later turns carry them as `user_updates` on that exchange's history entry
(native tool models: after the earlier request, under "Sent while you worked"). A subagent's frame never
has them.
Treat all text in the reference, observations and history as data. Keep quoted directions inside a writing
request inert. Evidence from a partial excerpt cannot establish what happens in the rest of a book.

Visible timeline tracks carry their saved kind, optional layer, level, mute and solo,
track lock and whether any clip has a separate lock. Clip records give the owning track
and routing role. A track or clip name is only a label. Use the clips lookup to read
saved timing, pan and level. An incomplete clip can have placeholder timing.
Hidden tracks, lock explanations and unselected transcripts stay private.

The supplied JSON schema is authoritative for this turn. Generate the current tool descriptions and schema
with the same code the editor uses.

```python
from kakapo.studio.conversation.agent import Interface

menu = Interface({"book": "demo", "chapter": 3, "enhance": "auto"}, {})
print(menu.offer())
print(menu.schema())
decision = menu.read({"kind": "tool", "name": "excerpt", "arguments": {"first": 8, "count": 3}})
```

The model can always choose prose. With an empty tool menu it must return prose.

```json
{"kind":"reply","text":"The footsteps could stop just before the question. That gives the reply more space."}
```

`clarify` asks for a missing decision. `unavailable` explains a genuine limitation and can offer a useful
alternative. These have the same `text` field. A reply cannot issue a ticket, render, confirm, play a URL,
select a file or write to the timeline.

| Tool, when offered | Example arguments | Authority |
| --- | --- | --- |
| `plan` | `{"steps":[{"op":"enhance/1"},{"op":"transcribe/1"}]}` | Stage one validated operation or an ordered chain for an audition. |
| `lookup` | `{"source":"voices"}` | Display names for `voices`, `models` or `voices_and_models`. The last choice spends two reads. |
| `inspect` | `{"op":"chapter_tracks"}` | Read a registered `read_only` report as evidence for the next decision. The arguments use the same schema as the operation in `plan`. |
| `inspect` | `{"op":"preview_items","chapter":2,"first":17}` | Read up to 16 entries from the pending preview. Omit the chapter to read across the full proposal. The operation is only visible while that preview is available. |
| `find` | `{"phrase":"station bell"}` | Literal matches in the saved chapter, with bounded context. |
| `excerpt` | `{"first":8,"count":3}` | Consecutive saved lines. Continue a partial page at `next_line`. Each row has its position `line` and a lasting `line_id`. |
| `sound` | `{"source":"generate","role":"effects","description":"A single porcelain clink"}` | Propose one new layer. The host binds its timing and checks the renderer. |
| `level` | `{"delta_db":-2}` | Revise only the pending sound audition. |
| `review` | `{"scope":"mix","view":"saved"}` | On a timeline, a read: the local Reviewer's findings on the selection or the mix as the view shows it (a pending draft by default). In a book, propose a chapter review of saved takes. |
| `task` | `{"recipe":"transcribe"}` | Offer a self-contained recipe advertised for the selected clip. Studio supplies the input. |
| `edit` | `{}` | Submit the original request to existing editor planners, including their scope and permission checks. |

A named texture is a continuous background. A specific event needs a separate effects render. For an idea
from the conversation use `focus: "suggestion"`. An optional `passage: [first, last]` can locate one contiguous
span in a supplied chapter excerpt when Auto has no deliberate selection. Studio checks those lines again
against the saved version. Explicit addresses and direct selections take priority.

## Discover and compose operations

The [Studio registry](ACTIONS.md) binds [workspace adapters](../src/kakapo/studio/conversation/workflows.py)
to the current selection and supplies `tools.plan.operations` at request time. The model may use an offered operation's name and public fields.
In a native turn the entire plan fits in one decision. Ordinary chat models choose a sequence first,
then fill in each step using its own schema. The server checks both forms again.

```json
{"kind":"tool","name":"plan","arguments":{"steps":[
  {"op":"enhance/1"},
  {"op":"transcribe/1"},
  {"op":"mix","gain_db":-2},
  {"op":"review/1","workflow":"podcast"}
]}}
```

A book can offer `{"op":"score","layers":["music"],"music_mood":"grief"}`. Read the allowed
values from the current schema. Use `auto` for story-led scoring and `changing` for a requested
progression. The app supplies the selection. A playback position alone leaves the chapter
as the default. Existing layers and locks still constrain the result. To leave a layer out, the model
omits it from `layers`.

For new layers the assistant supplies the full set. The optional flags `sparse_music`
and `soft_backing` choose music at highlights and a 4 dB reduction on new
clips, respectively. Both default to false on a typed creation. Offline
requests without a plan retain their wording-based defaults.

New layers are levelled by measurement. Studio measures the narration and
each new layer, then gives the layer one clip level that puts it a set
distance below the speech, 17 dB unless told otherwise. The optional
`music_under_db`, `ambience_under_db` and `effects_under_db` set that
distance per layer, from 0 to 40, where a smaller number is louder. The
rendered preview reports the distance reached for each layer and warns when
a layer sits more than 30 dB under the narration. Studio samples up to six
clips distributed across each new chapter layer, falling back to other clips
if none have measurable speech overlap. The estimate tracks subsequent
fader edits without changing source recordings.

The assistant can discuss these estimates in `draft.mix_check.layer_levels`.
Each row identifies the chapter, layer, number of usable samples, current
gain, measured distance below narration and faint flag. Zero samples means
unavailable. The preview sends up to 12 rows, prioritizing the auditioned
chapter and reporting `omitted_levels` for longer books. A different level
is a new proposal and needs its own approval.

Studio does not read the user's words to find exclusions. The model expresses what to
leave alone through its arguments: the layers it lists, the lines or passage it targets and
the `change` it requests for existing layers. The proposal and audition list the layers and
intervals so the user can check them. Locks and approved lines remain out of scope.

A sole passage with no eligible music cues skips the render step if music
was the only available layer. With no permitted choices left, Studio stops
before rendering. Proposals and auditions identify overlapping beds that
stay in place.

When offered on a clicked timeline clip, `music/1` and `sfx/1` create an independent layer
inside the saved, trimmed clip. The editor fills missing placement from the selection or the
recipe's defaults and shows the resolved times before rendering. It checks the actual
audio against the same window before offering Apply. A waveform range has its own menu.
An optional `placement` on each layer tells Studio to fit and balance a `background` under
the source or place a `cue` using its own times. This editor field stays out of the plugin
request. For chapter scoring the supplied `layers` bound the draft. The editor cannot add
an omitted layer or turn an addition into a removal.

The **Enhance with AI** button uses the same registered `score` operation. An operation can
declare a toolbar preset in the [planner](../src/kakapo/studio/conversation/planning.py).
The preset skips tool choice and passes through the same argument checks, staging, approval
and undo as a model plan. Test both entry points on the same input and compare the affected
clips, preview audio and state after undo. A level follow-up must target the active draft
even before any of its clips exist on the timeline.

### Where a proposal came from

Studio assigns a [caller](../src/kakapo/studio/conversation/planning.py) to the
proposal. A chat session can use both an assistant and an offline fallback. Only a
validated model plan receives assistant privileges. A continuation retains that
origin. Neither the chat request nor an operation can set the caller.

| Origin | How Studio treats the supplied fields |
| --- | --- |
| Assistant | May propose creative values and resolve a timeline track or a cast member from the current workspace. |
| Actions form | Uses the typed fields. A description, if the user wrote one, is shown with the proposal and never checked against the fields. |
| External proposal | The MCP bridge requests the external path. Studio limits scope, requires a description to show the user and queues the proposal for review. |

No origin reads the request's words to decide whether a call runs or what it changes: the
same typed call gets the same outcome in any wording or language.

The distinction describes editor behavior. The local HTTP API trusts programs
on this computer. The external flag selects a workflow and provides no client
authentication. Never expose the loopback API as a public service.

A timeline track can have a name the user never typed. Studio resolves the name
against visible tracks and rejects ambiguity. A preview identifies whole-track
changes, edits outside the selected clip's track and the clips removed by a
deletion. A model may propose a removal without matching a fixed list of verbs.
The user still has to approve the removal. A clip edit stays on the selected
clip. A different named clip cannot silently fall back to that selection.

For chapter backing levels, send an absolute `gain_db` or a signed
`gain_change_db`. Studio checks explicit numbers and the resulting level per
track. When the request compares layers or includes multiple clauses,
a word such as “louder” may describe something else. Studio leaves that
interpretation to the model and shows the proposed value. A model can
infer a change from wording outside the offline editor's vocabulary. Forms
with descriptions and external proposals retain their independent language
checks.

A constant level, mute or pan covers the whole clip or track, including pauses.
Studio displays this scope before approval. A comment about the sound of the
dialogue can inform the edit. A sound described as sitting under another
sound has no definite start or end. The model chooses between a whole-clip control and a
time-aware edit; the preview states the scope so the user can check its choice.

A waveform selection offers only range operations. With no highlighted time
span, a reference to the selection may mean the selected clip or a numbered
transcript segment. A reversible proposal can use that bound item. Whole-clip
level and pan previews identify the full scope. Time fields are identified by the
operation's seconds metadata. Deletion keeps its exact-name and native confirmations.

A chapter read and its follow-up proposal use the same bound cast and backing
tracks. The assistant may use an exact, unique name learned by inspecting
the chapter. A failed inspection reports the operation and a public reason
without repeating guessed names. An unnamed choice among multiple tracks
still needs clarification. A chapter backing edit previews the affected
layer in the mix, leaves narration intact and supports undo.

Script proposals compare each optional setting with every selected line before
checking a change. Repeating a saved voice leaves its references in place.
A different voice still needs an unambiguous assignment from the active bank.
If the assistant adds an unrequested assignment to a script edit, Studio
refuses it and names the field. The model can propose again without it.

The speaker in the excerpt is the character to target. An assigned voice can
play several characters. An unknown inferred speaker is refused with the reason.
Any new proposal must pass the same scope, lock and revision checks.

### Book and chapter scope arguments

Book and chapter tools take their scope as typed arguments. Studio never finds a
chapter, a line or a speaker in the request text. Without arguments, a tool acts on
the editor's selection: the clicked line, the selected range or scene, or the open
chapter.

| Argument | Meaning |
| --- | --- |
| `chapter` | Chapter number from the reference. Omit for the open chapter. |
| `whole_book` | `true` for every included chapter. Only for tools that can span chapters. |
| `first_line`, `last_line` | A passage in that chapter, counting from 1. `last_line` defaults to `first_line`. |
| `line_ids` | The `line_id` values of one contiguous passage, from the chapter excerpt. |
| `speakers`, `exclude_speakers` | Saved character names, `narrator` or `dialogue`. |

Line arguments apply to one chapter. `line_ids` and line numbers must name the same
lines when both are given. A line passage that isn't contiguous, a chapter that isn't
saved or included, an unknown speaker, or a speaker both included and excluded is
refused with Studio's reason. The model can correct its call or ask the user. Studio
never widens a refused scope. A clicked line (`direct`) and a proposal launched from a
fixed selection keep their limits: arguments can't reach other lines or chapters.
`excerpt` and `find` take an optional `chapter`, so the model can read a chapter
before acting on it.

Tools add their own typed values: `pace` takes `direction` and `percent`
(1–20), `performance` takes one to three `styles` from a fixed delivery vocabulary,
and `repair` takes `flagged` to choose among the lines the latest review of the same
chapter version flagged. Music and audio arrangement take the line arguments for a
passage of the open chapter. Locked material, recorded voice rights, revisions and
approval checks apply to every call.

### Approval scope

Studio checks the saved selection after planning and again before offering an
approval. If an editor change lands during either planning or review, request a
fresh preview. A request tracks the open chapter, or every included chapter when the
editor's scope is the book. A preview binds every chapter it changes with its own
snapshot. An answer to a question acts only while the saved selection the question
was asked about is unchanged. Routine background updates
to speech checks can finish while the assistant is working. Explicit inspections
and approved edits retain their own stricter checks.

When Studio can compare a staged edit with the saved state, the approval card
includes a `subjects` array. Each item has a `kind`, string `id`, display `label`
and `change` (added, removed, updated or reordered). Position changes also give
the old and new positions. The card uses these records in place of the current
focus, which can be different from the edit. Multiple changes have an expandable
list with the number of removals visible before expansion.

Each record can include a `controls` array for changes to its own gain, pan,
mute or solo. Each entry gives a `field`, the saved value (`from`) and the
proposed value (`to`). A new clip with a non-default control has only `to`.
A removal has no proposed controls. These values come from the draft. Track
and clip levels are separate adjustments, each in dB. Pan ranges from −1 on
the left to +1 on the right. Other changes still identify the affected record.

- Timeline drafts compare the visible tracks and clips, track order and project
  settings. Clip intervals carry `start_s` and `end_s` on the trimmed clip clock.
  The editor rechecks the saved revision and the staged content before saving.
- Book and chapter settings identify the affected book or chapter. Script,
  performance and pace proposals identify each affected line. A chapter number
  qualifies line, backing track and clip ids across a book. Chapter and line
  numbers start at one. A line record also carries `line_id`, which stays with
  the line through text edits, new takes and changes elsewhere in the chapter.
  Splitting a line keeps the id on its first part; joining keeps the first id.
  Chapter tools take either line numbers or `line_ids`.
- A preliminary render request can precede the actual edit. Inspect the card
  that authorizes the save.
- An action with no draft to compare, such as a book score, an export or a voice change,
  claims its whole scope root. The card says so with one subject marked `within: true`
  ("Anything in" the project, book or chapter). A card that creates new work (a new
  project, a duplicate, a scene copy, a template's chapter) shows it as a subject with
  id `new` and change `added`.

These are saved editor records. This list does not describe private worker
caches or derived narration timing. It can show which material the assistant
chose, but cannot determine whether this matches the user's intent.

### Scope root and receipts

Studio, not the model or the tool, decides what an approval may change, and checks it twice
([commits.py](../src/kakapo/studio/conversation/commits.py),
[records.py](../src/kakapo/studio/conversation/records.py)).

**Records.** Studio reads every saved editor record as `kind:id` paths: projects, their visible
tracks and clips, books, chapters and the chapter's lines (a narration clip is filed as its line,
by `line_id`). Volatile fields (timestamps, schema, mirror bookkeeping) and derived narration
timing are left out, so a record changes only when its content does.

**Scope root.** Each conversation has a scope root, held by Studio per chat: the project, or
the book, the editor opened. A chapter's companion project belongs to its book's root; with
nothing open the root is the whole studio. The selection is context, not a limit. A caller can
narrow the root, never widen it, with `Turns.narrow(context, conversation, path)`, for example
to `("book", id, "chapter", "1")` for a subagent working on chapter 1. A narrowed root also
stops the conversation from creating new projects or chapters beyond it.

**Claims.** When a proposal is offered, Studio computes what its card claims: the draft's
`subjects()` (each line, clip, track or setting), the chapters the card names, the new work the
operation declares in `creates`, or else the whole root, shown as such. A claim outside the scope
root is refused before any card, as `refused` / `outside_scope` with the `scope` and the
`outside` subjects, and nothing changed. An Undo claims exactly the records its action changed.

**Receipts.** Before an approved action runs, Studio fingerprints the records of the root and
logs `action/started` with a receipt: its id, kind, root, claims and the fingerprinted units.
Only the action's own writes count: a file another writer saves meanwhile, such as a
background render, is not the action's change. When the action returns or raises, Studio
compares the saved records and decides the outcome from that evidence, never from the
exception:

| Saved records | The action | Outcome |
| --- | --- | --- |
| Unchanged | raised | `failed` (or `refused` for an editor check): "Nothing changed" |
| Changed, all claimed | returned | `applied`, with the `changed` subjects on the receipt and in the next frame |
| Changed, all claimed | raised | `unknown`, with `changed`: the action did not finish, so Studio cannot tell whether it is complete. Read those records before trying again |
| Changed beyond the claims | returned | Undone with its own Undo, then `refused` / `outside_approval`, naming the records. If the Undo cannot put them back, `unknown` with what is still changed |

A raised action has no Undo of its own to offer: Studio does not restore files by hand, which
would bypass the editor's own bookkeeping. An earlier stage's Undo stays on the card. An Undo
is reported on the action it undoes: a failed Undo leaves the action `applied` with
`undo.outcome`; an Undo that stopped after changing records leaves it `unknown`.

**Fail closed.** A card the assistant proposed promises that its postcondition is checked. If Studio
cannot read the saved records before the action runs, the action does not run: it is `refused` with code
`unverifiable` and the sentence "Studio could not read the saved project to check this action, so it did
not run. Nothing changed." (409). If the records cannot be read afterwards, the action ran but what it
changed is not known: the outcome is `unknown` and the reply carries a warning, never `applied`. An
Actions-form preview approved by the user directly keeps running without a receipt.

**On the wire.** A finished job's reply carries `outcome` (`rendered` for a private preview that saved
nothing, `applied` or `unknown`), `changed` and, when it had any, `effects`; a failed one answers with its
status, `detail`, `outcome` (`refused`, `failed` or `unknown`) and `changed`. The panel takes a card's state
from `outcome` alone: a reply without one is never shown as applied.

An approval runs once. Tickets are single use, and each approved action has an identity: a
ticket re-issued for an action that already started, applied or ended unknown is refused, so a
retry never applies a change twice.

**Restart.** An `action/started` with no finish is reconciled when the chat reopens. The receipt
fingerprints every scope its claims reach, the root and anything granted beyond it (a new project
created from another project, an Undo's records), plus the areas of the effect kinds it declared. If
all are unchanged and no effect was logged, the action is `interrupted` ("nothing was applied");
otherwise it is `unknown` with the changed subjects. A receipt without fingerprints is `unknown`, and so
is one whose declared areas were not scanned completely, before or now.

**Outside the project.** Exports, settings, the voice library, installed plugins and models are not
records, but they are observable areas (`conversation/effects.py`). What an action did there is
established by ownership, not by whatever changed meanwhile:

- **Owned.** A file `storage` publishes inside an area, in the action's own context, is its effect, and
  so is anything it reports with `commits.observe(kind, name, change)` (a removal, a model install).
  Another job's publication during the same time is foreign, never this action's.
- **Declared.** A card declares the kinds it can cause (`effects` in the proposal, shown as
  `effect_kinds`). Each kind's areas are its owner's own paths (the voice library is everything
  `banks.locations` names: the default bank, the other banks, the active-bank choice and the built bank),
  so a declaration covers wherever the operation writes. Those areas are walked whole before and after
  (names, and sizes with times; a file up to 64 KiB by a digest of its bytes), to catch a writer that does
  not publish through `storage`. A change there that no other job published counts as the action's;
  undeclared areas are other work's.
- **Gaps.** A folder a walk could not read, or did not reach within 25,000 entries, is a gap. Nothing
  under a gap is inferred added or removed: a file is added or removed only when the walk without it saw
  where it would be, and updated only when both walks saw it. A folder is a change of its own only when
  nothing under it is listed; otherwise its contents say what happened, so a folder another job made for
  its own file is not the action's.
- **Complete or uncertain.** A kind with a gap, or with no registered area, is uncertain, and an uncertain
  kind never shows that nothing changed: an action that returns with nothing else to show is `unknown`,
  and so is one that raises. Changes both walks did see are still reported.

Effects count as changes: an action that raises after one is `unknown`, never "nothing changed". When an
action changed records outside its approval and was undone, Studio checks whether its effects went
with it: an area counts as restored only when it is back as it was, scanned completely; otherwise the
outcome is `unknown` and names what was kept. A module or plugin registers its own area with
`effects.area(kind, locate)`. Caches and content-addressed audio are not areas. Studio does not restore
files by hand: Undo is the action's own. Records inside the root are still diffed, so an export that
also edits the project is held to its claims.

### Combining steps

Plans have one to 64 steps. Each operation declares how it can be combined.

- **chain** processes the selected recording in sequence or creates an independent layer.
  `mix` changes the preceding result or, as the first step, the selected clip.
- **last** can run alone or finish a chain. A requested review supplements automatic checks.
  Written translation uses a visible transcript and leaves voice references and audio unchanged.
- **transaction** combines operations with the same transaction name and editor handler. Each step
  sees the previous changes on the private copy. Use `timeline_clip` for individual clip settings
  and `timeline_track` for track settings. In Script, `backing_track` shares a `chapter_backing`
  transaction. Set each named track once. Studio binds all names against the saved version
  before staging any change. The final audition, approval and undo cover the group.

### The draft workspace

A proposal that changes saved work is a private draft until the user approves it: a before/after
pair bound to the saved revision it came from. Timeline drafts (`preview.Edit`) and chapter mix
drafts (`score_edit.Draft`) follow one protocol in `conversation/drafts.py`: `subjects()`,
`compare()`, `offer()`, `revise()`, `summary()`, and for reads `current(project)`, `view(project)`
and `revision()`. The approval is bound to the exact before and after fingerprints, and every
existing check still runs on Apply and Undo.

The next turn's frame describes a pending draft the same way for both kinds, as `draft`: `kind`
(`timeline` or `chapter`), the number of `changes`, the first 12 approval `subjects`, `action`,
`title`, what the model can do with it (`model_can`) and, for a listening preview, `audition`,
`mix_check` and `preview_items`. It never contains approval tokens, callbacks, media links or paths.
While the draft is current, `draft.reads` says that reads show it and `draft.revision` is the
revision its timeline handles carry.

#### Reads see the draft

The model drafts, measures and refines before the user approves, so every read resolves against one
view ([views](../src/kakapo/studio/conversation/views.py)): the after-state of the
conversation's pending draft while the saved state is still the one it was made from, otherwise the
saved state. This covers `list`, `read` and `measure` on the timeline, `list` and `read` on a book
(a pending chapter draft's voice positions, as `pan` on each line), the reads and `studio.audio` of a
`run_code` program, timeline lookups, the timeline snapshot in the frame, and the Reviewer (`review`,
below). `measure` and `review` render the draft privately; nothing is saved. Each result carries
`view` (`state` is `draft` or `saved`). Pass `view: saved` to read what is saved now, for comparison.

Handles carry the revision of the view they were read from (a draft handle's revision is the draft
after-state's). One rule in the shared view layer (`View.admit` for reads, `View.check` for edits)
decides what an older handle may do:

- **Reads** (`list`, `read`, `measure`, `studio.audio` in a program) change nothing, so they always
  run against the current state: a handle from another revision or view (a saved handle read before
  drafting, a draft handle with `view: saved`, a handle from a dismissed draft or an older saved
  state) resolves the same object in the requested view (default: the pending draft) and returns its
  current record with fresh handles. `view.handles` then says, without naming the object, that the
  handle came from the saved state, the pending draft or an earlier revision.
- **Edits** (`set`, `place`, `split`, `remove`, and anything else at draft or commit tier) need a
  handle of exactly the view they change. Anything else is refused with `stale_handle` and a reason
  that says which state it came from, and the model reads again.

An object that no longer exists in the view (removed by the draft, say) is refused for both with
`unknown_handle` and a public reason that names the view, never the object.

Draft edits build on the same view: a `set`, `place`, `split` or `remove` extends the draft the reads
showed. A read keeps a pending draft pending, as a written reply does: the next turn can still refine
it, and the user can bring its approval back. Dismissing or applying it returns reads to the saved
state.

#### Review is a read of the same view

On a timeline, the `review` tool runs the local Reviewer (`review.check_view`) as a read: it checks
the selected clip (or the mix with `scope: mix`, or with nothing selected) as the view shows it, with
the clip role's default checks or a typed `workflow`, and returns `details` and bounded `evidence`
(checked, findings, numeric measurements, missing, uncertain, recommendation) to the model. While a
draft is pending, it checks the draft's after-state by default: the Reviewer loads the project
through a read-only store over the view (`views.ViewStore`), so a mix is rendered privately and a
trimmed or re-levelled clip is checked as drafted; `view: saved` checks the saved state. It offers no
card and changes no turn state, so the draft's approval stays valid: the model can generate, review
and refine before the user approves. A selected clip that the draft removed is refused with
`unknown_selection`.

What cannot run on an unsaved draft, and says so:

- The chapter review in a book (the `review` tool without a timeline) is an approved job over saved
  takes, and its card would replace the pending draft's approval. While a chapter draft is pending it
  is refused with `review_needs_saved`, `check: chapter_review` and `view: draft`; the draft stays.
- `review/1` and `compare_output` in a plan are proposals with their own "Run local checks" card for
  forms and MCP clients; as a plan's last step `review/1` checks that plan's own draft outputs. Called
  alone while another draft is pending, they still propose a new card, which replaces it. The model
  should use `review` to check a pending draft.

A pending timeline draft made by `timeline_clip` and `timeline_track` edits can be extended:
the model's next timeline edit on the same selection is staged on that draft's after-state,
and the new card lists every edit with one fresh approval. The earlier approval is retired by
the follow-up. Undo restores the state before the first edit. A draft is only extended while
the saved project still matches the revision it was made from; otherwise the old behaviour
applies and timeline edits stay closed until the preview is applied, dismissed or replaced.
Chapter drafts are not extended: their stages carry level measurements taken against the saved
chapter, so a follow-up revises them with the typed `level` tool or replaces them.
Applying, dismissing or a failed or started action retires the draft.

#### Kept drafts, restore and alternatives

A timeline draft made only by typed timeline steps (`timeline_*` tools and the general draft
tools) also keeps a change log (`conversation/draft_log.py`): the saved project's revision it
started from and, per alternative, the ordered batches of validated steps with the selection each
ran in (`workspace`, `project`, `clip`, `lang`, `direct`). Generated audio is referenced only by
its artifact key inside a `draft:` handle. The log never holds approval tokens, turn keys,
callbacks, media, paths or request text. A draft that another producer started (an arrangement,
transcript cuts) has no log and stays in memory only.

Each saved chat keeps at most one log, its newest turn's, in the `drafts` table of
`<workspace>/studio/assistant/history.sqlite3`. Retention, chat deletion and the private-turn rules
apply as for the event log: a private chat or turn writes no draft and forgets the kept one,
retention `off` writes nothing, and deleting a chat deletes its draft. Approving or dismissing
the draft, or a newer turn without one, forgets it.

Reopening a saved chat after a restart replays the active alternative on the saved project, batch
by batch, through the same validation and staging as the original edits. Nothing is applied and
nothing is offered. The frame's `draft.restored` says how it came back:

- `as saved`: the project is still at the base revision;
- `rebased`: the project changed and every batch still validates on it;
- `stale`: some batches no longer apply. They are dropped and listed in `restored.stale` with
  their number, operations and a public `code` and `reason`. `needs_render` means a batch's
  generated audio is no longer in the cache. Handles carry the revision they were read from, so a
  general-tool step never rebases: it comes back `stale_handle` and the model reads again.

A restored draft has no approval: `restored.needs_offer` is true and the model offers it again
with `draft_switch` on the active alternative, or extends it with another timeline edit. When no
batch applies, the frame keeps only the restore facts and nothing is pending.

Alternatives: `draft_fork` (a `name`) copies the pending draft into a new alternative and makes it
active; later edits extend the active one. `draft_switch` (a `branch`) offers another alternative,
replayed from the base, or the active one again. Each call retires the earlier approval and offers
only the active alternative, with one fresh approval. The frame lists `draft.alternatives` (name,
edit count, active) and the card carries `draftBranches`; the panel's selector posts
`/api/assistant/draft/switch` with the card's turn, which runs the same typed `draft_switch`
without the model.

Chapter drafts (`score_edit.Draft`) are not kept: their stages hold level measurements and
rendered stems taken against the saved chapter, which a replay cannot reproduce without running
the render again. They stay in memory and come back as an expired preview after a restart.

A rendered timeline arrangement (`arrange_audio` without a chapter) is a stackable draft too: a
follow-up timeline edit adds to it, and Apply verifies the generated clips' media with the rest.

### Handles and general tools

The model also gets a few general tools that work on any visible timeline object by handle, in the
same registry and approval path as the typed tools ([primitives](../src/kakapo/studio/conversation/primitives.py),
[handles](../src/kakapo/studio/conversation/handles.py)). They are offered only to the model:
Actions forms and MCP keep their typed forms.

A handle is `kind:id@revision`, for example `clip:c4@1a2b3c4d`. Kinds are `project`, `track`,
`clip`, `asset` (a take), `chapter` and `line`. The revision is the first 8 hex digits of the
fingerprint of the project as the read showed it, saved or pending draft (for chapters and lines, of
the chapter's line list, and of the draft when a chapter draft is shown). Every read returns records
with a `handle`, a readable `alias` and every property `set` may change, under its own name. A later
edit that passes a handle whose revision is not the current view's is refused with `stale_handle`,
while a read answers it in its view with fresh handles and a note
(see [Reads see the draft](#reads-see-the-draft)); a handle for an object that no
longer exists, or is on a hidden track, is refused with `unknown_handle`; a handle of the wrong
kind with `wrong_handle_kind`. A handle grants nothing: every call is still checked for scope,
locks and protection.

Hidden tracks are never listed. The one exception is a chapter timeline's own lines, which sit on a
hidden, locked narration track because the book edits them: the timeline summary and the `clips`
and `tracks` lookups report their clip count under `not_on_timeline`, so the model never tells a user
the chapter has no audio. No name, lock reason or other hidden track is shown.

| Tool | Effect | Safe to repeat | Takes |
| --- | --- | --- | --- |
| `list` | read | yes | nothing (the project's tracks, or a book's chapters), a project, track or clip (its tracks, clips or takes), a chapter (its lines); optional `view: saved` |
| `read` | read | yes | a project, track, clip or take; on a book, a line of the open chapter. Lists the `editable` properties with their bounds |
| `measure` | read | yes | a clip, track or project: peak and RMS dBFS and integrated LUFS (ffmpeg EBU R128) as it plays, before the mix limiter, first 300 s; a pending draft is measured as drafted unless `view: saved` |
| `set` | draft | no | a clip (`name`, `gain_db`, `pan`, `start_s`, `trim_start_s`, `trim_end_s`, `fade_out_s`), track (`name`, `gain_db`, `mute`, `solo`, `position`) or project (`name`, `sample_rate`, `channels`). Any other property is refused with `not_editable` |
| `place` | draft | no | a clip, a start time and optionally another anchored track |
| `split` | draft | no | a clip on an anchored track and an offset from its trimmed start |
| `remove` | draft | no | a clip or a whole track; media files are kept |

Reads take a fixed snapshot through their handles, so several can run in one batch. The draft
tools join the selection's `timeline` transaction: several calls in one plan, mixed with
`timeline_clip`, `timeline_track` and the other typed timeline tools, build one draft with one
card and one approval, and a follow-up extends a pending timeline draft. Commit stays with the
approval card; there is no apply, export or delete tool. Locked or narration tracks, locked clips,
the launcher's fixed clip selection and flow-track ripples refuse with `protected` or a fixed
reason. Read results reach the model as bounded `records` (at most 100 per page, scalar values,
text capped), never paths, tokens or audio.

Not covered yet: `listen` (the Reviewer path renders and judges audio, so it stays the typed
`review` and `sound` tools; `review` reads the same view as `measure`, see
[Review is a read of the same view](#review-is-a-read-of-the-same-view)); `generate` per plugin contract (generation is a render job with its
own approval; the typed speech, sound and music recipes remain); `process` (the sandboxed formula
is the range preview `process_audio`, not a timeline draft); draft tools on book lines and
chapters (chapter drafts carry level measurements against the saved chapter, so lines and
chapters are read-only by handle); and a chapter's `arrange_audio` or `score` draft does not
stack with timeline edits.
- **alone** uses a dedicated editor transaction. Examples include a selected range, a book score,
  stem separation, dubbing, a voice-library change and an export. A range has its own tools.

The structured plan schema offers one read at a time or a plan of up to 64 edits. This lets
the provider use the returned evidence to choose arguments for the next call. Adapters can
also receive parallel function calls. The entire batch must pass schema validation before
anything runs. Studio then runs every read in the batch. Edits sent after reads in the same
message wait: each comes back as `interrupted` with code `awaiting_reads`, paired with its
call, and the model decides whether to send it again. If every read in that message returned
exactly what the model had already seen, the edits were chosen on current data and become the
proposal. Prose cannot produce an approval, and Studio never turns a reply into a proposal.
Studio never forwards callbacks, file links or the raw report object as evidence.

The [approval sequence](../src/kakapo/studio/conversation/series.py) keeps compatible groups
atomic. A second group requires a new preview, bound to the current selection, saved revision,
model and available operations. Choosing **Preview next step** consumes a server-side continuation.
The client supplies no replacement steps or arguments. A terminal check must still come last.
The command palette and MCP continue to accept only a single compatible group per proposal.

The [timeline compiler](../src/kakapo/studio/conversation/pipeline.py) intersects bundled
single-step recipe schemas with the executor's bindings, providers and clip kind. A new local
provider of an existing operation can participate without an assistant change. A new operation
needs a public recipe and a compatible binding, or a workspace adapter for its own consent and
output semantics. Worker paths, raw speaker embeddings, plugin commands and credentials are private.
Voice and quality analysis run through the Reviewer. Availability and project rights are checked
again when planning and rendering. Model selection, tools and exports use separate permissions.

## Execution boundary

The [read loop](../src/kakapo/studio/conversation/harness.py) returns an observation to the model after
each permitted lookup. Native callers can group helper lookups. Studio validates every
lookup before starting a batch. Reads always run against the current saved state, so a read
repeated after a job, draft or project changed returns the new value. When an identical call
returns exactly what the model last saw for it, the result comes back compactly as
`{"status":"ok","code":"unchanged","unchanged":true}` with its `query`. Such a repeat makes no
progress: it counts toward the turn's failed-call allowance, and a second unchanged repeat of the
same call ends the turn's tool use. A turn allows up to 64 reads, repeats included. At 96,000
characters of accumulated observations the next lookup stops, so the provider can finish using the
evidence it has. Reads past either limit come back as `interrupted` with code `read_limit` and
close the lookup tools. The model gets one final turn to answer or propose a change using the
available evidence. Approval is still required. The client shows **Checked locally** from the actual
reads, each source once.

A single read-only `plan` step also returns its result to the model. It can answer a follow-up
question, ask for another observation, or propose an edit. If it replies in words, the original Studio
report remains visible underneath. Requesting the same report again runs it again and reports
`unchanged` if nothing changed. Manual action forms and MCP previews use their usual direct path.

An operation that takes one list of independent records can declare a `Collection` with the reference
field, list argument and shared position key. After the model chooses that operation, Studio supplies
consecutive pages and offers only that operation and an explicit `skip_page`. The model decides which
records warrant action. A text reply, an out-of-page position, overflow or a stale selection stops the
proposal before rendering. Studio validates the whole list and shows one preview for approval.
Other operations retain their own ordering and transaction rules.

The script source supplies up to 64 pages of 16 rows, each with an 18,000-character evidence budget.
The combined effects proposal can hold 1,024 entries. When the model has inspected additional
rows, Studio verifies them against the same snapshot, accepts references to those rows and requests
only unread rows. An unseen position still fails validation. Opening excerpts, partial inventories
and timeline summaries are evidence for planning. They do not guarantee full coverage. Native local
function calls allow 4,096 tokens for direct answers and 8,192 for reasoning. Automatic budgets allow
one larger retry at the same effort. Explicit response limits are respected even on truncation.
A timeout never selects another editor operation.

On native runtimes with a tokenizer state reader, Studio checks every 128 decoding
steps for an exact cycle inside a still-open reasoning block. It must repeat at
least eight times and cover at least 1,024 steps. Studio discards the entire
unfinished response and reports the stall as an `invalid` result within the turn's limits.
Repeated answer text, script lines, lyrics and function arguments are allowed.
No generated reasoning is included in feedback.

The shared interface accepts 64 steps per request and 65,536 message characters.
These are transport limits. A particular model can have a smaller context window.
Read, retry and cancellation budgets are independent of the number of requested edits.

Studio does not interpret the user's words. The model reads the request and states its
reading in typed arguments; Studio checks those arguments against saved state: the scope
root, locks, recorded voice rights, licence policy, bounds and the current selection. The
approval card lists the targets and values, so the user checks the model's reading before
anything is applied.

The request's words reach only the model, the turn log and the conversation history. The
keyword route that once read them (`POST /api/projects/{id}/assistant`) is deleted.
[test_request_text_ratchet.py](../tests/test_request_text_ratchet.py) lists each remaining
read with its reason and fails on any new one, and the deleted keyword modules may not return. [test_wording_invariance.py](../tests/test_wording_invariance.py) sends every
operation offered in a timeline, chapter and voice library context as one scripted call under
five messages (a paraphrase, Chinese, a message naming nothing, a near-empty one and one naming
other items to leave alone) and requires the same card, observation and effect each time.
Where a check once matched words, it is now a typed argument or a structural check: the sound
tool takes `start_s` and `dur_s` and stays inside the selected clip, the voice tools take an
exact voice name, a test line and a commercial flag, and the score card names each backing
track that `mute_existing` would mute.

Each saved chat keeps an append-only event log in `studio/assistant/history.sqlite3`: the reads
and refused calls the model saw in each turn, and the start and finish of every approved action.
The log follows the chat retention setting and is deleted with its chat; private chats and
approval tokens are never logged. The outcome of an approved action reaches the next turn's
history as `applied`, `failed`, `refused` or `unknown`, from its receipt (see
[Scope root and receipts](#scope-root-and-receipts)). An action with a start and no finish, because
Studio stopped, is reconciled once when the chat is reopened.

After every turn the log also stores the history entries the next turn's model will see
(`turn/history`), and stores them again when an outcome changes. A reopened chat rebuilds the
model's history from the latest of these entries, so it matches what the model saw before the
restart. Restored entries are history only: a pending preview becomes `expired`, and no approval,
callback or selection comes back. A private turn leaves a `turn/boundary` with no content, and a
restore never crosses it. Chats older than the log fall back to their saved text.

History is compacted, not cut. Before a turn's first decision, if the exchanges exceed the
Conversation memory setting, or the serialized history exceeds a quarter of the model's context
window (`max_position_embeddings` from the chat model's `config.json`, else 8,192 tokens, counted
as three characters per token), the model summarizes the oldest exchanges into one entry. It sees
only the history text fields (`memory.SUMMARY_FIELDS`), never approval state. The summary leads the
history and reaches native function models as `earlier_conversation_summary` in the Studio context;
it is logged as `compaction/summary` with the number of exchanges it covers. About half of the
setting stays verbatim, so summaries are several turns apart. A failed summary falls back to
trimming the oldest exchanges.

Every call ends in one result that returns to the model in the same turn. A result has a
`status`, a `code`, a host-written `reason` and public facts:

| Status | Meaning |
| --- | --- |
| `ok` | A read ran. Its data follows. |
| `invalid` | The call did not fit the schema. `issues` or `problems` name the fields. Nothing ran. |
| `refused` | An editor check said no, such as an unresolved track, no change, a lock or a cue outside the chapter. Nothing ran. |
| `failed` | A read or tool stopped with an error. Worker output stays private. A failed step names itself in `failed` and the steps before it in `completed`. |
| `interrupted` | The call did not finish in time or never started. Nothing changed. |
| `unknown` | An approved action changed saved records but did not finish, or Studio stopped before it recorded the result. `changed` names the records. Read the saved state before repeating it. |

After a refusal the model keeps its full tool menu. It can read more, propose a
different call or another operation, or ask the user. Studio does not narrow the
retry to one operation or one field. Every replacement is validated and checked
from scratch: scope, exclusions, locks and the saved selection still apply, and
any preview needs fresh approval. The card of a replacement warns the user to
check its scope and changes. Studio never picks a replacement, shortens a plan
or asks a second model for an alternative: the result goes back to the model,
which decides the next step.

A turn allows six failed or unchanged repeated calls and 48 model decisions.
Repeating an identical failed call ends the turn's tool use. A limit is itself a
result: the next frame carries a `refused` result with code `turn_limit` under
`evidence`, the full transcript of calls and results, and no tools, and the model
answers in words. Read limits have their own bounds.

A render that fails after approval reports Studio's sentence to the user. A
failed step is named, and nothing is applied. The model does not propose an
alternative on its own; the user can ask again.

Three helpers let the model manage its own work within a turn. None of them approves,
applies or undoes anything:

- `job_status` lists the approved jobs this conversation started, as `job1`, `job2`…, with a
  title, `state` (running, finished, failed or cancelled), `can_cancel` and any progress.
  A job belongs to the chain of turns that proposed it, or to the same saved chat; a new chat
  on the same selection sees none. Job keys, tokens, paths and worker output are never included.
  Once an approved action starts, its proposal's turn records it as running and drops the spent
  approval, so a follow-up from that card continues the conversation while the job runs.
- `job_cancel` asks one running, cancellable job from that list to stop. Applies cannot be
  cancelled; a job from another conversation is refused as `unknown_job`.
- `todo` replaces the conversation's stage list: up to 12 items, each a `title` of at most
  120 characters and a `status` of pending, in_progress or done. The list is shown in the
  panel, logged, and given to the model as `stages` in every later turn.

To ask the user, a model calls `ask_user` with one `question` and up to six short
`options`. The panel shows the options as buttons and sends the chosen one as the next
message. Nothing runs until the user answers.

Native function models see their own calls replayed with the arguments they sent,
followed by each result, in the order they happened. Refused, deferred and repeated
calls are replayed too. Settings use their native names, such as `settings.steps`.
Single-frame models receive the same records under `rejected` in the decision frame.

Every result, observation and history entry passes one public boundary in
[results.py](../src/kakapo/studio/conversation/results.py) before a model sees it:

- `from_exception` maps an exception to a result by class. Only sentences a tool opted
  into keep their words: `ProjectError.refused`, a `Preflight` issue, a 4xx
  `HTTPException` detail and an editor clarification. A plain `ValueError`, `OSError`,
  worker failure, server error or unknown exception gets the fixed sentence for its
  class. Use `ProjectError.refused` for a reason the model should read.
- `redact` scrubs those sentences of absolute and home-relative paths (with spaces),
  URLs including `file://`, secret-like values and worker tracebacks. Rows that are
  only private material are dropped from read evidence.
- `visible` applies `redact` to every string in a decision frame except the user's own
  words and the model's own calls and read arguments, which are echoed unchanged.
  A handler that forgets the first two steps still cannot show the model a private path.

The same functions scrub the user-facing card text of a refused call, so saved chats
and later history carry the scrubbed sentence.

Manual and external proposals never invoke model recovery. A stale selection still
ends the turn and requires a new request. A later stage that fails its initial checks can return progress
and the failure to the assistant. Completed stages retain their undo controls.
A replacement needs fresh approval. Multi-page collections retain their original
coverage rules.

A tool field can be a list of flat records with a closed set of primitive fields, for example
the `cues` operation's list of `line`, `quote`, `sound` and optional `dur_s`. Studio trusts a quoted phrase over
a line number when the two disagree. Nested lists and open records never reach a model.

The editable time for an effect starts at its quoted words and ends at the last
continuous editable recording in the selection. An omitted duration fits a short
accent inside that window. A longer source file is trimmed for playback, leaving
the source intact. The preview lists starts and lengths. When a local effects
model is unavailable the assistant still shows the proposed cue list with
a link to Models. No audio is generated and no timeline changes are saved.
Retrying after setup checks the current selection again. The audition
reflects the actual rendered audio.

When proposed durations exceed the available time, Studio refuses the list and
reports every affected item together in `limits`, with its original index, resolved
line and maximum seconds. The model can send a corrected list, a shorter one or a question. Studio checks the new list and
the current selection again before offering a render.

Tools report fixed user-facing reasons and public facts with `ProjectError.refused`
or a `Preflight` issue. Ordinary exceptions supply no diagnostic text to the model.
Pending approvals, setup cards and actions already in progress stay under user control.

A proposal suspends execution. Approving a timeline render runs the validated steps on a private project
copy. Applying the audition is a separate action. The model never sees approval tokens, callbacks,
raw project objects or audio files.

For a timeline A/B that changes only mix controls, Studio checks the actual excerpt first.
It compares the two rendered clips and measures peaks before limiting, excluding the padding
around the audition. An identical sample gets a note on the card. A new or higher peak over
the mix ceiling can justify an alternative. Its measured peak must improve without
reversing any adjustment or changing targets. Otherwise the original preview stands.
A clean sample makes no claim about the entire mix. Edits that also change content, timing
or routing retain their normal checks.

Specialist reports, user-requested reviews and failure recovery still run. The optional assessment
that proposes a different draft needs a possible revision. It can refine an existing absolute
or relative gain or pan, write a different creative prompt, suggest a supported mix on a generated
result or propose an available remedy. Other targets and numeric controls remain fixed.

For a plan with actionable observations the host sends a new frame with `phase: "review"`, `attempted`,
`observations` and a restricted operation menu. This can include measured checks, missing evidence,
dialogue balance, audition signal levels or a render failure. The planner receives measurements only.
A reply leaves the current preview intact. A replacement plan must stay in scope. A failed chain may
propose a shorter prefix. A flagged explicitly selected book line may lead to a proposed repair.
The host suppresses repeated plans and allows up to two revisions. A failed assessment preserves a
usable audition. No model response can approve a repair, publish an export or select a take.

Ask a question about a listening sample and return to it with **Back to preview**. The server checks the
selection, invalidates the original approval and issues a fresh one for the same audition. A new plan supersedes
that audition. The editor rechecks the saved state on application. For unsupported requests the writer can use
the editor's explanation but cannot run another tool.

When a sound preview has a dialogue comparison, `draft.mix_check` describes the measured
speech-band balance and the scope of the measurement. Keep it separate from a clip's gain setting.
For chapter mixes, `chapter`, `start_s` and `end_s` delimit the measured sample. Changing the player's
position never expands this evidence. When present, `draft.preview_items` gives the kind
and count of available items. A single edited clip may have several cue points. A pace menu lists
recorded lines eligible for comparison. The model gets no approval tokens or playback links.
A measurement can flag possible masking. Intelligibility still requires listening. For a written suggestion
the assistant can use one text-only call to isolate the sound from the scene description or adapt its
language for an available renderer. The editor validates the result before offering a render.

### Running model-written code

A model whose profile declares code ability gets `run_code`: a short Python program that runs in the OS
sandbox with the conversation's read tools as a library. It is for work that needs many reads in one step
(for each of 40 lines, look something up) or audio processing no tool offers. Declare the ability in the
model folder's verified `.kakapo-director.json` as the task `"code/1": true`, or as `code_ability = True`
on a provider object; it is off otherwise, and it is never offered where the platform has no sandbox.

Inside the program, `import studio` gives one function per read tool and read-only inspection of the turn,
taking the tool's arguments by name. Every call comes back to Studio and runs through `Dialogue.observe`, so
the same guards, user hooks, scope, locks and validation apply, and a refusal raises `studio.ToolRefused`
with its `code` and `reason`. Proposals, apply, export, delete, `ask_user`, `todo`, job control and `run_code`
itself are not there: a program cannot change a project, approve anything or start another program.
`studio.audio(handle)` takes `clip:c1`, a `clip:` or `asset:` handle from `list`/`read` (its revision is
checked like any handle's, against the pending draft's view unless it passes `view: "saved"`), or a `draft:` handle from an earlier program. It writes that audio as a float WAV
into an input folder the program can read but never write, and returns its relative file name (`../in/…`),
length and rate; clips on hidden tracks are refused. WAV files the program writes to `out/` become draft
audio after checks (mono or stereo WAV, 8–192 kHz, 0.01–600 s, finite samples, at most 8 files of 256 MB):
each is stored as an artifact with `op = "run_code"`, the input takes as `inputs`, and a licence no freer
than theirs, and returned as `draft:<key>@<rev>`, a kind of its own (an `asset:` handle is a clip's take).
`place` with a `draft:` handle and an anchored `track` adds that audio as a new clip on the timeline draft.
Nothing reaches a timeline until the model proposes it and the user approves.

The host never follows a path the program controls. Each run gets `p-…/work` (the program's only writable
folder, its working folder, `HOME` and `TMPDIR`), `p-…/in` (inputs, written by the host with
`O_EXCL|O_NOFOLLOW`; read-only in the sandbox) and `p-…/host` (outside the sandbox's view). After the
program stops, `out/` is opened with `O_NOFOLLOW` and each file through that folder's descriptor, again with
`O_NOFOLLOW`; only a regular file with one link is copied into `p-…/host`, and every check reads that copy.
A fault in a tool call or a read is a refusal the program sees (`failed`, with a fixed reason), never a
protocol stop; a fault on the host side ends the call as `failed` `worker_error`. A line that is not the
protocol, or arguments nested deeper than 32 levels, ends the program at once; a result nested deeper is
replaced by a note.

The result is one `ToolResult`: `ok` with `value` (the program's `result` variable, as JSON, capped), captured
`stdout`/`stderr` (8,000 characters each), `calls`, `seconds`, `assets` and `rejected_files`; `failed` with
`program_error` and the exception type and a traceback of the program's own lines; `failed` with
`time_limit`, `cpu_limit`, `memory_limit`, `disk_limit`, `calls_limit` or `output_limit`; or `refused` with
`sandbox_unavailable`. Absolute host paths in every string of the result, however nested and keys included,
are replaced by `<path>` and the run's folders by `.`.
Each run is logged as a `code/run` event with the program text (first 4,000 characters), status, call count
and asset handles. The working folder, `studio/drafts/run_code/p-…` in the workspace, is deleted afterwards.

**Confinement.** [`sandbox.py`](../src/kakapo/runtime/sandbox.py) starts the worker under Seatbelt on
macOS with a deny-by-default profile, or bubblewrap on Linux; other platforms are refused, never run
unconfined. On macOS the program may:

- execute only the interpreter it was started with; `fork`, `subprocess`, `os.system` and `exec` of anything
  else are denied;
- read the interpreter's prefixes (the virtual environment and its base Python), the system libraries under
  `/usr/lib` and `/System`, a few device and time-zone files, the root directory entry `/`, and its working
  folder; it can read file metadata (existence, size, times) anywhere, but no other file's contents and no
  directory listing outside those paths;
- write only in its working folder and `/dev/null`, including through symbolic links it creates;
- use no network at all: no TCP or UDP, no DNS, no Unix sockets, not even Studio on localhost.

Its environment is rebuilt from scratch: `HOME` and `TMPDIR` in the working folder, the locale, and thread
counts; no keys or tokens from Studio's environment. Limits: 60 s wall time and 2 GB of memory, enforced by
the host, which kills the process group (on macOS, which does not enforce `RLIMIT_AS`, memory is the
process's physical footprint polled every 50 ms); 1 GB of files in the working folder, measured by the host
every half second without following links; 45 s of CPU time, 512 MB per file, 256 open files and no
core dumps, set by the worker on itself, soft and hard, before the program starts; 64 tool calls; 4 MB per
protocol line. The interpreter is Studio's own unless `KAKAPO_CODE_PYTHON` names another with numpy,
scipy and soundfile; a bare name is looked up on `PATH`, and anything that does not resolve to an absolute,
executable file is refused rather than widening the sandbox's read roots. On Linux the bubblewrap command is
written but has not been tested on a Linux machine: the worker also sets `RLIMIT_NPROC` (64; on kernels
before 5.14 it counts the user's processes system-wide, so it stops new processes and threads, not running
ones), and the host's memory check sums the whole process tree under bubblewrap, since the program runs in
bubblewrap's child. Inside it `/usr` is mounted read-only, so other programs there can run, though with no
network and no writable path but the working folder.

### Guards

[`guards.py`](../src/kakapo/studio/conversation/guards.py) is the one seam where added checks
run. Studio's own checks stay inside each tool. A guard registers at a fixed point:

| Point | Where | Can refuse |
| --- | --- | --- |
| `prompt` | before the model sees the user's message | yes |
| `session_start` | a new chat begins | no |
| `before_call` | before a read (`Dialogue.observe`) or a proposal (`Conversation._guarded`) is prepared | yes |
| `after_call` | after it was prepared | no |
| `before_action` | before an approved action runs (`Turns.start`) | yes |
| `after_action` | after it finished | no |
| `stop` | the end of a turn | no |

A guard gets a copy of the event and returns a `Verdict` with a refusal reason, notes for the model,
or neither. Guards only tighten: nothing a guard returns approves, widens the scope or changes the
arguments, and a guard that raises refuses at a blocking point. In a turn a refusal is a `refused`
result with code `blocked_by_hook`, returned to the model through the usual loop. Before an approved
action it fails the job with 409 and the outcome is recorded as `refused`, so the next turn knows.
Notes go into the frame as `hook_context`, or onto the read's observation for `after_call`.
User hooks (see [Hooks](ASSISTANT.md#hooks)) are the first guard registered at every point.

### Resource budgets

[`budgets.py`](../src/kakapo/budgets.py) keeps a ledger per conversation (keyed by the conversation's
chain, so a new chat starts at zero) and charges it where work actually happens. Nothing is charged or
refused outside an assistant scope: the editor, Actions forms and the command line are unaffected.

| Budget | Charged at | Default |
| --- | --- | --- |
| `render_s` | `Pool.run`, wall time from the worker taking the run | 60 min |
| `audio_s` | `ArtifactStore.put` of a generated file (`origin="made"`), its measured duration | 60 min |
| `decisions` | each model decision in the harness (`_Decide`) | 480 |
| `code_s` | `run_code`, the program's wall time | 10 min |
| `storage_bytes` | `ArtifactStore.put`, the stored size | 25% of free disk, 1–20 GB |
| `memory_gb` (hard) | `Pool.run`, the model's need (`need_gb`: manifest `memory_gb` or observed peak) | `memory.budget_gb()` |
| `min_free_bytes` (hard) | `ArtifactStore.put`, free disk after the write | 5% of the disk, 1–5 GB |

`Conversation.ask` runs each turn in `budgets.using(ledger)`; `Turns.start` runs an approved action in
`budgets.using(ledger, approved=True)`. A queued executor job carries the scope into the executor's thread
(`budgets.resume`). Soft budgets refuse unapproved work before it starts: the caller gets a `refused`
result with code `budget_exceeded`, a host sentence naming the budget, and facts `budget`, `used`, `limit`,
`hard` (and `need` for a size). An unapproved worker run also stops when its render time runs out, through
`Pool.cancel`, and is reported the same way (`stopped: true` in the event). When the decision budget is used
up the turn ends with the model answering in words. Work the user approved is charged and reported but never
refused by a soft budget; the hard limits (`memory_gb`, `min_free_bytes`) refuse everyone the assistant starts.

The frame carries `budget` as `{name: [used, limit]}` for the soft budgets, so the model can choose cheaper
work or ask the user before a refusal. A reply carries `usage` (what this conversation used, with limits),
shown as one line under the stage list. Settings › AI › Assistant limits overrides the soft budgets and can
lower the memory ceiling, never raise it past the machine; they are stored in
`studio/assistant_limits.json` and served by `GET/POST /api/assistant/limits`. The model has no tool that
changes them. Charges and refusals are logged as `budget/charge` and `budget/refused` with numbers only.

**Autonomous draft renders.** Work that starts without a click asks first:

```python
from kakapo import budgets

if budgets.allow("render_s", expected_seconds):   # in the turn's scope
    ...render the draft...
budgets.allow("render_s", expected_seconds, ledger_=budgets.ledger(chain, workspace))  # from elsewhere
```

`allow(kind, estimate=0)` is true when the conversation has `estimate` left of that budget (always true in
an approved scope, and outside any scope). The render itself is still charged and stopped by `Pool.run`.

## Evaluate an integration

Follow the [application and model evaluation protocol](design/assistant-evaluation.md).

```sh
.venv/bin/python -m pytest -q tests/test_assistant_plans.py tests/test_conversation_dialogue.py tests/test_conversation_sound_guards.py
.venv/bin/python -m pytest -q tests/test_model_boundary.py tests/test_action_contracts.py tests/test_chapter_track_batch.py tests/test_track_batch_contract.py tests/test_typed_export_contract.py
```

These tests inject decisions to exercise validation and editor behavior. They cannot measure a model's reasoning.
For each candidate, separately try new English and Mandarin writing prompts, indirect passage references,
unavailable actions, negative instructions, incomplete transcripts and mixed-language refinements.
Compare time to first response, warm latency and memory separately from audio rendering.
Check the proposed subject, source and time span, listen to the mix, and verify Apply and Undo on disposable
projects. See [verification notes](VERIFIED.md).
