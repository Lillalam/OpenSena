#!/usr/bin/env python3
"""Unit-Tests für GitHub Actions: wie ``python -m unittest discover -s tests``, aber jeder Fehler
erscheint zusätzlich als Anmerkung (``::error``) am Workflow-Lauf.

Anmerkungen sind ohne Anmeldung über die API lesbar
(``/repos/<o>/<r>/check-runs/<job>/annotations``), die Protokolle nicht.
"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "").replace("\n", "%0A")


def main() -> int:
    sys.path.insert(0, ROOT)
    suite = unittest.defaultTestLoader.discover(os.path.join(ROOT, "tests"))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    problems = [("FAIL", t, tb) for t, tb in result.failures] + [("ERROR", t, tb) for t, tb in result.errors]
    for kind, test, tb in problems[:10]:              # GitHub zeigt höchstens 10 Fehler je Schritt
        lines = tb.strip().splitlines()
        tail = "\n".join(lines[-25:])
        print(f"::error title={_escape(kind + ' ' + test.id())}::{_escape(tail[-3500:])}", flush=True)
    if len(problems) > 10:
        print(f"::error title=weitere Fehler::{len(problems) - 10} weitere, siehe Protokoll", flush=True)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
