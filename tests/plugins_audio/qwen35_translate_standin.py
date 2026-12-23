"""The Qwen3.5 Translate plugin's worker with a stand-in for the model.

Only build() is replaced: the stand-in engine answers each chat as a chatty model might, with a thinking block, a label,
quotation marks and a note on a second line around "<to>: <the line>", where <to> is the language the system message
names and <the line> the first line of the last message (the line asked for). So a result says what reached the
model and that the worker cleaned the answer. Everything else is the shipped worker but for the check of the weights
folder's files: the item's checks, the lines of context, the token budget, flags and cancel. Every chat it is given is
kept in CHATS and, with VS_STANDIN_LOG set, appended to that file as one JSON line.
VS_STANDIN_DELAY: seconds per segment. A line containing LONG answers with the whole token budget (flagged cut_off).
"""
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import plugin_worker  # noqa: E402

mod = plugin_worker("qwen.qwen3.5-translate")
CHATS = []


class StandInEngine:
    name = "stand-in"

    def chat(self, chat, limit, check):
        CHATS.append(chat)
        if os.environ.get("VS_STANDIN_LOG"):
            with open(os.environ["VS_STANDIN_LOG"], "a", encoding="utf-8") as f:
                f.write(json.dumps({"chat": chat, "limit": limit}, ensure_ascii=False) + "\n")
        delay = float(os.environ.get("VS_STANDIN_DELAY", "0"))
        if delay:
            time.sleep(delay)
        check()
        to = re.search(r"into ([A-Z][A-Za-z ]+?) for a dub", chat[0]["content"]).group(1)
        line = chat[-1]["content"].split("\n\n(About ")[0]
        made = limit if "LONG" in line else 7
        return f"<think>\n\n</think>\n\nTranslation: “{to}: {line}”\n(a stand-in's note)", 120, made


class StandIn(mod.Qwen35Translate):
    FILES = ()  # the kit's empty weights folder will do

    def build(self, folder):
        return StandInEngine()


if __name__ == "__main__":
    StandIn().serve()
