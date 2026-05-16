"""Adapter protocol — the contract every channel adapter satisfies.

The discipline that makes ~25 heterogeneous channels tractable.
"""

from __future__ import annotations
from typing import Protocol, AsyncIterable, runtime_checkable

from spain_tax.schema.norm import Norm


@runtime_checkable
class Adapter(Protocol):
    """One adapter per publication channel.

    Adapters are *pure* given (channel_cfg, fetch_fn): no side effects beyond
    yielding URLs and parsed Norm objects. Persistence (GCS, FalkorDB) is the
    caller's job — the channel graph + doc graph wire those in.
    """

    channel_id: str
    parser_version: str   # bumped when LLM-assisted repair generates a new selector

    async def seeds(self) -> AsyncIterable[str]:
        """Entry-point URLs (sumarios, search front pages, sitemaps).

        Channel graph dispatches these into the fetcher pool to obtain the
        first batch of listings.
        """
        ...

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Extract document URLs from a listing/index page.

        Yields URLs (strings). Pagination is handled by yielding next-page
        URLs alongside doc URLs — channel graph dedups + queues both.
        """
        ...

    async def parse_doc(self, raw: bytes, source_url: str, content_type: str) -> Norm:
        """Convert raw bytes (HTML/PDF/XML) to a canonical Norm.

        Should raise `AdapterParseError` if the structure has drifted; the
        doc graph then routes through repair_parser_LLM.

        IMPORTANT: this method does NOT set classification/embedding fields.
        Those are filled by classify + embed_dual nodes downstream.
        """
        ...

    def doc_id(self, source_url: str, parsed: dict) -> str:
        """Build the canonical_id from a fetched document.

        Canonical_ids are deterministic: the same (source_url, parsed) always
        produces the same id. Non-determinism here breaks idempotent MERGE.
        """
        ...


class AdapterParseError(Exception):
    """Raised when the doc structure no longer matches the parser's assumptions.

    Triggers the doc graph's repair_parser_LLM loop. After 2 failed repairs
    the doc graph interrupts for HITL.
    """

    def __init__(self, channel_id: str, source_url: str, raw_excerpt: str, reason: str):
        super().__init__(f"[{channel_id}] parse failed for {source_url}: {reason}")
        self.channel_id = channel_id
        self.source_url = source_url
        self.raw_excerpt = raw_excerpt[:2000]
        self.reason = reason
