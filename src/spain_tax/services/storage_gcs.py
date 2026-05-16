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
from typing import Optional

# Lazy import — avoid loading google-cloud-storage at module import time.
_CLIENT = None
_BUCKET = None

BUCKET_NAME = os.environ.get("SPAIN_TAX_BUCKET", "spain-tax-corpus-eu")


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
    """sha256 + upload to raw/<sha>.<ext>. Returns (sha, gs_uri).

    Idempotent: if blob exists at the sha-keyed name, skip upload.
    """
    sha = _sha256_hex(raw)
    blob_name = f"raw/{sha}{ext_hint}"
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
    """Upload cleaned markdown to clean/<canonical_id>.md."""
    blob_name = f"clean/{canonical_id}.md"
    uri = f"gs://{BUCKET_NAME}/{blob_name}"

    def _upload():
        b = _bucket().blob(blob_name)
        b.upload_from_string(md.encode("utf-8"), content_type="text/markdown; charset=utf-8")
        return uri

    return await asyncio.to_thread(_upload)


async def append_manifest(run_id: str, line: dict) -> None:
    """Append a JSONL line to manifest/<run_id>.jsonl.

    GCS doesn't support true append; v1 does a small read-modify-write per call.
    For high call rates, switch to compose() with chunked appends.
    """
    import json
    blob_name = f"manifest/{run_id}.jsonl"
    new_line = (json.dumps(line) + "\n").encode("utf-8")

    def _append():
        b = _bucket().blob(blob_name)
        existing = b.download_as_bytes() if b.exists() else b""
        b.upload_from_string(existing + new_line, content_type="application/x-ndjson")

    await asyncio.to_thread(_append)


async def upload_parser_snapshot(channel: str, version: str, source: str) -> str:
    blob_name = f"parsers/{channel}/{version}.py"
    uri = f"gs://{BUCKET_NAME}/{blob_name}"

    def _upload():
        b = _bucket().blob(blob_name)
        b.upload_from_string(source.encode("utf-8"), content_type="text/x-python")
        return uri

    return await asyncio.to_thread(_upload)


async def get_blob_bytes(gs_uri: str) -> Optional[bytes]:
    """Read a blob back. Used by the runtime container if it needs the raw doc."""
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
