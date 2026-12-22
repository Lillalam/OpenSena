"""Firmware-Update: wählt den richtigen Weg je Modell und ruft ihn auf.

* 30K / Boom 30K (HID-PIDs 0x3110/0x3112, zweites Gerät 0x3120) → :mod:`hid30k`
  (beobachtet: Update-Dispatcher @0x7365d0 → Thread 0x722170).
* 30K V2 (0x3211) → eigener Ablauf `hid30k.run_update_v2` (zweites Gerät 0x3220, Protokoll B).
* Altgeräte (CSR/DFUEngine-Weg) → noch nicht umgesetzt.

Sicherheitsregeln:
* Ohne `args.confirmed` (ausdrückliche Bestätigung in der CLI) wird nie geflasht.
* Vor jedem Flash wird der Container vollständig geprüft (Modell, MD5 je Modul).
* Echtes Flashen ist zusätzlich gesperrt (`REAL_FLASH_ENABLED = False`), bis der
  Ablauf an einem echten Gerät nachvollzogen und ein Wiederherstellungsweg
  geklärt ist. Der Trockenlauf zeigt den vollständigen Plan.
"""
from __future__ import annotations

import os
from typing import Optional

from . import firmware_server as fs
from . import hid30k

#: Echtes Flashen bleibt gesperrt, bis der Ablauf am echten Gerät geprüft und
#: ein Wiederherstellungsweg (Original-SDM unter Windows) geklärt ist.
REAL_FLASH_ENABLED = False

#: Nur Sprachansagen (vp.bin) auf ein 30K V2 übertragen (nur Linux, siehe install.available).
#: Am echten Gerät mehrfach geprüft und vom Projektinhaber freigegeben (2026-12-22).
#: Haupt-Firmware und zweiter Chip bleiben davon unberührt gesperrt (REAL_FLASH_ENABLED).
PROMPTS_FLASH_ENABLED = True

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_REFUSED = 4

_MODEL_PID = {"30K": hid30k.PID_30K_APP, "30KV2": hid30k.PID_30K_V2_APP}


def _resolve_firmware(args, model: str) -> tuple[str, Optional[fs.FirmwareEntry]]:
    """Lokale Datei (--file) oder neueste Firmware vom Server (verifiziert, gecacht)."""
    local = getattr(args, "firmware_file", None)
    if local:
        return str(local), None
    entry = fs.latest_for_model(model, language=getattr(args, "language", None))
    cache = getattr(args, "cache_dir", None) or fs.DEFAULT_CACHE
    print(f"Lade {entry.filename} (v{entry.version}) …")
    res = fs.fetch_firmware(entry, cache)
    state = "aus dem Cache" if res.get("cached") else "heruntergeladen"
    print(f"  {state}: {res['path']}")
    print(f"  {res['size']} Byte, MD5 {res['checksum']} (= Server-ETag, geprüft)")
    return res["path"], entry


def cli_update(args) -> int:
    """Hook für `sdm-linux update`."""
    model = fs._model_from_args(args)
    pid = _MODEL_PID.get(model)
    if pid is None:
        print(f"Update für Modell {model!r} ist noch nicht umgesetzt (nur der 30K).")
        return EXIT_REFUSED

    try:
        path, _entry = _resolve_firmware(args, model)
    except fs.ServerError as exc:
        print(f"Firmware nicht verfügbar: {exc}")
        return EXIT_FAIL

    try:
        plan = hid30k.plan_from_img(path, model_pid=pid)
    except hid30k.Hid30kError as exc:
        print(f"Firmware-Datei abgelehnt: {exc}")
        return EXIT_REFUSED

    c = plan.container
    print(f"Container: {c.version_string!r}, Modell 0x{c.model:04x}, {len(c.sections)} Module (MD5 geprüft)")
    for s in c.sections:
        sub_pid = hid30k.PID_30K_V2_SUB if pid == hid30k.PID_30K_V2_APP else hid30k.PID_30K_SUB
        role = f"zweites Gerät 0x{sub_pid:04x}" if s in plan.sub_sections else f"App 0x{pid:04x}"
        print(f"  [{s.index}] {s.name:24} {s.length:>9} B  Typ {s.type}  -> {role}")
    for w in c.warnings:
        print(f"  Hinweis: {w}")

    dry = hid30k.run_update(plan, hid30k.open_30k, dry_run=True)
    for step in dry["steps"]:
        print(f"  {step}")

    if getattr(args, "dry_run", False) or not getattr(args, "confirmed", False):
        print("Trockenlauf: nichts wurde auf das Gerät geschrieben.")
        return EXIT_OK

    if not REAL_FLASH_ENABLED:
        print("Echtes Flashen ist noch gesperrt: Der Ablauf ist aus der Windows-App "
              "nachgebaut, aber noch an keinem echten Gerät geprüft, und der "
              "Wiederherstellungsweg ist nicht geklärt. Es wurde nichts geschrieben.")
        return EXIT_REFUSED

    if pid != hid30k.PID_30K_V2_APP:
        print("Aufspielen ist nur für das 30K V2 umgesetzt und geprüft. Es wurde nichts geschrieben.")
        return EXIT_REFUSED
    from . import appcore, install
    from .promptedit import PromptSession
    try:
        cache = getattr(args, "cache_dir", None) or fs.DEFAULT_CACHE
        if _entry is not None:                            # eben von Sena geladen und geprüft
            install.remember_official(cache, path)
        job = install.prepare_firmware(PromptSession.open(path), appcore.App(autoload=False).devices(), cache)
        last = [None]

        def report(p):
            state = (p[0], 10 * p[1] // max(1, p[2]))
            if state != last[0]:
                last[0] = state
                print(f"  [{p[1] / max(1, p[2]):4.0%}] {p[0]}", flush=True)
        result = install.run_firmware(job, report)
    except (install.InstallError, hid30k.Hid30kError, OSError) as exc:
        print(f"Abgebrochen: {exc}")
        return EXIT_FAIL
    v = result.get("version")
    print("Fertig. Headset meldet Version " + (hid30k.version_text(v) if v else "– (keine Antwort)"))
    return EXIT_OK
