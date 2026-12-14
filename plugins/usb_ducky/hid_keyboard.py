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

"""USB HID keyboard report writer for the USB Ducky plugin."""

import time

try:
    from .ducky_script import DuckyScriptError
except ImportError:  # pragma: no cover - on-device plugin loader path
    from ducky_script import DuckyScriptError


MODIFIER_BITS = {
    'CTRL': 0x01,
    'SHIFT': 0x02,
    'ALT': 0x04,
    'GUI': 0x08,
}


KEYCODES = {
    'A': 0x04, 'B': 0x05, 'C': 0x06, 'D': 0x07, 'E': 0x08,
    'F': 0x09, 'G': 0x0A, 'H': 0x0B, 'I': 0x0C, 'J': 0x0D,
    'K': 0x0E, 'L': 0x0F, 'M': 0x10, 'N': 0x11, 'O': 0x12,
    'P': 0x13, 'Q': 0x14, 'R': 0x15, 'S': 0x16, 'T': 0x17,
    'U': 0x18, 'V': 0x19, 'W': 0x1A, 'X': 0x1B, 'Y': 0x1C,
    'Z': 0x1D,
    '1': 0x1E, '2': 0x1F, '3': 0x20, '4': 0x21, '5': 0x22,
    '6': 0x23, '7': 0x24, '8': 0x25, '9': 0x26, '0': 0x27,
    'ENTER': 0x28,
    'ESCAPE': 0x29,
    'BACKSPACE': 0x2A,
    'TAB': 0x2B,
    'SPACE': 0x2C,
    'MINUS': 0x2D,
    'EQUAL': 0x2E,
    'LEFTBRACE': 0x2F,
    'RIGHTBRACE': 0x30,
    'BACKSLASH': 0x31,
    'SEMICOLON': 0x33,
    'APOSTROPHE': 0x34,
    'GRAVE': 0x35,
    'COMMA': 0x36,
    'DOT': 0x37,
    'SLASH': 0x38,
    'CAPSLOCK': 0x39,
    'F1': 0x3A, 'F2': 0x3B, 'F3': 0x3C, 'F4': 0x3D,
    'F5': 0x3E, 'F6': 0x3F, 'F7': 0x40, 'F8': 0x41,
    'F9': 0x42, 'F10': 0x43, 'F11': 0x44, 'F12': 0x45,
    'PRINTSCREEN': 0x46,
    'SCROLLLOCK': 0x47,
    'PAUSE': 0x48,
    'INSERT': 0x49,
    'HOME': 0x4A,
    'PAGEUP': 0x4B,
    'DELETE': 0x4C,
    'END': 0x4D,
    'PAGEDOWN': 0x4E,
    'RIGHT': 0x4F,
    'LEFT': 0x50,
    'DOWN': 0x51,
    'UP': 0x52,
    'APP': 0x65,
}


CHAR_MAP = {
    ' ': (0, 'SPACE'),
    '\n': (0, 'ENTER'),
    '\r': (0, 'ENTER'),
    '\t': (0, 'TAB'),
    '-': (0, 'MINUS'),
    '_': (MODIFIER_BITS['SHIFT'], 'MINUS'),
    '=': (0, 'EQUAL'),
    '+': (MODIFIER_BITS['SHIFT'], 'EQUAL'),
    '[': (0, 'LEFTBRACE'),
    '{': (MODIFIER_BITS['SHIFT'], 'LEFTBRACE'),
    ']': (0, 'RIGHTBRACE'),
    '}': (MODIFIER_BITS['SHIFT'], 'RIGHTBRACE'),
    '\\': (0, 'BACKSLASH'),
    '|': (MODIFIER_BITS['SHIFT'], 'BACKSLASH'),
    ';': (0, 'SEMICOLON'),
    ':': (MODIFIER_BITS['SHIFT'], 'SEMICOLON'),
    "'": (0, 'APOSTROPHE'),
    '"': (MODIFIER_BITS['SHIFT'], 'APOSTROPHE'),
    '`': (0, 'GRAVE'),
    '~': (MODIFIER_BITS['SHIFT'], 'GRAVE'),
    ',': (0, 'COMMA'),
    '<': (MODIFIER_BITS['SHIFT'], 'COMMA'),
    '.': (0, 'DOT'),
    '>': (MODIFIER_BITS['SHIFT'], 'DOT'),
    '/': (0, 'SLASH'),
    '?': (MODIFIER_BITS['SHIFT'], 'SLASH'),
    '!': (MODIFIER_BITS['SHIFT'], '1'),
    '@': (MODIFIER_BITS['SHIFT'], '2'),
    '#': (MODIFIER_BITS['SHIFT'], '3'),
    '$': (MODIFIER_BITS['SHIFT'], '4'),
    '%': (MODIFIER_BITS['SHIFT'], '5'),
    '^': (MODIFIER_BITS['SHIFT'], '6'),
    '&': (MODIFIER_BITS['SHIFT'], '7'),
    '*': (MODIFIER_BITS['SHIFT'], '8'),
    '(': (MODIFIER_BITS['SHIFT'], '9'),
    ')': (MODIFIER_BITS['SHIFT'], '0'),
}

for _letter in 'abcdefghijklmnopqrstuvwxyz':
    CHAR_MAP[_letter] = (0, _letter.upper())
    CHAR_MAP[_letter.upper()] = (MODIFIER_BITS['SHIFT'], _letter.upper())

for _digit in '0123456789':
    CHAR_MAP[_digit] = (0, _digit)


class DuckyCancelled(RuntimeError):
    """Raised when the user cancels an active payload."""


def modifier_bits(modifiers):
    bits = 0
    for modifier in modifiers or ():
        bits |= MODIFIER_BITS.get(modifier, 0)
    return bits


def keycodes_for_key_names(key_names):
    if isinstance(key_names, str):
        key_names = (key_names,)
    result = []
    for name in key_names:
        code = KEYCODES.get(name)
        if code is None:
            raise ValueError('unsupported HID key %r' % (name,))
        result.append(code)
    return result


def char_to_keypress(ch):
    """Return (modifier_bits, keycode) for one US keyboard character."""
    if ch not in CHAR_MAP:
        raise ValueError('unsupported character %r' % (ch,))
    modifiers, key_name = CHAR_MAP[ch]
    return modifiers, KEYCODES[key_name]


def make_report(modifiers=0, keycodes=None):
    """Create an 8-byte USB HID boot-keyboard report."""
    keycodes = list(keycodes or [])
    if len(keycodes) > 6:
        raise ValueError('HID keyboard report can carry at most 6 keys')
    return bytes([modifiers & 0xFF, 0] + keycodes + [0] * (6 - len(keycodes)))


def validate_actions(actions):
    """Validate that parsed actions can be emitted as HID reports."""
    for action in actions:
        if action.kind == 'key':
            try:
                keycodes_for_key_names(action.value)
            except ValueError as exc:
                raise DuckyScriptError(action.line_no, str(exc), action.raw)
        elif action.kind == 'text':
            for ch in action.value or '':
                try:
                    char_to_keypress(ch)
                except ValueError as exc:
                    raise DuckyScriptError(action.line_no, str(exc), action.raw)
    return True


class HidKeyboardWriter(object):
    """Write parsed DuckyScript actions to a HID gadget device."""

    RELEASE_REPORT = make_report()

    def __init__(self, dev_path='/dev/hidg0', writer=None, sleeper=None,
                 press_ms=20, inter_key_ms=20):
        self.dev_path = dev_path
        self.writer = writer
        self.sleeper = sleeper or time.sleep
        self.press_ms = int(press_ms)
        self.inter_key_ms = int(inter_key_ms)

    def execute(self, actions, cancel_check=None, progress_callback=None):
        """Execute actions.

        Args:
            actions: parsed DuckyAction list.
            cancel_check: optional callable returning True to cancel.
            progress_callback: optional callable(done, total, message).
        """
        validate_actions(actions)
        owned = None
        if self.writer is None:
            owned = open(self.dev_path, 'wb', buffering=0)
            writer = owned
        else:
            writer = self.writer

        try:
            total = max(1, len(actions))
            for idx, action in enumerate(actions):
                self._check_cancel(cancel_check, writer)
                self._execute_action(action, writer, cancel_check)
                if progress_callback is not None:
                    progress_callback(idx + 1, total, _progress_message(action))
            self._release(writer)
        finally:
            try:
                self._release(writer)
            except Exception:
                pass
            if owned is not None:
                owned.close()

    def _execute_action(self, action, writer, cancel_check):
        if action.kind == 'delay':
            self._sleep_ms(int(action.value or 0), cancel_check, writer)
        elif action.kind == 'key':
            self.tap_key(action.value, action.modifiers, writer, cancel_check)
        elif action.kind == 'text':
            self.type_text(action.value or '', writer, cancel_check)

    def tap_key(self, key_names, modifiers, writer, cancel_check=None):
        keycodes = keycodes_for_key_names(key_names)
        report = make_report(modifier_bits(modifiers), keycodes)
        self._write(writer, report)
        self._sleep_ms(self.press_ms, cancel_check, writer)
        self._release(writer)
        self._sleep_ms(self.inter_key_ms, cancel_check, writer)

    def type_text(self, text, writer, cancel_check=None):
        for ch in text:
            self._check_cancel(cancel_check, writer)
            modifiers, keycode = char_to_keypress(ch)
            self._write(writer, make_report(modifiers, [keycode]))
            self._sleep_ms(self.press_ms, cancel_check, writer)
            self._release(writer)
            self._sleep_ms(self.inter_key_ms, cancel_check, writer)

    def _write(self, writer, report):
        writer.write(report)
        flush = getattr(writer, 'flush', None)
        if callable(flush):
            flush()

    def _release(self, writer):
        self._write(writer, self.RELEASE_REPORT)

    def _sleep_ms(self, ms, cancel_check=None, writer=None):
        remaining = max(0, int(ms))
        while remaining > 0:
            self._check_cancel(cancel_check, writer)
            chunk = min(remaining, 100)
            self.sleeper(chunk / 1000.0)
            remaining -= chunk

    def _check_cancel(self, cancel_check, writer=None):
        if callable(cancel_check) and cancel_check():
            if writer is not None:
                try:
                    self._release(writer)
                except Exception:
                    pass
            raise DuckyCancelled('payload cancelled')


def _progress_message(action):
    if action.kind == 'delay':
        return 'Delay %sms' % action.value
    if action.kind == 'text':
        return 'Typing text'
    if action.kind == 'key':
        keys = action.value
        if isinstance(keys, (list, tuple)):
            keys = '+'.join(keys)
        return 'Key %s' % keys
    return 'Running'
