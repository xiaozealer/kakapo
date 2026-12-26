#!/bin/bash
# Run on the installed .deb on a disposable Ubuntu runner.
set -euo pipefail
app='/opt/Kakapo Preview/kakapo-desktop'
python='/opt/Kakapo Preview/resources/runtime/bin/python3.13'
workspace="$RUNNER_TEMP/kakapo-upgrade-test/Workspace"
export XDG_CONFIG_HOME="$RUNNER_TEMP/kakapo-upgrade-test/config"
mkdir "$workspace" "$XDG_CONFIG_HOME"
before=$(node -p "require('./desktop/package.json').version")
after=$(node -p "require('./desktop/package.json').version.replace(/[0-9]+$/, n => String(Number(n)+1))")
project=$("$python" -I -B -c 'from kakapo.project.store import ProjectStore; import sys; print(ProjectStore(sys.argv[1]).create("Keep this project").id)' "$workspace")

verify_version() {
  local actual
  actual=$(dpkg-query --show --showformat='${Version}' kakapo-desktop)
  echo "Installed kakapo-desktop $actual"
  test "$actual" = "$1"
  "$python" -I -B - "$workspace" "$project" "$1" <<'PY'
import sys
import kakapo
from kakapo.project.store import ProjectStore
assert kakapo.__version__ == sys.argv[3], kakapo.__version__
project = ProjectStore(sys.argv[1]).load(sys.argv[2])
assert project.name == "Keep this project"
print("Reopened", project.id, "in", kakapo.__version__)
PY
  # Let a normal launch read the pending update written by the installer test.
  xvfb-run -a bash -eu -c '
    "$1" &
    pid=$!
    trap "kill $pid 2>/dev/null || true" EXIT
    for attempt in {1..60}; do
      kill -0 "$pid"
      settings="$XDG_CONFIG_HOME/kakapo-desktop/Updates/updates.json"
      if test -s "$settings" && ! grep -q pending "$settings"; then
        echo "Installed app processed the pending update"
        exit 0
      fi
      sleep 1
    done
    exit 1
  ' bash "$app"
  KAKAPO_EXPECT_UPDATER=1 xvfb-run -a "$app" --smoke-test
}
node desktop/test/upgrade.mjs
verify_version "$after"
node desktop/test/upgrade.mjs --back
verify_version "$before"
node desktop/test/upgrade.mjs --verify
