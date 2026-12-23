"""Bounded dialogue for an editor conversation. Historical text grants no action rights."""
from __future__ import annotations

import json
import unicodedata

from kakapo.project.model import ProjectError

DEFAULT_TURNS = 8
MAX_TURNS = 64


# Compaction keeps the model's history inside a share of its context window. Characters are a
# conservative stand-in for tokens that works for every local tokenizer, including CJK text.
DEFAULT_CONTEXT_TOKENS = 8192
HISTORY_SHARE = .25
CHARS_PER_TOKEN = 3
# Raw entries kept between turns before compaction folds the oldest ones into a summary.
MAX_RAW = 2 * MAX_TURNS
# Only these history fields ever reach the summarizer. No approval state exists in history.
SUMMARY_FIELDS = ("user", "assistant", "stage", "outcome", "result", "evidence", "warning", "tool", "title",
                  "proposed_settings", "summary")


def context_tokens():
    """The selected chat model's declared context window, when its folder states one."""
    from kakapo import config

    try:
        path = config.llm_path()
        if not path:
            return None
        cfg = json.loads((path / "config.json").read_text(encoding="utf-8"))
        cfg = cfg.get("text_config", cfg) if isinstance(cfg, dict) else {}
        tokens = cfg.get("max_position_embeddings")
        return int(tokens) if isinstance(tokens, int) and 1024 <= tokens <= 1 << 22 else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def context_chars(share, unknown):
    """Characters for one use of the context: `share` of the model's declared window; `unknown` when it declares none."""
    tokens = context_tokens()
    return int(tokens * CHARS_PER_TOKEN * share) if tokens else unknown


def size(entries):
    return len(json.dumps(entries, ensure_ascii=False))


def history_budget(context_tokens=None):
    """Characters of serialized history the model may receive."""
    return int((context_tokens or DEFAULT_CONTEXT_TOKENS) * CHARS_PER_TOKEN * HISTORY_SHARE)


def exchanges(entries):
    return [entry for entry in entries if not entry.get("summary")]


def needs_compaction(entries, limit, budget):
    """Fold older exchanges when there are more than the memory setting allows, or the history exceeds the budget."""
    count = len(exchanges(entries))
    if count < 2:
        return False
    return (limit != "full" and count > limit) or size(entries) > budget


def split_for_summary(entries, limit, budget):
    """The oldest entries to summarize (including an earlier summary) and the recent exchanges to keep verbatim.

    Keep about half the memory setting, within half the budget and at least one exchange, so the next summary
    is several turns away.
    """
    keep_max = max(1, len(exchanges(entries)) - 1) if limit == "full" else max(1, limit // 2)
    kept, used = 0, 0
    for entry in reversed(entries):
        if entry.get("summary"):
            break
        cost = size(entry)
        if kept >= 1 and (kept >= keep_max or used + cost > budget // 2):
            break
        kept += 1
        used += cost
    return entries[:-kept], entries[-kept:]


def summary_input(entries):
    """What the summarizer may read: history text fields only."""
    return [{k: entry[k] for k in SUMMARY_FIELDS if k in entry} for entry in entries]


def summary_entry(text, covered):
    return dict(summary=True, user="", assistant=text, stage="summary of earlier conversation", covers=covered)


def recent(entries, limit):
    """Spend the text budget on user requests first, then the most recent replies.

    The envelope scales with the selected turn count. Byte accounting includes
    serialized metadata and works across local tokenizers without loading a model.
    Never truncate a quote into a different instruction.
    """
    # A summary of older history always leads; the limit counts exchanges after it.
    summaries = [entry for entry in entries if entry.get("summary")][-1:]
    entries = exchanges(entries)
    # The session already scopes entries to the conversation. Full keeps
    # every available exchange, including replies omitted by numeric budgets.
    if limit == "full":
        return [*summaries, *entries]

    def size(entry):
        return len(json.dumps(entry, ensure_ascii=False).encode("utf8"))

    budget = 4096 * limit
    kept = []
    for entry in reversed(entries[-limit:]):
        minimal = {k: entry[k] for k in ("user", "stage", "tool", "outcome", "previous_selection", "selection_only") if k in entry}
        cost = size(minimal)
        if cost > budget:
            if not kept:
                return [*summaries, minimal]
            break
        kept.append(minimal)
        budget -= cost
    for i, item in enumerate(kept):
        entry = entries[-i - 1]
        extra = size(entry) - size(item)
        if extra <= budget:
            kept[i] = entry
            budget -= extra
    return [*summaries, *kept[::-1]]


def restored(entries):
    """History from the log after a restart: text only, bound to no live selection or approval."""
    out = []
    for entry in entries:
        entry = dict(entry, previous_selection=True)
        if entry.get("outcome") == "preview":
            # The approval died with the old process. Never let a restored entry receive a result.
            entry.update(outcome="expired", proposal=False, stage="expired preview only")
        out.append(entry)
    return out


def loggable(entries):
    """The history that may be written to the chat log: nothing from before the last private exchange."""
    boundary = next((i + 1 for i in reversed(range(len(entries))) if entries[i].get("selection_only")), 0)
    return list(entries[boundary:])


def moved(entries):
    """Only text since the last file reference or unsaved session can change selection."""
    boundary = next((i + 1 for i in reversed(range(len(entries))) if entries[i].get("selection_only")), 0)
    return [dict(entry, previous_selection=True) for entry in entries[boundary:]]


def with_result(entries, facts, *, pending, undone, reversible):
    """Attach a host result to the draft, even after discussing it and resuming."""
    history = list(entries)
    # A bounded chat may no longer contain the draft. Never assign its
    # result to an intervening question or a previously selected clip.
    for i in reversed(range(len(history))):
        entry = history[i]
        if entry.get("previous_selection"):
            break
        if entry.get("outcome") not in ("preview", "applied"):
            continue
        outcome = "finished"
        if pending:
            outcome = "preview"
        elif undone:
            outcome = "undone"
        elif reversible:
            outcome = "applied"
        history[i] = dict(entry, result=facts, proposal=pending, outcome=outcome,
                          stage="preview only" if pending else "finished")
        break
    return history


STAGES = {"running": "approved action running; job_status reports its state",
          "unknown": "approved action stopped, outcome unknown; read the saved state before repeating it",
          "failed": "approved action failed, nothing changed",
          "refused": "approved action refused, nothing changed",
          "interrupted": "approved action did not run to any effect, nothing changed",
          "declined": "proposal declined by the user, nothing applied"}


def with_outcome(entries, outcome, detail, facts=None, *, stage=None, undo=False):
    """Record what happened to the latest approved proposal, so the next turn's model knows.

    outcome is running, then failed, refused or unknown for an approved action, or declined when
    the user dismissed the proposal. `facts` are the receipt's public facts, such as the records an
    action changed before it stopped. For an Undo the applied entry keeps its outcome and gains
    `undo`, unless the Undo left its effect unknown. Nothing here grants approval.
    """
    history = list(entries)
    # The detail reaches the model and the chat log: one boundary scrubs it, whoever wrote it.
    from .results import redact, visible

    result = dict(visible(dict(facts or {})), detail=redact(str(detail or ""))[:600])
    for i in reversed(range(len(history))):
        entry = history[i]
        if entry.get("previous_selection"):
            break
        if undo:
            if entry.get("outcome") not in ("applied", "finished") or outcome == "running":
                continue
            history[i] = dict(entry, undo=dict(result, outcome=outcome))
            if outcome == "unknown":
                history[i].update(outcome=outcome, stage=stage or "undo of this action stopped after changing saved "
                                  "records, outcome unknown; read the saved state before repeating it", result=result)
            break
        if entry.get("outcome") not in ("preview", "running"):
            continue
        history[i] = dict(entry, outcome=outcome, stage=stage or STAGES.get(outcome, "approved action " + outcome),
                          proposal=False, result=result)
        break
    return history


def _key(text):
    # Comparison only. Never send a normalized or retyped string to a worker.
    value = unicodedata.normalize("NFC", text).casefold()
    return "".join(c for c in value if not c.isspace() and not unicodedata.category(c).startswith("P"))


LYRICS_HELP = ("For vocals, supply the complete lyrics. Compose original lyrics when asked to write a song. "
               "Keep supplied words verbatim, including on follow-ups. Use a text attachment by its ref. "
               "Omit for instrumental music. No reference voice input.")


def check_lyrics(chat, lyrics, *, labels=()):
    """Lyrics are the model's typed argument. The card shows them in full before anything renders."""
    return check_words(chat, [lyrics], labels=labels, compose=True)[0]


def check_words(chat, words, *, labels=(), compose=False):
    """Resolve attachment labels to their text and check lengths. The typed words are the authority."""
    if not words or getattr(chat, "form", False):
        return words
    attached = getattr(chat, "attachments", {})
    result = []
    for word in words:
        item = attached.get(word)
        if item is not None:
            if item.kind != "text" or not 0 < len(item.text.strip()) <= 2000:
                raise ProjectError.refused(chat.t("Choose a text attachment of 1–2,000 characters.",
                                          "请选择 1 至 2,000 字的文本附件。"))
            result.append(item.text.strip())
            continue
        if not word.strip() or len(word) > 2000:
            raise ProjectError.refused(chat.t("Provide 1–2,000 characters of words.", "文字需包含 1 至 2,000 个字符。"))
        result.append(word)
    return result
