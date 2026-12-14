"""Tests for the USB Ducky plugin helpers."""

import io
import os

import pytest

from plugins.usb_ducky.ducky_script import (
    DuckyScriptError,
    parse_ducky_script,
    summarize_actions,
)
from plugins.usb_ducky.hid_gadget import HidGadget, KEYBOARD_REPORT_DESCRIPTOR
from plugins.usb_ducky.hid_keyboard import (
    KEYCODES,
    MODIFIER_BITS,
    HidKeyboardWriter,
    make_report,
    validate_actions,
)
from plugins.usb_ducky.plugin import (
    _slot_summary,
    list_payload_entries,
    list_payloads,
    short_label,
)
from plugins.usb_ducky.storage_image import (
    DEFAULT_SIZE_MB,
    MIN_COMPAT_FAT32_SIZE_MB,
    StorageImageManager,
)


def test_parse_basic_ducky_script_actions():
    actions = parse_ducky_script(
        "REM comment\n"
        "DEFAULT_DELAY 25\n"
        "GUI r\n"
        "STRING hi!\n"
        "ENTER\n"
    )

    assert actions[0].kind == "key"
    assert actions[0].modifiers == ("GUI",)
    assert actions[0].value == ("R",)
    assert actions[1].kind == "delay"
    assert actions[1].value == 25
    assert actions[2].kind == "text"
    assert actions[2].value == "hi!"
    assert actions[4].value == ("ENTER",)

    summary = summarize_actions(actions)
    assert summary["keys"] == 2
    assert summary["text_chars"] == 3
    assert summary["delay_ms"] == 75


def test_parse_attackmode_hid_storage_metadata():
    actions = parse_ducky_script(
        "ATTACKMODE HID STORAGE VID_05AC PID_021E\n"
        "REM_BLOCK\n"
        "STRING ignored\n"
        "END_REM\n"
        "STRINGLN hello\n"
    )

    assert actions.attackmode == ("HID", "STORAGE")
    assert len(actions) == 2
    assert actions[0].kind == "text"
    assert actions[1].value == "ENTER"


def test_parse_rejects_modifier_without_key():
    with pytest.raises(DuckyScriptError, match="modifier without key"):
        parse_ducky_script("CTRL")


def test_validate_rejects_unsupported_string_character():
    actions = parse_ducky_script("STRING café")

    with pytest.raises(DuckyScriptError, match="unsupported character"):
        validate_actions(actions)


def test_hid_keyboard_writer_emits_expected_reports():
    actions = parse_ducky_script("STRING A!\nCTRL ALT DELETE\n")
    buffer = io.BytesIO()
    writer = HidKeyboardWriter(
        writer=buffer,
        sleeper=lambda _seconds: None,
        press_ms=0,
        inter_key_ms=0,
    )

    writer.execute(actions)

    data = buffer.getvalue()
    reports = [data[idx:idx + 8] for idx in range(0, len(data), 8)]

    assert make_report(MODIFIER_BITS["SHIFT"], [KEYCODES["A"]]) in reports
    assert make_report(MODIFIER_BITS["SHIFT"], [KEYCODES["1"]]) in reports
    assert make_report(
        MODIFIER_BITS["CTRL"] | MODIFIER_BITS["ALT"],
        [KEYCODES["DELETE"]],
    ) in reports
    assert make_report() in reports


def test_hid_keyboard_writer_emits_gui_space_as_single_combo():
    actions = parse_ducky_script("ATTACKMODE HID STORAGE\nDELAY 2000\nGUI SPACE\n")
    buffer = io.BytesIO()
    writer = HidKeyboardWriter(
        writer=buffer,
        sleeper=lambda _seconds: None,
        press_ms=0,
        inter_key_ms=0,
    )

    writer.execute(actions)

    data = buffer.getvalue()
    reports = [data[idx:idx + 8] for idx in range(0, len(data), 8)]

    assert actions.attackmode == ("HID", "STORAGE")
    assert make_report(
        MODIFIER_BITS["GUI"],
        [KEYCODES["SPACE"]],
    ) in reports


def test_list_payloads_filters_and_sorts(tmp_path):
    (tmp_path / "b.duck").write_text("ENTER", encoding="utf-8")
    (tmp_path / "A.txt").write_text("STRING a", encoding="utf-8")
    (tmp_path / "folder").mkdir()
    (tmp_path / "._A.txt").write_text("ignored", encoding="utf-8")
    (tmp_path / ".hidden.duck").write_text("ignored", encoding="utf-8")
    (tmp_path / "bad.bin").write_bytes(b"\x00")
    (tmp_path / "subdir.duck").mkdir()

    payloads = list_payloads(str(tmp_path))

    assert [item["name"] for item in payloads] == ["A.txt", "b.duck"]


def test_list_payload_entries_includes_folders_before_payloads(tmp_path):
    (tmp_path / "z.duck").write_text("ENTER", encoding="utf-8")
    (tmp_path / "a.duck").write_text("ENTER", encoding="utf-8")
    (tmp_path / "windows").mkdir()
    (tmp_path / "linux").mkdir()

    entries = list_payload_entries(str(tmp_path), root=str(tmp_path))

    assert [(item["type"], item["name"]) for item in entries] == [
        ("dir", "linux"),
        ("dir", "windows"),
        ("file", "a.duck"),
        ("file", "z.duck"),
    ]


def test_list_payload_entries_filters_hidden_and_symlink_dirs(tmp_path):
    (tmp_path / "visible").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "._mac").mkdir()
    (tmp_path / "real.duck").write_text("ENTER", encoding="utf-8")
    try:
        os.symlink(str(tmp_path / "visible"), str(tmp_path / "linkdir"))
    except (OSError, NotImplementedError):
        pass

    entries = list_payload_entries(str(tmp_path), root=str(tmp_path))

    names = [item["name"] for item in entries]
    assert "visible" in names
    assert "real.duck" in names
    assert ".hidden" not in names
    assert "._mac" not in names
    assert "linkdir" not in names


def test_list_payload_entries_clamps_paths_to_root(tmp_path):
    root = tmp_path / "ducky"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "inside.duck").write_text("ENTER", encoding="utf-8")
    (outside / "outside.duck").write_text("ENTER", encoding="utf-8")

    entries = list_payload_entries(str(outside), root=str(root))

    assert [item["name"] for item in entries] == ["inside.duck"]


def test_short_label_keeps_extension_context():
    label = short_label("very-long-payload-name-for-windows-login.duck", 20)

    assert len(label) <= 20
    assert label.startswith("very")
    assert label.endswith(".duck")
    assert "..." in label


def test_slot_summary_counts_used_backup_slots():
    assert _slot_summary({
        1: {"exists": True},
        2: {"exists": False},
        3: {"exists": True},
    }) == "2/3 used"


def test_hid_gadget_creates_configfs_keyboard(tmp_path):
    gadget_root = tmp_path / "config" / "usb_gadget"
    udc_root = tmp_path / "udc"
    dev_root = tmp_path / "dev"
    gadget_root.mkdir(parents=True)
    (udc_root / "musb-hdrc.4.auto").mkdir(parents=True)
    dev_root.mkdir()
    (dev_root / "hidg0").write_bytes(b"")
    calls = []

    def runner(cmd, timeout):
        calls.append((list(cmd), timeout))
        return 0

    gadget = HidGadget(
        gadget_root=str(gadget_root),
        udc_root=str(udc_root),
        dev_root=str(dev_root),
        rescue_script=str(tmp_path / "missing-rescue.sh"),
        rescue_gadget=str(tmp_path / "missing-rescue-gadget"),
        runner=runner,
        sleeper=lambda _seconds: None,
    )

    hid_path = gadget.start()

    function = gadget_root / "icopy_ducky" / "functions" / "hid.usb0"
    assert hid_path == str(dev_root / "hidg0")
    assert (function / "report_length").read_text() == "8"
    assert (function / "report_desc").read_bytes() == KEYBOARD_REPORT_DESCRIPTOR
    assert (gadget_root / "icopy_ducky" / "UDC").read_text() == "musb-hdrc.4.auto"
    assert any("modprobe" in call[0] and "-r" in call[0] for call in calls)

    gadget.stop(resume_rescue=False)

    assert (gadget_root / "icopy_ducky" / "UDC").read_text().strip() == ""
    assert not os.path.exists(gadget_root / "icopy_ducky" / "configs" / "c.1" / "hid.usb0")


def test_hid_gadget_creates_storage_function(tmp_path):
    gadget_root = tmp_path / "config" / "usb_gadget"
    udc_root = tmp_path / "udc"
    dev_root = tmp_path / "dev"
    image = tmp_path / "loot.img"
    gadget_root.mkdir(parents=True)
    (udc_root / "musb-hdrc.4.auto").mkdir(parents=True)
    dev_root.mkdir()
    (dev_root / "hidg0").write_bytes(b"")
    image.write_bytes(b"fat")

    def runner(_cmd, _timeout):
        return 0

    gadget = HidGadget(
        gadget_root=str(gadget_root),
        udc_root=str(udc_root),
        dev_root=str(dev_root),
        rescue_script=str(tmp_path / "missing-rescue.sh"),
        rescue_gadget=str(tmp_path / "missing-rescue-gadget"),
        storage_image=str(image),
        runner=runner,
        sleeper=lambda _seconds: None,
    )

    gadget.start()

    gadget_path = gadget_root / "icopy_ducky"
    storage = gadget_path / "functions" / "mass_storage.usb0"
    assert (storage / "lun.0" / "file").read_text() == str(image)
    assert (storage / "lun.0" / "ro").read_text() == "0"
    assert os.path.islink(gadget_path / "configs" / "c.1" / "mass_storage.usb0")

    gadget.stop(resume_rescue=False)

    assert not os.path.exists(gadget_path / "configs" / "c.1" / "mass_storage.usb0")


def test_storage_image_manager_formats_and_backs_up_slots(tmp_path):
    calls = []
    image = tmp_path / "loot.img"
    mount_dir = tmp_path / "loot"
    backup_dir = tmp_path / "slots"
    mounts = tmp_path / "mounts"
    mounts.write_text("", encoding="utf-8")

    def runner(cmd, timeout):
        calls.append((list(cmd), timeout))
        return 0

    manager = StorageImageManager(
        image_path=str(image),
        mount_dir=str(mount_dir),
        staging_dir=str(tmp_path / "staging"),
        backup_dir=str(backup_dir),
        preview_mount_dir=str(tmp_path / "preview"),
        size_mb=32,
        runner=runner,
        mounts_path=str(mounts),
    )

    manager.ensure_image()
    assert image.exists()
    assert manager.size_mb == MIN_COMPAT_FAT32_SIZE_MB
    assert image.stat().st_size == DEFAULT_SIZE_MB * 1024 * 1024
    assert any(call[0][0] == "mkfs.vfat" for call in calls)
    assert any("-F" in call[0] and "32" in call[0] for call in calls)

    image.write_bytes(b"loot")
    slot = manager.backup_slot(2)
    assert os.path.exists(slot)
    image.write_bytes(b"changed")
    manager.restore_slot(2)
    assert image.read_bytes() == b"loot"


def test_storage_image_manager_syncs_staging_folder_into_image_mount(tmp_path):
    image = tmp_path / "loot.img"
    mount_dir = tmp_path / "mount"
    staging_dir = tmp_path / "staging"
    mounts = tmp_path / "mounts"
    mounts.write_text("", encoding="utf-8")
    staging_dir.mkdir()
    (staging_dir / "helper.ps1").write_text("Write-Host hi", encoding="utf-8")
    (staging_dir / "._helper.ps1").write_text("ignored", encoding="utf-8")
    (staging_dir / "nested").mkdir()
    (staging_dir / "nested" / "payload.txt").write_text("ok", encoding="utf-8")

    def runner(_cmd, _timeout):
        return 0

    manager = StorageImageManager(
        image_path=str(image),
        mount_dir=str(mount_dir),
        staging_dir=str(staging_dir),
        backup_dir=str(tmp_path / "slots"),
        preview_mount_dir=str(tmp_path / "preview"),
        runner=runner,
        mounts_path=str(mounts),
    )

    copied = manager.sync_staging_to_image()

    assert copied == 2
    assert (mount_dir / "helper.ps1").read_text(encoding="utf-8") == "Write-Host hi"
    assert (mount_dir / "nested" / "payload.txt").read_text(encoding="utf-8") == "ok"
    assert not (mount_dir / "._helper.ps1").exists()
