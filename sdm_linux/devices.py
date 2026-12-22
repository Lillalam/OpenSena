"""Sena-Modelltabelle und Erkennung angeschlossener Geräte.

* :data:`MODELS` – statische Tabelle ``(vid, pid) → ModelInfo``, erzeugt aus
  der Treiber-INF der Windows-App (``tools/gen_devices.py``).
* :func:`detect` – findet angeschlossene Sena-/CSR-Geräte (libusb, Fallback
  sysfs) inklusive Interfaces, USB-Klassen und gebundener Kernel-Treiber.
  So sieht man sofort, ob z. B. ``btusb`` das Headset beansprucht.
* :func:`dfu_pid_candidates` – mögliche PIDs, unter denen sich ein Gerät im
  DFU-/Bootloader-Modus neu meldet.

Rein lesend: hier wird nichts an ein Gerät gesendet.
"""

from __future__ import annotations

import glob
import os
from dataclasses import asdict, dataclass, field
from typing import Iterable

SENA_VID = 0x092B
CSR_VID = 0x0A12

#: Generische Sena-DFU-PID ("Sena Bluetooth Device in DFU mode")
SENA_GENERIC_DFU_PID = 0xFFFF
#: Generische CSR-PIDs: 0x0001 = beliebiger CSR-BlueCore-Bluetooth-Dongle,
#: 0xFFFF = CSR BlueCore im DFU-Modus.
CSR_GENERIC_BT_PID = 0x0001
CSR_DFU_PID = 0xFFFF

#: Vendor-IDs, die :func:`detect` standardmäßig betrachtet.
KNOWN_VIDS: frozenset[int] = frozenset({SENA_VID, CSR_VID})


@dataclass(frozen=True)
class ModelInfo:
    vid: int
    pid: int
    key: str
    name: str
    brand: str
    dfu: bool

    @property
    def generic(self) -> bool:
        """True für generische CSR-IDs (kein bestimmtes Sena-Modell)."""
        return self.vid == CSR_VID or (self.vid == SENA_VID and self.pid == SENA_GENERIC_DFU_PID)

    @property
    def base_key(self) -> str:
        """INF-Schlüssel ohne ``DFU``-Suffix (verbindet Normal- und DFU-Eintrag)."""
        k = self.key
        return k[:-3] if self.dfu and k.upper().endswith("DFU") else k

    @property
    def usb_id(self) -> str:
        return f"{self.vid:04x}:{self.pid:04x}"


# BEGIN GENERATED MODEL TABLE
# Erzeugt von tools/gen_devices.py aus SenaBluetoothDeviceUSB.inf – nicht von Hand ändern.
INF_DRIVER_VER: str | None = '11/27/2020,2.5.5.9'

# (vid, pid, inf_key, name, brand, dfu)
_RAW_MODELS: tuple[tuple[int, int, str, str, str, bool], ...] = (
    (0x092B, 0x2010, 'SXCOM', 'Nexx SX.COM', 'Nexx', False),
    (0x092B, 0x2011, 'SXCOM2', 'Nexx SX.COM2', 'Nexx', False),
    (0x092B, 0x2020, 'XCOM', 'Nexx X-COM', 'Nexx', False),
    (0x092B, 0x2031, 'XCOM2', 'X-COM2', 'Nexx', False),
    (0x092B, 0x2041, 'XCOM2', 'X-COM2', 'Nexx', False),
    (0x092B, 0x2110, 'JSS', 'CABERG Just Speak S', 'CABERG', False),
    (0x092B, 0x2120, 'JSE', 'CABERG JSE', 'CABERG', False),
    (0x092B, 0x2210, 'A-CONNECT', 'ALPINESTARS A-CONNECT', 'ALPINESTARS', False),
    (0x092B, 0x2310, 'I303S', 'I303S', 'GIVI', False),
    (0x092B, 0x3010, 'GP10', 'Sena Bluetooth Audio Pack', 'Sena', False),
    (0x092B, 0x3020, 'PRISM', 'Sena PRISM', 'Sena', False),
    (0x092B, 0x3061, 'R1PRO', 'Sena R1 Pro', 'Sena', False),
    (0x092B, 0x3111, '30K', 'Sena 30K', 'Sena', False),
    (0x092B, 0x4010, 'Solo', 'Sena Solo', 'Sena', False),
    (0x092B, 0x4020, 'SMH3', 'Sena SMH3', 'Sena', False),
    (0x092B, 0x4021, '3S', 'Sena 3S', 'Sena', False),
    (0x092B, 0x4030, 'SMH1', 'Sena SMH1', 'Sena', False),
    (0x092B, 0x4040, 'SNOWTALK', 'Sena Snowtalk', 'Sena', False),
    (0x092B, 0x4110, 'EXPAND', 'Sena EXPAND', 'Sena', False),
    (0x092B, 0x4111, 'HDEXPAND', 'Boom Audio EXPAND', 'HD', False),
    (0x092B, 0x4112, 'HDEXPAND3', 'Boom! Audio EXPAND2.0', 'HD', False),
    (0x092B, 0x4113, 'HDEXPAND2', 'Expand Boom', 'HD', False),
    (0x092B, 0x4120, 'BT10', 'Sena BT10', 'Sena', False),
    (0x092B, 0x4130, 'BT5', 'Sena BT5', 'Sena', False),
    (0x092B, 0x4211, '20S', 'Sena 20S', 'Sena', False),
    (0x092B, 0x4221, '20S', 'Sena 20S', 'Sena', False),
    (0x092B, 0x4611, '20B', 'HJC 20B', 'HJC', False),
    (0x092B, 0x4621, '20B', 'HJC 20B', 'HJC', False),
    (0x092B, 0x4D05, 'SMH5', 'Sena SMH5', 'Sena', False),
    (0x092B, 0x4D10, 'SMH10', 'Sena SMH10', 'Sena', False),
    (0x092B, 0x4D15, 'SMH5FM', 'Sena SMH5-FM', 'Sena', False),
    (0x092B, 0x4D20, 'SMH10R', 'Sena SMH10R', 'Sena', False),
    (0x092B, 0x4D21, 'BMWSMH10R', 'BMW SMH10R', 'BMW', False),
    (0x092B, 0x4D25, 'SH10', 'Sena SH10', 'Sena', False),
    (0x092B, 0x4D30, 'SMH10ADC', 'Sena SMH10', 'Sena', False),
    (0x092B, 0x4D35, 'SMH5EV', 'Sena SMH5', 'Sena', False),
    (0x092B, 0x4D40, 'SMH10MIC', 'Sena SMH10', 'Sena', False),
    (0x092B, 0x4D45, 'SMH5FMXTAL', 'Sena SMH5-FM', 'Sena', False),
    (0x092B, 0x4D50, 'SMH10RMIC', 'Sena SMH10R', 'Sena', False),
    (0x092B, 0x4D55, 'SMH5EVMIC', 'Sena SMH5', 'Sena', False),
    (0x092B, 0x4D65, 'SMH5FMMIC', 'Sena SMH5-FM', 'Sena', False),
    (0x092B, 0x4D75, 'SMH5MULTICOM', 'Sena SMH5 Multi-com', 'Sena', False),
    (0x092B, 0x4D85, 'SMH5FMBP', 'Sena SMH5FM-BP', 'Sena', False),
    (0x092B, 0x5010, 'SPH10', 'Sena SPH10', 'Sena', False),
    (0x092B, 0x5011, 'HDSPH10', 'H-D SPH10', 'HD', False),
    (0x092B, 0x5020, 'SPH10S', 'Sena SPH10S', 'Sena', False),
    (0x092B, 0x5030, 'SPH10H', 'Sena SPH10H', 'Sena', False),
    (0x092B, 0x5040, 'SPH10HFM', 'Sena SPH10H-FM', 'Sena', False),
    (0x092B, 0x5050, 'SPH10HFMXTAL', 'Sena SPH10H-FM', 'Sena', False),
    (0x092B, 0x5060, 'SPH10ADC', 'Sena SPH10', 'Sena', False),
    (0x092B, 0x5061, 'SPH10HW', 'Sena SPH10', 'Sena', False),
    (0x092B, 0x5070, 'SPH10SADC', 'Sena SPH10S', 'Sena', False),
    (0x092B, 0x5080, 'SPH10HADC', 'Sena SPH10H', 'Sena', False),
    (0x092B, 0x5210, 'SR10', 'Sena SR10', 'Sena', False),
    (0x092B, 0x5310, 'SM10', 'Sena SM10', 'Sena', False),
    (0x092B, 0x5421, 'AGVARK', 'AGV ARK', 'AGV', False),
    (0x092B, 0x5511, '10C', '10C', 'Sena', False),
    (0x092B, 0x5535, '5S', 'Sena 5S', 'Sena', False),
    (0x092B, 0x5571, '10CEVO', 'Sena 10C EVO', 'Sena', False),
    (0x092B, 0x5615, '10U_GT-AIR', '10U GT-Air', 'Sena', False),
    (0x092B, 0x5616, '10U_NEOTEC', '10U Neotec', 'Sena', False),
    (0x092B, 0x5625, '10U_C3', '10U C3/C3Pro', 'Sena', False),
    (0x092B, 0x5626, '10U_ARAI', '10U Arai', 'Sena', False),
    (0x092B, 0x5628, 'SC10U', 'Schuberth SC10U', 'Schuberth', False),
    (0x092B, 0x5711, 'TUFFTALK', 'Tufftalk', 'Sena', False),
    (0x092B, 0x6000, '10B', 'HJC 10B', 'HJC', False),
    (0x092B, 0x6015, 'NOLANB901R', 'B901R', 'Nolan', False),
    (0x092B, 0x6017, 'NOLANB901K', 'B901K', 'Nolan', False),
    (0x092B, 0x6019, 'NOLANB901S', 'B901S', 'Nolan', False),
    (0x092B, 0x6021, 'NOLANB601R', 'B601R', 'Nolan', False),
    (0x092B, 0x6023, 'NOLANB601S', 'B601S', 'Nolan', False),
    (0x092B, 0x6025, 'NOLANB601X', 'B601X', 'Nolan', False),
    (0x092B, 0x6110, 'DWO-5', 'BiLT DWO-5', 'BiLT', False),
    (0x092B, 0x6111, 'DWO-5PRO', 'BiLT DWO5-PRO', 'BiLT', False),
    (0x092B, 0x6120, 'LINKIN', 'LINKIN', 'LINKIN', False),
    (0x092B, 0x6121, 'LINKIN2', 'LRPIII', 'LINKIN', False),
    (0x092B, 0x6211, '10UPAD', 'Sena 10Upad', 'Sena', False),
    (0x092B, 0x6420, 'PRORIDE', 'Sena Pro Ride', 'Sena', False),
    (0x092B, 0x6430, 'ECONO', 'Sena Econo', 'Sena', False),
    (0x092B, 0x6440, 'OUTSTAR', 'OUTSTAR', 'Sena', False),
    (0x092B, 0x6450, 'OUTRUSH', 'OUTRUSH', 'Sena', False),
    (0x092B, 0x6460, 'M10', 'M10', 'Parani', False),
    (0x092B, 0x6470, 'PRORIDE2', 'ProRide2', 'Sena', False),
    (0x092B, 0x6480, 'A10', 'A10', 'Parani', False),
    (0x092B, 0x6490, 'A20', 'A20', 'Parani', False),
    (0x092B, 0xA010, 'SXCOMDFU', 'Nexx SX.COM DFU', 'Nexx', True),
    (0x092B, 0xA011, 'SXCOM2DFU', 'Nexx SX.COM2 DFU', 'Nexx', True),
    (0x092B, 0xA020, 'XCOMDFU', 'Nexx X-COM DFU', 'Nexx', True),
    (0x092B, 0xA031, 'XCOM2DFU', 'X-COM2', 'Nexx', True),
    (0x092B, 0xA041, 'XCOM2DFU', 'X-COM2', 'Nexx', True),
    (0x092B, 0xA110, 'JSSDFU', 'CABERG Just Speak S DFU', 'CABERG', True),
    (0x092B, 0xA120, 'JSEDFU', 'CABERG JSE DFU', 'CABERG', True),
    (0x092B, 0xA210, 'A-CONNECTDFU', 'ALPINESTARS A-CONNECT DFU', 'ALPINESTARS', True),
    (0x092B, 0xA310, 'I303SDFU', 'I303S DFU', 'GIVI', True),
    (0x092B, 0xB010, 'GP10DFU', 'Sena Bluetooth Audio Pack DFU', 'Sena', True),
    (0x092B, 0xB020, 'PRISMDFU', 'Sena PRISM DFU', 'Sena', True),
    (0x092B, 0xC010, 'SoloDFU', 'Sena Solo DFU', 'Sena', True),
    (0x092B, 0xC020, 'SMH3DFU', 'Sena SMH3 DFU', 'Sena', True),
    (0x092B, 0xC021, '3SDFU', 'Sena 3S DFU', 'Sena', True),
    (0x092B, 0xC030, 'SMH1DFU', 'Sena SMH1 DFU', 'Sena', True),
    (0x092B, 0xC040, 'SNOWTALKDFU', 'Sena Snowtalk DFU', 'Sena', True),
    (0x092B, 0xC110, 'EXPANDDFU', 'Sena EXPAND DFU', 'Sena', True),
    (0x092B, 0xC111, 'HDEXPANDDFU', 'Boom Audio EXPAND DFU', 'HD', True),
    (0x092B, 0xC112, 'HDEXPAND3DFU', 'Boom! Audio EXPAND2.0 DFU', 'HD', True),
    (0x092B, 0xC113, 'HDEXPAND2DFU', 'Expand Boom DFU', 'HD', True),
    (0x092B, 0xC120, 'BT10DFU', 'Sena BT10 DFU', 'Sena', True),
    (0x092B, 0xC130, 'BT5DFU', 'Sena BT5 DFU', 'Sena', True),
    (0x092B, 0xC211, '20SDFU', 'Sena 20S DFU', 'Sena', True),
    (0x092B, 0xC221, '20SDFU', 'Sena 20S DFU', 'Sena', True),
    (0x092B, 0xCD05, 'SMH5DFU', 'Sena SMH5 DFU', 'Sena', True),
    (0x092B, 0xCD10, 'SMH10DFU', 'Sena SMH10 DFU', 'Sena', True),
    (0x092B, 0xCD15, 'SMH5FMDFU', 'Sena SMH5-FM DFU', 'Sena', True),
    (0x092B, 0xCD20, 'SMH10RDFU', 'Sena SMH10R DFU', 'Sena', True),
    (0x092B, 0xCD21, 'BMWSMH10RDFU', 'BMW SMH10R DFU', 'BMW', True),
    (0x092B, 0xCD25, 'SH10DFU', 'Sena SH10 DFU', 'Sena', True),
    (0x092B, 0xCD30, 'SMH10ADCDFU', 'Sena SMH10 DFU', 'Sena', True),
    (0x092B, 0xCD35, 'SMH5EVDFU', 'Sena SMH5 DFU', 'Sena', True),
    (0x092B, 0xCD40, 'SMH10MICDFU', 'Sena SMH10 DFU', 'Sena', True),
    (0x092B, 0xCD45, 'SMH5FMXTALDFU', 'Sena SMH5-FM DFU', 'Sena', True),
    (0x092B, 0xCD50, 'SMH10RMICDFU', 'Sena SMH10R DFU', 'Sena', True),
    (0x092B, 0xCD55, 'SMH5EVMICDFU', 'Sena SMH5 DFU', 'Sena', True),
    (0x092B, 0xCD65, 'SMH5FMMICDFU', 'Sena SMH5-FM DFU', 'Sena', True),
    (0x092B, 0xCD75, 'SMH5MULTICOMDFU', 'Sena SMH5 Multi-com DFU', 'Sena', True),
    (0x092B, 0xCD85, 'SMH5FMBPDFU', 'Sena SMH5FM-BP DFU', 'Sena', True),
    (0x092B, 0xD010, 'SPH10DFU', 'Sena SPH10 DFU', 'Sena', True),
    (0x092B, 0xD011, 'HDSPH10DFU', 'H-D SPH10 DFU', 'HD', True),
    (0x092B, 0xD020, 'SPH10SDFU', 'Sena SPH10S DFU', 'Sena', True),
    (0x092B, 0xD030, 'SPH10HDFU', 'Sena SPH10H DFU', 'Sena', True),
    (0x092B, 0xD040, 'SPH10HFMDFU', 'Sena SPH10H-FM DFU', 'Sena', True),
    (0x092B, 0xD050, 'SPH10HFMXTALDFU', 'Sena SPH10H-FM DFU', 'Sena', True),
    (0x092B, 0xD060, 'SPH10ADCDFU', 'Sena SPH10 DFU', 'Sena', True),
    (0x092B, 0xD061, 'SPH10HWDFU', 'Sena SPH10 DFU', 'Sena', True),
    (0x092B, 0xD070, 'SPH10SADCDFU', 'Sena SPH10S DFU', 'Sena', True),
    (0x092B, 0xD080, 'SPH10HADCDFU', 'Sena SPH10H DFU', 'Sena', True),
    (0x092B, 0xD210, 'SR10DFU', 'Sena SR10 DFU', 'Sena', True),
    (0x092B, 0xD310, 'SM10DFU', 'Sena SM10 DFU', 'Sena', True),
    (0x092B, 0xE000, '10BDFU', 'HJC 10B DFU', 'HJC', True),
    (0x092B, 0xE020, 'NOLANB601RDFU', 'B601R DFU', 'Nolan', True),
    (0x092B, 0xE022, 'NOLANB601SDFU', 'B601S DFU', 'Nolan', True),
    (0x092B, 0xE024, 'NOLANB601XDFU', 'B601X DFU', 'Nolan', True),
    (0x092B, 0xE110, 'DWO-5DFU', 'BiLT DWO-5 DFU', 'BiLT', True),
    (0x092B, 0xE111, 'DWO-5PRODFU', 'BiLT DWO5-PRO DFU', 'BiLT', True),
    (0x092B, 0xE120, 'LINKINDFU', 'LINKIN DFU', 'LINKIN', True),
    (0x092B, 0xE121, 'LINKIN2DFU', 'LRPIII DFU', 'LINKIN', True),
    (0x092B, 0xE211, '10UPADDFU', 'Sena 10Upad DFU', 'Sena', True),
    (0x092B, 0xE420, 'PRORIDEDFU', 'Sena Pro Ride DFU', 'Sena', True),
    (0x092B, 0xE430, 'ECONODFU', 'Sena Econo DFU', 'Sena', True),
    (0x092B, 0xE440, 'OUTSTARDFU', 'OUTSTAR DFU', 'Sena', True),
    (0x092B, 0xE450, 'OUTRUSHDFU', 'OUTRUSH DFU', 'Sena', True),
    (0x092B, 0xE460, 'M10DFU', 'M10 DFU', 'Parani', True),
    (0x092B, 0xE470, 'PRORIDE2DFU', 'ProRide2 DFU', 'Sena', True),
    (0x092B, 0xE480, 'A10DFU', 'A10 DFU', 'Parani', True),
    (0x092B, 0xE490, 'A20DFU', 'A20 DFU', 'Parani', True),
    (0x092B, 0xFFFF, 'SenaBluetoothDeviceDFU', 'Sena Bluetooth Device in DFU mode', 'Sena', True),
    (0x0A12, 0x0001, 'BlueCore', 'CSR BlueCore Bluetooth', 'CSR', False),
    (0x0A12, 0xFFFF, 'BlueCoreDFU', 'CSR BlueCore in DFU mode', 'CSR', True),
)
# END GENERATED MODEL TABLE

#: Modelle, die NICHT in der INF stehen, sondern aus der EXE-Analyse stammen
#: (research/exe-other-paths.md: HID-Erkennung @0x4c1030, Modell-Switch @0x775880,
#: Update-Thread 0x722170 / 0x716f70). Der 30K läuft über HID (UsagePage 0xFF00)
#: mit PID 0x3110; die INF-PID 0x3111 verwendet die EXE nirgends.
#: Von Hand gepflegt – nicht vom Generator erzeugt.
_EXE_MODELS: tuple[tuple[int, int, str, str, str, bool], ...] = (
    (0x092B, 0x3110, '30K', 'Sena 30K', 'Sena', False),
    (0x092B, 0x3120, '30KDFU', 'Sena 30K (zweiter Chip)', 'Sena', True),
    (0x092B, 0x3211, '30KV2', 'Sena 30K (V2)', 'Sena', False),
    (0x092B, 0x3220, '30KV2DFU', 'Sena 30K V2 (zweiter Chip)', 'Sena', True),
)

#: Zweiter Chip im selben Headset -> Hauptchip. Am echten 30K V2 (2026-12-22) sind 0x3211 und
#: 0x3220 im normalen Betrieb gleichzeitig da; 0x3220 allein heißt also nicht „Update läuft“,
#: solange der Hauptchip sichtbar ist. Fürs 30K (0x3120) aus der EXE abgeleitet, nicht am Gerät gesehen.
COMPANION_OF: dict[tuple[int, int], tuple[int, int]] = {
    (0x092B, 0x3120): (0x092B, 0x3110),
    (0x092B, 0x3220): (0x092B, 0x3211),
}

MODELS: dict[tuple[int, int], ModelInfo] = {
    (vid, pid): ModelInfo(vid, pid, key, name, brand, dfu)
    for vid, pid, key, name, brand, dfu in (*_RAW_MODELS, *_EXE_MODELS)
}

#: Modelle, mit denen sdm-linux primär entwickelt/getestet wird (Sena 30K:
#: HID-PID 0x3110 laut EXE, 0x3111 laut INF).
PRIMARY_MODELS: tuple[tuple[int, int], ...] = ((SENA_VID, 0x3110), (SENA_VID, 0x3111))


def lookup(vid: int, pid: int) -> ModelInfo | None:
    """Modell zu VID/PID oder None."""
    return MODELS.get((vid, pid))


def model_name(vid: int, pid: int) -> str:
    """Anzeigename (bzw. ``"unbekannt (vvvv:pppp)"``)."""
    m = lookup(vid, pid)
    return m.name if m else f"unbekannt ({vid:04x}:{pid:04x})"


def find_by_name(text: str) -> list[ModelInfo]:
    """Modelle, deren Name oder INF-Schlüssel ``text`` enthält (ohne Groß-/Kleinschreibung)."""
    t = text.strip().lower()
    if not t:
        return []
    exact = [m for m in MODELS.values() if t in (m.name.lower(), m.key.lower())]
    if exact:
        return exact
    return [m for m in MODELS.values() if t in m.name.lower() or t in m.key.lower()]


def is_candidate(vid: int, pid: int) -> bool:
    """True, wenn VID/PID ein Sena-Gerät (oder CSR-DFU) sein könnte."""
    if vid == SENA_VID:
        return True
    return (vid, pid) in MODELS and (vid, pid) != (CSR_VID, CSR_GENERIC_BT_PID)


def dfu_pid_candidates(pid: int, vid: int = SENA_VID) -> list[tuple[int, int]]:
    """Mögliche ``(vid, pid)``-Paare im DFU-Modus für ein Gerät im Normalmodus.

    Reihenfolge: (1) DFU-Eintrag mit gleichem INF-Schlüssel, (2) Heuristik
    ``pid | 0x8000`` (bei den meisten Sena-Modellen so, z. B. 0x4010 →
    0xC010), (3) generische Sena-DFU-PID 0xFFFF, (4) CSR-DFU 0a12:ffff.
    Für den 30K (0x3111) enthält die INF keinen DFU-Eintrag – dort sind
    0xB111/0xFFFF nur Kandidaten und müssen am Gerät bestätigt werden.
    """
    out: list[tuple[int, int]] = []

    def add(item: tuple[int, int]) -> None:
        if item not in out and item != (vid, pid):
            out.append(item)

    m = lookup(vid, pid)
    if m is not None and m.dfu:
        return [(vid, pid)]
    if m is not None:
        for other in MODELS.values():
            if other.dfu and other.vid == vid and other.base_key.lower() == m.key.lower():
                add((other.vid, other.pid))
    if vid == SENA_VID:
        add((vid, pid | 0x8000))
        add((SENA_VID, SENA_GENERIC_DFU_PID))
    add((CSR_VID, CSR_DFU_PID))
    return out


# ---------------------------------------------------------------------------
# Erkennung
# ---------------------------------------------------------------------------


@dataclass
class EndpointInfo:
    address: int
    direction: str
    transfer_type: str
    max_packet_size: int
    interval: int

    def __str__(self) -> str:
        return f"0x{self.address:02x} {self.direction} {self.transfer_type}/{self.max_packet_size}"


@dataclass
class InterfaceInfo:
    number: int
    alt_setting: int
    interface_class: int
    interface_subclass: int
    interface_protocol: int
    class_name: str
    driver: str | None = None
    endpoints: list[EndpointInfo] = field(default_factory=list)

    @property
    def class_triple(self) -> str:
        return f"{self.interface_class:02x}/{self.interface_subclass:02x}/{self.interface_protocol:02x}"

    @property
    def is_bluetooth(self) -> bool:
        return self.interface_class == 0xE0 and self.interface_subclass == 0x01

    @property
    def is_dfu(self) -> bool:
        return self.interface_class == 0xFE and self.interface_subclass == 0x01

    @property
    def is_hid(self) -> bool:
        return self.interface_class == 0x03


@dataclass
class DetectedDevice:
    bus: int
    address: int
    port_path: str
    vid: int
    pid: int
    name: str
    model: ModelInfo | None
    manufacturer: str | None = None
    product: str | None = None
    serial: str | None = None
    bcd_device: int = 0
    bcd_usb: int = 0
    speed: str = "unbekannt"
    device_class: int = 0
    interfaces: list[InterfaceInfo] = field(default_factory=list)
    usbfs_path: str = ""
    sysfs_path: str | None = None
    writable: bool = False
    hidraw: list[str] = field(default_factory=list)
    source: str = "libusb"  # "libusb" oder "sysfs"

    # -- abgeleitete Eigenschaften ----------------------------------------

    @property
    def usb_id(self) -> str:
        return f"{self.vid:04x}:{self.pid:04x}"

    @property
    def is_sena(self) -> bool:
        return self.vid == SENA_VID

    @property
    def in_dfu_mode(self) -> bool:
        """Gerät meldet sich als DFU-Bootloader (PID aus INF oder DFU-Klasse Protokoll 2)."""
        if self.model is not None and self.model.dfu:
            return True
        return any(i.is_dfu and i.interface_protocol == 0x02 for i in self.interfaces)

    @property
    def has_dfu_runtime(self) -> bool:
        return any(i.is_dfu and i.interface_protocol == 0x01 for i in self.interfaces)

    @property
    def mode(self) -> str:
        return "dfu" if self.in_dfu_mode else "normal"

    @property
    def kernel_drivers(self) -> dict[int, str | None]:
        out: dict[int, str | None] = {}
        for i in self.interfaces:
            if i.number not in out or i.driver:
                out[i.number] = i.driver
        return out

    @property
    def btusb_bound(self) -> list[int]:
        """Interface-Nummern, an die ``btusb`` gebunden ist."""
        return sorted(n for n, drv in self.kernel_drivers.items() if drv == "btusb")

    @property
    def bcd_device_str(self) -> str:
        return f"{(self.bcd_device >> 8) & 0xFF:x}.{self.bcd_device & 0xFF:02x}"

    def hints(self) -> list[str]:
        """Hinweise zu Rechten/Treibern für die Ausgabe in der CLI."""
        out: list[str] = []
        if not self.writable:
            out.append(
                f"Kein Schreibzugriff auf {self.usbfs_path} – udev-Regel "
                "udev/60-sdm-linux.rules installieren und Gerät neu einstecken (siehe README)."
            )
        if self.btusb_bound:
            nums = ", ".join(str(n) for n in self.btusb_bound)
            out.append(
                f"btusb hat Interface(s) {nums} gebunden – sdm-linux löst den Treiber bei Bedarf "
                "selbst (detach) und bindet ihn danach wieder an; dauerhaft vermeiden: siehe "
                "udev-Regel (Abschnitt btusb)."
            )
        if self.model is not None and self.model.generic and not self.is_sena:
            if self.pid == CSR_GENERIC_BT_PID:
                out.append("Generischer CSR-Bluetooth-Dongle – vermutlich kein Sena-Gerät.")
        return out

    def to_dict(self) -> dict:
        d = asdict(self)
        d.update(
            usb_id=self.usb_id,
            mode=self.mode,
            has_dfu_runtime=self.has_dfu_runtime,
            btusb_bound=self.btusb_bound,
            dfu_candidates=[f"{v:04x}:{p:04x}" for v, p in dfu_pid_candidates(self.pid, self.vid)]
            if not self.in_dfu_mode else [],
        )
        return d

    def find_usb_device(self, context):  # -> usbcore.Device
        """Das zugehörige :class:`usbcore.Device` in ``context`` suchen
        (gleicher Bus/Adresse); wirft ``USBNotFoundError``, wenn es weg ist."""
        from . import usbcore

        for dev in context.find(self.vid, self.pid):
            if (dev.bus, dev.address) == (self.bus, self.address):
                return dev
            dev.close()
        raise usbcore.USBNotFoundError(
            usbcore.LIBUSB_ERROR_NOT_FOUND, "find_usb_device",
            f"{self.usb_id} an Bus {self.bus:03d} Adresse {self.address:03d} nicht mehr vorhanden",
        )


# -- sysfs-Hilfen ---------------------------------------------------------

SYSFS_USB = "/sys/bus/usb/devices"


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _hidraw_nodes(sysfs_path: str | None) -> list[str]:
    """``/dev/hidrawN``-Knoten unterhalb eines USB-Geräts (sysfs)."""
    if not sysfs_path:
        return []
    out = []
    real = os.path.realpath(sysfs_path)
    for node in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        target = os.path.realpath(os.path.join(node, "device"))
        if not target.startswith(real + "/"):
            continue
        # direkt unter einem Interface dieses Geräts ("1-4:1.0"), nicht unter
        # einem Kindgerät eines Hubs ("1-4")
        first = target[len(real) + 1:].split("/", 1)[0]
        if ":" in first:
            out.append("/dev/" + os.path.basename(node))
    return out


def _sysfs_interface_details(sysfs_path: str | None) -> dict[tuple[int, int], str | None]:
    drivers: dict[tuple[int, int], str | None] = {}
    if not sysfs_path:
        return drivers
    for path in glob.glob(glob.escape(sysfs_path) + ":*"):
        num = _read(os.path.join(path, "bInterfaceNumber"))
        alt = _read(os.path.join(path, "bAlternateSetting")) or "0"
        if num is None:
            continue
        link = os.path.join(path, "driver")
        drv = os.path.basename(os.readlink(link)) if os.path.islink(link) else None
        try:
            drivers[(int(num, 16), int(alt.strip() or "0", 10))] = drv
        except ValueError:
            continue
    return drivers


def _driver_for(drivers: dict[tuple[int, int], str | None], number: int) -> str | None:
    for (num, _alt), drv in drivers.items():
        if num == number:
            return drv
    return None


def _from_usb_device(dev) -> DetectedDevice:
    """DetectedDevice aus einem ``usbcore.Device`` (ohne es zu öffnen)."""
    from . import usbcore

    desc = dev.descriptor
    strings = dev.cached_strings()
    sysfs = dev.sysfs_path
    drivers = _sysfs_interface_details(sysfs)
    interfaces: list[InterfaceInfo] = []
    try:
        cfg = dev.active_config_descriptor()
    except usbcore.USBError:
        cfg = None
        if desc.num_configurations:
            try:
                cfg = dev.config_descriptor(0)
            except usbcore.USBError:
                cfg = None
    if cfg is not None:
        for alt in cfg.altsettings():
            interfaces.append(InterfaceInfo(
                number=alt.number,
                alt_setting=alt.alt_setting,
                interface_class=alt.interface_class,
                interface_subclass=alt.interface_subclass,
                interface_protocol=alt.interface_protocol,
                class_name=alt.class_name,
                driver=_driver_for(drivers, alt.number),
                endpoints=[EndpointInfo(ep.address, ep.direction, ep.transfer_type_name,
                                        ep.max_packet_size, ep.interval) for ep in alt.endpoints],
            ))
    model = lookup(desc.vendor_id, desc.product_id)
    return DetectedDevice(
        bus=dev.bus,
        address=dev.address,
        port_path=dev.port_path,
        vid=desc.vendor_id,
        pid=desc.product_id,
        name=model.name if model else (strings.get("product") or f"{desc.vendor_id:04x}:{desc.product_id:04x}"),
        model=model,
        manufacturer=strings.get("manufacturer"),
        product=strings.get("product"),
        serial=strings.get("serial"),
        bcd_device=desc.bcd_device,
        bcd_usb=desc.bcd_usb,
        speed=dev.speed_name,
        device_class=desc.device_class,
        interfaces=interfaces,
        usbfs_path=dev.usbfs_path,
        sysfs_path=sysfs,
        writable=dev.has_write_access(),
        hidraw=_hidraw_nodes(sysfs),
        source="libusb",
    )


def _hex(path: str, default: int = 0) -> int:
    v = _read(path)
    try:
        return int(v, 16) if v else default
    except ValueError:
        return default


def _version_to_bcd(text: str | None) -> int:
    """sysfs-``version`` (z. B. ``" 2.10"``) → BCD ``0x0210``."""
    if not text:
        return 0
    major, _, minor = text.strip().partition(".")
    try:
        return (int(major, 16) << 8) | int((minor or "0")[:2].ljust(2, "0"), 16)
    except ValueError:
        return 0


def _detect_sysfs(vids: Iterable[int] | None) -> list[DetectedDevice]:
    """Fallback ohne libusb: nur sysfs (Interfaces ohne Endpoint-Details)."""
    from .usbcore import class_name  # reine Funktion, lädt keine libusb

    vidset = set(vids) if vids is not None else None
    out: list[DetectedDevice] = []
    for path in sorted(glob.glob(os.path.join(SYSFS_USB, "*"))):
        name = os.path.basename(path)
        if ":" in name or not os.path.isfile(os.path.join(path, "idVendor")):
            continue
        vid, pid = _hex(os.path.join(path, "idVendor")), _hex(os.path.join(path, "idProduct"))
        if vidset is not None and vid not in vidset:
            continue
        bus = int(_read(os.path.join(path, "busnum")) or 0)
        addr = int(_read(os.path.join(path, "devnum")) or 0)
        interfaces = []
        for ipath in sorted(glob.glob(glob.escape(path) + ":*")):
            cls, sub, proto = (_hex(os.path.join(ipath, f)) for f in
                               ("bInterfaceClass", "bInterfaceSubClass", "bInterfaceProtocol"))
            link = os.path.join(ipath, "driver")
            interfaces.append(InterfaceInfo(
                number=_hex(os.path.join(ipath, "bInterfaceNumber")),
                alt_setting=_hex(os.path.join(ipath, "bAlternateSetting")),
                interface_class=cls, interface_subclass=sub, interface_protocol=proto,
                class_name=class_name(cls, sub, proto),
                driver=os.path.basename(os.readlink(link)) if os.path.islink(link) else None,
            ))
        usbfs = f"/dev/bus/usb/{bus:03d}/{addr:03d}"
        model = lookup(vid, pid)
        speed = _read(os.path.join(path, "speed"))
        out.append(DetectedDevice(
            bus=bus, address=addr, port_path=name, vid=vid, pid=pid,
            name=model.name if model else (_read(os.path.join(path, "product")) or f"{vid:04x}:{pid:04x}"),
            model=model,
            manufacturer=_read(os.path.join(path, "manufacturer")),
            product=_read(os.path.join(path, "product")),
            serial=_read(os.path.join(path, "serial")),
            bcd_device=_hex(os.path.join(path, "bcdDevice")),
            bcd_usb=_version_to_bcd(_read(os.path.join(path, "version"))),
            speed=f"{speed} Mbit/s" if speed else "unbekannt",
            device_class=_hex(os.path.join(path, "bDeviceClass")),
            interfaces=interfaces,
            usbfs_path=usbfs,
            sysfs_path=path,
            writable=os.access(usbfs, os.R_OK | os.W_OK),
            hidraw=_hidraw_nodes(path),
            source="sysfs",
        ))
    return out


def detect(
    *,
    include_all: bool = False,
    vids: Iterable[int] | None = None,
    include_generic_csr: bool = False,
    context=None,
) -> list[DetectedDevice]:
    """Angeschlossene Sena-Geräte erkennen (rein lesend).

    * ``include_all`` – alle USB-Geräte zurückgeben (nicht nur Sena/CSR).
    * ``vids`` – eigene VID-Auswahl (Standard: :data:`KNOWN_VIDS`).
    * ``include_generic_csr`` – auch generische CSR-Bluetooth-Dongles
      (0a12:0001) melden; standardmäßig ausgeblendet.
    * ``context`` – vorhandener ``usbcore.Context`` (sonst wird ein eigener
      erzeugt und wieder geschlossen).

    Ohne nutzbare libusb wird automatisch auf sysfs zurückgegriffen.
    """
    wanted = None if include_all else set(vids if vids is not None else KNOWN_VIDS)

    def keep(vid: int, pid: int) -> bool:
        if include_all:
            return True
        if vid not in wanted:  # type: ignore[operator]
            return False
        if vid == CSR_VID and pid == CSR_GENERIC_BT_PID and not include_generic_csr:
            return False
        return True

    from . import usbcore

    try:
        ctx = context if context is not None else usbcore.Context()
    except (usbcore.LibUSBUnavailable, usbcore.USBError, OSError):
        # ohne nutzbare libusb: nur sysfs
        result = [d for d in _detect_sysfs(None if include_all else wanted) if keep(d.vid, d.pid)]
    else:
        try:
            result = []
            for dev in ctx.devices():
                try:
                    if keep(dev.vendor_id, dev.product_id):
                        result.append(_from_usb_device(dev))
                finally:
                    dev.close()
        finally:
            if context is None:
                ctx.close()
    result.sort(key=lambda d: (not d.is_sena, d.bus, d.address))
    return result


def format_device(d: DetectedDevice, *, verbose: bool = True) -> str:
    """Mehrzeilige, deutschsprachige Beschreibung für die CLI."""
    head = (
        f"{d.name}  [{d.usb_id}]  Bus {d.bus:03d} Gerät {d.address:03d}  Port {d.port_path}  {d.speed}"
    )
    if not verbose:
        return head
    lines = [head]
    mode = "DFU/Bootloader" if d.in_dfu_mode else "normal"
    if (d.vid, d.pid) in COMPANION_OF:
        mode = "zweiter Chip des Headsets (gehört zu %04x:%04x)" % COMPANION_OF[(d.vid, d.pid)]
    if not d.in_dfu_mode and d.has_dfu_runtime:
        mode += " (DFU-Runtime-Interface vorhanden)"
    lines.append(f"    Modus:       {mode}")
    if d.model is not None:
        lines.append(f"    Modell:      {d.model.name} (INF-Schlüssel {d.model.key}, Marke {d.model.brand or '?'})")
    strings = " / ".join(x or "–" for x in (d.manufacturer, d.product, d.serial))
    lines.append(f"    Strings:     {strings}  (Hersteller / Produkt / Seriennr.)")
    lines.append(f"    bcdDevice:   0x{d.bcd_device:04x} ({d.bcd_device_str})   USB {d.bcd_usb >> 8:x}.{d.bcd_usb & 0xFF:02x}")
    lines.append(f"    Zugriff:     {'ok' if d.writable else 'FEHLT'} ({d.usbfs_path})")
    if d.hidraw:
        lines.append(f"    hidraw:      {', '.join(d.hidraw)}")
    if d.interfaces:
        lines.append("    Interfaces:")
        by_number: dict[int, list[InterfaceInfo]] = {}
        for i in d.interfaces:
            by_number.setdefault(i.number, []).append(i)
        for number, alts in by_number.items():
            i = alts[0]
            eps = ", ".join(str(e) for e in i.endpoints) or "keine EPs"
            lines.append(
                f"      #{number} alt{i.alt_setting}  {i.class_triple} {i.class_name:<18} "
                f"Treiber: {i.driver or '–':<10} {eps}"
            )
            if len(alts) > 1:
                rng = f"{alts[1].alt_setting}–{alts[-1].alt_setting}" if len(alts) > 2 else f"{alts[1].alt_setting}"
                lines.append(f"         + {len(alts) - 1} weitere Alt-Setting(s) (alt {rng})")
    if not d.in_dfu_mode and d.is_sena:
        cands = ", ".join(f"{v:04x}:{p:04x}" for v, p in dfu_pid_candidates(d.pid, d.vid))
        lines.append(f"    DFU-IDs (Kandidaten): {cands}")
    for h in d.hints():
        lines.append(f"    Hinweis: {h}")
    return "\n".join(lines)
