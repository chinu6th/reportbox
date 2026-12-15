#!/usr/bin/env bash
# Prepare a fresh Ubuntu 22.04/24.04 VM for ReportBox: Docker, firewall, automatic security updates.
# Run once, as a user with sudo:   bash deploy/setup_vm.sh
set -euo pipefail

echo "== Docker"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo usermod -aG docker "$USER"

echo "== Firewall: SSH, HTTP, HTTPS only"
sudo apt-get install -y ufw unattended-upgrades
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443
sudo ufw --force enable

echo "== Automatic security updates"
sudo dpkg-reconfigure -f noninteractive unattended-upgrades

echo
echo "Done. Log out and back in (so 'docker' works without sudo), then continue with"
echo "docs/deployment.md, section 3."
