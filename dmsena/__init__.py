"""dmsena – inoffizieller Sena Bluetooth Device Manager für Linux.

Pakete/Module:

* :mod:`dmsena.usbcore` – ctypes-Bindung an libusb-1.0
* :mod:`dmsena.hidraw` – HID über /dev/hidraw* (Reserve)
* :mod:`dmsena.devices` – Sena-Modelltabelle und Geräteerkennung
* :mod:`dmsena.cli` – Kommandozeile (``dmsena``)

Protokollmodule (BCCMD, DFU, Firmware-Formate, Sprachansagen, Firmware-
Server) werden von der CLI erst bei Bedarf importiert.

Untermodule werden bewusst nicht automatisch importiert, damit z. B.
``import dmsena.devices`` auch ohne libusb funktioniert.
"""

__version__ = "0.1.0-beta.4"
__all__ = ["__version__"]
