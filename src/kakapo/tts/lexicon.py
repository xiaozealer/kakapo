"""Names the narrator says differently from how they are written (a voice bank's lexicon: <workspace>/studio/lexicon.json for
the audiobook's bank, lexicon.json in the folder of any other bank; built from the input's own transcripts by
`kakapo lexicon`). A Chinese speech front end reads a Latin-letter name through its English
path; spoken(text) rewrites such names to what was actually heard, right before synthesis. The written text is left as
it is everywhere else (labels, files, the studio page)."""
import json
import os
import re

from kakapo import config

_cache = {}  # path -> (modification time, rules)


def rules(path=None):
    path = path or os.path.join(str(config.workspace()), "studio/lexicon.json")
    m = os.path.getmtime(path) if os.path.exists(path) else None
    if _cache.get(path, (object(), None))[0] != m:
        entries = []
        if m:
            with open(path) as f:
                entries = json.load(f)["entries"]
        _cache[path] = (m, [(re.compile(re.escape(e["written"]), re.I), e["spoken"])
                            for e in sorted(entries, key=lambda e: -len(e["written"]))])  # longest name first
    return _cache[path][1]


def spoken(text, path=None):
    """path: the lexicon file of the voice bank in use (VoiceBank.lexicon_path)."""
    for pat, rep in rules(path):
        text = pat.sub(rep, text)
    return text
