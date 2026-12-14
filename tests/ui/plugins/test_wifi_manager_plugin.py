"""Tests for the WiFi Manager plugin profile selection."""

from pathlib import Path

from plugins.wifi_manager.plugin import WiFiManagerPlugin


class FakeHost(object):
    def __init__(self):
        self.vars = {}
        self.progress = []
        self.updated = 0

    def set_var(self, key, value):
        self.vars[key] = value

    def get_var(self, key, default=None):
        return self.vars.get(key, default)

    def set_progress(self, value, message):
        self.progress.append((value, message))

    def update_screen(self):
        self.updated += 1


class FakeWiFi(WiFiManagerPlugin):
    def __init__(self, tmp_path, commands=None, files=None, interfaces=None):
        super(FakeWiFi, self).__init__(host=FakeHost())
        root = Path(tmp_path)
        wifi_dir = root / 'wifi'
        self.CONFIG_PATHS = (str(root / 'wifi.conf'), str(wifi_dir / 'wifi.conf'))
        self.PROFILE_PATHS = (str(wifi_dir / 'profiles.conf'),)
        self.LAST_PROFILE_PATH = str(wifi_dir / 'last_profile')
        self.RUNTIME_DIR = str(root / 'runtime')
        self.DIAG_DIR = str(root / 'diag')
        self.FALLBACK_DIAG_DIR = str(root / 'fallback_diag')
        self.commands = commands or []
        self.files = files or set()
        self.interfaces = interfaces or ['wlan0']
        self.command_log = []

    def _wireless_interfaces(self):
        return list(self.interfaces)

    def _command_exists(self, name):
        return name in self.files

    def _ensure_dir(self, path, mode=0o755):
        if path == '/var/run/wpa_supplicant':
            return
        return super(FakeWiFi, self)._ensure_dir(path, mode=mode)

    def _run(self, cmd, timeout=10):
        text = self._cmd_to_text(cmd)
        self.command_log.append(text)
        for marker, result in self.commands:
            if marker in text:
                return result
        if text.startswith('ip link set'):
            return 0, '', ''
        if text.startswith('ip addr flush'):
            return 0, '', ''
        if text.startswith('wpa_supplicant'):
            return 0, '', ''
        if text.startswith('wpa_cli'):
            return 1, '', 'no control socket'
        if text.startswith('iwconfig'):
            return 0, 'wlan0     ESSID:"HomeWiFi"  Access Point: 00:11:22:33:44:55\n', ''
        if text.startswith('ip -4 addr show'):
            return 0, '3: wlan0 inet 192.168.1.50/24 scope global wlan0\n', ''
        if text.startswith('udhcpc'):
            return 0, 'lease of 192.168.1.50 obtained\n', ''
        return 0, '', ''


def test_profiles_conf_is_listed_and_selection_moves(tmp_path):
    wifi_dir = tmp_path / 'wifi'
    wifi_dir.mkdir()
    (wifi_dir / 'profiles.conf').write_text(
        '[home]\n'
        'ssid=HomeWiFi\n'
        'psk=HomePassword\n'
        'driver=wext\n'
        '\n'
        '[phone]\n'
        'ssid=iPhone\n'
        'psk=PhonePassword\n',
        encoding='utf-8',
    )

    plugin = FakeWiFi(tmp_path)
    plugin.on_load()

    text = plugin.host.vars['profiles_lines']
    assert '> home (HomeWiFi)' in text
    assert '  phone (iPhone)' in text

    plugin.profile_down()

    text = plugin.host.vars['profiles_lines']
    assert '  home (HomeWiFi)' in text
    assert '> phone (iPhone)' in text
    assert plugin.host.updated >= 1


def test_legacy_wifi_conf_is_compatible_profile(tmp_path):
    (tmp_path / 'wifi.conf').write_text(
        'ssid=LegacyWiFi\n'
        'psk=LegacyPassword\n',
        encoding='utf-8',
    )

    plugin = FakeWiFi(tmp_path)
    plugin.on_load()

    text = plugin.host.vars['profiles_lines']
    assert '> wifi.conf (LegacyWiFi)' in text
    assert plugin._selected_profile()['_name'] == 'wifi.conf'


def test_connect_uses_selected_profile_and_writes_last_profile(tmp_path):
    wifi_dir = tmp_path / 'wifi'
    wifi_dir.mkdir()
    (wifi_dir / 'profiles.conf').write_text(
        '[home]\n'
        'ssid=HomeWiFi\n'
        'psk=HomePassword\n'
        'driver=wext\n'
        '\n'
        '[phone]\n'
        'ssid=iPhone\n'
        'psk=PhonePassword\n'
        'driver=wext\n',
        encoding='utf-8',
    )

    plugin = FakeWiFi(tmp_path, files={'wpa_supplicant', 'udhcpc'})
    plugin.on_load()
    plugin.profile_down()

    result = plugin.do_connect()

    assert result['status'] == 'connected'
    assert 'Profile: phone' in plugin.host.vars['connect_lines']
    assert (wifi_dir / 'last_profile').read_text(encoding='utf-8').strip() == 'phone'

    conf_text = (tmp_path / 'runtime' / 'wpa_wlan0.conf').read_text(encoding='utf-8')
    assert 'ssid="iPhone"' in conf_text
    assert 'psk="PhonePassword"' in conf_text

    diag_files = sorted((tmp_path / 'fallback_diag').glob('wifi_connect_*.txt'))
    assert diag_files
    diag_text = diag_files[-1].read_text(encoding='utf-8')
    assert 'Profile: phone' in diag_text
    assert 'SSID: iPhone' in diag_text
    assert 'PhonePassword' not in diag_text
    assert 'psk=<redacted>' in diag_text


def test_last_profile_restores_selection(tmp_path):
    wifi_dir = tmp_path / 'wifi'
    wifi_dir.mkdir()
    (wifi_dir / 'profiles.conf').write_text(
        '[home]\nssid=HomeWiFi\npsk=HomePassword\n\n'
        '[phone]\nssid=iPhone\npsk=PhonePassword\n',
        encoding='utf-8',
    )
    (wifi_dir / 'last_profile').write_text('phone\n', encoding='utf-8')

    plugin = FakeWiFi(tmp_path)
    plugin.on_load()

    assert plugin._profile_index == 1
    assert '> phone (iPhone)' in plugin.host.vars['profiles_lines']
