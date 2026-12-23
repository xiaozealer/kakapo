"""Several Drama 3 lines at once: their frames share the decode steps (MLX on the Apple GPU).

mlx-audio's Drama 3 (`mlx_audio.tts.models.fish_drama3`) makes one line at a time, and a decode step costs nearly the
same for one row as for several: on an M3 Max a step took 17.5 ms for one line, 23.5 ms for 4 and 32.5 ms for 8
(2026-12-02, docs/VERIFIED.md). Here each line's prompt is read on its own, exactly as mlx-audio reads it, and then the
lines' caches are joined and their frames made together:
- the backbone's linear-attention layers keep a state of fixed size, so the rows' states are stacked;
- its full-attention layers and the audio tower's layers keep a cache that grows with the prompt: the rows are padded on
  the left (mlx-audio's BatchKVCache), and every row keeps its own positions (RoPE offsets) and masks out its padding;
- a line that has ended leaves the batch, and the others go on without it.
The tower's attention takes no mask in mlx-audio (one line never has padding), so `enable` gives it one for joined caches.

Sampling is the makers' (and mlx-audio's), drawn for all rows from one seed: a line's take depends on the lines made
with it, as another seed would give another take. A line that Drama 3 splits into chunks (about 300 bytes and more) is
made chunk by chunk, each chunk in a batch with the same chunk of the other lines.
"""
import sys
import zlib

import mlx.core as mx
import numpy as np


def _module(model):
    return sys.modules[type(model).__module__]


def enable(model):
    """Let the audio tower attend over joined caches. Changes nothing for a line made alone (its cache is not joined)."""
    from mlx_audio.lm.models.cache import BatchKVCache

    tower_module = sys.modules[type(model.tower).__module__]
    base = tower_module.TowerAttention
    if getattr(base, "_joined", False):
        return

    class TowerAttention(base):
        _joined = True

        def __call__(self, x, cache):
            if not isinstance(cache, BatchKVCache):
                return super().__call__(x, cache)
            B, T, _ = x.shape
            splits = [self.q_width, 2 * self.q_width, 2 * self.q_width + self.kv_width]
            q, gate, k, v = mx.split(self.wqkv(x), splits, axis=-1)
            q = self.q_norm(q.reshape(B, T, self.n_head, self.head_dim))
            k = self.k_norm(k.reshape(B, T, self.n_kv, self.head_dim))
            v = v.reshape(B, T, self.n_kv, self.head_dim).transpose(0, 2, 1, 3)
            q = self._rope(q.transpose(0, 2, 1, 3), cache.offset)
            k = self._rope(k.transpose(0, 2, 1, 3), cache.offset)
            mask = cache.make_mask(T)  # each row's own padding (and causal within T)
            k, v = cache.update_and_fetch(k, v)
            out = mx.fast.scaled_dot_product_attention(q, k, v, scale=self.head_dim**-0.5, mask=mask)
            out = out.transpose(0, 2, 1, 3).reshape(B, T, self.q_width)
            return self.wo(out * mx.sigmoid(gate))

    for layer in model.tower.shared_layers + model.tower.residual_layers:
        layer.transformer_layer.attention.__class__ = TowerAttention


def _join(rows):
    """Caches of several one-row prompts (lists of KVCache / ArraysCache, layer by layer) -> one batched list."""
    from mlx_audio.lm.models.cache import ArraysCache, BatchKVCache, KVCache

    joined = []
    for layer in zip(*rows):
        if isinstance(layer[0], KVCache):
            joined.append(BatchKVCache.merge(layer))
        else:
            c = ArraysCache(len(layer[0].cache))
            c.cache = [None if parts[0] is None else mx.concatenate(parts) for parts in zip(*(x.cache for x in layer))]
            joined.append(c)
    return joined


def _step(model, hidden, frame, history, caches, temperature, top_k, top_p):
    """mlx-audio's Model._step for B rows: history is [B, RAS_WINDOW]."""
    M = _module(model)
    sample = M.sample_top_k_top_p  # looked up on each call: a compiled version may have replaced it
    backbone_cache, tower_cache = caches
    logits = model.semantic_head(hidden[:, 0]).astype(mx.float32)
    first = model._candidate_ids[sample(logits, temperature, top_k, top_p, keep_crossing=True)]
    retry = model._candidate_ids[sample(logits, M.RAS_TEMPERATURE, M.RAS_TOP_K, M.RAS_TOP_P, keep_crossing=True)]
    repeated = (history == first[:, None]).any(axis=-1)
    main = mx.where(repeated & model.tower.is_semantic(first), retry, first)
    c0 = mx.clip(main - model.semantic_begin, 0, model.tower.vocab_size - 1)
    semantic = model.tower.is_semantic(main)[:, None]
    head_top_k = M.CODEBOOK_TOP_K if top_k is None else min(top_k, M.CODEBOOK_TOP_K)

    def sample_head(head_logits):
        return sample(head_logits[:, 0], temperature, head_top_k, top_p)[:, None]

    codes = model.tower.residual_codes(hidden, c0[:, None], semantic, frame, tower_cache, sample_head)
    new_frame = mx.concatenate([main[:, None], *codes], axis=-1)[:, None, :].astype(mx.int32)
    next_hidden = model.backbone.model(None, cache=backbone_cache, input_embeddings=model._embed(new_frame))
    history = mx.concatenate([history[:, 1:], main[:, None]], axis=1)
    return new_frame, next_hidden, history, main


def _filter(caches, keep):
    idx = mx.array(keep)
    for group in caches:
        for c in group:
            c.filter(idx)


def prefill(model, prompts):
    """Read each prompt alone, as mlx-audio reads it, and join the caches. prompts: [(frames, system_rows, voice)].
    Returns (caches, hidden [B, 1, D], last frame [B, 1, 11], history [B, RAS_WINDOW])."""
    M = _module(model)
    rows, hiddens = [], []
    for frames, system_rows, voice in prompts:
        caches = model._start_caches(frames, system_rows, voice)
        hiddens.append(model._prefill(frames, caches, system_rows, frames.shape[0]))
        rows.append(caches)
    caches = (_join([r[0] for r in rows]), _join([r[1] for r in rows]))
    hidden = mx.concatenate(hiddens)
    frame = mx.stack([f[-1:] for f, _, _ in prompts])
    history = mx.stack([f[-M.RAS_WINDOW:, 0] for f, _, _ in prompts])
    return caches, hidden, frame, history


def _frames(model, prompts, max_frames, temperature, top_k, top_p):
    """Codes [num_codebooks] of every generated frame of each prompt, until its EOS: as mlx-audio's Model._frames, for
    several prompts at once."""
    caches, hidden, frame, history = prefill(model, prompts)
    args = (caches, temperature, top_k, top_p)
    out = [[] for _ in prompts]
    held = [None] * len(prompts)
    active = list(range(len(prompts)))  # the prompt of each row
    pending = _step(model, hidden, frame, history, *args)
    mx.async_eval(pending)
    for n in range(max_frames):
        frame, hidden, history, main = pending
        if n + 1 < max_frames:
            pending = _step(model, hidden, frame, history, *args)
            mx.async_eval(pending)
        keep = []
        for j, (p, token) in enumerate(zip(active, main.tolist())):
            if token == model.eos_id:
                held[p] = None  # mlx-audio drops a <|semantic:0|> right before EOS (a click)
                continue
            keep.append(j)
            if held[p] is not None:
                out[p].append(held[p])
                held[p] = None
            codes = frame[j, 0, 1:]
            if token == model.semantic_begin:
                held[p] = codes
            else:
                out[p].append(codes)
        if not keep:
            break
        if len(keep) < len(active) and n + 1 < max_frames:  # ended lines leave the batch (the step queued for them is wasted)
            active = [active[j] for j in keep]
            idx = mx.array(keep)
            pending = tuple(x[idx] for x in pending)
            _filter(caches, keep)
    for p, h in enumerate(held):
        if h is not None:
            out[p].append(h)
    return out


def generate_lines(model, lines, max_frames=None, temperature=None, top_k=None, top_p=None):
    """Audio (float32 at model.sample_rate) for each of `lines`, in order: [{text, refs: [(audio path, its words)], seed}].

    As mlx-audio's generate(): a long line is split into chunks (split_text), and each chunk sees the line's first and
    previous chunk as history. Here the first chunks of all lines are made together, then the second chunks of the lines
    that have one, and so on; a line's chunks are decoded by the codec one after another, as generate() decodes them."""
    from mlx_audio.tts.models.fish_drama3.chunking import split_text, validate_text

    enable(model)
    M = _module(model)
    max_frames = max_frames or M.DEFAULT_MAX_FRAMES
    sampling = (M.DEFAULT_TEMPERATURE if temperature is None else temperature, M.DEFAULT_TOP_K if top_k is None else top_k,
                M.DEFAULT_TOP_P if top_p is None else top_p)
    chunks, voices = [], []
    for line in lines:
        validate_text(line["text"], "text")
        chunks.append(split_text(line["text"]))
        refs = line["refs"]
        voices.append(model._voice([a for a, _ in refs], [t for _, t in refs]))
    pinned, latest = [None] * len(lines), [None] * len(lines)  # generate()'s history: the first and the previous chunk
    made = [[] for _ in lines]  # the codes of each chunk of each line
    seeds = ",".join(str(int(line.get("seed", 0))) for line in lines)
    mx.random.seed(zlib.crc32(seeds.encode()))  # one seed for the batch, from its lines' seeds
    try:
        for k in range(max(len(c) for c in chunks)):
            rows = [i for i, c in enumerate(chunks) if k < len(c)]
            prompts = []
            for i in rows:
                history = [turn for turn in (pinned[i], latest[i]) if turn is not None]
                frames, system_rows = model.build_frames(voices[i].references, history, chunks[i][k])
                prompts.append((frames, system_rows, voices[i]))
            for i, codes in zip(rows, _frames(model, prompts, max_frames, *sampling)):
                made[i].append(codes)
                if codes:
                    turn = (chunks[i][k], mx.stack(codes, axis=1))
                    if pinned[i] is None:
                        pinned[i] = turn
                    else:
                        latest[i] = turn
            mx.clear_cache()
        audio = []
        for parts in made:
            model.codec.reset_streaming_state()  # the codec is causal: every line starts from silence, its chunks follow on
            pieces = [np.array(model._result(c, 0, 0.0, False, True).audio, dtype=np.float32).reshape(-1) for c in parts if c]
            audio.append(np.concatenate(pieces) if pieces else np.zeros(0, np.float32))
            mx.clear_cache()
    finally:
        mx.clear_cache()
    return audio
