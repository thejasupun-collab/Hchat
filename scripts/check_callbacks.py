"""Heuristic check: every callback_data produced by keyboards has a handler."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
kb = (ROOT / "keyboards.py").read_text(encoding="utf-8")
handler_src = "\n".join(
    p.read_text(encoding="utf-8") for p in (ROOT / "handlers").glob("*.py")
)

# static datas + dynamic prefixes from f-strings
static = set(re.findall(r'callback_data="([^"{}]+)"', kb))
dynamic = set(re.findall(r'callback_data=f"([^"{}]+)', kb))

exacts = set(re.findall(r'F\.data\s*==\s*"([^"]+)"', handler_src))
prefixes = set(re.findall(r'startswith\(\s*"([^"]+)"\s*\)', handler_src))


def covered(data: str) -> bool:
    """True when an exact filter or a startswith() prefix matches the data."""
    return data in exacts or any(data.startswith(prefix) for prefix in prefixes)


missing = [d for d in sorted(static) if not covered(d)]
missing += [f"{p}…" for p in sorted(dynamic) if not covered(p)]

print("static:", len(static), "| dynamic prefixes:", len(dynamic))
if missing:
    print("NO HANDLER FOR:", missing)
else:
    print("ALL_CALLBACKS_COVERED")
