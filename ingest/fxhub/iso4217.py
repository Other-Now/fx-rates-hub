"""ISO 4217 table, generated from the SIX lists (fixtures/iso4217-list-*.xml)."""
import json
from importlib import resources

_data = json.loads(resources.files("fxhub").joinpath("data/iso4217.json").read_text())
PUBLISHED: str = _data["published"]
_CCY: dict = _data["currencies"]


def is_tradable(code: str) -> bool:
    """Active code with defined minor units (excludes withdrawn codes and X-codes like XAU, XDR)."""
    c = _CCY.get(code)
    return bool(c and c["active"] and c["minor"] is not None)


def minor_units(code: str) -> int:
    c = _CCY.get(code)
    if not c or c["minor"] is None:
        raise KeyError(code)
    return c["minor"]


def known(code: str) -> bool:
    return code in _CCY
