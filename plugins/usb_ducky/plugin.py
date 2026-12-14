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

"""USB Ducky plugin.

The plugin is intentionally manual: users choose a payload from the UPAN
partition, confirm it, and the activity restores the rescue USB network after
the temporary HID keyboard gadget exits.
"""

import os
import threading

from lib.actbase import BaseActivity
from lib import actstack, resources
from lib._constants import (
    BG_COLOR,
    COLOR_ACCENT,
    NORMAL_TEXT_COLOR,
    SCREEN_W,
    KEY_UP,
    KEY_DOWN,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_OK,
    KEY_M1,
    KEY_M2,
    KEY_PWR,
    KEY_ALL,
)
from lib.widget import ListView, Toast

try:
    from .ducky_script import (
        DuckyScriptError,
        parse_ducky_script,
        summarize_actions,
    )
    from .hid_gadget import HidGadget, HidGadgetError
    from .hid_keyboard import (
        DuckyCancelled,
        HidKeyboardWriter,
        validate_actions,
    )
    from .storage_image import (
        DEFAULT_BACKUP_DIR,
        DEFAULT_IMAGE_PATH,
        DEFAULT_MOUNT_DIR,
        DEFAULT_STAGING_DIR,
        StorageImageError,
        StorageImageManager,
    )
except ImportError:  # pragma: no cover - on-device plugin loader path
    from ducky_script import DuckyScriptError, parse_ducky_script, summarize_actions
    from hid_gadget import HidGadget, HidGadgetError
    from hid_keyboard import DuckyCancelled, HidKeyboardWriter, validate_actions
    from storage_image import (
        DEFAULT_BACKUP_DIR,
        DEFAULT_IMAGE_PATH,
        DEFAULT_MOUNT_DIR,
        DEFAULT_STAGING_DIR,
        StorageImageError,
        StorageImageManager,
    )


PAYLOAD_DIR = '/mnt/upan/ducky'
PAYLOAD_EXTENSIONS = ('.txt', '.duck', '.ducky')
IGNORED_PREFIXES = ('.', '._')
CONTENT_TAG = 'usb_ducky_content'
SAFE_LIST_ROWS = 4
SAFE_PREVIEW_ROWS = 7


TEXT_ZH = {
    'USB Ducky': 'USB Ducky',
    'Back': '返回',
    'Run': '执行',
    'Refresh': '刷新',
    'Cancel': '取消',
    'Stop': '停止',
    'Again': '再次',
    'Payloads': '列表',
    'Open': '打开',
    'Select': '选择',
    'Storage': '存储',
    'Loot Storage': 'Loot存储',
    'Preview image': '预览镜像',
    'Mount local': '本机挂载',
    'Unmount local': '取消挂载',
    'Sync folder': '同步文件夹',
    'Format image': '格式化镜像',
    'Backup slot': '备份槽',
    'Restore slot': '恢复槽',
    'Backup slots': '备份槽',
    'Restore slots': '恢复槽',
    'Slot': '槽',
    'Image': '镜像',
    'Folder': '文件夹',
    'Mounted': '已挂载',
    'Not mounted': '未挂载',
    'Mode': '模式',
    'Storage active.': '存储已连接',
    'Eject host, then Stop.': '电脑弹出后按停止',
    'Mount local to preview loot.': '本机挂载后查看loot',
    'Storage action': '存储操作',
    'Proceed?': '确认执行?',
    'Running action': '正在操作',
    'Action failed': '操作失败',
    'No payloads found.': '未找到payload',
    'Put files in:': '文件放到:',
    'Supported: .txt .duck': '支持: .txt .duck',
    'Confirm Payload': '确认Payload',
    'Commands': '命令',
    'Text chars': '字符',
    'Delay': '延时',
    'USB SSH pauses while running.': '执行时USB SSH会暂停',
    'Preparing HID': '准备HID',
    'Typing payload': '发送payload',
    'Restoring USB': '恢复USB',
    'Canceling': '正在停止',
    'Done.': '完成',
    'Cancelled.': '已停止',
    'USB SSH is restarting.': 'USB SSH正在恢复',
    'Payload validates.': 'Payload校验通过',
    'No USB changes.': '未修改USB状态',
    'Payload is empty.': 'Payload为空',
    'Read failed': '读取失败',
    'Parse failed': '解析失败',
    'HID failed': 'HID失败',
}


def list_payloads(root=PAYLOAD_DIR):
    """Return top-level payload files sorted by display name."""
    return [
        item for item in list_payload_entries(root, root=root)
        if item.get('type') == 'file'
    ]


def list_payload_entries(directory=PAYLOAD_DIR, root=PAYLOAD_DIR):
    """Return directory entries for the payload browser.

    Directories are listed before payload files.  Hidden names, macOS
    AppleDouble sidecars and symlinks are ignored.
    """
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        pass

    directory = _safe_browser_dir(directory, root)
    entries = []
    try:
        names = os.listdir(directory)
    except OSError:
        names = []

    for name in names:
        if not name or any(name.startswith(prefix) for prefix in IGNORED_PREFIXES):
            continue
        path = os.path.join(directory, name)
        if os.path.islink(path):
            continue
        item_type = None
        if os.path.isdir(path):
            item_type = 'dir'
        elif os.path.isfile(path) and name.lower().endswith(PAYLOAD_EXTENSIONS):
            item_type = 'file'
        if item_type is None:
            continue

        try:
            stat = os.stat(path)
            size = stat.st_size
            mtime = stat.st_mtime
        except OSError:
            size = 0
            mtime = 0
        entries.append({
            'type': item_type,
            'name': name,
            'path': path,
            'relative': _relative_payload_path(path, root),
            'size': size,
            'mtime': mtime,
        })

    entries.sort(key=lambda item: (
        0 if item['type'] == 'dir' else 1,
        item['name'].lower(),
    ))
    return entries


def _safe_browser_dir(directory, root=PAYLOAD_DIR):
    root_abs = os.path.abspath(root)
    directory_abs = os.path.abspath(directory or root_abs)
    if directory_abs == root_abs or directory_abs.startswith(root_abs + os.sep):
        return directory_abs
    return root_abs


def _relative_payload_path(path, root=PAYLOAD_DIR):
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return os.path.basename(path)


def short_label(name, max_chars=25):
    """Fit long payload filenames into the device list width."""
    text = str(name or '')
    if len(text) <= max_chars:
        return text
    keep = max(1, max_chars - 3)
    head = (keep + 1) // 2
    tail = keep - head
    return '%s...%s' % (text[:head], text[-tail:])


class UsbDuckyActivity(BaseActivity):
    """Interactive payload picker and runner."""

    STATE_LIST = 'list'
    STATE_CONFIRM = 'confirm'
    STATE_RUNNING = 'running'
    STATE_RESULT = 'result'
    STATE_ERROR = 'error'
    STATE_STORAGE = 'storage'
    STATE_STORAGE_SLOTS = 'storage_slots'
    STATE_STORAGE_CONFIRM = 'storage_confirm'
    STATE_STORAGE_BUSY = 'storage_busy'
    STATE_STORAGE_RESULT = 'storage_result'

    def __init__(self, bundle=None):
        super(UsbDuckyActivity, self).__init__(bundle)
        self._state = self.STATE_LIST
        self._toast = None
        self._listview = None
        self._entries = []
        self._labels = []
        self._current_dir = PAYLOAD_DIR
        self._selected_path = ''
        self._selected_actions = []
        self._selected_attackmode = ('HID',)
        self._progress_value = 0
        self._progress_message = ''
        self._cancel_requested = False
        self._gadget = None
        self._storage = StorageImageManager()
        self._storage_items = []
        self._storage_slot_action = ''
        self._storage_result_slot_action = ''
        self._pending_storage_item = None

    def onCreate(self, bundle):
        super(UsbDuckyActivity, self).onCreate(bundle)
        canvas = self.getCanvas()
        if canvas is not None:
            self._toast = Toast(canvas)
        self._show_payloads()

    def onDestroy(self):
        self._cancel_requested = True
        super(UsbDuckyActivity, self).onDestroy()

    def onKeyEvent(self, key):
        if self._state == self.STATE_RUNNING:
            if key in (KEY_M1, KEY_PWR):
                self._request_cancel()
            return

        if self.isbusy():
            return

        if self._state == self.STATE_LIST:
            self._handle_list_key(key)
        elif self._state == self.STATE_CONFIRM:
            self._handle_confirm_key(key)
        elif self._state == self.STATE_STORAGE:
            self._handle_storage_key(key)
        elif self._state == self.STATE_STORAGE_SLOTS:
            self._handle_storage_slots_key(key)
        elif self._state == self.STATE_STORAGE_CONFIRM:
            self._handle_storage_confirm_key(key)
        elif self._state == self.STATE_STORAGE_BUSY:
            return
        elif self._state == self.STATE_STORAGE_RESULT:
            self._handle_storage_result_key(key)
        elif self._state in (self.STATE_RESULT, self.STATE_ERROR):
            self._handle_result_key(key)

    def _handle_list_key(self, key):
        if key == KEY_UP and self._listview is not None:
            self._listview.prev()
            self._update_title()
        elif key == KEY_DOWN and self._listview is not None:
            self._listview.next()
            self._update_title()
        elif key == KEY_LEFT and self._listview is not None:
            page = self._listview.getPagePosition()
            if page > 0:
                self._listview.goto_page(page - 1)
                self._update_title()
        elif key == KEY_RIGHT and self._listview is not None:
            page = self._listview.getPagePosition()
            if page < self._listview.getPageCount() - 1:
                self._listview.goto_page(page + 1)
                self._update_title()
        elif key in (KEY_M2, KEY_OK):
            self._open_selected_entry()
        elif key == KEY_ALL:
            self._show_payloads()
        elif key in (KEY_M1, KEY_PWR):
            if key == KEY_M1 and self._go_parent_dir():
                return
            if self._handlePWR():
                return
            self.finish()

    def _handle_confirm_key(self, key):
        if key == KEY_PWR:
            if self._handlePWR():
                return
            self.finish()
        elif key == KEY_M1:
            self._show_payloads()
        elif key in (KEY_M2, KEY_OK):
            self._start_payload()
        elif key == KEY_ALL:
            self._show_result(
                '%s\n%s' % (self._t('Payload validates.'),
                            self._t('No USB changes.'))
            )

    def _handle_result_key(self, key):
        if key == KEY_PWR:
            if self._handlePWR():
                return
            self.finish()
        elif (self._state == self.STATE_RESULT and key == KEY_M2 and
              self._selected_path and
              (self._selected_actions or self._selected_uses_storage())):
            self._start_payload()
        elif key in (KEY_M1, KEY_M2, KEY_OK):
            self._show_payloads()
        elif key == KEY_ALL:
            self._show_payloads()

    def _handle_storage_key(self, key):
        if key == KEY_UP and self._listview is not None:
            self._listview.prev()
            self._update_storage_title()
        elif key == KEY_DOWN and self._listview is not None:
            self._listview.next()
            self._update_storage_title()
        elif key == KEY_LEFT and self._listview is not None:
            page = self._listview.getPagePosition()
            if page > 0:
                self._listview.goto_page(page - 1)
                self._update_storage_title()
        elif key == KEY_RIGHT and self._listview is not None:
            page = self._listview.getPagePosition()
            if page < self._listview.getPageCount() - 1:
                self._listview.goto_page(page + 1)
                self._update_storage_title()
        elif key in (KEY_M2, KEY_OK):
            self._open_storage_item()
        elif key == KEY_ALL:
            self._show_storage_menu()
        elif key in (KEY_M1, KEY_PWR):
            if key == KEY_PWR and self._handlePWR():
                return
            self._show_payloads()

    def _handle_storage_slots_key(self, key):
        if key == KEY_UP and self._listview is not None:
            self._listview.prev()
            self._update_storage_title()
        elif key == KEY_DOWN and self._listview is not None:
            self._listview.next()
            self._update_storage_title()
        elif key == KEY_LEFT and self._listview is not None:
            page = self._listview.getPagePosition()
            if page > 0:
                self._listview.goto_page(page - 1)
                self._update_storage_title()
        elif key == KEY_RIGHT and self._listview is not None:
            page = self._listview.getPagePosition()
            if page < self._listview.getPageCount() - 1:
                self._listview.goto_page(page + 1)
                self._update_storage_title()
        elif key in (KEY_M2, KEY_OK):
            self._open_storage_item()
        elif key == KEY_ALL:
            self._show_storage_slots(self._storage_slot_action)
        elif key in (KEY_M1, KEY_PWR):
            if key == KEY_PWR and self._handlePWR():
                return
            self._show_storage_menu()

    def _handle_storage_confirm_key(self, key):
        if key in (KEY_M1, KEY_PWR):
            if key == KEY_PWR and self._handlePWR():
                return
            self._return_from_storage_confirm()
        elif key in (KEY_M2, KEY_OK):
            self._start_storage_action(self._pending_storage_item)

    def _handle_storage_result_key(self, key):
        if key == KEY_PWR:
            if self._handlePWR():
                return
            self._show_payloads()
        elif key in (KEY_M1, KEY_M2, KEY_OK, KEY_ALL):
            self._return_from_storage_result()

    def _show_payloads(self):
        self._state = self.STATE_LIST
        self._selected_actions = []
        self._selected_attackmode = ('HID',)
        self._current_dir = _safe_browser_dir(self._current_dir)
        self._entries = self._browser_entries()
        self._labels = [self._entry_label(item) for item in self._entries]
        self._clear_content()

        if not self._entries:
            self.setTitle(self._t('USB Ducky'))
            self.setLeftButton(self._t('Back'))
            self.setRightButton(self._t('Refresh'))
            self._draw_lines([
                self._t('No payloads found.'),
                '',
                self._t('Put files in:'),
                PAYLOAD_DIR,
                self._t('Supported: .txt .duck'),
            ])
            return

        canvas = self.getCanvas()
        if canvas is None:
            return
        self.setLeftButton(self._t('Back'))
        self.setRightButton(self._t('Open'))
        self._listview = ListView(canvas)
        self._listview.setDisplayItemMax(SAFE_LIST_ROWS)
        self._listview.setPageModeEnable(True)
        self._listview.setItems(self._labels)
        self._listview.setOnPageChangeCall(lambda _page: self._update_title())
        self._listview.show()
        self._update_title()

    def _show_storage_menu(self):
        self._state = self.STATE_STORAGE
        self._pending_storage_item = None
        self._storage_slot_action = ''
        self._storage_result_slot_action = ''
        self._storage_items = self._build_storage_items()
        labels = [item['label'] for item in self._storage_items]
        self._clear_content()

        canvas = self.getCanvas()
        if canvas is None:
            return
        self.setLeftButton(self._t('Back'))
        self.setRightButton(self._t('Select'))
        self._listview = ListView(canvas)
        self._listview.setDisplayItemMax(SAFE_LIST_ROWS)
        self._listview.setPageModeEnable(True)
        self._listview.setItems(labels)
        self._listview.setOnPageChangeCall(lambda _page: self._update_storage_title())
        self._listview.show()
        self._update_storage_title()

    def _build_storage_items(self):
        status = self._storage.status()
        mounted = self._t('Mounted') if status['mounted'] else self._t('Not mounted')
        size = _format_bytes(status['size']) if status['exists'] else 'missing'
        backup_summary = _slot_summary(status['slots'])
        staged = int(status.get('staging_files') or 0)
        items = [
            {
                'action': 'preview',
                'label': short_label('%s [%s]' % (self._t('Preview image'), mounted), 28),
            },
            {
                'action': 'sync',
                'label': short_label('%s (%d)' % (self._t('Sync folder'), staged), 28),
            },
            {
                'action': 'mount',
                'label': short_label('%s image' % self._t('Mount local'), 28),
            },
            {
                'action': 'unmount',
                'label': self._t('Unmount local'),
            },
            {
                'action': 'format',
                'confirm': True,
                'label': '%s (%s)' % (self._t('Format image'), size),
            },
            {
                'action': 'backup_slots',
                'label': short_label('%s [%s]' % (
                    self._t('Backup slots'), backup_summary,
                ), 28),
            },
            {
                'action': 'restore_slots',
                'label': short_label('%s [%s]' % (
                    self._t('Restore slots'), backup_summary,
                ), 28),
            },
        ]
        return items

    def _show_storage_slots(self, slot_action):
        if slot_action not in ('backup', 'restore'):
            self._show_storage_menu()
            return
        self._state = self.STATE_STORAGE_SLOTS
        self._pending_storage_item = None
        self._storage_slot_action = slot_action
        self._storage_items = self._build_storage_slot_items(slot_action)
        labels = [item['label'] for item in self._storage_items]
        self._clear_content()

        canvas = self.getCanvas()
        if canvas is None:
            return
        self.setLeftButton(self._t('Back'))
        self.setRightButton(self._t('Select'))
        self._listview = ListView(canvas)
        self._listview.setDisplayItemMax(SAFE_LIST_ROWS)
        self._listview.setPageModeEnable(True)
        self._listview.setItems(labels)
        self._listview.setOnPageChangeCall(lambda _page: self._update_storage_title())
        self._listview.show()
        self._update_storage_title()

    def _build_storage_slot_items(self, slot_action):
        status = self._storage.status()
        items = []
        for slot in (1, 2, 3):
            slot_status = status['slots'][slot]
            slot_size = _format_bytes(slot_status['size']) if slot_status['exists'] else 'empty'
            items.append({
                'action': slot_action,
                'slot': slot,
                'confirm': True,
                'label': '%s %d (%s)' % (self._t('Slot'), slot, slot_size),
            })
        return items

    def _open_storage_item(self):
        item = self._selected_storage_item()
        if item is None:
            self._return_to_current_storage_menu()
            return
        if item.get('action') == 'backup_slots':
            self._show_storage_slots('backup')
            return
        if item.get('action') == 'restore_slots':
            self._show_storage_slots('restore')
            return
        if item.get('confirm'):
            self._show_storage_confirm(item)
            return
        self._start_storage_action(item)

    def _show_storage_confirm(self, item):
        self._state = self.STATE_STORAGE_CONFIRM
        self._pending_storage_item = item
        self._clear_content()
        self.setTitle(self._storage_action_title(item.get('action')))
        self.setLeftButton(self._t('Cancel'))
        self.setRightButton(self._t('Run'))
        lines = [
            item.get('label', ''),
            '',
            self._t('Proceed?'),
        ]
        if item.get('action') == 'format':
            lines.extend(['', DEFAULT_IMAGE_PATH])
        elif item.get('action') in ('backup', 'restore'):
            lines.extend(['', os.path.join(DEFAULT_BACKUP_DIR,
                                           'slot%d.img' % item.get('slot'))])
        self._draw_lines(lines, y=58, line_h=17)

    def _start_storage_action(self, item):
        if item is None:
            self._return_to_current_storage_menu()
            return
        self._state = self.STATE_STORAGE_BUSY
        self._pending_storage_item = item
        action = item.get('action')
        if action in ('backup', 'restore'):
            self._storage_result_slot_action = action
        else:
            self._storage_result_slot_action = ''
        self._progress_value = 0
        self._progress_message = self._t('Running action')
        self.setbusy()
        self.setTitle(self._storage_action_title(action))
        self.setLeftButton('')
        self.dismissButton(right=True)
        self._draw_running()
        self.startBGTask(self._execute_storage_action)

    def _execute_storage_action(self):
        item = self._pending_storage_item or {}
        action = item.get('action')
        try:
            self._set_progress(10, self._t('Running action'))
            lines = self._run_storage_action(action, item)
            self._set_progress(100, self._t('Done.'))
            self._finish_storage_action(self.STATE_RESULT, '\n'.join(lines))
        except (StorageImageError, OSError, IOError) as exc:
            self._finish_storage_action(
                self.STATE_ERROR,
                '%s:\n%s' % (self._t('Action failed'), exc),
            )
        except Exception as exc:
            self._finish_storage_action(self.STATE_ERROR, str(exc))

    def _run_storage_action(self, action, item):
        if action == 'preview':
            entries = self._storage.preview_entries(limit=SAFE_PREVIEW_ROWS)
            return [self._t('Preview image'), ''] + entries
        if action == 'mount':
            path = self._storage.mount_local(read_only=False)
            return [self._t('Mounted'), path]
        if action == 'unmount':
            self._storage.unmount_local(ignore_missing=True)
            return [self._t('Not mounted'), DEFAULT_MOUNT_DIR]
        if action == 'sync':
            copied = self._storage.sync_staging_to_image()
            return [
                self._t('Sync folder'),
                '%d files' % copied,
                DEFAULT_STAGING_DIR,
                DEFAULT_IMAGE_PATH,
            ]
        if action == 'format':
            path = self._storage.format_image()
            return [self._t('Format image'), path, _format_bytes(self._storage.image_size())]
        if action == 'backup':
            path = self._storage.backup_slot(item.get('slot'))
            return [self._t('Backup slot'), path]
        if action == 'restore':
            path = self._storage.restore_slot(item.get('slot'))
            return [self._t('Restore slot'), path]
        raise StorageImageError('unknown storage action')

    def _finish_storage_action(self, target_state, message):
        def _finish():
            self.setidle()
            if target_state == self.STATE_RESULT:
                self._show_storage_result(message)
            else:
                self._show_error(message)
        self._run_on_ui(_finish)

    def _show_storage_result(self, message):
        self._state = self.STATE_STORAGE_RESULT
        self._selected_path = ''
        self._selected_actions = []
        self._selected_attackmode = ('HID',)
        self._clear_content()
        self.setTitle(self._storage_result_title())
        self.setLeftButton(self._t('Back'))
        self.setRightButton(self._t('Storage'))
        self._draw_lines(str(message).splitlines(), y=48, line_h=16)

    def _return_to_current_storage_menu(self):
        if self._storage_slot_action in ('backup', 'restore'):
            self._show_storage_slots(self._storage_slot_action)
        else:
            self._show_storage_menu()

    def _return_from_storage_confirm(self):
        item = self._pending_storage_item or {}
        action = item.get('action')
        if action in ('backup', 'restore'):
            self._show_storage_slots(action)
        else:
            self._show_storage_menu()

    def _return_from_storage_result(self):
        if self._storage_result_slot_action in ('backup', 'restore'):
            self._show_storage_slots(self._storage_result_slot_action)
        else:
            self._show_storage_menu()

    def _storage_action_title(self, action):
        if action == 'backup':
            return self._t('Backup slot')
        if action == 'restore':
            return self._t('Restore slot')
        return self._t('Storage action')

    def _storage_result_title(self):
        if self._storage_result_slot_action == 'backup':
            return self._t('Backup slots')
        if self._storage_result_slot_action == 'restore':
            return self._t('Restore slots')
        return self._t('Loot Storage')

    def _browser_entries(self):
        entries = list_payload_entries(self._current_dir)
        if self._current_dir == _safe_browser_dir(PAYLOAD_DIR):
            entries.insert(0, {
                'type': 'storage',
                'name': 'Loot Storage',
                'path': DEFAULT_IMAGE_PATH,
                'relative': 'storage',
                'size': 0,
                'mtime': 0,
            })
        elif self._current_dir != _safe_browser_dir(PAYLOAD_DIR):
            entries.insert(0, {
                'type': 'up',
                'name': '..',
                'path': os.path.dirname(self._current_dir),
                'relative': '..',
                'size': 0,
                'mtime': 0,
            })
        return entries

    def _entry_label(self, item):
        if item['type'] == 'storage':
            return '[STOR] %s' % self._t('Loot Storage')
        if item['type'] == 'dir':
            return short_label('[DIR] %s' % item['name'])
        if item['type'] == 'up':
            return '[..] Up'
        return short_label(item['name'])

    def _open_selected_entry(self):
        entry = self._selected_entry()
        if entry is None:
            self._show_payloads()
        elif entry['type'] == 'dir':
            self._current_dir = entry['path']
            self._show_payloads()
        elif entry['type'] == 'up':
            self._current_dir = entry['path']
            self._show_payloads()
        elif entry['type'] == 'storage':
            self._show_storage_menu()
        elif entry['type'] == 'file':
            self._show_confirm()

    def _go_parent_dir(self):
        root = _safe_browser_dir(PAYLOAD_DIR)
        current = _safe_browser_dir(self._current_dir)
        if current == root:
            return False
        self._current_dir = os.path.dirname(current)
        self._show_payloads()
        return True

    def _show_confirm(self):
        payload = self._selected_payload()
        if payload is None:
            self._show_payloads()
            return

        try:
            text = self._read_payload(payload['path'])
            actions = parse_ducky_script(text)
            validate_actions(actions)
        except DuckyScriptError as exc:
            self._show_error('%s:\n%s' % (self._t('Parse failed'), exc))
            return
        except Exception as exc:
            self._show_error('%s:\n%s' % (self._t('Read failed'), exc))
            return

        attackmode = tuple(getattr(actions, 'attackmode', ('HID',)))
        if not actions and 'STORAGE' not in attackmode:
            self._show_error(self._t('Payload is empty.'))
            return

        self._state = self.STATE_CONFIRM
        self._selected_path = payload['path']
        self._selected_actions = actions
        self._selected_attackmode = attackmode
        summary = summarize_actions(actions)
        self._clear_content()
        self.setTitle(self._t('Confirm Payload'))
        self.setLeftButton(self._t('Cancel'))
        self.setRightButton(self._t('Run'))

        delay_s = summary['delay_ms'] / 1000.0
        self._draw_lines([
            short_label(payload['name'], 28),
            '',
            '%s: %d' % (self._t('Commands'), summary['commands']),
            '%s: %s' % (self._t('Mode'), _attackmode_label(attackmode)),
            '%s: %d' % (self._t('Text chars'), summary['text_chars']),
            '%s: %.1fs' % (self._t('Delay'), delay_s),
            '',
            self._t('USB SSH pauses while running.'),
        ], y=48, line_h=17)

    def _start_payload(self):
        if (not self._selected_path or
                (not self._selected_actions and
                 not self._selected_uses_storage())):
            self._show_confirm()
            return

        self._state = self.STATE_RUNNING
        self._cancel_requested = False
        self._progress_value = 0
        self._progress_message = self._t('Preparing HID')
        self.setbusy()
        self.setTitle(self._t('USB Ducky'))
        self.setLeftButton(self._t('Stop'))
        self.dismissButton(right=True)
        self._draw_running()
        self.startBGTask(self._execute_payload)

    def _execute_payload(self):
        attackmode = tuple(self._selected_attackmode or ('HID',))
        enable_storage = 'STORAGE' in attackmode
        enable_hid = 'HID' in attackmode or not enable_storage
        storage_image = None
        gadget = None
        try:
            if enable_storage:
                self._set_progress(3, self._t('Storage'))
                storage_image = self._storage.prepare_for_host()

            gadget = HidGadget(
                enable_hid=enable_hid,
                storage_image=storage_image,
                storage_read_only=False,
            )
            self._gadget = gadget
            self._set_progress(5, self._t('Preparing HID'))
            hid_path = gadget.start()

            if enable_hid and self._selected_actions:
                self._set_progress(15, self._t('Typing payload'))
                writer = HidKeyboardWriter(dev_path=hid_path)

                def _progress(done, total, message):
                    value = 15 + int((done * 70) / max(1, total))
                    self._set_progress(value, message)

                writer.execute(
                    self._selected_actions,
                    cancel_check=lambda: self._cancel_requested,
                    progress_callback=_progress,
                )

            if enable_storage:
                self._set_progress(
                    100,
                    '%s %s' % (
                        self._t('Storage active.'),
                        self._t('Eject host, then Stop.'),
                    ),
                )
                while not self._cancel_requested:
                    gadget.sleeper(0.2)

            self._set_progress(90, self._t('Restoring USB'))
            gadget.stop(resume_rescue=True)
            lines = [self._t('Done.'), self._t('USB SSH is restarting.')]
            if enable_storage:
                lines.append(self._t('Mount local to preview loot.'))
            self._finish_running(self.STATE_RESULT, '\n'.join(lines))
        except DuckyCancelled:
            self._set_progress(90, self._t('Restoring USB'))
            self._stop_gadget_best_effort(gadget)
            self._finish_running(
                self.STATE_RESULT,
                '%s\n%s' % (self._t('Cancelled.'),
                            self._t('USB SSH is restarting.')),
            )
        except (HidGadgetError, StorageImageError, OSError, IOError) as exc:
            self._stop_gadget_best_effort(gadget)
            self._finish_running(
                self.STATE_ERROR,
                '%s:\n%s' % (self._t('HID failed'), exc),
            )
        except Exception as exc:
            self._stop_gadget_best_effort(gadget)
            self._finish_running(self.STATE_ERROR, str(exc))

    def _request_cancel(self):
        if self._cancel_requested:
            return
        self._cancel_requested = True
        self._set_progress(self._progress_value, self._t('Canceling'))

    def _finish_running(self, target_state, message):
        def _finish():
            self.setidle()
            self._gadget = None
            if target_state == self.STATE_RESULT:
                self._show_result(message)
            else:
                self._show_error(message)
        self._run_on_ui(_finish)

    def _stop_gadget_best_effort(self, gadget):
        try:
            if gadget is not None:
                gadget.stop(resume_rescue=True)
        except Exception:
            pass

    def _show_result(self, message):
        self._state = self.STATE_RESULT
        self._clear_content()
        self.setTitle(self._t('USB Ducky'))
        self.setLeftButton(self._t('Payloads'))
        self.setRightButton(self._t('Again'))
        self._draw_lines(str(message).splitlines(), y=62, line_h=18)

    def _show_error(self, message):
        self._state = self.STATE_ERROR
        self._clear_content()
        self.setTitle(self._t('USB Ducky'))
        self.setLeftButton(self._t('Payloads'))
        self.setRightButton(self._t('Refresh'))
        self._draw_lines(str(message).splitlines(), y=46, line_h=16)

    def _draw_running(self):
        canvas = self.getCanvas()
        if canvas is None:
            return
        canvas.delete(CONTENT_TAG)
        canvas.create_rectangle(0, 40, SCREEN_W, 200, fill=BG_COLOR,
                                outline='', tags=CONTENT_TAG)
        canvas.create_text(120, 92, text=self._progress_message,
                           fill=NORMAL_TEXT_COLOR,
                           font=resources.get_font(12),
                           anchor='center', width=210, tags=CONTENT_TAG)
        x0, y0, w, h = 20, 144, 200, 18
        canvas.create_rectangle(x0, y0, x0 + w, y0 + h, fill='#E5E5E5',
                                outline='', tags=CONTENT_TAG)
        fill_w = int(w * max(0, min(100, self._progress_value)) / 100)
        if fill_w:
            canvas.create_rectangle(x0, y0, x0 + fill_w, y0 + h,
                                    fill=COLOR_ACCENT, outline='',
                                    tags=CONTENT_TAG)

    def _set_progress(self, value, message):
        self._progress_value = int(value)
        self._progress_message = str(message or '')
        self._run_on_ui(self._draw_running)

    def _selected_payload(self):
        entry = self._selected_entry()
        if entry is None or entry.get('type') != 'file':
            return None
        return entry

    def _selected_entry(self):
        if not self._entries or self._listview is None:
            return None
        idx = self._listview.selection()
        if idx < 0 or idx >= len(self._entries):
            return None
        return self._entries[idx]

    def _selected_storage_item(self):
        if not self._storage_items or self._listview is None:
            return None
        idx = self._listview.selection()
        if idx < 0 or idx >= len(self._storage_items):
            return None
        return self._storage_items[idx]

    def _selected_uses_storage(self):
        return 'STORAGE' in tuple(self._selected_attackmode or ())

    def _read_payload(self, path):
        with open(path, 'r', encoding='utf-8', errors='replace') as handle:
            return handle.read()

    def _clear_content(self):
        if self._listview is not None:
            try:
                self._listview.hide()
            except Exception:
                pass
            self._listview = None
        canvas = self.getCanvas()
        if canvas is not None:
            canvas.delete(CONTENT_TAG)

    def _draw_lines(self, lines, y=50, line_h=18):
        canvas = self.getCanvas()
        if canvas is None:
            return
        canvas.create_rectangle(0, 40, SCREEN_W, 200, fill=BG_COLOR,
                                outline='', tags=CONTENT_TAG)
        for line in lines:
            canvas.create_text(
                12, y,
                text=str(line),
                fill=NORMAL_TEXT_COLOR,
                font=resources.get_font(11),
                anchor='nw',
                tags=CONTENT_TAG,
            )
            y += line_h

    def _update_title(self):
        if self._listview is None:
            self.setTitle(self._t('USB Ducky'))
            return
        total = self._listview.getPageCount()
        page = self._listview.getPagePosition() + 1
        if total > 1:
            self.setTitle('%s %d/%d' % (self._folder_title(), page, total))
        else:
            self.setTitle(self._folder_title())

    def _update_storage_title(self):
        if self._listview is None:
            self.setTitle(self._storage_menu_title())
            return
        total = self._listview.getPageCount()
        page = self._listview.getPagePosition() + 1
        if total > 1:
            self.setTitle('%s %d/%d' % (self._storage_menu_title(), page, total))
        else:
            self.setTitle(self._storage_menu_title())

    def _storage_menu_title(self):
        if self._state == self.STATE_STORAGE_SLOTS:
            if self._storage_slot_action == 'backup':
                return self._t('Backup slots')
            if self._storage_slot_action == 'restore':
                return self._t('Restore slots')
        return self._t('Loot Storage')

    def _folder_title(self):
        current = _safe_browser_dir(self._current_dir)
        root = _safe_browser_dir(PAYLOAD_DIR)
        if current == root:
            return self._t('USB Ducky')
        rel = _relative_payload_path(current, root)
        return short_label(rel, 18)

    def _run_on_ui(self, func):
        root = actstack._root
        if root is not None and threading.current_thread() is not threading.main_thread():
            root.after(0, func)
        else:
            func()

    def _t(self, text):
        try:
            if resources.getLanguage() == 1:
                return TEXT_ZH.get(text, text)
        except Exception:
            pass
        return text


def _format_bytes(value):
    value = int(value or 0)
    if value < 1024:
        return '%dB' % value
    amount = float(value)
    for unit in ('KiB', 'MiB', 'GiB'):
        amount /= 1024.0
        if amount < 1024.0 or unit == 'GiB':
            return '%.1f%s' % (amount, unit)


def _attackmode_label(attackmode):
    modes = tuple(attackmode or ('HID',))
    if 'HID' in modes and 'STORAGE' in modes:
        return 'HID+Storage RW'
    if 'STORAGE' in modes:
        return 'Storage RW'
    if 'OFF' in modes:
        return 'Off'
    return 'HID'


def _slot_summary(slots):
    used = 0
    for slot in (1, 2, 3):
        if slots.get(slot, {}).get('exists'):
            used += 1
    return '%d/3 used' % used
