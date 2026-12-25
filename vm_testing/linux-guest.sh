# Runs inside the Linux VM: bash linux-guest.sh test|open|shot
set -euo pipefail
export PATH=$HOME/tools/node/bin:$HOME/tools/bin:$PATH UV_PYTHON_CACHE_DIR=$HOME/.cache/uv-python DISPLAY=:7
app="/opt/Kakapo Preview/kakapo-desktop"
if [ "$1" = shot ]; then import -window root ~/shot.png; exit; fi

# Stopping the VM can leave empty files in Rosetta's cache, and then "Failed to map AOT header" stops whatever needs them.
sudo find /var/cache/rosettad ~/.cache/rosetta -type f -empty -delete 2> /dev/null || true

# Replace the source, keeping the installed Node packages.
mkdir -p ~/kakapo/desktop
find ~/kakapo -mindepth 1 -maxdepth 1 ! -name desktop -exec rm -rf {} +
find ~/kakapo/desktop -mindepth 1 -maxdepth 1 ! -name node_modules -exec rm -rf {} +
tar -xf ~/source.tar -C ~/kakapo
cd ~/kakapo/desktop
cmp -s package-lock.json node_modules/.kakapo-lock || { npm ci; cp package-lock.json node_modules/.kakapo-lock; }
npm run package -- --linux deb --x64 -c.deb.compression=zst  # the release uses xz, which is smaller but takes over a minute
# Install it as a person would. An AppImage cannot use Chromium's sandbox on this Ubuntu.
sudo apt-get install -y --reinstall ./dist/*.deb > ~/install.log 2>&1 || { tail -20 ~/install.log; exit 1; }

pkill -x kakapo-desktop || true
if ! xdpyinfo > /dev/null 2>&1; then
  setsid Xvfb :7 -screen 0 1440x900x24 > /dev/null 2>&1 < /dev/null &
  for _ in $(seq 50); do xdpyinfo > /dev/null 2>&1 && break; sleep 0.1; done
  setsid openbox > /dev/null 2>&1 < /dev/null &
fi
if [ "$1" = test ]; then
  timeout 160 "$app" --smoke-test 2>&1 | tee ~/app.log
  grep -qF 'Kakapo desktop smoke passed:' ~/app.log || { echo 'The editor did not confirm a save.' >&2; exit 1; }
else setsid "$app" > ~/app.log 2>&1 < /dev/null & sleep 15; tail -5 ~/app.log; fi
