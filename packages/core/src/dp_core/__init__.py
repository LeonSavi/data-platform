"""Shared foundations for the data platform."""

from dp_core.settings import Settings, settings
from dp_core.source import SourceFS, SourceViolation

__all__ = ["Settings", "SourceFS", "SourceViolation", "settings"]
