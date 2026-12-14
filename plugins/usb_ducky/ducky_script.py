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

"""Small DuckyScript parser for the USB Ducky plugin.

This intentionally implements a conservative first slice of DuckyScript:
comments, delays, default delay, plain strings, STRINGLN, single keys and
modifier combos.  It validates payloads before the USB gadget is switched
into HID mode so syntax errors do not drop the rescue USB network.
"""

import re


MAX_DELAY_MS = 600000
MAX_REPEAT = 1000


class DuckyScriptError(ValueError):
    """Raised when a payload line cannot be parsed safely."""

    def __init__(self, line_no, message, line=''):
        self.line_no = line_no
        self.line = line
        detail = 'line %d: %s' % (line_no, message)
        if line:
            detail = '%s: %s' % (detail, line)
        super(DuckyScriptError, self).__init__(detail)


class DuckyScriptProgram(list):
    """Parsed payload actions plus DuckyScript runtime metadata."""

    def __init__(self, actions=None, attackmode=None):
        super(DuckyScriptProgram, self).__init__(actions or [])
        self.attackmode = tuple(attackmode or ('HID',))


class DuckyAction(object):
    """Parsed DuckyScript action."""

    __slots__ = ('kind', 'value', 'modifiers', 'line_no', 'raw')

    def __init__(self, kind, value=None, modifiers=None, line_no=0, raw=''):
        self.kind = kind
        self.value = value
        self.modifiers = tuple(modifiers or ())
        self.line_no = int(line_no or 0)
        self.raw = raw

    def __repr__(self):
        return (
            'DuckyAction(kind=%r, value=%r, modifiers=%r, line_no=%r)' %
            (self.kind, self.value, self.modifiers, self.line_no)
        )


MODIFIER_ALIASES = {
    'CTRL': 'CTRL',
    'CONTROL': 'CTRL',
    'SHIFT': 'SHIFT',
    'ALT': 'ALT',
    'OPTION': 'ALT',
    'GUI': 'GUI',
    'WINDOWS': 'GUI',
    'WIN': 'GUI',
    'COMMAND': 'GUI',
    'CMD': 'GUI',
    'META': 'GUI',
}


KEY_ALIASES = {
    'A': 'A', 'B': 'B', 'C': 'C', 'D': 'D', 'E': 'E', 'F': 'F',
    'G': 'G', 'H': 'H', 'I': 'I', 'J': 'J', 'K': 'K', 'L': 'L',
    'M': 'M', 'N': 'N', 'O': 'O', 'P': 'P', 'Q': 'Q', 'R': 'R',
    'S': 'S', 'T': 'T', 'U': 'U', 'V': 'V', 'W': 'W', 'X': 'X',
    'Y': 'Y', 'Z': 'Z',
    '0': '0', '1': '1', '2': '2', '3': '3', '4': '4',
    '5': '5', '6': '6', '7': '7', '8': '8', '9': '9',
    'ENTER': 'ENTER',
    'RETURN': 'ENTER',
    'ESC': 'ESCAPE',
    'ESCAPE': 'ESCAPE',
    'BACKSPACE': 'BACKSPACE',
    'BKSP': 'BACKSPACE',
    'TAB': 'TAB',
    'SPACE': 'SPACE',
    'DELETE': 'DELETE',
    'DEL': 'DELETE',
    'INSERT': 'INSERT',
    'INS': 'INSERT',
    'HOME': 'HOME',
    'END': 'END',
    'PAGEUP': 'PAGEUP',
    'PAGE_UP': 'PAGEUP',
    'PAGEDOWN': 'PAGEDOWN',
    'PAGE_DOWN': 'PAGEDOWN',
    'UP': 'UP',
    'UP_ARROW': 'UP',
    'UPARROW': 'UP',
    'DOWN': 'DOWN',
    'DOWN_ARROW': 'DOWN',
    'DOWNARROW': 'DOWN',
    'LEFT': 'LEFT',
    'LEFT_ARROW': 'LEFT',
    'LEFTARROW': 'LEFT',
    'RIGHT': 'RIGHT',
    'RIGHT_ARROW': 'RIGHT',
    'RIGHTARROW': 'RIGHT',
    'APP': 'APP',
    'MENU': 'APP',
    'CAPSLOCK': 'CAPSLOCK',
    'CAPS_LOCK': 'CAPSLOCK',
    'PRINTSCREEN': 'PRINTSCREEN',
    'PRINT_SCREEN': 'PRINTSCREEN',
    'SCROLLLOCK': 'SCROLLLOCK',
    'SCROLL_LOCK': 'SCROLLLOCK',
    'PAUSE': 'PAUSE',
    'BREAK': 'PAUSE',
}

for _idx in range(1, 13):
    KEY_ALIASES['F%d' % _idx] = 'F%d' % _idx


def canonical_modifier(token):
    """Return canonical modifier name or None."""
    return MODIFIER_ALIASES.get(_normalize_token(token))


def canonical_key(token):
    """Return canonical key name or None."""
    return KEY_ALIASES.get(_normalize_token(token))


def parse_ducky_script(text):
    """Parse a DuckyScript payload into DuckyAction objects.

    Args:
        text: payload text.

    Returns:
        list[DuckyAction]

    Raises:
        DuckyScriptError: payload contains an unsupported or invalid line.
    """
    actions = []
    previous_command = []
    default_delay = 0
    attackmode = ('HID',)
    in_rem_block = False

    for line_no, raw in enumerate(str(text or '').splitlines(), 1):
        line = raw.strip()
        if not line:
            continue

        command, arg = _split_command(line)
        command_norm = _normalize_command(command)

        if in_rem_block:
            if command_norm == 'END_REM':
                in_rem_block = False
            continue

        if command_norm in ('REM', '//'):
            continue

        if command_norm == 'REM_BLOCK':
            in_rem_block = True
            continue

        if command_norm in ('DEFAULT_DELAY', 'DEFAULTDELAY'):
            default_delay = _parse_delay(arg, line_no, line)
            previous_command = []
            continue

        if command_norm == 'ATTACKMODE':
            attackmode = _parse_attackmode(arg, line_no, line)
            previous_command = []
            continue

        if command_norm == 'DELAY':
            action = DuckyAction('delay', _parse_delay(arg, line_no, line),
                                 line_no=line_no, raw=line)
            actions.append(action)
            previous_command = [action]
            continue

        if command_norm == 'REPEAT':
            count = _parse_repeat(arg, line_no, line)
            if not previous_command:
                raise DuckyScriptError(line_no, 'REPEAT has no previous command', line)
            for _ in range(count):
                actions.extend(previous_command)
            continue

        if command_norm == 'STRING':
            command_actions = [
                DuckyAction('text', arg, line_no=line_no, raw=line)
            ]
        elif command_norm == 'STRINGLN':
            command_actions = [
                DuckyAction('text', arg, line_no=line_no, raw=line),
                DuckyAction('key', 'ENTER', line_no=line_no, raw=line),
            ]
        else:
            modifiers, key_name = parse_key_combo(line, line_no=line_no)
            command_actions = [
                DuckyAction('key', key_name, modifiers=modifiers,
                            line_no=line_no, raw=line)
            ]

        actions.extend(command_actions)
        previous_command = list(command_actions)
        if default_delay > 0:
            actions.append(DuckyAction('delay', default_delay,
                                       line_no=line_no, raw='DEFAULT_DELAY'))

    if in_rem_block:
        raise DuckyScriptError(line_no, 'REM_BLOCK has no END_REM', line)

    return DuckyScriptProgram(actions, attackmode=attackmode)


def parse_key_combo(text, line_no=0):
    """Parse a single-key or modifier-combo command."""
    tokens = _combo_tokens(text)
    if not tokens:
        raise DuckyScriptError(line_no, 'empty key command', text)

    modifiers = []
    keys = []
    for token in tokens:
        modifier = canonical_modifier(token)
        if modifier is not None:
            if modifier not in modifiers:
                modifiers.append(modifier)
            continue

        key_name = canonical_key(token)
        if key_name is None:
            raise DuckyScriptError(line_no, 'unsupported key %r' % token, text)
        keys.append(key_name)

    if not keys:
        raise DuckyScriptError(line_no, 'modifier without key', text)
    if len(keys) > 6:
        raise DuckyScriptError(line_no, 'too many simultaneous keys', text)
    return tuple(modifiers), tuple(keys)


def _split_command(line):
    parts = line.split(None, 1)
    if len(parts) == 1:
        return parts[0], ''
    return parts[0], parts[1]


def _normalize_command(command):
    token = _normalize_token(command)
    if token == 'DEFAULTDELAY':
        return 'DEFAULTDELAY'
    return token


def _normalize_token(token):
    return str(token or '').strip().upper().replace('-', '_')


def _combo_tokens(text):
    normalized = str(text or '').replace('+', ' ').replace('-', ' ')
    return [part for part in re.split(r'\s+', normalized.strip()) if part]


def _parse_delay(value, line_no, line):
    value = str(value or '').strip()
    if not value:
        raise DuckyScriptError(line_no, 'missing delay value', line)
    try:
        delay = int(value, 10)
    except ValueError:
        raise DuckyScriptError(line_no, 'delay must be an integer', line)
    if delay < 0 or delay > MAX_DELAY_MS:
        raise DuckyScriptError(
            line_no,
            'delay must be between 0 and %d ms' % MAX_DELAY_MS,
            line,
        )
    return delay


def _parse_repeat(value, line_no, line):
    value = str(value or '').strip()
    if not value:
        raise DuckyScriptError(line_no, 'missing repeat value', line)
    try:
        count = int(value, 10)
    except ValueError:
        raise DuckyScriptError(line_no, 'repeat must be an integer', line)
    if count < 1 or count > MAX_REPEAT:
        raise DuckyScriptError(
            line_no,
            'repeat must be between 1 and %d' % MAX_REPEAT,
            line,
        )
    return count


def _parse_attackmode(value, line_no, line):
    tokens = [_normalize_token(token) for token in str(value or '').split()]
    if not tokens:
        raise DuckyScriptError(line_no, 'missing ATTACKMODE value', line)

    modes = []
    for token in tokens:
        if token in ('HID', 'STORAGE', 'OFF'):
            if token not in modes:
                modes.append(token)
            continue
        # DS3.0 allows USB descriptor options after the mode.  The iCopy-X
        # interpreter keeps fixed descriptors for predictable recovery.
        if (
            token.startswith('VID_') or token.startswith('PID_') or
            token.startswith('MAN_') or token.startswith('PROD_') or
            token.startswith('SERIAL_')
        ):
            continue
        raise DuckyScriptError(
            line_no,
            'unsupported ATTACKMODE option %r' % token,
            line,
        )

    if 'OFF' in modes and len(modes) > 1:
        raise DuckyScriptError(line_no, 'ATTACKMODE OFF cannot be combined', line)
    if not modes:
        raise DuckyScriptError(line_no, 'ATTACKMODE has no supported mode', line)
    return tuple(modes)


def summarize_actions(actions):
    """Return a compact payload summary for the 240x240 UI."""
    key_count = 0
    text_chars = 0
    delay_ms = 0
    for action in actions:
        if action.kind == 'key':
            key_count += 1
        elif action.kind == 'text':
            text_chars += len(action.value or '')
        elif action.kind == 'delay':
            delay_ms += int(action.value or 0)
    return {
        'commands': len(actions),
        'keys': key_count,
        'text_chars': text_chars,
        'delay_ms': delay_ms,
    }
