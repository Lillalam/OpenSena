"""Aus der App auf ein 30K V2 übertragen (nur Linux): Ansagen oder die ganze Firmware.

* Ansagen (`prepare`/`run`): nur vp.bin, Haupt-Firmware und zweiter Chip bleiben unberührt.
* Firmware (`prepare_firmware`/`run_firmware`): alle drei Module, Ablauf wie Senas Programm
  (hid30k.run_update_v2). Haupt-Firmware und zweiter Chip müssen genau aus einer Datei stammen,
  die diese App von Sena geladen und geprüft hat (`remember_official`).

Freigeschaltet über `dfu.PROMPTS_FLASH_ENABLED` bzw. `dfu.REAL_FLASH_ENABLED`; die Sperren gelten
hier noch einmal, nicht nur am Knopf.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import appcore, dfu, hid30k
from .i18n import _
from .promptedit import PromptSession


class InstallError(Exception):
    pass


@dataclass
class Job:
    plan: hid30k.UpdatePlan
    node: str                       # /dev/hidrawN
    version: tuple                  # Haupt-Firmware, die auf dem Headset laufen muss
    image: bytes = field(default=b"", repr=False)      # die ganze gebaute Datei


def available(session: Optional[PromptSession]) -> bool:
    """Darf und kann die App die Ansagen dieser Firmware übertragen?"""
    return bool(dfu.PROMPTS_FLASH_ENABLED and appcore.IS_LINUX and session is not None
                and session.container is not None and session.model_pid == hid30k.PID_30K_V2_APP)


def prepare(session: PromptSession, dev_info: Optional[dict]) -> Job:
    """Prüft alles, bevor etwas gesendet wird. Baut die Ansagen, öffnet aber kein Gerät zum Schreiben."""
    if not available(session):
        raise InstallError(_("Installing voice prompts is not available for this firmware or system."))
    devs = [d for d in (dev_info or {}).get("devices", []) if d.get("pid") == hid30k.PID_30K_V2_APP]
    if len(devs) != 1 or not devs[0].get("hidraw"):
        raise InstallError(_("Connect exactly one Sena 30K V2 with a USB cable."))
    dev = devs[0]
    if not dev.get("access"):
        raise InstallError(_("There is no access to the headset yet. Set it up on the start page."))
    installed = appcore.read_installed_version(dev)
    if not installed:
        raise InstallError(_("The headset does not answer. Unplug it and plug it in again."))
    image = session.build()
    container = hid30k.parse_container(image)
    plan = hid30k.plan_from_container(container, model_pid=hid30k.PID_30K_V2_APP)
    hid30k.check_prompts_section(plan)
    main = next(s for s in plan.app_sections if s.type == 0)
    want = tuple(main.version[:3])
    if tuple(installed[:3]) != want:
        raise InstallError(_("The headset runs firmware {have}, but these voice prompts belong to {want}. "
                             "Load the matching firmware file.",
                             have=hid30k.version_text(installed), want=hid30k.version_text(main.version)))
    return Job(plan, dev["hidraw"][0], want, image)


def last_installed_path(cache_dir: str) -> str:
    """Kopie der zuletzt aufgespielten Ansagen (steht auch unter „Zuletzt benutzt“)."""
    return os.path.join(cache_dir, "eigene", "30K-V2-zuletzt-aufgespielt.img")


def _main_version(image: bytes) -> tuple:
    return tuple(next(s for s in hid30k.parse_container(image).sections if s.type == 0).version)


def remember(cache_dir: str, job: Job) -> None:
    """Kopie der aufgespielten Datei ablegen. Gehörte die bisherige Kopie zu einer anderen Firmware-Version,
    bleibt sie mit der Version im Namen erhalten – sonst wären nach einem Wechsel die eigenen Sounds weg."""
    path = last_installed_path(cache_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "rb") as fh:
            old = _main_version(fh.read())
        if old != _main_version(job.image):
            os.replace(path, f"{path[:-4]}-{hid30k.version_text(old)}.img")
    except (OSError, StopIteration, hid30k.Hid30kError):
        pass                                              # noch keine Kopie oder unlesbar
    with open(path + ".part", "wb") as fh:
        fh.write(job.image)
    os.replace(path + ".part", path)


def would_lose(session: PromptSession, cache_dir: str) -> list[tuple[str, int]]:
    """Ansagen, die beim letzten Aufspielen anders waren und jetzt überschrieben würden,
    ohne dass sie in dieser Sitzung ersetzt wurden → ``[(Sprache, Nummer)]``."""
    try:
        old = PromptSession.open(last_installed_path(cache_dir)).img
    except Exception:                                     # nie aufgespielt oder Kopie unlesbar
        return []
    touched = {t for r in session.replacements.values() for t in r.targets}
    base, lost = session.base_lang, []
    for lang in old.languages():
        if lang in session.give_up or lang not in session.img.languages():
            continue
        ids = set(session.img.prompt_ids(lang))
        for num in old.prompt_ids(lang):
            path = old.prompt_path(lang, num)
            if num not in ids or path in touched:
                continue
            was = old.read(path)
            if was == session.img.read(path):
                continue
            if lang != base and num in old.prompt_ids(base) and was == old.read(old.prompt_path(base, num)):
                continue                                  # hatte dort nur Platz abgegeben
            lost.append((lang, num))
    return lost


@contextlib.contextmanager
def keep_awake():
    """Rechner während der Übertragung wach halten (soweit systemd-inhibit da ist)."""
    exe, proc = shutil.which("systemd-inhibit"), None
    if exe:
        with contextlib.suppress(OSError):
            proc = subprocess.Popen(
                [exe, "--what=sleep:idle:shutdown", "--who=Device Manager for Sena",
                 "--why=Voice prompts are being installed",
                 "sleep", "1800"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        yield
    finally:
        if proc is not None:
            proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(5)


def _open(node: str):
    from . import hidraw
    dev = hidraw.HidrawDevice(node)
    try:
        if dev.get_raw_info()[1:] != (hid30k.VID_SENA, hid30k.PID_30K_V2_APP):
            raise InstallError(_("The headset does not answer. Unplug it and plug it in again."))
        dev.lock()                  # niemand sonst aus dieser App funkt dazwischen
    except BaseException:
        dev.close()
        raise
    return dev


def run(job: Job, report: Optional[Callable] = None, *, opener: Callable[[str], object] = _open) -> dict:
    """Überträgt die Ansagen. `report((stufe, erledigt, gesamt))`: check, prepare, write, finish."""
    if not dfu.PROMPTS_FLASH_ENABLED:
        raise InstallError(_("Installing voice prompts is not available for this firmware or system."))
    with keep_awake():
        return hid30k.run_prompts_v2(job.plan, lambda _pid: opener(job.node), dry_run=False,
                                     expect_version=job.version,
                                     stage=(lambda *a: report(a)) if report else None)


# --- Ganze Firmware ------------------------------------------------------------
def _official_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, "sena-module.json")


def _official(cache_dir: str) -> dict:
    try:
        with open(_official_path(cache_dir), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _digests(c: hid30k.Container) -> dict:
    """SHA-256 aller Module außer den Ansagen."""
    return {s.name: hashlib.sha256(s.data).hexdigest() for s in c.sections if s.type != 1}


def remember_official(cache_dir: str, path: str) -> None:
    """Nach einem geprüften Download von Sena: Prüfsummen der Module merken."""
    with open(path, "rb") as fh:
        c = hid30k.parse_container(fh.read())
    data = _official(cache_dir)
    data[os.path.basename(path)] = _digests(c)
    tmp = _official_path(cache_dir) + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1)
    os.replace(tmp, _official_path(cache_dir))


def firmware_available(session: Optional[PromptSession]) -> bool:
    return bool(dfu.REAL_FLASH_ENABLED and appcore.IS_LINUX and session is not None
                and session.container is not None and session.model_pid == hid30k.PID_30K_V2_APP)


def firmware_version(session: PromptSession) -> tuple:
    return tuple(next(s for s in session.container.sections if s.type == 0).version)


def prepare_firmware(session: PromptSession, dev_info: Optional[dict], cache_dir: str) -> Job:
    """Prüft alles, bevor etwas gesendet wird. Eigene Ansagen aus der Sitzung kommen mit."""
    if not firmware_available(session):
        raise InstallError(_("Installing this firmware is not available for this headset or system."))
    devs = [d for d in (dev_info or {}).get("devices", []) if d.get("pid") == hid30k.PID_30K_V2_APP]
    if len(devs) != 1 or not devs[0].get("hidraw") or not (devs[0].get("companion") or {}).get("hidraw"):
        raise InstallError(_("Connect exactly one Sena 30K V2 with a USB cable."))
    dev = devs[0]
    if not dev.get("access"):
        raise InstallError(_("There is no access to the headset yet. Set it up on the start page."))
    if not appcore.read_installed_version(dev):
        raise InstallError(_("The headset does not answer. Unplug it and plug it in again."))
    image = session.build()
    container = hid30k.parse_container(image)
    plan = hid30k.plan_from_container(container, model_pid=hid30k.PID_30K_V2_APP)
    hid30k.check_prompts_section(plan)
    if [(s.type, s.ident) for s in container.sections] != [(0, 0), (1, 1), (3, 1)]:
        raise InstallError(_("This firmware file is built differently from the ones this app knows. "
                             "It is not installed."))
    if _digests(container) not in _official(cache_dir).values():
        raise InstallError(_("This app has not yet checked this firmware against Sena's server. "
                             "Choose the version on the Firmware page and click “Download” first."))
    main = plan.app_sections[0]
    return Job(plan, dev["hidraw"][0], tuple(main.version), image)


def _open_pid(pid: int):
    """Genau ein Gerät mit dieser PID öffnen und sperren (der Knoten ändert sich beim Neustart)."""
    from . import hidraw
    found = hidraw.find_hidraw(hid30k.VID_SENA, pid)
    if not found:
        raise hid30k.DeviceNotPresent(f"0x{pid:04x}")
    if len(found) != 1:
        raise InstallError(_("Connect exactly one Sena 30K V2 with a USB cable."))
    dev = hidraw.HidrawDevice(found[0])
    try:
        dev.lock()
    except BaseException:
        dev.close()
        raise
    return dev


def run_firmware(job: Job, report: Optional[Callable] = None, *,
                 opener: Callable[[int], object] = _open_pid, sleep: Optional[Callable] = None) -> dict:
    """Überträgt alle drei Module. Ergebnis `version`: was das Headset danach meldet (oder None)."""
    if not dfu.REAL_FLASH_ENABLED:
        raise InstallError(_("Installing this firmware is not available for this headset or system."))
    extra = {"sleep": sleep} if sleep else {}
    with keep_awake():
        return hid30k.run_update_v2(job.plan, opener, dry_run=False,
                                    stage=(lambda *a: report(a)) if report else None, **extra)
