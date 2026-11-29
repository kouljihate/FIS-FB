#!/bin/sh
# Render the FIS virtual host and make sure a certificate exists.
#
# A missing certificate is not an error: a self-signed one is generated so the
# stack serves HTTPS out of the box.  Install a real certificate (Let's Encrypt
# through the `certbot` service, or your own files) in docker/nginx/certs/ and
# restart this container to use it.
set -eu

SERVER_NAME="${SERVER_NAME:-localhost}"
TLS_CERT="${TLS_CERT:-/etc/nginx/certs/fullchain.pem}"
TLS_KEY="${TLS_KEY:-/etc/nginx/certs/privkey.pem}"
SELF_SIGNED_DAYS="${SELF_SIGNED_DAYS:-365}"

if [ -s "$TLS_CERT" ] && [ -s "$TLS_KEY" ]; then
    echo "fis-nginx: certificate $TLS_CERT"
else
    echo "fis-nginx: no certificate at $TLS_CERT, generating self-signed for $SERVER_NAME"
    mkdir -p "$(dirname "$TLS_CERT")" "$(dirname "$TLS_KEY")"
    openssl req -x509 -nodes -newkey rsa:2048 -sha256 \
        -days "$SELF_SIGNED_DAYS" \
        -keyout "$TLS_KEY" -out "$TLS_CERT" \
        -subj "/CN=$SERVER_NAME" \
        -addext "subjectAltName=DNS:$SERVER_NAME,DNS:localhost,IP:127.0.0.1" \
        >/dev/null 2>&1
    chmod 600 "$TLS_KEY"
fi

mkdir -p /etc/nginx/conf.d
envsubst '${SERVER_NAME} ${TLS_CERT} ${TLS_KEY}' \
    < /etc/nginx/site.conf.template > /etc/nginx/conf.d/default.conf

nginx -t
exec "$@"
