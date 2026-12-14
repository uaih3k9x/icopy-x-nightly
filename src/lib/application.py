##########################################################################
# Required Notice: Copyright ETOILE401 SAS (http://www.lab401.com)
#
# Initial author: ETOILE401 SAS & https://github.com/quantum-x/ as of April 16, 2026
#
# Since this date, each contribution is under the copyright of its respective author.
#
# Copyright of each contribution is tracked by the Git history. See the output of git shortlog -nse for a full list or git log --pretty=short --follow <path/to/sourcefile> |git shortlog -ne to track a specific file.
#
# A mailmap is maintained to map author and committer names and email addresses to canonical names and email addresses.
# If by accident a copyright was removed from a file and is not directly deducible from the Git history, please submit a PR.
#
#
# This software is licensed under the PolyForm Noncommercial License 1.0.0.
# You may not use this software for commercial purposes.
#
# A copy of the license is available at:
# https://polyformproject.org/licenses/noncommercial/1.0.0
#
# This entire header "Required Notice" must remain in place.
##########################################################################

"""Application lifecycle bootstrap — replaces application.so.

Exports:
    setWindows(window)  — optional pre-configuration of the Tk root window
    startApp()          — create Tk root, init actstack, push MainActivity,
                          wire keymap, enter mainloop (blocks)

String table (from Ghidra):
    setWindows: tkinter, platform, Windows, ctypes, windll, user32, shcore,
                SetProcessDpiAwareness, SetProcessDPIAware, geometry, 240x240,
                resizable, scaling, mononoki, cursor, option_add, config, window
    startApp:   tkinter, actstack, actmain, MainActivity, start_activity,
                mainloop, onKey

Original Cython source path (embedded in .so):
    C:\\Users\\usertest\\AppData\\Local\\Temp\\tmpg_iuwagn\\application.py

Cython version: 0.29.21
"""

import os as _os
import platform as _platform
import random as _random

# Module-level state
_root = None
_window_config = None

# Boot-time anti-reseller splash (1.8s): 90% mild, 10% spicy
BOOT_NOTICE_DURATION_MS = 1800
BOOT_NOTICE_SPICY_PROBABILITY = 0.1
BOOT_NOTICE_TAG = '_boot_notice'
BOOT_NOTICE_TITLE = 'FREE & OPEN SOURCE'
BOOT_NOTICE_MILD = '本固件完全免费开源\n如为付费购买\n请立即申请退款'
BOOT_NOTICE_SPICY = '你花钱买这个固件\n你个蠢驴\n赶紧去退款'


def choose_boot_notice(rng=None):
    """Choose the boot notice variant (90% mild, 10% spicy).

    Returns:
        tuple[str, str, str]: ``(title, body, variant)`` where ``variant`` is
        ``'mild'`` or ``'spicy'``.
    """
    roll = (rng.random() if rng is not None else _random.random())
    if roll < BOOT_NOTICE_SPICY_PROBABILITY:
        return (BOOT_NOTICE_TITLE, BOOT_NOTICE_SPICY, 'spicy')
    return (BOOT_NOTICE_TITLE, BOOT_NOTICE_MILD, 'mild')


def show_boot_notice(root, canvas, duration_ms=BOOT_NOTICE_DURATION_MS,
                     rng=None, on_done=None):
    """Render a brief 240x240 anti-reseller boot splash and auto-dismiss it.

    Returns:
        str: Selected variant (``'mild'`` or ``'spicy'``), or ``None`` if
        skipped because ``canvas`` is unavailable.
    """
    if canvas is None:
        if on_done is not None:
            on_done()
        return None

    title, body, variant = choose_boot_notice(rng=rng)
    from lib import resources

    canvas.delete(BOOT_NOTICE_TAG)
    bg = '#1A1114' if variant == 'spicy' else '#101824'
    accent = '#FF5252' if variant == 'spicy' else '#4FC3F7'

    canvas.create_rectangle(
        0, 0, 240, 240,
        fill=bg, outline='', tags=BOOT_NOTICE_TAG,
    )
    canvas.create_text(
        120, 56,
        text=title,
        fill=accent,
        font=resources.get_font(12),
        anchor='center',
        tags=BOOT_NOTICE_TAG,
    )
    canvas.create_line(
        32, 76, 208, 76,
        fill=accent, width=1, tags=BOOT_NOTICE_TAG,
    )
    canvas.create_text(
        120, 142,
        text=body,
        fill='#FFFFFF',
        font=resources.get_font(15),
        width=208,
        justify='center',
        anchor='center',
        tags=BOOT_NOTICE_TAG,
    )
    try:
        canvas.tag_raise(BOOT_NOTICE_TAG)
    except Exception:
        pass

    def _dismiss():
        try:
            canvas.delete(BOOT_NOTICE_TAG)
        except Exception:
            pass
        if on_done is not None:
            on_done()

    if root is not None and duration_ms > 0:
        root.after(duration_ms, _dismiss)
    else:
        _dismiss()
    return variant

def setWindows(window=None):
    """Configure window properties before startApp().

    Optional pre-configuration.  If called before startApp(), the provided
    settings override defaults.  If not called, startApp() uses device
    defaults (240x240, mononoki font, no cursor).

    Args:
        window: dict with optional keys:
            geometry  (str):   Window size, default '240x240'
            scaling   (float): Tk scaling factor
            font      (str):   Default font family, default 'mononoki'
            cursor    (str):   Cursor style ('' to hide)
            resizable (bool):  Window resizable, default False

    Platform behaviour (from the original .so):
        Windows: sets DPI awareness via ctypes.windll (shcore/user32)
        Linux/ARM: DPI setup is a no-op (device has fixed 240x240 LCD)
    """
    global _window_config
    _window_config = window or {}

    # Windows DPI awareness — original .so checks platform.system() == 'Windows'
    # and calls SetProcessDpiAwareness(2) via ctypes.  On the ARM device this
    # is always a no-op, but we preserve the behaviour for dev-machine compat.
    if _platform.system() == 'Windows':
        try:
            import ctypes
            awareness = ctypes.c_int()
            ctypes.windll.shcore.GetProcessDpiAwareness(
                0, ctypes.byref(awareness))
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                import ctypes
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass

def startApp():
    """Bootstrap and launch the iCopy-X application.

    Creates the tkinter root window, initialises the activity stack,
    pushes MainActivity, wires keymap auto-dispatch on stack changes,
    and enters mainloop.  Blocks until the application exits.

    This reproduces the exact sequence from the original startApp():
        1. import tkinter → Tk() → configure geometry/font/cursor
        2. import actstack → actstack.init(root)
        3. import actmain → actstack.start_activity(actmain.MainActivity)
        4. Wire keymap.key.bind() to update on every stack change
        5. root.mainloop()
    """
    global _root
    import tkinter

    # ── 1. Create & configure root window ──────────────────────────
    root = tkinter.Tk()
    _root = root

    cfg = _window_config or {}

    root.geometry(cfg.get('geometry', '240x240'))
    root.resizable(
        cfg.get('resizable', False),
        cfg.get('resizable', False),
    )

    # Default font — original .so uses 'mononoki'
    font = cfg.get('font', 'mononoki')
    root.option_add('*Font', font)

    # Tk scaling factor (original reads from config module on Windows)
    scaling = cfg.get('scaling')
    if scaling is not None:
        root.tk.call('tk', 'scaling', scaling)

    # Hide cursor on device (original checks platform)
    cursor = cfg.get('cursor')
    if cursor is not None:
        root.configure(cursor=cursor)

    # ── 2. Initialise activity stack ───────────────────────────────
    import actstack
    actstack.init(root)

    # ── 2a. Apply saved UI language ────────────────────────────────
    # Read the persisted language and set it on resources BEFORE any
    # screen (or the plugin menu) builds, so every label renders in the
    # chosen language from the very first frame.
    try:
        import config
        from lib import resources
        resources.setLanguage(config.getValue('language', 'en'))
    except Exception:
        pass

    # ── 2b. Discover plugins ──────────────────────────────────────
    # Must run before MainActivity is created so that the main menu
    # includes promoted plugin entries and the "Plugins" submenu.
    import actmain
    try:
        actmain.init_plugins()
    except Exception:
        pass

    # ── 3. Push MainActivity ───────────────────────────────────────
    actstack.start_activity(actmain.MainActivity)

    # ── 4. Wire keymap target to top-of-stack activity ─────────────
    # The original application.so patches the activity stack so that
    # every start/finish automatically re-binds keymap.key to the
    # current top activity.  Reproducing that here.
    import keymap

    def _update_key_target():
        """Set keymap target to the current top-of-stack activity."""
        try:
            if actstack._ACTIVITY_STACK:
                keymap.key.bind(actstack._ACTIVITY_STACK[-1])
        except Exception:
            pass

    _orig_start = actstack.start_activity
    def _patched_start(*a, **kw):
        result = _orig_start(*a, **kw)
        _update_key_target()
        return result
    actstack.start_activity = _patched_start

    _orig_finish = actstack.finish_activity
    def _patched_finish(*a, **kw):
        result = _orig_finish(*a, **kw)
        _update_key_target()
        return result
    actstack.finish_activity = _patched_finish

    # Set initial target
    _update_key_target()

    # ── 5. Start battery UI polling ───────────────────────────────
    # Original firmware starts batteryui polling during app init so
    # BatteryBar widgets receive periodic updates from hmi_driver.
    try:
        import batteryui
        batteryui.start()
    except Exception:
        pass

    # ── 5b. Audio init + startup chime ────────────────────────────
    # pygame.mixer.init() must run after the Tk root is created (some
    # SDL backends share an event loop assumption with the windowing
    # toolkit; safer to defer).  audio.init() is graceful — silent
    # no-op when no sound HW (QEMU, dev host with no audio device).
    try:
        import audio
        audio.init()
        audio.playSystemStart()
    except Exception:
        pass

    # ── 6. Start screen mirror service if configured ────────────────
    try:
        import settings
        if settings.getScreenMirror():
            from lib.mirror_service import get_service
            get_service().start()
    except Exception:
        pass

    # ── 7. Post-UI PM3 version check ─────────────────────────────
    # Original middleware runs PM3 checks AFTER the UI is visible,
    # showing a "Processing..." toast during the check (ground truth:
    # application.so string table contains "Processing").
    # This avoids a 30+ second startup block if PM3 is slow.
    import threading as _threading

    def _post_ui_pm3_check():
        """Show 'Processing...' toast, run PM3 version check in background."""
        current = actstack.get_current_activity()
        if current is None:
            return

        canvas = current.getCanvas()
        if canvas is None:
            return

        from lib.widget import Toast
        from lib import resources
        _toast = Toast(canvas, duration_ms=0)
        _toast.show(resources.get_str('processing'), duration_ms=0)

        def _check():
            try:
                # Import with device-compatible fallback (lib/ not middleware/)
                try:
                    from middleware import pm3_flash
                except ImportError:
                    import pm3_flash
                try:
                    import pm3_compat
                except ImportError:
                    pm3_compat = None
                try:
                    import executor
                except ImportError:
                    executor = None

                import os as _os
                _app_dir = _os.path.dirname(
                    _os.path.dirname(_os.path.abspath(__file__)))

                # Version probe runs unconditionally — pm3_compat.translate()
                # gates on _current_version to pick the adapter direction, so
                # we need it set whether or not a flash manifest is present
                # (noflash IPK builds don't ship one).
                ver_info = None
                if executor is not None:
                    try:
                        ret = executor.startPM3Task(
                            'hw version', timeout=5000, rework_max=0)
                        if ret == 1:
                            output = executor.getPrintContent()
                            if output:
                                ver_info = pm3_flash._parse_hw_version(
                                    output)
                    except Exception as e:
                        print('[app] PM3 probe failed: %s' % e, flush=True)

                if pm3_compat is not None:
                    if ver_info is not None:
                        if ver_info.get('nikola', ''):
                            pm3_compat._current_version = \
                                pm3_compat.PM3_VERSION_ORIGINAL
                        else:
                            pm3_compat._current_version = \
                                pm3_compat.PM3_VERSION_ICEMAN
                        print('[app] PM3 version: %s' %
                              pm3_compat.get_version(), flush=True)
                        try:
                            pm3_compat.configure_iceman()
                        except Exception:
                            pass
                    else:
                        print('[app] PM3 not responding', flush=True)

                # Flash-decision fast path: without a manifest there is
                # nothing to compare against, so we skip the flash check
                # (the version probe above has already run).
                _manifest = _os.path.join(
                    _app_dir, 'res', 'firmware', 'pm3', 'manifest.json')
                image_ver = pm3_flash.get_image_version(_manifest)
                if image_ver is None:
                    print('[app] No firmware manifest — skip flash check',
                          flush=True)
                    root.after(0, _on_check_complete, False)
                    return

                flash_needed = False
                target = image_ver.get('pm3_firmware_version', '')
                if target:
                    if ver_info is None:
                        flash_needed = True
                    else:
                        running_os = ver_info.get('os', '')
                        if not running_os or target not in running_os:
                            flash_needed = True

                root.after(0, _on_check_complete, flash_needed)
            except Exception as e:
                print('[app] post-UI PM3 check error: %s' % e, flush=True)
                root.after(0, _on_check_complete, False)

        def _on_check_complete(flash_needed):
            _toast.cancel()
            if flash_needed:
                try:
                    from lib.activity_main import FWUpdateActivity
                except ImportError:
                    from activity_main import FWUpdateActivity
                actstack.start_activity(FWUpdateActivity)
                _update_key_target()
                print('[app] PM3 firmware mismatch — FWUpdateActivity pushed',
                      flush=True)

        _threading.Thread(target=_check, daemon=True).start()

    # ── 7b. Brief anti-reseller boot splash (1.8s) ────────────────
    if _os.environ.get('ICOPYX_SKIP_BOOT_NOTICE') == '1':
        root.after(100, _post_ui_pm3_check)
    else:
        current = actstack.get_current_activity()
        splash_canvas = current.getCanvas() if current is not None else None
        show_boot_notice(
            root,
            splash_canvas,
            duration_ms=BOOT_NOTICE_DURATION_MS,
            on_done=lambda: root.after(50, _post_ui_pm3_check),
        )

    # ── 8. Enter mainloop (blocks) ─────────────────────────────────
    root.mainloop()
