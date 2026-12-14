# USB Lifeline Architecture

USB is the iCopy-X lifeline. It is the main operator interface for recovery,
updates, logs, PC mode, mass storage exposure, HID payloads, screen mirroring,
and OTG host behavior. A bad USB transition can make the device appear dead
even when Linux and the app are still running.

This document defines the intended ownership model for USB. It is both design
documentation and an implementation constraint for future work.

## Current Risk

Several features currently know how to manipulate USB by themselves:

- PC mode loads `g_acm_ms`, waits for `/dev/ttyGS0`, and bridges it to
  `/dev/ttyACM0` with `socat`.
- USB SSH rescue creates a configfs NCM/ECM gadget on `usb0` at
  `192.168.7.2`.
- USB Ducky creates its own configfs HID or HID+storage gadget.
- Screen mirroring loads `g_serial` and uses `/dev/ttyGS0`.
- Recovery/install code restarts rescue networking after updates.

Those pieces all touch the same scarce hardware resource: the USB Device
Controller (UDC). The UDC can only be bound to one gadget at a time. If multiple
features independently unload modules, bind configfs gadgets, create or remove
`/dev/ttyGS0`, or restart rescue networking, races are expected.

The observed PC mode failure from May 2026 is a concrete example:

```text
socat: opening undef "/dev/ttyGS0"
socat: tcgetattr(...): Inappropriate ioctl for device
```

The host briefly saw the mass-storage side of PC mode, then the serial bridge
exited because `/dev/ttyGS0` was not a valid character device at the moment
`socat` opened it. That is a USB lifecycle race, not a normal PM3 protocol
failure.

The first runtime manager build (`usb-manager-pcmode6`) fixed the stale
`/dev/ttyGS0` race but exposed a second hardware behavior: some boards reset the
PM3 without changing `/dev/ttyACM0`'s device signature. The manager saw
`g_acm_ms` successfully load, but waited for a changed ACM signature and timed
out before starting `socat`:

```text
[2016-02-12 00:32:38] run: modprobe g_acm_ms file=/dev/mmcblk0p4 ...
[2016-02-12 00:32:38] rc=0 cmd=modprobe g_acm_ms ...
[2016-02-12 00:32:48] resuming rescue USB background=True
```

Kernel logs from that same attempt proved the composite gadget did enumerate:

```text
g_acm_ms gadget: Composite Gadget (ACM + MS)
g_acm_ms gadget: high-speed config #1: Composite Gadget (ACM + MS)
console [ttyGS-1] disabled
```

`usb-manager-pcmode7` allows an unchanged `/dev/ttyACM0` when it remains a
stable character device after `executor.startPM3Ctrl()` has acknowledged PM3
shutdown. This avoids tearing down a successfully configured PC mode just
because the PM3 ACM node reused the same kernel device signature.

## Non-Negotiable Requirements

1. Boot-time rescue USB must not depend on the main app.

   The rescue path must be able to start even if the Python app, UI, plugins, or
   package update flow are broken. `icopy-rescue-net.sh` and its boot service
   should remain small and early.

2. Runtime USB mode switches must have one owner.

   Feature code should request a mode; it should not independently tear down and
   rebuild the USB stack.

3. Only one runtime owner may control the UDC at a time.

   This is a hardware constraint. The software model must make it explicit.

4. Rescue USB is the default fallback for device mode.

   Business USB modes such as PC mode, Ducky, and mirroring may suspend rescue,
   but they should normally restore rescue on success, failure, or cleanup.

5. OTG host mode is exclusive.

   Host mode intentionally stops device gadget behavior. Rescue networking must
   not automatically reclaim the UDC while host mode is active.

6. USB transitions must be observable.

   Every mode switch needs durable logs and state files, because UI state is not
   trustworthy when USB is the broken subsystem.

## Layering

There should be two distinct layers.

### Boot Rescue Layer

This layer runs before or independently of the main app.

Responsibilities:

- Start USB Ethernet rescue on `usb0`.
- Prefer CDC-NCM, fall back to CDC-ECM, then fall back to `g_ether`.
- Configure `192.168.7.2/24` and `169.254.7.2/16`.
- Start SSH.
- Avoid complex dependencies.

Existing files:

- `src/main/install.py`
- `tools/boot_rescue/patch_boot_rescue.sh`
- `/usr/local/sbin/icopy-rescue-net.sh` on device

This layer is intentionally not the runtime USB policy engine. Its job is to
keep a recovery path alive.

### Runtime USB Manager Layer

This layer should live in the app/runtime side, for example:

```text
src/middleware/usb_manager.py
```

Responsibilities:

- Serialize USB mode ownership with a lock.
- Keep an explicit mode/state file.
- Suspend and resume boot rescue when appropriate.
- Unbind configfs gadgets safely.
- Unload legacy gadget modules in one place.
- Bind the requested gadget mode.
- Wait for expected kernel device nodes to appear and stabilize.
- Restore rescue on normal release or failure when policy allows it.
- Inhibit rescue restoration during OTG host mode.

Feature code should call the manager instead of writing UDC files or running
`modprobe` directly.

## Runtime Modes

The first manager version should support these modes.

### `rescue-ncm`

Default recovery mode.

Expected state:

- `icopy_rescue` configfs gadget bound to the UDC, or fallback `g_ether`.
- `usb0` exists.
- `usb0` has `192.168.7.2/24`.
- SSH is running.

Policy:

- Boot layer may start this without the app.
- Runtime manager may restore this after business USB modes.
- Runtime manager must not restore this over an active `host` owner.

### `pc-mode`

Composite mass storage plus ACM serial bridge for PC tools.

Expected transition:

1. Acquire runtime USB lock.
2. Suspend rescue if active.
3. Unbind `icopy_rescue` configfs UDC.
4. Remove conflicting gadget modules.
5. Remove stale non-character `/dev/ttyGS0`.
6. Unmount `/mnt/upan` before exposing `/dev/mmcblk0p4`.
7. Load `g_acm_ms file=/dev/mmcblk0p4 removable=1 stall=0`.
8. Wait for `/dev/ttyGS0` to be a stable character device.
9. Wait for `/dev/ttyACM0` to be a stable PM3 character device.
10. Start the `socat` bridge only after both endpoints are valid.

Policy:

- If setup fails before the user intentionally exits, clean up and restore
  rescue.
- Log `socat` failures to `/root/pcmode_socat.log` or a manager-owned log.
- Never start `socat` against a missing or non-character `/dev/ttyGS0`.
- Prefer a changed `/dev/ttyACM0` signature after PM3 reset, but allow the
  existing signature if it remains stable long enough. On real hardware,
  `presspm3()` may not always produce a new ACM device number even when the PM3
  endpoint is usable.
- Treat loss of SSH on `192.168.7.2` during active PC mode as expected: rescue
  NCM is suspended while `g_acm_ms` owns the UDC. SSH should return after PC
  mode stop/cleanup restores rescue.

Expected success evidence:

```text
usb-manager:
  acquired mode=pc-mode owner=PCModeActivity restore=rescue-ncm
  prepare pc-mode storage+serial
  run: modprobe g_acm_ms file=/dev/mmcblk0p4 removable=1 stall=0 ...
  pc-mode endpoints ready gs=(...) acm=(...) old_acm=(...) existing_acm=True|False

pcmode_socat.log:
  opening character device "/dev/ttyGS0"
  opening character device "/dev/ttyACM0"
  starting data transfer loop

dmesg:
  g_acm_ms gadget: Composite Gadget (ACM + MS)
  g_acm_ms gadget: high-speed config #1: Composite Gadget (ACM + MS)
```

Expected stop/cleanup evidence:

```text
usb-manager:
  cleanup device USB mode
  run: modprobe -r g_acm_ms
  run: modprobe g_serial
  run: mount -o rw /dev/mmcblk0p4 /mnt/upan/
  resuming rescue USB background=True

rescue:
  USB CDC NCM active on musb-hdrc.4.auto
  usb0 rescue address: 192.168.7.2/24 + 169.254.7.2/16
```

Failure signatures:

```text
socat opening undef "/dev/ttyGS0"
```

This means feature code started `socat` on a stale non-character `/dev/ttyGS0`.
That should not happen when PC mode is routed through `usb_manager`.

```text
pc-mode endpoint timeout gs=... acm=... old_acm=... saw_disconnect=...
```

This means `g_acm_ms` setup completed but the manager did not observe stable
endpoints. Use the fields to determine whether `/dev/ttyGS0` or `/dev/ttyACM0`
was the missing side.

### `ducky`

Temporary HID keyboard or HID+storage configfs gadget.

Expected transition:

1. Acquire runtime USB lock.
2. Suspend rescue if active.
3. Unbind any existing gadget from the UDC.
4. Remove conflicting legacy modules.
5. Create the `icopy_ducky` configfs gadget.
6. Bind it to the UDC.
7. Wait for `/dev/hidg*` when HID is enabled.

Policy:

- Ducky code should not directly decide how to stop or restart rescue.
- Cleanup must remove the configfs gadget and normally restore rescue.

### `mirror`

USB serial gadget for screen mirroring and key injection.

Expected transition:

1. Acquire runtime USB lock.
2. Suspend rescue if active.
3. Unbind any existing gadget from the UDC.
4. Remove conflicting legacy modules.
5. Load or bind a serial gadget.
6. Wait for `/dev/ttyGS0` to be a stable character device.

Policy:

- Mirroring should not use the USB serial endpoint at the same time as PC mode.
- Cleanup normally restores rescue.

### `host`

OTG host mode.

Expected transition:

1. Acquire runtime USB lock.
2. Stop rescue.
3. Unbind all device gadgets.
4. Remove device gadget modules.
5. Mark rescue restoration as inhibited while host mode is active.
6. Enable or allow the platform's host-side behavior.

Policy:

- Host mode is intentionally exclusive.
- Rescue auto-recovery scripts must respect a host-mode inhibit marker.
- Releasing host mode should explicitly choose whether to restore rescue.

## State, Locking, and Logs

Suggested paths:

```text
/run/icopy-usb/lock
/run/icopy-usb/state.json
/run/icopy-usb/inhibit-rescue
/var/log/icopy-usb-manager.log
```

Fallback paths for systems without reliable `/run`:

```text
/tmp/icopy-usb-manager.lock
/tmp/icopy-usb-state.json
/tmp/icopy-usb-inhibit-rescue
/tmp/icopy-usb-manager.log
```

Suggested state shape:

```json
{
  "mode": "pc-mode",
  "owner": "PCModeActivity",
  "role": "device",
  "started_at_monotonic": 123456.7,
  "restore": "rescue-ncm"
}
```

The state file is diagnostic data, not the lock. The lock must be an actual
process-safe lock such as `fcntl.flock`.

## API Direction

The runtime manager should expose a small API. Feature code should not need to
know the details of UDC cleanup.

Example shape:

```python
from middleware import usb_manager

with usb_manager.acquire("pc-mode", owner="PCModeActivity") as lease:
    lease.prepare_pc_mode_storage_serial()
    start_socat()
```

Possible first API:

```python
acquire(mode, owner, restore="rescue-ncm")
switch_to_rescue()
switch_to_pc_mode_storage_serial()
switch_to_ducky(enable_hid=True, storage_image=None, read_only=False)
switch_to_mirror_serial()
switch_to_host()
release()
```

The manager should be deliberately small. A daemon can be added later if field
experience shows that app crashes require automatic recovery beyond what the
boot rescue service already provides.

## Implementation Plan

1. Add `src/middleware/usb_manager.py`.

   Implement locking, state/log helpers, rescue suspend/resume, UDC unbind,
   module unload, stale device cleanup, and endpoint waits.

2. Route PC mode through the manager first.

   This addresses the highest-risk current failure. `PCModeActivity` should
   keep the PM3/business sequence, but USB ownership and endpoint preparation
   should move into the manager.

3. Route USB Ducky through the manager.

   Remove feature-local rescue stop/start and legacy module unloading from
   `plugins/usb_ducky/hid_gadget.py`.

4. Route mirror service through the manager.

   Remove direct module manipulation from `src/lib/mirror_service.py`.

5. Teach rescue restart paths to honor host-mode inhibition.

   `icopy-rescue-net.sh` should not rebind rescue networking when the runtime
   state explicitly says host mode owns USB.

6. Add diagnostics.

   Extend system dump output to include manager state, lock holder if possible,
   current UDC binding, active gadget functions, loaded gadget modules, and the
   last manager log lines.

## Code Smells to Avoid

Do not add new code that does any of these in feature modules:

```text
echo ... > /sys/kernel/config/usb_gadget/*/UDC
modprobe g_serial
modprobe g_mass_storage
modprobe g_acm_ms
modprobe g_ether
modprobe -r g_serial
modprobe -r g_mass_storage
modprobe -r g_acm_ms
modprobe -r g_ether
rm /dev/ttyGS0
/usr/local/sbin/icopy-rescue-net.sh stop
/usr/local/sbin/icopy-rescue-net.sh start
```

Those operations belong in the runtime USB manager or the boot rescue layer.

## Testing Requirements

For any change touching USB mode ownership:

- Unit-test lock and restore behavior.
- Unit-test stale `/dev/ttyGS0` cleanup.
- Unit-test endpoint wait logic for missing, regular-file, and character-device
  cases.
- Unit-test that host mode inhibits rescue restoration.
- On hardware, verify at least:
  - boot rescue SSH at `192.168.7.2`;
  - PC mode first-start success after boot;
  - PC mode exit restores rescue;
  - repeated PC mode start/stop;
  - Ducky start/stop restores rescue;
  - mirror start/stop restores rescue;
  - host mode does not get interrupted by rescue.

When diagnosing hardware failures, collect:

```text
cat /run/icopy-usb/state.json 2>/dev/null || cat /tmp/icopy-usb-state.json
tail -n 120 /var/log/icopy-usb-manager.log 2>/dev/null
tail -n 120 /root/pcmode_socat.log 2>/dev/null
dmesg | grep -Ei 'usb|gadget|udc|ncm|ecm|g_ether|g_serial|g_acm_ms|ttyGS|ttyACM|mass storage' | tail -n 160
lsmod | grep -E 'g_acm_ms|g_mass_storage|g_serial|g_ether|libcomposite'
find /sys/kernel/config/usb_gadget -maxdepth 4 -type l -o -type f 2>/dev/null
ip addr show dev usb0 2>/dev/null || ifconfig usb0 2>/dev/null
stat /dev/ttyGS0 /dev/ttyACM0 2>&1
```

For PC mode specifically, collect logs after pressing Stop or otherwise
returning to rescue SSH. While PC mode is actively running, `192.168.7.2` is
expected to be unavailable because rescue NCM is intentionally suspended.

## Design Principle

The boot rescue service keeps the door open. The runtime USB manager decides
who may temporarily close that door and is responsible for opening it again.
