"""Normalised form every provider payload is parsed into."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class Row:
    rate_date: dt.date
    quote: str
    rate: Decimal          # units of `quote` per 1 unit of the batch's base


@dataclass
class Batch:
    provider: str
    base: str
    rows: list[Row]
    ignored_codes: set[str] = field(default_factory=set)   # non-ISO / withdrawn codes the source sent

    @property
    def dates(self) -> list[dt.date]:
        return sorted({r.rate_date for r in self.rows})


class PayloadRejected(Exception):
    """The whole payload is refused. `reasons` is a list of short machine-readable strings."""

    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("; ".join(reasons[:5]) + (f" (+{len(reasons) - 5} more)" if len(reasons) > 5 else ""))
