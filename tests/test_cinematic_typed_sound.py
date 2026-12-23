"""Where a sound is heard, how its source moves and its manner are typed choices the model reads, never words Studio matches."""
import numpy as np

from kakapo.cinematic import acoustics, foley
from kakapo.cinematic.plan import Line, Sound, Spot

TEXT = "She heard keys and then footsteps."


def _line(**sound):
    action = sound.pop("action")
    return Line("1", "N", TEXT, 0, 3, inferred_sound=Sound(action, (10, 14), False, **sound))


def _render(action, **sound):
    return foley.effect(Spot(action, 0., "1", "inferred"), _line(action=action, **sound), seed=7)[0]


def test_the_model_reading_carries_side_motion_and_a_declared_variant():
    row = Line("1", "N", TEXT, 0, 3)
    guess = dict(sound="keys", air="normal", quote="keys", count=1, side="left", motion="receding", variant="pocket")
    assert acoustics.candidate(row, guess) == Sound("keys", (10, 14), False, 1, "left", "receding", "pocket")
    # A variant another synthesizer offers, or an unknown side, falls back to the defaults.
    odd = dict(guess, side="behind", motion="spinning", variant="long mouth")
    assert acoustics.candidate(row, odd) == Sound("keys", (10, 14), False, 1, "center", "still", "")
    assert "pocket = keys jingling" in acoustics.PROMPT and "{variants}" not in acoustics.PROMPT


def test_a_side_moves_the_sound_and_center_leaves_it_as_rendered():
    def balance(x):
        return float(np.sqrt(np.mean(x[:, 0] ** 2)) / np.sqrt(np.mean(x[:, 1] ** 2)))

    center, left, right = (_render("bell", side=side) for side in ("center", "left", "right"))
    assert balance(left) > balance(center) * 1.5 > balance(right) * 2


def test_receding_steps_fade_and_variants_choose_the_synthesizer():
    def first_and_last(x):
        return np.abs(x[: len(x) // 4]).max(), np.abs(x[len(x) // 2:]).max()

    near, far = first_and_last(_render("footsteps", motion="approaching"))
    assert far > near
    near, far = first_and_last(_render("footsteps", motion="receding"))
    assert near > far
    assert len(_render("whistle", variant="mouth")) < len(_render("whistle", variant="long mouth")) < len(_render("whistle"))
    assert not np.array_equal(_render("keys", variant="pocket"), _render("keys"))
