# FIS TLS terminator: nginx in front of the gunicorn web service.
#
# gettext provides envsubst (the site config is rendered from the environment)
# and openssl generates the self-signed certificate used until a real one is
# installed.  The official image's /docker-entrypoint.d hook runs our script
# before nginx starts, so a restart re-renders the config.
FROM nginx:1.27-alpine

RUN apk add --no-cache gettext openssl \
    && rm -rf /var/cache/apk/*

COPY nginx.conf /etc/nginx/nginx.conf
COPY site.conf.template /etc/nginx/site.conf.template
COPY 40-fis-tls.sh /docker-entrypoint.d/40-fis-tls.sh
RUN chmod +x /docker-entrypoint.d/40-fis-tls.sh

EXPOSE 80 443

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD wget -q --no-check-certificate -O /dev/null https://127.0.0.1/healthz || exit 1
