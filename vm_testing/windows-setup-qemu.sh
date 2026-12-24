#!/bin/bash
# QEMU for Windows Setup only; vm.sh gives it to Lima, which runs it in the VM's folder.
# When Windows restarts inside a running QEMU it can hang on the TianoCore screen, so each restart gets a new QEMU here.
# https://github.com/lima-vm/lima/issues/5256
case " $* " in *" -pidfile "*) ;; *) exec qemu-system-aarch64 "$@" ;; esac  # Lima asking for a version or a list
while qemu-system-aarch64 "$@" -action reboot=shutdown; do
  [ -e win-done-installation ] && exit  # Lima writes this once Setup is over, so now it was a shutdown
  sleep 1  # the TPM ends with QEMU
  rm -f swtpm.sock
  swtpm socket --tpmstate dir=swtpm --ctrl type=unixio,path=swtpm.sock --tpm2 --terminate --daemon || exit
done
