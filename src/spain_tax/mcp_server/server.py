"""MCP server (stdio) — Claude / agent integration.

Exposes the same operations as the FastAPI runtime, but over MCP so a Claude
session can call them as tools without HTTP. Useful for `claude mcp add` in
the workbench.

Tools exposed:
  spain_tax__retrieve
  spain_tax__optimise          (requires taxpayer_id arg)
  spain_tax__cypher_query      (power-user passthrough)
  spain_tax__lever_lookup      (browse :Lever catalog)
"""

from __future__ import annotations

# Stub — wire to mcp SDK in v1.
def main():
    raise NotImplementedError


if __name__ == "__main__":
    main()
