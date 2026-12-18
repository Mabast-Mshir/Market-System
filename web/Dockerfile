# Caddy serving the front end. Until the front end exists (Task 15) it serves a placeholder.
FROM caddy:2
# Non-root. The base image's /data and /config are VOLUMEs (root-owned); Caddy's state is
# moved to /caddy/{data,config}, which are created owned by this user. Compose mounts the
# caddy-data volume at /caddy/data.
RUN addgroup -S -g 10002 caddy && adduser -S -u 10002 -G caddy caddy \
    && mkdir -p /caddy/data /caddy/config && chown -R caddy:caddy /caddy
ENV XDG_DATA_HOME=/caddy/data XDG_CONFIG_HOME=/caddy/config
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY web/placeholder/index.html /srv/index.html
USER 10002:10002
