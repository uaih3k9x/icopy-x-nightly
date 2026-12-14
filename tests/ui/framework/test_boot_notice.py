"""Tests for the brief anti-reseller boot splash in application.py."""

import random

from lib import application


class _FixedRng:
    def __init__(self, value):
        self._value = value

    def random(self):
        return self._value


class _FakeRoot:
    def __init__(self):
        self.scheduled = []

    def after(self, ms, fn):
        self.scheduled.append((ms, fn))
        return len(self.scheduled)


def test_choose_boot_notice_boundary_two_thirds_mild_one_third_spicy():
    title_s, body_s, var_s = application.choose_boot_notice(_FixedRng(0.0))
    assert title_s == application.BOOT_NOTICE_TITLE
    assert body_s == application.BOOT_NOTICE_SPICY
    assert var_s == 'spicy'

    _, _, var_s2 = application.choose_boot_notice(_FixedRng(0.333))
    assert var_s2 == 'spicy'

    title_m, body_m, var_m = application.choose_boot_notice(_FixedRng(0.334))
    assert title_m == application.BOOT_NOTICE_TITLE
    assert body_m == application.BOOT_NOTICE_MILD
    assert var_m == 'mild'

    _, _, var_m2 = application.choose_boot_notice(_FixedRng(0.999))
    assert var_m2 == 'mild'


def test_choose_boot_notice_distribution():
    rng = random.Random(42)
    counts = {'mild': 0, 'spicy': 0}
    for _ in range(3000):
        _, _, variant = application.choose_boot_notice(rng)
        counts[variant] += 1
    # Expected ~2000 mild (2/3) and ~1000 spicy (1/3)
    assert 1850 <= counts['mild'] <= 2150
    assert 850 <= counts['spicy'] <= 1150


def test_show_boot_notice_renders_and_auto_dismisses(canvas):
    root = _FakeRoot()
    done = []

    variant = application.show_boot_notice(
        root,
        canvas,
        duration_ms=1800,
        rng=_FixedRng(0.1),
        on_done=lambda: done.append(True),
    )

    assert variant == 'spicy'
    item_ids = canvas.find_withtag(application.BOOT_NOTICE_TAG)
    texts = [
        canvas.itemcget(iid, 'text')
        for iid in item_ids
        if canvas.type(iid) == 'text'
    ]
    assert application.BOOT_NOTICE_TITLE in texts
    assert application.BOOT_NOTICE_SPICY in texts
    assert len(root.scheduled) == 1
    assert root.scheduled[0][0] == 1800
    assert done == []

    # Trigger scheduled dismissal
    root.scheduled[0][1]()
    assert len(canvas.find_withtag(application.BOOT_NOTICE_TAG)) == 0
    assert done == [True]
