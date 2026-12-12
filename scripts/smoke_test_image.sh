#!/usr/bin/env bash
# Smoke test of a built image, as CI runs it on pull requests and the release
# workflow on each platform of the image, pushed by digest (every platform on
# a runner of its own architecture):
#
#   scripts/smoke_test_image.sh IMAGE [VERSION] [PLATFORM]
#
# VERSION: the expected src.__version__ (the build's --build-arg VERSION).
# PLATFORM: e.g. linux/arm64, to test one platform of a multi-platform image
# (locally, another architecture than the host's needs QEMU).
#
# Checks: the unprivileged user, the version, every entrypoint importing on a
# read-only root filesystem, then the scanner and the GUI started like the
# Helm chart starts them (read-only root filesystem, /tmp and the data volume
# writable, the GUI on the scanner's volume) answering /health (and /metrics
# for the scanner, the GUI without a Server header). Both run with
# `--network none` and the IKEA and Telegram endpoints on a closed local
# port: the scanner's first scan fails at once and must not stop it, and
# nothing ever leaves the runner. The probes run inside the containers.
set -euo pipefail

image="${1:?usage: $0 IMAGE [VERSION] [PLATFORM]}"
version="${2:-}"
platform="${3:-}"

run=(docker run --rm)
start=(docker run -d --network none)
if [ -n "$platform" ]; then
  run+=(--platform "$platform")
  start+=(--platform "$platform")
fi
# Like Kubernetes with the chart: read-only root filesystem, a writable /tmp
# and a data volume owned by the app user (an anonymous volume, initialised
# from the image: recent Docker versions mount `--tmpfs /app/data` as root).
read_only=(--read-only --tmpfs /tmp)
# Numbers as plain strings, as the chart renders them. Port 9 (discard) is
# closed: every request to IKEA or Telegram fails immediately.
app_env=(
  -e TELEGRAM_BOT_TOKEN=123456:smoke-test-not-a-token
  -e TELEGRAM_API_BASE=http://127.0.0.1:9
  -e TELEGRAM_CHAT_IDS=123456789
  -e 'IKEA_OFFERS_URL=http://127.0.0.1:9/offers/{country}/{language}'
  -e 'IKEA_STORES_URL=http://127.0.0.1:9/stores/{country}/{language}'
  -e IKEA_MAX_RETRIES=0
  -e TELEGRAM_MAX_RETRIES=0
  -e IKEA_REQUEST_DELAY_SECONDS=0
  -e SCAN_INTERVAL_SECONDS=600
  -e SECRET_KEY=smoke-test-secret-key-0123456789abcdef0123456789
  -e ADMIN_TOKEN=smoke-test-admin-token-0123456789
  -e HEALTH_DEBUG=true
)
containers=()
cleanup() {
  for cid in "${containers[@]}"; do
    docker rm -f -v "$cid" > /dev/null 2>&1 || true
  done
}
trap cleanup EXIT

step() { printf '\n== %s (%s%s)\n' "$1" "$image" "${platform:+, $platform}"; }

# GET a URL inside a container: prints the status, the Server header (or
# "-") and the body, one per line; fails on connection errors.
probe() {
  docker exec "$1" python -c '
import sys, urllib.error, urllib.request
try:
    response = urllib.request.urlopen(sys.argv[1], timeout=4)
except urllib.error.HTTPError as exc:
    response = exc
print(response.status)
print(response.headers.get("server") or "-")
print(response.read().decode("utf-8", "replace"))
' "$2"
}

# Wait until $2 answers 200 inside container $1 (at most 90 s).
wait_healthy() {
  local cid="$1" url="$2" output=""
  for _ in $(seq 1 90); do
    if output="$(probe "$cid" "$url" 2> /dev/null)" && [ "${output%%$'\n'*}" = 200 ]; then
      printf '%s\n' "$output"
      return 0
    fi
    if [ "$(docker inspect -f '{{.State.Running}}' "$cid")" != "true" ]; then
      docker logs "$cid" || true
      echo "the container exited" >&2
      return 1
    fi
    sleep 1
  done
  docker logs "$cid" || true
  printf 'no healthy answer from %s; last answer:\n%s\n' "$url" "$output" >&2
  return 1
}

step "unprivileged user"
uid="$("${run[@]}" "$image" id -u)"
echo "uid $uid"
test "$uid" = 1000

if [ -n "$version" ]; then
  step "version"
  built="$("${run[@]}" "$image" python -c 'import src; print(src.__version__)')"
  echo "src.__version__ = $built"
  test "$built" = "$version"
fi

step "entrypoints import on a read-only root filesystem"
"${run[@]}" --network none "${read_only[@]}" -v /app/data "${app_env[@]}" "$image" \
  python -c "import src.config, src.db, src.scanner, src.gui; src.db.init_db(); print('imports ok')"

step "the scanner starts, survives a failing scan and answers /health and /metrics"
scanner="$("${start[@]}" "${read_only[@]}" -v /app/data "${app_env[@]}" "$image")"
containers+=("$scanner")
wait_healthy "$scanner" http://127.0.0.1:8080/health
metrics="$(probe "$scanner" http://127.0.0.1:8080/metrics)"
grep -q '^iks_build_info{' <<< "$metrics" || {
  printf '%s\n' "$metrics" | head -40
  echo "/metrics has no iks_build_info" >&2
  exit 1
}
if [ -n "$version" ]; then
  grep -q "^iks_build_info{.*version=\"${version}\"" <<< "$metrics"
fi
echo "metrics ok"
# The first scan ran against the closed port: the scanner must still run.
sleep 3
test "$(docker inspect -f '{{.State.Running}}' "$scanner")" = true
wait_healthy "$scanner" http://127.0.0.1:8080/health > /dev/null

step "the GUI starts on the scanner's volume and answers /health"
gui="$("${start[@]}" "${read_only[@]}" --volumes-from "$scanner" "${app_env[@]}" -e PORT=8081 \
  "$image" uvicorn src.gui:app --host 0.0.0.0 --port 8081 --no-server-header --ws-max-size 65536)"
containers+=("$gui")
health="$(wait_healthy "$gui" http://127.0.0.1:8081/health)"
printf '%s\n' "$health"
# --no-server-header: the GUI does not announce its server software.
server="$(sed -n 2p <<< "$health")"
if [ "$server" != "-" ]; then
  echo "the GUI sends a Server header: $server" >&2
  exit 1
fi
# /api/me tells an anonymous caller that it is not logged in.
me="$(probe "$gui" http://127.0.0.1:8081/api/me)"
echo "GET /api/me -> ${me%%$'\n'*}"
test "${me%%$'\n'*}" = 200
grep -q '"authenticated":false' <<< "$me"

echo
echo "smoke test passed: $image${platform:+ ($platform)}"
