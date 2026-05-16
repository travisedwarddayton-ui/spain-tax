"""Per-tenant fact ingestion — distinct protocol from normativa adapters.

Fact adapters target taxpayer source systems (Holded, Xero, manual JSON,
bank feeds). They emit :TaxpayerFact subgraphs scoped by taxpayer_id into
the per-tenant FalkorDB graph.

Lifecycle is different from normativa adapters:
  - Per-tenant authentication (OAuth tokens, API keys per taxpayer)
  - Driven by webhook or scheduled sync, not crawl
  - Idempotent on (source, external_id) — re-syncing updates the existing
    fact node by source's canonical id
"""
