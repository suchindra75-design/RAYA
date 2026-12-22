#!/bin/bash
# Runs on the Oracle server (Ubuntu), as root, from the folder tools/home_cloud_setup.py sent. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")"
name="$1"
[[ "$name" =~ ^[a-z0-9.-]+$ ]] || { echo "Bad address."; exit 1; }
export DEBIAN_FRONTEND=noninteractive

echo "Installing what it needs (a few minutes the first time)…"
cloud-init status --wait >/dev/null 2>&1 || true          # a new server is still setting itself up
apt-get -o DPkg::Lock::Timeout=300 -qq update
apt-get -o DPkg::Lock::Timeout=300 -qq -y install python3-venv caddy >/dev/null

app=/opt/raya-home
mkdir -p $app /etc/raya-home
[ -x $app/venv/bin/python ] || python3 -m venv $app/venv
$app/venv/bin/pip -q --disable-pip-version-check install -r requirements.txt
rm -rf $app/code.new && mkdir $app/code.new && cp -R home page $app/code.new/
rm -rf $app/code.old && { [ ! -d $app/code ] || mv $app/code $app/code.old; } && mv $app/code.new $app/code
chmod -R u=rwX,go=rX $app/code
install -m 600 -o root -g root keys.json /etc/raya-home/keys.json && rm -f keys.json

install -m 644 raya-home.service /etc/systemd/system/raya-home.service
cat > /etc/caddy/Caddyfile <<CADDY
$name {
	tls {
		issuer acme {
			dir https://acme-v02.api.letsencrypt.org/directory
		}
	}
	request_body {
		max_size 4KB
	}
	reverse_proxy 127.0.0.1:8030
}
CADDY
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || { echo "Caddy didn't accept its settings."; exit 1; }

# Oracle's Ubuntu refuses everything but SSH in its own firewall, besides the one in the console.
for p in 80 443; do
  iptables -C INPUT -p tcp --dport $p -j ACCEPT 2>/dev/null || iptables -I INPUT -p tcp --dport $p -j ACCEPT
done
if command -v netfilter-persistent >/dev/null; then netfilter-persistent save >/dev/null 2>&1; fi

systemctl daemon-reload
systemctl enable -q raya-home caddy
systemctl restart raya-home caddy
for _ in $(seq 20); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8030/api/state || true)
  [ "$code" = 401 ] && { echo "The Home server is running."; exit 0; }
  sleep 1
done
echo "The Home server didn't start. Its last words:"; journalctl -u raya-home -n 20 --no-pager
exit 1
