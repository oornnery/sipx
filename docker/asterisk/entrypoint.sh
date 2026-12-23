#!/bin/sh
# Write the lab passwords from the environment into pjsip_auth.conf, make the
# TLS certificate, then hand over to the image's own entrypoint.
set -eu

: "${LAB_PASSWORD_1001:?set it in .env}"
: "${LAB_PASSWORD_1002:?set it in .env}"

cat >/etc/asterisk/pjsip_auth.conf <<EOF
[1001-auth]
type = auth
auth_type = userpass
username = 1001
password = ${LAB_PASSWORD_1001}

[1002-auth]
type = auth
auth_type = userpass
username = 1002
password = ${LAB_PASSWORD_1002}
EOF

mkdir -p /etc/asterisk/tls
if [ ! -f /etc/asterisk/tls/lab.crt ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=localhost \
    -addext subjectAltName=DNS:localhost \
    -keyout /etc/asterisk/tls/lab.key -out /etc/asterisk/tls/lab.crt
fi
chown -R asterisk:asterisk /etc/asterisk/tls

exec /usr/local/bin/entrypoint.sh "$@"
