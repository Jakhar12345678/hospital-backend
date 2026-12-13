#!/usr/bin/env bash
# Configure an HTTPS-only verification endpoint. No app, secrets, or DB is exposed.
set -Eeuo pipefail
die() { printf 'Zivo HTTPS setup stopped: %s\n' "$*" >&2; exit 1; }
trap 'echo "Zivo HTTPS setup stopped near line $LINENO (exit $?)." >&2' ERR
[[ $EUID -eq 0 ]] || die "Run on the AWS instance with sudo."
ip=${1:-}
[[ "$ip" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || die "Pass your EC2 public IPv4 as the first argument."
meta=http://169.254.169.254/latest
token=$(curl --noproxy '*' -fsS --max-time 4 -X PUT -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' "$meta/api/token") || die "Could not verify this AWS instance."
get_meta() { curl --noproxy '*' -fsS --max-time 4 -H "X-aws-ec2-metadata-token: $token" "$meta/meta-data/$1"; }
[[ $(get_meta public-ipv4) == "$ip" ]] || die "Expected Elastic IP is not attached."
unset token
systemctl is-active --quiet zivo-staging || die "The local Zivo staging service is not running."
curl --noproxy '*' -fsS --max-time 8 -o /dev/null http://127.0.0.1:8000/ || die "Local Zivo homepage is not responding."

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq nginx snapd
systemctl start snapd.socket
if ! snap list certbot >/dev/null 2>&1; then snap install --classic certbot; fi
certbot=/snap/bin/certbot
version=$("$certbot" --version | awk '{print $2}')
[[ -n "$version" ]] && dpkg --compare-versions "$version" ge 5.4.0 || die "Certbot 5.4 or newer is needed."
webroot=/var/www/zivo-acme
site=/etc/nginx/sites-available/zivo-ip-verification
enabled=/etc/nginx/sites-enabled/zivo-ip-verification
cert=/etc/letsencrypt/live/zivo-aws-ip
install -d -m 0755 "$webroot"
if [[ -e "$enabled" || -L "$enabled" ]]; then
  [[ $(readlink "$enabled") == "$site" ]] || die "An unrelated Nginx site already uses the staging name."
fi
tmp=$(mktemp)
trap 'rm -f -- "$tmp"' EXIT
publish_site() {
  local backup
  backup=$(mktemp)
  if [[ -f "$site" ]]; then cp -- "$site" "$backup"; fi
  local new_link=0
  [[ -L "$enabled" ]] || new_link=1
  install -m 0644 "$tmp" "$site"
  if ((new_link)); then ln -s "$site" "$enabled"; fi
  if ! nginx -t; then
    if [[ -s "$backup" ]]; then install -m 0644 "$backup" "$site"; else rm -f -- "$site"; fi
    if ((new_link)); then rm -f -- "$enabled"; fi
    rm -f -- "$backup"
    die "Nginx rejected the new config; previous config restored."
  fi
  rm -f -- "$backup"
  systemctl enable --now nginx
  systemctl reload nginx
}
cat >"$tmp" <<CONF
server {
    listen 80;
    server_name $ip;
    location ^~ /.well-known/acme-challenge/ {
        root $webroot;
        default_type text/plain;
        try_files \$uri =404;
    }
    location / { return 404; }
}
CONF

# Keep an existing HTTPS endpoint if Certbot already issued its certificate.
if [[ ! -s "$cert/fullchain.pem" || ! -s "$cert/privkey.pem" || ! -L "$enabled" ]]; then
  publish_site
fi
"$certbot" certonly --non-interactive --agree-tos --register-unsafely-without-email \
    --webroot -w "$webroot" --preferred-profile shortlived --ip-address "$ip" \
    --cert-name zivo-aws-ip --keep-until-expiring

cat >>"$tmp" <<CONF
server {
    listen 443 ssl;
    server_name $ip;
    ssl_certificate $cert/fullchain.pem;
    ssl_certificate_key $cert/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    location = /zivo-aws-check {
        default_type text/plain;
        add_header Cache-Control "no-store";
        return 200 "Zivo AWS HTTPS OK";
    }
    location / { return 404; }
}
CONF
publish_site
install -d -m 0755 /etc/letsencrypt/renewal-hooks/deploy
cat >"$tmp" <<'HOOK'
#!/bin/sh
[ "${RENEWED_LINEAGE:-}" = /etc/letsencrypt/live/zivo-aws-ip ] || exit 0
/usr/sbin/nginx -t && systemctl reload nginx
HOOK
install -m 0755 "$tmp" /etc/letsencrypt/renewal-hooks/deploy/zivo-reload-nginx
systemctl is-active --quiet snap.certbot.renew.timer || die "HTTPS was configured, but the Certbot renewal timer is not active."
out=$(curl --noproxy '*' -fsS --max-time 10 --connect-to "$ip:443:127.0.0.1:443" "https://$ip/zivo-aws-check")
[[ "$out" == "Zivo AWS HTTPS OK" ]] || die "Unexpected response from the HTTPS check."
printf '\n%s\n' "$out" "Public check: https://$ip/zivo-aws-check"
