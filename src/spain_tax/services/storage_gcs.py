"""GCS storage — content-addressed raw + clean + manifest + parsers.

Bucket layout:
  gs://spain-tax-corpus-eu/raw/<sha256>.{html,pdf,xml,json}
  gs://spain-tax-corpus-eu/clean/<canonical_id>.md
  gs://spain-tax-corpus-eu/manifest/<run_id>.jsonl
  gs://spain-tax-corpus-eu/parsers/<channel>/<version>.py

Idempotent on sha — uploading the same bytes twice is a no-op.
"""

from __future__ import annotations
import asyncio
import hashlib
import os
from pathlib import Path
from typing import Optional

# Lazy import — avoid loading google-cloud-storage at module import time.
_CLIENT = None
_BUCKET = None

BUCKET_NAME = os.environ.get("SPAIN_TAX_BUCKET", "spain-tax-corpus-eu")

# ──────────────────────────────────────────────────────────────────────
# Local-disk content-addressed store (NVMe) — used when SPAIN_TAX_LOCAL_STORE
# is set. This is the workbench default while the GCS billing account on the
# owning project (dgtparser) is frozen: identical layout (raw/ clean/ manifest/
# parsers/), file:// URIs instead of gs://, same function signatures so every
# caller (doc_graph, boe adapter, pdf_indexer, build_ontology) is unchanged.
# Falls back to GCS when the env var is unset.
# ──────────────────────────────────────────────────────────────────────
LOCAL_STORE = os.environ.get("SPAIN_TAX_LOCAL_STORE", "").strip()


def _local_root() -> Path:
    root = Path(LOCAL_STORE)
    root.mkdir(parents=True, exist_ok=True)
    return root


def _bucket():
    global _CLIENT, _BUCKET
    if _BUCKET is None:
        from google.cloud import storage
        _CLIENT = storage.Client()
        _BUCKET = _CLIENT.bucket(BUCKET_NAME)
    return _BUCKET


def _sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


# ──────────────────────────────────────────────────────────────────────
async def upload_raw_cas(raw: bytes, ext_hint: str) -> tuple[str, str]:
    """sha256 + store at raw/<sha>.<ext>. Returns (sha, uri).

    Idempotent: if the object already exists at the sha-keyed name, skip write.
    """
    sha = _sha256_hex(raw)
    blob_name = f"raw/{sha}{ext_hint}"

    if LOCAL_STORE:
        # shard by first 2 hex chars to keep directories small
        def _write():
            p = _local_root() / "raw" / sha[:2] / f"{sha}{ext_hint}"
            uri = p.as_uri()
            if p.exists():
                return sha, uri
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(p.suffix + ".tmp")
            tmp.write_bytes(raw)
            tmp.replace(p)
            return sha, uri
        return await asyncio.to_thread(_write)

    uri = f"gs://{BUCKET_NAME}/{blob_name}"

    def _upload():
        b = _bucket().blob(blob_name)
        if b.exists():
            return sha, uri      # already there — content-addressed dedupe
        b.cache_control = "public, max-age=31536000, immutable"
        b.upload_from_string(raw, content_type=_ext_to_ct(ext_hint))
        return sha, uri

    return await asyncio.to_thread(_upload)


async def upload_clean_md(canonical_id: str, md: str) -> str:
    """Store cleaned markdown at clean/<canonical_id>.md."""
    blob_name = f"clean/{canonical_id}.md"

    if LOCAL_STORE:
        def _write():
            p = _local_root() / "clean" / f"{canonical_id}.md"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(md, encoding="utf-8")
            return p.as_uri()
        return await asyncio.to_thread(_write)

    uri = f"gs://{BUCKET_NAME}/{blob_name}"

    def _upload():
        b = _bucket().blob(blob_name)
        b.upload_from_string(md.encode("utf-8"), content_type="text/markdown; charset=utf-8")
        return uri

    return await asyncio.to_thread(_upload)


# Serialize manifest appends per-process — concurrent crawl tasks share one file.
_MANIFEST_LOCK = asyncio.Lock()


async def append_manifest(run_id: str, line: dict) -> None:
    """Append a JSONL line to manifest/<run_id>.jsonl."""
    import json
    new_line = (json.dumps(line) + "\n").encode("utf-8")

    if LOCAL_STORE:
        async with _MANIFEST_LOCK:
            def _append():
                p = _local_root() / "manifest" / f"{run_id}.jsonl"
                p.parent.mkdir(parents=True, exist_ok=True)
                with open(p, "ab") as f:
                    f.write(new_line)
            await asyncio.to_thread(_append)
        return

    blob_name = f"manifest/{run_id}.jsonl"

    def _gcs_append():
        b = _bucket().blob(blob_name)
        existing = b.download_as_bytes() if b.exists() else b""
        b.upload_from_string(existing + new_line, content_type="application/x-ndjson")

    await asyncio.to_thread(_gcs_append)


async def upload_parser_snapshot(channel: str, version: str, source: str) -> str:
    blob_name = f"parsers/{channel}/{version}.py"

    if LOCAL_STORE:
        def _write():
            p = _local_root() / "parsers" / channel / f"{version}.py"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(source, encoding="utf-8")
            return p.as_uri()
        return await asyncio.to_thread(_write)

    uri = f"gs://{BUCKET_NAME}/{blob_name}"

    def _upload():
        b = _bucket().blob(blob_name)
        b.upload_from_string(source.encode("utf-8"), content_type="text/x-python")
        return uri

    return await asyncio.to_thread(_upload)


async def get_blob_bytes(gs_uri: str) -> Optional[bytes]:
    """Read an object back. Handles both file:// (local NVMe) and gs:// URIs."""
    if gs_uri.startswith("file://"):
        from urllib.parse import urlparse, unquote
        path = Path(unquote(urlparse(gs_uri).path))

        def _read():
            return path.read_bytes() if path.exists() else None
        return await asyncio.to_thread(_read)

    if not gs_uri.startswith(f"gs://{BUCKET_NAME}/"):
        return None
    blob_name = gs_uri[len(f"gs://{BUCKET_NAME}/"):]

    def _get():
        b = _bucket().blob(blob_name)
        if not b.exists():
            return None
        return b.download_as_bytes()

    return await asyncio.to_thread(_get)


def _ext_to_ct(ext: str) -> str:
    return {
        ".html": "text/html; charset=utf-8",
        ".xml":  "application/xml; charset=utf-8",
        ".json": "application/json",
        ".pdf":  "application/pdf",
        ".md":   "text/markdown; charset=utf-8",
    }.get(ext, "application/octet-stream")
