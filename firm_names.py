"""Company name normalization so the same firm isn't counted twice.

Two steps:
1. Remove legal suffixes and extra punctuation ("Citadel LLC" -> "Citadel").
2. Apply the alias table in data/firm_aliases.json
   ("The Goldman Sachs Group" -> "Goldman Sachs"). Researchers can edit that file.
"""

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

ALIASES_PATH = Path("data/firm_aliases.json")

LEGAL_SUFFIXES = re.compile(
    r"[,\s]+(inc|incorporated|llc|l\.l\.c|lp|l\.p|llp|ltd|limited|plc|corp|corporation|"
    r"co\.?,? ltd|n\.a|s\.a|ag|gmbh)\.?$",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def _aliases() -> dict[str, str]:
    if not ALIASES_PATH.exists():
        return {}
    raw = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
    return {k.lower(): v for k, v in raw.items() if not k.startswith("_")}


def normalize_firm(name: Optional[str]) -> Optional[str]:
    if name is None:
        return None
    cleaned = re.sub(r"\s+", " ", str(name)).strip().strip(",.")
    if not cleaned:
        return None
    if cleaned.lower().startswith("the "):
        cleaned = cleaned[4:]
    # strip suffixes repeatedly: "Foo Holdings, Inc." -> "Foo Holdings"
    previous = None
    while previous != cleaned:
        previous = cleaned
        cleaned = LEGAL_SUFFIXES.sub("", cleaned).strip().strip(",")
    return _aliases().get(cleaned.lower(), cleaned)


HONORIFICS = re.compile(r"^(dr|mr|mrs|ms|miss|prof|professor|sir|dame)\.?\s+", re.IGNORECASE)


def normalize_person(name: Optional[str]) -> Optional[str]:
    """'Dr Darran Specter' -> 'Darran Specter', so the same person isn't stored twice."""
    if name is None:
        return None
    cleaned = re.sub(r"\s+", " ", str(name)).strip()
    previous = None
    while previous != cleaned:
        previous = cleaned
        cleaned = HONORIFICS.sub("", cleaned)
    return cleaned or None
