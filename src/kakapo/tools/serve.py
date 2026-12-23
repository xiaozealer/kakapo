"""No-cache static file server for the workspace: the live progress page and the listening pages (they are rebuilt often).

Usage: kakapo serve [port]     then open http://localhost:8765/progress  (add ?exp=<name> for one run)
The server listens on localhost only and serves every file of the workspace: do not expose it."""
import argparse
import functools
import http.server
from pathlib import Path

from kakapo import config

PROGRESS_PAGE = Path(__file__).with_name("progress.html")


class NoCache(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.split("?")[0] in ("/progress", "/progress.html"):
            data = PROGRESS_PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()

    def end_headers(self):
        self.send_header("Cache-Control", "no-store, must-revalidate")
        super().end_headers()

    def log_message(self, *a):
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kakapo serve", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("port", nargs="?", type=int, default=8765)
    args = ap.parse_args(argv)
    root = config.enter_workspace()
    print(f"serving {root} on http://localhost:{args.port}  (progress page: /progress)", flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", args.port), functools.partial(NoCache, directory=str(root))).serve_forever()


if __name__ == "__main__":
    main()
