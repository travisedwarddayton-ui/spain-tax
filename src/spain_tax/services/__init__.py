"""Side-effect services — what the graphs call into.

Each service is import-cheap and isolates one external dependency:
  falkor.py         — FalkorDB client + Cypher MERGE helpers
  storage_gcs.py    — gs://spain-tax-corpus-eu CAS + manifest
  embeddings.py     — Voyage law-2 + finance-2 client (int8 quantized)
  frontier.py       — Redis hot queue (in-flight URLs)
  browser_pool.py   — Playwright browser pool for JS channels
  llm_router.py     — in-container small LLM (router + parser repair + classify)
  llm_synth.py      — OpenAI-compatible client (BYO synth, default Qwen3.6)
  adapter_registry.py — channel_id → Adapter instance lookup
"""
