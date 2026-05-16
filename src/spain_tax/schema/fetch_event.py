"""FetchEvent — every fetch attempt produces one, even if parse fails.

Gap closed 2026-05-14: previously failed fetches/parses produced no node and
left no audit trail beyond log lines. The runtime auditor needs queryable
fetch history per URL: how many attempts, what HTTP status, what error,
what parser_version, how long, was it rate-limited, was it captcha-blocked.

Lifecycle:
  1. Fetch starts → :FetchEvent created with status='started'
  2. Fetch finishes → :FetchEvent updated with HTTP status, ms, content_type,
     content_length, raw_sha (if 200)
  3. Parse runs → :FetchEvent updated with parse_status='ok'|'failed'|'repaired'
  4. If parse ok → [:PRODUCED]→(:Norm)
  5. Independent of parse, the :FetchEvent itself is a permanent audit row

Queries this enables:
  - "BOE: error rate over last 7 days, broken down by HTTP status"
  - "DGT: average fetch ms by hour-of-day"
  - "CENDOJ: did we hit captcha challenges last run?"
  - "URLs that have failed > N times — quarantine"
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass(slots=True)
class FetchEvent:
    # ── identity ──────────────────────────────────────────────────────
    event_id: str                                    # UUID
    url: str
    channel_id: str
    actor_id: str
    run_id: str                                      # links back to CollectionRunState

    # ── fetch ─────────────────────────────────────────────────────────
    started_at: datetime
    finished_at: Optional[datetime] = None
    http_status: Optional[int] = None
    response_ms: int = 0
    content_type: str = ""
    content_length: int = 0
    raw_sha: Optional[str] = None                    # only if 200 OK
    raw_uri: Optional[str] = None                    # gs:// after upload

    # ── transport ─────────────────────────────────────────────────────
    transport: str = "httpx"                         # httpx | playwright
    redirect_chain: list[str] = field(default_factory=list)
    used_etag: bool = False
    got_304: bool = False                            # idempotent: skip parse on 304
    response_etag: str = ""                          # for next conditional fetch
    response_last_modified: str = ""                 # RFC 7231 date string

    # ── parse ────────────────────────────────────────────────────────
    parse_status: str = "pending"                    # pending | ok | failed | repaired | skipped
    parser_version: str = ""
    parse_error: str = ""
    parse_attempts: int = 0
    norm_canonical_id: Optional[str] = None          # set if parse_status='ok'

    # ── failure flags (for auditor) ───────────────────────────────────
    rate_limited: bool = False                       # 429 / 503 with Retry-After
    blocked_anti_bot: bool = False                   # captcha / cloudflare detected
    blocked_robots_txt: bool = False                 # adapter refused per robots.txt
    timed_out: bool = False
    network_error: bool = False

    # ── retry context ─────────────────────────────────────────────────
    attempt_number: int = 1
    backoff_after_ms: Optional[int] = None
    quarantined: bool = False                        # if attempt > N: stop retrying

    def to_cypher_props(self) -> dict:
        d = {
            "event_id":            self.event_id,
            "url":                 self.url,
            "channel_id":          self.channel_id,
            "actor_id":            self.actor_id,
            "run_id":              self.run_id,
            "started_at":          self.started_at.isoformat(),
            "response_ms":         self.response_ms,
            "content_type":        self.content_type,
            "content_length":      self.content_length,
            "transport":           self.transport,
            "redirect_chain":      self.redirect_chain,
            "used_etag":           self.used_etag,
            "got_304":             self.got_304,
            "response_etag":       self.response_etag,
            "response_last_modified": self.response_last_modified,
            "parse_status":        self.parse_status,
            "parser_version":      self.parser_version,
            "parse_error":         self.parse_error,
            "parse_attempts":      self.parse_attempts,
            "rate_limited":        self.rate_limited,
            "blocked_anti_bot":    self.blocked_anti_bot,
            "blocked_robots_txt":  self.blocked_robots_txt,
            "timed_out":           self.timed_out,
            "network_error":       self.network_error,
            "attempt_number":      self.attempt_number,
            "quarantined":         self.quarantined,
        }
        if self.finished_at:
            d["finished_at"] = self.finished_at.isoformat()
        if self.http_status is not None:
            d["http_status"] = self.http_status
        if self.raw_sha:
            d["raw_sha"] = self.raw_sha
        if self.raw_uri:
            d["raw_uri"] = self.raw_uri
        if self.norm_canonical_id:
            d["norm_canonical_id"] = self.norm_canonical_id
        if self.backoff_after_ms is not None:
            d["backoff_after_ms"] = self.backoff_after_ms
        return d
