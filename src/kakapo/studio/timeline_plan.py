"""A stable revision for a project view and an edit, so a preview binds to the snapshot it was made from."""

import hashlib
import json


def revision(view, edit=None):
    """Bind the preview to its project snapshot and edit across a browser JSON round trip."""
    def canonical(value):
        # JSON.stringify writes 5.0 as 5 and -0 as 0. Keep fractional times exact.
        if isinstance(value, float) and value.is_integer():
            return int(value)
        if isinstance(value, dict):
            return {key: canonical(item) for key, item in value.items()}
        return value

    data = json.dumps([view, canonical(edit)], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()
