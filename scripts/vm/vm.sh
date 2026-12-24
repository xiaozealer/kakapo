#!/bin/bash
# Try Kakapo on Linux or Windows from an Apple silicon Mac, in a Lima VM that can be thrown away.
#   brew install lima qemu swtpm
#   scripts/vm/vm.sh linux create     make the clean VM once (Windows: vm.sh windows create <the Arm64 ISO>)
#   scripts/vm/vm.sh linux test       copy this source in, build the package and run its smoke test
#   scripts/vm/vm.sh linux open       build this source and leave the app open on the guest's screen
#   scripts/vm/vm.sh linux shot [png] save a picture of that screen
#   scripts/vm/vm.sh linux reset      go back to the clean VM
#   scripts/vm/vm.sh linux shell|stop|delete
# Both guests are Arm and translate the x86-64 build: good for finding bugs, useless for judging speed.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
os=${1:-} action=${2:-} arg=${3:-}
case $os in linux|windows) ;; *) sed -n '2,11s/^# \{0,1\}//p' "$0"; exit 2 ;; esac
clean=kakapo-$os-clean vm=kakapo-$os
export COPYFILE_DISABLE=1

exists() { limactl list -q 2>/dev/null | grep -qx "$1"; }
running() { [ "$(limactl list --format '{{.Status}}' "$1")" = Running ]; }
up() {
  exists "$clean" || { echo "Run '$0 $os create' first." >&2; exit 1; }
  exists "$vm" || limactl clone --tty=false "$clean" "$vm"
  running "$vm" || limactl start --tty=false --timeout=20m "$vm"
}
send() {  # only what git tracks or would track: the checkout also holds private recordings and models
  local tar
  tar=$(mktemp -d)/source.tar
  (cd "$repo" && git ls-files -co --exclude-standard -z | while IFS= read -r -d '' f; do [ -e "$f" ] && printf '%s\0' "$f"; done \
    | tar --no-xattrs --null -T - -cf "$tar")
  limactl copy "$tar" "$vm:source.tar"
  rm -r "$(dirname "$tar")"
}
guest() {  # run this folder's guest script
  if [ "$os" = linux ]; then
    limactl copy "$here/linux-guest.sh" "$vm:guest.sh"
    limactl shell --workdir / "$vm" bash -c 'exec bash ~/guest.sh "$@"' guest "$@"
  else
    limactl copy "$here/windows-guest.ps1" "$vm:guest.ps1"
    limactl shell "$vm" powershell -NoProfile -ExecutionPolicy Bypass -File guest.ps1 "$@"
  fi
}

case $action in
  create)
    exists "$clean" && { echo "$clean is already there. '$0 $os delete' removes it." >&2; exit 1; }
    if [ "$os" = windows ]; then
      [ -f "$arg" ] || { echo "Give the Windows 11 Arm64 ISO: https://www.microsoft.com/en-us/software-download/windows11arm64" >&2; exit 1; }
      iso=$(cd "$(dirname "$arg")" && pwd)/$(basename "$arg")
      # QEMU 11.2 loses replies from its USB drive, so Setup stalls for 10 s at a time. Turning irqchip off avoids it, and
      # only Setup needs it: https://github.com/utmapp/UTM/issues/7970. Lima looks for the firmware next to QEMU, so name it.
      firmware=$(cd "$(dirname "$(command -v qemu-system-aarch64)")/../share/qemu" && pwd)/edk2-aarch64-code.fd
      QEMU_SYSTEM_AARCH64="'$here/windows-setup-qemu.sh' -machine virt,accel=hvf,kernel-irqchip=off" \
        limactl start --tty=false --timeout=90m --name="$clean" --set ".images=[{\"location\":\"$iso\",\"arch\":\"aarch64\"}]
          | .firmware.images=[{\"location\":\"$firmware\",\"arch\":\"aarch64\",\"vmType\":\"qemu\"}]" "$here/windows.yaml" | cat  # not a terminal, or Lima offers to sign the script
    else limactl start --tty=false --timeout=30m --name="$clean" "$here/linux.yaml"; fi
    limactl stop "$clean"
    # A copy gets its own TPM, but Lima 2.3.1 fails to clone while the old one's folder is there.
    rm -rf "${LIMA_HOME:-$HOME/.lima}/$clean/swtpm" ;;
  test|open) up; send; guest "$action" ;;
  shot)
    up; out=${arg:-$os.png}
    if [ "$os" = windows ]; then limactl screenshot "$vm" -o "$out"
    else guest shot; limactl copy "$vm:shot.png" "$out"; fi
    echo "$out" ;;
  reset) if exists "$vm"; then limactl delete --force "$vm"; fi; up ;;
  shell) up; exec limactl shell "$vm" ;;
  stop) limactl stop "$vm" ;;
  delete) for i in "$vm" "$clean"; do if exists "$i"; then limactl delete --force "$i"; fi; done ;;
  *) "$0"; ;;
esac
