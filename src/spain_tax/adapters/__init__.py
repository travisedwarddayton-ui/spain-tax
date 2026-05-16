"""Channel adapters — one module per publication channel.

Each adapter implements the Adapter Protocol from `_protocol.py` and is
registered in `catalog/channels.yaml`. Adapters are stateless; per-channel
state lives in the channel graph + frontier.
"""
