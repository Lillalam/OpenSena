# sdm-linux – Technik und Kommandozeile

Dieses Dokument beschreibt die Kommandozeile und die Technik hinter SDM Linux.
Die Anleitung für die App steht im [README](../README.de.md).

Unterstützt wird das **Sena 30K** (USB `092b:3110`) und das **Sena 30K V2**
(`092b:3211`, Firmware 4.5.x). Beim Update meldet sich zusätzlich ein zweiter Chip
(`092b:3120` bzw. `092b:3220`). Weitere Sena-Modelle kennt das Programm aus der
Treiber-INF der Windows-App, kann sie aber nur erkennen.
Forschungsnotizen und Stand: [`research/STATUS.md`](../research/STATUS.md).

## Voraussetzungen

- Linux mit systemd/udev (entwickelt unter CachyOS/Arch, x86_64)
- Python ≥ 3.11 (getestet mit 3.14)
- die systemweite **libusb-1.0** (Arch/CachyOS: Paket `libusb`, ist praktisch
  immer installiert). Sie wird über `ctypes` angesprochen; es gibt **keine**
  Python-Abhängigkeiten (kein PyUSB, kein pip-Paket nötig).

Prüfen:

```sh
ls /usr/lib/libusb-1.0.so*
python3 --version
```

## Installation

Direkt aus dem Projektordner starten, ganz ohne Installation:

```sh
cd ~/Projekte/sdm-linux
python3 -m sdm_linux list
```

Optional als Befehl `sdm-linux` installieren. Arch blockiert `pip install`
ins System (PEP 668), deshalb `pipx` oder eine venv verwenden:

```sh
pipx install --editable ~/Projekte/sdm-linux
# oder
python3 -m venv ~/.venvs/sdm && ~/.venvs/sdm/bin/pip install -e ~/Projekte/sdm-linux
```

## udev-Regel (Zugriff ohne root)

Normale Nutzer dürfen USB-Geräte unter `/dev/bus/usb` nur lesen. Zum Flashen
und für Einstellungen braucht `sdm-linux` aber Schreibzugriff. Die mitgelieferte
Regel gibt ihn dem lokal angemeldeten Nutzer (`TAG+="uaccess"`), und zwar für
alle Geräte mit Sena-VID `092b`, für CSR-BlueCore im DFU-Modus (`0a12:ffff`)
und für HID-Knoten von Sena:

```sh
sudo install -m 0644 udev/60-sdm-linux.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger
```

Danach das Headset einmal ab- und wieder anstecken. `sdm-linux info` zeigt
unter „Zugriff“, ob es geklappt hat.

### btusb und Bluetooth-Interfaces

CSR-BlueCore-Geräte melden sich am USB oft als Bluetooth-Controller (Klasse
`e0/01/01`). Dann bindet der Kernel automatisch `btusb`, und das Headset
erscheint z. B. als `hci1`. `sdm-linux list` zeigt das in der Spalte
„Treiber“. Für einen Vorgang löst `sdm-linux` den Treiber kurz vom Gerät
(libusb detach) und bindet ihn danach wieder an. Das klappt mit der
uaccess-Regel auch ohne root.

Soll `btusb` Sena-Geräte gar nicht erst übernehmen, kommentiere in
`udev/60-sdm-linux.rules` die markierte `ACTION=="bind"`-Regel ein. Sie trennt
`btusb` nur von Interfaces mit Sena-VID. **Bitte nicht `blacklist btusb`
verwenden:** Das schaltet auch den eingebauten Bluetooth-Adapter des Rechners
ab.

## Oberfläche

```sh
python3 -m sdm_linux gui                    # öffnet die Oberfläche
python3 -m sdm_linux gui --install-desktop  # Eintrag „SDM Linux“ im Anwendungsmenü
```

Die Oberfläche braucht **keine Zusatzpakete**: nur Python 3 und irgendeinen Browser.
Damit läuft sie auf praktisch jeder Linux-Distribution. Mit Chromium, Chrome, Brave,
Edge oder Vivaldi öffnet sie sich als eigenes App-Fenster, sonst im Standardbrowser.
Der eingebaute Server lauscht nur auf `127.0.0.1` und verlangt ein zufälliges Token.

- **Gerät**: angeschlossenes Headset, Zugriffsrechte, Befehl für die udev-Regel
- **Firmware**: neueste Version bei Sena prüfen und laden (MD5-geprüft), Module, Update-Probelauf
- **Ansagen**: anhören, eigene Sounds per Drag & Drop einsetzen, neue Firmware-Datei speichern

Für MP3/OGG/FLAC usw. wird `ffmpeg` benutzt, falls vorhanden; ohne ffmpeg gehen nur WAV-Dateien.

## Nutzung (Kommandozeile)

```sh
sdm-linux list                 # angeschlossene Sena-Geräte (ausführlich)
sdm-linux list --all           # alle USB-Geräte (kurz; mit -v ausführlich)
sdm-linux list --json          # maschinenlesbar
sdm-linux info [-d GERÄT]      # Details: Deskriptoren, Treiber, Rechte, DFU-Kandidaten

sdm-linux settings get [-d GERÄT] [SCHLÜSSEL …] [--all]
sdm-linux settings set [-d GERÄT] SCHLÜSSEL WERT [--dry-run] [--yes]

sdm-linux update --check       # gibt es neuere Firmware?
sdm-linux update --dry-run     # nur planen, nichts flashen
sdm-linux update [--file FIRMWARE.dfu] [--yes]

sdm-linux fw info DATEI
sdm-linux fw extract DATEI ZIELORDNER
sdm-linux fw rebuild ORDNER AUSGABE [--base ORIGINAL.dfu]

sdm-linux prompts list FIRMWARE
sdm-linux prompts extract FIRMWARE ZIELORDNER
sdm-linux prompts replace FIRMWARE AUSGABE --set ID=sound.wav [--set …]
```

`-d/--device` versteht: `092b:3111` (VID:PID), `1:7` (Bus:Adresse, dezimal),
`1-2.3` (Port-Pfad) oder einen Modellnamen wie `30K`. Ohne `-d` wird das
einzige angeschlossene Sena-Gerät verwendet.

Weitere Optionen: `-v`/`-vv` (mehr Ausgaben bzw. Debug), `--libusb-debug 0-4`.

Exit-Codes: `0` ok · `1` Fehler · `2` falscher Aufruf · `3` Modul/Funktion
fehlt noch · `4` kein bzw. kein eindeutiges Gerät · `5` vom Nutzer
abgebrochen · `130` Strg+C.

## Sicherheitshinweise zum Flashen

Ein Firmware-Update kann schiefgehen. Ein Gerät mit kaputter Firmware startet
unter Umständen nicht mehr. Deshalb:

1. **Akku voll laden**, bevor du anfängst. Während des Updates das Headset
   **nicht abziehen und nicht ausschalten**. Den Rechner nicht in den
   Ruhezustand schicken; Laptop am Netzteil lassen.
2. **Direkt am Rechner anschließen**: kein USB-Hub, keine Docking-Station,
   keine Durchreichung in eine VM. Ein Datenkabel verwenden, das zuverlässig
   funktioniert.
3. **Erst `--dry-run`** ausführen und prüfen, ob Gerät und Firmware-Datei
   stimmen. Schreibende Befehle fragen immer nach (`FLASH` bzw. `ja` eintippen).
   `--yes` überspringt die Frage – nur in Skripten verwenden, bei denen du
   genau weißt, was passiert.
4. **Original-Firmware aufheben.** Vor eigenen Änderungen die Original-Datei
   sichern, damit du zurückflashen kannst.
5. **Eigene Firmware** (z. B. mit geänderten Sounds) nutzt du auf eigenes
   Risiko. Sie kann das Gerät unbrauchbar machen und die Garantie kosten.
   Nur Firmware für genau dein Modell verwenden – nie die eines anderen
   Modells.
6. Bricht ein Update ab: Ruhe bewahren, das Gerät **nicht** wiederholt aus-
   und einschalten. Viele CSR-Geräte melden sich danach im DFU-Modus (z. B.
   `092b:ffff` oder `0a12:ffff`; `sdm-linux list` zeigt „Modus:
   DFU/Bootloader“). Dann lässt sich die Original-Firmware mit
   `sdm-linux update --file …` erneut aufspielen.
7. Nur ein Programm gleichzeitig: die Windows-App (auch unter Wine), `bluetoothd`-
   Tools oder andere USB-Programme dürfen nicht parallel auf das Gerät zugreifen.

## Entwicklung

```sh
python3 -m unittest discover -s tests -v     # Tests (rein lesend, ohne Sena-Gerät lauffähig)
python3 tools/gen_devices.py --check         # Modelltabelle aktuell?
python3 tools/gen_devices.py [INF] --write   # Modelltabelle aus der Treiber-INF neu erzeugen
```

`tools/gen_devices.py` sucht die INF unter `$SDM_INF` bzw. im Wine-Präfix
(`~/.wine-sena/drive_c/Program Files (x86)/Sena Technologies/SenaBluetoothDeviceManager/SenaBluetoothDeviceUSB.inf`).

### Aufbau

| Datei | Inhalt |
| --- | --- |
| `sdm_linux/usbcore.py` | ctypes-Bindung an libusb-1.0: Kontext, Geräte, Deskriptoren, Transfers, Kernel-Treiber, Warten auf Re-Enumeration |
| `sdm_linux/hidraw.py` | HID über `/dev/hidraw*` (für HID-basierte Modelle) |
| `sdm_linux/devices.py` | Modelltabelle (generiert) und Geräteerkennung |
| `sdm_linux/cli.py` | Kommandozeile; lädt Protokollmodule erst bei Bedarf |
| `sdm_linux/bccmd.py` | BCCMD/PS-Keys (Einstellungen) |
| `sdm_linux/dfu.py`, `dfufile.py` | CSR-USB-DFU und DFU-Dateiformat |
| `sdm_linux/csrfs.py`, `prompts.py` | Firmware-Dateisystem und Sprachansagen |
| `sdm_linux/firmware_server.py` | Firmware-Download von Sena |
| `udev/60-sdm-linux.rules` | Zugriff ohne root, Hinweise zu btusb |

Die Protokollmodule bindet `cli.py` über einen kleinen Hook-Vertrag an
(`cli_settings_get(args)`, `cli_update(args)` …). Die Tabelle dazu steht in
der Moduldoku von `sdm_linux/cli.py`.

## Rechtliches

Inoffizielles Projekt, nicht mit Sena Technologies verbunden. „Sena“ und die
Modellnamen sind Marken ihrer Inhaber. Die Sena-Firmware ist urheberrechtlich
geschützt: Lade sie nur für deine eigenen Geräte herunter und gib sie (auch
verändert) nicht weiter.
