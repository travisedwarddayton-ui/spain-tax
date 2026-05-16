# ──────────────────────────────────────────────────────────────────────
# Single-container deliverable.
#
# Multi-stage:
#   - stage 1 (wheel)   : build the spain_tax wheel
#   - stage 2 (venv)    : create a self-contained venv with the wheel + uvicorn
#   - stage 3 (runtime) : falkordb image + baked dump.rdb + the venv
#
# The corpus crawl does NOT run inside docker build. It's a multi-day
# rate-limited process that lives on the workbench. Build is seconds:
# we just COPY the BGSAVE'd dump.rdb into the image.
# ──────────────────────────────────────────────────────────────────────

# ── stage 1: app wheel ───────────────────────────────────────────────
FROM python:3.12-slim AS wheel
WORKDIR /build
COPY pyproject.toml ./
COPY src/ src/
RUN pip install --no-cache-dir build && python -m build --wheel

# ── stage 2: portable venv with runtime deps ────────────────────────
# Bundling Python in the venv via `--copies` produces an /opt/venv tree
# that's portable to any Debian-glibc image (the falkordb runtime is
# Debian trixie, glibc-compatible with python:3.12-slim's bookworm
# base — we'll layer python from a sidecar bin dir if absent).
FROM python:3.12-slim AS venv
COPY --from=wheel /build/dist/*.whl /tmp/
RUN python -m venv --copies /opt/venv
ENV PATH=/opt/venv/bin:$PATH
RUN pip install --no-cache-dir 'uvicorn[standard]' /tmp/*.whl

# ── stage 3: runtime — FalkorDB + app + baked corpus ─────────────────
FROM falkordb/falkordb:latest

# Bring in the venv plus the entire CPython /usr/local tree.
# The venv's `python` binary uses sys.prefix=/usr/local to locate the stdlib
# (`encodings`, `os`, etc.) — copying just /opt/venv leaves the binary
# stranded without `import encodings`. Copying /usr/local in full makes
# the runtime fully self-contained (no apt needed in this layer).
COPY --from=venv /usr/local /usr/local
COPY --from=venv /opt/venv  /opt/venv

# Baked corpus snapshot (produced by `python -m spain_tax.scripts.snapshot_corpus`)
COPY snapshot/dump.rdb /var/lib/falkordb/data/dump.rdb
COPY snapshot/manifest.json /opt/spain-tax/manifest.json

# Runtime config — defaults are loopback; override via -e at run time.
ENV PATH=/opt/venv/bin:$PATH \
    LD_LIBRARY_PATH=/usr/local/lib:${LD_LIBRARY_PATH:-} \
    SYNTH_BASE_URL=http://host.docker.internal:8080/v1 \
    SYNTH_MODEL=qwen3.6-27b \
    FALKOR_HOST=127.0.0.1 \
    FALKOR_PORT=6379

EXPOSE 6379 8080

# Entrypoint: FalkorDB on :6379, FastAPI (uvicorn) on :8080
COPY src/spain_tax/scripts/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
