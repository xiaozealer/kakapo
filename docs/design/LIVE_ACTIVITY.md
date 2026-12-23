# Live assistant activity

One model-independent event log per run, so the assistant can show what is happening while it happens:
model loading, decisions, tool calls, approved jobs with measured progress, and the reply as the model
writes it.

## What exists and what changes

| Today | Reused as | Change |
| --- | --- | --- |
| `POST /api/assistant` blocks and returns one card | Still the request, still returns the card | The same `requestId` also names a **run** that a client can follow |
| `cancellation.py`: a `ContextVar` stop signal checked per token | The model of the new module | `activity.py` carries the current run the same way, so deep code reports without plumbing |
| `harness.Loop`, `Dialogue.observe`, `Turns._run`, executor `frac`, worker `progress` notifications | Sources of truth | Wrapped in `activity.step(...)`; executor and worker measurements become `step.progress` |
| `llm_functions.chat` uses `stream_generate` and MLX's text state machine | Genuine token stream | Visible content goes to `activity.message()`; reasoning and tool-call segments never do |
| Session log (`history.sqlite3`, `events` table) | Persistence | One compact summary per turn, never tokens |
| Client timer and 1.2 s job poll | Fallback | Replaced by the run stream when it is available |

## Shape

```
 composer ──POST /api/assistant {requestId}──► Conversation.ask ─┐
     │                                                          │  with activity.running(HUB.start(requestId))
     └──GET /api/assistant/runs/{requestId}/events (SSE)◄──┐     ▼
                         Last-Event-ID / ?after=seq         │   harness ─ step(model) ─ llm runtime ─ message().write()
                                                            │      └── step(tool) ── Dialogue.observe / stage / run_code
                                                     Run log (bounded, ordered)
                                                            ▲
 Apply / Render ──► Turns._run ──── HUB.start(job key, kind="job") ── step(job) ── executor frac, items done/total
```

The run continues whether or not anyone is reading. Reading never executes anything, so reconnecting cannot
repeat a tool call. A reader that falls behind the bounded log receives one `snapshot`, then live events.

## Events

Every event: `{seq, run, at, type, ...}`. `seq` is per run, strictly increasing, and is the SSE `id`.

| type | fields | meaning |
| --- | --- | --- |
| `run.started` | `kind` (turn, job), `session`, `title` | |
| `step.started` | `step`, `kind`, `name`, `label`, `label_zh`, `parent`, `cancelable`, `attempt` | real work began |
| `step.progress` | `step`, `done`, `total`, `failed`, `frac`, `current`, `stage` | measured only; absent when unknown. See *Progress counts* |
| `step.ended` | `step`, `status` (ok, failed, refused, interrupted, unknown), `elapsed`, `detail`, `code` + last progress | `unknown`: it ran, but its result could not be verified |
| `text.delta` | `message`, `text`, `after` (first delta: the step it follows) | genuine model output |
| `text.ended` | `message`, `discarded` | `discarded`: the text was not used (invalid call, retry, stop) |
| `input.queued` / `input.received` / `input.returned` | `input`, `text` | steering: accepted, taken by the agent, or handed back unread. See *Steering delivery* |
| `run.ended` | `status` (completed, cancelled, failed), `elapsed`, `reply`, `error`, `summary` | exactly one, last |
| `snapshot` | `state` | the folded state, for a reader that fell behind |

Step kinds: `model` (a decision or written answer), `load` (model load or waiting for memory), `tool` (a read,
a helper, a staged proposal), `job` (approved render or apply), `subagent`, `code` (`run_code`), `wait`.
Labels come from tool metadata (`Operation.label`/`label_zh`, `agent.Tool.label`), falling back to the tool
name, so a new tool or plugin appears without any extra work. `detail` is a short factual outcome the tool
itself reports (`43 lines`, `3 items`). Retrying is a new step with `attempt` > 1 after a failed one.

Smallest coherent set, compared with AG-UI (Run/Step/TextMessage/ToolCall/Snapshot), Vercel's UI message
stream (`text-delta`, `data-*` parts) and the OpenAI Agents SDK (raw vs run-item events): we keep one step
type for every kind of work instead of tool-call argument streaming, because raw arguments are never shown,
and we add the per-run `seq` none of them define, which is what makes resumption exact.

### Progress counts

`total` is the items expected, `done` the items finished *including failed ones*, `failed` the failed items among
the finished. The display derives `completed = done − failed` and `remaining = total − done`, and shows counts
only when `done` and `total` were measured; a fraction only when `frac` was. A reporter that cannot tell how many
items finished (a step that stopped part way, a cancel) leaves `done` out rather than guess.
`tests/fixtures/live_progress_contract.json` holds the cases; the executor's reporter (backend tests) and the
panel's wording (`liveStatus.test.ts`) are both checked against it, so the two cannot drift apart.

### Steering delivery

A message typed while a turn works carries the sender's own id (`input`, 8–64 of `[A-Za-z0-9_-]`), chosen before
it is sent. `POST /runs/{key}/steer {message, id}` is idempotent on that id: sending it again (a lost answer, a
retry, a reopened panel) never adds it twice and answers what became of it: `queued`, `received` or `returned`,
also after the run ended, while the run is kept. A run that ended, is a job, or already holds 64 messages accepts
no new one (409); an unknown run is 404, and then the sender cannot know, so the message stays *uncertain* until
the user decides. The inbox and its event change under the run's lock, so `input.queued` always precedes
`input.received`, a message is read exactly once, and unread ones return exactly once when the run ends.
`received` and `returned` are final: the reducers ignore a later or repeated event about the same message.
The same words sent twice are two messages with two ids; text is never used to match a message.

### Outcomes

Transport completion and verified success are different things. A run's `status` says how the *run* ended
(completed, cancelled, failed). Whether approved work did what it was asked is the receipt's `outcome`, carried
in the reply and mirrored by its step: `applied`/`rendered` → `ok`, `refused` → `refused`, `failed` → `failed`,
`unknown` (it ran but Studio could not read what it saved) → `unknown`. An unknown outcome stays visibly
uncertain in the row, the summary and the saved history, and anything that would continue on the assumption it
succeeded (a queued follow-up, a goal's next round) waits for the user to check the saved state.

## Lifecycle of a turn

1. The composer creates `requestId`, opens the event stream for it, then POSTs. The stream waits up to 10 s
   for the run to appear.
2. `Conversation.ask` starts the run and binds it to the request's context. `run.started`.
3. Each harness decision is a `model` step; the first model use may open a `load` step. Visible text streams
   through `text.delta`. Native tool calls are parsed after generation, so call JSON is never streamed.
   A schema-constrained answer streams only the declared prose field (`answer`), decoded from the JSON.
4. Each read, helper, preview or code run is a `tool`/`code` step with its result status. Refusals and
   invalid calls end as `refused`/`failed`, and the next attempt is visible as a retry.
5. Between decisions the harness takes steering messages (`input.received`) and gives them to the model.
6. The card is returned by the POST *and* carried in `run.ended`, with the compact `summary`, which is also
   saved with the exchange so history shows "Worked for 42 s · 12 actions" after a restart. The panel adopts the
   card exactly once, from whichever arrives first that it may use: the POST's answer, or, when the POST's
   connection failed, the run's own `run.ended` (followed further, or read again from the run). Recovering a lost
   answer only ever reads the run; it never sends the request again.
7. Stop sets the existing request's cancel event. The run ends `cancelled`; an open step ends `interrupted`;
   a non-cancellable step (`cancelable: false`) is shown as finishing, not stopped. Unread steering returns.

Approved jobs (`/confirm`, `/undo`) are runs keyed by the job key with `kind: "job"`: one `job` step per
executor step, `done/total` from items or `frac` from the worker, and `run.ended` when the receipt settles.

## Routes

| Route | Does |
| --- | --- |
| `GET /api/assistant/runs/{key}/events` | Server-Sent Events from `Last-Event-ID` or `?after=` (default 0). Waits up to 10 s for the run to start; 204 if it never does. Reading runs nothing. |
| `POST /api/assistant/runs/{key}/steer` `{message}` | Steers a running turn: `{input}`. 409 when the key is not a running turn. |
| `GET /api/assistant/runs?session=<id>` | Runs still working for a saved chat: `[{run, kind, title}]`. |

`key` is the turn's `requestId` or the job key from `/confirm` and `/undo`. `POST /api/assistant` returns the
same card as before, plus `activity` (the summary). `GET /jobs/{key}` shows the measured fraction as
`progress` while a render runs.

Where steps come from: a `model` step per harness decision (`decide`, or `write` when the harness asks for words,
with `attempt` after a refused decision); a `tool` step per read or helper call through `Dialogue.observe`
(`code` for `run_code`) and per proposal or helper card prepared for a decision (`Conversation._guarded`); a
`subagent` step per subagent, holding its own decisions and reads; for a job, one `job` step for the approved
action (`render`, `apply`, `undo`; only `render` is cancelable) holding one `job` step per executor step.
A tool step's `detail` is either absent or one of the fixed forms `N item(s)` (the result's one list) or
`N line(s)` (its one multi-line text), so the client can localise it. Executor steps report `total` and
`failed` from the executor's item counts, `done` when the step finished, and `frac`/`stage` only once the step
has started work.

## Streaming versus reported progress

- **Genuinely streamed**: text from local MLX models (native tool calling and schema answers), torch
  schema answers, and OpenAI-compatible loopback servers that support `stream: true`.
- **Reported, not streamed**: model loading, tool and job steps, worker fractions, item counts.
- **Not streamed** (whole text at the end, no delay added): plugin `chat/1` workers and servers that refuse
  streaming. Private reasoning is never sent.

## Bounds and privacy

4,096 events and 256 summarised steps per run; 64 KB of text per message; 64 finished runs kept for 10 minutes;
text is coalesced every 40 ms and progress throttled to 10 events/s per step. Events carry labels, counts,
durations, error *codes* and the model's visible text, never prompts, reasoning, tool arguments, exception
messages or paths. Only the summary is persisted.

## Composer states

Idle → Send. Working → Stop, with the active step's label (model name while loading, tool label, job progress).
Typing continues while working: Enter queues a follow-up (sent when the turn ends); **Send now** steers the
running turn. Queued, received and returned messages are visibly different. Failed or cancelled → retry.

## Delivery

1. `activity.py`, this document, `activity.ts` (contract and reducers, both tested).
2. Backend: SSE route, turn and job runs, instrumentation, steering, persisted summary.
3. Model streaming: MLX/torch/endpoint text streams, load steps, endpoint cancellation.
4. UI: stream client, activity rows, streaming Markdown, composer, progress, history summary.

2–4 depend only on 1 and can merge in any order; without 2, the UI falls back to the current behaviour.
