"""CCAA boletines — re-export from the generic adapter base.

The catalog/channels.yaml references e.g. spain_tax.adapters.ccaa.bocm:BOCMAdapter.
Adapters all live in _ccaa_generic.py; we expose them here as separate modules
for the channel registry's importlib resolution.
"""

from spain_tax.adapters._ccaa_generic import (
    BOCMAdapter, DOGCAdapter, DOGVAdapter, BOPAAdapter,
)

__all__ = ["BOCMAdapter", "DOGCAdapter", "DOGVAdapter", "BOPAAdapter"]
