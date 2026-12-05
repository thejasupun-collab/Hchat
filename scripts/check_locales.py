"""Validate locale files: JSON, key parity, placeholders and HTML tags."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCALES = ROOT / "locales"
BASE = "en"


def load(lang: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))


def placeholders(text: str) -> list[str]:
    return sorted(re.findall(r"{(\w+)", text))


def tags(text: str) -> list[str]:
    return sorted(re.findall(r"</?([a-z]+)", text))


def main() -> int:
    base = load(BASE)
    ok = True

    for path in sorted(LOCALES.glob("*.json")):
        lang = path.stem
        data = load(lang)

        missing = sorted(set(base) - set(data))
        extra = sorted(set(data) - set(base))
        if missing:
            print(f"{lang}: MISSING {missing}")
            ok = False
        if extra:
            print(f"{lang}: EXTRA {extra}")
            ok = False

        for key, value in data.items():
            if key not in base:
                continue
            if placeholders(value) != placeholders(base[key]):
                print(f"{lang}: placeholder mismatch in {key}")
                ok = False
            if tags(value) != tags(base[key]):
                print(f"{lang}: html tag mismatch in {key}")
                ok = False
            if not value.strip():
                print(f"{lang}: empty value for {key}")
                ok = False

    print(f"languages: {[p.stem for p in sorted(LOCALES.glob('*.json'))]}")
    print(f"keys: {len(base)}")
    print("LOCALES_OK" if ok else "LOCALES_FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
