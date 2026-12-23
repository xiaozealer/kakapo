"""BS-RoFormer and Mel-Band RoFormer (audio-separator's uvr_lib_v5/roformer/, lucidrains' designs) in MLX: the network
between the STFT and the inverse STFT. Used by this plugin's mlx variant (roformer_model.load_separator); moved here from
kakapo/mlx_models/roformer.py. The STFT, the band gather and scatter, the complex mask product, the inverse STFT
and audio-separator's chunking and overlap stay in PyTorch, so only the network changes.

Band split (per band: RMSNorm, Linear to dim), then per layer a time transformer (over frames, per band) and a frequency
transformer (over bands, per frame): RMSNorm, attention with interleaved rotary positions on q and k and a sigmoid gate per
head, residual; RMSNorm, Linear, exact GELU, Linear, residual. BS-RoFormer: a final RMSNorm; Mel-Band RoFormer: an RMSNorm
at the end of each transformer instead. Then a per band mask MLP (Linear, tanh, Linear, GLU).
RMSNorm here is L2-normalise x sqrt(dim) x gamma. The rotary angles are built from the model's own frequency table.
BS-RoFormer's bands split the spectrum; Mel-Band RoFormer's 60 mel bands overlap: its input is gathered by `freq_indices`
and each bin's mask is the mean over the bands that hold it (scatter-add / num_bands_per_freq), as the model's own forward.
"""
import mlx.core as mx
import mlx.nn as nn
import numpy as np


def to_np(t):
    return np.asarray(t.detach().float().cpu().numpy())


def _a(t):
    return mx.array(to_np(t))


def _rms(x, p):
    gamma, scale = p
    n = mx.sqrt(mx.sum(x * x, axis=-1, keepdims=True))
    return x / mx.maximum(n, 1e-12) * scale * gamma


def _rmsp(m):
    return (_a(m.gamma), m.scale)


def _lin(m):
    return (_a(m.weight).T, _a(m.bias) if m.bias is not None else None)


def _apply(p, x):
    y = x @ p[0]
    return y + p[1] if p[1] is not None else y


class RoformerMLX:
    def __init__(self, model):
        if getattr(model, "skip_connection", False) or any(len(blk) != 2 for blk in model.layers):
            raise ValueError("unsupported RoFormer variant (skip connection or linear attention)")
        self.dim_inputs = list(model.band_split.dim_inputs)
        self.band = [(_rmsp(net[0]), _lin(net[1])) for net in model.band_split.to_features]
        self.layers = []
        for time_t, freq_t in model.layers:
            self.layers.append([self._transformer(time_t), self._transformer(freq_t)])
        self.final = _rmsp(model.final_norm) if hasattr(model, "final_norm") else None  # Mel-Band: none (each transformer ends with one)
        import os
        # compile each transformer (fused norms, gates and activations; one compile per shape; 1.40 -> 1.19 s per 8 s chunk);
        # KAKAPO_MLX_COMPILE=0 turns it off
        self.compiled = os.environ.get("KAKAPO_MLX_COMPILE", "1") == "1"
        self._fns = {}
        self.masks = []
        for est in model.mask_estimators:
            bands = []
            for seq in est.to_freqs:
                mlp = seq[0]
                lins = [m for m in mlp if isinstance(m, type(mlp[0]))]
                acts = [type(m).__name__ for m in mlp if not hasattr(m, "weight")]
                if any(a != "Tanh" for a in acts):
                    raise ValueError(f"unexpected mask estimator activation {acts}")
                bands.append([_lin(m) for m in lins])
            self.masks.append(bands)

    @staticmethod
    def _transformer(tr):
        kind = type(tr.norm).__name__
        if kind not in ("Identity", "RMSNorm"):
            raise ValueError(f"unexpected transformer output norm {kind}")
        out = []
        for attn, ff in tr.layers:
            rot = attn.rotary_embed
            if rot is not None and (rot.freqs_for != "lang" or rot.interpolate_factor != 1.0 or rot.learned_freq):
                raise ValueError("unexpected rotary embedding")
            out.append({"norm": _rmsp(attn.norm), "qkv": _lin(attn.to_qkv), "gates": _lin(attn.to_gates), "out": _lin(attn.to_out[0]),
                        "h": attn.heads, "scale": attn.scale,
                        "freqs": np.asarray(to_np(rot.freqs), dtype=np.float32) if rot is not None else None,
                        "ff_norm": _rmsp(ff.net[0]), "ff1": _lin(ff.net[1]), "ff2": _lin(ff.net[4])})
        return {"layers": out, "norm": _rmsp(tr.norm) if kind == "RMSNorm" else None}

    _rope_cache = {}

    @classmethod
    def _rope_tables(cls, freqs, n):
        """cos and signed sin [n, rot_dim]. The angles are as rotary-embedding-torch builds them: position x freq, each repeated
        twice (pairs). The sin of the first element of each pair is negated, which is the sign `_rotate` needs."""
        key = (id(freqs), n)
        if key not in cls._rope_cache:
            ang = np.repeat(np.arange(n, dtype=np.float32)[:, None] * freqs[None, :], 2, axis=-1)
            sign = np.tile(np.array([-1.0, 1.0], dtype=np.float32), ang.shape[-1] // 2)
            cls._rope_cache[key] = (mx.array(np.cos(ang)), mx.array(np.sin(ang) * sign))
        return cls._rope_cache[key]

    @staticmethod
    def _rotate(x, cos, sin):
        """apply_rotary_emb: x * cos + rotate_half(x) * sin, with rotate_half on interleaved pairs (x1, x2) -> (-x2, x1).
        Written as x * cos + swap_pairs(x) * signed sin (`sin` from _rope_tables carries the sign): one reversed slice in place
        of two slices, a negation and a stack. The same values bit for bit; 6.7 -> 3.1 ms per transformer, separation about 6% faster
       ."""
        r = cos.shape[-1]
        xr = x[..., :r]
        swapped = xr.reshape(*xr.shape[:-1], r // 2, 2)[..., ::-1].reshape(xr.shape)
        out = xr * cos + swapped * sin
        return out if r == x.shape[-1] else mx.concatenate([out, x[..., r:]], axis=-1)

    @classmethod
    def _run(cls, tr, x):
        """x: [B, n, d] -> [B, n, d]."""
        B, n, d = x.shape
        for L in tr["layers"]:
            y = _rms(x, L["norm"])
            h = L["h"]
            qkv = _apply(L["qkv"], y).reshape(B, n, 3, h, -1).transpose(2, 0, 3, 1, 4)  # (qkv b h n d)
            q, k, v = qkv[0], qkv[1], qkv[2]
            if L["freqs"] is not None:
                cos, sin = cls._rope_tables(L["freqs"], n)
                q, k = cls._rotate(q, cos, sin), cls._rotate(k, cos, sin)
            o = mx.fast.scaled_dot_product_attention(q, k, v, scale=L["scale"])
            gates = mx.sigmoid(_apply(L["gates"], y)).transpose(0, 2, 1)[..., None]  # b h n 1
            o = (o * gates).transpose(0, 2, 1, 3).reshape(B, n, -1)
            x = x + _apply(L["out"], o)
            y = _rms(x, L["ff_norm"])
            x = x + _apply(L["ff2"], nn.gelu(_apply(L["ff1"], y)))
        return _rms(x, tr["norm"]) if tr["norm"] is not None else x

    def _runner(self, i, j, layers):
        if not self.compiled:
            return lambda x: self._run(layers, x)
        if (i, j) not in self._fns:
            self._fns[(i, j)] = mx.compile(lambda x, layers=layers: self._run(layers, x))
        return self._fns[(i, j)]

    def __call__(self, x):
        """x: numpy [b, t, sum(dim_inputs)] (STFT as in the model: (f s) frequencies, real/imag last) -> mask numpy
        [b, n_stems, t, sum(dim_inputs)]."""
        x = mx.array(x)
        b, t, _ = x.shape
        feats, start = [], 0
        for size, (norm, lin) in zip(self.dim_inputs, self.band):
            feats.append(_apply(lin, _rms(x[..., start:start + size], norm)))
            start += size
        x = mx.stack(feats, axis=-2)  # b t f d
        f, d = x.shape[2], x.shape[3]
        for i, (time_t, freq_t) in enumerate(self.layers):
            run_t, run_f = self._runner(i, 0, time_t), self._runner(i, 1, freq_t)
            x = run_t(x.transpose(0, 2, 1, 3).reshape(b * f, t, d)).reshape(b, f, t, d).transpose(0, 2, 1, 3)
            x = run_f(x.reshape(b * t, f, d)).reshape(b, t, f, d)
            mx.eval(x)
        if self.final is not None:
            x = _rms(x, self.final)
        outs = []
        for bands in self.masks:
            parts = []
            for i, lins in enumerate(bands):
                y = x[:, :, i]
                for j, p in enumerate(lins):
                    y = _apply(p, y)
                    if j < len(lins) - 1:
                        y = mx.tanh(y)
                half = y.shape[-1] // 2
                parts.append(y[..., :half] * mx.sigmoid(y[..., half:]))  # GLU
            outs.append(mx.concatenate(parts, axis=-1))
        return np.array(mx.stack(outs, axis=1))


def install(model):
    """Replace a loaded BSRoformer's or MelBandRoformer's forward (inference) with one whose network runs in MLX.
    Returns the MLX network."""
    import torch
    from einops import pack, rearrange, unpack

    net = RoformerMLX(model)
    mel = type(model).__name__ == "MelBandRoformer"

    def forward(raw_audio, target=None, return_loss_breakdown=False):
        if target is not None:
            raise ValueError("the MLX RoFormer is for inference only")
        device = raw_audio.device
        if raw_audio.ndim == 2:
            raw_audio = rearrange(raw_audio, "b t -> b 1 t")
        raw_audio, ps = pack([raw_audio], "* t")
        window = model.stft_window_fn().cpu()
        stft = torch.view_as_real(torch.stft(raw_audio.detach().float().cpu(), **model.stft_kwargs, window=window, return_complex=True))
        stft = unpack(stft, ps, "* f t c")[0]
        stft = rearrange(stft, "b s f t c -> b (f s) t c")
        b = stft.shape[0]
        idx = model.freq_indices.cpu() if mel else None
        x = rearrange(stft[torch.arange(b)[:, None], idx] if mel else stft, "b f t c -> b t (f c)")
        mask = torch.from_numpy(net(x.contiguous().numpy()))
        mask = torch.view_as_complex(rearrange(mask, "b n t (f c) -> b n f t c", c=2).contiguous())
        spec = torch.view_as_complex(rearrange(stft, "b f t c -> b 1 f t c").contiguous())
        if mel:  # each bin's mask: the mean over the overlapping bands that hold it
            n, t = mask.shape[1], spec.shape[-1]
            summed = torch.zeros((b, n, spec.shape[2], t), dtype=mask.dtype).scatter_add_(2, idx[None, None, :, None].expand(b, n, -1, t), mask)
            denom = model.num_bands_per_freq.cpu().repeat_interleave(model.audio_channels)[:, None]
            mask = summed / denom.clamp(min=1e-8)
        spec = rearrange(spec * mask, "b n (f s) t -> (b n s) f t", s=model.audio_channels)
        length = raw_audio.shape[-1] if getattr(model, "match_input_audio_length", False) else None
        audio = torch.istft(spec, **model.stft_kwargs, window=window, return_complex=False, length=length).to(device)
        audio = rearrange(audio, "(b n s) t -> b n s t", s=model.audio_channels, n=model.num_stems)
        if model.num_stems == 1:
            audio = rearrange(audio, "b 1 s t -> b s t")
        mx.clear_cache()
        return audio

    model.forward = forward
    return net
