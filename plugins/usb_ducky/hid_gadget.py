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

"""Configfs USB HID/storage gadget lifecycle for USB Ducky."""

import glob
import os
import shutil
import subprocess
import time


KEYBOARD_REPORT_DESCRIPTOR = bytes([
    0x05, 0x01, 0x09, 0x06, 0xA1, 0x01, 0x05, 0x07,
    0x19, 0xE0, 0x29, 0xE7, 0x15, 0x00, 0x25, 0x01,
    0x75, 0x01, 0x95, 0x08, 0x81, 0x02, 0x95, 0x01,
    0x75, 0x08, 0x81, 0x03, 0x95, 0x05, 0x75, 0x01,
    0x05, 0x08, 0x19, 0x01, 0x29, 0x05, 0x91, 0x02,
    0x95, 0x01, 0x75, 0x03, 0x91, 0x03, 0x95, 0x06,
    0x75, 0x08, 0x15, 0x00, 0x25, 0x65, 0x05, 0x07,
    0x19, 0x00, 0x29, 0x65, 0x81, 0x00, 0xC0,
])


class HidGadgetError(RuntimeError):
    """Raised when HID gadget setup or teardown fails."""


class HidGadget(object):
    """Create a temporary configfs HID keyboard or HID+storage gadget."""

    def __init__(self, gadget_name='icopy_ducky',
                 gadget_root='/sys/kernel/config/usb_gadget',
                 udc_root='/sys/class/udc',
                 dev_root='/dev',
                 rescue_script='/usr/local/sbin/icopy-rescue-net.sh',
                 rescue_gadget='/sys/kernel/config/usb_gadget/icopy_rescue',
                 enable_hid=True,
                 storage_image=None,
                 storage_read_only=False,
                 runner=None,
                 sleeper=None):
        self.gadget_name = gadget_name
        self.gadget_root = gadget_root
        self.udc_root = udc_root
        self.dev_root = dev_root
        self.rescue_script = rescue_script
        self.rescue_gadget = rescue_gadget
        self.enable_hid = bool(enable_hid)
        self.storage_image = storage_image
        self.storage_read_only = bool(storage_read_only)
        self.runner = runner or self._run_subprocess
        self.sleeper = sleeper or time.sleep
        self.was_rescue_active = False
        self.bound_udc = ''
        self.hid_path = ''
        self._usb_lease = None

    @property
    def gadget_path(self):
        return os.path.join(self.gadget_root, self.gadget_name)

    def is_supported(self):
        return os.path.isdir(self.gadget_root) and bool(self._detect_udc())

    def start(self):
        """Switch the USB device controller to a HID keyboard/storage gadget."""
        if not os.path.isdir(self.gadget_root):
            raise HidGadgetError('USB configfs gadget root is missing')

        try:
            import usb_manager
            manager = usb_manager.USBManager(
                gadget_root=self.gadget_root,
                udc_root=self.udc_root,
                dev_root=self.dev_root,
                rescue_script=self.rescue_script,
                rescue_gadget=self.rescue_gadget,
                runner=self.runner,
                sleeper=self.sleeper,
            )
            lease = manager.acquire('ducky', owner='HidGadget')
            self._usb_lease = lease
            self.was_rescue_active = False
            self._remove_ducky_gadget()
            udc = lease.prepare_ducky_configfs(gadget_path=self.gadget_path)
            self._create_gadget()
            self.bound_udc = lease.bind_configfs_gadget(self.gadget_path, udc)
            self.hid_path = ''
            if self.has_hid:
                self.hid_path = self._wait_for_hidg()
            return self.hid_path
        except Exception:
            self._release_usb_lease(restore=True)
            try:
                self._remove_ducky_gadget()
            except Exception:
                pass
            raise

    @property
    def has_hid(self):
        return self.enable_hid

    @property
    def has_storage(self):
        return bool(self.storage_image)

    def stop(self, resume_rescue=True):
        """Remove the HID gadget and optionally restore rescue USB."""
        errors = []
        try:
            self._remove_ducky_gadget()
        except Exception as exc:
            errors.append(str(exc))

        self._release_usb_lease(restore=resume_rescue)

        if errors:
            raise HidGadgetError('; '.join(errors))

    def _release_usb_lease(self, restore=True):
        lease = self._usb_lease
        self._usb_lease = None
        if lease is None:
            return
        try:
            lease.release(restore=restore)
        except Exception:
            pass

    def _create_gadget(self):
        gadget = self.gadget_path
        cfg = os.path.join(gadget, 'configs', 'c.1')
        cfg_strings = os.path.join(cfg, 'strings', '0x409')
        strings = os.path.join(gadget, 'strings', '0x409')
        os.makedirs(gadget, exist_ok=True)
        self._write_text(os.path.join(gadget, 'idVendor'), '0x1d6b')
        self._write_text(os.path.join(gadget, 'idProduct'), '0x0105')
        self._write_text(os.path.join(gadget, 'bcdUSB'), '0x0200')
        self._write_text(os.path.join(gadget, 'bcdDevice'), '0x0100')

        os.makedirs(strings, exist_ok=True)
        self._write_text(os.path.join(strings, 'serialnumber'), 'icopy-ducky')
        self._write_text(os.path.join(strings, 'manufacturer'), 'iCopy-X')
        if self.has_hid and self.has_storage:
            product = 'iCopy-X Ducky HID+Storage'
            configuration = 'HID Keyboard + Storage'
        elif self.has_storage:
            product = 'iCopy-X Ducky Storage'
            configuration = 'USB Storage'
        else:
            product = 'iCopy-X USB Keyboard'
            configuration = 'HID Keyboard'
        self._write_text(os.path.join(strings, 'product'), product)

        os.makedirs(cfg_strings, exist_ok=True)
        self._write_text(os.path.join(cfg_strings, 'configuration'), configuration)
        self._write_text(os.path.join(cfg, 'MaxPower'), '100')

        if self.has_hid:
            self._create_hid_function(cfg)

        if self.has_storage:
            self._create_storage_function(cfg)

    def _create_hid_function(self, cfg):
        function = os.path.join(self.gadget_path, 'functions', 'hid.usb0')
        link = os.path.join(cfg, 'hid.usb0')

        os.makedirs(function, exist_ok=True)
        self._write_text(os.path.join(function, 'subclass'), '1')
        self._write_text(os.path.join(function, 'protocol'), '1')
        self._write_text(os.path.join(function, 'report_length'), '8')
        self._write_bytes(os.path.join(function, 'report_desc'),
                          KEYBOARD_REPORT_DESCRIPTOR)

        if not os.path.exists(link):
            os.symlink(function, link)

    def _create_storage_function(self, cfg):
        function = os.path.join(self.gadget_path, 'functions',
                                'mass_storage.usb0')
        lun = os.path.join(function, 'lun.0')
        link = os.path.join(cfg, 'mass_storage.usb0')

        if not os.path.exists(self.storage_image):
            raise HidGadgetError('storage image is missing')

        os.makedirs(function, exist_ok=True)
        os.makedirs(lun, exist_ok=True)
        self._write_text(os.path.join(function, 'stall'), '0')
        self._write_text(os.path.join(lun, 'removable'), '1')
        self._write_text(os.path.join(lun, 'ro'),
                         '1' if self.storage_read_only else '0')
        self._write_text(os.path.join(lun, 'file'), self.storage_image)

        if not os.path.exists(link):
            os.symlink(function, link)

    def _remove_ducky_gadget(self):
        gadget = self.gadget_path
        if not os.path.exists(gadget):
            return

        self._write_text_best_effort(os.path.join(gadget, 'UDC'), '\n')

        cfg = os.path.join(gadget, 'configs', 'c.1')
        for link_name in ('hid.usb0', 'mass_storage.usb0'):
            link = os.path.join(cfg, link_name)
            if os.path.islink(link) or os.path.exists(link):
                try:
                    os.unlink(link)
                except OSError:
                    pass

        self._write_text_best_effort(
            os.path.join(gadget, 'functions', 'mass_storage.usb0',
                         'lun.0', 'file'),
            '',
        )

        for path in (
            os.path.join(gadget, 'functions', 'hid.usb0'),
            os.path.join(gadget, 'functions', 'mass_storage.usb0', 'lun.0'),
            os.path.join(gadget, 'functions', 'mass_storage.usb0'),
            os.path.join(cfg, 'strings', '0x409'),
            cfg,
            os.path.join(gadget, 'strings', '0x409'),
            os.path.join(gadget, 'strings'),
            os.path.join(gadget, 'functions'),
            os.path.join(gadget, 'configs'),
            gadget,
        ):
            self._safe_rmdir(path)

    def _detect_udc(self):
        try:
            names = sorted(os.listdir(self.udc_root))
        except OSError:
            names = []
        for name in names:
            if name:
                return name
        return ''

    def _wait_for_hidg(self, timeout=5.0):
        deadline = time.time() + timeout
        pattern = os.path.join(self.dev_root, 'hidg*')
        while time.time() < deadline:
            matches = sorted(glob.glob(pattern))
            if matches:
                return matches[0]
            self.sleeper(0.1)
        raise HidGadgetError('HID device did not appear')

    def _is_rescue_active(self):
        udc = self._read_text(os.path.join(self.rescue_gadget, 'UDC')).strip()
        if udc:
            return True
        if os.path.exists(self.rescue_script) and os.path.exists('/sys/class/net/usb0'):
            return True
        return False

    def _unbind_rescue_configfs(self):
        self._write_text_best_effort(os.path.join(self.rescue_gadget, 'UDC'), '\n')

    def _unload_legacy_modules(self):
        for module in ('g_hid', 'g_serial', 'g_mass_storage', 'g_ether', 'g_acm_ms'):
            self._run(['modprobe', '-r', module], timeout=3, ignore_errors=True)

    def _run_rescue(self, action, background=False):
        if not os.path.exists(self.rescue_script):
            return False
        cmd = [self.rescue_script, action]
        if background:
            return self._popen(cmd)
        return self._run(cmd, timeout=15, ignore_errors=True) == 0

    def _run(self, cmd, timeout=10, ignore_errors=False):
        rc = self.runner(self._with_sudo_if_needed(cmd), timeout)
        if rc != 0 and os.geteuid() != 0:
            rc = self.runner(cmd, timeout)
        if rc != 0 and not ignore_errors:
            raise HidGadgetError('command failed: %s' % ' '.join(cmd))
        return rc

    def _popen(self, cmd):
        try:
            subprocess.Popen(
                self._with_sudo_if_needed(cmd),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                close_fds=True,
            )
            return True
        except Exception:
            return False

    def _run_subprocess(self, cmd, timeout):
        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
            return result.returncode
        except Exception:
            return -1

    def _with_sudo_if_needed(self, cmd):
        if os.geteuid() == 0:
            return list(cmd)
        sudo = shutil.which('sudo')
        if sudo:
            return [sudo] + list(cmd)
        return list(cmd)

    def _write_text(self, path, text):
        with open(path, 'w') as handle:
            handle.write(str(text))

    def _write_bytes(self, path, data):
        with open(path, 'wb') as handle:
            handle.write(data)

    def _write_text_best_effort(self, path, text):
        try:
            self._write_text(path, text)
        except Exception:
            pass

    def _read_text(self, path):
        try:
            with open(path, 'r') as handle:
                return handle.read()
        except Exception:
            return ''

    def _safe_rmdir(self, path):
        try:
            os.rmdir(path)
        except OSError:
            pass
