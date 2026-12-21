#!/usr/bin/env python3
"""Listet alle _("…")-Texte und meldet fehlende/überflüssige deutsche Übersetzungen.

Aufruf: python3 tools/i18n_check.py [--missing]   (Rückgabe 1, wenn etwas fehlt)
"""
import ast
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sdm_linux")


def strings() -> dict[str, str]:
    found = {}
    for name in sorted(os.listdir(ROOT)):
        if not name.endswith(".py") or name == "locale_de.py":
            continue
        with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_"
                    and node.args and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)):
                found.setdefault(node.args[0].value, f"{name}:{node.lineno}")
    return found


def main() -> int:
    sys.path.insert(0, os.path.join(ROOT, ".."))
    from sdm_linux.locale_de import DE
    src = strings()
    missing = [s for s in src if s not in DE]
    from sdm_linux.locale_de import DYNAMIC
    unused = [s for s in DE if s not in src and s not in DYNAMIC]
    for s in missing:
        print(f"FEHLT  {src[s]}: {s!r}")
    if "--missing" not in sys.argv:
        for s in unused:
            print(f"UNBENUTZT  {s!r}")
    print(f"{len(src)} Texte, {len(missing)} fehlen, {len(unused)} unbenutzt")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
