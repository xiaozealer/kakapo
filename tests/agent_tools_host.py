"""kakapo mcp-audio's server over stdio with stand-in plugins (no model), for tests/test_agent_tools.py.

usage: agent_tools_host.py <bundled folder> <session folder> [--allow DIR]"""
import os
import sys

from kakapo import agent_tools as at
from kakapo.runtime import registry as rg
from kakapo.runtime.pool import Pool


def main():
    bundled, session = sys.argv[1], sys.argv[2]
    allow = sys.argv[sys.argv.index("--allow") + 1:sys.argv.index("--allow") + 2] if "--allow" in sys.argv else []
    proto = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    pool = Pool(lambda plugin: sys.executable, workspace=os.environ["KAKAPO_WORKSPACE"], env=lambda: dict(os.environ), make_room=False)
    s = at.Session(at.Places(session, allow), registry_fn=lambda: rg.Registry(backend="mlx", bundled=bundled, installed=False),
                   ready_fn=lambda p: True, pool=pool)
    at.Server(at.Tools(s), proto).serve()


if __name__ == "__main__":
    main()
