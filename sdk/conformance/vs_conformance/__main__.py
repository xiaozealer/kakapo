"""python -m vs_conformance <plugin folder> [--python PATH] [--variant NAME] [--weights NAME=FOLDER] [--json]: exit code 0 when it conforms."""
import argparse
import json
import sys

from .kit import run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="vs_conformance", description="Check a Kakapo plugin against protocol v1 and its operations.")
    ap.add_argument("plugin_dir", help="the plugin folder (the one holding plugin.toml)")
    ap.add_argument("--python", default=sys.executable, help="the Python that starts the worker (the variant's environment)")
    ap.add_argument("--variant", default=None, help="the [[variant]] name to start (default: the one for this machine)")
    ap.add_argument("--timeout", type=float, default=60.0, help="seconds allowed for each request (load has its own)")
    ap.add_argument("--load-timeout", type=float, default=600.0, help="seconds allowed for load")
    ap.add_argument("--weights", action="append", default=[], metavar="NAME=FOLDER",
                    help="a folder holding the weights of that name (repeatable); without it the worker is given an empty folder")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    a = ap.parse_args(argv)
    weights = {}
    for x in a.weights:
        name, sep, folder = x.partition("=")
        if not (sep and name and folder):
            ap.error(f"--weights takes NAME=FOLDER, not {x!r}")
        weights[name] = folder
    report = run(a.plugin_dir, python=a.python, variant=a.variant, timeout=a.timeout, load_timeout=a.load_timeout, weights=weights)
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False) if a.json else report.text())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
