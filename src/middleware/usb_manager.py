##########################################################################
# Required Notice: Copyright ETOILE401 SAS (http://www.lab401.com)
#
# Copyright (c) 2026: ETOILE401 SAS & https://github.com/quantum-x/
#
# This software is licensed under the PolyForm Noncommercial License 1.0.0.
# You may not use this software for commercial purposes.
#
# A copy of the license is available at:
# https://polyformproject.org/licenses/noncommercial/1.0.0
#
# This entire header "Required Notice" must remain in place.
##########################################################################

"""Runtime USB ownership manager.

The boot rescue service is allowed to bring up USB NCM/ECM before the app is
healthy.  Once the app is running, feature code should use this module to
serialize access to the USB Device Controller instead of directly mixing UDC,
configfs, and legacy gadget-module operations.
"""

import fcntl
import json
import os
import shutil
import stat
import subprocess
import time


DEFAULT_UPAN_PARTITION = '/dev/mmcblk0p4'
DEFAULT_UPAN_MOUNT = '/mnt/upan/'
DEFAULT_RESCUE_SCRIPT = '/usr/local/sbin/icopy-rescue-net.sh'
DEFAULT_RESCUE_GADGET = '/sys/kernel/config/usb_gadget/icopy_rescue'
DEFAULT_GADGET_ROOT = '/sys/kernel/config/usb_gadget'
DEFAULT_UDC_ROOT = '/sys/class/udc'
DEFAULT_DEV_ROOT = '/dev'
DEFAULT_USB_IFACE = 'usb0'

LEGACY_GADGET_MODULES = (
    'g_hid',
    'g_serial',
    'g_mass_storage',
    'g_ether',
    'g_acm_ms',
)


class USBError(RuntimeError):
    """Raised when a USB mode transition cannot be completed."""


class USBModeBusy(USBError):
    """Raised when another runtime owner holds the USB lock."""


def _path_parent(path):
    return os.path.dirname(os.path.abspath(path))


def _choose_runtime_paths():
    try:
        os.makedirs('/run/icopy-usb', exist_ok=True)
        test = '/run/icopy-usb/.write-test'
        with open(test, 'w') as handle:
            handle.write('1')
        try:
            os.unlink(test)
        except Exception:
            pass
        return {
            'lock_path': '/run/icopy-usb/lock',
            'state_path': '/run/icopy-usb/state.json',
            'inhibit_path': '/run/icopy-usb/inhibit-rescue',
            'log_path': '/var/log/icopy-usb-manager.log',
        }
    except Exception:
        return {
            'lock_path': '/tmp/icopy-usb-manager.lock',
            'state_path': '/tmp/icopy-usb-state.json',
            'inhibit_path': '/tmp/icopy-usb-inhibit-rescue',
            'log_path': '/tmp/icopy-usb-manager.log',
        }


def _read_text(path):
    try:
        with open(path, 'r') as handle:
            return handle.read()
    except Exception:
        return ''


def _write_text(path, text):
    parent = _path_parent(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, 'w') as handle:
        handle.write(str(text))


def _write_text_best_effort(path, text):
    try:
        _write_text(path, text)
        return True
    except Exception:
        return False


def _is_chardev(path):
    try:
        return stat.S_ISCHR(os.stat(path).st_mode)
    except Exception:
        return False


def dev_signature(path):
    """Return a stable signature for a character device, or None."""
    try:
        st = os.stat(path)
    except Exception:
        return None
    if not stat.S_ISCHR(st.st_mode):
        return None
    return (st.st_rdev, getattr(st, 'st_ino', 0))


class USBLease(object):
    """A held runtime USB ownership lock."""

    def __init__(self, manager, mode, owner, restore, lock_file):
        self.manager = manager
        self.mode = mode
        self.owner = owner
        self.restore = restore
        self.lock_file = lock_file
        self.rescue_suspended = False
        self.closed = False

    def suspend_rescue(self):
        return self.manager.suspend_rescue(self)

    def prepare_pc_mode_storage_serial(self, old_acm_sig=None):
        return self.manager.prepare_pc_mode_storage_serial(
            self, old_acm_sig=old_acm_sig)

    def cleanup_pc_mode(self, auto_remount=True):
        return self.manager.cleanup_device_mode(
            auto_remount=auto_remount,
            serial_baseline=True,
        )

    def cleanup_device_mode(self, auto_remount=False, serial_baseline=False):
        return self.manager.cleanup_device_mode(
            auto_remount=auto_remount,
            serial_baseline=serial_baseline,
        )

    def prepare_ducky_configfs(self, gadget_path=None):
        return self.manager.prepare_ducky_configfs(self, gadget_path=gadget_path)

    def prepare_mirror_serial(self):
        return self.manager.prepare_mirror_serial(self)

    def prepare_host(self):
        return self.manager.prepare_host(self)

    def bind_configfs_gadget(self, gadget_path, udc):
        return self.manager.bind_configfs_gadget(gadget_path, udc)

    def wait_char_device(self, path, timeout=5.0, stable=0.5):
        return self.manager.wait_char_device(path, timeout=timeout, stable=stable)

    def release(self, restore=True):
        if self.closed:
            return
        try:
            if self.mode == 'host':
                self.manager.clear_rescue_inhibit()
            elif restore and self.restore == 'rescue-ncm' and self.rescue_suspended:
                self.manager.resume_rescue(background=True)
            self.manager.clear_state()
        finally:
            self.closed = True
            try:
                fcntl.flock(self.lock_file.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self.lock_file.close()
            except Exception:
                pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.release(restore=True)
        return False


class USBManager(object):
    """Serialize runtime USB mode transitions and common gadget operations."""

    def __init__(self,
                 lock_path=None,
                 state_path=None,
                 inhibit_path=None,
                 log_path=None,
                 gadget_root=DEFAULT_GADGET_ROOT,
                 udc_root=DEFAULT_UDC_ROOT,
                 dev_root=DEFAULT_DEV_ROOT,
                 rescue_script=DEFAULT_RESCUE_SCRIPT,
                 rescue_gadget=DEFAULT_RESCUE_GADGET,
                 upan_partition=DEFAULT_UPAN_PARTITION,
                 upan_mount=DEFAULT_UPAN_MOUNT,
                 usb_iface=DEFAULT_USB_IFACE,
                 runner=None,
                 popen=None,
                 sleeper=None,
                 monotonic=None):
        paths = _choose_runtime_paths()
        self.lock_path = lock_path or paths['lock_path']
        self.state_path = state_path or paths['state_path']
        self.inhibit_path = inhibit_path or paths['inhibit_path']
        self.log_path = log_path or paths['log_path']
        self.gadget_root = gadget_root
        self.udc_root = udc_root
        self.dev_root = dev_root
        self.rescue_script = rescue_script
        self.rescue_gadget = rescue_gadget
        self.upan_partition = upan_partition
        self.upan_mount = upan_mount
        self.usb_iface = usb_iface
        self.runner = runner or self._run_subprocess
        self.popen = popen or self._popen_subprocess
        self.sleeper = sleeper or time.sleep
        self.monotonic = monotonic or time.monotonic

    def acquire(self, mode, owner, restore='rescue-ncm', timeout=10.0):
        self._ensure_parent(self.lock_path)
        lock_file = open(self.lock_path, 'a+')
        deadline = self.monotonic() + timeout
        while True:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (IOError, OSError):
                if self.monotonic() >= deadline:
                    try:
                        lock_file.close()
                    except Exception:
                        pass
                    raise USBModeBusy('USB runtime owner is busy')
                self.sleeper(0.1)

        lease = USBLease(self, mode, owner, restore, lock_file)
        self.write_state(mode=mode, owner=owner, restore=restore)
        self._log('acquired mode=%s owner=%s restore=%s' %
                  (mode, owner, restore))
        return lease

    def write_state(self, mode, owner, restore):
        payload = {
            'mode': mode,
            'owner': owner,
            'role': 'host' if mode == 'host' else 'device',
            'started_at_monotonic': self.monotonic(),
            'restore': restore,
        }
        try:
            _write_text(self.state_path, json.dumps(payload, sort_keys=True))
        except Exception as exc:
            self._log('state write failed: %s' % exc)

    def clear_state(self):
        try:
            os.unlink(self.state_path)
        except Exception:
            pass

    def set_rescue_inhibit(self, mode, owner):
        text = 'mode=%s owner=%s\n' % (mode, owner)
        if not _write_text_best_effort(self.inhibit_path, text):
            _write_text_best_effort('/tmp/icopy-usb-inhibit-rescue', text)

    def clear_rescue_inhibit(self):
        for path in (self.inhibit_path, '/tmp/icopy-usb-inhibit-rescue'):
            try:
                os.unlink(path)
            except Exception:
                pass

    def is_rescue_active(self):
        if _read_text(os.path.join(self.rescue_gadget, 'UDC')).strip():
            return True
        if os.path.exists(self.rescue_script) and os.path.exists('/sys/class/net/%s' % self.usb_iface):
            return True
        return False

    def suspend_rescue(self, lease=None):
        was_active = self.is_rescue_active()
        if lease is not None:
            lease.rescue_suspended = was_active
        if not was_active:
            self._log('rescue already inactive')
            return False

        self._log('suspending rescue USB')
        self._run_rescue('stop', background=False)
        self.unbind_configfs_gadget(self.rescue_gadget)
        self._run(['ip', 'link', 'set', self.usb_iface, 'down'],
                  timeout=3, ignore_errors=True)
        self._run(['ifconfig', self.usb_iface, 'down'],
                  timeout=3, ignore_errors=True)
        self._run(['modprobe', '-r', 'g_ether'], timeout=3, ignore_errors=True)
        self.wait_rescue_unbound(timeout=2.0)
        return True

    def resume_rescue(self, background=True):
        self._log('resuming rescue USB background=%s' % background)
        return self._run_rescue('start', background=background)

    def wait_rescue_unbound(self, timeout=2.0):
        deadline = self.monotonic() + timeout
        udc_path = os.path.join(self.rescue_gadget, 'UDC')
        while self.monotonic() < deadline:
            if not _read_text(udc_path).strip():
                return True
            self.unbind_configfs_gadget(self.rescue_gadget)
            self.sleeper(0.1)
        return not _read_text(udc_path).strip()

    def unbind_configfs_gadget(self, gadget_path):
        if not gadget_path:
            return False
        udc_path = os.path.join(gadget_path, 'UDC')
        if not os.path.exists(udc_path):
            return False
        return _write_text_best_effort(udc_path, '\n')

    def unload_legacy_modules(self):
        for module in LEGACY_GADGET_MODULES:
            self._run(['modprobe', '-r', module], timeout=3, ignore_errors=True)

    def remove_stale_ttygs0(self):
        path = os.path.join(self.dev_root, 'ttyGS0')
        try:
            st = os.lstat(path)
        except Exception:
            return False
        if stat.S_ISCHR(st.st_mode):
            return False
        try:
            os.unlink(path)
            self._log('removed stale %s' % path)
            return True
        except Exception as exc:
            self._log('failed to remove stale %s: %s' % (path, exc))
            return False

    def umount_upan_partition(self):
        self._run(['umount', self.upan_mount], timeout=5, ignore_errors=True)

    def mount_upan_partition(self):
        self._run(['mkdir', '-p', self.upan_mount], timeout=3, ignore_errors=True)
        self._run(['mount', '-o', 'rw', self.upan_partition, self.upan_mount],
                  timeout=5, ignore_errors=True)

    def prepare_pc_mode_storage_serial(self, lease, old_acm_sig=None):
        self._log('prepare pc-mode storage+serial')
        self.suspend_rescue(lease)
        self.unbind_configfs_gadget(self.rescue_gadget)
        self.unload_legacy_modules()
        self.remove_stale_ttygs0()
        self.umount_upan_partition()
        self._run([
            'modprobe',
            'g_acm_ms',
            'file=%s' % self.upan_partition,
            'removable=1',
            'stall=0',
            'iManufacturer=proxmark.org',
        ], timeout=8, ignore_errors=False)
        self.wait_pc_mode_endpoints(old_acm_sig=old_acm_sig)

    def cleanup_device_mode(self, auto_remount=True, serial_baseline=False):
        self._log('cleanup device USB mode')
        self.unbind_configfs_gadget(self.rescue_gadget)
        self.unload_legacy_modules()
        self.remove_stale_ttygs0()
        if serial_baseline:
            self._run(['modprobe', 'g_serial'], timeout=5, ignore_errors=True)
        if auto_remount:
            self.mount_upan_partition()

    def prepare_ducky_configfs(self, lease, gadget_path=None):
        self._log('prepare ducky configfs')
        self.suspend_rescue(lease)
        self.unbind_configfs_gadget(self.rescue_gadget)
        if gadget_path:
            self.unbind_configfs_gadget(gadget_path)
        self.unload_legacy_modules()
        return self.detect_udc()

    def prepare_mirror_serial(self, lease):
        self._log('prepare mirror serial')
        self.suspend_rescue(lease)
        self.unbind_configfs_gadget(self.rescue_gadget)
        self.unload_legacy_modules()
        self.remove_stale_ttygs0()
        self._run(['modprobe', 'g_serial'], timeout=5, ignore_errors=False)
        return self.wait_char_device(
            os.path.join(self.dev_root, 'ttyGS0'),
            timeout=10.0,
            stable=0.5,
        )

    def prepare_host(self, lease):
        self._log('prepare host mode')
        self.set_rescue_inhibit(lease.mode, lease.owner)
        self.suspend_rescue(lease)
        self.unbind_configfs_gadget(self.rescue_gadget)
        self.unload_legacy_modules()

    def detect_udc(self):
        try:
            names = sorted(os.listdir(self.udc_root))
        except OSError:
            names = []
        for name in names:
            if name:
                return name
        raise USBError('No USB device controller found')

    def bind_configfs_gadget(self, gadget_path, udc):
        if not gadget_path:
            raise USBError('missing configfs gadget path')
        if not udc:
            udc = self.detect_udc()
        _write_text(os.path.join(gadget_path, 'UDC'), udc)
        self._log('bound %s to %s' % (gadget_path, udc))
        return udc

    def wait_char_device(self, path, timeout=5.0, stable=0.5):
        deadline = self.monotonic() + timeout
        last_sig = None
        stable_since = None
        while self.monotonic() < deadline:
            sig = dev_signature(path)
            now = self.monotonic()
            if sig is None:
                last_sig = None
                stable_since = None
            elif sig != last_sig:
                last_sig = sig
                stable_since = now
            elif stable_since is not None and now - stable_since >= stable:
                return sig
            self.sleeper(0.1)
        raise USBError('USB character device not ready: %s' % path)

    def wait_pc_mode_endpoints(self, old_acm_sig=None, timeout=10.0, stable=0.5,
                               allow_existing_acm_after=2.0):
        started_at = self.monotonic()
        deadline = self.monotonic() + timeout
        saw_acm_disconnect = old_acm_sig is None
        last_acm_sig = None
        acm_stable_since = None
        last_acm_any_sig = None
        acm_any_stable_since = None
        used_existing_acm = False
        last_gs_sig = None
        gs_stable_since = None
        gs_sig = None
        acm_sig = None

        while self.monotonic() < deadline:
            now = self.monotonic()
            self.remove_stale_ttygs0()

            gs_sig = dev_signature(os.path.join(self.dev_root, 'ttyGS0'))
            if gs_sig is None:
                last_gs_sig = None
                gs_stable_since = None
            elif gs_sig != last_gs_sig:
                last_gs_sig = gs_sig
                gs_stable_since = now

            acm_sig = dev_signature(os.path.join(self.dev_root, 'ttyACM0'))
            if acm_sig is None:
                saw_acm_disconnect = True
                last_acm_sig = None
                acm_stable_since = None
                last_acm_any_sig = None
                acm_any_stable_since = None
            elif saw_acm_disconnect or acm_sig != old_acm_sig:
                if acm_sig != last_acm_any_sig:
                    last_acm_any_sig = acm_sig
                    acm_any_stable_since = now
                if acm_sig != last_acm_sig:
                    last_acm_sig = acm_sig
                    acm_stable_since = now
            else:
                if acm_sig != last_acm_any_sig:
                    last_acm_any_sig = acm_sig
                    acm_any_stable_since = now

            gs_ready = (
                gs_stable_since is not None and
                now - gs_stable_since >= stable
            )
            acm_ready = (
                acm_stable_since is not None and
                now - acm_stable_since >= stable
            )
            if (not acm_ready and acm_sig is not None and
                    acm_any_stable_since is not None and
                    now - started_at >= allow_existing_acm_after and
                    now - acm_any_stable_since >= stable):
                # Some boards reset PM3 without changing /dev/ttyACM0's device
                # signature.  After rftask has ACKed CTL shutdown, a stable
                # existing ACM endpoint is safer than timing out and tearing
                # down a successfully configured g_acm_ms gadget.
                acm_ready = True
                used_existing_acm = True
            if gs_ready and acm_ready:
                self._log(
                    'pc-mode endpoints ready gs=%r acm=%r old_acm=%r '
                    'saw_disconnect=%s existing_acm=%s' % (
                        gs_sig,
                        acm_sig,
                        old_acm_sig,
                        saw_acm_disconnect,
                        used_existing_acm,
                    )
                )
                return (gs_sig, acm_sig)
            self.sleeper(0.1)

        self._log(
            'pc-mode endpoint timeout gs=%r gs_stable_since=%r acm=%r '
            'acm_stable_since=%r acm_any_stable_since=%r old_acm=%r '
            'saw_disconnect=%s' % (
                gs_sig,
                gs_stable_since,
                acm_sig,
                acm_stable_since,
                acm_any_stable_since,
                old_acm_sig,
                saw_acm_disconnect,
            )
        )
        raise USBError('PC mode endpoints not ready')

    def _run_rescue(self, action, background=False):
        if not os.path.exists(self.rescue_script):
            self._log('rescue script missing: %s' % self.rescue_script)
            return False
        cmd = [self.rescue_script, action]
        if background:
            try:
                self.popen(self._with_sudo_if_needed(cmd))
                return True
            except Exception as exc:
                self._log('rescue %s popen failed: %s' % (action, exc))
                return False
        return self._run(cmd, timeout=15, ignore_errors=True) == 0

    def _run(self, cmd, timeout=10, ignore_errors=False):
        full_cmd = self._with_sudo_if_needed(cmd)
        self._log('run: %s' % ' '.join(full_cmd))
        rc = self.runner(full_cmd, timeout)
        if rc != 0 and os.geteuid() != 0:
            rc = self.runner(list(cmd), timeout)
        self._log('rc=%s cmd=%s' % (rc, ' '.join(cmd)))
        if rc != 0 and not ignore_errors:
            raise USBError('command failed: %s' % ' '.join(cmd))
        return rc

    def _with_sudo_if_needed(self, cmd):
        if os.geteuid() == 0:
            return list(cmd)
        sudo = shutil.which('sudo')
        if sudo:
            return [sudo] + list(cmd)
        return list(cmd)

    def _run_subprocess(self, cmd, timeout):
        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout,
            )
            if result.stdout:
                try:
                    self._log(result.stdout.decode('utf-8', 'replace').strip())
                except Exception:
                    pass
            return result.returncode
        except Exception as exc:
            self._log('subprocess failed: %s' % exc)
            return -1

    def _popen_subprocess(self, cmd):
        return subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            close_fds=True,
        )

    def _ensure_parent(self, path):
        parent = _path_parent(path)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)

    def _log(self, message):
        line = '[%s %.3f] %s\n' % (
            time.strftime('%Y-%m-%d %H:%M:%S'),
            self.monotonic(),
            message,
        )
        try:
            self._ensure_parent(self.log_path)
            with open(self.log_path, 'a') as handle:
                handle.write(line)
        except Exception:
            pass


_default_manager = None


def get_default_manager():
    global _default_manager
    if _default_manager is None:
        _default_manager = USBManager()
    return _default_manager


def acquire(mode, owner, restore='rescue-ncm', timeout=10.0):
    return get_default_manager().acquire(
        mode=mode,
        owner=owner,
        restore=restore,
        timeout=timeout,
    )


def remove_stale_ttygs0():
    return get_default_manager().remove_stale_ttygs0()


def is_chardev(path):
    return _is_chardev(path)
