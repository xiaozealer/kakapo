"""Small, pure sample expressions for assistant-created audio.

Only numeric operations on fixed-size blocks are representable. Python's parser
supplies precedence and diagnostics. No model text is compiled or evaluated as Python.
"""
import ast

import numpy as np

from kakapo.project.model import ProjectError

_BINARY = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide}
_UNARY = {"sin": np.sin, "cos": np.cos, "exp": np.exp, "abs": np.abs, "tanh": np.tanh}
BLOCK = 16384
ERROR = "Use only finite audio math with t, x, noise, pi, + - * / and sin, cos, exp, abs or tanh."


def parse(source):
    try:
        if not 0 < len(source) <= 400:
            raise ValueError
        root = ast.parse(source.strip(), mode="eval").body
        if sum(1 for _ in ast.walk(root)) > 96:
            raise ValueError
        return _program(root)
    except (SyntaxError, ValueError, OverflowError, RecursionError):
        raise ProjectError(ERROR) from None


def _program(node):
    if isinstance(node, ast.Constant) and type(node.value) in (float, int) and abs(node.value) <= 1e8:
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in ("t", "x", "pi", "noise"):
        return node.id
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return np.negative, _program(node.operand)
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        return _BINARY[type(node.op)], _program(node.left), _program(node.right)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _UNARY
            and len(node.args) == 1 and not node.keywords):
        return _UNARY[node.func.id], _program(node.args[0])
    raise ValueError


def _value(program, frame):
    if isinstance(program, tuple):
        fn, *args = program
        return fn(*(_value(child, frame) for child in args))
    return frame[program] if isinstance(program, str) else program


def process(program, audio, rate, cancel, *, offset=0, generator=None):
    """Transform stereo samples in place. A fixed noise stream makes a revision repeatable."""
    if generator is None:
        generator = np.random.default_rng(0)
    with np.errstate(over="raise", invalid="raise", divide="raise"):
        for start in range(0, len(audio), BLOCK):
            if cancel.is_set():
                raise ProjectError("Preview cancelled.")
            x = audio[start:start + BLOCK]
            frame = dict(pi=np.pi, x=x, t=np.arange(offset + start, offset + start + len(x))[:, None] / rate,
                         noise=generator.uniform(-1, 1, size=(len(x), 1)))
            try:
                x[:] = _value(program, frame)
            except FloatingPointError:
                raise ProjectError(ERROR) from None
            if not np.isfinite(x).all():
                raise ProjectError(ERROR)
