"""The loop length for a background bed and the shape check on a sound description a model wrote."""
from __future__ import annotations

import re

from .language_request import QUOTES

# A short continuous bed can be extended locally without asking the
# sound generator for an entire passage. One-shot effects are never looped.
TEXTURE_SECONDS = 30.


def nonverbal(value):
    """The form of a sound description a model wrote for a sound generator.

    Studio checks only its shape: bounded length, no control characters, paths or markup, and no quoted
    text (a quotation is dialogue). What the words describe is the model's choice, never screened here.
    """
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 350 or re.search(r"[\x00-\x1f/\\{}<>]", value):
        return False
    return bool(value.strip(" ,.;。") and not re.search(QUOTES, value))
