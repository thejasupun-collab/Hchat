"""Parse every module with the Python 3.11 grammar.

Catches syntax that only works on 3.12+ (e.g. PEP 701 nested f-strings using the
same quote character), which is what the VPS Python usually is.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP = {"venv", ".venv", "__pycache__", ".git"}


def main() -> int:
    problems: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        if SKIP & set(path.parts):
            continue
        try:
            ast.parse(
                path.read_text(encoding="utf-8"),
                filename=str(path),
                feature_version=(3, 11),
            )
        except SyntaxError as exc:
            problems.append(f"{path.relative_to(ROOT)}:{exc.lineno}: {exc.msg}")

    if problems:
        print("\n".join(problems))
        print("PY311_FAIL")
        return 1

    print("PY311_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
