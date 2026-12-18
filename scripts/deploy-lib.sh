# Shared by check-deploy.sh and pitr-drill.sh (sourced, not executed).

ensure_docker() {
  if ! docker info >/dev/null 2>&1; then
    echo "Starting docker daemon..."
    (dockerd >/tmp/dockerd.log 2>&1 &)
    for _ in $(seq 1 20); do docker info >/dev/null 2>&1 && break; sleep 1; done
    docker info >/dev/null 2>&1 || { echo "docker daemon did not start" >&2; exit 1; }
  fi
}

# Build both images. When HTTPS_PROXY is set: --network host, the proxy as build arguments,
# and $SSL_CERT_FILE as the `extra_ca` build secret (never baked into the image).
build_images() {
  local build_args=()
  if [ -n "${HTTPS_PROXY:-}" ]; then
    build_args=(--network host
      --build-arg "HTTPS_PROXY=$HTTPS_PROXY" --build-arg "HTTP_PROXY=${HTTP_PROXY:-$HTTPS_PROXY}"
      --build-arg "NO_PROXY=${NO_PROXY:-}")
    [ -n "${SSL_CERT_FILE:-}" ] && build_args+=(--secret "id=extra_ca,src=$SSL_CERT_FILE")
  fi
  docker build "${build_args[@]}" -t supermarket-api:local api
  docker build "${build_args[@]}" -t supermarket-web:local -f web/Dockerfile .
}

# Throwaway configuration: fresh random passwords, localhost, alternate host ports.
write_env() { # write_env FILE
  local s; s() { openssl rand -hex 24; }
  cat >"$1" <<ENV
POSTGRES_PASSWORD=$(s)
SM_OWNER_PASSWORD=$(s)
SM_APP_PASSWORD=$(s)
SITE_ADDRESS=localhost
HTTPS_PORT=$HTTPS_PORT
HTTP_PORT=$HTTP_PORT
MAX_UPLOAD_MB=50
API_WORKERS=2
ENV
}
