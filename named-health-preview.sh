#!/usr/bin/env bash
# Prepare a free DNS name for the existing AWS host, with only the health route exposed.
set -Eeuo pipefail
die(){ echo "AWS hostname setup stopped: $*" >&2; exit 1; }
[[ $EUID == 0 ]] || die "run through sudo"
name=${1:-}
[[ $name =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.duckdns\.org$ ]] || die "pass the exact registered Duck DNS hostname"
ip=54.66.118.62
[[ $(getent ahostsv4 "$name" | awk '{print $1}' | sort -u) == "$ip" ]] || die "DNS has not resolved to this AWS Elastic IP"
site=/etc/nginx/sites-available/zivo-named-preview
link=/etc/nginx/sites-enabled/zivo-named-preview
hook=/etc/letsencrypt/renewal-hooks/deploy/zivo-named-preview
webroot=/var/www/zivo-acme
cert=/etc/letsencrypt/live/zivo-named-preview
[[ ! -e "$site" && ! -L "$site" && ! -e "$link" && ! -L "$link" && ! -e "$hook" && ! -L "$hook" ]] || die "existing hostname configuration needs review; nothing overwritten"
[[ -x /snap/bin/certbot && -d "$webroot" ]] || die "expected existing HTTPS tools missing"
systemctl is-active --quiet zivo-production || die "private Zivo backend must be active"
tmp=$(mktemp -d)
enabled=0
hooked=0
cleanup(){
  local rc=$?
  if (( rc && enabled )); then
    rm -f -- "$link" "$site"
    nginx -t && systemctl reload nginx || true
  fi
  if (( rc && hooked )); then rm -f -- "$hook"; fi
  rm -f -- "$tmp/site" "$tmp/hook"
  rmdir "$tmp"
  if ((rc)); then echo "Existing AWS IP endpoint and Razorpay settings unchanged."; fi
}
trap cleanup EXIT
cat > "$tmp/site" <<EOF
server {
    listen 80;
    server_name $name;
    location ^~ /.well-known/acme-challenge/ {
        root $webroot;
        try_files \$uri =404;
    }
    location / { return 404; }
}
EOF
install -m 0644 "$tmp/site" "$site"
enabled=1
ln -s "$site" "$link"
nginx -t
systemctl reload nginx
/snap/bin/certbot certonly --non-interactive --webroot -w "$webroot" --preferred-challenges http --cert-name zivo-named-preview --keep-until-expiring -d "$name"
cat >> "$tmp/site" <<EOF
server {
    listen 443 ssl;
    server_name $name;
    ssl_certificate $cert/fullchain.pem;
    ssl_certificate_key $cert/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    location = /zivo-api-check {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:8010/api/health;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_connect_timeout 2s;
        proxy_read_timeout 6s;
        add_header Cache-Control "no-store" always;
    }
    location / { return 404; }
}
EOF
install -m 0644 "$tmp/site" "$site"
nginx -t
systemctl reload nginx
seen=0
for _ in {1..12}; do
  if curl --noproxy '*' -fsS --max-time 5 --connect-to "$name:443:127.0.0.1:443" "https://$name/zivo-api-check" 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'; then seen=1;break;fi
  sleep 1
done
((seen)) || die "named TLS health check did not pass"
cat > "$tmp/hook" <<'HOOK'
#!/bin/sh
[ "${RENEWED_LINEAGE:-}" = /etc/letsencrypt/live/zivo-named-preview ] || exit 0
/usr/sbin/nginx -t && systemctl reload nginx
HOOK
install -m 0755 "$tmp/hook" "$hook"
hooked=1
systemctl is-active --quiet snap.certbot.renew.timer || die "certificate renewal timer not active"
echo "AWS HTTPS hostname ready for health verification: https://$name/zivo-api-check"
