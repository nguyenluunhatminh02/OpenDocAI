"""Engine adapter contract.

Domain code must not import a vendor package directly; it depends on this
Protocol instead (Master Plan §8.4).
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable

from opendoc_ai.schemas import CanonicalDocument


@runtime_checkable
class DocumentEngine(Protocol):
    name: str
    version: str

    def process(
        self,
        source: Path,
        *,
        document_id: str,
        processing_run_id: str,
        options: dict | None = None,
    ) -> CanonicalDocument:
        """Convert ``source`` into the canonical document schema."""
        ...
