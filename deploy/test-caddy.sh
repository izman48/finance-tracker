#!/usr/bin/env bash
# Checks the production Caddyfile with the real Caddy image, so a config that
# Caddy would reject can never reach the auto-deploy. Covers the optional
# extra static sites folder (see DEPLOY.md): empty, absent, the documented
# example, a broken site file (which must fail), and the headers a site gets
# from the shared `static_site` snippet when actually served.
# Usage: ./deploy/test-caddy.sh   (needs Docker; CI runs it in test.yml)
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# Same image the production Caddy is built from, so the two can't drift.
IMAGE="$(sed -n 's/^FROM \(caddy:[^ ]*\).*/\1/p' "$REPO_ROOT/deploy/ui.Dockerfile")"
[ -n "$IMAGE" ] || { echo "FAIL: no caddy base image in deploy/ui.Dockerfile" >&2; exit 1; }
CADDYFILE="$REPO_ROOT/deploy/Caddyfile"
EXAMPLE_DIR="$REPO_ROOT/docs/extra-sites"
TMP="$(mktemp -d)"
CONTAINER="caddy-test-$$"
cleanup() { docker rm -f "$CONTAINER" >/dev/null 2>&1 || true; rm -rf "$TMP"; }
trap cleanup EXIT

failures=0
pass() { echo "ok   - $1"; }
fail() { echo "FAIL - $1" >&2; failures=$((failures + 1)); }

# caddy <sites-dir|""> <caddy args...> — runs the Caddy CLI against the real
# Caddyfile, with the sites folder mounted read-only where prod mounts it.
caddy() {
  local sites="$1"; shift
  local mount=()
  [ -n "$sites" ] && mount=(-v "$sites:/sites:ro")
  docker run --rm -e DOMAIN=nilu.test -v "$CADDYFILE:/etc/caddy/Caddyfile:ro" \
    ${mount[@]+"${mount[@]}"} "$IMAGE" caddy "$@" --config /etc/caddy/Caddyfile 2>&1
}
validates() { caddy "$1" validate >/dev/null; }
adapted() { caddy "$1" adapt; }

docker pull -q "$IMAGE" >/dev/null

# --- Compose wiring -----------------------------------------------------------
# The sites folder must be mounted read-only at /sites, from ~/sites by default
# (outside the rsync --delete target) or from SITES_DIR when set.

# sites_mount [SITES_DIR] — the caddy service's /sites mount as "<source> <read_only>".
sites_mount() {
  env -u SITES_DIR ${1:+SITES_DIR="$1"} \
    DOMAIN=x POSTGRES_USER=x POSTGRES_PASSWORD=x SECRET_KEY=x ENCRYPTION_KEY=x \
    TRUELAYER_CLIENT_ID= TRUELAYER_CLIENT_SECRET= \
    docker compose -f "$REPO_ROOT/docker-compose.prod.yml" --env-file /dev/null config --format json \
    | python3 -c '
import json, sys
vols = json.load(sys.stdin)["services"]["caddy"].get("volumes", [])
print(*[v["source"] + " " + str(v.get("read_only", False)) for v in vols if v["target"] == "/sites"])'
}
got="$(sites_mount)"
[ "$got" = "$HOME/sites True" ] \
  && pass "sites folder defaults to ~/sites, read-only" || fail "default sites mount: '$got'"
got="$(sites_mount /srv/other-sites)"
[ "$got" = "/srv/other-sites True" ] \
  && pass "SITES_DIR overrides the sites folder" || fail "SITES_DIR sites mount: '$got'"

# --- Config validation -------------------------------------------------------

mkdir -p "$TMP/empty"
validates "$TMP/empty" && pass "valid with an empty sites folder" || fail "invalid with an empty sites folder"
validates "" && pass "valid with no sites folder mounted" || fail "invalid with no sites folder mounted"

hosts="$(adapted "$TMP/empty" | grep -o '"host":\[[^]]*\]' | sort -u)"
[ "$hosts" = '"host":["nilu.test"]' ] \
  && pass "empty sites folder serves only the main domain" \
  || fail "empty sites folder changed the served hosts: $hosts"

cp -R "$EXAMPLE_DIR" "$TMP/example"
validates "$TMP/example" && pass "valid with the documented example site" || fail "invalid with the documented example site"
adapted "$TMP/example" | grep -q '"host":\["example.com"\]' \
  && pass "example site's host is served" || fail "example site's host missing from config"

# Self-test: the check must catch a broken site file, or the passes above mean nothing.
mkdir -p "$TMP/broken" && echo 'broken.example.com { not_a_directive }' > "$TMP/broken/broken.caddy"
validates "$TMP/broken" && fail "a broken site file was accepted" || pass "a broken site file is rejected"

# --- Behaviour of a served site ---------------------------------------------
# Serve the example's content on plain HTTP inside the container (no ACME, no
# host ports) through the same snippet, and inspect real responses.

mkdir -p "$TMP/live" && cp -R "$EXAMPLE_DIR/example" "$TMP/live/example"
mkdir -p "$TMP/live/example/no-index" && echo x > "$TMP/live/example/no-index/file.txt"
echo secret > "$TMP/live/example/.hidden"
cat > "$TMP/live/probe.caddy" <<'EOF'
http://probe.test:8081 {
	import static_site example
}
http://indexed.test:8081 {
	import static_site example
	header X-Robots-Tag "all"
}
http://apex.test:8081 {
	import static_site example
	header Strict-Transport-Security "max-age=31536000"
}
EOF
# The CSP override documented (commented out) in the example, used verbatim.
CSP_OVERRIDE="$(sed -n 's/^[[:space:]]*# *\(header Content-Security-Policy .*\)$/\1/p' "$EXAMPLE_DIR/example.caddy")"
[ -n "$CSP_OVERRIDE" ] || fail "example.caddy documents no CSP override line"
printf 'http://inline.test:8081 {\n\timport static_site example\n\t%s\n}\n' "$CSP_OVERRIDE" >> "$TMP/live/probe.caddy"

docker run -d --name "$CONTAINER" -e DOMAIN=localhost \
  -v "$CADDYFILE:/etc/caddy/Caddyfile:ro" -v "$TMP/live:/sites:ro" "$IMAGE" >/dev/null

# headers <host> <path> [extra header lines] — response status line and headers.
# Raw HTTP over nc: busybox wget prints no headers for error responses, which
# would make every assertion about a 404 vacuous.
headers() {
  local host="$1" path="$2"; shift 2
  local request="GET $path HTTP/1.1\r\nHost: $host\r\nConnection: close\r\n"
  for extra in "$@"; do request="$request$extra\r\n"; done
  docker exec "$CONTAINER" sh -c "printf '$request\r\n' | nc 127.0.0.1 8081" 2>&1 \
    | LC_ALL=C sed '/^\r*$/q' | tr -d '\r' || true
}
for _ in $(seq 1 30); do headers probe.test / | grep -q 'HTTP/1.1 200' && break; sleep 0.5; done

page="$(headers probe.test /)"
expect_header() { # <description> <regex>
  echo "$page" | grep -qiE "$2" && pass "$1" || fail "$1 (got: $(echo "$page" | tr '\n' ' '))"
}
expect_header "page is served"                 'HTTP/1.1 200'
expect_header "HSTS"                           'Strict-Transport-Security: max-age=[0-9]+'
expect_header "nosniff"                        'X-Content-Type-Options: nosniff'
expect_header "frame denial"                   'X-Frame-Options: DENY'
expect_header "Referrer-Policy"                'Referrer-Policy: strict-origin-when-cross-origin'
expect_header "Permissions-Policy"             'Permissions-Policy: .*camera=\(\)'
expect_header "CSP defaults to self"           "Content-Security-Policy: default-src 'self'"
expect_header "CSP forbids framing"            "Content-Security-Policy: .*frame-ancestors 'none'"
expect_header "CSP forbids form posts"         "Content-Security-Policy: .*form-action 'none'"
expect_header "CSP allows Google Fonts CSS"    'Content-Security-Policy: .*style-src [^;]*https://fonts.googleapis.com'
expect_header "CSP allows Google Fonts files"  'Content-Security-Policy: .*font-src [^;]*https://fonts.gstatic.com'
expect_header "not indexed by default"         'X-Robots-Tag: noindex'
expect_header "HTML is revalidated"            'Cache-Control: no-cache'

page="$(headers indexed.test /)"
expect_header "X-Robots-Tag can be overridden" 'X-Robots-Tag: all'

page="$(headers apex.test /)"
if echo "$page" | grep -q 'Strict-Transport-Security: max-age=31536000$' \
  && [ "$(echo "$page" | grep -ci 'Strict-Transport-Security:')" = 1 ]; then
  pass "HSTS can drop includeSubDomains for an apex domain"
else
  fail "HSTS override (got: $(echo "$page" | grep -i 'Strict-Transport' | tr '\n' ' '))"
fi

page="$(headers inline.test /)"
expect_header "CSP override allows inline"     "Content-Security-Policy: .*script-src 'self' 'unsafe-inline'"
expect_header "CSP override keeps framing ban" "Content-Security-Policy: .*frame-ancestors 'none'"
expect_header "CSP override keeps form ban"    "Content-Security-Policy: .*form-action 'none'"
csp_count="$(echo "$page" | grep -ci 'Content-Security-Policy:' || true)"
[ "$csp_count" = 1 ] && pass "CSP override sends one CSP header" || fail "CSP override sent $csp_count CSP headers"

page="$(headers probe.test /style.css)"
expect_header "assets are cached"              'Cache-Control: public, max-age=[1-9]'
page="$(headers probe.test /not-uploaded-yet.css)"
if echo "$page" | grep -q 'HTTP/1.1 404' && ! echo "$page" | grep -qi 'Cache-Control:.*max-age'; then
  pass "404s are not cached"
else
  fail "404s are not cached (got: $(echo "$page" | tr '\n' ' '))"
fi

page="$(headers probe.test / 'Accept-Encoding: gzip')"
expect_header "gzip"                           'Content-Encoding: gzip'
page="$(headers probe.test / 'Accept-Encoding: zstd')"
expect_header "zstd"                           'Content-Encoding: zstd'

page="$(headers probe.test /no-index/)"
expect_header "no directory listing"           'HTTP/1.1 404'
page="$(headers probe.test /.hidden)"
expect_header "dotfiles are not served"        'HTTP/1.1 404'

# --- Reload (the zero-downtime step DEPLOY.md documents) ----------------------

reload() { docker exec "$CONTAINER" caddy reload --config /etc/caddy/Caddyfile >/dev/null 2>&1; }
printf 'http://added.test:8081 {\n\timport static_site example\n}\n' > "$TMP/live/added.caddy"
reload && pass "reload succeeds after adding a site" || fail "reload failed after adding a site"
page="$(headers added.test /)"
expect_header "added site is served after reload" 'HTTP/1.1 200'

echo 'broken.test { not_a_directive }' > "$TMP/live/broken.caddy"
reload && fail "reload accepted a broken site file" || pass "reload rejects a broken site file"
page="$(headers probe.test /)"
expect_header "running sites keep serving after a rejected reload" 'HTTP/1.1 200'

# --- Request body cap (T-08-19) ---------------------------------------------
# The API and the MCP server must never buffer an unbounded body: Starlette
# ignores its form limits for urlencoded bodies (PYSEC-2026-249), and
# /auth/login and /oauth/token take them unauthenticated. Caddy caps both at
# 1 MB. Real upstreams stand in for api:8000 and mcp:8001 on a private
# network, so a body under the cap gets through (200) and one over it is
# refused by Caddy (413) before reaching them.

NET="caddy-test-net-$$"
UPSTREAMS=(caddy-test-api-$$ caddy-test-mcp-$$)
APP="caddy-test-app-$$"
cleanup_cap() {
  docker rm -f "$APP" "${UPSTREAMS[@]}" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
trap 'cleanup_cap; cleanup' EXIT
docker network create "$NET" >/dev/null
# Upstreams that read the whole body, as uvicorn does for a form, then answer
# 200: the cap only bites while a body is being read.
UPSTREAM_IMAGE="python:3.12-alpine"
# Each POST logs "<path> <body bytes received>", even when the connection is
# cut mid-body, so the cap can be checked from the upstream's side.
UPSTREAM_PY='
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        got = 0
        try:
            if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
                while True:  # read every chunk, as uvicorn does
                    size = int(self.rfile.readline().split(b";")[0], 16)
                    got += len(self.rfile.read(size + 2)) - 2
                    if size == 0:
                        break
            else:
                got = len(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
        finally:
            print(self.path, max(got, 0), flush=True)
http.server.ThreadingHTTPServer(("", int(sys.argv[1])), H).serve_forever()'
docker pull -q "$UPSTREAM_IMAGE" >/dev/null
docker run -d --name "${UPSTREAMS[0]}" --network "$NET" --network-alias api "$UPSTREAM_IMAGE" \
  python -c "$UPSTREAM_PY" 8000 >/dev/null
docker run -d --name "${UPSTREAMS[1]}" --network "$NET" --network-alias mcp "$UPSTREAM_IMAGE" \
  python -c "$UPSTREAM_PY" 8001 >/dev/null
docker run -d --name "$APP" --network "$NET" -e DOMAIN=http://app.test:8082 \
  -v "$CADDYFILE:/etc/caddy/Caddyfile:ro" "$IMAGE" >/dev/null

# post_status <path> <body bytes> — status line of a urlencoded POST of that size.
# (stdin stays open a moment after the body: busybox nc closes the connection
# at EOF, which Caddy would log as the client giving up, 499.)
post_status() {
  docker exec "$APP" sh -c "
    head -c $2 /dev/zero | tr '\\0' a > /tmp/body
    { printf 'POST $1 HTTP/1.1\\r\\nHost: app.test\\r\\nContent-Type: application/x-www-form-urlencoded\\r\\nContent-Length: $2\\r\\nConnection: close\\r\\n\\r\\n'; cat /tmp/body; sleep 3; } \\
      | nc 127.0.0.1 8082 | head -n 1" 2>/dev/null | tr -d '\r'
}
for _ in $(seq 1 30); do post_status /api/v1/auth/login 10 | grep -q 'HTTP/1.1 200' && break; sleep 0.5; done

# --- App files ----------------------------------------------------------------
# Each page's code is its own file, named by content hash. A tab left open
# across a deploy asks for one that is gone: that 404 must not be cached, or
# the file stays missing for that browser if a rollback brings it back.
docker exec "$APP" sh -c 'mkdir -p /srv/assets && echo x > /srv/assets/page-abc.js && echo "<div id=root>" > /srv/index.html'
app_headers() {
  docker exec "$APP" sh -c "printf 'GET $1 HTTP/1.1\r\nHost: app.test\r\nConnection: close\r\n\r\n' | nc 127.0.0.1 8082" 2>&1 \
    | LC_ALL=C sed '/^\r*$/q' | tr -d '\r' || true
}
page="$(app_headers /assets/page-abc.js)"
expect_header "app files are cached for good"  'Cache-Control: public, max-age=31536000, immutable'
page="$(app_headers /assets/page-gone.js)"
expect_header "a missing app file is a 404"    'HTTP/1.1 404'
expect_header "nosniff on a missing app file"  'X-Content-Type-Options: nosniff'
echo "$page" | grep -qi 'Cache-Control:.*max-age' \
  && fail "a missing app file's 404 is cached (got: $(echo "$page" | tr '\n' ' '))" || pass "a missing app file's 404 is not cached"
for path in /login /callback /r/ABC123 /reset-password /oauth/authorize; do
  page="$(app_headers "$path")"
  expect_header "$path serves the app, revalidated" 'Cache-Control: no-cache'
done

# post_chunked_status <path> <chunks of 64 KiB> — the same, but with
# Transfer-Encoding: chunked and no Content-Length (sec and eng-b on #118: the
# cap must hold when the size isn't declared up front).
post_chunked_status() {
  docker exec "$APP" sh -c "
    head -c 65536 /dev/zero | tr '\\0' a > /tmp/chunk
    {
      printf 'POST $1 HTTP/1.1\\r\\nHost: app.test\\r\\nContent-Type: application/x-www-form-urlencoded\\r\\nTransfer-Encoding: chunked\\r\\nConnection: close\\r\\n\\r\\n'
      i=0; while [ \$i -lt $2 ]; do printf '10000\\r\\n'; cat /tmp/chunk; printf '\\r\\n'; i=\$((i + 1)); done
      printf '0\\r\\n\\r\\n'; sleep 3
    } | nc 127.0.0.1 8082 | head -n 1" 2>/dev/null | tr -d '\r'
}

MB=1048576
CAP=1000000  # Caddy's "1MB"
# upstream_max <path>: the most body bytes the upstream received for <path>.
upstream_max() {
  local up="${UPSTREAMS[0]}"; [ "$1" = /mcp ] && up="${UPSTREAMS[1]}"
  docker logs "$up" 2>/dev/null | awk -v p="$1" '$1 == p && $2 > m { m = $2 } END { print m + 0 }'
}
# refused <path> <status line>: the cap held. Either Caddy answered 413, or it
# cut the connection while the client was still sending (curl/nc then see an
# empty reply; a CI flake on #156): then the real property is checked instead,
# that the upstream never received more than the cap.
refused() {
  [ "$2" = "HTTP/1.1 413 Request Entity Too Large" ] && return 0
  [ -z "$2" ] && [ "$(upstream_max "$1")" -le "$CAP" ]
}
for path in /api/v1/auth/login /api/v1/oauth/token /mcp; do
  got="$(post_status "$path" $((2 * MB)))"
  refused "$path" "$got" \
    && pass "a 2 MB POST to $path is refused (413, or cut with ≤ 1 MB upstream)" || fail "2 MB POST to $path (got: '$got', upstream max $(upstream_max "$path"))"
done
for path in /api/v1/auth/login /mcp; do
  got="$(post_chunked_status "$path" 32)"
  refused "$path" "$got" \
    && pass "a 2 MiB chunked POST to $path is refused (413, or cut with ≤ 1 MB upstream)" || fail "2 MiB chunked POST to $path (got: '$got', upstream max $(upstream_max "$path"))"
done
got="$(post_chunked_status /api/v1/rules/packs/bulk 4)"
[ "$got" = "HTTP/1.1 200 OK" ] \
  && pass "a 256 KiB chunked body still reaches the API" || fail "256 KiB chunked body (got: '$got')"
# The largest legitimate body (a 200-rule bulk pack, worst case escaping, see
# the PR) is well under the cap; a body just under it still gets through.
# (Caddy's "1MB" is 1,000,000 bytes.)
got="$(post_status /api/v1/rules/packs/bulk 900000)"
[ "$got" = "HTTP/1.1 200 OK" ] \
  && pass "a 900 kB body still reaches the API" || fail "900 kB body (got: '$got')"
cleanup_cap

# --- Pre-deploy check (deploy/preflight-sites.sh, run by deploy.sh before `up`) ---
# Mirrors the server: HOME is $SERVER, the repo copy (deploy/, the prod compose
# file and a fake .env.production) is ~/finance-tracker, the sites sit beside it.

SERVER="$TMP/server" && DEPLOYED="$SERVER/finance-tracker" && mkdir -p "$DEPLOYED"
DOCKER_CLI_CONFIG="${DOCKER_CONFIG:-$HOME/.docker}"  # docker's context, before HOME moves
cp -R "$REPO_ROOT/deploy" "$DEPLOYED/deploy" && cp "$REPO_ROOT/docker-compose.prod.yml" "$DEPLOYED/"
# preflight_env <SITES_DIR line exactly as written in .env.production> — runs
# the check quietly and returns its status.
preflight_env() {
  printf 'DOMAIN=nilu.test\nPOSTGRES_USER=x\nPOSTGRES_PASSWORD=x\nSECRET_KEY=x\nENCRYPTION_KEY=x\n%s\n' "$1" \
    > "$DEPLOYED/.env.production"
  (cd "$DEPLOYED" && HOME="$SERVER" DOCKER_CONFIG="$DOCKER_CLI_CONFIG" \
    ./deploy/preflight-sites.sh >/dev/null 2>&1)
}
# preflight [SITES_DIR value] — the same, with a plain SITES_DIR=<value> line.
preflight() { preflight_env "${1:+SITES_DIR=$1}"; }
preflight && [ -d "$SERVER/sites" ] \
  && pass "preflight creates a missing default ~/sites and passes empty" || fail "preflight with the default folder"
preflight "$SERVER/custom" && [ -d "$SERVER/custom" ] \
  && pass "preflight creates a missing SITES_DIR" || fail "preflight with SITES_DIR"
cp -R "$EXAMPLE_DIR/." "$SERVER/custom/"
preflight "$SERVER/custom" && pass "preflight passes the example site" || fail "preflight rejected the example site"
echo 'broken.example.com { not_a_directive }' > "$SERVER/custom/broken.caddy"
preflight "$SERVER/custom" && fail "preflight accepted a broken site file" || pass "preflight rejects a broken site file"
rm "$SERVER/custom/broken.caddy"
printf 'nilu.test {\n\timport static_site example\n}\n' > "$SERVER/custom/hijack.caddy"
preflight "$SERVER/custom" && fail "preflight accepted a site redefining DOMAIN" \
  || pass "preflight rejects a site redefining the app's domain"
rm "$SERVER/custom/hijack.caddy"
# Caddy follows symlinks, so a link in a site folder could serve anything in
# the container, such as nilu.'s TLS keys under /data.
ln -s /data "$SERVER/custom/example/keys"
preflight "$SERVER/custom" && fail "preflight accepted a symlink in a site folder" \
  || pass "preflight rejects a symlink in a site folder"
rm "$SERVER/custom/example/keys"
ln -s "$SERVER/custom/example.caddy" "$SERVER/custom/linked.caddy"
preflight "$SERVER/custom" && fail "preflight accepted a symlinked site file" \
  || pass "preflight rejects a symlinked site file"
rm "$SERVER/custom/linked.caddy"
preflight "$SERVER/custom" && pass "preflight passes again once the links are gone" \
  || fail "preflight still fails after removing the links"

# The preflight must check the folder compose actually mounts, which expands
# variables and quotes in .env.production. A broken file there must be caught.
preflight '${HOME}/fresh' && [ -d "$SERVER/fresh" ] \
  && pass "preflight creates SITES_DIR=\${HOME}/fresh where compose will mount it" \
  || fail "preflight with SITES_DIR=\${HOME}/fresh"
mkdir -p "$SERVER/x" && echo 'broken.example.com { nope }' > "$SERVER/x/broken.caddy"
preflight '${HOME}/x' && fail "preflight missed a broken file in SITES_DIR=\${HOME}/x" \
  || pass "preflight checks SITES_DIR with variables expanded as compose does"
mkdir -p "$SERVER/with space" && cp -R "$EXAMPLE_DIR/." "$SERVER/with space/"
preflight "\"$SERVER/with space\"" && pass "preflight passes a SITES_DIR containing a space" \
  || fail "preflight with a SITES_DIR containing a space"
echo 'broken.example.com { nope }' > "$SERVER/with space/broken.caddy"
preflight "\"$SERVER/with space\"" && fail "preflight missed a broken file in a SITES_DIR with a space" \
  || pass "preflight checks a SITES_DIR containing a space"
# Other .env syntax compose accepts: an export prefix, an inline comment.
mkdir -p "$SERVER/linked" && ln -s /data "$SERVER/linked/keys"
preflight_env "export SITES_DIR=$SERVER/linked" && fail "preflight missed a symlink under 'export SITES_DIR='" \
  || pass "preflight checks an 'export SITES_DIR=' folder"
preflight_env "SITES_DIR=$SERVER/linked # extra sites" && fail "preflight missed a symlink under an inline comment" \
  || pass "preflight checks a SITES_DIR with an inline comment"
preflight 'relative/sites' && fail "preflight accepted a relative SITES_DIR" \
  || pass "preflight refuses a relative SITES_DIR"
preflight './sites' && fail "preflight accepted a SITES_DIR inside the repo folder" \
  || pass "preflight refuses a SITES_DIR inside the repo folder (rsync --delete wipes it)"

# deploy.sh must run the check, and only bring the stack up if it passes:
# preflight-sites.sh, then any other ./deploy/*.sh steps, then compose up, all
# in one && chain (a `;` anywhere between them would let up run regardless).
gates_up() {
  grep -qE '\./deploy/preflight-sites\.sh &&[[:space:]]*(\./deploy/[a-z-]+\.sh &&[[:space:]]*)*(docker compose [^&;]*|\./deploy/compose-prod\.sh) up '
}
deploy_cmd="$(tr -d '\n\\' < "$REPO_ROOT/deploy/deploy.sh")"
echo "$deploy_cmd" | gates_up \
  && pass "deploy.sh validates sites before compose up" || fail "deploy.sh does not gate compose up on preflight-sites.sh"
echo "$deploy_cmd" | grep -qE '\./deploy/pre-migration-dump\.sh &&[[:space:]]*(\./deploy/[a-z-]+\.sh &&[[:space:]]*)*(docker compose [^&;]*|\./deploy/compose-prod\.sh) up ' \
  && pass "deploy.sh dumps before a migrating compose up" || fail "deploy.sh does not gate compose up on pre-migration-dump.sh"
# Self-test: the gate check must reject a chain broken by `;`.
echo './deploy/preflight-sites.sh && ./deploy/pre-migration-dump.sh ; docker compose -f x up -d' | gates_up \
  && fail "gate check accepted a ';' before compose up" || pass "gate check rejects a ';' before compose up"
echo './deploy/preflight-sites.sh && ./deploy/preflight-apps-edge.sh ; ./deploy/compose-prod.sh up -d' | gates_up \
  && fail "gate check accepted a ';' before compose-prod.sh up" || pass "gate check rejects a ';' before compose-prod.sh up"
echo './deploy/preflight-sites.sh ; docker compose -f x up -d' | gates_up \
  && fail "gate check accepted preflight ';' up" || pass "gate check rejects preflight ';' up"

if [ "$failures" -gt 0 ]; then
  echo "$failures Caddy check(s) failed" >&2
  exit 1
fi
echo "All Caddy checks passed"
