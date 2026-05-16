"""Holded ingestion — STUB.

In v1 of the deliverable, Holded ingestion lives as a separate bridge
service (own repo, own container) that pulls from Holded API and POSTs to
this corpus container's /facts/ingest endpoint. This stub exists so the
IngestionAdapter protocol is exercised and the schema mapping is documented
for the future bridge implementer.

Holded API:  https://developers.holded.com/reference
OAuth scopes needed: read:invoices, read:expenses, read:contacts, read:products
"""

from __future__ import annotations
from typing import AsyncIterable

from spain_tax.ingestion._protocol import IngestionAdapter
from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
from spain_tax.schema.enums import FactSource, FactKind


# Holded category → PGC account mapping (excerpt — full table in v1.1).
# Drives :Gasto.pgc_account on ingest, which lets the optimisation graph
# walk to the relevant ICAC consultas via [:CONTABLE_PARA].
HOLDED_CATEGORY_TO_PGC = {
    "office_supplies":      "629",   # gastos diversos
    "rent":                 "621",   # arrendamientos
    "utilities_electricity":"628",   # suministros
    "utilities_internet":   "629",
    "professional_services":"623",   # servicios profesionales independientes
    "marketing":            "627",   # publicidad
    "vehicle_fuel":         "628",
    "vehicle_maintenance":  "622",
    "travel":               "629",
    "meals":                "629",
    "training":             "649",
    # ... full mapping in v1.1
}


class HoldedAdapter:
    source_id = FactSource.HOLDED.value
    parser_version = "holded@0.1-stub"

    async def authenticate(self, taxpayer_id: str, credentials: dict) -> dict:
        # TODO: OAuth flow with Holded
        # Returns: {"access_token": ..., "refresh_token": ..., "expires_at": ...}
        raise NotImplementedError("Holded OAuth flow — implemented in bridge service")

    async def sync(
        self,
        taxpayer: Taxpayer,
        session: dict,
        period_year: int,
        period_quarter: int | None = None,
    ) -> AsyncIterable[TaxpayerFact]:
        # TODO: pull /api/invoicing/v1/documents/{type} for the period,
        # map each to a TaxpayerFact via HOLDED_CATEGORY_TO_PGC.
        if False:
            yield None  # type: ignore

    async def webhook(self, taxpayer_id: str, payload: dict) -> AsyncIterable[TaxpayerFact]:
        # TODO: parse Holded webhook payloads (events: doc.created, doc.updated)
        if False:
            yield None  # type: ignore
