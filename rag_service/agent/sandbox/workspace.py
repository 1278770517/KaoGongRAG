"""Paths shared by the workspace middleware and export tool."""

from pathlib import PurePosixPath

WORKSPACE = PurePosixPath("/workspace")
EXPORTS = WORKSPACE / "exports"
