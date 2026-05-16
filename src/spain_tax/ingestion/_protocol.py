"""IngestionAdapter protocol — for per-tenant fact sources."""

from __future__ import annotations
from typing import Protocol, AsyncIterable, runtime_checkable

from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer


@runtime_checkable
class IngestionAdapter(Protocol):
    """One adapter per fact source.

    Implementations:
      - holded (v1.1 — bridge service path; in this repo as a stub)
      - manual (always present — accepts JSON via /facts/ingest)
      - bank_feed (v2 — PSD2 / openbanking)
      - xero, quipu, sage, contasimple (longer term)

    Multi-tenancy is enforced by the API layer: every method receives a
    taxpayer_id and the adapter must never write outside that tenant's graph.
    """

    source_id: str            # FactSource enum value
    parser_version: str

    async def authenticate(self, taxpayer_id: str, credentials: dict) -> dict:
        """Return an opaque session blob the adapter uses for subsequent calls.

        For OAuth sources, this triggers the token exchange. The blob is
        encrypted at rest in the per-tenant secrets store.
        """
        ...

    async def sync(
        self,
        taxpayer: Taxpayer,
        session: dict,
        period_year: int,
        period_quarter: int | None = None,
    ) -> AsyncIterable[TaxpayerFact]:
        """Yield :TaxpayerFact instances for the requested period.

        Adapter is responsible for:
          - paginating source API
          - mapping source schema → TaxpayerFact fields (esp. pgc_account)
          - setting external_id deterministically so re-sync is idempotent
          - NOT setting classified_as (that's the optimisation graph's job)
        """
        ...

    async def webhook(
        self,
        taxpayer_id: str,
        payload: dict,
    ) -> AsyncIterable[TaxpayerFact]:
        """Process a push notification from the source (if supported).

        Only Holded + bank-feed adapters implement this; manual returns empty.
        """
        ...
