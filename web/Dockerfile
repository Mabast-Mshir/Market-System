# Front end: built with Node, served by Caddy (non-root) from /srv.
#
# Behind a TLS-inspecting proxy, build with:
#   docker build --network host --build-arg HTTPS_PROXY=... --secret id=extra_ca,src=/path/ca.crt \
#     -f web/Dockerfile .
# The CA is only mounted during `npm ci`; it never lands in a layer.
FROM node:26 AS build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -f /run/secrets/extra_ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/extra_ca; fi; \
    npm ci
COPY web/index.html web/tsconfig.json web/vite.config.ts ./
COPY web/src ./src
RUN npm run build

FROM caddy:2
# Non-root. The base image's /data and /config are VOLUMEs (root-owned); Caddy's state is
# moved to /caddy/{data,config}, which are created owned by this user. Compose mounts the
# caddy-data volume at /caddy/data.
RUN addgroup -S -g 10002 caddy && adduser -S -u 10002 -G caddy caddy \
    && mkdir -p /caddy/data /caddy/config && chown -R caddy:caddy /caddy
ENV XDG_DATA_HOME=/caddy/data XDG_CONFIG_HOME=/caddy/config
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /web/dist /srv
USER 10002:10002
