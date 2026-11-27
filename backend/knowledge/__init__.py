"""Knowledge Library: every internet trading technique is a hypothesis with a citation.

Entries live in backend/knowledge/library/*.yaml (a list of entries per file).
`evidence` is never written by hand; the Hypothesis Tester computes it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.knowledge.rules import RuleCompiler

LIBRARY_DIR = Path(__file__).parent / "library"

Category = Literal[
    "trend", "momentum", "mean_reversion", "volatility", "volume", "candlestick",
    "breakout", "calendar", "breadth", "accumulation",
]


class KnowledgeEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str
    category: Category
    description: str
    source: str = Field(description="Where the idea comes from (book, article, common practice)")
    horizon: Literal["swing"] = "swing"
    direction: Literal["long"] = "long"
    rule: str
    hold_days: int = Field(default=5, ge=1, le=60)
    requires: list[str] = Field(default_factory=list, description="Optional data columns, e.g. delivery_pct")
    status: Literal["candidate", "tested", "validated", "retired"] = "candidate"

    @field_validator("rule")
    @classmethod
    def _valid_rule(cls, v: str) -> str:
        RuleCompiler(v)  # syntax + whitelist check (columns checked at test time)
        return v

    @property
    def predicted_event(self) -> str:
        return f"net return > 0 after costs, buying next open, selling after {self.hold_days} sessions"


def load_library(folder: str | Path | None = None) -> list[KnowledgeEntry]:
    folder = Path(folder) if folder else LIBRARY_DIR
    entries: list[KnowledgeEntry] = []
    for path in sorted(folder.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        for item in raw:
            try:
                entries.append(KnowledgeEntry.model_validate(item))
            except Exception as exc:  # noqa: BLE001 - re-raise with file context
                raise ValueError(f"{path.name}: invalid entry {item.get('id', '?')}: {exc}") from exc
    ids = [e.id for e in entries]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise ValueError(f"duplicate knowledge ids: {sorted(dupes)}")
    return entries
