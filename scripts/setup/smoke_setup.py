"""Offline Linux setup smoke test. Only the package manager and GPU probe are simulated."""
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def smoke(exe: Path, folder: Path):
    home = folder / "home"
    tools = home / ".local/bin"
    tools.mkdir(parents=True)

    def stub(name, commands):
        tool = tools / name
        tool.write_text("#!/bin/bash\nset -eu\n" + commands + "\n")
        tool.chmod(0o755)

    stub("nvidia-smi", "echo 'Preview, 16384 MiB, 580.00'")
    stub("cc", "exit 1")
    stub("curl", "exit 1")
    stub("uv", """
case "$1" in
  venv)
    mkdir -p .venv/bin
    printf '#!/bin/bash\\nif [[ "$1" == -c ]]; then echo none; else cat >/dev/null; fi\\n' > .venv/bin/python
    chmod 755 .venv/bin/python ;;
  pip) test "$2" = install ;;
  *) exit 2 ;;
esac
""")
    env = dict(HOME=str(home), PATH=f"{tools}:/usr/bin:/bin:/sbin", KAKAPO_APP="none", UV_OFFLINE="1")
    base = home / ".local/share/kakapo"
    subprocess.run([exe, "--verify"], check=True, env=env)
    subprocess.run([exe], input=b"n\n", check=True, env=env)
    assert not base.exists()
    for subdir in ("work", "studio"):
        (base / subdir).mkdir(parents=True)
        (base / subdir / "keep").write_text("existing")
    for _ in range(2):
        subprocess.run([exe], input=b"y\n", check=True, env=env, timeout=60)
        release, = (base / "releases").iterdir()
        for subdir in ("work", "studio"):
            assert (release / subdir / "keep").read_text() == "existing"
            assert (release / subdir).resolve() == (base / subdir).resolve()
        for path in (".venv/bin/python", "scripts/windows/Kakapo.ps1", "docs/media/last-train.vsproj",
                     "src/kakapo/studio/web/index.html", "sdk/LICENSE", "LICENSE", "NOTICE", "SOURCE.txt"):
            assert (release / path).is_file(), path
        assert not (release / ".env").exists()
    print("Cancel, setup, repeat setup and shared data passed.")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        smoke(Path(sys.argv[1]).resolve(), Path(tmp))
