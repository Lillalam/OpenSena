"""sdm-linux – inoffizieller Sena Bluetooth Device Manager für Linux.

Pakete/Module:

* :mod:`sdm_linux.usbcore` – ctypes-Bindung an libusb-1.0
* :mod:`sdm_linux.hidraw` – HID über /dev/hidraw* (Reserve)
* :mod:`sdm_linux.devices` – Sena-Modelltabelle und Geräteerkennung
* :mod:`sdm_linux.cli` – Kommandozeile (``sdm-linux``)

Protokollmodule (BCCMD, DFU, Firmware-Formate, Sprachansagen, Firmware-
Server) werden von der CLI erst bei Bedarf importiert.

Untermodule werden bewusst nicht automatisch importiert, damit z. B.
``import sdm_linux.devices`` auch ohne libusb funktioniert.
"""

__version__ = "0.1.0-beta.2"
__all__ = ["__version__"]
