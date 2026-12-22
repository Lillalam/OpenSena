"""Kommandozeile von opensena.

Unterbefehle::

    opensena list [--all] [--json]
    opensena info [-d GERÄT] [--json]
    opensena settings get [-d GERÄT] [SCHLÜSSEL ...] [--all] [--json]
    opensena settings set [-d GERÄT] SCHLÜSSEL WERT [--dry-run] [--yes]
    opensena update [-d GERÄT] [--file DATEI] [--check] [--dry-run] [--yes]
    opensena fw info DATEI
    opensena fw extract DATEI ZIELORDNER
    opensena fw rebuild ORDNER AUSGABE [--base DATEI]
    opensena prompts list|extract|replace|import …

``list`` und ``info`` sind hier vollständig implementiert (rein lesend).  Die
übrigen Befehle delegieren an Protokollmodule, die separat entwickelt werden
und **lazy** importiert werden.  Fehlt ein Modul, erscheint eine klare
Meldung (Exit-Code 3).

Hook-Vertrag für die Protokollmodule
------------------------------------
Jeder Befehl ruft ``opensena.<modul>.<hook>(args)`` auf und verwendet dessen
Rückgabewert (``int`` oder ``None`` = 0) als Exit-Code:

=====================  ==================  ===========================
Befehl                 Modul               Hook
=====================  ==================  ===========================
info (Zusatzinfos)     bccmd               cli_info_extra(args)  (optional)
settings get           bccmd               cli_settings_get(args)
settings set           bccmd               cli_settings_set(args)
update --check         firmware_server     cli_update_check(args)
update                 dfu                 cli_update(args)
fw info                dfufile             cli_fw_info(args)
fw extract             csrfs               cli_fw_extract(args)
fw rebuild             csrfs               cli_fw_rebuild(args)
prompts …              prompts             cli_prompts(args)
=====================  ==================  ===========================

Vor dem Aufruf setzt die CLI:

* ``args.target`` – das ausgewählte :class:`devices.DetectedDevice` (oder
  ``None``, wenn der Befehl kein Gerät braucht bzw. bei ``update --dry-run``
  keines angeschlossen ist),
* ``args.confirmed`` – True, wenn der Nutzer einen schreibenden Vorgang
  bestätigt hat (``--yes`` oder interaktiv); bei ``--dry-run`` False,
* ``args.firmware_file`` – ``pathlib.Path`` oder ``None`` (nur ``update``).

Hooks dürfen :func:`confirm` für eigene Rückfragen verwenden.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from . import __version__

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_MISSING = 3
EXIT_NO_DEVICE = 4
EXIT_ABORTED = 5

log = logging.getLogger("opensena")


class CLIError(Exception):
    def __init__(self, message: str, code: int = EXIT_ERROR):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Hilfsfunktionen
# ---------------------------------------------------------------------------


def eprint(*a: Any) -> None:
    sys.stdout.flush()  # Reihenfolge von stdout/stderr in Pipes erhalten
    print(*a, file=sys.stderr)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray)):
        return obj.hex()
    if isinstance(obj, Path):
        return str(obj)
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if hasattr(obj, "__dataclass_fields__"):
        from dataclasses import asdict

        return asdict(obj)
    return str(obj)


def print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, default=_json_default))


def confirm(question: str, *, assume_yes: bool = False, token: str = "ja") -> bool:
    """Sicherheitsabfrage.  Ohne Terminal (und ohne ``--yes``) immer Nein."""
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        eprint(f"{question}\nAbbruch: keine interaktive Eingabe möglich – mit --yes bestätigen.")
        return False
    try:
        answer = input(f"{question}\nZum Bestätigen '{token}' eingeben: ").strip()
    except EOFError:
        return False
    return answer.lower() == token.lower()


def load_module(name: str, command: str):
    """Protokollmodul ``opensena.<name>`` lazy importieren."""
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as exc:
        if exc.name == full:
            raise CLIError(
                f"Der Befehl '{command}' braucht das Modul opensena/{name}.py, das (noch) nicht "
                f"vorhanden ist – es wird separat entwickelt.",
                EXIT_MISSING,
            ) from None
        raise CLIError(
            f"Modul opensena/{name}.py konnte nicht geladen werden: fehlende Abhängigkeit "
            f"'{exc.name}'.",
            EXIT_MISSING,
        ) from exc


def dispatch(
    module: str,
    hook: str,
    args: argparse.Namespace,
    command: str,
    fallback: Callable[[Any, argparse.Namespace], int | None] | None = None,
) -> int:
    """Hook ``opensena.<module>.<hook>(args)`` aufrufen (siehe Moduldoku).

    Fehlt der Hook, wird – falls angegeben – ``fallback(modul, args)``
    verwendet (Adapter auf eine bekannte Modul-API)."""
    mod = load_module(module, command)
    fn: Callable[[argparse.Namespace], int | None] | None = getattr(mod, hook, None)
    if fn is None and fallback is not None:
        try:
            ret = fallback(mod, args)
        except NotImplementedError as exc:
            raise CLIError(
                f"'{command}' ist in opensena/{module}.py noch nicht fertig implementiert: {exc}",
                EXIT_MISSING,
            ) from None
        return EXIT_OK if ret is None else int(ret)
    if fn is None:
        raise CLIError(
            f"Das Modul opensena/{module}.py ist vorhanden, stellt aber die für '{command}' "
            f"erwartete Funktion {hook}(args) nicht bereit (API-Abgleich nötig).",
            EXIT_MISSING,
        )
    ret = fn(args)
    return EXIT_OK if ret is None else int(ret)


# ---------------------------------------------------------------------------
# Geräteauswahl
# ---------------------------------------------------------------------------

_VIDPID_RE = re.compile(r"^(?P<vid>[0-9a-fA-F]{4}):(?P<pid>[0-9a-fA-F]{4})$")
_BUSADDR_RE = re.compile(r"^(?P<bus>\d{1,3}):(?P<addr>\d{1,3})$")
_PORT_RE = re.compile(r"^\d+-\d+(?:\.\d+)*$")


def _matches(dev, selector: str) -> bool:
    sel = selector.strip()
    m = _VIDPID_RE.match(sel)
    if m:
        return dev.vid == int(m["vid"], 16) and dev.pid == int(m["pid"], 16)
    m = _BUSADDR_RE.match(sel)
    if m:
        return dev.bus == int(m["bus"]) and dev.address == int(m["addr"])
    if _PORT_RE.match(sel):
        return dev.port_path == sel
    low = sel.lower()
    names = [dev.name, dev.product or ""]
    if dev.model is not None:
        names += [dev.model.key, dev.model.name]
    return any(low == n.lower() for n in names if n) or any(low in n.lower() for n in names if n)


def select_device(selector: str | None, *, required: bool = True, allow_any_vendor: bool = False):
    """Gerät anhand von ``-d/--device`` wählen.

    Formate: ``VVVV:PPPP`` (hex, z. B. ``092b:3111``), ``BUS:ADRESSE``
    (dezimal, z. B. ``1:7``), Port-Pfad (``1-2.3``) oder Modellname (``30K``).
    Ohne Angabe wird das einzige angeschlossene Sena-Gerät verwendet.
    """
    from . import devices

    found = devices.detect(include_all=allow_any_vendor or bool(selector), include_generic_csr=True)
    if selector:
        found = [d for d in found if _matches(d, selector)]
    else:
        found = [d for d in found if devices.is_candidate(d.vid, d.pid)]
        # zweiter Chip desselben Headsets zählt nicht als eigenes Gerät
        ids = {(d.vid, d.pid) for d in found}
        found = [d for d in found if devices.COMPANION_OF.get((d.vid, d.pid)) not in ids]
    if not found:
        if not required:
            return None
        hint = f" passend zu '{selector}'" if selector else ""
        raise CLIError(
            f"Kein Sena-Gerät{hint} gefunden. Headset per USB anschließen und einschalten; "
            "'opensena list --all' zeigt alle USB-Geräte.",
            EXIT_NO_DEVICE,
        )
    if len(found) > 1:
        lst = "\n".join(f"  {devices.format_device(d, verbose=False)}" for d in found)
        raise CLIError(
            f"Mehrere Geräte gefunden – bitte mit -d/--device auswählen (z. B. BUS:ADRESSE):\n{lst}",
            EXIT_NO_DEVICE,
        )
    return found[0]


# ---------------------------------------------------------------------------
# Befehle
# ---------------------------------------------------------------------------


def cmd_list(args: argparse.Namespace) -> int:
    from . import devices

    found = devices.detect(include_all=args.all, include_generic_csr=args.all)
    if args.json:
        print_json([d.to_dict() for d in found])
        return EXIT_OK
    if not found:
        print("Keine Sena-Geräte gefunden.")
        print("  • Headset per USB-Datenkabel anschließen (nicht nur Ladekabel) und einschalten.")
        print("  • Mit 'opensena list --all' alle USB-Geräte anzeigen.")
        return EXIT_OK
    label = "USB-Geräte" if args.all else "Sena-/CSR-Geräte"
    print(f"{len(found)} {label} gefunden:\n")
    for n, d in enumerate(found, 1):
        print(f"[{n}] " + devices.format_device(d, verbose=not args.all or args.verbose > 0))
        print()
    return EXIT_OK


def _info_dict(target) -> dict:
    """Ausführliche, rein lesende Infos (Deskriptoren, Strings über EP0, falls Zugriff)."""
    from . import usbcore

    info = target.to_dict()
    extra: dict[str, Any] = {}
    try:
        with usbcore.Context() as ctx:
            dev = target.find_usb_device(ctx)
            try:
                configs = dev.config_descriptors()
                extra["configurations"] = [
                    {
                        "value": c.value,
                        "attributes": f"0x{c.attributes:02x}",
                        "max_power_mA": c.max_power_ma(dev.speed),
                        "self_powered": c.self_powered,
                        "interfaces": [
                            {
                                "number": a.number, "alt": a.alt_setting, "class": a.class_triple,
                                "class_name": a.class_name, "i_interface": a.i_interface,
                                "endpoints": [str(e) for e in a.endpoints],
                                "extra": a.extra.hex(),
                            }
                            for a in c.altsettings()
                        ],
                    }
                    for c in configs
                ]
                if dev.has_write_access():
                    with dev.open() as h:
                        extra["strings_ep0"] = {
                            "manufacturer": h.manufacturer,
                            "product": h.product,
                            "serial": h.serial_number,
                        }
                        names = {}
                        for c in configs:
                            for a in c.altsettings():
                                if a.i_interface:
                                    names[f"{a.number}/{a.alt_setting}"] = h.get_string_descriptor(a.i_interface)
                        if names:
                            extra["interface_strings"] = names
                        try:
                            extra["active_configuration"] = h.get_configuration()
                        except usbcore.USBError:
                            pass
            finally:
                dev.close()
    except usbcore.USBError as exc:
        extra["error"] = str(exc)
    except usbcore.LibUSBUnavailable as exc:
        extra["error"] = str(exc)
    info["details"] = extra
    return info


def cmd_info(args: argparse.Namespace) -> int:
    from . import devices

    target = select_device(args.device, allow_any_vendor=bool(args.device))
    args.target = target
    data = _info_dict(target)
    from . import appcore
    nodes = list(target.hidraw)
    from . import hid30k
    ver = appcore.read_installed_version({
        "pid": target.pid, "hidraw": nodes,
        "access": bool(nodes) and all(os.access(n, os.R_OK | os.W_OK) for n in nodes)})
    data["installed_firmware"] = list(ver) if ver else None
    if args.json:
        print_json(data)
    else:
        print(devices.format_device(target))
        if ver:
            print(f"    Firmware:    {hid30k.version_text(ver)} (vom Headset gemeldet: {'.'.join(map(str, ver))})")
        det = data.get("details", {})
        if "strings_ep0" in det:
            s = det["strings_ep0"]
            print(f"    Strings (EP0): {s.get('manufacturer')} / {s.get('product')} / {s.get('serial')}")
        for key, name in (det.get("interface_strings") or {}).items():
            print(f"    Interface {key}: {name}")
        for c in det.get("configurations", []):
            print(f"    Konfiguration {c['value']}: Attribute {c['attributes']}, max. {c['max_power_mA']} mA")
            for a in c["interfaces"]:
                if a["extra"]:
                    print(f"      IF {a['number']} alt {a['alt']} Zusatzdeskriptoren: {a['extra']}")
        if "error" in det:
            print(f"    (Details nicht vollständig: {det['error']})")
    # optionale Zusatzinfos (Firmware-Version über BCCMD) – nur wenn vorhanden
    if args.bccmd:
        return dispatch("bccmd", "cli_info_extra", args, "info --bccmd")
    return EXIT_OK


def cmd_settings(args: argparse.Namespace) -> int:
    if args.settings_cmd is None:
        raise CLIError("Unterbefehl fehlt: 'settings get' oder 'settings set'.", EXIT_USAGE)
    args.target = select_device(args.device)
    if args.settings_cmd == "get":
        args.confirmed = False
        return dispatch("bccmd", "cli_settings_get", args, "settings get")
    # set
    args.confirmed = False
    if not args.dry_run:
        q = (
            f"Einstellung {args.key} = {args.value} auf {args.target.name} "
            f"({args.target.usb_id}) schreiben?"
        )
        if not confirm(q, assume_yes=args.yes):
            eprint("Abgebrochen – nichts geschrieben.")
            return EXIT_ABORTED
        args.confirmed = True
    return dispatch("bccmd", "cli_settings_set", args, "settings set")


FLASH_WARNING = """\
WARNUNG – Firmware-Update:
  • Akku des Headsets vorher voll laden; Gerät während des Vorgangs NICHT trennen
    oder ausschalten, Rechner nicht in den Ruhezustand schicken.
  • Direkt am Rechner anschließen (kein Hub, keine VM-Durchreichung).
  • Eigene/veränderte Firmware kann das Gerät unbrauchbar machen und erlischt ggf.
    die Garantie. Original-Firmware als Sicherung aufbewahren."""


def cmd_update(args: argparse.Namespace) -> int:
    args.firmware_file = None
    if args.file:
        path = Path(args.file).expanduser()
        if not path.is_file():
            raise CLIError(f"Firmware-Datei nicht gefunden: {path}")
        args.firmware_file = path.resolve()

    if args.check:
        args.target = select_device(args.device, required=False)
        args.confirmed = False
        return dispatch("firmware_server", "cli_update_check", args, "update --check",
                        fallback=_update_check_fallback)

    args.target = select_device(args.device, required=not args.dry_run)
    args.confirmed = False

    if args.dry_run:
        print("Trockenlauf – es wird nichts geschrieben.")
        tgt = args.target
        print(f"  Gerät:    {f'{tgt.name} [{tgt.usb_id}] Bus {tgt.bus:03d} Gerät {tgt.address:03d}' if tgt else '– (keins angeschlossen)'}")
        if args.firmware_file:
            st = args.firmware_file.stat()
            print(f"  Firmware: {args.firmware_file} ({st.st_size} Bytes)")
        else:
            print("  Firmware: neueste Version vom Sena-Server (firmware_server)")
    else:
        print(FLASH_WARNING)
        what = str(args.firmware_file) if args.firmware_file else "die neueste Firmware von Sena"
        q = f"{what} auf {args.target.name} ({args.target.usb_id}) flashen?"
        if not confirm(q, assume_yes=args.yes, token="FLASH"):
            eprint("Abgebrochen – nichts geflasht.")
            return EXIT_ABORTED
        args.confirmed = True
    return dispatch("dfu", "cli_update", args, "update")


def _update_check_fallback(mod, args: argparse.Namespace) -> int:
    """Adapter, falls firmware_server keinen cli_update_check-Hook hat, aber
    ``latest_for_model(model, language=None)`` anbietet."""
    latest = getattr(mod, "latest_for_model", None)
    if latest is None:
        raise CLIError(
            "opensena/firmware_server.py bietet weder cli_update_check(args) noch "
            "latest_for_model(model) an (API-Abgleich nötig).",
            EXIT_MISSING,
        )
    tgt = args.target
    if tgt is None or tgt.model is None:
        raise CLIError("Für 'update --check' muss ein bekanntes Sena-Gerät angeschlossen sein "
                       "(oder mit -d gewählt werden).", EXIT_NO_DEVICE)
    model_key = tgt.model.base_key
    entry = latest(model_key)
    version = getattr(entry, "version", entry)
    url = getattr(entry, "url", None)
    print(f"Neueste Firmware für {tgt.model.name} ({model_key}): {version}")
    if url:
        print(f"  Quelle: {url}")
    print(f"  Gerät meldet bcdDevice 0x{tgt.bcd_device:04x} (Firmware-Version genau erst per BCCMD).")
    return EXIT_OK


def _fw_info_fallback(mod, args: argparse.Namespace) -> int:
    """Adapter, falls dfufile keinen cli_fw_info-Hook hat, aber eine eigene
    ``main(argv)`` mit Unterbefehl ``info`` anbietet."""
    sub_main = getattr(mod, "main", None)
    if sub_main is None:
        raise CLIError("opensena/dfufile.py bietet weder cli_fw_info(args) noch main(argv) an "
                       "(API-Abgleich nötig).", EXIT_MISSING)
    return sub_main(["info", str(Path(args.file).expanduser())])


def cmd_fw(args: argparse.Namespace) -> int:
    if args.fw_cmd is None:
        raise CLIError("Unterbefehl fehlt: 'fw info', 'fw extract' oder 'fw rebuild'.", EXIT_USAGE)
    args.target = None
    args.confirmed = False
    if args.fw_cmd == "info":
        _require_file(args.file)
        return dispatch("dfufile", "cli_fw_info", args, "fw info", fallback=_fw_info_fallback)
    if args.fw_cmd == "extract":
        _require_file(args.file)
        return dispatch("csrfs", "cli_fw_extract", args, "fw extract")
    # rebuild
    if not Path(args.directory).expanduser().is_dir():
        raise CLIError(f"Ordner nicht gefunden: {args.directory}")
    if args.base:
        _require_file(args.base)
    out = Path(args.output).expanduser()
    if out.exists() and not args.force:
        raise CLIError(f"Ausgabedatei existiert bereits: {out} (mit --force überschreiben)")
    return dispatch("csrfs", "cli_fw_rebuild", args, "fw rebuild")


def cmd_prompts(args: argparse.Namespace) -> int:
    if args.prompts_cmd is None:
        raise CLIError("Unterbefehl fehlt: 'prompts list', 'extract', 'replace' oder 'import'.",
                       EXIT_USAGE)
    args.target = None
    args.confirmed = False
    _require_file(args.firmware)
    if args.prompts_cmd == "replace":
        for item in args.set:
            if "=" not in item:
                raise CLIError(f"--set erwartet ID=DATEI, nicht {item!r}", EXIT_USAGE)
            _require_file(item.split("=", 1)[1])
    if args.prompts_cmd == "import" and not Path(args.folder).expanduser().is_dir():
        raise CLIError(f"Ordner nicht gefunden: {args.folder}", EXIT_USAGE)
    if args.prompts_cmd in ("replace", "import"):
        out = Path(args.output).expanduser()
        if out.exists() and not args.force:
            raise CLIError(f"Ausgabedatei existiert bereits: {out} (mit --force überschreiben)")
    return dispatch("prompts", "cli_prompts", args, f"prompts {args.prompts_cmd}")


def _require_file(path: str) -> None:
    if not Path(path).expanduser().is_file():
        raise CLIError(f"Datei nicht gefunden: {path}")


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="opensena",
        description="Sena Device Manager für Linux – Geräte erkennen, Firmware aktualisieren, "
                    "Einstellungen und Sprachansagen bearbeiten (inoffiziell).",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("-v", "--verbose", action="count", default=0, help="mehr Ausgaben (-vv: Debug)")
    p.add_argument("--libusb-debug", type=int, metavar="0-4", default=None,
                   help="libusb-Log-Level (setzt LIBUSB_DEBUG)")
    sub = p.add_subparsers(dest="command", metavar="BEFEHL")

    dev_help = "Gerät: VVVV:PPPP, BUS:ADRESSE, Port (1-2.3) oder Modellname (Standard: einziges Sena-Gerät)"

    sp = sub.add_parser("list", help="angeschlossene Sena-Geräte anzeigen")
    sp.add_argument("-a", "--all", action="store_true", help="alle USB-Geräte anzeigen")
    sp.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    sp.set_defaults(func=cmd_list)

    sp = sub.add_parser("info", help="Details zu einem Gerät (Deskriptoren, Treiber, Rechte)")
    sp.add_argument("-d", "--device", help=dev_help)
    sp.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    sp.add_argument("--bccmd", action="store_true",
                    help="zusätzlich Firmware-Infos per BCCMD abfragen (Modul bccmd)")
    sp.set_defaults(func=cmd_info)

    sp = sub.add_parser("settings", help="Einstellungen (PS-Keys) lesen/schreiben")
    ssub = sp.add_subparsers(dest="settings_cmd", metavar="get|set")
    g = ssub.add_parser("get", help="Einstellungen lesen")
    g.add_argument("-d", "--device", help=dev_help)
    g.add_argument("keys", nargs="*", metavar="SCHLÜSSEL", help="Name oder PS-Key-Nummer (0x…)")
    g.add_argument("--all", action="store_true", help="alle bekannten Einstellungen lesen")
    g.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    s = ssub.add_parser("set", help="Einstellung schreiben")
    s.add_argument("-d", "--device", help=dev_help)
    s.add_argument("key", metavar="SCHLÜSSEL")
    s.add_argument("value", metavar="WERT")
    s.add_argument("--dry-run", action="store_true", help="nur anzeigen, nichts schreiben")
    s.add_argument("-y", "--yes", action="store_true", help="ohne Rückfrage schreiben")
    sp.set_defaults(func=cmd_settings, settings_cmd=None)

    sp = sub.add_parser("update", help="Firmware aktualisieren (30K: HID, Altgeräte: CSR-USB-DFU)")
    sp.add_argument("-d", "--device", help=dev_help)
    sp.add_argument("--model", metavar="SCHLÜSSEL",
                    help="Modell im Sena-Index, z. B. 30K oder 30KV2 (sonst vom Gerät)")
    sp.add_argument("--language", metavar="SPRACHE",
                    help="Firmware-Sprache, z. B. German (Standard: erste im Index)")
    sp.add_argument("-f", "--file", metavar="DATEI", help="lokale Firmware-Datei (.dfu/.img) statt Download")
    sp.add_argument("--check", action="store_true", help="nur prüfen, ob eine neuere Firmware verfügbar ist")
    sp.add_argument("-n", "--dry-run", action="store_true", help="nur planen/prüfen, nichts flashen")
    sp.add_argument("-y", "--yes", action="store_true", help="ohne Rückfrage flashen")
    sp.add_argument("--cache-dir", metavar="ORDNER",
                    default=None,
                    help="Ablage für heruntergeladene Firmware (Standard: ~/.cache/opensena)")
    sp.set_defaults(func=cmd_update)

    sp = sub.add_parser("fw", help="Firmware-Dateien untersuchen/entpacken/neu bauen")
    fsub = sp.add_subparsers(dest="fw_cmd", metavar="info|extract|rebuild")
    f = fsub.add_parser("info", help="Aufbau einer Firmware-Datei anzeigen")
    f.add_argument("file", metavar="DATEI")
    f.add_argument("--json", action="store_true")
    f = fsub.add_parser("extract", help="Firmware in Bestandteile (Dateisystem, Prompts, …) zerlegen")
    f.add_argument("file", metavar="DATEI")
    f.add_argument("outdir", metavar="ZIELORDNER")
    f = fsub.add_parser("rebuild", help="Firmware aus einem entpackten Ordner neu bauen")
    f.add_argument("directory", metavar="ORDNER")
    f.add_argument("output", metavar="AUSGABE")
    f.add_argument("--base", metavar="DATEI", help="Original-Firmware als Vorlage (Header/Signaturen)")
    f.add_argument("--force", action="store_true", help="vorhandene Ausgabedatei überschreiben")
    sp.set_defaults(func=cmd_fw, fw_cmd=None)

    sp = sub.add_parser("prompts", help="Sprachansagen/Sounds der Firmware auflisten/exportieren/ersetzen")
    psub = sp.add_subparsers(dest="prompts_cmd", metavar="list|extract|replace|import")
    lang_help = "nur diese Sprache (EN, GM=Deutsch, FR, SP, IT, KR, JP, DC, RS, CN, FN)"
    q = psub.add_parser("list", help="enthaltene Ansagen auflisten")
    q.add_argument("firmware", metavar="FIRMWARE", help=".img von Sena oder vp.bin")
    q.add_argument("--lang", metavar="SPRACHE", help=lang_help)
    q.add_argument("--json", action="store_true")
    q = psub.add_parser("extract", help="Ansagen als WAV exportieren")
    q.add_argument("firmware", metavar="FIRMWARE", help=".img von Sena oder vp.bin")
    q.add_argument("outdir", metavar="ZIELORDNER")
    q.add_argument("--lang", metavar="SPRACHE", help=lang_help)
    q.add_argument("--raw", action="store_true", help="Rohdaten statt WAV schreiben")
    q = psub.add_parser("replace", help="Ansagen ersetzen und neue Firmware-Datei schreiben (flasht nicht)")
    q.add_argument("firmware", metavar="FIRMWARE", help=".img von Sena oder vp.bin")
    q.add_argument("output", metavar="AUSGABE")
    q.add_argument("--set", action="append", default=[], metavar="ID=AUDIO", required=True,
                   help="Ansage ersetzen, z. B. GM/5=ton.wav, EN/12=x.mp3, all/5=x.wav "
                        "(mehrfach möglich; jedes Format, das ffmpeg liest)")
    q.add_argument("--lang", metavar="SPRACHE", help="Sprache für IDs ohne Präfix")
    q.add_argument("--trim", action="store_true",
                   help="zu lange Ansagen auf den alten Platz kürzen (sicher)")
    q.add_argument("--grow", action="store_true",
                   help="vp.bin darf wachsen (Größe der Flash-Partition unbekannt!)")
    q.add_argument("--gain", type=float, default=0.0, metavar="DB",
                   help="Pegel relativ zur Original-Ansage in dB (Standard 0)")
    q.add_argument("--force", action="store_true", help="vorhandene Ausgabedatei überschreiben")
    q = psub.add_parser(
        "import", help="bearbeiteten Export-Ordner auf einmal einspielen (flasht nicht)",
        description="Spielt alle geänderten Dateien eines Ordners ein, aufgebaut wie beim Export: "
                    "ORDNER/GM/5.wav, ORDNER/EN/12.mp3 … und ORDNER/ALL/5.wav für alle Sprachen. "
                    "Unveränderte Exportdateien werden übersprungen. Ablauf: prompts extract → "
                    "Dateien bearbeiten oder ersetzen (z. B. in Audacity) → prompts import.")
    q.add_argument("firmware", metavar="FIRMWARE", help=".img von Sena oder vp.bin")
    q.add_argument("folder", metavar="ORDNER")
    q.add_argument("output", metavar="AUSGABE")
    q.add_argument("--lang", metavar="SPRACHE",
                   help="Sprache, wenn die Dateien direkt im Ordner liegen und er nicht so heißt")
    q.add_argument("--trim", action="store_true", help="zu lange Ansagen auf den alten Platz kürzen")
    q.add_argument("--gain", type=float, default=0.0, metavar="DB", help="Pegel in dB (Standard 0)")
    q.add_argument("--keep-level", action="store_true",
                   help="Pegel der Dateien behalten statt an die Original-Ansage anzugleichen")
    q.add_argument("--force", action="store_true", help="vorhandene Ausgabedatei überschreiben")
    sp.set_defaults(func=cmd_prompts, prompts_cmd=None)

    sp = sub.add_parser("gui", help="grafische Oberfläche starten (Qt-Fenster; ohne PySide6 im Browser)")
    sp.add_argument("--web", action="store_true", help="Browser-Oberfläche statt Qt-Fenster")
    sp.add_argument("--lang", choices=("en", "de"), help="Sprache der Oberfläche (Standard: Systemsprache)")
    sp.add_argument("--no-browser", action="store_true", help="(--web) kein Fenster öffnen, nur Adresse ausgeben")
    sp.add_argument("--port", type=int, default=0, help="(--web) fester Port (Standard: frei gewählt)")
    sp.add_argument("--keep-running", action="store_true",
                    help="(--web) nicht automatisch beenden, wenn die Seite geschlossen ist")
    sp.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    sp.add_argument("--install-desktop", action="store_true",
                    help="Eintrag „OpenSena“ ins Anwendungsmenü legen (~/.local/share/applications)")
    sp.set_defaults(func=cmd_gui)

    return p


def cmd_gui(args: argparse.Namespace) -> int:
    from . import appcore

    if args.install_desktop:
        path = appcore.install_desktop_entry()
        print(f"Menüeintrag angelegt: {path}")
        return EXIT_OK
    web = args.web or args.no_browser or args.port
    if not web:
        try:
            from . import qtapp
        except ImportError as exc:                    # PySide6 fehlt → Browser-Oberfläche
            print(f"Qt-Oberfläche nicht verfügbar ({exc}); starte die Browser-Oberfläche.",
                  file=sys.stderr)
        else:
            return qtapp.main(lang=args.lang, selftest=args.selftest)
    from . import webgui
    token = os.environ.get("OPENSENA_GUI_TOKEN") or None   # nur für Tests/Entwicklung
    return webgui.run(port=args.port, open_browser=not args.no_browser, token=token,
                      idle_exit=not args.keep_running)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose >= 2 else logging.INFO if args.verbose == 1 else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if args.libusb_debug is not None:
        os.environ["LIBUSB_DEBUG"] = str(args.libusb_debug)
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_USAGE
    from . import firmware_server, migrate
    migrate.cache(firmware_server.DEFAULT_CACHE)
    try:
        return args.func(args)
    except CLIError as exc:
        eprint(f"Fehler: {exc}")
        return exc.code
    except KeyboardInterrupt:
        eprint("Abgebrochen.")
        return 130
    except Exception as exc:  # USB-/Laufzeitfehler verständlich ausgeben
        from . import usbcore

        if isinstance(exc, (usbcore.USBError, usbcore.LibUSBUnavailable)):
            eprint(f"USB-Fehler: {exc}")
            if args.verbose >= 2:
                raise
            return EXIT_ERROR
        raise


if __name__ == "__main__":
    raise SystemExit(main())
