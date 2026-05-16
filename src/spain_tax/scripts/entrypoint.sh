#!/bin/sh
# ──────────────────────────────────────────────────────────────────────
# Single-container entrypoint.
#
# Boots three processes in a strict order:
#   1. falkordb-server with the baked dump.rdb     (port 6379, internal)
#   2. FastAPI runtime (uvicorn)                    (port 8080, external)
#   3. MCP stdio server                             (port 8081, external)
#
# FalkorDB exits if dump.rdb is missing — this is intentional. The image
# is meant to ship pre-loaded; an empty corpus would silently degrade
# every downstream RAG query.
# ──────────────────────────────────────────────────────────────────────
set -eu

# ── 1. boot FalkorDB ─────────────────────────────────────────────────
# The falkordb image's CONFIG-default `dir` is /var/lib/falkordb/data —
# that's also where the bake step COPYs the snapshot dump.rdb.
DATA_DIR="${FALKOR_DATA_DIR:-/var/lib/falkordb/data}"
if [ ! -f "$DATA_DIR/dump.rdb" ]; then
  echo "FATAL: $DATA_DIR/dump.rdb missing — image was built without a corpus snapshot." >&2
  exit 1
fi

# Locate the FalkorDB module — the upstream image stores it under
# /var/lib/falkordb/bin/src/falkordb.so. Probe both the old (Alpine)
# and new (Debian) layouts.
MODULE=""
for cand in /var/lib/falkordb/bin/src/falkordb.so \
            /usr/lib/redis/modules/falkordb.so \
            /FalkorDB/bin/src/falkordb.so; do
  [ -f "$cand" ] && MODULE="$cand" && break
done
if [ -z "$MODULE" ]; then
  MODULE=$(find / -name 'falkordb.so' -type f 2>/dev/null | head -1)
fi
[ -z "$MODULE" ] && { echo "FATAL: falkordb.so not found in image" >&2; exit 1; }
echo "[entrypoint] FalkorDB module: $MODULE"

redis-server \
  --bind 0.0.0.0 \
  --port 6379 \
  --dir "$DATA_DIR" \
  --dbfilename dump.rdb \
  --daemonize yes \
  --loadmodule "$MODULE"

# Wait for FalkorDB to come up (≤ 10s).
for i in $(seq 1 20); do
  if redis-cli ping 2>/dev/null | grep -q PONG; then
    echo "[entrypoint] FalkorDB ready"; break
  fi
  sleep 0.5
done

# ── 2. FastAPI runtime ───────────────────────────────────────────────
# Uvicorn binds to all interfaces; the API surface is documented in
# spain_tax.runtime.api.
exec python -m uvicorn spain_tax.api.main:app \
  --host 0.0.0.0 \
  --port 8080 \
  --workers 2
