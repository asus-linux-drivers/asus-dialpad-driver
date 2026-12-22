#!/usr/bin/env python3

import logging
import os
import sys
import threading
from time import sleep, time

# https://github.com/asus-linux-drivers/asus-dialpad-driver/issues/48
X11_LIBS_AVAILABLE = False
try:
    import Xlib.display
    import Xlib.X
    import Xlib.XK
    import xcffib
    import xcffib.xkb
    X11_LIBS_AVAILABLE = True
except:
    pass

from xkbcommon import xkb
from libevdev import EV_ABS, EV_KEY, EV_REL, EV_SYN, Device, InputEvent, device
from pyinotify import (
    WatchManager, Notifier, ProcessEvent, IN_CLOSE_WRITE, IN_MOVED_TO,
    IN_MOVED_FROM, IN_CREATE, IN_DELETE, IN_DELETE_SELF, IN_MOVE_SELF, IN_IGNORED,
    IN_Q_OVERFLOW,
)
from typing import Optional
import re
import math
import subprocess
import configparser
import signal
import mmap
import fcntl
import shutil
import glob
import socket
import json
import selectors
from pathlib import Path

from dialpad_layout import resolve_layout, revision_bytes
from dialpad_layout_linux import (
    load_layout, compile_layout, compile_contexts, validate_device_geometry, read_config,
    update_config, requested_layout, save_recovery, load_recovery, StatusServer,
    close_virtual_device, select_keyboard_device, read_gnome_input_source,
)
from dialpad_desktop import (
    ActiveWindow, DesktopBus, KWinScript, TouchpadSendEvents, binary_from_pid,
    compositor_backends, kwin_script_path, plasma5_backend, send_events_methods,
    uses_gnome_input_sources,
)
from dialpad_gesture import (
    MT_TOOL_PALM, CalibrationSession, scroll_acceleration_multiplier, select_dial_touch, slice_index,
)
from dialpad_passthrough import TouchpadPassthrough
from dialpad_skins import DEFAULT_SKIN, load_skins, resolve_skin, skin_payload
from dialpad_runtime import (
    CONTACT_KEYS, CandidateError, Geometry, PreparedLayout, RuntimeOwner,
    action_capabilities, matching_action, source_status,
)
SOCKET_PATH = "/tmp/dialpad.sock"
sock = None

def init_socket():
    global sock

    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        log.info("DialPad socket initialized at %s", SOCKET_PATH)

    except Exception as e:
        log.error("Failed to initialize socket: %s", e)
        sock = None

PYWAYLAND_AVAILABLE = False
try:
    from pywayland.client import Display
    from pywayland.protocol.wayland import WlSeat
    PYWAYLAND_AVAILABLE = True
except:
    pass

SYSTEMD_JOURNAL_AVAILABLE = False
try:
    from systemd.journal import JournalHandler
    SYSTEMD_JOURNAL_AVAILABLE = True
except:
    pass

PYATSPI_AVAILABLE = False
try:
    import pyatspi
    PYATSPI_AVAILABLE = True
except:
    pass


# Logging setup
logging.basicConfig(
    format='%(asctime)s %(levelname)s %(message)s',
    level=os.environ.get('LOG', 'INFO')
)
log = logging.getLogger('asus-dialpad-driver')
if SYSTEMD_JOURNAL_AVAILABLE:
    log.addHandler(JournalHandler())

# SIGTERM (systemctl stop, logout) raises SystemExit so the finally block
# around the main loop runs cleanup(): the touchpad gets its events back and
# the KWin script is unloaded.
signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(0))

xauth_in_tmp_dir = glob.glob('/tmp/xauth_*')
if len(xauth_in_tmp_dir) > 0:
  latest_xauth_file = max(xauth_in_tmp_dir, key=os.path.getmtime)   
  os.environ['XAUTHORITY'] = latest_xauth_file
  log.info("X11 has xauth file in /tmp folder with filename changed each boot, currently {}".format(os.environ['XAUTHORITY']))

# Detect session type
xdg_session_type = os.environ.get('XDG_SESSION_TYPE')
if not xdg_session_type:
    log.error("XDG session type is not set. Exiting.")
    sys.exit(1)

# Setup display for X11
display = None
xkb_conn = None
display_var = None
display_wayland = None
display_wayland_var = None
keymap_loaded = False
multi_app_mode = None
multi_app_mode_titles = None
multi_app_mode_icons = None

if xdg_session_type == "x11":

    if not X11_LIBS_AVAILABLE:
        log.error("X11 libraries are not available. Please install python-xlib and xcffib.")
        sys.exit(1)

    try:
        display_var = os.environ.get('DISPLAY')
        display = Xlib.display.Display(display_var)
        log.info("X11 detected and connected succesfully to the display {}".format(display_var))
        xkb_conn = xcffib.connect()
        xkb_ext = xkb_conn(xcffib.xkb.key)
        xkb_ext.UseExtension(
            xcffib.xkb.MAJOR_VERSION,
            xcffib.xkb.MINOR_VERSION
        ).reply()

        xkb_conn_setup = xkb_conn.get_setup()
        log.info("X11 detected and connected succesfully to the xcffib")
    except Exception as e:
        log.error(f"Failed to connect to X11 display: {e}")
        sys.exit(1)
else:
    if not PYWAYLAND_AVAILABLE:
        log.error("Wayland library is not available. Please install pywayland.")
        sys.exit(1)

    try:
        display_wayland_var = os.environ.get('WAYLAND_DISPLAY')
        display_wayland = Display(display_wayland_var)
        display_wayland.connect()
        log.info("Wayland session detected and connected.")
    except Exception as e:
        log.error(f"Failed to connect to Wayland display: {e}")
        sys.exit(1)

dialpad: bool = False
applied_enabled = None

# Keep the positional interface. An argv fallback is never persisted as layout.
model = sys.argv[1] if len(sys.argv) > 1 else None
if len(sys.argv) > 2 and sys.argv[2]:
    config_file_dir = os.path.abspath(sys.argv[2])
else:
    config_file_dir = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                                   "asus-dialpad-driver")
# The configuration watcher needs an existing directory.
try:
    os.makedirs(config_file_dir, exist_ok=True)
except OSError:
    log.exception("Cannot create the configuration directory %s", config_file_dir)
    sys.exit(1)
install_dir = Path(__file__).resolve().parent
trusted_python = "--trusted-python" in sys.argv[3:]
runtime = None
status_server = None
startup_requested = {"identifier": model, "revision": None, "path": None}
startup_recovery_error = None
try:
    selection = requested_layout(config_file_dir, model)
    startup_requested["identifier"] = selection
    startup_loaded = load_layout(selection, config_file_dir, install_dir,
                                 trusted_python=trusted_python)
    startup_requested = source_status(startup_loaded)
except Exception as error:
    startup_requested = getattr(error, "requested", None) or startup_requested
    startup_recovery_error = str(error)
    try:
        startup_loaded = load_recovery(config_file_dir)
        log.error("Requested layout rejected; recovering %s at %s: %s",
                  startup_loaded.source.identifier, startup_loaded.revision, error)
    except Exception as recovery_error:
        log.error("Cannot load requested layout (%s) or recovery (%s)", error, recovery_error)
        sys.exit(1)

# Figure out devices from devices file
touchpad: Optional[str] = None
touchpad_name: Optional[str] = None
device_id: Optional[str] = None
keyboard_device_id: Optional[str] = None
device_addr: Optional[int] = None
hidraw_path: Optional[str] = None
keyboard: Optional[str] = None

# Constants
try_times = 5
try_sleep = 0.1

# Look into the devices file #
while try_times > 0:

    touchpad_detected = 0
    keyboard_detected = 0

    with open('/proc/bus/input/devices', 'r') as f:
        devices_text = f.read()
        lines = devices_text.splitlines()
        keyboard = select_keyboard_device(devices_text)
        if keyboard is not None:
            keyboard_detected = 2
            log.info("Using physical keyboard /dev/input/event%s", keyboard)
        for line in lines:
            # Look for the touchpad #

            # https://github.com/mohamed-badaoui/asus-touchpad-numpad-driver/issues/87
            # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/95
            # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/110
            # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/161
            # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/198
            # https://github.com/asus-linux-drivers/asus-stylus-driver/issues/17
            if (touchpad_detected == 0 and ("Name=\"ASUE" in line or "Name=\"ELAN" in line or "Name=\"ASUP" in line or "Name=\"ASUF" in line or "Name=\"ASCE" in line or "Name=\"ASCF" in line or "Name=\"ASCP" in line) and "Touchpad" in line and not "9009" in line and not "9008" in line):
                touchpad_detected = 1
                log.info('Detecting touchpad from string: \"%s\"', line.strip())
                touchpad_name = line.split("\"")[1]

                # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/161
                if ("ASUF1416" in line or "ASUF1205" in line or "ASUF1204" in line):
                  device_addr = 0x38
                else:
                  device_addr = 0x15

            if touchpad_detected == 1:
                if "S: " in line:
                    # Not hardware: the driver's own touchpad clone, or another uinput device.
                    if "/devices/virtual/" in line:
                        touchpad_detected = 0
                        continue
                    # search device id
                    device_id = re.sub(r".*i2c-(\d+)/.*$", r'\1', line).replace("\n", "")
                    log.info('Set touchpad device id %s from %s', device_id, line.strip())

                    # search hidraw
                    sysfs_path = line.strip().split("Sysfs=")[-1]
                    hid_device_path = os.path.dirname(
                        os.path.dirname("/sys" + sysfs_path)
                    )
                    hidraw_nodes = glob.glob(
                        hid_device_path + "/hidraw/hidraw*"
                    )

                    if hidraw_nodes:
                        hidraw_path = "/dev/" + os.path.basename(hidraw_nodes[0])
                        log.info("Set touchpad hidraw node %s", hidraw_path)

                if "H: " in line:
                    touchpad = line.split("event")[1]
                    touchpad = touchpad.split(" ")[0]
                    touchpad_detected = 2
                    log.info('Set touchpad id %s from %s', touchpad, line.strip())


    if touchpad_detected != 2 or keyboard_detected != 2:
        try_times -= 1
        if try_times == 0:
            with open('/proc/bus/input/devices', 'r') as f:
                lines = f.readlines()
                for line in lines:
                    log.error(line)
            if keyboard_detected != 2:
                log.error("Can't find keyboard (code: %s)", keyboard_detected)
                # keyboard is optional, no sys.exit(1)!
            if touchpad_detected != 2:
                log.error("Can't find touchpad (code: %s)", touchpad_detected)
                sys.exit(1)
            if touchpad_detected == 2 and not device_id.isnumeric():
                log.error("Can't find device id")
                sys.exit(1)
    else:
        break

    sleep(try_sleep)

# Is the hidraw node of the touchpad usable? (preferred way, I2C is a fallback)
if hidraw_path:
    try:
        with open(hidraw_path, "rb+", buffering=0) as f:
            pass
        log.debug(f"Successfully opened {hidraw_path}")
    except Exception as e:
        log.debug("Can not open %s: %s, I2C will be used", hidraw_path, e)
        hidraw_path = None

# Open a handle to "/dev/i2c-x", representing the I2C bus
path = f"/dev/i2c-{device_id}"
try:
    # Fallback: try to open the device file directly
    with open(path, "rb+", buffering=0) as f:
        pass
    log.debug("Successfully opened I2C bus via raw open() at %s", path)
except Exception as e2:
    if hidraw_path:
        log.debug("Can not open the I2C bus connection (id: %s): %s, only hidraw will be used", device_id, e2)
    else:
        log.error("Can not open the I2C bus connection (id: %s): %s", device_id, e2)
        sys.exit(1)

# Config
CONFIG_FILE_NAME = "dialpad_dev"
CONFIG_SECTION = "main"
CONFIG_ENABLED = "enabled"
CONFIG_SOCKET_ENABLED = "socket_enabled"
CONFIG_SOCKET_ENABLED_DEFAULT = True
CONFIG_ENABLED_DEFAULT = False
CONFIG_SLICES_MINIMUM_COUNT = "slices_minimum_count"
CONFIG_SLICES_MINIMUM_COUNT_DEFAULT = 4
CONFIG_DEFAULT_TRESHOLD = "default_treshold"
CONFIG_DEFAULT_TRESHOLD_DEFAULT = 90
CONFIG_DISABLE_DUE_INACTIVITY_TIME = "disable_due_inactivity_time"
CONFIG_DISABLE_DUE_INACTIVITY_TIME_DEFAULT = 120
CONFIG_TOUCHPAD_DISABLES_DIALPAD = "touchpad_disables_dialpad"
CONFIG_TOUCHPAD_DISABLES_DIALPAD_DEFAULT = True
CONFIG_ACTIVATION_TIME = "activation_time"
CONFIG_ACTIVATION_TIME_DEFAULT = True
CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS = "config_supress_app_specifics_shortcuts"
CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS_DEFAULT = False
CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY = "top_right_icon_coactivator_key"
CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY_DEFAULT = ""  # Empty means no co-activator required
CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD = "socket_send_progress_above_treshold"
CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD_DEFAULT = 120
# The floating overlay: a skin id (dialpad_skins.json or <config_dir>/skins/),
# where it sits and its size relative to the skin's 364-pixel dial.
CONFIG_SKIN = "skin"
CONFIG_SKIN_DEFAULT = DEFAULT_SKIN
CONFIG_OVERLAY_POSITION = "overlay_position"
CONFIG_OVERLAY_POSITION_DEFAULT = "center"
OVERLAY_POSITIONS = ("center", "top", "bottom")
CONFIG_OVERLAY_SCALE = "overlay_scale"
CONFIG_OVERLAY_SCALE_DEFAULT = 0.75

config_file_path = os.path.join(config_file_dir, CONFIG_FILE_NAME)
config = configparser.ConfigParser(interpolation=None)
config_lock = threading.Lock()
CONFIG_DEFAULTS = {
    CONFIG_ENABLED: CONFIG_ENABLED_DEFAULT,
    CONFIG_SOCKET_ENABLED: CONFIG_SOCKET_ENABLED_DEFAULT,
    CONFIG_SLICES_MINIMUM_COUNT: CONFIG_SLICES_MINIMUM_COUNT_DEFAULT,
    CONFIG_DEFAULT_TRESHOLD: CONFIG_DEFAULT_TRESHOLD_DEFAULT,
    CONFIG_DISABLE_DUE_INACTIVITY_TIME: CONFIG_DISABLE_DUE_INACTIVITY_TIME_DEFAULT,
    CONFIG_TOUCHPAD_DISABLES_DIALPAD: CONFIG_TOUCHPAD_DISABLES_DIALPAD_DEFAULT,
    CONFIG_ACTIVATION_TIME: CONFIG_ACTIVATION_TIME_DEFAULT,
    CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS: CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS_DEFAULT,
    CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY: CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY_DEFAULT,
    CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD: CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD_DEFAULT,
    CONFIG_SKIN: CONFIG_SKIN_DEFAULT,
    CONFIG_OVERLAY_POSITION: CONFIG_OVERLAY_POSITION_DEFAULT,
    CONFIG_OVERLAY_SCALE: CONFIG_OVERLAY_SCALE_DEFAULT,
}

# libevdev.events() is nonblocking only if the actual input fd is nonblocking.
fd_t = open('/dev/input/event' + str(touchpad), 'rb', buffering=0)
os.set_blocking(fd_t.fileno(), False)
d_t = Device(fd_t)

# Get touchpad dimensions
abs_x = d_t.absinfo[EV_ABS.ABS_X]
abs_y = d_t.absinfo[EV_ABS.ABS_Y]
min_x, max_x = abs_x.minimum, abs_x.maximum
min_y, max_y = abs_y.minimum, abs_y.maximum
log.info('Touchpad min-max: x %d-%d, y %d-%d', min_x, max_x, min_y, max_y)
device_bounds = {"min_x": min_x, "max_x": max_x, "min_y": min_y, "max_y": max_y}

last_event_time = 0

def send_to_socket(payload: dict):
    if not sock:
        return

    msg = {
        "ts": time(),
        **payload
    }

    try:
        sock.sendto(
            (json.dumps(msg) + "\n").encode("utf-8"),
            SOCKET_PATH
        )
    except Exception:
        pass

def config_set(key, value):
    global config
    # Only this key is dirty. The adapter re-reads under its stable sidecar lock.
    # Never wait for a runtime request while holding this or the adapter's lock.
    with config_lock:
        config = update_config(config_file_dir, {key: value})
    if runtime is not None:
        # Invalidate an already prepared stale enabled/settings snapshot now;
        # the later inotify notification may safely coalesce with this request.
        runtime.request()
    return value


def parse_settings(parser):
    def raw(key):
        default = CONFIG_DEFAULTS[key]
        fallback = str(int(default)) if isinstance(default, bool) else str(default)
        return parser.get(CONFIG_SECTION, key, fallback=fallback)

    def boolean(key):
        value = raw(key).lower()
        if value in ("1", "yes", "true", "on"):
            return True
        if value in ("0", "no", "false", "off"):
            return False
        raise ValueError(f"Invalid boolean [main].{key}: {value}")

    def number(key, integer=False):
        value = int(raw(key)) if integer else float(raw(key))
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"Invalid nonnegative [main].{key}: {value}")
        return value

    settings = {
        "enabled": boolean(CONFIG_ENABLED),
        "socket": boolean(CONFIG_SOCKET_ENABLED),
        "slices": number(CONFIG_SLICES_MINIMUM_COUNT, True),
        "threshold": number(CONFIG_DEFAULT_TRESHOLD),
        "disable_time": number(CONFIG_DISABLE_DUE_INACTIVITY_TIME),
        "touchpad_disables": boolean(CONFIG_TOUCHPAD_DISABLES_DIALPAD),
        "activation_time": number(CONFIG_ACTIVATION_TIME),
        "suppress": boolean(CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS),
        "coactivator_names": tuple(raw(CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY).split()),
        "progress_threshold": number(CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD),
        # Sent to the overlay: the resolved skin, so it reads no configuration.
        "appearance": {
            "skin": skin_payload(resolve_skin(load_skins(config_file_dir), raw(CONFIG_SKIN).strip())),
            "position": raw(CONFIG_OVERLAY_POSITION).strip(),
            "scale": number(CONFIG_OVERLAY_SCALE),
        },
    }
    if settings["slices"] < 1 or settings["threshold"] <= 0:
        raise ValueError("slices_minimum_count and default_treshold must be positive")
    if settings["appearance"]["position"] not in OVERLAY_POSITIONS:
        raise ValueError(f"Invalid [main].{CONFIG_OVERLAY_POSITION}: expected one of {', '.join(OVERLAY_POSITIONS)}")
    if not 0.25 <= settings["appearance"]["scale"] <= 3:
        raise ValueError(f"Invalid [main].{CONFIG_OVERLAY_SCALE}: expected 0.25 to 3")
    return settings


def prepare_loaded_layout(loaded, settings):
    validate_device_geometry(loaded.layout, device_bounds)
    compiled = compile_layout(loaded.layout)
    contexts = compile_contexts(loaded.layout)
    capabilities, modifier_keys = action_capabilities(compiled, contexts)
    return PreparedLayout(loaded, compiled, Geometry.from_layout(loaded.layout.geometry, device_bounds),
                          settings, capabilities, modifier_keys, contexts)


def prepare_requested_layout():
    requested = {"identifier": None, "revision": None, "path": None}
    try:
        parser = read_config(config_file_dir)
        selection = parser.get("main", "layout", fallback="").strip() or model
        requested["identifier"] = selection
        source = resolve_layout(selection, config_file_dir, install_dir)
        requested["path"] = str(source.path)
        loaded = load_layout(selection, config_file_dir, install_dir, trusted_python=trusted_python)
        requested = source_status(loaded)
        return prepare_loaded_layout(loaded, parse_settings(parser))
    except Exception as error:
        raise CandidateError(str(error), getattr(error, "requested", None) or requested) from error




def load_all_config_values(settings):
    global disable_due_inactivity_time, touchpad_disables_dialpad, activation_time
    global slices_minimum_count, default_treshold, suppress_app_specifics_shortcuts
    global applied_enabled, socket_enabled, socket_send_progress_above_treshold
    disable_due_inactivity_time = settings["disable_time"]
    touchpad_disables_dialpad = settings["touchpad_disables"]
    activation_time = settings["activation_time"]
    slices_minimum_count = settings["slices"]
    default_treshold = settings["threshold"]
    suppress_app_specifics_shortcuts = settings["suppress"]
    socket_enabled = settings["socket"]
    socket_send_progress_above_treshold = settings["progress_threshold"]
    enabled = settings["enabled"]
    # A context-only publication reuses the old settings; it must not undo a live toggle.
    if enabled == applied_enabled:
        return
    applied_enabled = enabled
    if enabled != dialpad:
        if enabled:
            activate_dialpad(persist=False)
        else:
            deactivate_dialpad(persist=False)

def send_value_to_touchpad_via_hidraw(value):
    global hidraw_path

    if not hidraw_path:
        return False

    # The same command as is sent via I2C below, only without the hand-made
    # I2C-HID SET_REPORT header (0x05 0x00 0x3d 0x03 0x06 0x00 0x07 0x00) which
    # is added by the kernel: feature report with id 0x0d
    data = bytearray([0x0d, 0x14, 0x03, int(value, 16), 0xad])

    # HIDIOCSFEATURE(len) = _IOC(_IOC_READ | _IOC_WRITE, 'H', 0x06, len)
    HIDIOCSFEATURE = 0xC0000000 | (len(data) << 16) | (ord('H') << 8) | 0x06

    try:
        with open(hidraw_path, "rb+", buffering=0) as f:
            fcntl.ioctl(f, HIDIOCSFEATURE, data)
        log.debug("Feature report sent via %s", hidraw_path)
        return True
    except Exception as e:
        log.debug("hidraw (%s) failed: %s; falling back to I2C", hidraw_path, e)
        # do not try again, e.g. missing permissions will not fix themselves
        hidraw_path = None

    return False

def send_value_to_touchpad(value):
    # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/224
    # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/315
    if send_value_to_touchpad_via_hidraw(value):
        return True

    return send_value_to_touchpad_via_i2c(value)

def send_value_to_touchpad_via_i2c(value):
    global device_id, device_addr

    data = [
        0x05, 0x00, 0x3d, 0x03, 0x06, 0x00, 0x07, 0x00,
        0x0d, 0x14, 0x03, int(value, 16), 0xad,
    ]

    path = f"/dev/i2c-{device_id}"

    # https://github.com/asus-linux-drivers/asus-dialpad-driver/issues/44
    # 1) Try i2ctransfer first
    try:
        hex_data = [f"0x{b:02x}" for b in data]
        cmd = [
            "i2ctransfer",
            "-f", "-y",
            str(device_id),
            f"w{len(data)}@0x{device_addr:x}",
        ] + hex_data

        log.debug("Trying I2C via i2ctransfer: %s", " ".join(cmd))
        subprocess.run(cmd, check=True, capture_output=True)
        log.debug("I2C transfer successful via i2ctransfer")
        return True

    except subprocess.CalledProcessError as e:
        stderr = e.stderr.decode().strip() if e.stderr else str(e)
        log.error("i2ctransfer failed: %s; falling back to raw I2C write", stderr)

    except Exception as e:
        log.error("Error during i2ctransfer: %s; falling back to raw I2C write", e)

    # 2) Fallback raw
    try:
        path = f"/dev/i2c-{device_id}"

        # from <linux/i2c-dev.h>, force because the address is used by the kernel driver (the same as i2ctransfer -f)
        I2C_SLAVE_FORCE = 0x0706

        with open(path, "rb+", buffering=0) as f:
            fcntl.ioctl(f, I2C_SLAVE_FORCE, device_addr)
            f.write(bytes(data))

        log.debug("Used raw I2C write on %s...", path)
        return True

    except Exception as e:
        log.error("Raw I2C write failed: %s", e)

    return False

x11_last_set_layout = None


def prepare_virtual_device(prepared, context, previous):
    global x11_last_set_layout
    layout_name = context.get("layout_name")
    if (display and context.get("set_x11_layout") and layout_name and
            x11_last_set_layout != layout_name):
        try:
            subprocess.run(["setxkbmap", layout_name, "-display", display_var], check=True)
        except (OSError, subprocess.CalledProcessError) as error:
            log.warning("Cannot set X11 keyboard layout %s: %s", layout_name, error)
        x11_last_set_layout = layout_name
    # Layout bindings are explicit evdev codes, not guesses from keyboard symbols.
    # Keymap changes only affect named co-activators, resolved before publication.
    coactivators = resolve_coactivators(prepared.settings["coactivator_names"], context)
    capabilities = prepared.capabilities
    if previous is None and not capabilities:
        return None, capabilities, coactivators
    if previous is not None and capabilities <= previous.capabilities:
        return previous.device, previous.capabilities, coactivators
    candidate = Device()
    candidate.name = " ".join(touchpad_name.split()[:2]) + " DialPad"
    # Never emitted: without pointer axes and a button udev tags a device with
    # only keys and REL_WHEEL as a keyboard, and libinput (KDE, GNOME) drops its
    # scroll events.
    for code in (*capabilities, EV_REL.REL_X, EV_REL.REL_Y, EV_KEY.BTN_LEFT):
        candidate.enable(code)
    output = candidate.create_uinput_device()
    # Preserve the existing compositor discovery delay, with the old device alive.
    sleep(0.5)
    return output, capabilities, coactivators


def publish_runtime_snapshot(snapshot):
    global multi_app_mode, multi_app_mode_titles, multi_app_mode_icons
    multi_app_mode = any(name is not None for name in snapshot.function_names)
    multi_app_mode_titles = list(snapshot.function_titles)
    multi_app_mode_icons = list(snapshot.function_icons)
    load_all_config_values(snapshot.prepared.settings)
    if socket_enabled:
        send_to_socket({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons,
                        "title": None, "selected_index": None, "value": None, "group": None,
                        "active": False, "appearance": snapshot.prepared.settings.get("appearance")})
        request_ring_metadata(snapshot)

def x11_active_window():
    root = display.screen().root
    window_id = root.get_full_property(
        display.intern_atom('_NET_ACTIVE_WINDOW'), Xlib.X.AnyPropertyType).value[0]
    window = display.create_resource_object('window', window_id)
    window_name = window.get_full_property(display.intern_atom('_NET_WM_NAME'), Xlib.X.AnyPropertyType)
    pid_prop = window.get_full_property(display.intern_atom('_NET_WM_PID'), Xlib.X.AnyPropertyType)
    return (binary_from_pid(pid_prop.value[0]) if pid_prop else None,
            window_name.value.decode() if window_name else None)


active_window = None
desktop_bus = None
kwin_script = None
touchpad_send_events = None
# Grabs the touchpad while the DialPad is on and forwards the other touches.
passthrough = None
gsettings_read_failed = False


def emulate_shortcuts(shortcuts, touch_input, pressed, held_modifiers, duration_held=0, scale=1):
    shortcut = matching_action(shortcuts, touch_input, pressed, held_modifiers, duration_held)
    if shortcut is None:
        return None
    if shortcut.get("key") is not None:
        send_key_event(shortcut["key"], shortcut.get("event_values"), scale)
    if shortcut.get("command"):
        execute_command(shortcut["command"])
    if shortcut.get("steps"):
        steps = shortcut["steps"]
        runtime.actions.submit(lambda: run_steps(steps, scale))
    return shortcut


def run_steps(steps, scale=1):
    """A macro, on the action thread: its waits never hold up the touchpad."""
    for step in steps:
        if "wait" in step:
            sleep(step["wait"])
        elif "command" in step:
            launch_command(step["command"])
        else:
            send_key_event(step["key"], step.get("event_values"), scale)


def send_key_event(key_code, event_values=None, scale=1):
    codes = key_code if isinstance(key_code, (list, tuple)) else (key_code,)
    try:
        if event_values is not None:
            # Relative events (scrolling) grow with a fast spin; keys do not.
            events = [InputEvent(code, value * scale) for code, value in zip(codes, event_values)]
            events.append(InputEvent(EV_SYN.SYN_REPORT, 0))
            runtime.output.send(events)
        else:
            presses = [InputEvent(code, 1) for code in codes]
            presses.append(InputEvent(EV_SYN.SYN_REPORT, 0))
            releases = [InputEvent(code, 0) for code in reversed(codes)]
            releases.append(InputEvent(EV_SYN.SYN_REPORT, 0))
            runtime.output.send(presses, releases)
    except Exception:
        log.exception("Error sending key event")

def activate_dialpad(persist=True):
    global dialpad, multi_app_mode_titles, multi_app_mode_icons, last_event_time

    # The inactivity period starts now, also when no touch turned it on (control
    # requests, the manager): otherwise an old last touch switches it off at once.
    last_event_time = time()

    # unlock
    send_value_to_touchpad("0x60")
    # activate
    send_value_to_touchpad("0x01")

    if persist:
        config_set(CONFIG_ENABLED, True)

    #set_touchpad_prop_tap_to_click(false)

    dialpad = True

    if socket_enabled:
        enabled = {CONFIG_ENABLED: dialpad}
        if runtime is not None and runtime.current is not None:
            # An overlay started after the driver has no skin yet.
            enabled["appearance"] = runtime.current.prepared.settings.get("appearance")
        send_to_socket(enabled)

        if multi_app_mode:
            send_to_socket({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons,
                            "title": None, "selected_index": None, "group": None, "active": False})

def deactivate_dialpad(persist=True):
    global dialpad

    # lock
    send_value_to_touchpad("0x61")
    # deactivate
    send_value_to_touchpad("0x00")

    if persist:
        config_set(CONFIG_ENABLED, False)

    dialpad = False

    if socket_enabled:
        send_to_socket({CONFIG_ENABLED: dialpad})

# Function to enable/disable the DialPad
def toggle_top_right_icon(current_state_is_enabled):

    if current_state_is_enabled:
        deactivate_dialpad()
    else:
        activate_dialpad()

    log.info(f"Toggling top-right icon: {'Disabling' if current_state_is_enabled else 'Enabling'}")

def set_touchpad_prop_send_events(value):
    if touchpad_send_events is None or touchpad_send_events.set(value) is None:
        log.debug("No desktop method changed touchpad send-events to %s", value)


def are_modifier_keys_pressed(coactivators):
    if not coactivators:
        return True
    if display:
        # The X server sees the core keyboard, including keys held on other input devices.
        held = xkb_conn.core.QueryKeymap().reply().keys
        return all(any(held[code // 8] & (1 << (code % 8)) for code in keys) for keys in coactivators)
    if keyboard is None:
        log.warning("Co-activator keys cannot be detected because no keyboard is readable")
        return False
    return all(not keys.isdisjoint(pressed_keys) for keys in coactivators)


def get_current_value(shortcut_entry):
    value = shortcut_entry.get("value_query")
    if value:
        try:
            result = subprocess.check_output(value, shell=True).decode().strip()
            return result
        except Exception as e:
            log.debug(f"Failed to get value for shortcut: {e}")
            return None
    return None


# How long the action thread waits for a command before the next action. A
# quick command (a volume step, a setting) finishes first, so actions and the
# values shown afterwards stay in order; a program that keeps running is left
# running.
COMMAND_WAIT = 2
# How long a displayed value waits for the actions queued before it.
METADATA_WAIT = 5


def launch_command(command):
    try:
        process = subprocess.Popen(command, shell=True, start_new_session=True,
                                   stdin=subprocess.DEVNULL)
    except OSError:
        log.exception("Failed to execute command %r", command)
        return
    try:
        if process.wait(COMMAND_WAIT):
            log.error("Command %r exited with status %s", command, process.returncode)
    except subprocess.TimeoutExpired:
        log.debug("Command %r keeps running", command)


def execute_command(command):
    runtime.actions.submit(lambda: launch_command(command))


pressed_keys = frozenset()


def request_ring_metadata(snapshot):
    # Commands execute on the metadata worker, never in commit/output locks.
    # Epoch plus query serial fences results from an old layout or selection.
    names = snapshot.function_names
    profile, titles = snapshot.profile, snapshot.function_titles
    previous_icons = tuple(multi_app_mode_icons)
    done = runtime.actions.barrier()
    def query():
        # Show the state the queued commands leave behind.
        done.wait(METADATA_WAIT)
        icons = list(previous_icons)
        for index, name in enumerate(names):
            if name is not None:
                entry = profile[name]
                if entry.get("icons") and entry.get("value_query"):
                    icons[index] = entry["icons"].get(get_current_value(entry), icons[index])
        return {"titles": list(titles), "icons": icons, "title": None, "selected_index": None,
                "group": None, "active": False}
    runtime.request_metadata(query)


def request_action_metadata(entry, fallback, payload):
    if not socket_enabled:
        return
    done = runtime.actions.barrier()
    def query():
        done.wait(METADATA_WAIT)
        value = get_current_value(entry)
        if value is None:
            value = get_current_value(fallback)
        return {**payload, "value": value, "unit": entry.get("unit", fallback.get("unit"))}
    runtime.request_metadata(query)

def gesture_modifiers(snapshot):
    return pressed_keys & snapshot.prepared.modifiers


def active_function(gesture, snapshot=None):
    """The selected function's entry; inside a group, the item in use."""
    if not gesture.selected_function:
        return {}
    entry = (snapshot or gesture.snapshot).profile.get(gesture.selected_function, {})
    if gesture.group_item is not None:
        return entry.get("items", {}).get(gesture.group_item, {})
    return entry


def group_feedback(gesture, snapshot):
    """The open group list for the overlay; None while no list is open."""
    if gesture.group is None or gesture.center_activated:
        return None
    group = snapshot.profile[gesture.group]
    items = group["items"]
    return {"title": group.get("title", gesture.group),
            "items": [entry.get("title", name) for name, entry in items.items()],
            "icons": [entry.get("icon") for entry in items.values()],
            # -1 is the way back to the dial.
            "index": gesture.group_index}


def gesture_feedback(gesture, snapshot=None):
    """Keep the pinned function identity separate from its display title."""
    snapshot = snapshot or gesture.snapshot
    selected_index = (snapshot.function_names.index(gesture.selected_function)
                      if gesture.selected_function is not None else None)
    return {"selected_index": selected_index, "title": gesture.display_title,
            "group": group_feedback(gesture, snapshot), "active": gesture.center_activated}


def highlight_group_entry(gesture, snapshot):
    group = snapshot.profile[gesture.group]
    if gesture.group_index < 0:
        gesture.display_title = group.get("title", gesture.group)
    else:
        name = list(group["items"])[gesture.group_index]
        gesture.display_title = group["items"][name].get("title", name)


def choose_group_entry(gesture, snapshot):
    """The centre in an open list: back to the dial, run a command, or use an item."""
    group = snapshot.profile[gesture.group]
    if gesture.group_index < 0:
        gesture.display_title = group.get("title", gesture.group)
        gesture.group, gesture.group_index = None, 0
        return
    name = list(group["items"])[gesture.group_index]
    entry = group["items"][name]
    gesture.display_title = entry.get("title", name)
    if entry.get("command"):
        # A command-only item runs and the list stays open.
        execute_command(entry["command"])
    else:
        gesture.group_item, gesture.center_activated = name, True


def center_action(gesture, pressed, now):
    snapshot = gesture.snapshot
    profile = snapshot.profile
    selected = active_function(gesture)
    mapping = selected if gesture.center_activated and "center" in selected else profile
    shortcut = emulate_shortcuts(mapping, "center", pressed, gesture_modifiers(snapshot),
                                 now - gesture.center_entered)
    if shortcut is None:
        return False
    if gesture.selected_function:
        if gesture.group is not None and not gesture.center_activated:
            choose_group_entry(gesture, snapshot)
        elif "items" in selected:
            gesture.group, gesture.group_index = gesture.selected_function, 0
            highlight_group_entry(gesture, snapshot)
        elif selected.get("command"):
            execute_command(selected["command"])
            gesture.display_title = selected.get("title", gesture.selected_function)
        else:
            gesture.center_activated = not gesture.center_activated
            if not gesture.center_activated and gesture.group_item is not None:
                # Leaving a group's item goes back to its list.
                gesture.group_item = None
                highlight_group_entry(gesture, snapshot)
            else:
                gesture.display_title = selected.get("title", gesture.selected_function)
        if socket_enabled:
            # The mode changed (gauge, list or menu): show it before any value query returns.
            send_to_socket(gesture_feedback(gesture))
        request_action_metadata(shortcut, active_function(gesture), gesture_feedback(gesture))
    else:
        gesture.display_title = shortcut.get("title", gesture.display_title)
        request_action_metadata(shortcut, {}, gesture_feedback(gesture))
    return True


def rotation_action(gesture, direction, pressed, now, scale=1):
    profile = gesture.snapshot.profile
    selected = active_function(gesture)
    mapping = selected if gesture.center_activated else profile
    shortcut = emulate_shortcuts(mapping, direction, pressed, gesture_modifiers(gesture.snapshot),
                                 now - gesture.started, scale)
    if shortcut is not None:
        gesture.display_title = shortcut.get("title", selected.get("title",
                                    gesture.group_item or gesture.selected_function or gesture.display_title))
        request_action_metadata(shortcut, selected,
                                {"input": direction, **gesture_feedback(gesture)})
    return shortcut


def finish_gesture(now, cancelled=False):
    gesture = runtime.gesture
    if not gesture.active:
        return
    gesture.release_pending = True
    snapshot = gesture.snapshot
    try:
        if not cancelled and dialpad:
            if gesture.pending_rotation:
                rotation_action(gesture, gesture.pending_rotation, False, now)
            if gesture.center_triggered:
                center_action(gesture, False, now)
        if gesture.tap_disabled:
            set_touchpad_prop_send_events(1)
            gesture.tap_disabled = False
        if cancelled:
            gesture.reset()
        else:
            gesture.finish()
        if not gesture.center_activated and any(snapshot.function_names) and socket_enabled:
            if gesture.group is not None:
                send_to_socket({"titles": list(snapshot.function_titles),
                                "icons": list(multi_app_mode_icons),
                                **gesture_feedback(gesture, snapshot)})
            else:
                send_to_socket({"titles": list(snapshot.function_titles),
                                "icons": list(multi_app_mode_icons), "title": None,
                                "selected_index": None, "group": None, "active": False})
                request_ring_metadata(snapshot)
    finally:
        gesture.release_pending = False


def dial_claims(geometry, x, y):
    """Contacts the DialPad owns from touch-down: the icon, and the ring while enabled."""
    left, right, top, bottom = geometry.icon_bounds
    if left <= x <= right and top <= y <= bottom:
        return True
    return bool(dialpad) and geometry.position(x, y)[0] <= geometry.radius


def claimed_geometry():
    gesture = runtime.gesture
    return (gesture.snapshot if gesture.active else runtime.current).geometry


def owns_contact(x, y):
    """Whether a contact touching down at x, y never reaches the pointer."""
    if calibrating():
        return True
    return x is not None and y is not None and dial_claims(claimed_geometry(), x, y)


def stop_passthrough():
    global passthrough
    current, passthrough = passthrough, None
    try:
        current.close()
    except Exception:
        log.warning("Cannot release the touchpad clone", exc_info=True)


def update_touchpad_owner():
    """Grab the touchpad while the DialPad is on, switching only between touches."""
    wanted = bool(dialpad) or calibrating()
    if passthrough is None or passthrough.grabbed == wanted or not runtime.contacts.idle:
        return
    try:
        if passthrough.set_grabbed(wanted):
            log.debug("Touchpad %s", "grabbed for the DialPad" if wanted else "released")
    except Exception:
        log.warning("Cannot %s the touchpad; touches on the dial may move the pointer",
                    "grab" if wanted else "release", exc_info=True)
        stop_passthrough()


# The last guided calibration; its state() is what the status endpoint shows.
calibration = None
calibration_status = None


def calibrating():
    return calibration is not None and not calibration.finished


def publish_calibration():
    global calibration_status
    calibration_status = calibration.state()


def start_calibration(now):
    global calibration
    finish_gesture(now, cancelled=True)
    calibration = CalibrationSession(now)
    publish_calibration()
    log.info("Calibration started: trace the ring, then the centre button")


def end_calibration(error=""):
    """Cancel a running calibration; a finger still down is then nobody's gesture."""
    if calibrating():
        calibration.cancelled = True
        calibration.error = error
        publish_calibration()
        runtime.contacts.awaiting_release = runtime.contacts.touching


def calibration_frame(now):
    """While calibrating every touch is a stroke to measure, never a gesture."""
    contacts = runtime.contacts
    if not contacts.synchronized or not contacts.frame_complete:
        return
    if calibration.expired(now):
        end_calibration("timeout")
        return
    fingers = [(tracking_id, x, y) for tracking_id, (x, y, tool, _) in contacts.touches().items()
               if tool != MT_TOOL_PALM and x is not None and y is not None]
    if fingers:
        _, x, y = min(fingers)
        if calibration.add_point(x, y):
            publish_calibration()
    elif not contacts.touching and calibration.points:
        step = calibration.step
        calibration.finish_stroke()
        publish_calibration()
        log.info("Calibration %s stroke %s: %s", step, calibration.error or "accepted", calibration.measured)
        if calibration.done:
            log.info("Calibration finished: %s", calibration.result())


def touch_frame(now):
    if calibrating():
        calibration_frame(now)
    else:
        process_touch_frame(now)


def handle_control(operation, now):
    """A control request from the status endpoint, on the touchpad thread."""
    if operation == "toggle":
        toggle_top_right_icon(dialpad)
    elif operation == "enable" and not dialpad:
        activate_dialpad()
    elif operation == "disable" and dialpad:
        deactivate_dialpad()
    elif operation == "calibrate-start":
        start_calibration(now)
    elif operation == "calibrate-cancel":
        end_calibration("cancelled")


def control_request(operation):
    """Status-endpoint thread: queue the operation; the reply only accepts it."""
    if operation == "reload":
        return {"accepted": True, "generation": runtime.request()}
    runtime.submit("control", operation)
    return {"accepted": True}


def driver_status():
    status = runtime.status()
    status.update(enabled=bool(dialpad), calibration=calibration_status,
                  pointer_passthrough=passthrough is not None and passthrough.grabbed)
    return status


def process_touch_frame(now):
    contacts, gesture = runtime.contacts, runtime.gesture
    if not contacts.synchronized or not contacts.frame_complete:
        return
    if not contacts.touching:
        contacts.awaiting_release = False
        finish_gesture(now)
        return
    if contacts.awaiting_release:
        return
    claimed = claimed_geometry()
    picked = select_dial_touch(contacts.touches(), gesture.touch_id,
                               lambda x, y: dial_claims(claimed, x, y))
    if gesture.active and (picked is None or picked[0] != gesture.touch_id):
        # The followed finger lifted while other contacts stay down: release it
        # now; the next dial touch starts on a following frame.
        finish_gesture(now)
        return
    if picked is None:
        return
    if not gesture.active:
        gesture.begin(runtime.current, now)
        gesture.touch_id = picked[0]
    _, x, y = picked
    gesture.touch_x, gesture.touch_y = x, y
    snapshot = gesture.snapshot
    geometry = snapshot.geometry
    left, right, top, bottom = geometry.icon_bounds
    inside_icon = left <= x <= right and top <= y <= bottom
    if inside_icon:
        gesture.within_icon = True
        if (gesture.started is not None and not gesture.icon_activated and
                not gesture.coactivator_blocked and now - gesture.started >= activation_time):
            if dialpad or are_modifier_keys_pressed(snapshot.coactivators):
                toggle_top_right_icon(dialpad)
                gesture.icon_activated = True
            else:
                gesture.coactivator_blocked = True
    elif gesture.within_icon:
        gesture.within_icon = False
        gesture.icon_activated = False
        gesture.coactivator_blocked = True

    distance, angle = geometry.position(x, y)
    if distance > geometry.radius or not dialpad:
        gesture.center_triggered = False
        gesture.rotation.reset()
        return
    if not gesture.tap_disabled and (passthrough is None or not passthrough.grabbed):
        set_touchpad_prop_send_events(0)
        gesture.tap_disabled = True
    if distance < geometry.center_radius:
        if not gesture.center_triggered:
            gesture.center_triggered = True
            gesture.center_entered = now
            gesture.center_immediate = False
            gesture.rotation.reset()
            if socket_enabled:
                send_to_socket({"input": "center", "value": 1, **gesture_feedback(gesture)})
        if not gesture.center_immediate:
            gesture.center_immediate = center_action(gesture, True, now)
        return
    if gesture.center_triggered:
        gesture.center_triggered = False
        gesture.center_immediate = False
        if socket_enabled:
            send_to_socket({"input": "center", "value": 0, **gesture_feedback(gesture)})

    if any(snapshot.function_names) and not gesture.center_activated and gesture.group is None:
        current_slice = slice_index(angle, len(snapshot.function_names))
        if current_slice != gesture.last_slice:
            gesture.last_slice = current_slice
            gesture.selected_function = snapshot.function_names[current_slice]
            entry = snapshot.profile.get(gesture.selected_function, {})
            gesture.display_title = entry.get("title", gesture.selected_function)
            runtime.invalidate_metadata()
            if socket_enabled:
                send_to_socket({"titles": list(snapshot.function_titles),
                                "icons": list(multi_app_mode_icons),
                                **gesture_feedback(gesture)})
        return
    if gesture.group is not None and not gesture.center_activated:
        # An open list: each step moves the highlight, from back (-1) to the last item.
        group = snapshot.profile[gesture.group]
        crossed = gesture.rotation.update(angle, now, group.get("treshold", default_treshold))
        if crossed is not None:
            step = 1 if crossed[0] == "clockwise" else -1
            index = max(-1, min(len(group["items"]) - 1, gesture.group_index + step))
            if index != gesture.group_index:
                gesture.group_index = index
                highlight_group_entry(gesture, snapshot)
                runtime.invalidate_metadata()
                if socket_enabled:
                    send_to_socket(gesture_feedback(gesture))
        return
    selected = active_function(gesture)
    mapping = selected if gesture.center_activated else snapshot.profile
    held_modifiers = gesture_modifiers(snapshot)
    held_for = now - gesture.started
    direction = gesture.rotation.direction
    action = (matching_action(mapping, direction, True, held_modifiers, held_for) or
              matching_action(mapping, direction, False, held_modifiers, held_for))
    threshold = (action or {}).get("treshold", selected.get("treshold", default_treshold))
    show_progress = socket_enabled and threshold >= socket_send_progress_above_treshold
    previous_progress = gesture.rotation.progress(threshold)
    crossed = gesture.rotation.update(angle, now, threshold)
    if crossed is None:
        progress = gesture.rotation.progress(threshold)
        if show_progress and progress != previous_progress:
            send_to_socket({"value_angle_start": gesture.rotation.start_angle, "value": progress,
                            **gesture_feedback(gesture), "value_show_only_progress": True})
        return
    direction, degrees_per_second = crossed
    shortcut = rotation_action(gesture, direction, True, now,
                               scroll_acceleration_multiplier(degrees_per_second))
    if shortcut is None:
        gesture.pending_rotation = direction
    if show_progress:
        send_to_socket({"value": 0, **gesture_feedback(gesture), "value_show_only_progress": True})


def synchronize_touchpad():
    # libevdev updates its cached keys/slots while consuming INPUT-device sync.
    # Never call sync() on the output device and never infer idle from one key.
    runtime.contacts.synchronized = False
    finish_gesture(time(), cancelled=True)
    for event in d_t.sync():
        runtime.contacts.feed(event.code.name, event.value)
    keys = {}
    for name in CONTACT_KEYS:
        code = getattr(EV_KEY, name, None)
        if code is not None and d_t.has(code):
            keys[name] = bool(d_t.value[code])
    slots, positions, tools = None, {}, {}
    if d_t.num_slots is not None:
        slots = {}
        for index, slot in enumerate(d_t.slots):
            tracking_id = slot[EV_ABS.ABS_MT_TRACKING_ID]
            if tracking_id is None:
                raise RuntimeError("Cannot prove multitouch contact state without tracking IDs")
            slots[index] = tracking_id
            positions[index] = [slot[EV_ABS.ABS_MT_POSITION_X], slot[EV_ABS.ABS_MT_POSITION_Y]]
            if d_t.has(EV_ABS.ABS_MT_TOOL_TYPE):
                tools[index] = slot[EV_ABS.ABS_MT_TOOL_TYPE]
    runtime.contacts.resynchronize(
        keys, slots, positions=positions, slot=d_t.current_slot,
        x=d_t.value[EV_ABS.ABS_X], y=d_t.value[EV_ABS.ABS_Y],
        type_a=slots is None and d_t.has(EV_ABS.ABS_MT_POSITION_X), tools=tools,
    )
    if passthrough is not None:
        passthrough.resynchronize()
        passthrough.flush(owns_contact)


def deactivate_after_inactivity(now):
    """Switch the DialPad off after disable_due_inactivity_time seconds without a touch."""
    if (runtime.contacts.idle and disable_due_inactivity_time and dialpad and
            last_event_time and now > last_event_time + disable_due_inactivity_time):
        deactivate_dialpad()


def listen_touchpad_events():
    global last_event_time, pressed_keys, multi_app_mode_icons
    synchronize_touchpad()
    with selectors.DefaultSelector() as selector:
        selector.register(fd_t, selectors.EVENT_READ)
        selector.register(runtime.wakeup, selectors.EVENT_READ)
        while not stop_threads:
            selector.select(0.1)
            runtime.wakeup.drain()
            for kind, value in runtime.messages():
                if kind == "pressed_keys":
                    pressed_keys = value
                elif kind == "control":
                    handle_control(value, time())
            # Drain actual nonblocking input before examining the commit boundary.
            try:
                for event in d_t.events():
                    last_event_time = time()
                    name = event.code.name
                    runtime.contacts.feed(name, event.value)
                    if passthrough is not None:
                        passthrough.feed(name, event.value)
                    if event.matches(EV_SYN.SYN_REPORT):
                        if passthrough is not None:
                            passthrough.flush(owns_contact)
                        touch_frame(last_event_time)
            except device.EventsDroppedException:
                synchronize_touchpad()
            # Held icon/center timers still work when the finger stops moving.
            touch_frame(time())
            deactivate_after_inactivity(time())
            update_touchpad_owner()
            runtime.commit()
            payload = runtime.metadata_result()
            if payload is not None and socket_enabled:
                if "icons" in payload:
                    multi_app_mode_icons = list(payload["icons"])
                send_to_socket(payload)

def check_config_values_changes():
    # Watch entries, not replaced inodes. Lock-held notifications still request a
    # re-read; generation coalescing never discards external configuration edits.
    roots = {Path(config_file_dir), install_dir}
    roots |= {root.resolve() for root in roots}
    config_roots = {Path(config_file_dir), Path(config_file_dir).resolve()}
    layout_dirs = {root / "layouts" for root in roots}
    skin_dirs = {root / "skins" for root in config_roots}
    watched = {}
    source_targets = set()
    mask = (IN_CLOSE_WRITE | IN_MOVED_TO | IN_MOVED_FROM | IN_CREATE | IN_DELETE |
            IN_DELETE_SELF | IN_MOVE_SELF | IN_IGNORED)

    class Handler(ProcessEvent):
        def process_IN_Q_OVERFLOW(self, event):
            runtime.request()

        def process_default(self, event):
            path = Path(event.pathname).absolute() if getattr(event, "pathname", None) else None
            name = getattr(event, "name", "")
            invalidated = event.mask & (IN_IGNORED | IN_DELETE_SELF | IN_MOVE_SELF)
            if invalidated:
                for watched_path, descriptor in tuple(watched.items()):
                    if descriptor == event.wd:
                        watched.pop(watched_path)
                if not event.mask & IN_IGNORED:
                    watch_manager.rm_watch(event.wd)
            relevant = bool(invalidated)
            if path:
                relevant |= name == CONFIG_FILE_NAME and path.parent in config_roots
                relevant |= path in roots or path in layout_dirs
                # Any skin file can be the selected skin's base.
                relevant |= path in skin_dirs or path.parent in skin_dirs
                relevant |= path in source_targets or path.resolve() in source_targets
                search_dirs = layout_dirs | {item.resolve() for item in layout_dirs}
                if path.parent in search_dirs:
                    selected = runtime.status()["requested"]["identifier"] or model
                    relevant |= name in (f"{selected}.json", f"{selected}.py")
            if relevant:
                runtime.request()

    def refresh_watches():
        nonlocal source_targets
        status = runtime.status()
        targets = {
            Path(identity["path"]).resolve()
            for identity in (status["requested"], status["applied"])
            if identity and identity.get("path")
        }
        identifier = status["requested"]["identifier"] or model
        try:
            targets.add(resolve_layout(identifier, config_file_dir, install_dir).path.resolve())
        except Exception:
            pass
        changed = targets != source_targets
        source_targets = targets
        directories = roots | layout_dirs | skin_dirs | {root.parent for root in roots}
        directories |= {target.parent for target in targets}
        desired = set()
        for directory in directories:
            directory = directory.resolve()
            # Watch the closest existing ancestor until a missing search/target
            # directory is created, then move coverage down to its actual parent.
            while not directory.is_dir() and directory != directory.parent:
                directory = directory.parent
            desired.add(str(directory))
        for path in tuple(watched):
            if path not in desired:
                watch_manager.rm_watch(watched.pop(path))
                changed = True
        for path in desired:
            if path not in watched:
                result = watch_manager.add_watch(path, mask)
                if result.get(path, -1) >= 0:
                    watched[path] = result[path]
                    changed = True
        return changed

    notifier = Notifier(watch_manager, Handler())
    try:
        refresh_watches()
        # Close the startup read/watch gap, without erasing an unchanged recovery
        # report merely because its invalid requested source still exists.
        observed = {"identifier": None, "path": None, "revision": None}
        settings_changed = True
        try:
            parser = read_config(config_file_dir)
            identifier = parser.get("main", "layout", fallback="").strip() or model
            observed["identifier"] = identifier
            settings_changed = parse_settings(parser) != runtime.current.prepared.settings
            source = resolve_layout(identifier, config_file_dir, install_dir)
            observed["path"] = str(source.path)
            observed["revision"] = revision_bytes(source.path.read_bytes())
        except Exception:
            pass
        if observed != runtime.status()["requested"] or settings_changed:
            runtime.request()
        while not stop_threads:
            if notifier.check_events(timeout=500):
                notifier.read_events()
                notifier.process_events()
            if refresh_watches():
                # New coverage can hide earlier creations in that directory.
                runtime.request()
    finally:
        notifier.stop()


def gsettingsGet(path, name):
    global gsettings_read_failed
    if gsettings_read_failed:
        return None
    try:
        return subprocess.check_output(['gsettings', 'get', path, name]).rstrip()
    except Exception as e:
        log.debug(e, exc_info=True)
        gsettings_read_failed = True
        return None



def resolve_coactivators(names, context):
    """One group of interchangeable keys per required name: X keycodes on X11, evdev codes on Wayland."""
    if not names:
        return frozenset()
    aliases = {
        "Shift": ("Shift_L", "Shift_R"), "Control": ("Control_L", "Control_R"), "Lock": ("Caps_Lock",),
        "Mod1": ("Alt_L", "Alt_R"), "Mod2": ("Num_Lock",), "Mod3": ("Caps_Lock",),
        "Mod4": ("Super_L", "Super_R"), "Mod5": ("ISO_Level3_Shift",), "NumLock": ("Num_Lock",),
        "LevelThree": ("ISO_Level3_Shift",), "LAlt": ("Alt_L",), "RAlt": ("Alt_R",),
        "RControl": ("Control_R",), "LControl": ("Control_L",), "ScrollLock": ("Scroll_Lock",),
        "LevelFive": ("ISO_Level5_Shift",), "Hyper": ("Hyper_L", "Hyper_R"),
    }
    mod_aliases = {"Alt": "Mod1", "Meta": "Mod4", "Super": "Mod4", "AltGr": "Mod5"}
    resolved = set()
    if display:
        indices = {"Shift": 0, "Lock": 1, "Control": 2, "Mod1": 3,
                   "Mod2": 4, "Mod3": 5, "Mod4": 6, "Mod5": 7}
        if context.get("x11_mapping") is not None:
            display.refresh_keyboard_mapping(context["x11_mapping"])
        mapping = display.get_modifier_mapping()
        for name in names:
            mod = mod_aliases.get(name, name)
            if mod in indices:
                keys = frozenset(code for code in mapping[indices[mod]] if code)
            else:
                keys = frozenset(code for symbol in aliases.get(mod, (mod,))
                                 for code, _ in display.keysym_to_keycodes(Xlib.XK.string_to_keysym(symbol)))
            if not keys:
                raise ValueError(f"Cannot resolve co-activator {name!r} in the X11 keymap")
            resolved.add(keys)
        return frozenset(resolved)
    state = context.get("keyboard_state")
    if state is None:
        raise ValueError("Wayland keymap is unavailable for configured co-activators")
    keymap = state.get_keymap()
    mod_names = {keymap.mod_get_name(index): index for index in range(keymap.num_mods())}
    requirements = {}
    for name in names:
        mod = mod_aliases.get(name, name)
        symbols = {xkb.keysym_from_name(symbol) for symbol in aliases.get(mod, (mod,))}
        requirements[name] = (mod_names.get(mod), symbols, set())
    check_mods = any(index is not None for index, _, _ in requirements.values())
    layout_index = context.get("layout_index")
    for keycode in keymap:
        if not 8 <= keycode < len(EV_KEY.codes) + 8:
            continue
        if check_mods:
            # Probe each key in isolation so lock and latch actions cannot affect the next key.
            clean = keymap.state_new()
            clean.update_key(keycode, xkb.KeyDirection.XKB_KEY_DOWN)
        count = keymap.num_layouts_for_key(keycode)
        layouts = (layout_index % count,) if count and layout_index is not None else range(count)
        symbols = {symbol for index in layouts for symbol in keymap.key_get_syms_by_level(keycode, index, 0)}
        for index, targets, keys in requirements.values():
            if (not targets.isdisjoint(symbols) or (index is not None and clean.mod_index_is_active(
                    index, xkb.StateComponent.XKB_STATE_MODS_EFFECTIVE))):
                keys.add(EV_KEY.codes[keycode - 8])
    for name, (_, _, keys) in requirements.items():
        if not keys:
            raise ValueError(f"Cannot resolve co-activator {name!r} in the Wayland keymap")
        resolved.add(frozenset(keys))
    return frozenset(resolved)


def listen_keyboard_events():
    global keyboard
    if keyboard is None:
        return
    try:
        with open('/dev/input/event' + str(keyboard), 'rb', buffering=0) as fd_k:
            os.set_blocking(fd_k.fileno(), False)
            d_k = Device(fd_k)
            keys = {code for code in d_k.evbits.get(EV_KEY, ()) if d_k.value[code]}
            runtime.submit("pressed_keys", frozenset(keys))
            with selectors.DefaultSelector() as selector:
                selector.register(fd_k, selectors.EVENT_READ)
                while not stop_threads:
                    if not selector.select(0.5):
                        continue
                    try:
                        for event in d_k.events():
                            if event.type == EV_KEY:
                                if event.value:
                                    keys.add(event.code)
                                else:
                                    keys.discard(event.code)
                    except device.EventsDroppedException:
                        for event in d_k.sync():
                            pass
                        keys = {code for code in d_k.evbits.get(EV_KEY, ()) if d_k.value[code]}
                    runtime.submit("pressed_keys", frozenset(keys))
    except Exception:
        log.exception("Keyboard listener failed")
        # Its last pressed keys are stale: co-activators are unknown from now on.
        keyboard = None


def window_was_changed(binary, title=None):
    runtime.submit_window(binary, title)


def check_window():
    while not stop_threads:
        window_was_changed(*active_window.query())
        sleep(0.5)


def start_window_source():
    """Choose one focused-window source; returns the thread target or None.

    Compositor IPC answers reliably, so it wins over AT-SPI, which omits some
    applications. Plasma 6 has no window query: a KWin script pushes changes
    to the driver's session-bus object instead, with Plasma 5's query and
    AT-SPI events as the fallbacks.
    """
    global desktop_bus, kwin_script
    if active_window.backends:
        return check_window
    if xdg_session_type == "wayland":
        script_path = kwin_script_path(os.environ)
        try:
            desktop_bus = DesktopBus(window_was_changed).start()
            if script_path is not None:
                kwin_script = KWinScript(desktop_bus, script_path)
                kwin_script.load()
                return None
        except Exception as error:
            log.debug("KWin script is unavailable: %s", error)
            kwin_script = None
            if desktop_bus is not None:
                desktop_bus.close()
                desktop_bus = None
        plasma5 = plasma5_backend(shutil.which("qdbus") or shutil.which("qdbus6") or shutil.which("qdbus-qt6"))
        if PYATSPI_AVAILABLE:
            try:
                pyatspi.Registry.getDesktop(0)
                return check_window_pyatspi
            except Exception:
                log.debug("AT-SPI desktop is unavailable", exc_info=True)
        if plasma5 is not None:
            active_window.backends.append(plasma5)
            active_window.failures[plasma5.name] = 0
    return check_window


def check_gnome_layout():
    previous = None
    while not stop_threads:
        try:
            current = read_gnome_input_source(gsettingsGet)
            if current is not None and current != previous:
                index, name = current
                runtime.submit_context(layout_index=index, layout_name=name,
                                       set_x11_layout=bool(previous and display))
                previous = current
        except Exception:
            log.debug("Cannot read GNOME keyboard layout", exc_info=True)
        sleep(0.5)


def cleanup():
    global stop_threads
    stop_threads = True
    if runtime is not None:
        try:
            finish_gesture(time(), cancelled=True)
        except Exception:
            log.exception("Cannot restore touchpad event delivery")
    if dialpad:
        try:
            deactivate_dialpad()
        except Exception:
            log.exception("Cannot deactivate DialPad")
    if status_server is not None:
        status_server.close()
    if kwin_script is not None:
        try:
            kwin_script.unload()
        except Exception:
            log.debug("Cannot unload the KWin script", exc_info=True)
    if desktop_bus is not None:
        desktop_bus.close()
    if runtime is not None:
        runtime.close()
    if passthrough is not None:
        stop_passthrough()
    fd_t.close()
    if display_wayland:
        display_wayland.disconnect()
    if display:
        try:
            display.close()
        except Exception:
            pass
    if xkb_conn is not None:
        xkb_conn.disconnect()
    if sock:
        sock.close()
    # The datagram endpoint belongs to the floating UI, not this sender.

threads = []
stop_threads = False
watch_manager = None


def wl_keyboard_keymap_handler(keyboard, format_, fd, size):
    global keymap_loaded
    try:
        with mmap.mmap(fd, size, prot=mmap.PROT_READ, flags=mmap.MAP_PRIVATE) as data:
            keymap = xkb.Context().keymap_new_from_buffer(data, length=size - 1)
        runtime.submit_context(keyboard_state=keymap.state_new())
        keymap_loaded = True
    finally:
        os.close(fd)

def wl_registry_handler(registry, id_, interface, version):
  log.debug(registry)
  log.debug(id_)
  log.debug(interface)
  log.debug(version)
  if interface == "wl_seat":
    seat = registry.bind(id_, WlSeat, version)
    keyboard = seat.get_keyboard()
    keyboard.dispatcher["keymap"] = wl_keyboard_keymap_handler

def load_keymap_listener_wayland():
    global stop_threads, display_wayland_var, display_wayland

    try:
        registry = display_wayland.get_registry()
        registry.dispatcher["global"] = wl_registry_handler
        display_wayland.dispatch(block=True)
        display_wayland.roundtrip()

        while not stop_threads and display_wayland.dispatch(block=True) != -1:
            pass
    except:
        log.exception("Wayland load keymap listener error. Exiting")
        os.kill(os.getpid(), signal.SIGUSR1)

def load_keymap_listener_x11():
    try:
        while not stop_threads:
            event = display.next_event()
            if event.type == Xlib.X.MappingNotify:
                if event.request == Xlib.X.MappingKeyboard:
                    runtime.submit_context(x11_mapping=event)
                elif event.request == Xlib.X.MappingModifier:
                    runtime.submit_context(x11_modifier_mapping=event)
    except Exception:
        if not stop_threads:
            log.exception("X11 keymap listener failed")
            os.kill(os.getpid(), signal.SIGUSR1)


def _extract_app_info(acc):
    try:
        app = acc.getApplication()
        app_name = app.name if app else None
        title = acc.name
        return app_name, title
    except Exception:
        return None, None

def on_window_activated(event):
    try:
        if event.detail1 == 1:
            binary, title = _extract_app_info(event.source)
            if binary or title:
                window_was_changed(binary, title)
    except Exception:
        log.debug("Cannot identify activated window", exc_info=True)
        
def check_window_pyatspi():
    pyatspi.Registry.registerEventListener(
        on_window_activated,
        "object:state-changed:active",
    )

    pyatspi.Registry.start()

try:
    init_socket()
    config = update_config(config_file_dir, {}, defaults_if_missing=CONFIG_DEFAULTS)
    settings = parse_settings(config)
    try:
        initial = prepare_loaded_layout(startup_loaded, settings)
    except Exception as error:
        # Compilation and measured geometry may fail after static source loading.
        startup_recovery_error = str(error)
        initial = prepare_loaded_layout(load_recovery(config_file_dir), settings)
    runtime = RuntimeOwner(prepare_requested_layout, prepare_virtual_device,
                           lambda loaded: save_recovery(config_file_dir, loaded),
                           publish_runtime_snapshot, device_bounds,
                           dispose_device=close_virtual_device)
    if os.environ.get("XDG_RUNTIME_DIR"):
        # Unsafe endpoints and duplicate owners are fatal, not silent fallbacks.
        status_server = StatusServer(config_file_dir, driver_status, control_request)
        status_server.start()
    else:
        log.warning("XDG_RUNTIME_DIR is unset; live layout status is unavailable")

    if xdg_session_type == "wayland":
        thread = threading.Thread(target=load_keymap_listener_wayland, daemon=True)
        threads.append(thread)
        thread.start()
        while not keymap_loaded:
            sleep(0.1)
    else:
        keymap_loaded = True
        thread = threading.Thread(target=load_keymap_listener_x11, daemon=True)
        threads.append(thread)
        thread.start()
    touchpad_send_events = TouchpadSendEvents(send_events_methods(
        os.environ, xdg_session_type, touchpad_name=touchpad_name, touchpad_event=touchpad))
    active_window = ActiveWindow(compositor_backends(
        os.environ, xdg_session_type, x11_query=x11_active_window if display else None))
    window_target = start_window_source()
    runtime.submit_window(*active_window.query())
    try:
        while not runtime.install_startup(initial, requested=startup_requested,
                                          recovery_error=startup_recovery_error):
            runtime.wakeup.drain()
    except Exception as error:
        if startup_recovery_error:
            raise
        startup_recovery_error = str(error)
        initial = prepare_loaded_layout(load_recovery(config_file_dir), settings)
        while not runtime.install_startup(initial, requested=startup_requested,
                                          recovery_error=startup_recovery_error):
            runtime.wakeup.drain()
    watch_manager = WatchManager()
    listeners = [listen_keyboard_events, check_config_values_changes]
    if uses_gnome_input_sources(os.environ):
        listeners.append(check_gnome_layout)
    for target in listeners:
        thread = threading.Thread(target=target, daemon=True)
        threads.append(thread)
        thread.start()

    if window_target is not None:
        thread = threading.Thread(target=window_target, daemon=True)
        threads.append(thread)
        thread.start()
    try:
        passthrough = TouchpadPassthrough.create(d_t)
        if passthrough is None:
            log.info("The touchpad has no multitouch slots; touches on the dial may move the pointer")
    except Exception:
        log.warning("Cannot clone the touchpad; touches on the dial may move the pointer",
                    exc_info=True)
    listen_touchpad_events()
except Exception:
    log.exception("DialPad runtime failed")
finally:
    cleanup()
    log.info("Exiting")
# A stop request (SIGTERM) leaves above through SystemExit(0); anything that
# gets here failed, and the service restarts on failure.
sys.exit(1)
