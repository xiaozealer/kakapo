# Evaluating the assistant at the tool boundary

The application and the model have separate acceptance tests. A useful
diagnosis starts with the actual calls, the menu they saw, and the returned
observations. Do not infer a model failure from an unhelpful card.

## Application tests

Use disposable workspaces, a fixed provider and the real registry. Decide
which calls will be returned before running the test.

* Vary language, phrasing and the presence of redundant arguments. For the
  same authorized target and complete call, compare the resulting draft,
  actual changes and undo. Use a second target as a negative control.
* Vary a fact only a tool can supply. Make the second call require that fact.
  An argument guessed in the same generation cannot stand in for a decision
  after the observation. A malformed batch cannot execute a valid prefix.
* Test a previously unseen registered operation without changing the router.
  Exercise native decisions, function calls and ordinary structured chat.
  Keep multi-edit transactions, separate approvals and explicit review.
* Reject conflicting explicit targets and amounts, excluded or locked
  material, stale state, private fields and attempts to grant permission.
  A model response never counts as a user approval.

The model chooses intent and fills arguments. The host validates the contract,
binds identifiers, enforces scope and renders a reviewable proposal. Keep
text-only compatibility behavior separate from typed calls. A concrete
conflict with the user's constraints can stop an edit. Failure of a phrase
matcher to recognize a synonym is insufficient evidence of a conflict.

## Model tests

Before development, pin the weights, tokenizer, template, decoding settings
and installed application. Prepare a disjoint, bilingual test set and scoring
criteria without looking at predictions. Record case and fixture hashes.
Freeze the candidate revision before unblinding either run. Use the same
local provider, inputs, time limits and initial editor state on each build.

Report end-to-end outcomes and individual failure stages. Distinguish a tool
missing from the menu, invalid or missing model calls, rejected valid calls,
incorrect tool results, incomplete answers and runtime failures. Compare
latency and memory on the same host. Keep reruns, broken fixtures and timeouts
visible. Redact private audio, transcripts, paths and credentials from reports.

Never add wording, special actions or defaults to rescue a missed test case.
Reproduce a suspected host failure with predetermined calls and fresh inputs.
If a result informs development, retire it from the unseen set. Treat replay
coverage as evidence about the host only. Model checkpoints and training are
independent decisions.
