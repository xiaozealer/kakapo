#!/bin/bash
# As root in a new Ubuntu: the tools the README names, a normal user, and a stand-in for nvidia-smi.
set -euo pipefail
uname -r
grep -qi microsoft-standard /proc/version  # WSL2's own kernel
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq build-essential curl git procps python3 ca-certificates > /dev/null
id tester 2>/dev/null || useradd -m -s /bin/bash tester
echo 'tester ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/tester
printf '\n[user]\ndefault=tester\n' >> /etc/wsl.conf
echo 24576 > /etc/stand-in-gpu; chmod 666 /etc/stand-in-gpu
cat > /usr/local/bin/nvidia-smi <<'S'
#!/bin/sh
case "$*" in *nounits*) unit="" ;; *) unit=" MiB" ;; esac
echo "Stand-in GPU, $(cat /etc/stand-in-gpu)$unit, 580.10"
S
chmod 755 /usr/local/bin/nvidia-smi
