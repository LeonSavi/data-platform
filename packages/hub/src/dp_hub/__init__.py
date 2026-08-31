"""Read-only SQL console over a locked-down file share.

Descends from ParquetHub.py: the catalog scan, statement guard and export
pipeline are carried over deliberately unchanged.
"""

from dp_hub.app import create_app

__all__ = ["create_app"]
