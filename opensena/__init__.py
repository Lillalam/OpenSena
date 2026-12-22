"""opensena – inoffizieller Sena Bluetooth Device Manager für Linux.

Pakete/Module:

* :mod:`opensena.usbcore` – ctypes-Bindung an libusb-1.0
* :mod:`opensena.hidraw` – HID über /dev/hidraw* (Reserve)
* :mod:`opensena.devices` – Sena-Modelltabelle und Geräteerkennung
* :mod:`opensena.cli` – Kommandozeile (``opensena``)

Protokollmodule (BCCMD, DFU, Firmware-Formate, Sprachansagen, Firmware-
Server) werden von der CLI erst bei Bedarf importiert.

Untermodule werden bewusst nicht automatisch importiert, damit z. B.
``import opensena.devices`` auch ohne libusb funktioniert.
"""

__version__ = "0.1.0-beta.4"
__all__ = ["__version__"]
