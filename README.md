<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="dmsena/data/device-manager-for-sena-dark.svg">
    <img src="dmsena/data/device-manager-for-sena.svg" width="112" alt="Device Manager for Sena">
  </picture>
</p>

# Device Manager for Sena – Linux app for the Sena 30K (unofficial)

**Your own voice prompts for the Sena 30K – and finally a Sena Device Manager for Linux.**

- 🎙️ **Custom voice prompts:** replace the headset's spoken announcements with any sound you like –
  your own voice, a sound effect, a different language.
- 🐧 **Made for Linux:** Sena's own Device Manager only exists for Windows and macOS. This is a
  native Linux app (AppImage) – and runs on **Windows and macOS** too.
- ⬇️ **Latest firmware straight from Sena**, checked before use.

An open-source alternative to the Sena Bluetooth Device Manager for the Sena 30K and 30K V2
motorcycle intercom, for Arch, CachyOS, Ubuntu, Debian, Fedora, Mint and others.

Free and open source. 🇩🇪 [Deutsche Anleitung](README.de.md)

![Device Manager for Sena – voice prompts](docs/screenshots/prompts-en.png)

| Start | Firmware |
|---|---|
| ![Start page: headset detected](docs/screenshots/start-en.png) | ![Firmware page: newest version from Sena](docs/screenshots/firmware-en.png) |

> [!WARNING]
> **Beta.** So far only tested on Linux with one Sena 30K V2 (firmware 4.5.2); the Windows and macOS
> versions have not been tested on real computers yet. Please [report problems](../../issues) – that helps a lot.

> [!IMPORTANT]
> Device Manager for Sena is an **unofficial** project, not made by or affiliated with Sena Technologies.
> **Installing on the headset works on Linux with the Sena 30K V2** – at your own risk, so far tested on
> one headset (firmware 4.5.1 → 4.5.2 → 4.2 → 4.5.2). An interrupted firmware transfer can leave the
> headset unusable: charge it first and do not unplug it.

## Your own voice prompts in four steps

1. **Get the firmware** – the app downloads the latest firmware for your headset directly from
   Sena's update server and checks it (size and MD5 checksum).
2. **Replace prompts** – see what each prompt says, search for it (e.g. "channel") and listen
   to it with ▶ (94 per language on the 30K V2), then drag your own
   audio file onto it or click **Replace …**. WAV, MP3, OGG, FLAC and more are converted
   automatically to the headset's format (8 kHz IMA-ADPCM), matched to the original volume and –
   if too long – shortened with a fade-out. *In all languages* replaces the prompt in every
   language at once.
3. **Save** – **Save new firmware …** writes a new `.img` file with all checksums recalculated.
   The original stays untouched.
4. **Install** (Linux, 30K V2) – connect the headset by USB and click **Install on headset …**. A
   progress bar shows the transfer; it takes about 3 minutes, the first 40 seconds without visible
   progress. Then switch the headset off and on again. All prompts are replaced each time, so to add
   more sounds later, open the file you saved in step 3 and continue from there.

**Firmware update or downgrade** (Linux, 30K V2): on the *Firmware* page choose a version, click
**Download** and then **Install firmware …**. The newest version and the older ones Sena still offers are
listed; your own voice prompts can be included. It takes about 6 minutes. Afterwards check your settings
in Sena's phone app.

**One sound for several prompts:** *Replace several …* lets you tick prompts and choose one sound for
them, e.g. for the two prompts the mesh button plays one after the other.

**Longer sounds:** normally a new sound can only be as long as the
original. With *Space for longer sounds …* you choose languages you do not need, e.g. Chinese and
Spanish – that frees more than 200 seconds. If one of those languages is selected on the headset, it
plays English instead. A single sound can be up to 16 seconds long.

**Editing many prompts at once:** *Export as WAV …* saves all prompts of a language as
`GM/0.wav`, `GM/1.wav`, … – edit or replace them in Audacity or any audio editor, then
*Import folder …* brings all changed files back in one go (a folder `ALL/` applies to every
language).

Audio quality: sounds are converted with a proper anti-aliasing filter and encoded with a
look-ahead (trellis) ADPCM encoder for less noise than a simple encoder – no extra software needed
for WAV files (8–32 bit, float), and on macOS also for MP3/M4A.

Also included: a look inside the firmware (modules and checksums), a dry run of the update
procedure, English and German, light and dark mode.

| Headset | Custom prompts | Latest firmware from Sena | Installing on the headset |
|---|---|---|---|
| Sena 30K V2 (firmware 4.5.x) | ✅ tested on a headset | ✅ | ✅ firmware and voice prompts, Linux only |
| Sena 30K (firmware 3.x) | ✅ | ✅ | 🔒 not yet (untested) |

## Download

Get the file for your system from the [releases page](../../releases) (currently a **beta** version).
Up to beta 3 the app was called "SDM Linux", so those files still start with `SDM_Linux-`:

| System | File | How to start |
|---|---|---|
| **Linux** (x86_64, distributions from 2022 on) | `Device-Manager-for-Sena-…-x86_64.AppImage` | make executable, double-click |
| **Windows** 10/11 (64-bit) | `Device-Manager-for-Sena-…-windows-x64.zip` | unzip, start `Device Manager for Sena.exe` |
| **macOS** (Apple silicon, M1 and newer) | `Device-Manager-for-Sena-…-macos-arm64.dmg` | open, drag the app to *Applications* |

For MP3/OGG/FLAC you need **ffmpeg** (Linux: package manager, Windows: `winget install ffmpeg`,
macOS: `brew install ffmpeg`). Without it, WAV files work.

### Linux

```bash
chmod +x Device-Manager-for-Sena-*-x86_64.AppImage
./Device-Manager-for-Sena-*-x86_64.AppImage
```
Or right-click → *Properties* → *Allow executing as program*. On the **About** page,
*Add to application menu* creates a menu entry. Needs glibc 2.34 or newer (Ubuntu 22.04,
Debian 12, Fedora 36, Linux Mint 21, Arch/Manjaro/CachyOS, openSUSE Tumbleweed, …).

To talk to a connected headset, the app asks once for your password to install a small USB access
rule (`/etc/udev/rules.d/60-device-manager-for-sena.rules`) – button **Allow access …** on the start page.

<details>
<summary>The AppImage does not start?</summary>

- Start it from a terminal to see the error message.
- If FUSE is missing, run it with `--appimage-extract-and-run`, or install `fuse3` (or `fuse`/`libfuse2`).
- On X11 sessions with Ubuntu/Debian, Qt needs `libxcb-cursor0`: `sudo apt install libxcb-cursor0`
</details>

### Windows

Unzip and start **`Device Manager for Sena.exe`** – no installation needed.

> [!NOTE]
> The program is **not signed**. Windows SmartScreen warns the first time:
> *More info* → *Run anyway*.

### macOS

Open the `.dmg` and drag **Device Manager for Sena** to *Applications*.

> [!NOTE]
> The app is **not notarized by Apple**. macOS blocks it on first start: open
> *System Settings* → *Privacy & Security* and click **Open Anyway** at the bottom
> (older macOS: right-click the app → *Open*). Builds are for Apple silicon (M1 and newer).

## Updates

From beta 4 on, the app looks for a new version when it starts (can be switched off on the **About**
page). It only asks GitHub for the newest version; nothing is installed without your click.

- **Linux (AppImage):** *Update now* downloads the new version, verifies its SHA-256 checksum and that it
  starts, and then replaces the AppImage file. The file name stays the same, so menu entries and
  shortcuts keep working. If anything fails, you keep your current version.
- **Windows and macOS:** the app opens the download page.

## Command line

The Linux AppImage also contains the command-line tool:

```bash
./Device-Manager-for-Sena-*-x86_64.AppImage --help
./Device-Manager-for-Sena-*-x86_64.AppImage update --check --model 30KV2      # newest version on Sena's server
./Device-Manager-for-Sena-*-x86_64.AppImage prompts list 30K-v4.5.2-build0.img --lang EN
./Device-Manager-for-Sena-*-x86_64.AppImage prompts extract 30K-v4.5.2-build0.img prompts/ --lang EN
#   … edit prompts/EN/*.wav …
./Device-Manager-for-Sena-*-x86_64.AppImage prompts import 30K-v4.5.2-build0.img prompts/ my-firmware.img --trim
```

Details (in German): [docs/TECHNIK.de.md](docs/TECHNIK.de.md).

## Building from source

```bash
git clone https://github.com/Lillalam/device-manager-for-sena-linux.git && cd device-manager-for-sena-linux
python3 -m venv .venv && .venv/bin/pip install PySide6-Essentials==6.12.1
.venv/bin/python -m dmsena gui                       # start the app
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests
python3 tools/i18n_check.py                             # translations complete?
```

| Package | Command | Runs on |
|---|---|---|
| Linux AppImage | `python3 tools/build_appimage.py` | x86_64 Linux |
| Windows ZIP | `python tools/build_windows.py` | Windows (or Wine with a Windows Python) |
| macOS DMG | `python3 tools/build_macos.py` | macOS |

Windows and macOS builds need `pip install PySide6-Essentials==6.12.1 pyinstaller==6.22.3`.
GitHub Actions builds all three and attaches them to a release when a tag `v*` is pushed.
The AppImage script downloads pinned, checksum-verified versions of Python
([python-build-standalone](https://github.com/astral-sh/python-build-standalone)),
[appimagetool](https://github.com/AppImage/appimagetool) and the AppImage runtime.

Translations live in [`dmsena/locale_de.py`](dmsena/locale_de.py) (English source text →
German). New languages are welcome.

## Related projects

- [SenaFirmwareUtils](https://github.com/masterX244/SenaFirmwareUtils) by masterX244 – Java command-line
  tools that take apart and rebuild Sena firmware, including voice prompts. Thanks for the groundwork!

## Safety

- Keep the original firmware file.
- Custom firmware is used at your own risk and may void your warranty.
- Never interrupt a transfer, use a charged headset and connect it directly (no hub, no virtual
  machine).

## Legal

Device Manager for Sena is an independent project and is not affiliated with, endorsed or supported by
Sena Technologies. "Sena" and "30K" are trademarks of their respective owners.
Sena firmware is copyrighted and is **not** included: the app downloads it from Sena's servers
for your own device. Do not redistribute firmware files, modified or not.

Copyright (C) 2026 Device Manager for Sena contributors. The code is free software under the
[GNU General Public License, version 3](LICENSE) (GPL-3.0-only): you may use, change and share it, but
versions you pass on must stay under the same license, with their source code. It comes without any
warranty. Up to beta 3 the code was released under the MIT License.

The ready-to-run packages also contain Qt and PySide6 (LGPL-3.0),
Python (PSF License) and other components under their own licenses – see
[licenses/THIRD-PARTY-NOTICES.md](licenses/THIRD-PARTY-NOTICES.md).
