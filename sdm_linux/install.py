"""Ansagen aus der App auf ein 30K V2 übertragen (nur vp.bin, nur Linux).

Haupt-Firmware und zweiter Chip werden nie angesprochen (siehe hid30k.run_prompts_v2).
Freigeschaltet wird das über `dfu.PROMPTS_FLASH_ENABLED`; die Sperre gilt hier noch einmal,
nicht nur am Knopf.
"""
from __future__ import annotations

import contextlib
import shutil
import subprocess
from dataclasses import dataclass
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
    container = hid30k.parse_container(session.build())
    plan = hid30k.plan_from_container(container, model_pid=hid30k.PID_30K_V2_APP)
    hid30k.check_prompts_section(plan)
    main = next(s for s in plan.app_sections if s.type == 0)
    want = tuple(main.version[:3])
    if tuple(installed[:3]) != want:
        raise InstallError(_("The headset runs firmware {have}, but these voice prompts belong to {want}. "
                             "Load the matching firmware file.",
                             have=".".join(map(str, installed[:3])), want=".".join(map(str, want))))
    return Job(plan, dev["hidraw"][0], want)


@contextlib.contextmanager
def keep_awake():
    """Rechner während der Übertragung wach halten (soweit systemd-inhibit da ist)."""
    exe, proc = shutil.which("systemd-inhibit"), None
    if exe:
        with contextlib.suppress(OSError):
            proc = subprocess.Popen(
                [exe, "--what=sleep:idle:shutdown", "--who=SDM Linux", "--why=Voice prompts are being installed",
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
