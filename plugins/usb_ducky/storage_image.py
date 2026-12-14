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

"""FAT32 backing-image management for USB Ducky storage mode.

USB mass-storage gadgets expose block devices, not directories.  This module
keeps that detail local to the plugin: users manage a mounted folder, while
the host sees a small FAT32 image as the Ducky storage LUN.
"""

import os
import shutil
import subprocess
import time


DEFAULT_IMAGE_PATH = '/mnt/upan/.icopy_ducky_storage.img'
DEFAULT_STAGING_DIR = '/mnt/upan/ducky_storage'
DEFAULT_MOUNT_DIR = '/mnt/upan/.icopy_ducky_storage_mount'
DEFAULT_BACKUP_DIR = '/mnt/upan/ducky_storage_backups'
DEFAULT_PREVIEW_MOUNT_DIR = '/tmp/icopy_ducky_preview'
LEGACY_MOUNT_DIR = '/mnt/upan/ducky_storage'
MIN_COMPAT_FAT32_SIZE_MB = 64
DEFAULT_SIZE_MB = MIN_COMPAT_FAT32_SIZE_MB
BACKUP_SLOTS = (1, 2, 3)


class StorageImageError(RuntimeError):
    """Raised when the Ducky storage image cannot be managed safely."""


class StorageImageManager(object):
    """Manage the Ducky FAT32 storage image and local mount point."""

    def __init__(self, image_path=DEFAULT_IMAGE_PATH,
                 mount_dir=DEFAULT_MOUNT_DIR,
                 staging_dir=DEFAULT_STAGING_DIR,
                 backup_dir=DEFAULT_BACKUP_DIR,
                 preview_mount_dir=DEFAULT_PREVIEW_MOUNT_DIR,
                 legacy_mount_dir=LEGACY_MOUNT_DIR,
                 size_mb=DEFAULT_SIZE_MB,
                 runner=None,
                 sleeper=None,
                 mounts_path='/proc/mounts'):
        self.image_path = image_path
        self.mount_dir = mount_dir
        self.staging_dir = staging_dir
        self.backup_dir = backup_dir
        self.preview_mount_dir = preview_mount_dir
        self.legacy_mount_dir = legacy_mount_dir
        self.size_mb = max(int(size_mb), MIN_COMPAT_FAT32_SIZE_MB)
        self.runner = runner or self._run_subprocess
        self.sleeper = sleeper or time.sleep
        self.mounts_path = mounts_path

    def status(self):
        """Return compact status for the on-device debug page."""
        return {
            'image_path': self.image_path,
            'mount_dir': self.mount_dir,
            'staging_dir': self.staging_dir,
            'backup_dir': self.backup_dir,
            'exists': os.path.exists(self.image_path),
            'size': self.image_size(),
            'mounted': self.is_mounted(self.mount_dir),
            'legacy_mounted': self.is_mounted(self.legacy_mount_dir),
            'staging_files': self._count_visible_entries(self.staging_dir),
            'slots': {
                slot: {
                    'path': self.slot_path(slot),
                    'exists': os.path.exists(self.slot_path(slot)),
                    'size': self._path_size(self.slot_path(slot)),
                }
                for slot in BACKUP_SLOTS
            },
        }

    def image_size(self):
        return self._path_size(self.image_path)

    def ensure_image(self):
        """Create and format the image when it does not exist."""
        if os.path.exists(self.image_path):
            return False
        self._create_image_file(clear=False)
        self._mkfs_fat32()
        return True

    def format_image(self):
        """Unmount, recreate and format the FAT32 image."""
        self.unmount_local(ignore_missing=True)
        self.unmount_local(self.preview_mount_dir, ignore_missing=True)
        self.unmount_local(self.legacy_mount_dir, ignore_missing=True)
        self._create_image_file(clear=True)
        self._mkfs_fat32()
        return self.image_path

    def mount_local(self, read_only=False, mount_dir=None):
        """Mount the image on the local filesystem for browsing/editing."""
        mount_dir = mount_dir or self.mount_dir
        self.unmount_local(self.legacy_mount_dir, ignore_missing=True)
        self.ensure_image()
        os.makedirs(mount_dir, exist_ok=True)
        if self.is_mounted(mount_dir):
            return mount_dir

        options = 'loop,ro' if read_only else 'loop,rw,sync'
        rc = self._run(['mount', '-o', options, self.image_path, mount_dir],
                       timeout=15)
        if rc != 0:
            raise StorageImageError('mount failed for %s' % mount_dir)
        return mount_dir

    def unmount_local(self, mount_dir=None, ignore_missing=False):
        """Unmount the local image mount point."""
        mount_dir = mount_dir or self.mount_dir
        if not self.is_mounted(mount_dir):
            if ignore_missing:
                return False
            return False
        rc = self._run(['umount', mount_dir], timeout=15)
        if rc != 0:
            raise StorageImageError('umount failed for %s' % mount_dir)
        return True

    def prepare_for_host(self, sync_staging=True):
        """Ensure the image exists and is not mounted locally."""
        self.ensure_image()
        if sync_staging:
            self.sync_staging_to_image()
        self.unmount_local(ignore_missing=True)
        self.unmount_local(self.preview_mount_dir, ignore_missing=True)
        self.unmount_local(self.legacy_mount_dir, ignore_missing=True)
        return self.image_path

    def sync_staging_to_image(self):
        """Copy PC-mode-visible staging files into the FAT32 image."""
        self.ensure_image()
        self.unmount_local(self.legacy_mount_dir, ignore_missing=True)
        staging_parent = os.path.dirname(self.staging_dir)
        if staging_parent and not os.path.isdir(staging_parent):
            return 0
        os.makedirs(self.staging_dir, exist_ok=True)
        if self._count_visible_entries(self.staging_dir) <= 0:
            return 0

        self.unmount_local(ignore_missing=True)
        mount_dir = self.mount_local(read_only=False)
        try:
            return _copy_tree_contents(self.staging_dir, mount_dir)
        finally:
            self.unmount_local(ignore_missing=True)

    def backup_slot(self, slot):
        """Copy the current image into one of the fixed backup slots."""
        slot = self._check_slot(slot)
        self.prepare_for_host()
        os.makedirs(self.backup_dir, exist_ok=True)
        target = self.slot_path(slot)
        tmp = target + '.part'
        shutil.copyfile(self.image_path, tmp)
        os.replace(tmp, target)
        return target

    def restore_slot(self, slot):
        """Restore the current image from one of the fixed backup slots."""
        slot = self._check_slot(slot)
        source = self.slot_path(slot)
        if not os.path.exists(source):
            raise StorageImageError('backup slot %d is empty' % slot)
        self.unmount_local(ignore_missing=True)
        self.unmount_local(self.preview_mount_dir, ignore_missing=True)
        tmp = self.image_path + '.part'
        shutil.copyfile(source, tmp)
        os.replace(tmp, self.image_path)
        return self.image_path

    def slot_path(self, slot):
        slot = self._check_slot(slot)
        return os.path.join(self.backup_dir, 'slot%d.img' % slot)

    def preview_entries(self, limit=12):
        """Return a short top-level preview of files inside the image."""
        self.ensure_image()
        self.sync_staging_to_image()
        transient = False
        preview_dir = self.mount_dir

        if not self.is_mounted(preview_dir):
            preview_dir = self.preview_mount_dir
            self.unmount_local(preview_dir, ignore_missing=True)
            self.mount_local(read_only=True, mount_dir=preview_dir)
            transient = True

        try:
            return self._scan_preview(preview_dir, limit=limit)
        finally:
            if transient:
                self.unmount_local(preview_dir, ignore_missing=True)

    def is_mounted(self, mount_dir):
        mount_dir = os.path.abspath(mount_dir)
        try:
            with open(self.mounts_path, 'r') as handle:
                lines = handle.readlines()
        except Exception:
            return False
        for line in lines:
            parts = line.split()
            if len(parts) >= 2 and _decode_mount_field(parts[1]) == mount_dir:
                return True
        return False

    def _create_image_file(self, clear=False):
        parent = os.path.dirname(self.image_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        mode = 'wb' if clear else 'ab'
        with open(self.image_path, mode) as handle:
            handle.truncate(self.size_mb * 1024 * 1024)

    def _mkfs_fat32(self):
        # Keep the image large enough for strict FAT32 hosts such as macOS.
        commands = [
            ['mkfs.vfat', '-F', '32', '-n', 'ICOPYLOOT', self.image_path],
            ['mkfs.fat', '-F', '32', '-n', 'ICOPYLOOT', self.image_path],
            ['busybox', 'mkfs.vfat', '-F', '32', '-n', 'ICOPYLOOT',
             self.image_path],
        ]
        last_rc = -1
        for cmd in commands:
            last_rc = self._run(cmd, timeout=30)
            if last_rc == 0:
                return
        raise StorageImageError('mkfs.vfat failed rc=%s' % last_rc)

    def _scan_preview(self, root, limit=12):
        entries = []
        try:
            names = sorted(os.listdir(root), key=lambda name: name.lower())
        except OSError as exc:
            raise StorageImageError('preview failed: %s' % exc)

        for name in names:
            if len(entries) >= limit:
                break
            path = os.path.join(root, name)
            try:
                if os.path.isdir(path):
                    entries.append('[D] %s' % name)
                else:
                    entries.append('%s %s' % (_format_bytes(os.path.getsize(path)),
                                             name))
            except OSError:
                entries.append('? %s' % name)
        if not entries:
            entries.append('(empty)')
        return entries

    def _check_slot(self, slot):
        try:
            slot = int(slot)
        except (TypeError, ValueError):
            raise StorageImageError('invalid backup slot')
        if slot not in BACKUP_SLOTS:
            raise StorageImageError('invalid backup slot %s' % slot)
        return slot

    def _path_size(self, path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def _count_visible_entries(self, path):
        try:
            names = os.listdir(path)
        except OSError:
            return 0
        return len([
            name for name in names
            if name and not name.startswith('.') and not name.startswith('._')
        ])

    def _run(self, cmd, timeout=10):
        return self.runner(list(cmd), timeout)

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


def _decode_mount_field(value):
    return str(value).replace('\\040', ' ')


def _copy_tree_contents(source, dest):
    copied = 0
    for name in sorted(os.listdir(source), key=lambda item: item.lower()):
        if not name or name.startswith('.') or name.startswith('._'):
            continue
        src = os.path.join(source, name)
        dst = os.path.join(dest, name)
        if os.path.islink(src):
            continue
        if os.path.isdir(src):
            os.makedirs(dst, exist_ok=True)
            copied += _copy_tree_contents(src, dst)
        elif os.path.isfile(src):
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            shutil.copy2(src, dst)
            copied += 1
    return copied


def _format_bytes(value):
    value = int(value or 0)
    units = ('B', 'KiB', 'MiB', 'GiB')
    amount = float(value)
    unit = units[0]
    for unit in units:
        if amount < 1024.0 or unit == units[-1]:
            break
        amount /= 1024.0
    if unit == 'B':
        return '%dB' % value
    return '%.1f%s' % (amount, unit)
