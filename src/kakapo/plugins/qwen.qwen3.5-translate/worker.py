"""translate/1 with Qwen3.5 4B (Alibaba's Qwen team), an instruct model asked for one line at a time.

Each segment is one request (messages): the model's chat template around a system message (from which language into
which, for a dub, the item's context, and up to two lines said after it, to read it by and never to translate), the up
to three lines before it as earlier turns (each line the user's, the translation already made of it the model's), and
the line itself with how long it may be when spoken (from its dur_s, at the speaking rates of SPEECH_RATE). Thinking is
off and decoding greedy (temperature 0), so the same item gives the same translation. The answer is cleaned (clean): a
thinking block, a "Translation:" label, quotation marks around the whole answer and any line after the first (of a
one-line segment) are taken away.

Segments come back one per segment in, with the same ids, in order. A segment with no words comes back empty without
asking the model. from = null: the model is not told the line's language. When from and to name the same language (the
same name in LANGUAGES: "zh" and "zh-Hans" are; "zh" and "zh-TW" are not), the segments come back as they are, flagged
"same_language". A translation that ran into its token budget is flagged "cut_off".

mlx: mlx-lm, from the MLX conversion's folder. cuda: Hugging Face Transformers, the text part of the model (as
AutoModelForCausalLM loads Qwen3.5), bfloat16 on the GPU. Nothing is downloaded at run time: the weights are the folder
the studio passes."""
import os
import re

from _vs_worker import Cancelled, Worker, WorkerError, report_units

# primary BCP-47 tag -> the language's name in the prompt; the manifest's [[op]] languages are these keys
LANGUAGES = {"en": "English", "zh": "Simplified Chinese", "ja": "Japanese", "ko": "Korean", "fr": "French",
             "de": "German", "es": "Spanish", "it": "Italian", "pt": "Portuguese", "ru": "Russian"}
TRADITIONAL = ("hant", "tw", "hk", "mo")  # a zh subtag that asks for Traditional Chinese
# how much of a language is said in a second, roughly, in conversation: (amount, unit); a line's budget is its dur_s times it
SPEECH_RATE = {"zh": (4.5, "characters"), "ja": (7.0, "characters"), "ko": (5.0, "syllables")}
WORDS_PER_S = 2.6  # the other languages
BEFORE, AFTER = 3, 2  # lines of context around the one asked for
QUOTES = {'"': '"', "“": "”", "「": "」", "『": "』", "'": "'", "‘": "’", "«": "»"}
LABEL = re.compile(r"^\s*(translation|translated|译文|翻译|訳)\s*[:：]\s*", re.IGNORECASE)


def language(tag):
    """The prompt's name of a BCP-47 tag's language, or None when it is not one of LANGUAGES."""
    if not isinstance(tag, str) or not tag.strip():
        return None
    parts = tag.strip().lower().replace("_", "-").split("-")
    name = LANGUAGES.get(parts[0])
    if parts[0] == "zh" and any(p in TRADITIONAL for p in parts[1:]):
        return "Traditional Chinese"
    return name


def budget(dur_s, to):
    """(amount, unit) the line may take when spoken in `to`, or None without a usable dur_s."""
    if not isinstance(dur_s, (int, float)) or isinstance(dur_s, bool) or dur_s <= 0:
        return None
    rate, unit = SPEECH_RATE.get(to.split("-")[0].lower(), (WORDS_PER_S, "words"))
    return max(1, round(dur_s * rate)), unit


def messages(text, source, target, to, context=None, dur_s=None, before=(), after=()):
    """The chat of one segment. The system message says into which language (and from which, when it is known), the
    item's context, and the lines said right after this one, to read it by and never to translate; each line before it
    is an earlier turn, the line as the user's message and its translation as the model's answer, so the model sees one
    line per message (lines of context in the same message as the line asked for were translated with it); the line
    itself is the last message, with the length it may take when spoken. `source` is None when the line's language is
    not known; `before` is [(line, its translation)], `after` [line]."""
    frm = f" from {source}" if source else ""
    system = (f"You translate the lines of a recording{frm} into {target} for a dub: each translation is spoken in "
              "place of its line, in the same voice, in the same time. Each message is one line: answer with its "
              "translation alone, written as it would be said aloud, with no quotation marks, notes or explanations. "
              "Keep its meaning, tone and register, and keep names as they are.")
    if isinstance(context, str) and context.strip():
        system += f" What the recording is about: {context.strip()}"
    if after:
        system += "\nWhat is said right after the next line, to help with its meaning only (never translate it): " + " ".join(after)
    chat = [{"role": "system", "content": system}]
    for line, translation in before:
        chat += [{"role": "user", "content": line}, {"role": "assistant", "content": translation}]
    room = budget(dur_s, to)
    tail = f"\n\n(About {room[0]} {room[1]} at most: it is said in {dur_s:.1f} seconds.)" if room else ""
    chat.append({"role": "user", "content": text + tail})
    return chat


def max_tokens(text):
    """The token budget of one line's translation: room for a long translation, not for a runaway answer."""
    return min(1024, max(48, 4 * len(text)))


def clean(answer, source):
    """The translation in a model's answer: without a thinking block, a label, quotation marks around it all (unless
    the line had them), and, for a line of one line, anything after its first line."""
    t = re.sub(r"<think>.*?</think>", "", answer or "", flags=re.DOTALL)
    t = t.split("</think>")[-1].strip()
    t = LABEL.sub("", t).strip()
    if "\n" not in source.strip():
        t = next((x.strip() for x in t.splitlines() if x.strip()), "")
    s = source.strip()
    if len(t) >= 2 and QUOTES.get(t[0]) == t[-1] and not (s and QUOTES.get(s[0]) == s[-1]):
        t = t[1:-1].strip()
    return t


def _ids(got):
    """The token ids of apply_chat_template's answer (a list, or a mapping with input_ids in newer Transformers)."""
    if hasattr(got, "keys") and "input_ids" in got:
        got = got["input_ids"]
    return list(got)


class MLXEngine:
    """Qwen3.5 in mlx-lm."""

    name = "mlx"

    def __init__(self, folder):
        from mlx_lm import load

        self.model, self.tokenizer = load(folder)

    def chat(self, chat, limit, check):
        from mlx_lm import stream_generate

        ids = _ids(self.tokenizer.apply_chat_template(chat, add_generation_prompt=True, enable_thinking=False))
        text, n = "", 0
        for r in stream_generate(self.model, self.tokenizer, ids, max_tokens=limit):  # greedy: no sampler given
            check()
            text += r.text
            n = r.generation_tokens
        return text, len(ids), n

    def close(self):
        import mlx.core as mx

        mx.clear_cache()


class TorchEngine:
    """Qwen3.5's text part in Hugging Face Transformers."""

    name = "torch"

    def __init__(self, folder, device):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(folder)
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        self.model = AutoModelForCausalLM.from_pretrained(folder, dtype=dtype).to(device).eval()

    def chat(self, chat, limit, check):
        import torch
        from transformers import StoppingCriteria

        class EachToken(StoppingCriteria):
            def __call__(self, input_ids, scores, **kw):
                check()
                return False

        asked = self.tokenizer.apply_chat_template(chat, add_generation_prompt=True, enable_thinking=False,
                                                   return_tensors="pt", return_dict=True).to(self.model.device)
        n = asked["input_ids"].shape[1]
        with torch.inference_mode():
            out = self.model.generate(**asked, max_new_tokens=limit, do_sample=False, stopping_criteria=[EachToken()])[0, n:]
        ends = {self.tokenizer.eos_token_id, self.tokenizer.pad_token_id} - {None}
        made = len(out) - (1 if len(out) and int(out[-1]) in ends else 0)
        return self.tokenizer.decode(out, skip_special_tokens=True), n, made

    def close(self):
        pass


class Qwen35Translate(Worker):
    FILES = ("config.json", "tokenizer.json")  # of the weights folder, checked before the model loads

    def build(self, folder):
        """The engine of this variant's backend, loaded from the weights folder."""
        if self.variant == "cuda":
            return TorchEngine(folder, self.torch_device())  # torch_device before torch is imported
        return MLXEngine(folder)

    def load(self, weights, cache, tmp, options, progress):
        os.environ["HF_HUB_OFFLINE"] = "1"  # nothing is downloaded at run time: a missing file is an error
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        folder = self.weights_dir("main")
        for name in self.FILES:
            if not os.path.isfile(os.path.join(folder, name)):
                raise WorkerError("failed", f"The model's files are not all there: {name} is missing. Set the plugin up again.")
        progress(0.1, "loading the model")
        self.engine = self.build(folder)
        progress(1.0, "ready")
        return {"engine": self.engine.name, "folder": os.path.basename(os.path.normpath(folder))}

    def check(self):
        if self.cancelled():
            raise Cancelled()

    def run_item(self, op, item, options, progress):
        to, segments = item.get("to"), item.get("segments")
        if not isinstance(to, str) or not to.strip():
            raise WorkerError("invalid", "The item needs the language to translate into (to).")
        if not isinstance(segments, list) or not segments:
            raise WorkerError("invalid", "The item needs the segments to translate.")
        if any(not isinstance(s, dict) or not s.get("id") or not isinstance(s.get("text", ""), str) for s in segments):
            raise WorkerError("invalid", "Every segment needs an id and a text.")
        target = language(to)
        if target is None:
            raise WorkerError("unsupported", f"This model does not translate into {to}.", {"lang": to})
        frm = item.get("from")
        source = language(frm) if frm else None
        if frm and source is None:
            raise WorkerError("unsupported", f"This model does not translate from {frm}.", {"lang": frm})
        if source == target:
            return {"segments": [{"id": str(s["id"]), "text": s.get("text") or ""} for s in segments], "flags": ["same_language"]}
        before_lines = options.get("context_before", BEFORE)
        after_lines = options.get("context_after", AFTER)
        out, done, flags = [], [], []
        for k, s in enumerate(segments):
            report_units(progress, k, len(segments), "segments", f"translating {k + 1}/{len(segments)}", legacy=k / len(segments))  # raises Cancelled if the studio cancelled
            text = s.get("text") or ""
            if not text.strip():
                out.append({"id": str(s["id"]), "text": ""})
                continue
            after = [str(x.get("text") or "").strip() for x in segments[k + 1:k + 1 + after_lines]]
            chat = messages(text.strip(), source, target, to, item.get("context"), s.get("dur_s"), done[-before_lines:] if before_lines else [],
                            [x for x in after if x])
            limit = max_tokens(text)
            answer, _, made = self.engine.chat(chat, limit, self.check)
            if made >= limit and "cut_off" not in flags:
                flags.append("cut_off")
            got = clean(answer, text)
            out.append({"id": str(s["id"]), "text": got})
            done.append((text.strip(), got))
        progress(1.0, "translated")
        return {"segments": out, "flags": flags}


if __name__ == "__main__":
    Qwen35Translate().serve()
