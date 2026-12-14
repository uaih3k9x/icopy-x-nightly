"""Tests for the runtime USB ownership manager."""

import os
import stat
import types

import pytest

import usb_manager


def _manager(tmp_path, runner=None, sleeper=None, monotonic=None):
    return usb_manager.USBManager(
        lock_path=str(tmp_path / 'lock'),
        state_path=str(tmp_path / 'state.json'),
        inhibit_path=str(tmp_path / 'inhibit-rescue'),
        log_path=str(tmp_path / 'manager.log'),
        gadget_root=str(tmp_path / 'usb_gadget'),
        udc_root=str(tmp_path / 'udc'),
        dev_root='/dev',
        rescue_script=str(tmp_path / 'missing-rescue.sh'),
        rescue_gadget=str(tmp_path / 'missing-rescue-gadget'),
        runner=runner or (lambda _cmd, _timeout: 0),
        popen=lambda _cmd: None,
        sleeper=sleeper or (lambda _seconds: None),
        monotonic=monotonic,
    )


def test_acquire_writes_state_and_release_clears_it(tmp_path):
    now = [10.0]
    manager = _manager(tmp_path, monotonic=lambda: now[0])

    lease = manager.acquire('pc-mode', owner='test', timeout=0.1)

    state = (tmp_path / 'state.json').read_text()
    assert '"mode": "pc-mode"' in state
    assert '"owner": "test"' in state

    lease.release(restore=False)

    assert not (tmp_path / 'state.json').exists()


def test_second_owner_times_out_while_lock_is_held(tmp_path):
    now = [0.0]

    def monotonic():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    manager = _manager(tmp_path, sleeper=sleep, monotonic=monotonic)
    lease = manager.acquire('pc-mode', owner='first', timeout=0.1)

    with pytest.raises(usb_manager.USBModeBusy):
        manager.acquire('ducky', owner='second', timeout=0.2)

    lease.release(restore=False)


def test_pc_mode_preparation_removes_stale_ttygs0_and_waits(monkeypatch, tmp_path):
    calls = []
    now = [0.0]
    old_acm = (100, 100)
    new_acm = (101, 101)
    real_lstat = os.lstat
    real_stat = os.stat

    def runner(cmd, timeout):
        calls.append((list(cmd), timeout))
        return 0

    def monotonic():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    def fake_lstat(path, *args, **kwargs):
        if path == '/dev/ttyGS0' and now[0] < 0.1:
            return types.SimpleNamespace(st_mode=stat.S_IFREG | 0o644)
        return real_lstat(path, *args, **kwargs)

    def fake_stat(path, *args, **kwargs):
        if path == '/dev/ttyGS0':
            if now[0] < 0.2:
                raise OSError(path)
            return types.SimpleNamespace(
                st_mode=stat.S_IFCHR | 0o660,
                st_rdev=200,
                st_ino=200,
            )
        if path == '/dev/ttyACM0':
            if now[0] < 0.2:
                sig = old_acm
            elif now[0] < 0.5:
                raise OSError(path)
            else:
                sig = new_acm
            return types.SimpleNamespace(
                st_mode=stat.S_IFCHR | 0o660,
                st_rdev=sig[0],
                st_ino=sig[1],
            )
        return real_stat(path, *args, **kwargs)

    unlinked = []
    monkeypatch.setattr(os, 'lstat', fake_lstat)
    monkeypatch.setattr(os, 'stat', fake_stat)
    monkeypatch.setattr(os, 'unlink', lambda path: unlinked.append(path))

    manager = _manager(tmp_path, runner=runner, sleeper=sleep, monotonic=monotonic)
    lease = manager.acquire('pc-mode', owner='test')

    lease.prepare_pc_mode_storage_serial(old_acm_sig=old_acm)

    assert '/dev/ttyGS0' in unlinked
    assert any('g_acm_ms' in call[0] for call in calls)
    assert now[0] >= 1.0

    lease.release(restore=False)


def test_pc_mode_allows_existing_acm_when_it_stays_stable(monkeypatch, tmp_path):
    calls = []
    now = [0.0]
    old_acm = (100, 100)

    def runner(cmd, timeout):
        calls.append((list(cmd), timeout))
        return 0

    def monotonic():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    real_lstat = os.lstat
    real_stat = os.stat

    def fake_lstat(path, *args, **kwargs):
        return real_lstat(path, *args, **kwargs)

    def fake_stat(path, *args, **kwargs):
        if path == '/dev/ttyGS0':
            if now[0] < 0.2:
                raise OSError(path)
            return types.SimpleNamespace(
                st_mode=stat.S_IFCHR | 0o660,
                st_rdev=200,
                st_ino=200,
            )
        if path == '/dev/ttyACM0':
            return types.SimpleNamespace(
                st_mode=stat.S_IFCHR | 0o660,
                st_rdev=old_acm[0],
                st_ino=old_acm[1],
            )
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, 'lstat', fake_lstat)
    monkeypatch.setattr(os, 'stat', fake_stat)

    manager = _manager(tmp_path, runner=runner, sleeper=sleep, monotonic=monotonic)
    lease = manager.acquire('pc-mode', owner='test')

    lease.prepare_pc_mode_storage_serial(old_acm_sig=old_acm)

    assert now[0] >= 2.0
    assert now[0] < 10.0
    assert 'existing_acm=True' in (tmp_path / 'manager.log').read_text()

    lease.release(restore=False)


def test_host_mode_sets_and_clears_rescue_inhibit(tmp_path):
    manager = _manager(tmp_path)
    lease = manager.acquire('host', owner='host-test')

    lease.prepare_host()

    assert (tmp_path / 'inhibit-rescue').exists()

    lease.release(restore=False)

    assert not (tmp_path / 'inhibit-rescue').exists()


def test_pc_cleanup_restores_serial_baseline_and_remounts(tmp_path):
    calls = []

    def runner(cmd, timeout):
        calls.append((list(cmd), timeout))
        return 0

    manager = _manager(tmp_path, runner=runner)
    lease = manager.acquire('pc-mode', owner='pc-test')

    lease.cleanup_pc_mode(auto_remount=True)

    assert any(call[0][-2:] == ['modprobe', 'g_serial'] for call in calls)
    assert any(
        'mount' in call[0] and '-o' in call[0] and 'rw' in call[0]
        for call in calls
    )

    lease.release(restore=False)
