# Changelog

## Unreleased

### Added

- Independent optional PySide6 Layout Manager for copying, editing, validating, saving, activating, renaming, deleting, and importing/exporting presets.
- Ordered JSON layouts, a portable event catalog, strict validation, static Python-layout conversion, and an explicit trusted-Python compatibility path.
- Application/function/action editors, searchable event selection, numeric and interactive geometry editing, a static function-ring preview, and a separate raw JSON draft.
- `asus-dialpad-layout` CLI, per-configuration read-only runtime status, exact-revision activation acknowledgment, and durable last-successful layout recovery.
- Optional standalone manager/desktop installation and Nix `layoutManagerSupport` / `layoutManager.enable` integration, without adding Qt to headless installations.
- Searchable offline manager help with contextual question buttons and F1 navigation, including field semantics, runtime revision states, and command/Python trust boundaries.
- English, Simplified Chinese, and Traditional Chinese manager/editor/help interfaces; system-language selection and a separate per-user preference applied on the next launch without disturbing drafts.
- Manager additions ported from Turnpad: a library of ready functions and per-application packs, rules from installed applications, key capture and macro recording from the keyboards (read only, nothing is grabbed), an icon picker, group items and window-title contexts, AI-assisted editing that lists every shell command before import, a first-run setup wizard with this laptop's suggested layout, a skin editor with custom outlines and background pictures, guided calibration, and buttons to switch or reload the running driver.
- Arch, Debian/Ubuntu and Fedora packages built from `packaging/` with one shared file list, per-user `asus-dialpad-setup`, udev rules, groups and kernel modules; the packaged services use the installer's names and `~/.config/asus-dialpad-driver`.
- GitHub Actions CI: unit tests on Arch and Python 3.10, syntax checks, building, installing and removing every package, and the Nix package and flake evaluation.

### Changed

- A nonempty `[main] layout` overrides the positional startup default without requiring service-unit edits. The fallback argument is not persisted.
- Configuration writers patch the latest INI file under a stable sidecar lock. Reinstallation preserves explicit selections, custom layouts, and recovery data.
- Layout, window, and keymap changes are prepared and published by one runtime owner at complete no-contact input boundaries, including idle wakeup and multitouch resynchronization.
- Uninstallation preserves configuration/layout/recovery data by default; deleting that data requires explicit `PURGE` confirmation. Changed launchers and unrelated files are retained.
- Share one optional Qt renderer between the live floating overlay and the manager's non-executing tool-ring preview; expose preview navigation beside the named-function metadata editor.
- Address manager/editor/help messages with stable dot-separated semantic keys backed by nested `en_US.json`, `zh_CN.json`, and `zh_TW.json` resources, replacing English-source lookups and the old flat catalogs.
- User services, installed, packaged or from Nix, run with `NoNewPrivileges` and related hardening: commands of dial actions can never gain privileges through sudo, pkexec or other setuid helpers.

### Fixed

- Pin complete key press/release sequences to one output device; held gestures finish using their original snapshot before a new layout is applied.
- Explicitly release retired, stale-candidate, and shutdown uinput devices instead of waiting for python-libevdev reference cycles to be collected; layout switching no longer leaves duplicate keyboards in the compositor.
- Recognize typing-capable keyboards with unlisted names, including the H7606WP ITE device, while retaining known-keyboard priority and excluding uinput feedback.
- Restrict GNOME input-source polling to matching desktop sessions; accept typed empty GVariant lists and avoid treating input-method engines as XKB layout names.
- Use Arch Linux's `python-atspi` package name so dependency installation does not fail looking for `python-pyatspi`.
- Keep function identities separate from display titles and numeric event values separate from shell display queries; command-only/control-only actions work without the floating overlay.
- Reject stale prepared layouts and metadata results, report post-commit recovery-write failures without claiming rollback, and prevent concurrent activation/removal from leaving a deleted selection.
- Preserve external edits and invalid JSON drafts in the manager; avoid accessing destroyed list items after saving a new draft during navigation.
- Fall back to tool labels for missing or unreadable icons; wrap long labels with explicit overflow ellipses, and align icons and highlighted sectors clockwise from the top for non-quadrant slice counts.
- Open event-value help, rather than executable display-query help, when F1 is pressed in a numeric relative-event field.
- Select tool-ring highlight sectors by stable function index even for duplicate or empty titles; match the reserved `none` rule only after binary and window-title rules fail.
- Reject translated placeholders with incompatible format specifications or conversions, falling back to English; clean project-owned service and privileged artifacts from partial installs even when `dialpad.py` is missing.
- Ask the compositor for the focused window before AT-SPI: niri, Hyprland and sway are found from the service's Wayland display without inherited `NIRI_SOCKET`/`SWAYSOCK`/`HYPRLAND_INSTANCE_SIGNATURE`; Plasma 6 pushes activations through a KWin script. Programs replaced by an update still match their installed path.
- Change touchpad send-events with the first method that works on the current desktop (gsettings only in GNOME); `synclient` no longer inverts the requested state and `xinput` runs once.
- Follow one finger on the dial: palms and other contacts no longer steal or feed it, lifting the followed finger releases the gesture, and a touch that started outside the ring never turns the dial. Rotation adds hysteresis, debounce and speed-based acceleration of relative (scroll) events, ported from Turnpad.
- Keep touches on the DialPad from moving the pointer on every desktop, including niri: while the DialPad is on, the driver grabs the touchpad and forwards only the touches that did not begin on the dial to a virtual copy of it. Send-events switching remains the fallback.
- Layout schema version 2: groups of functions chosen from a list, macros (`steps` with keys, commands and waits), lists of alternative modifiers such as either Ctrl key, and window-title `contexts` that replace an application's profile. Version 1 layouts are unchanged.
- Run commands and macros in order on an action thread, so a slow or long-running command no longer freezes the dial; values shown after an action wait for its commands.
- Control the running driver through its status socket: `asus-dialpad-layout control toggle|enable|disable|reload|calibrate-start|calibrate-cancel`. Status now also reports `enabled`, `pointer_passthrough`, the applied dial geometry and the last calibration.
- Guided calibration, ported from Turnpad: trace the printed ring and the centre button, the driver fits circles to the strokes, and `asus-dialpad-layout save-calibration` writes the measured geometry into a user layout and activates it.
- Show the floating overlay as a gtk4-layer-shell surface on niri, Hyprland, sway and KDE Plasma: it never takes keyboard focus, so turning the DialPad on no longer steals focus from the focused window, and clicks pass through it. Other desktops keep the Qt window.
- Draw the overlay with one Cairo renderer ported from Turnpad, with skins (`glass`, `midnight`, `frost`, `proart`, `classic`, or user skins in `<config_dir>/skins/`), a gauge for a confirmed function and a group's list beside the dial. New settings `skin`, `overlay_position` and `overlay_scale`.
- Read every queued overlay datagram as one JSON object, so feedback longer than 1024 bytes or with nested data is no longer dropped.
- Keep upstream's dropped-event recovery semantics in the runtime owner: a contact that was down while frames were lost is ignored until it lifts, so an interrupted gesture cannot run its release action.
- Remove the hidraw udev rule under the name the installer creates, and treat it as an owned artifact during partial-install removal.
- A configured co-activator accepts either the left or the right key of its modifier; on X11 it also accepts keys held on another keyboard, as before.
- Add the `proartp16-3014` layout for ProArt P16 laptops with the `093A:3014` touchpad, whose printed ring sits about 4 mm from the `proartp16` circle; the packaged driver and the setup wizard now also prefer a layout named after the touchpad's product id, as the installer does.
- Stopping the service (SIGTERM) runs the cleanup and exits with status 0, so systemd no longer marks a requested stop as a failure; other exits keep status 1 and restart the driver.
- The KWin script sends the active window's pid as a string, so Plasma 6 delivers it whether it marshals the JavaScript number as an integer or a double.
- Guided calibration needs the whole ring in one stroke, and the measured dial reaches past the traced path by the finger's wander (at most 30 touchpad units, about 1 mm on the ProArt P16), so touches on the ring's edge stay on the dial.

## 2.6.1 (12.12.2026)

### Fixed

- Controling the backlight via `hidraw` (`i2c` stays as a fallback) (credits @dmytrogajewski)
- Dropped-input recovery (credits @dmytrogajewski)

## 2.6.0 (11.10.2026)

### Feature

- Added controling the backlight via `hidraw` (`i2c` stays as a fallback) (credits @lordyoyi, @ldrahnik)

### Fixed

- `KDE` Wayland login crashes (credits @siddolo)
- Write permissions when creating config
- Using config on `NixOS`
- Missing `qttools` in the path for `NixOS`

## 2.5.2 (30.8.2026)

### Fixed

- Fedora Qt6 `qdbus` detection (credits @pesoiq)
- `AltGr` on X11 (e.g. czech keyboard layout use for asterisk `AltGr + KEY_8`)
- Logging exception for main loop (credits @bub4z0r)
- Do not specify during importing `ImportError` (e.g. `AttributeError` can occurs)
- When is `QDBUS` not available then do not even try to send it
- Freeze of `PyGObject<3.52` only when exists `girepository-2.0`
- Active layout (credits @bub4z0r)

## 2.5.1 (10.8.2026)

### Fixed

- Fix Wayland startup crash before keyboard state initialization (credits @valruin)

## 2.5.0 (8.8.2026)

### Fixed

- More preciously freeze of `PyGObject<3.52` (only when exist girepository-2.0)
- Changed permissions of config file via used `sudo`
- Missing checking config values handler for changes (credits @Robin-Everaars)
- Duplication of logs (output/error) of `systemd` service for `NixOS` (credits @Robin-Everaars)
- Missing filtering out everything except `EV_KEY` events when listening for active modifiers
- Usage of `i2ctransfer`, was not a part of path inside `systemd` service on `NixOS` (credits @Robin-Everaars)
- Using of co-activation modifier Alt on `X11`

### Feature

- Added udev option `static_node` for `uinput` which is applied immediately and not after reboot (and action remove and tag uaccess for i2c)(credits @Robin-Everaars)
- Install and load `x11` dependencies only when are used (credits @Robin-Everaars)

## 2.4.0 (28.7.2026)

### Fixed

- Version of `xkbcommon` when is version of `libxkbcommon` not a lower then 1.5
- Changed the order of `i2ctransfer` and `periphery.I2C` because periphery is raising buffer overflow (credits @noguerol)
- Getting current layout on newer gnome when sources do not contain most recently used layout (credits @noguerol)
- When import of `AsyncNotifier` is no longer possible (replaced by `ThreadedNotifier`) (credits @noguerol)
- Detection of event when is the name not known but code is valid (credits @md2z34)
- Situation on wayland when is not found e.g. `Alt` (because can be found under `Mod1`) (credits @SvenSvenson38)
- Unmet dependencies for `python3-pyatspi` by using `--system-site-packages` inside `virtualenv`

### Feature

- Added to the install process security check with info about [CVE-2026-50292](https://github.com/advisories/GHSA-jcq8-v68h-2c44) (credits @GLLM)

## 2.3.0 (22.6.2026)

### Fixed

- Missing required dependency for `rpm-ostree` + added `allow inactive` + require reboot only when is needed (reported on `Fedora Silverblue`)
- Missing symlink for `wayland` and `xkbcommon` headers to `/usr/include` (reported on `OpenSUSE`)
- Default log level `DEBUG` decreased to `INFO`
- Reworked NixOS support (credits @toastal)
- Detection because missing `line`
- Name of `uinput` device variable
- Added missing `sudo` when removing `__pycache__`
- Re-loading `coactivator` keys on `Wayland` when was config not loaded yet and added re-loading on X11 completely

### Feature

- Added possibility to run `$ LOG=DEBUG bash install.sh`
- Added elimination of Stylus `9008` (fullname `ELAN9008:00 04F3:4631 Stylus`)
- Added DSDT probing script

## 2.2.1 (27.4.2026)

### Fixed

- Device detection during install process

## 2.2.0 (15.4.2026)

### Fixed

- Adding `uinput` group on BazziteOS
- Deprecated `xorg.xinput` to `xinput` for the next stable release of NixOS (credits @jalbstmeijer @MeeSumee)
- Default layout name and missing `INSTALL_DIR_PATH` when using `install_service.sh `independently without overriding from cmd
- Missing `SUDO_USER` on `qdbusSet` function
- Missing anti-repeating failure mechanism for `QDBUS`
- UI window from stealing focus on Wayland (credits @junjzhang)
- Duplication of `pywayland` dependency for NixOS

### Feature

- Added support for Wayland/X11 on Gnome using `pyatspi`
- Added support for wlroots-based Wayland compositors niri, sway and Hyprland (credits @junjzhang)
- Added support for immutable systems BazziteOS, Fedora Silverblue and Kinoite (credits @VictorPrado99)

## 2.1.1 (11.2.2026)

### Fixed

- Support for NixOS (credits @SamueleFacenda)
- Package names for `eopkg` / `yum` (credits @sHAKaJaada)

## 2.1.0 (28.1.2026)

### Fixed

- Previously added `i2c` group as not a system by recreating
- Missing dependency for NixOS `xcffib`
- Removed wayland dependency from the `requirements.txt` because existence of `requirements.wayland.txt`

### Feature

- Init `treshold` and possibility to see (only) progress in UI up to `treshold` using `socket_send_progress_above_treshold`
- Icons may be associated to `value` returned by command as alternation for sending keys

## 2.0.2 (16.1.2026)

### Fixed

- Added collecting of device_addresses (`0x38` or `0x15`) for kernel driver development purpose

## 2.0.1 (15.1.2026)

### Fixed

- Visual of pressing center button
- Shift of circle slices about 90 degree

## 2.0.0 (12.1.2026)

### Fixed

- Changed location of service to `$HOME/.config/systemd/user` (credits @s-badran)
- Fixed co-activator key selection for DialPad activation

### Feature

- Init of user interface including single and multi function mode

## 1.3.0 (3.1.2026)

### Fixed

- Detection of plasma environment (e.g. `plasmawayland` or `plasma-x11`)
- Missing support for `qdbus6`
- Plasma version detection using `kinfo`
- Running not under systemd service (when optional `systemd-python` pip package is not installed)
- When xauthority has in `tmp` folder multiple files
- Missing auto-installation of `qdbus` in supported distributions when using KDE Plasma

### Feature

- Co-activator key selection for DialPad activation
- By default DialPad automatically disable after 2 mins
- Support for `EV_REL` events with single event (opposite to release/press)
- Support for list of keys
- Example of scrolling

## 1.2.0 (16.12.2025)

### Fixed

- The package `smbus2` was replaced by `python-periphery` because has missing support for `python3.14` (yet) and `i2ctransfer` was added as alternative for `i2c` communication
- Nix `system` has been changed to `stdenv.hostPlatform.system` (credits @SamueleFacenda)
- Sending driver's version to GA
- `uinput`, `i2c`, `input` changed to a system groups (credits @vitaminace33)
- Setting up appropriate (not a static) `KERNEL` and `SUBSYSTEM` for `i2c` and `uinput` udev rules

### Feature

- Updated offline table for auto suggestions from gathered data (GA)

## 1.1.0 (8.10.2025)

### Fixed

- Missing python3 dependency when using `systemd`
- Installing `pip` package `pywayland` when is not required
- Layout `Asus Vivobook 16 x` dialpad coordinates (credits @cristianvasquez)

### Feature

- Added layout Zenbook Pro

## 1.0.0 (16.6.2025)

First release

## 0.0.1 (23.02.2025)

Init