#!/usr/bin/env bash
# Installs Docker on an Ubuntu server and starts the whole stack on ports 80 and 443. Safe to re-run.
# HTTPS works on the server's IP address, without a domain. Names that point to this server can be added, and later runs
# remember them: bash scripts/aws_setup.sh tomato.example.com [another.example.com ...]
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "Missing .env: copy it to $(pwd)/.env first (see .env.example)." >&2
  exit 1
fi
sed -i 's/\r$//' .env
sed -i '$a\' .env  # end the last line, so that new lines can be added below it
chmod 600 .env

set_env() {
  sed -i "/^$1=/d" .env
  printf '%s=%s\n' "$1" "$2" >> .env
}

ip=$(curl -fsS https://checkip.amazonaws.com)
set_env PUBLIC_IP "$ip"

if [ $# -gt 0 ]; then
  names=""
  for name in "$@"; do
    name=${name#*://}
    name=${name%%/*}
    # Without this check Caddy would ask for a certificate too early and run into the issuer's failure limit.
    if ! getent ahostsv4 "$name" | awk '{print $1}' | grep -qxF "$ip"; then
      echo "$name does not point to this server yet. Add a DNS record of type A with the value $ip, wait a few minutes, then run this again." >&2
      exit 1
    fi
    names="${names:+$names, }$name"
  done
  set_env DOMAIN "$names"
fi
names=$(sed -n 's/^DOMAIN=//p' .env)

# Grafana is public (read-only), so it must not keep the default admin password from docker-compose.yml.
grep -q '^GRAFANA_ADMIN_PASSWORD=' .env || set_env GRAFANA_ADMIN_PASSWORD "$(openssl rand -hex 16)"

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

wait_for() {  # wait_for <seconds> <curl arguments>: true as soon as the request succeeds
  local end=$((SECONDS + $1))
  shift
  until curl -fsS --max-time 5 "$@" >/dev/null 2>&1; do
    [ "$SECONDS" -lt "$end" ] || return 1
    sleep 3
  done
}

if ! wait_for 300 http://localhost/readyz || ! wait_for 60 http://localhost/api/health; then
  echo "Not ready after 5 minutes. Check: sudo docker compose ps; sudo docker compose logs --tail 50" >&2
  exit 1
fi
echo "Ready: http://$ip/"

for host in "$ip" ${names//,/ }; do
  # Asks this machine directly, so a closed firewall does not look like a certificate problem.
  if wait_for 120 --connect-to "$host:443:127.0.0.1:443" "https://$host/readyz"; then
    echo "Ready: https://$host/"
  else
    echo "No certificate yet for https://$host/ (Caddy keeps trying). Details: sudo docker compose logs web | grep '$host' | tail" >&2
  fi
done
echo "If an https link does not open in a browser, allow port 443 (HTTPS) in the cloud firewall."
