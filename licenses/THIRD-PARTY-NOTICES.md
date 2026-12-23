# Third-party notices

Device Manager for Sena's own code is under the [GNU General Public License, version 3](../LICENSE). The ready-to-run packages
(Linux AppImage, Windows ZIP, macOS DMG) also contain the following components, each under its own
license. The license texts are in this folder.

| Component | Version | License | In which package | Source code |
|---|---|---|---|---|
| Qt (QtCore, QtGui, QtWidgets, QtDBus, QtSvg, QtNetwork, QtOpenGL, platform plugins) | 6.12.1 | LGPL-3.0-only ([text](LGPL-3.0-only.txt), which builds on the [GPL-3.0](GPL-3.0-only.txt)) | all | <https://download.qt.io/official_releases/qt/> |
| PySide6-Essentials and Shiboken6 (Qt for Python) | 6.12.1 | LGPL-3.0-only | all | <https://download.qt.io/official_releases/QtForPython/> |
| Python (CPython) | 3.12 | PSF License 2.0 ([text](PSF-2.0.txt); the package also contains Python's own `Python-LICENSE.txt` with the notices of the libraries it includes) | all | <https://www.python.org/downloads/source/> |
| OpenSSL (part of the bundled Python) | 3.x | Apache-2.0 ([text](Apache-2.0.txt)) | all | <https://www.openssl.org/source/> |
| libffi, Expat, SQLite, zlib, bzip2, xz/liblzma, mpdecimal (parts of the bundled Python) | – | MIT, MIT, public domain, zlib, bzip2, 0BSD/public domain, BSD-2-Clause (see `Python-LICENSE.txt`) | all | see `Python-LICENSE.txt` |
| python-build-standalone (portable Python build) | 20261215 | MPL-2.0 (build scripts); the distribution contains the components above | Linux | <https://github.com/astral-sh/python-build-standalone> |
| AppImage type2-runtime (start code of the AppImage) | 20251108 | MIT; statically contains libfuse 3 (LGPL-2.1, [text](LGPL-2.1-only.txt)) and squashfuse (BSD-2-Clause), among others | Linux | <https://github.com/AppImage/type2-runtime> |
| PyInstaller bootloader | 6.22.3 | GPL-2.0 with an exception that allows distributing the built program under any license | Windows, macOS | <https://github.com/pyinstaller/pyinstaller> |
| Microsoft Visual C++ Runtime (`VCRUNTIME140.dll`, `VCRUNTIME140_1.dll`, part of Python for Windows) | – | Microsoft Visual C++ Redistributable license | Windows | – |

## Qt and PySide6 (LGPL-3.0)

Qt and PySide6 are used under the GNU Lesser General Public License version 3. They are included as
separate shared libraries (`.so`, `.dll`, `.dylib`) that you may replace with your own builds of the
same versions:

- **AppImage:** run it with `--appimage-extract`, replace the libraries under
  `squashfs-root/usr/python/lib/python3.12/site-packages/PySide6/` and start `squashfs-root/AppRun`.
- **Windows:** replace the files in the `_internal\PySide6` folder.
- **macOS:** replace the PySide6/Qt libraries inside `Device Manager for Sena.app/Contents/Frameworks/` and
  re-sign the app ad hoc (`codesign --force --deep --sign - "Device Manager for Sena.app"`).

The corresponding source code of Qt 6.12.1 and PySide6/Shiboken6 6.12.1 is available from the
Qt Project at the links above. If they ever stop being available there, open an issue in this
repository and we will provide them.

## Sena firmware

Sena firmware is **not** part of Device Manager for Sena. The app downloads it from Sena's servers for the user's
own device. "Sena" and "30K" are trademarks of their respective owners; Device Manager for Sena is not affiliated
with Sena Technologies.
