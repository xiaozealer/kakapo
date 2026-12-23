"""Side-by-side listening page for one set of lines rendered by several systems (audio embedded, so the file can be sent as is).

Each system is given as label=<lines json>[=<joined mp3>]; the lines json is a list of {text, voice, file, [ref], [delivery], [sheet]}
as written by `kakapo render`. The page shows, per line, the director's decision, the real clips the voice and the
delivery were copied from, and each system's audio.
Usage: kakapo compare out.html "Title" "A baseline=deliverables/x_lines.json=deliverables/x.mp3" "B directed=deliverables/y_lines.json=deliverables/y.mp3"
"""
import argparse
import base64
import html
import json
import subprocess

from kakapo import config


def mp3(path):
    """The audio file as an embedded 64 kbps mono MP3 data URL."""
    data = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path, "-ac", "1", "-b:a", "64k", "-f", "mp3", "-"], capture_output=True, check=True).stdout
    return "data:audio/mpeg;base64," + base64.b64encode(data).decode()


def player(path):
    return f'<audio controls preload="none" src="{mp3(path)}"></audio>'


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo compare", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", help="page to write (.html)")
    ap.add_argument("title")
    ap.add_argument("systems", nargs="+", help="label=lines.json[=joined.mp3]")
    args = ap.parse_args(argv)
    config.enter_workspace()
    config.require({"clone/bank/bank.json": "kakapo bank"})
    out, title, specs = args.out, args.title, args.systems
    with open("clone/bank/bank.json") as f:
        bank = {r["id"]: r for refs in json.load(f).values() for r in refs}
    systems = []
    for s in specs:
        label, lines, *joined = s.split("=")
        with open(lines) as f:
            systems.append((label, json.load(f), joined[0] if joined else None))
    n = len(systems[0][1])
    h = [f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)}</title>',
         '<style>:root{--bg:#fafaf7;--fg:#1c1c1a;--mut:#66665f;--card:#fff;--bd:#deded6}@media(prefers-color-scheme:dark){:root{--bg:#161614;--fg:#ecece6;--mut:#a0a098;--card:#20201d;--bd:#3a3a35}}',
         'body{background:var(--bg);color:var(--fg);font:16px/1.5 -apple-system,"PingFang SC",sans-serif;max-width:760px;margin:0 auto;padding:16px}',
         '.c{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:12px 16px;margin:12px 0}'
         'h3{margin:0 0 4px}p{margin:4px 0}.m{color:var(--mut);font-size:13px;margin-top:10px}audio{width:100%;margin-top:4px}</style>',
         f'<h2>{html.escape(title)}</h2><p>Same lines for every system. First the whole passage, then line by line with the real clips the voice and the delivery were copied from.</p>']
    if any(j for *_, j in systems):
        h.append('<div class="c"><h3>Whole passage</h3>' + "".join(f'<p class="m">{html.escape(l)}</p>{player(j)}' for l, _, j in systems if j) + "</div>")
    for i in range(n):
        l0 = systems[0][1][i]
        who_says = l0["voice"] if l0.get("label") in (None, l0["voice"]) else f'{l0["label"]} (voice of {l0["voice"]})'
        h.append(f'<div class="c"><h3>Line {l0.get("n", i + 1)} · {html.escape(who_says)}</h3><p>{html.escape(l0["text"])}</p>')
        sheet = next((ls[i]["sheet"] for _, ls, _ in systems if ls[i].get("sheet")), None)
        if sheet:  # the director's decision for this line (director.py)
            h.append(f'<p class="m">Director: mood {html.escape(sheet["mood"])} · pace {sheet["rate"]} · pitch {sheet["f0"]} · loudness {sheet["loud"]} — {html.escape(sheet["why"])}</p>')
        seen = []
        for _, lines, _ in systems:
            r = bank.get(lines[i].get("ref"))
            if r and r["id"] not in seen:
                seen.append(r["id"])
                who = ", ".join(lab for lab, ls, _ in systems if ls[i].get("ref") == r["id"])
                h.append(f'<p class="m">Real recording that gives the voice for {html.escape(who)}: “{html.escape(r["text"])}”</p>{player(r["audio"])}')
        shown = []
        for _, lines, _ in systems:
            d = bank.get(lines[i].get("delivery"))
            if d and d["id"] not in shown:
                shown.append(d["id"])
                who = ", ".join(lab for lab, ls, _ in systems if ls[i].get("delivery") == d["id"])
                h.append(f'<p class="m">Real recording whose delivery is copied by {html.escape(who)}: “{html.escape(d["text"])}”</p>{player(d["audio"])}')
        for label, lines, _ in systems:
            h.append(f'<p class="m">{html.escape(label)}</p>{player(lines[i]["file"])}')
        h.append("</div>")
    page = "\n".join(h)
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"wrote {out} ({len(page) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
