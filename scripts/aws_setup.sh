#!/usr/bin/env bash
# Installs Docker on an Ubuntu server and starts the whole stack on port 80. Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "Missing .env: copy it to $(pwd)/.env first (see .env.example)." >&2
  exit 1
fi
sed -i 's/\r$//' .env
chmod 600 .env
# Grafana is public (read-only), so it must not keep the default admin password from docker-compose.yml.
grep -q '^GRAFANA_ADMIN_PASSWORD=' .env || printf '\nGRAFANA_ADMIN_PASSWORD=%s\n' "$(openssl rand -hex 16)" >> .env

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo systemctl enable --now docker

if [ ! -f /swapfile ]; then
  sudo fallocate -l 4G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi
sudo swapon -a

sudo docker compose -f docker-compose.yml -f docker-compose.aws.yml --profile sample up -d --build

for _ in $(seq 60); do
  if curl -fsS http://localhost/readyz >/dev/null 2>&1 && curl -fsS http://localhost/api/health >/dev/null 2>&1; then
    echo "Ready: http://$(curl -fsS https://checkip.amazonaws.com)/"
    exit 0
  fi
  sleep 5
done
echo "Not ready after 5 minutes. Check: sudo docker compose ps; sudo docker compose logs --tail 50" >&2
exit 1
