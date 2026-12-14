# iCopy-X Codex Notes

This repository targets real hardware where USB is the primary recovery and
operator interface. Treat USB changes as high-risk system changes.

## USB Lifeline Rules

The device has one critical external path: USB. A broken USB device/host state
can leave the unit hard to recover. Before changing PC mode, USB SSH rescue,
USB Ducky, screen mirroring, mass storage, OTG host behavior, or gadget module
handling, read:

- [docs/USB_LIFELINE_ARCHITECTURE.md](docs/USB_LIFELINE_ARCHITECTURE.md)

Hard rules:

1. Keep boot-time USB SSH rescue independent from the main Python app.
2. Runtime USB ownership must be centralized. Feature code must not each invent
   its own UDC/module/configfs lifecycle.
3. Only one runtime owner may control the USB Device Controller at a time.
4. Business USB device modes must suspend rescue before binding their own
   gadget, and normally restore rescue when released.
5. OTG host mode is exclusive. Rescue must not automatically steal the
   controller back while host mode is intentionally active.
6. Any USB mode switch must log enough state to diagnose field failures without
   relying on the UI.
7. Never silently discard stderr/stdout from USB transition commands while
   developing or debugging a USB issue.

Relevant current entry points:

- `src/middleware/gadget_linux.py`
- `src/lib/activity_main.py` (`PCModeActivity`)
- `src/lib/mirror_service.py`
- `plugins/usb_ducky/hid_gadget.py`
- `src/main/install.py` and `tools/boot_rescue/patch_boot_rescue.sh`

The desired direction is a small runtime USB manager/arbiter, not more
feature-local USB control.
