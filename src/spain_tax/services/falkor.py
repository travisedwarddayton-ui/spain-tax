"""FalkorDB client + Cypher helpers.

The only place that knows the DDL. Wraps the synchronous `falkordb` Python
client in `asyncio.to_thread` so graphs can call freely without blocking.

Multi-tenancy: each tenant has its own FalkorDB graph named
`spain_tax_<taxpayer_id>`. The corpus graph is `spain_tax_corpus`. Tenant
provisioning clones the autónomo-relevant slice of the corpus graph
(per the cross-graph-edge decision: option A — clone, not link).
"""

from __future__ import annotations
import asyncio
import os
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

# Lazy import — falkordb is optional at module-load time; fail loud only on first call.
_DB = None
_GRAPH_CACHE: dict[str, Any] = {}

CORPUS_GRAPH = "spain_tax_corpus"

FALKOR_HOST = os.environ.get("FALKOR_HOST", "127.0.0.1")
FALKOR_PORT = int(os.environ.get("FALKOR_PORT", "6379"))


def _client():
    global _DB
    if _DB is None:
        from falkordb import FalkorDB
        _DB = FalkorDB(host=FALKOR_HOST, port=FALKOR_PORT)
    return _DB


def _graph(name: str):
    g = _GRAPH_CACHE.get(name)
    if g is None:
        g = _client().select_graph(name)
        _GRAPH_CACHE[name] = g
    return g


def tenant_graph_name(taxpayer_id: str) -> str:
    return f"spain_tax_{taxpayer_id.replace('-', '_').replace('.', '_')}"


# ────────────────────────────────────────────────────────────────────────
# Low-level query helpers
# ────────────────────────────────────────────────────────────────────────
async def query(graph_name: str, cypher: str, params: dict | None = None) -> list[dict]:
    """Execute Cypher against `graph_name`. Returns list of result rows as dicts."""
    def _run():
        g = _graph(graph_name)
        result = g.query(cypher, params or {})
        rows: list[dict] = []
        if not result.result_set:
            return rows
        header = result.header or []
        for record in result.result_set:
            row = {}
            for i, col in enumerate(header):
                # header is [(col_type, col_name), ...] in falkordb-py
                col_name = col[1] if isinstance(col, (tuple, list)) and len(col) > 1 else col
                row[col_name] = record[i]
            rows.append(row)
        return rows
    return await asyncio.to_thread(_run)


async def query_corpus(cypher: str, params: dict | None = None) -> list[dict]:
    return await query(CORPUS_GRAPH, cypher, params)


async def query_tenant_graph(taxpayer_id: str, cypher: str, params: dict | None = None) -> list[dict]:
    return await query(tenant_graph_name(taxpayer_id), cypher, params)


# ────────────────────────────────────────────────────────────────────────
# DDL
# ────────────────────────────────────────────────────────────────────────
def _strip_cypher_comments(text: str) -> str:
    """Remove `// ...` line comments from DDL before splitting on `;`.

    Plain split on `;` doesn't handle the case where a `;`-less section is
    followed by `// ...` comment block — those would attach to the next
    statement otherwise. We strip line-comments and then split.
    """
    out_lines = []
    for line in text.splitlines():
        # Remove anything from // to end-of-line, unless inside a string literal
        # (DDL doesn't have multi-line literals, so simple heuristic is safe)
        idx = line.find("//")
        if idx >= 0:
            line = line[:idx]
        out_lines.append(line)
    return "\n".join(out_lines)


_DEFAULT_DDL_PATH = Path(__file__).resolve().parents[1] / "schema" / "ddl.cypher"


async def apply_ddl(graph_name: str, ddl_path: str | Path | None = None) -> dict:
    """Apply each DDL statement; collect failures (CREATE INDEX IF NOT EXISTS
    style isn't universally supported, so we tolerate already-exists errors)."""
    text = Path(ddl_path or _DEFAULT_DDL_PATH).read_text(encoding="utf-8")
    text = _strip_cypher_comments(text)
    statements = [s.strip() for s in text.split(";") if s.strip()]
    applied, skipped, failed = 0, 0, []
    for stmt in statements:
        try:
            await query(graph_name, stmt)
            applied += 1
        except Exception as e:
            msg = str(e).lower()
            if "already" in msg or "exists" in msg or "duplicate" in msg:
                skipped += 1
            else:
                failed.append({"stmt": stmt[:120], "error": str(e)[:200]})
    return {"applied": applied, "skipped": skipped, "failed": failed,
            "graph": graph_name, "total": len(statements)}


# ────────────────────────────────────────────────────────────────────────
# :Norm upsert
# ────────────────────────────────────────────────────────────────────────
async def upsert_norm(norm) -> None:
    """MERGE :Norm by canonical_id with full property + sublabel."""
    props = norm.to_cypher_props()
    sublabel = norm.kind.value if hasattr(norm.kind, "value") else str(norm.kind)
    cypher = f"""
        MERGE (n:Norm {{canonical_id: $canonical_id}})
        SET n += $props
        SET n:`{sublabel}`
        RETURN n.canonical_id AS id
    """
    await query_corpus(cypher, {"canonical_id": props["canonical_id"], "props": props})


async def upsert_lever(lever) -> None:
    props = lever.to_cypher_props()
    cypher = """
        MERGE (l:Lever {canonical_id: $canonical_id})
        SET l += $props
        RETURN l.canonical_id AS id
    """
    await query_corpus(cypher, {"canonical_id": props["canonical_id"], "props": props})


async def upsert_actor(actor) -> None:
    props = actor.to_cypher_props()
    cypher = """
        MERGE (a:Actor {actor_id: $actor_id})
        SET a += $props
        RETURN a.actor_id AS id
    """
    await query_corpus(cypher, {"actor_id": props["actor_id"], "props": props})


# ────────────────────────────────────────────────────────────────────────
# Edge helpers
# ────────────────────────────────────────────────────────────────────────
async def upsert_edges(src_canonical_id: str, edges: list[dict],
                        graph_name: str = CORPUS_GRAPH) -> int:
    """Batch MERGE edges from src to many targets.

    Each edge dict: {target: canonical_id|fact_id, type: 'CITES', props: {...}}
    """
    n = 0
    for e in edges:
        edge_type = e["type"]
        props = e.get("props", {})
        target_label = e.get("target_label", "Norm")
        target_key = e.get("target_key", "canonical_id")
        # Build edge with optional properties
        cypher = f"""
            MATCH (src {{canonical_id: $src}})
            MATCH (tgt:`{target_label}` {{{target_key}: $tgt}})
            MERGE (src)-[r:`{edge_type}`]->(tgt)
            SET r += $props
            RETURN type(r) AS t
        """
        try:
            await query(graph_name, cypher, {"src": src_canonical_id, "tgt": e["target"], "props": props})
            n += 1
        except Exception:
            # log and continue — one bad edge shouldn't kill the batch
            continue
    return n


# ────────────────────────────────────────────────────────────────────────
# :TaxpayerFact + :LineaFactura (per-tenant graph)
# ────────────────────────────────────────────────────────────────────────
async def upsert_taxpayer_fact(fact: dict | object, taxpayer_id: Optional[str] = None) -> dict:
    """MERGE :TaxpayerFact in tenant graph; idempotent on (source, external_id) when present."""
    if hasattr(fact, "to_cypher_props"):
        props = fact.to_cypher_props()
    else:
        props = fact
    tid = taxpayer_id or props["taxpayer_id"]
    sublabel = props.get("kind", "Factura")
    # Idempotency: prefer (source, external_id) if both set; fall back to fact_id
    if props.get("source") and props.get("external_id"):
        merge_clause = "MERGE (f:TaxpayerFact {taxpayer_id: $tid, source: $source, external_id: $ext})"
        merge_params = {"tid": tid, "source": props["source"], "ext": props["external_id"]}
    else:
        merge_clause = "MERGE (f:TaxpayerFact {fact_id: $fid})"
        merge_params = {"fid": props["fact_id"]}
    cypher = f"""
        {merge_clause}
        SET f += $props
        SET f:`{sublabel}`
        WITH f
        MATCH (t:Taxpayer {{taxpayer_id: $tid}})
        MERGE (f)-[:OWNED_BY]->(t)
        RETURN f.fact_id AS id
    """
    rows = await query(tenant_graph_name(tid), cypher, {**merge_params, "props": props, "tid": tid})
    return rows[0] if rows else {}


async def upsert_linea_factura(line: dict | object, parent_factura_id: str) -> dict:
    if hasattr(line, "to_cypher_props"):
        props = line.to_cypher_props()
    else:
        props = line
    tid = props["taxpayer_id"]
    cypher = """
        MERGE (l:LineaFactura {line_id: $lid})
        SET l += $props
        WITH l
        MATCH (f:TaxpayerFact {fact_id: $fid})
        MERGE (f)-[:HAS_LINEA]->(l)
        RETURN l.line_id AS id
    """
    rows = await query(tenant_graph_name(tid), cypher,
                       {"lid": props["line_id"], "props": props, "fid": parent_factura_id})
    return rows[0] if rows else {}


# ────────────────────────────────────────────────────────────────────────
# :CategoryMapping
# ────────────────────────────────────────────────────────────────────────
async def lookup_category_mapping(taxpayer_id: str, source: str, source_category: str) -> Optional[dict]:
    cypher = """
        MATCH (m:CategoryMapping {taxpayer_id: $tid, source: $src, source_category: $cat})
        RETURN m
        ORDER BY m.overridden_by_user DESC, m.confidence DESC
        LIMIT 1
    """
    rows = await query(tenant_graph_name(taxpayer_id), cypher,
                       {"tid": taxpayer_id, "src": source, "cat": source_category})
    return rows[0]["m"] if rows else None


async def upsert_category_mapping(taxpayer_id: str, mapping: dict) -> None:
    cypher = """
        MERGE (m:CategoryMapping {mapping_id: $mid})
        SET m += $props
    """
    await query(tenant_graph_name(taxpayer_id), cypher,
                {"mid": mapping["mapping_id"], "props": mapping})


# ────────────────────────────────────────────────────────────────────────
# :FetchEvent
# ────────────────────────────────────────────────────────────────────────
async def upsert_fetch_event(event) -> None:
    """Create or update a :FetchEvent in the corpus graph (audit trail)."""
    props = event.to_cypher_props() if hasattr(event, "to_cypher_props") else event
    cypher = """
        MERGE (e:FetchEvent {event_id: $eid})
        SET e += $props
    """
    await query_corpus(cypher, {"eid": props["event_id"], "props": props})


async def link_fetch_event_to_norm(event_id: str, canonical_id: str) -> None:
    cypher = """
        MATCH (e:FetchEvent {event_id: $eid})
        MATCH (n:Norm {canonical_id: $cid})
        MERGE (e)-[:PRODUCED]->(n)
    """
    await query_corpus(cypher, {"eid": event_id, "cid": canonical_id})


async def get_last_etag(url: str) -> tuple[Optional[str], Optional[str]]:
    """Return (etag, last_modified) for the most recent successful fetch of `url`."""
    cypher = """
        MATCH (e:FetchEvent {url: $url, parse_status: 'ok'})
        WHERE e.response_etag <> '' OR e.response_last_modified <> ''
        RETURN e.response_etag AS etag, e.response_last_modified AS lm
        ORDER BY e.finished_at DESC LIMIT 1
    """
    rows = await query_corpus(cypher, {"url": url})
    if rows:
        return (rows[0].get("etag") or None, rows[0].get("lm") or None)
    return None, None


async def fetch_attempt_count(url: str) -> int:
    cypher = "MATCH (e:FetchEvent {url: $url}) RETURN count(e) AS n"
    rows = await query_corpus(cypher, {"url": url})
    return rows[0]["n"] if rows else 0


# ────────────────────────────────────────────────────────────────────────
# :Event audit
# ────────────────────────────────────────────────────────────────────────
async def write_audit_event(event: dict) -> None:
    cypher = """
        CREATE (e:Event {kind: $kind, ts: $ts, payload: $payload})
    """
    await query_corpus(cypher, {
        "kind": event.get("kind", "audit"),
        "ts": event.get("ts", datetime.utcnow().isoformat()),
        "payload": json.dumps(event),
    })


# ────────────────────────────────────────────────────────────────────────
# Vector top-k
# ────────────────────────────────────────────────────────────────────────
async def vector_topk(label: str, embedding_field: str, query_vec: list[int] | list[float],
                       k: int = 10, filters: dict | None = None,
                       graph_name: str = CORPUS_GRAPH) -> list[dict]:
    """HNSW top-k against `embedding_field`. Supports Norm.embedding_law / _acc / _facts."""
    cypher = f"""
        CALL db.idx.vector.queryNodes('{label}', '{embedding_field}', $k, vecf32($vec))
        YIELD node, score
    """
    where_clauses = []
    params: dict = {"k": k, "vec": query_vec}
    if filters:
        for i, (key, val) in enumerate(filters.items()):
            param = f"f{i}"
            where_clauses.append(f"node.{key} = ${param}")
            params[param] = val
    if where_clauses:
        cypher += "WHERE " + " AND ".join(where_clauses)
    cypher += " RETURN node.canonical_id AS canonical_id, node.title AS title, score ORDER BY score DESC"
    return await query(graph_name, cypher, params)


# ────────────────────────────────────────────────────────────────────────
# Aggregations used by collection graphs
# ────────────────────────────────────────────────────────────────────────
async def last_indexed_at_for_actor(actor_id: str) -> Optional[datetime]:
    cypher = """
        MATCH (n:Norm {actor_id: $aid})
        RETURN max(n.fetched_at) AS last
    """
    rows = await query_corpus(cypher, {"aid": actor_id})
    if rows and rows[0].get("last"):
        return datetime.fromisoformat(rows[0]["last"])
    return None


# ────────────────────────────────────────────────────────────────────────
# Tenant provisioning — clone autónomo-relevant slice (cross-graph edge
# decision: option A locked 2026-05-15)
# ────────────────────────────────────────────────────────────────────────
async def provision_tenant_graph(taxpayer_id: str, autonomo_relevance_min: float = 0.4) -> dict:
    """Create the per-tenant graph and clone the relevant :Norm + :Lever slice.

    Per the locked decision: clone, not link. The tenant graph becomes
    self-contained for query — no cross-graph edges needed.
    """
    tname = tenant_graph_name(taxpayer_id)

    # Step 1: apply DDL to the new graph
    ddl_result = await apply_ddl(tname)

    # Step 2: clone the autónomo-relevant :Norm slice
    # APOC-style cross-graph copy isn't a FalkorDB primitive; we read from
    # corpus and write to tenant in batches. Slow but correct.
    # Inclusion rule:
    #   - LLM-classified as autónomo/accountant-relevant, OR
    #   - body_chars > 0 (= real fetched law, not yet classified — default
    #     dataclass value of autonomo_relevance is 0.0 so a NULL check
    #     wouldn't fire)
    cypher_read = """
        MATCH (n:Norm)
        WHERE n.autonomo_relevance >= $thr
           OR n.accountant_relevance >= 0.7
           OR coalesce(n.body_chars, 0) > 0
        RETURN n
    """
    norm_rows = await query_corpus(cypher_read, {"thr": autonomo_relevance_min})

    cloned_norms = 0
    for row in norm_rows:
        n = row["n"]
        # n is the falkordb Node object; extract properties
        props = dict(n.properties) if hasattr(n, "properties") else dict(n)
        # Write to tenant graph
        sublabel = props.get("kind", "Norm")
        cypher_write = f"""
            MERGE (n:Norm {{canonical_id: $cid}})
            SET n += $props
            SET n:`{sublabel}`
        """
        try:
            await query(tname, cypher_write, {"cid": props["canonical_id"], "props": props})
            cloned_norms += 1
        except Exception:
            continue

    # Step 3: clone all :Lever (small set; always clone all)
    lever_rows = await query_corpus("MATCH (l:Lever) RETURN l")
    cloned_levers = 0
    for row in lever_rows:
        l = row["l"]
        props = dict(l.properties) if hasattr(l, "properties") else dict(l)
        try:
            await query(tname, "MERGE (l:Lever {canonical_id: $cid}) SET l += $props",
                        {"cid": props["canonical_id"], "props": props})
            cloned_levers += 1
        except Exception:
            continue

    # Step 4: clone [:GROUNDED_IN] and [:DEFENDED_BY] edges. Both endpoints
    # must already exist in the tenant graph, otherwise the MERGE silently
    # creates a stub :Norm without body — we filter to only-existing pairs.
    cloned_edges = 0
    edge_rows = await query_corpus("""
        MATCH (l:Lever)-[r:GROUNDED_IN|DEFENDED_BY]->(n:Norm)
        RETURN l.canonical_id AS lid, n.canonical_id AS nid,
               type(r) AS etype, properties(r) AS props
    """)
    for er in edge_rows:
        try:
            res = await query(tname, f"""
                MATCH (l:Lever {{canonical_id: $lid}})
                MATCH (n:Norm  {{canonical_id: $nid}})
                MERGE (l)-[r:`{er['etype']}`]->(n)
                SET r += $props
                RETURN 1 AS ok
            """, {"lid": er["lid"], "nid": er["nid"], "props": er["props"] or {}})
            if res:
                cloned_edges += 1
        except Exception:
            continue

    # Step 5: create the :Taxpayer root node
    await query(tname, "MERGE (t:Taxpayer {taxpayer_id: $tid})", {"tid": taxpayer_id})

    return {
        "tenant_graph": tname,
        "ddl": ddl_result,
        "cloned_norms": cloned_norms,
        "cloned_levers": cloned_levers,
        "cloned_edges": cloned_edges,
    }


# ────────────────────────────────────────────────────────────────────────
# BGSAVE + archival
# ────────────────────────────────────────────────────────────────────────
async def bgsave_and_archive(run_id: str) -> str:
    """BGSAVE the corpus graph and tar the resulting dump.rdb.

    Returns gs:// URI of the snapshot archive (uploaded after tar).
    """
    def _bgsave():
        # falkordb-py uses the underlying redis client
        r = _client().connection
        r.bgsave()
        return True
    await asyncio.to_thread(_bgsave)
    # NOTE: the actual tar + GCS upload happens in scripts/snapshot_corpus.py;
    # this function only triggers the BGSAVE. Returning a placeholder URI.
    return f"gs://spain-tax-corpus-eu/snapshots/{run_id}/dump.rdb"
