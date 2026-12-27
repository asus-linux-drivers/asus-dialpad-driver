#!/usr/bin/env python3

import logging
import os
import importlib
import sys
import tempfile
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
from pyinotify import WatchManager, IN_CLOSE_WRITE, IN_IGNORED, IN_MOVED_TO
# https://github.com/asus-linux-drivers/asus-dialpad-driver/issues/44
try:
    from pyinotify import ThreadedNotifier as Notifier
except:
    from pyinotify import AsyncNotifier as Notifier
from typing import Optional
import re
import math
import subprocess
import configparser
import ast
import signal
import mmap
import fcntl
import shutil
import glob
import socket
import json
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

GIO_AVAILABLE = False
try:
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    GIO_AVAILABLE = True
except:
    pass

QDBUS = shutil.which("qdbus") or shutil.which("qdbus6") or shutil.which("qdbus-qt6")

# Logging setup
logging.basicConfig(
    format='%(asctime)s %(levelname)s %(message)s',
    level=os.environ.get('LOG', 'INFO')
)
log = logging.getLogger('asus-dialpad-driver')
if SYSTEMD_JOURNAL_AVAILABLE:
    log.addHandler(JournalHandler())

# SIGTERM (systemctl stop, kill) -> SystemExit so the finally block around
# the main loop runs cleanup() (re-enables the touchpad, unloads KWin script)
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
keyboard_state = None
display_wayland_var = None
keymap_loaded = False
listening_touchpad_events_started = False
active_modifiers = set()
modifiers = set()
coactivator_modifiers = set()
activation_lock = threading.Lock()
multi_app_mode = None
multi_app_mode_titles = None
multi_app_mode_icons = None
app_specific_shortcuts = {}
app_name = None
coactivator_keys = None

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

# DialPad layout model
model = None
if len(sys.argv) > 1:
    model = sys.argv[1]
# When is layout not given or is given empty -> detect it
layouts_dir = "layouts"
available_layouts = sorted(
    os.path.splitext(f)[0]
    for f in os.listdir(layouts_dir)
    if f.endswith(".py")
)
if not model:
    try:
        from layout_detection import detect_layout
        model = detect_layout(os.path.dirname(os.path.realpath(__file__)))
    except Exception:
        log.exception("Automatic detection of DialPad layout failed.")
    if not model:
        log.error(
            "DialPad layout could not be detected automatically. "
            "Pass the layout name as the first argument. "
            "Available layouts: %s",
            ", ".join(available_layouts)
        )
        sys.exit(1)
    log.info('Detected DialPad layout %s', model)
try:
    model_layout = importlib.import_module('layouts.' + model)
except:
    log.error(
        f"DialPad layout *.py from dir '{layouts_dir}' is required as first argument. "
        f"Re-run install script or add missing first argument. "
        f"Available layouts: {', '.join(available_layouts)}"
    )
    sys.exit(1)

# Config file dir
config_file_dir = ""
if len(sys.argv) > 2:
    config_file_dir = sys.argv[2]
# When is config dir not given or is given empty -> use the default one in home of the user
if config_file_dir == "":
    config_home = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    config_file_dir = os.path.join(config_home, "asus-dialpad-driver")
# inotify needs an existing folder
try:
    os.makedirs(config_file_dir, exist_ok=True)
except OSError:
    log.exception("Directory for config file %s could not be created.", config_file_dir)
    sys.exit(1)

# Layout
circle_diameter = getattr(model_layout, "circle_diameter", 0)
center_button_diameter = getattr(model_layout, "center_button_diameter", 0)
circle_center_x = getattr(model_layout, "circle_center_x", 0)
circle_center_y = getattr(model_layout, "circle_center_y", 0)
top_right_icon_width = getattr(model_layout, "top_right_icon_width", 0)
top_right_icon_height = getattr(model_layout, "top_right_icon_height", 0)

# App-specific configuration (add more mappings as needed)
app_shortcuts = getattr(model_layout, "app_shortcuts", {})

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
        lines = f.readlines()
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

            # Look for the keyboard
            if keyboard_detected == 0 and ("Name=\"AT Translated Set 2 keyboard" in line or (("Name=\"ASUE" in line or "Name=\"Asus" in line or "Name=\"ASUP" in line or "Name=\"ASUF" in line) and "Keyboard" in line)):
                keyboard_detected = 1
                log.info(
                    'Detecting keyboard from string: \"%s\"', line.strip())

            # We look for keyboard
            if keyboard_detected == 1 and "H: " in line:
                keyboard = line.split("event")[1]
                keyboard = keyboard.split(" ")[0]
                keyboard_detected = 2
                log.info('Set keyboard id %s from %s', keyboard, line.strip())

              # Do not stop looking if touchpad and keyboard have been found
            # because more drivers can be installed
            # https://github.com/mohamed-badaoui/asus-touchpad-numpad-driver/issues/87
            # https://github.com/asus-linux-drivers/asus-numberpad-driver/issues/95
            #if touchpad_detected == 2 and keyboard_detected == 2:
            #    break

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

config_file_path = os.path.join(config_file_dir, CONFIG_FILE_NAME)
config = configparser.ConfigParser()
config_lock = threading.Lock()

# Start monitoring the touchpad
fd_t = open('/dev/input/event' + str(touchpad), 'rb')
d_t = Device(fd_t)

# Get touchpad dimensions
abs_x = d_t.absinfo[EV_ABS.ABS_X]
abs_y = d_t.absinfo[EV_ABS.ABS_Y]
min_x, max_x = abs_x.minimum, abs_x.maximum
min_y, max_y = abs_y.minimum, abs_y.maximum
log.info('Touchpad min-max: x %d-%d, y %d-%d', min_x, max_x, min_y, max_y)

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

def parse_value_from_config(value):
    if value == '0':
        return False
    elif value == '1':
        return True
    else:
        return value

def parse_value_to_config(value):
    if value == True:
        return '1'
    elif value == False:
        return '0'
    else:
        return str(value)

def config_save():
    global config_file_dir, config_file_path

    try:
        with open(config_file_path, 'w') as configFile:
            config.write(configFile)
            log.debug('Writting to config file: \"%s\"', configFile)
    except:
        log.error('Error during writting to config file: \"%s\"', config_file_path)
        pass

def config_set(key, value, no_save=False, already_has_lock=False):
    global config, config_file_dir, config_lock

    if not already_has_lock:
        #log.debug("config_set: config_lock.acquire will be called")
        config_lock.acquire()
        #log.debug("config_set: config_lock.acquire called succesfully")

    config.set(CONFIG_SECTION, key, parse_value_to_config(value))
    log.info('Setting up for config file key: \"%s\" with value: \"%s\"', key, value)

    if not no_save:
        config_save()

    if not already_has_lock:
        # because inotify (deadlock)
        sleep(0.1)
        config_lock.release()

    return value

# methods for read & write from config file
def config_get(key, key_default):
    try:
        value = config.get(CONFIG_SECTION, key)
        parsed_value = parse_value_from_config(value)
        return parsed_value
    except:
        config.set(CONFIG_SECTION, key, parse_value_to_config(key_default))
        return key_default

def read_config_file():
    global config, config_file_path

    try:
        if not config.has_section(CONFIG_SECTION):
            config.add_section(CONFIG_SECTION)

        config.read(config_file_path)
    except:
        pass

def is_multifunction(app_config):

    standard_keys = {"center", "clockwise", "counterclockwise"}

    non_standard_keys = []
    non_standard_keys_icons = []

    for key, value in app_config.items():
        if key in standard_keys:
            continue

        non_standard_keys.append(key)

        if isinstance(value, dict):
            icon = value.get("icon")
            if icon:
                non_standard_keys_icons.append(icon)
            icons = None
            try:
                icons = value.get("icons")
            except:
                pass
            if icons:
                value_command = value.get("value")
                if value_command:
                    value_command_output = get_current_value(value)
                    # unknown value (e.g. the command is not available on this system) -> no icon
                    icon = icons.get(value_command_output)
                    non_standard_keys_icons.append(icon)

    return bool(len(non_standard_keys)), non_standard_keys, non_standard_keys_icons

def load_evdev_keys_for_coactivator_modifiers(coactivator_keys):
    global coactivator_modifiers

    if not coactivator_keys:
        return

    coactivator_modifiers.clear()
    for coactivator_key_name in coactivator_keys:

        coactivator_keysym_name = mod_name_to_specific_keysym_name(coactivator_key_name)
        coactivator_evdev_key = get_keysym_name_associated_to_evdev_key_reflecting_current_layout()[coactivator_keysym_name]
        coactivator_modifiers.add(coactivator_evdev_key)

    log.debug("Loaded co-activator modifiers succesfully")

def load_all_config_values():
    global config
    global disable_due_inactivity_time
    global touchpad_disables_dialpad
    global activation_time
    global config_lock
    global slices_minimum_count
    global default_treshold
    global suppress_app_specifics_shortcuts
    global coactivator_keys
    global socket_enabled
    global multi_app_mode_titles
    global multi_app_mode_icons
    global socket_send_progress_above_treshold

    #log.debug("load_all_config_values: config_lock.acquire will be called")
    config_lock.acquire()
    #log.debug("load_all_config_values: config_lock.acquire called succesfully")

    read_config_file()

    disable_due_inactivity_time = float(config_get(CONFIG_DISABLE_DUE_INACTIVITY_TIME, CONFIG_DISABLE_DUE_INACTIVITY_TIME_DEFAULT))
    touchpad_disables_dialpad = config_get(CONFIG_TOUCHPAD_DISABLES_DIALPAD, CONFIG_TOUCHPAD_DISABLES_DIALPAD_DEFAULT)
    activation_time = float(config_get(CONFIG_ACTIVATION_TIME, CONFIG_ACTIVATION_TIME_DEFAULT))
    enabled = config_get(CONFIG_ENABLED, CONFIG_ENABLED_DEFAULT)
    slices_minimum_count = int(config_get(CONFIG_SLICES_MINIMUM_COUNT, CONFIG_SLICES_MINIMUM_COUNT_DEFAULT))
    default_treshold = int(config_get(CONFIG_DEFAULT_TRESHOLD, CONFIG_DEFAULT_TRESHOLD_DEFAULT))
    suppress_app_specifics_shortcuts = int(config_get(CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS, CONFIG_SUPPRESS_APP_SPECIFICS_SHORTCUTS_DEFAULT))

    coactivator_keys = config_get(CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY, CONFIG_TOP_RIGHT_ICON_COACTIVATOR_KEY_DEFAULT).strip().split()

    load_evdev_keys_for_coactivator_modifiers(coactivator_keys)

    socket_enabled = config_get(CONFIG_SOCKET_ENABLED, CONFIG_SOCKET_ENABLED_DEFAULT)
    socket_send_progress_above_treshold = int(config_get(CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD, CONFIG_SOCKET_SEND_PROGRESS_ABOVE_TRESHOLD_DEFAULT))

    multi_app_mode_titles = pad_to_minimum(multi_app_mode_titles, slices_minimum_count)
    multi_app_mode_icons = pad_to_minimum(multi_app_mode_icons, slices_minimum_count)

    config_lock.release()

    if enabled is not dialpad:
        toggle_top_right_icon(dialpad)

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

def initialize_virtual_device():
    global udev, dev, modifiers

    try:
        # create the virtual device
        dev = Device()
        dev.name = touchpad_name.split(" ")[0] + " " + touchpad_name.split(" ")[1] + " DialPad"

        # aggregate all shortcuts to enable
        shortcuts_to_enable = {}

        shortcuts_to_enable = app_shortcuts

        def process_config(config):
            if not isinstance(config, dict):
                return

            field = config.get("key")
            if field is None:
                return

            # single key
            if isEvent(field):
                enable_key(field)
            # list of keys (EV_KEY or EV_REL)
            elif isEventList(field):
                for k in field:
                    enable_key(k)
            # otherwise treat as character
            else:
                set_evdev_key_for_char(field, '')

            # add modifier if present
            mod = config.get("modifier")
            if mod is not None:
                modifiers.add(mod)

        # enable all keys from the aggregated configuration
        for shortcuts in shortcuts_to_enable.values():
            for action, configs in shortcuts.items():
                if isinstance(configs, dict):
                    for sublist in configs.values():
                        if not isinstance(sublist, list):
                            sublist = [sublist]
                        for config in sublist:
                            process_config(config)
                else:
                    if not isinstance(configs, list):
                        configs = [configs]
                    for config in configs:
                        process_config(config)

        # Advertise pointer capabilities (never emitted) so udev tags the device
        # ID_INPUT_MOUSE. Without them a device with only keys + REL_WHEEL is tagged
        # ID_INPUT_KEY only and libinput (KDE/GNOME Wayland) drops its scroll events.
        enable_key([EV_REL.REL_X, EV_REL.REL_Y, EV_KEY.BTN_LEFT])

        # create the uinput device
        udev = dev.create_uinput_device()
        log.info("Virtual device initialized successfully.")

        sleep(0.5)

    except Exception as e:
        log.error(f"Error initializing virtual device: {e}")
        sys.exit(1)

def get_active_window_gnome_wayland_title():
    global gnome_failure_count, gnome_max_failure_count

    if gnome_failure_count >= gnome_max_failure_count:
        return None

    try:
        session_bus = dbus.SessionBus()
        shell = session_bus.get_object('org.gnome.Shell', '/org/gnome/Shell')
        active_window = shell.Get('org.gnome.Shell', 'focusWindow')
        return active_window.get('title', None)
    except Exception as e:
        gnome_failure_count += 1
        log.debug("GNOME window title fetch failed (%d/%d): %s", gnome_failure_count, gnome_max_failure_count, e)
        return None

def binary_from_pid(pid):
    try:
        return os.readlink(f"/proc/{pid}/exe")
    except Exception:
        return None
    
def get_active_window_info_x11():
    try:
        root = display.screen().root
        window_id = root.get_full_property(
            display.intern_atom('_NET_ACTIVE_WINDOW'),
            Xlib.X.AnyPropertyType
        ).value[0]

        window = display.create_resource_object('window', window_id)

        # title
        window_name = window.get_full_property(
            display.intern_atom('_NET_WM_NAME'),
            Xlib.X.AnyPropertyType
        )
        title = window_name.value.decode() if window_name else None

        # pid -> elf
        pid_prop = window.get_full_property(
            display.intern_atom('_NET_WM_PID'),
            Xlib.X.AnyPropertyType
        )
        binary = binary_from_pid(pid_prop.value[0]) if pid_prop else None

        return binary, title

    except Exception as e:
        log.debug("Error retrieving active window info (X11): %s", e)
        return None, None

gsettings_failure_count = 0
gsettings_max_failure_count = 1

qdbus_failure_count = 0
qdbus_max_failure_count = 1

# The KDE active window lookup has its own counter: when it fails it must not
# also disable qdbusSetTouchpadEnabled() (touchpad off while using the DialPad)
kde_window_failure_count = 0
kde_window_max_failure_count = 1

if QDBUS is None:
    qdbus_failure_count = qdbus_max_failure_count

gnome_failure_count = 0
gnome_max_failure_count = 1

xinput_failure_count = 0
xinput_max_failure_count = 1

synclient_status_failure_count = 0
synclient_status_max_failure_count = 1

niri_failure_count = 0
niri_max_failure_count = 1

sway_failure_count = 0
sway_max_failure_count = 1

hyprland_failure_count = 0
hyprland_max_failure_count = 1

# KDE Plasma 6 removed org.kde.KWin.activeWindow from D-Bus, so the active
# window is tracked by a small KWin script instead: the driver owns a name on
# the session bus and the script calls its Update() method whenever the active
# window (or its caption) changes. The qdbus lookup stays as fallback (Plasma 5).
KWIN_TRACKER_BUS_NAME = "org.asuslinux.DialPadDriver"
KWIN_TRACKER_OBJECT_PATH = "/ActiveWindow"
KWIN_TRACKER_INTERFACE = "org.asuslinux.DialPadDriver.ActiveWindow"
KWIN_TRACKER_PLUGIN_NAME = "asus-dialpad-driver-active-window"

KWIN_TRACKER_INTROSPECTION_XML = f"""
<node>
  <interface name="{KWIN_TRACKER_INTERFACE}">
    <method name="Update">
      <arg type="s" name="caption" direction="in"/>
      <arg type="s" name="pid" direction="in"/>
      <arg type="s" name="resource_class" direction="in"/>
    </method>
  </interface>
</node>
"""

# all values are sent as strings because callDBus marshals JS numbers as doubles
KWIN_TRACKER_SCRIPT = f"""
const SVC = "{KWIN_TRACKER_BUS_NAME}", PATH = "{KWIN_TRACKER_OBJECT_PATH}", IFACE = "{KWIN_TRACKER_INTERFACE}";
let current = null;
function report() {{
    const w = current;
    callDBus(SVC, PATH, IFACE, "Update",
             w ? String(w.caption || "") : "",
             w ? String(w.pid || 0) : "0",
             w ? String(w.resourceClass || "") : "");
}}
function onActivated(w) {{
    if (current) {{
        try {{ current.captionChanged.disconnect(report); }} catch (e) {{}}
    }}
    current = w;
    if (w) {{
        w.captionChanged.connect(report);
    }}
    report();
}}
workspace.windowActivated.connect(onActivated);
onActivated(workspace.activeWindow);
"""


class KWinActiveWindowTracker:

    def __init__(self):
        self.caption = None
        self.pid = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._ok = False
        self._loop = None
        self._context = None
        self._conn = None
        self._name_id = 0
        self._registration_id = 0
        self._script_path = None

    def start(self, timeout=3.0):
        if not GIO_AVAILABLE:
            log.debug("KWin active window tracker: PyGObject (Gio) is not available")
            return False
        t = threading.Thread(target=self._run, daemon=True)
        t.start()
        self._ready.wait(timeout)
        return self._ok

    def stop(self):
        if not self._conn:
            return
        try:
            self._call_kwin("unloadScript", GLib.Variant("(s)", (KWIN_TRACKER_PLUGIN_NAME,)))
        except Exception as e:
            log.debug("KWin active window tracker: unloading of script failed: %s", e)
        if self._script_path:
            try:
                os.unlink(self._script_path)
            except OSError:
                pass
        if self._loop:
            self._context.invoke_full(GLib.PRIORITY_DEFAULT, self._shutdown_in_loop)

    def get(self):
        with self._lock:
            return self.pid, self.caption

    def _run(self):
        self._context = GLib.MainContext.new()
        self._context.push_thread_default()
        try:
            self._loop = GLib.MainLoop.new(self._context, False)
            self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)

            kwin_present = self._conn.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "NameHasOwner", GLib.Variant("(s)", ("org.kde.KWin",)), GLib.VariantType("(b)"),
                Gio.DBusCallFlags.NONE, 1000, None
            ).unpack()[0]
            if not kwin_present:
                log.debug("KWin active window tracker: org.kde.KWin is not on the session bus")
                self._ready.set()
                return

            node = Gio.DBusNodeInfo.new_for_xml(KWIN_TRACKER_INTROSPECTION_XML)
            self._registration_id = self._conn.register_object(
                KWIN_TRACKER_OBJECT_PATH, node.interfaces[0], self._on_method_call, None, None
            )
            self._name_id = Gio.bus_own_name_on_connection(
                self._conn, KWIN_TRACKER_BUS_NAME,
                Gio.BusNameOwnerFlags.REPLACE | Gio.BusNameOwnerFlags.ALLOW_REPLACEMENT,
                None, None
            )

            self._load_kwin_script()
            self._ok = True
            log.info("KWin active window tracker started")
        except Exception as e:
            log.debug("KWin active window tracker failed to start: %s", e, exc_info=True)
            self._ready.set()
            return

        self._ready.set()
        self._loop.run()
        self._context.pop_thread_default()

    def _call_kwin(self, method, params, path="/Scripting", interface="org.kde.kwin.Scripting"):
        return self._conn.call_sync(
            "org.kde.KWin", path, interface, method, params, None, Gio.DBusCallFlags.NONE, 2000, None
        )

    def _load_kwin_script(self):
        runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
        if runtime_dir:
            # user-private dir, a fixed name does not pile up after crashes
            self._script_path = os.path.join(runtime_dir, KWIN_TRACKER_PLUGIN_NAME + ".js")
            with open(self._script_path, "w") as f:
                f.write(KWIN_TRACKER_SCRIPT)
        else:
            fd, self._script_path = tempfile.mkstemp(prefix=KWIN_TRACKER_PLUGIN_NAME + "-", suffix=".js")
            with os.fdopen(fd, "w") as f:
                f.write(KWIN_TRACKER_SCRIPT)

        # a previous instance may have left its script loaded
        self._call_kwin("unloadScript", GLib.Variant("(s)", (KWIN_TRACKER_PLUGIN_NAME,)))
        script_id = self._call_kwin(
            "loadScript", GLib.Variant("(ss)", (self._script_path, KWIN_TRACKER_PLUGIN_NAME))
        ).unpack()[0]
        if script_id < 0:
            raise RuntimeError("KWin refused to load script " + self._script_path)

        try:
            self._call_kwin("run", None, path=f"/Scripting/Script{script_id}", interface="org.kde.kwin.Script")
        except Exception:
            # start() runs every loaded script which is not running yet
            self._call_kwin("start", None)

    def _on_method_call(self, conn, sender, path, interface, method, params, invocation):
        if method != "Update":
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method)
            return
        caption, pid, resource_class = params.unpack()
        try:
            pid = int(float(pid))
        except ValueError:
            pid = 0
        with self._lock:
            self.caption = caption or None
            self.pid = pid or None
        log.debug("Active window: pid=%s class=%s caption=%s", pid, resource_class, caption)
        invocation.return_value(None)

    def _shutdown_in_loop(self):
        if self._name_id:
            Gio.bus_unown_name(self._name_id)
            self._name_id = 0
        if self._registration_id:
            self._conn.unregister_object(self._registration_id)
            self._registration_id = 0
        self._loop.quit()
        return False


kwin_tracker = None
kwin_tracker_failed = False

def get_active_window_info_kde_wayland():
    global kde_window_failure_count, kde_window_max_failure_count, kwin_tracker, kwin_tracker_failed

    if kwin_tracker is None and not kwin_tracker_failed:
        tracker = KWinActiveWindowTracker()
        if tracker.start():
            kwin_tracker = tracker
        else:
            kwin_tracker_failed = True

    if kwin_tracker is not None:
        pid, caption = kwin_tracker.get()
        return (binary_from_pid(pid) if pid else None), caption

    if QDBUS is None or kde_window_failure_count >= kde_window_max_failure_count:
        return None, None

    try:
        win_id = subprocess.check_output([
            QDBUS, 'org.kde.KWin', '/KWin', 'org.kde.KWin.activeWindow'
        ]).decode().strip()

        title = subprocess.check_output([
            QDBUS, 'org.kde.KWin',
            f'/org/kde/KWin/Window/{win_id}',
            'org.kde.KWin.Window.caption'
        ]).decode().strip()

        pid = subprocess.check_output([
            QDBUS, 'org.kde.KWin',
            f'/org/kde/KWin/Window/{win_id}',
            'org.kde.KWin.Window.pid'
        ]).decode().strip()

        binary = binary_from_pid(pid)

        return binary, title

    except Exception as e:
        kde_window_failure_count += 1
        log.debug(
            "KDE Wayland window fetch failed (%d/%d): %s",
            kde_window_failure_count,
            kde_window_max_failure_count,
            e
        )
        return None, None

def get_active_window_info_gnome_wayland():
    title = get_active_window_gnome_wayland_title()
    return None, title

def get_active_window_info_niri():
    global niri_failure_count, niri_max_failure_count

    if niri_failure_count >= niri_max_failure_count:
        return None, None

    try:
        out = subprocess.check_output(
            ['niri', 'msg', '--json', 'focused-window'],
            stderr=subprocess.DEVNULL
        ).decode().strip()
        win = json.loads(out)
        title = win.get('title')
        pid = win.get('pid')
        binary = binary_from_pid(pid) if pid else None
        return binary, title
    except Exception as e:
        niri_failure_count += 1
        log.debug("niri window fetch failed (%d/%d): %s", niri_failure_count, niri_max_failure_count, e)
        return None, None

def get_active_window_info_sway():
    global sway_failure_count, sway_max_failure_count

    if sway_failure_count >= sway_max_failure_count:
        return None, None

    try:
        out = subprocess.check_output(
            ['swaymsg', '-t', 'get_tree'],
            stderr=subprocess.DEVNULL
        ).decode().strip()
        tree = json.loads(out)

        def find_focused(node):
            if node.get('focused'):
                return node
            for child in node.get('nodes', []) + node.get('floating_nodes', []):
                result = find_focused(child)
                if result:
                    return result
            return None

        focused = find_focused(tree)
        if focused:
            title = focused.get('name')
            pid = focused.get('pid')
            binary = binary_from_pid(pid) if pid else None
            return binary, title
        return None, None
    except Exception as e:
        sway_failure_count += 1
        log.debug("sway window fetch failed (%d/%d): %s", sway_failure_count, sway_max_failure_count, e)
        return None, None

def get_active_window_info_hyprland():
    global hyprland_failure_count, hyprland_max_failure_count

    if hyprland_failure_count >= hyprland_max_failure_count:
        return None, None

    try:
        out = subprocess.check_output(
            ['hyprctl', 'activewindow', '-j'],
            stderr=subprocess.DEVNULL
        ).decode().strip()
        win = json.loads(out)
        title = win.get('title')
        pid = win.get('pid')
        binary = binary_from_pid(pid) if pid else None
        return binary, title
    except Exception as e:
        hyprland_failure_count += 1
        log.debug("Hyprland window fetch failed (%d/%d): %s", hyprland_failure_count, hyprland_max_failure_count, e)
        return None, None

def get_active_window_title():

    if xdg_session_type == "x11" and display:
        binary, title = get_active_window_info_x11()
        if binary or title:
            return binary, title
    else:
        binary, title = get_active_window_info_kde_wayland()
        if binary or title:
            return binary, title

        binary, title = get_active_window_info_gnome_wayland()
        if title:
            return binary, title

        binary, title = get_active_window_info_niri()
        if binary or title:
            return binary, title

        binary, title = get_active_window_info_sway()
        if binary or title:
            return binary, title

        binary, title = get_active_window_info_hyprland()
        if binary or title:
            return binary, title

    log.debug("Unsupported session type or display not connected.")

    return None, None

def get_appropriate_app_name_and_shortcuts(window_binary, window_title):

    app_name = None

    # 1. window_binary (exact match)
    if window_binary:
        binary_lower = window_binary.lower()
        app_name = next(
            (app for app in app_shortcuts if app in binary_lower),
            None
        )
    # 2. window_title (may be only part of)
    if not app_name:
        app_name = next((app for app in app_shortcuts if app in window_title.lower()), None) if window_title else None

    # 3. not a specific app -> 'none' shortcuts block
    if not app_name:
        app_name = "none"

    shortcuts = app_shortcuts.get(app_name, app_shortcuts["none"])

    return app_name, shortcuts

def emulate_shortcuts(app_shortcuts, touch_input, event_code, active_modifiers, duration_held=0):
    global suppress_app_specifics_shortcuts

    matched_shortcuts = app_shortcuts.get(touch_input, [])
    if not isinstance(matched_shortcuts, list):
        matched_shortcuts = [matched_shortcuts]

    prioritized_shortcuts = sorted(matched_shortcuts, key=lambda s: "modifier" not in s)

    for shortcut in prioritized_shortcuts:
        key_code = None
        try:
            key_code = shortcut["key"]
        except:
            pass
        key_value = None
        try:
            key_value = shortcut["value"]
        except:
            pass
        command = None
        try:
            command = shortcut["command"]
        except:
            pass
        trigger_mode = shortcut.get("trigger", "release")
        modifier = shortcut.get("modifier")
        required_duration = shortcut.get("duration", 0)  # Default to 0 (immediate)

        # Ensure correct modifiers
        if (modifier and modifier in active_modifiers) or (not modifier and not active_modifiers):
            if duration_held is None or duration_held >= required_duration:
                if (trigger_mode == "immediate" and event_code) or\
                    (trigger_mode == "release" and not event_code) or\
                    (touch_input == "center"):

                    if key_code:
                        send_key_event(key_code, key_value)
                    if command:
                        execute_command(command)    

                    log.info(f"Executed shortcut: {key_code} with value {key_value} with modifier {modifier} (Held for {duration_held:.2f}s)")
                    return shortcut # Stop after first valid shortcut
            else:
                #log.info(trigger_mode)
                #log.info(event_code)
                if (trigger_mode == "immediate" and event_code) or (trigger_mode == "release" and not event_code):
                    log.info(f"Shortcut {key_code} with value {key_value} requires {required_duration}s, but was held for {duration_held:.2f}s")

    return None

def send_key_event(key_code, key_value):
    global udev

    if not udev:
        log.error("Virtual device is not initialized. Cannot send key events.")
        return

    try:
        if isinstance(key_code, list):
            if key_code and key_value:
                for c, v in zip(key_code, key_value):
                    if c.type == EV_REL:
                        udev.send_events([
                            InputEvent(c, v),
                            InputEvent(EV_SYN.SYN_REPORT, 0)
                        ])
            elif key_code:
                for c in key_code:
                    if c.type == EV_KEY:
                        udev.send_events([
                            InputEvent(c, 1),
                            InputEvent(EV_SYN.SYN_REPORT, 0)
                        ])
                for c in key_code:
                    if c.type == EV_KEY:
                        udev.send_events([
                            InputEvent(c, 0),
                            InputEvent(EV_SYN.SYN_REPORT, 0)
                        ])
        else:
            udev.send_events([
                InputEvent(key_code, 1),
                InputEvent(EV_SYN.SYN_REPORT, 0)
            ])
            udev.send_events([
                InputEvent(key_code, 0),
                InputEvent(EV_SYN.SYN_REPORT, 0)
         ])

        log.info(f"Sent key {key_code, key_value}")

    except Exception as e:
        log.error(f"Error sending key event: {e}")

def activate_dialpad():
    global dialpad, multi_app_mode_titles, multi_app_mode_icons

    # unlock
    send_value_to_touchpad("0x60")
    # activate
    send_value_to_touchpad("0x01")

    config_set(CONFIG_ENABLED, True)

    #set_touchpad_prop_tap_to_click(false)

    dialpad = True

    if socket_enabled:
        send_to_socket({CONFIG_ENABLED: dialpad})

        if multi_app_mode:
            send_to_socket({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons, "title": None})

def deactivate_dialpad():
    global dialpad

    # lock
    send_value_to_touchpad("0x61")
    # deactivate
    send_value_to_touchpad("0x00")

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

def handle_rotation(direction):
    """
    Handle rotation events based on the detected direction.
    :param direction: "clockwise" or "counterclockwise"
    """
    log.info(f"Handling rotation: {direction}")
    if direction == "clockwise":
        # Example: Increase volume
        log.info("Volume up triggered")
        send_key_event(EV_KEY.KEY_VOLUMEUP)  # Replace with your specific action
    elif direction == "counterclockwise":
        # Example: Decrease volume
        log.info("Volume down triggered")
        send_key_event(EV_KEY.KEY_VOLUMEDOWN)  # Replace with your specific action

def is_pressed_touchpad_top_right_icon():
    global top_right_icon_width, top_right_icon_height, abs_mt_slot_x_values, abs_mt_slot_y_values, abs_mt_slot_value, maxx

    if abs_mt_slot_x_values[abs_mt_slot_value] >= maxx - top_right_icon_width and\
        abs_mt_slot_y_values[abs_mt_slot_value] >= 0 and abs_mt_slot_y_values[abs_mt_slot_value] <= top_right_icon_height:
            return True

    return False

def check_dialpad_automatical_disable_or_idle_due_inactivity():
    global disable_due_inactivity_time, last_event_time, dialpad, stop_threads

    while not stop_threads:

        if\
            disable_due_inactivity_time and\
            dialpad and\
            last_event_time != 0 and\
            time() > disable_due_inactivity_time + last_event_time:

            deactivate_dialpad()
            log.info("DialPad deactivated")

        sleep(1)

def qdbusSet(cmd):
    global qdbus_failure_count, qdbus_max_failure_count

    if qdbus_failure_count < qdbus_max_failure_count:
        try:
            sudo_user = os.environ.get('SUDO_USER')

            if sudo_user is not None:
                final_cmd = ['runuser', '-u', sudo_user] + cmd
            else:
                final_cmd = cmd

            log.debug(final_cmd)
            ret = subprocess.call(final_cmd)

            if ret != 0:
                raise subprocess.CalledProcessError(ret, final_cmd)

        except Exception as e:
            log.debug(e, exc_info=True)
            qdbus_failure_count+=1
    else:
        log.debug('Qdbus failed more then: \"%s\" so is not try anymore', qdbus_max_failure_count)

def qdbusSetTouchpadEnabled(value):
    cmd = [
        QDBUS,
        'org.kde.KWin',
        f'/org/kde/KWin/InputDevice/event{touchpad}',
        'org.freedesktop.DBus.Properties.Set',
        'org.kde.KWin.InputDevice',
        'enabled',
        str(bool(value)).lower()
    ]
    qdbusSet(cmd)

def gsettingsSet(path, name, value):
    global gsettings_failure_count, gsettings_max_failure_count

    if gsettings_failure_count < gsettings_max_failure_count:
        try:
            sudo_user = os.environ.get('SUDO_USER')
            if sudo_user is not None:
                cmd = ['runuser', '-u', sudo_user, 'gsettings', 'set', path, name, str(value)]
            else:
                cmd = ['gsettings', 'set', path, name, str(value)]

            log.debug(cmd)
            ret = subprocess.call(cmd)
            if ret != 0:
                raise subprocess.CalledProcessError(ret, cmd)
        except Exception as e:
            log.debug(e, exc_info=True)
            gsettings_failure_count+=1
    else:
        log.debug('Gsettings failed more than: "%s" so is not trying anymore', gsettings_max_failure_count)

def gsettingsSetTouchpadSendEvents(value):
    gsettingsSet('org.gnome.desktop.peripherals.touchpad', 'send-events', 'enabled' if value else 'disabled')

def set_touchpad_prop_send_events(value):
    global touchpad_name, gsettings_failure_count, gsettings_max_failure_count, qdbus_max_failure_count, qdbus_failure_count, xinput_failure_count, xinput_max_failure_count, synclient_status_failure_count, synclient_status_max_failure_count

    # 1. priority - gsettings (gnome) or qdbus (kde)
    if gsettings_failure_count < gsettings_max_failure_count:
        gsettingsSetTouchpadSendEvents(value)
    if qdbus_failure_count < qdbus_max_failure_count:
        qdbusSetTouchpadEnabled(value)
    else:
        log.debug('Qdbus failed more than: "%s" so is not trying anymore', qdbus_max_failure_count)

    # 2. priority - xinput
    if xinput_failure_count > xinput_max_failure_count:
        log.debug('Setting libinput Send Events via xinput failed more than: "%s" times so is not trying anymore', xinput_max_failure_count)
    else:
        try:
            cmd = ["xinput", "enable" if value else "disable", touchpad_name]
            log.debug(cmd)
            subprocess.call(cmd)
            ret = subprocess.call(cmd)
            if ret != 0:
                raise subprocess.CalledProcessError(ret, cmd)
            return
        except:
            xinput_failure_count+=1
            log.debug('Setting libinput Send Events via xinput failed')

    # 3. priority - synclient
    if synclient_status_failure_count > synclient_status_max_failure_count:
        log.debug('Setting libinput Send Events via synclient failed more than: "%s" times so is not trying anymore', xinput_max_failure_count)
    try:
        cmd = ["synclient", "TouchpadOff=" + str(value)]
        log.debug(cmd)
        subprocess.call(cmd)
        ret = subprocess.call(cmd)
        if ret != 0:
            raise subprocess.CalledProcessError(ret, cmd)
        return
    except:
        synclient_status_failure_count+=1


def are_modifier_keys_pressed(modifier_names):

    global display, keyboard, keyboard_state, xkb_conn, active_modifiers

    if not modifier_names:
        return True

    # wayland
    if keyboard_state:

        if not keyboard:
            log.warning("Co-activator key(s) %s can not be detected because the keyboard is not readable", modifier_names)
            return False

        try:
            for modifier_name in modifier_names:
                modifier_keysym_name = mod_name_to_specific_keysym_name(modifier_name)
                modifier_evdev_key = load_evdev_key_for_wayland(modifier_keysym_name, keyboard_state)
                if modifier_evdev_key not in active_modifiers:
                    log.debug("Modifier %s not pressed (evdev)", modifier_name)
                    return False
        except:
            pass

    # x11
    if xkb_conn and X11_LIBS_AVAILABLE:

        X11_MODIFIER_INDEX = {
            "Shift": 0,
            "Control": 2,
            "Alt": 3
        }

        try:
            reply = xkb_conn(xcffib.xkb.key).GetState(
                xcffib.xkb.ID.UseCoreKbd
            ).reply()

            active_mods = reply.mods

            for modifier_name in modifier_names:
                idx = X11_MODIFIER_INDEX.get(modifier_name)
                if idx is not None and not (active_mods & (1 << idx)):
                    log.debug("Modifier %s not pressed (xcffib)", modifier_name)
                    return False

        except Exception as e:
            log.exception(f"Failed to get X11 modifier state via XKB: {e}")

    log.debug("All modifier keys pressed: %s", modifier_names)

    return True

# Store key press start times
key_press_times = {}

import subprocess

def get_current_value(shortcut_entry):
    value = shortcut_entry.get("value")
    if value:
        try:
            result = subprocess.check_output(value, shell=True).decode().strip()
            return result
        except Exception as e:
            log.debug(f"Failed to get value for shortcut: {e}")
            return None
    return None

def get_current_value_unit(shortcut_entry):
    value = shortcut_entry.get("unit")
    return value

def execute_command(command):
    try:
        subprocess.run(command, shell=True, check=True)
    except subprocess.CalledProcessError as e:
        log.error(f"Failed to execute command: {e}")

def reset_center():
    global center_activated, title, treshold

    center_activated = False
    title = None
    treshold = None

window_binary = None

def iter_input_events(input_device):
    """Recover the physical source after SYN_DROPPED without recursion."""
    while not stop_threads:
        try:
            for event in input_device.events():
                if not event.matches(EV_SYN.SYN_DROPPED):
                    yield event
        except device.EventsDroppedException:
            # Do not turn synthetic state-recovery events into user shortcuts.
            for _ in input_device.sync():
                pass
            yield InputEvent(EV_SYN.SYN_DROPPED, 0)


def listen_touchpad_events():
    global slices_minimum_count, activation_time, last_event_time, dialpad, active_modifiers, coactivator_keys, title, treshold, multi_app_mode_titles, app_specific_shortcuts, window_binary

    try:

            # Define circle and slices
            circle_radius = circle_diameter / 2
            center_button_radius = center_button_diameter / 2

            # Define the bounds for the top-right icon
            top_right_icon_bounds = {
                "x_min": max_x - top_right_icon_width,
                "x_max": max_x,
                "y_min": 0,
                "y_max": top_right_icon_height
            }

            log.info("Listening to touchpad events...")

            touch_x, touch_y = None, None
            finger_detected = False  # Track finger presence
            touch_start_time = None  # Track the time when the touch started
            within_top_right_icon = False  # Track if the touch is within the top-right icon bounds
            icon_activated = False  # Track if the icon has already been activated during this touch
            last_slice = None  # Track the last active slice in the circle
            center_button_triggered = False
            tap_disabled = False  # Track tap-to-click status
            coactivator_blocked = False
            center_enter_time = 0
            title = None
            center_activated = False
            treshold = None
            first_touch_outside = None
            angle_accumulator = 0.0
            last_trigger_angle = None
            last_angle = None

            resync_wait_for_release = False
            for event in iter_input_events(d_t):
                if event.matches(EV_SYN.SYN_DROPPED):
                    if tap_disabled:
                        set_touchpad_prop_send_events(1)
                    touch_x, touch_y = None, None
                    finger_detected = False
                    touch_start_time = None
                    within_top_right_icon = icon_activated = False
                    center_button_triggered = center_activated = False
                    coactivator_blocked = tap_disabled = False
                    last_slice = angle_start = last_angle = last_trigger_angle = None
                    first_touch_outside = title = treshold = None
                    angle_accumulator = center_enter_time = 0
                    resync_wait_for_release = bool(d_t.value[EV_KEY.BTN_TOUCH] or d_t.value[EV_KEY.BTN_TOOL_FINGER])
                    continue
                if resync_wait_for_release:
                    if event.value == 0 and (event.matches(EV_KEY.BTN_TOUCH) or
                            (event.matches(EV_KEY.BTN_TOOL_FINGER) and d_t.value[EV_KEY.BTN_TOUCH] is None)):
                        resync_wait_for_release = False
                    continue

                last_event_time = time()

                # Handle finger detection
                if event.matches(EV_KEY.BTN_TOOL_FINGER):
                    if event.value == 1:  # Finger down
                        key_press_times[event.code] = time()
                        finger_detected = True
                        coactivator_blocked = False
                        touch_start_time = time()  # Record the touch start time
                        within_top_right_icon = False  # Reset the flag
                        icon_activated = False  # Reset activation status
                        last_slice = None  # Reset the last slice
                        angle_start = None
                        angle_accumulator = 0.0
                        log.debug("Finger detected.")

                    elif event.value == 0:  # Finger up
                        finger_detected = False
                        touch_start_time = None  # Reset the touch start time
                        within_top_right_icon = False  # Reset the flag
                        icon_activated = False  # Reset activation status
                        last_slice = None  # Reset the last slice
                        angle_start = None
                        angle_accumulator = 0.0
                        touch_x, touch_y = None, None
                        log.debug("Finger lifted.")

                        duration_held = time() - center_enter_time
                        if center_button_triggered:

                            if socket_enabled:
                                if not multi_app_mode:
                                    shortcut = emulate_shortcuts(app_specific_shortcuts, "center", event.value, active_modifiers, duration_held)
                                    if shortcut:
                                        center_button_triggered = False
 
                                        command = app_specific_shortcuts[title].get("command")
                                        if command:
                                            execute_command(command)
                                elif title:
                                    if app_specific_shortcuts['center']:
                                        center_shortcut = emulate_shortcuts(app_specific_shortcuts, 'center', event.value, active_modifiers, duration_held)
                                        if center_shortcut:
                                            center_button_triggered = False

                                            command = app_specific_shortcuts[title].get("command")
                                            if command:
                                                execute_command(command)
                                            elif not center_activated:
                                                center_activated = True
                                                value = get_current_value(app_specific_shortcuts[title])
                                                value_unit = get_current_value_unit(app_specific_shortcuts[title])
                                                send_to_socket({"value": value, "unit": value_unit, "title": title})
                                            else:
                                                center_activated = False
                                                send_to_socket({"input": "center", "value": 0, "title": title})
                                                log.debug("Touch ended in center button area.")
                                    else:
                                        value = get_current_value(shortcut)
                                        value_unit = get_current_value_unit(shortcut)
                                        send_to_socket({"value": value, "unit": value_unit, "title": title})
                                        center_button_triggered = False

                                        if not center_activated:
                                            center_activated = True
                                        else:
                                            reset_center()

                        if multi_app_mode and not center_activated:
                            if socket_enabled:
                                send_to_socket({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons, "title": None})

                        # Re-enable tap-to-click
                        if tap_disabled:
                            set_touchpad_prop_send_events(1)
                            tap_disabled = False

                # Detect touch positions
                if event.matches(EV_ABS.ABS_MT_POSITION_X):
                    touch_x = event.value
                elif event.matches(EV_ABS.ABS_MT_POSITION_Y):
                    touch_y = event.value

                # Check if the touch is in the top-right icon bounds
                if touch_x is not None and touch_y is not None and finger_detected:
                    if (top_right_icon_bounds["x_min"] <= touch_x <= top_right_icon_bounds["x_max"] and
                            top_right_icon_bounds["y_min"] <= touch_y <= top_right_icon_bounds["y_max"]):
                        if not within_top_right_icon:
                            log.debug("Touch entered top-right icon bounds.")
                        within_top_right_icon = True  # Mark that the touch is inside the bounds

                        # Check if the touch duration exceeds the threshold and hasn't been activated yet
                        if touch_start_time and not icon_activated and not coactivator_blocked:
                            if (time() - touch_start_time) >= activation_time:

                                if dialpad or (not dialpad and are_modifier_keys_pressed(coactivator_keys)):
                                    toggle_top_right_icon(dialpad)
                                    icon_activated = True
                                else:
                                    log.debug("DialPad activation blocked: co-activator key(s) not pressed: %s", " ".join(coactivator_keys))
                                    coactivator_blocked = True
                    else:
                        if within_top_right_icon:
                            log.debug("Touch left top-right icon bounds. Canceling the action.")
                        within_top_right_icon = False  # Mark that the touch has left the bounds
                        touch_start_time = None  # Cancel the action by resetting the start time
                        icon_activated = False  # Reset the activation status to allow future activation

                # Calculate distance and angle for circle-based detection
                if touch_x is not None and touch_y is not None and finger_detected:
                    dx = touch_x - circle_center_x
                    dy = touch_y - circle_center_y
                    distance = math.sqrt(dx**2 + dy**2)
                    angle = (math.atan2(dy, dx) * 180 / math.pi + 90) % 360

                    if angle_start is None:
                        angle_start = angle

                    if distance <= circle_radius and dialpad:

                        first_touch_outside = True

                        # Disable tap-to-click
                        if not tap_disabled:
                            set_touchpad_prop_send_events(0)
                            tap_disabled = True

                        if distance < center_button_radius and dialpad:
                            
                            if not center_button_triggered:

                                log.debug("Touch detected in center button area. Title is: %s", title)

                                if title:
                                    send_to_socket({"input": "center", "value": 1, "title": title})
                                    center_enter_time = time()
                                    duration_held = time() - center_enter_time

                                    center_button_triggered = True
                                    icon_activated = True
                        else:

                            # Reset the center button triggered flag if the finger leaves the circle (but not the button area)
                            if center_button_triggered:
                                center_button_triggered = False
                                icon_activated = False
                                center_enter_time = 0
                                send_to_socket({"input": "center", "value": 0, "title": title})
                                log.debug("Touch ended in center button area.")

                            if multi_app_mode and not center_activated:

                                one_slice_angle = 360 / max(len(multi_app_mode_titles), slices_minimum_count)
                                current_slice = int(angle // (one_slice_angle))

                                if current_slice != last_slice or center_button_triggered:

                                    if last_slice is None:
                                        log.debug("Setting up the last_slice for first time.")
                                        last_slice = current_slice
                                    else:
                                        pass

                                    log.debug(
                                        "TOUCH x=%d y=%d | center x=%d y=%d | dx=%d dy=%d | "
                                        "angle=%.1f° | one slice angle=%.1f° | default_treshold=%.1f°",
                                        touch_x, touch_y,
                                        circle_center_x, circle_center_y,
                                        touch_x - circle_center_x,
                                        touch_y - circle_center_y,
                                        angle,
                                        one_slice_angle,
                                        default_treshold
                                    )

                                    try:
                                        title = multi_app_mode_titles[current_slice]
                                    except:
                                        title = None

                                    if socket_enabled:
                                        send_to_socket({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons, "title": title})
                                            
                                    last_slice = current_slice
                            else:

                                try:
                                    treshold = app_specific_shortcuts[title]["treshold"]
                                except:
                                    treshold = default_treshold

                                # Initialize angles if needed
                                if last_angle is None:
                                    last_angle = angle
                                    last_trigger_angle = angle
                                    angle_accumulator = 0
                                    last_logged_accumulator = 0
                                    continue

                                # Compute delta for accumulator
                                delta = angle - last_angle
                                if delta > 180:
                                    delta -= 360
                                elif delta < -180:
                                    delta += 360

                                angle_accumulator += delta
                                last_angle = angle

                                # Log every ~5° of accumulator movement
                                if 'last_logged_accumulator' not in locals():
                                    last_logged_accumulator = angle_accumulator

                                acc_delta = abs(angle_accumulator - last_logged_accumulator)
                                if acc_delta >= 5.0:
                                    log.debug(
                                        "ROTATE | angle=%.1f° | last_angle=%s | delta=%.2f° | acc=%.2f° | "
                                        "start=%.1f | trigger_ref=%.1f | treshold=%.1f° | dir=%s | slice=%s | center=%s",
                                        angle,
                                        f"{last_angle:.1f}" if last_angle is not None else "None",
                                        delta,
                                        angle_accumulator,
                                        angle_start if angle_start is not None else -1,
                                        last_trigger_angle if last_trigger_angle is not None else -1,
                                        treshold,
                                        "CW" if angle_accumulator > 0 else "CCW",
                                        last_slice,
                                        center_button_triggered
                                    )
                                    last_logged_accumulator = angle_accumulator


                                    if treshold >= socket_send_progress_above_treshold:
                                        if socket_enabled:
                                            progress_percent = max(min(angle_accumulator / treshold * 100, 100), -100)
                                            send_to_socket({
                                                "value_angle_start": angle_start,
                                                "value": int(progress_percent),
                                                "title": title,
                                                "value_show_only_progress": True
                                            })

                                # Trigger threshold if accumulator exceeds it
                                if abs(angle_accumulator) >= treshold:
                                    direction = "clockwise" if angle_accumulator > 0 else "counterclockwise"
                                    log.debug("Threshold crossed (%s), angle_accumulator=%.2f°", direction, angle_accumulator)

                                    general_value = None
                                    general_unit = None

                                    if center_activated and title in app_specific_shortcuts:
                                        sht = app_specific_shortcuts[title]
                                        general_value = get_current_value(sht)
                                        general_unit = get_current_value_unit(sht)
                                    else:
                                        sht = app_specific_shortcuts

                                    shortcut = emulate_shortcuts(sht, direction, event.value, active_modifiers)
                                    if shortcut and socket_enabled:
                                        value = get_current_value(shortcut)
                                        unit = get_current_value_unit(shortcut)

                                        if value is None:
                                            value = general_value
                                        if unit is None:
                                            unit = general_unit

                                        try:
                                            title = shortcut.get("title", title)
                                        except Exception:
                                            pass

                                        if treshold >= socket_send_progress_above_treshold:
                                            send_to_socket({
                                                "value": 0,
                                                "title": title,
                                                "value_show_only_progress": True
                                            })
                                        else:
                                            send_to_socket({
                                                "input": direction,
                                                "value": value,
                                                "unit": unit,
                                                "title": title
                                            })

                                    # Reset accumulator after threshold, but do not move angle_start
                                    angle_accumulator = 0
                    else:
                        if first_touch_outside:
                            log.debug("Touch outside the circle for first time. Ignoring.")
                            first_touch_outside = None

    except Exception:
        log.exception("Error in listen_touchpad_events")

def check_config_values_changes():
    global config_lock, stop_threads, event_notifier

    while not stop_threads:
        try:
            event_notifier.process_events()
            if event_notifier.check_events():
                event_notifier.read_events()

                if not config_lock.locked():
                    log.info("check_config_values_changes: detected external change of config file -> loading changes")
                    # because file might be read so fast that changes will not be there yet
                    sleep(0.1)
                    load_all_config_values()
                else:
                    log.info("check_config_values_changes: detected internal change of config file -> do nothing -> would be deadlock")

        except KeyboardInterrupt:
            break

    log.info("check_config_values_changes: inotify watching config file ended")


def gsettingsGet(path, name):
    global gsettings_failure_count, gsettings_max_failure_count

    if gsettings_failure_count < gsettings_max_failure_count:
        try:
            cmd = ['gsettings', 'get', path, name]
            result = subprocess.check_output(cmd).rstrip()
            return result
        except Exception as e:
            log.debug(e, exc_info=True)
            gsettings_failure_count+=1
    else:
        log.debug('Gsettings failed more then: \"%s\" so is not try anymore', gsettings_max_failure_count)

udev = None
threads = []
stop_threads = False
enabled_evdev_keys = []

# only to avoid first - x11 only
gnome_current_layout = None
# only to avoid first - x11 even wayland (e.g. Ubuntu 22.04)
gnome_current_layout_index = None
keysym_name_associated_to_evdev_key_reflecting_current_layout = None


def mod_name_to_specific_keysym_name(mod_name):
    global display_wayland

    mod_to_specific_keysym_name = {
        'Control': 'Control_L',
        'Shift': 'Shift_L',
        'Lock': 'Caps_Lock',
        'Mod1': 'Alt_L',
        'Mod2': 'Num_Lock',
        'Mod3': 'Caps_Lock',
        'Mod4': 'Meta_L',
        'Mod5': 'Scroll_Lock',
        'NumLock': 'Num_Lock',
        'Alt': 'Alt_L',
        'LevelThree': 'ISO_Level3_Shift',
        'LAlt': 'Alt_L',
        'RAlt': 'Alt_R',
        'RControl': 'Control_R',
        'LControl': 'Control_L',
        'ScrollLock': 'Scroll_Lock',
        'LevelFive': 'ISO_Level5_Shift',
        'AltGr': 'Alt_R',
        'Meta': 'Meta_L',
        'Super': 'Meta_L',
        'Hyper': 'Hyper_L'
    }

    if display and X11_LIBS_AVAILABLE:

        mods_to_indexes_x11 = {
            "Shift": Xlib.X.ShiftMapIndex,
            "Lock": Xlib.X.LockMapIndex,
            "Control": Xlib.X.ControlMapIndex,
            "Alt": Xlib.X.Mod1MapIndex,
            "Mod1": Xlib.X.Mod1MapIndex,
            "Mod2": Xlib.X.Mod2MapIndex,
            "Mod3": Xlib.X.Mod3MapIndex,
            "Mod4": Xlib.X.Mod4MapIndex,
            "Mod5": Xlib.X.Mod5MapIndex,
            "AltGr": Xlib.X.Mod5MapIndex,
        }

        if mod_name in mods_to_indexes_x11:

            mods = display.get_modifier_mapping()
            first_keycode = mods[mods_to_indexes_x11[mod_name]][0]
            if first_keycode:
                key = EV_KEY.codes[int(first_keycode) - 8]
                keysym = display.keycode_to_keysym(first_keycode, 0)
                for key in Xlib.XK.__dict__:
                    if key.startswith("XK") and Xlib.XK.__dict__[key] == keysym:
                        return key[3:]
                return mod_to_specific_keysym_name[mod_name]
            else:
                return mod_to_specific_keysym_name[mod_name]
    elif display_wayland and keyboard_state:

        keymap = keyboard_state.get_keymap()
        num_mods = keymap.num_mods()

        for keycode in keymap:
            keyboard_state_clean = keymap.state_new()
            key_state = keyboard_state_clean.update_key(keycode, xkb.KeyDirection.XKB_KEY_DOWN)

            key_layouts_count = keymap.num_layouts_for_key(keycode)
            for layout in range(key_layouts_count):

                current_layout_index = gnome_current_layout_index

                if current_layout_index is not None:

                    if key_layouts_count:
                        layout_is_active = (current_layout_index % key_layouts_count == layout)
                    else:
                        layout_is_active = (current_layout_index == layout)
                else:
                    layout_is_active = keyboard_state.layout_index_is_active(
                        layout,
                        xkb.StateComponent.XKB_STATE_LAYOUT_EFFECTIVE
                    )

                if layout_is_active:
                    for mod_index in range(num_mods):

                        is_key_mod = key_state & xkb.StateComponent.XKB_STATE_MODS_DEPRESSED
                        if is_key_mod:

                            is_mod_active = keyboard_state_clean.mod_index_is_active(mod_index, xkb.StateComponent.XKB_STATE_MODS_DEPRESSED)
                            if is_mod_active:
                                if keymap.mod_get_name(mod_index) == mod_name:

                                    keysyms = keymap.key_get_syms_by_level(keycode, layout, 0)

                                    if len(keysyms) != 1:
                                        continue

                                    keysym_name = xkb.keysym_get_name(keysyms[0])
                                    #log.info(mod_name)
                                    #log.info(keycode)
                                    #log.info(keysym_name)
                                    return keysym_name

        return mod_to_specific_keysym_name[mod_name]
    else:
        return mod_to_specific_keysym_name[mod_name]

def listen_keyboard_events():
    """
    Listen for keyboard events to track active modifier keys.
    """
    global active_modifiers, modifiers, coactivator_modifiers, keyboard

    if keyboard is None:
        log.warning("No keyboard detected; skipping keyboard listener.")
        return

    log.info("Listening to keyboard events...")

    try:
        fd_k = open('/dev/input/event' + str(keyboard), 'rb')
        d_k = Device(fd_k)

        for event in iter_input_events(d_k):
            if event.matches(EV_SYN.SYN_DROPPED):
                active_modifiers.clear()
                active_modifiers.update(key for key in modifiers | coactivator_modifiers if d_k.value[key])
                continue

            if event.type == EV_KEY and (event.code in modifiers or event.code in coactivator_modifiers):

                if event.value == 1:  # Key Pressed
                    active_modifiers.add(event.code)
                elif event.value == 0:  # Key Released
                    active_modifiers.discard(event.code)

                log.debug(f"Active modifiers: {active_modifiers}")

    except Exception as e:
        log.error(f"Error in listen_keyboard_events: {e}")

# default are for unicode shortcuts + is loaded layout during start (BackSpace, Return - enter, asterisk, minus etc. can be found using xev)
def set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout():
    global keysym_name_associated_to_evdev_key_reflecting_current_layout

    keysym_name_associated_to_evdev_key_reflecting_current_layout = {
         # unicode shortcut - for hex value
        '0': '',
        '1': '',
        '2': '',
        '3': '',
        '4': '',
        '5': '',
        '6': '',
        '7': '',
        '8': '',
        '9': '',
        'a': '',
        'b': '',
        'c': '',
        'd': '',
        'e': '',
        'f': '',
        # unicode shortcut - start sequence
        mod_name_to_specific_keysym_name('Shift'): '',
        mod_name_to_specific_keysym_name('Control'): '',
        # possible co-activator key (together with Shift and Control above)
        mod_name_to_specific_keysym_name('Alt'): '',
        'u': '',
        # unicode shortcut - end sequence
        'space': ''
    }

def get_keysym_name_associated_to_evdev_key_reflecting_current_layout():
    global keysym_name_associated_to_evdev_key_reflecting_current_layout

    # lazy initialization because of loading modifiers inside Shift & Control
    if not keysym_name_associated_to_evdev_key_reflecting_current_layout:
        set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout()

    return keysym_name_associated_to_evdev_key_reflecting_current_layout



def load_evdev_key_for_wayland(char, keyboard_state, visited=()):
    global gnome_current_layout_index

    # Prevent infinite recursion when resolving cyclic modifier dependencies.
    if char in visited:
        logging.warning(
            "Cyclic modifier dependency detected while resolving keysym '%s'",
            char
        )
        return None

    visited = visited + (char,)

    keysym = xkb.keysym_from_name(char)

    keymap = keyboard_state.get_keymap()
    num_mods = keymap.num_mods()

    for keycode in keymap:

        key_layouts_count = keymap.num_layouts_for_key(keycode)
        for layout in range(key_layouts_count):

            num_levels = keymap.num_levels_for_key(keycode, layout)
            for level in range(num_levels):
                mod_masks_for_level = keymap.key_get_mods_for_level(
                    keycode, layout, level
                )

                if len(mod_masks_for_level) < 1:
                    continue

                keysyms = keymap.key_get_syms_by_level(keycode, layout, level)

                if len(keysyms) != 1 or keysyms[0] != keysym:
                    continue

                for mod_mask_index in range(len(mod_masks_for_level)):
                    mod_evdev_keys = []
                    modifiers_resolved = True

                    for mod_index in range(num_mods):

                        if (mod_masks_for_level[mod_mask_index] & (1 << mod_index) == 0):
                            continue

                        mod_name = keymap.mod_get_name(mod_index)

                        mod_as_evdev_key = load_evdev_key_for_wayland(
                            mod_name_to_specific_keysym_name(mod_name),
                            keyboard_state,
                            visited
                        )

                        if not mod_as_evdev_key:
                            logging.warning(
                                "Could not resolve modifier '%s' for keysym '%s'; "
                                "skipping this key combination",
                                mod_name,
                                char
                            )
                            modifiers_resolved = False
                            break

                        mod_evdev_keys.append(mod_as_evdev_key)

                    if not modifiers_resolved:
                        continue

                    if len(mod_evdev_keys) > 0:
                        key = mod_evdev_keys + [EV_KEY.codes[int(keycode - 8)]]
                    else:
                        key = EV_KEY.codes[int(keycode - 8)]

                    current_layout_index = gnome_current_layout_index

                    if current_layout_index is not None:

                        if key_layouts_count:
                            layout_is_active = (current_layout_index % key_layouts_count == layout)
                        else:
                            layout_is_active = (current_layout_index == layout)
                    else:
                        layout_is_active = keyboard_state.layout_index_is_active(
                            layout,
                            xkb.StateComponent.XKB_STATE_LAYOUT_EFFECTIVE
                        )

                    enable_key(key)
                    if layout_is_active:
                        set_evdev_key_for_char(char, key)
                        return key


def wl_load_keymap_state():
    global keyboard_state, keymap_loaded, coactivator_keys, udev

    log.debug("Wayland will try to load keymap")

    enabled_keys = len(enabled_evdev_keys)

    for char in get_keysym_name_associated_to_evdev_key_reflecting_current_layout().copy():
        load_evdev_key_for_wayland(char, keyboard_state)

    # one or more changed to something not enabled yet to send using udev device? -> udev device has to be re-created
    #
    # BUT only reset if event is not first one - driver is starting and keymap is not loaded yet
    if len(enabled_evdev_keys) > enabled_keys and keymap_loaded and udev:
        reset_udev_device()

    keymap_loaded = True

    log.debug("Wayland loaded keymap succesfully")
    log.debug(get_keysym_name_associated_to_evdev_key_reflecting_current_layout())

    load_evdev_keys_for_coactivator_modifiers(coactivator_keys)

def extract_icons(app_specific_shortcuts):
    icons = {}

    if not isinstance(app_specific_shortcuts, dict):
        return icons

    for name, definition in app_specific_shortcuts.items():
        if not isinstance(definition, dict):
            continue

        icon = definition.get("icon")
        if icon:
            icons[name] = icon

    return icons

def pad_to_minimum(arr, minimum):
    if arr is None:
        arr = []
    return arr + [None] * max(0, minimum - len(arr))

def window_was_changed(window_binary_local):
    global stop_threads, window_binary, window_title, app_name, app_specific_shortcuts, multi_app_mode, multi_app_mode_titles, multi_app_mode_icons,\
        center_activated, title

    app_name_local, app_specific_shortcuts = get_appropriate_app_name_and_shortcuts(window_binary_local, window_title)
    multi_app_mode_local, multi_app_mode_titles_local, multi_app_mode_icons_local = is_multifunction(app_specific_shortcuts)

    update = False

    if window_binary_local != window_binary:
        window_binary = window_binary_local
        update = True

    if app_name_local != app_name:
        app_name = app_name_local
        update = True

    if multi_app_mode_local != multi_app_mode:
        multi_app_mode = multi_app_mode_local
        update = True

    if multi_app_mode_titles_local != pad_to_minimum(multi_app_mode_titles, slices_minimum_count):
        multi_app_mode_titles = pad_to_minimum(multi_app_mode_titles_local, slices_minimum_count)
        update = True

    if multi_app_mode_icons_local != pad_to_minimum(multi_app_mode_icons, slices_minimum_count):
        multi_app_mode_icons = pad_to_minimum(multi_app_mode_icons_local, slices_minimum_count)
        update = True

    if update:
        log.debug({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons, "title": None})
        send_to_socket({"titles": multi_app_mode_titles, "icons": multi_app_mode_icons, "title": None})
        center_activated = False
        title = None


def check_window():
    global stop_threads, window_binary, window_title, app_name, app_specific_shortcuts, multi_app_mode, multi_app_mode_titles, multi_app_mode_icons,\
        center_activated, title

    while not stop_threads:
        # one broken app config must not stop the window checking for the rest of the session
        try:
            window_binary_local, window_title = get_active_window_title()
            window_was_changed(window_binary_local)
        except Exception:
            log.exception("Checking of active window failed")
        sleep(0.5)


def check_gnome_layout():
    global stop_threads, gnome_current_layout, gnome_current_layout_index, keyboard_state, display_wayland_var, display_var

    while not stop_threads:

        mru_sources = gsettingsGet('org.gnome.desktop.input-sources', 'mru-sources')
        try:
          mru_sources_evaluated = ast.literal_eval(mru_sources.decode())
        except:
          mru_sources_evaluated = []

        sources = gsettingsGet('org.gnome.desktop.input-sources', 'sources')
        try:
          sources_evaluated = ast.literal_eval(sources.decode())
        except:
          sources_evaluated = []

        if len(mru_sources_evaluated) > 0 and mru_sources_evaluated[0] in sources_evaluated:

            mru_layout_index = sources_evaluated.index(mru_sources_evaluated[0])
            mru_layout = mru_sources_evaluated[0][1].split("+")[0]

            if display_wayland_var:
                if keyboard_state and gnome_current_layout_index is not mru_layout_index:

                    gnome_current_layout_index =  mru_layout_index
                    gnome_current_layout = mru_layout
                    wl_load_keymap_state()

            elif gnome_current_layout != mru_layout:

                    try:
                        cmd = ['setxkbmap', mru_layout, '-display', display_var]

                        log.debug(cmd)
                        subprocess.call(cmd)

                        gnome_current_layout = mru_layout
                        gnome_current_layout_index =  mru_layout_index
                    except:
                        log.exception('setxkbmap set failed')

        else:

            current = gsettingsGet('org.gnome.desktop.input-sources', 'current')

            current_evaluated = None
            try:
              current_evaluated = ast.literal_eval(current.decode().split(" ")[1])
            except:
              pass

            if current_evaluated is not None and current_evaluated < len(sources_evaluated):
                layout = sources_evaluated[current_evaluated][1].split("+")[0]

                # first run, would be unnecessary duplicated loading x11 keymap because X.org server notify all clients at start about Mapping and setxkbmap would trigger new second notify
                if gnome_current_layout == None:
                    gnome_current_layout = layout

                elif gnome_current_layout != layout:

                    try:
                        cmd = ['setxkbmap', layout, '-display', display_var]

                        log.debug(cmd)
                        subprocess.call(cmd)

                        gnome_current_layout = layout
                    except:
                        log.exception('setxkbmap set failed')

        sleep(0.5)


def cleanup():
    global dialpad, display, display_wayland, stop_threads, event_notifier, watch_manager, xkb_conn, sock

    log.info("Clean up started")

    if kwin_tracker is not None:
        try:
            kwin_tracker.stop()
        except Exception as e:
            log.debug("Stopping of KWin active window tracker failed: %s", e)

    # try deactivate first
    try:
        if dialpad:

            dialpad = False
            deactivate_dialpad()
            log.info("DialPad deactivated")

        # then clean up
        stop_threads=True

        fd_t.close()

        if display_wayland:
            display_wayland.disconnect()

        if display:
            try:
                display.close()
            # because may be already closed (e.g. closed connection by server in load_keymap_listener_x11)
            except:
                pass

        try:
            if xkb_conn is not None:
                xkb_conn.disconnect()
        except Exception:
            pass

        if watch_manager:
            watch_manager.close()

        if sock:
            sock.close()

        if os.path.exists(SOCKET_PATH):
            os.unlink(SOCKET_PATH)

        log.info("Clean up finished")
    except:
        log.exception("Clean up error")
        pass

threads = []
stop_threads = False
watch_manager = None
event_notifier = None

def isEvent(event):
    if hasattr(event, "name") and event in EV_KEY.codes or event in EV_REL.codes:
        return True
    else:
        return False

def isEventList(events):
    if type(events) is list:
        for event in events:
            if not isEvent(event):
                return False
        return True
    else:
        return False

def enable_key(key_or_key_combination, reset_udev = False):
    global enabled_evdev_keys, dev, udev

    enabled_keys_count = len(enabled_evdev_keys)

    if isEvent(key_or_key_combination):
      if key_or_key_combination not in enabled_evdev_keys:
          enabled_evdev_keys.append(key_or_key_combination)
          dev.enable(key_or_key_combination)
    elif isEventList(key_or_key_combination):
      for key in key_or_key_combination:
        if key not in enabled_evdev_keys:
          enabled_evdev_keys.append(key)
          dev.enable(key)

    # one or more changed to something not enabled yet to send using udev device? -> udev device has to be re-created
    if len(enabled_evdev_keys) > enabled_keys_count and reset_udev:
      reset_udev_device()

def set_evdev_key_for_char(char, evdev_key):
    global keysym_name_associated_to_evdev_key_reflecting_current_layout

    # lazy initialization because of loading modifiers inside Shift & Control
    if not keysym_name_associated_to_evdev_key_reflecting_current_layout:
        set_defaults_keysym_name_associated_to_evdev_key_reflecting_current_layout()

    keysym_name_associated_to_evdev_key_reflecting_current_layout[char] = evdev_key

def load_evdev_key_for_x11(char):
    global display, keysym_name_associated_to_evdev_key_reflecting_current_layout

    keysym = Xlib.XK.string_to_keysym(char)

    if keysym == 0:
      return

    keycode = display.keysym_to_keycode(keysym)
    key = EV_KEY.codes[int(keycode) - 8]

    # bare
    if display.keycode_to_keysym(keycode, 0) == keysym:
      pass
    # shift
    elif display.keycode_to_keysym(keycode, 1) == keysym:
      key = [load_evdev_key_for_x11(mod_name_to_specific_keysym_name('Shift')), key]
    # altgr
    elif display.keycode_to_keysym(keycode, 2) == keysym:
      key = [load_evdev_key_for_x11(mod_name_to_specific_keysym_name('AltGr')), key]
    # shift altgr
    elif display.keycode_to_keysym(keycode, 3) == keysym:
      key = [load_evdev_key_for_x11(mod_name_to_specific_keysym_name('Shift')), load_evdev_key_for_x11(mod_name_to_specific_keysym_name('AltGr')), key]

    set_evdev_key_for_char(char, key)

    enable_key(key)

    return key

# necessary when are new keys enabled
def reset_udev_device():
    global dev, udev

    log.info("Old device at {} ({})".format(udev.devnode, udev.syspath))
    udev = dev.create_uinput_device()
    log.info("New device at {} ({})".format(udev.devnode, udev.syspath))

    # Sleep for a little bit so udev, libinput, Xorg, Wayland, ... all have had
    # a chance to see the device and initialize it. Otherwise the event
    # will be sent by the kernel but nothing is ready to listen to the
    # device yet
    sleep(0.5)

def load_evdev_keys_for_x11():
  global enabled_evdev_keys, keymap_loaded, coactivator_keys, udev

  log.debug("X11 will try to load keymap")

  enabled_keys_count = len(enabled_evdev_keys)

  for char in get_keysym_name_associated_to_evdev_key_reflecting_current_layout().copy():
    load_evdev_key_for_x11(char)

  # one or more changed to something not enabled yet to send using udev device? -> udev device has to be re-created
  #
  # BUT only reset if event is not first one - driver is starting and keymap is not loaded yet
  if len(enabled_evdev_keys) > enabled_keys_count and keymap_loaded and udev:
    reset_udev_device()

  keymap_loaded = True

  log.debug("X11 loaded keymap succesfully")
  log.debug(get_keysym_name_associated_to_evdev_key_reflecting_current_layout())

  load_evdev_keys_for_coactivator_modifiers(coactivator_keys)

def wl_keyboard_keymap_handler(keyboard, format_, fd, size):
    global keyboard_state

    keymap_data = mmap.mmap(
       fd, size, prot=mmap.PROT_READ, flags=mmap.MAP_PRIVATE
    )
    xkb_context = xkb.Context()
    keymap = xkb_context.keymap_new_from_buffer(keymap_data, length=size - 1)
    keymap_data.close()

    keyboard_state = keymap.state_new()

    wl_load_keymap_state()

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
        display_wayland = Display(display_wayland_var)
        display_wayland.connect()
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
    global stop_threads, display, listening_touchpad_events_started

    try:

      while not stop_threads:

        event = display.next_event()
        if event.type == Xlib.X.MappingNotify and event.count > 0 and event.request == Xlib.X.MappingKeyboard:

          if listening_touchpad_events_started or not keymap_loaded:
            display.refresh_keyboard_mapping(event)
            load_evdev_keys_for_x11()
            #raise Xlib.error.ConnectionClosedError("fd") # testing purpose only
    except:
      log.exception("X11 load keymap listener error. Exiting")
      os.kill(os.getpid(), signal.SIGUSR1)

last_app = None

def _extract_app_info(acc):
    try:
        app = acc.getApplication()
        app_name = app.name if app else None
        title = acc.name
        return app_name, title
    except Exception:
        return None, None

def on_window_activated(event):
    global window_title, last_app

    try:
        # only activation event
        if event.detail1 != 1:
            return

        acc = event.source
        app_name_local, window_title = _extract_app_info(acc)

        if not app_name_local:
            return

        # deduplication
        if app_name_local == last_app:
            return

        last_app = app_name_local

        window_was_changed(app_name_local)
    except Exception:
        pass
        
def check_window_pyatspi():
    pyatspi.Registry.registerEventListener(
        on_window_activated,
        "object:state-changed:active",
    )

    pyatspi.Registry.start()

try:

    # init the socket
    init_socket()

    # init the device
    initialize_virtual_device()

    if xdg_session_type == "wayland" and display_wayland and PYWAYLAND_AVAILABLE:
        t = threading.Thread(target=load_keymap_listener_wayland)
        t.daemon = True
        threads.append(t)
        t.start()

    if xdg_session_type == "x11" and display and X11_LIBS_AVAILABLE:

        # when is the driver starting event is not received
        load_evdev_keys_for_x11()

        t = threading.Thread(target=load_keymap_listener_x11)
        t.daemon = True
        threads.append(t)
        t.start()

    # wait until is keymap loaded
    while not keymap_loaded:
        sleep(0.5)

    # Load config values
    load_all_config_values()
    config_lock.acquire()
    config_save()
    config_lock.release()
    # because inotify (deadlock)
    sleep(0.5)

    watch_manager = WatchManager()

    path = os.path.abspath(config_file_dir)
    mask = IN_CLOSE_WRITE | IN_IGNORED | IN_MOVED_TO
    watch_manager.add_watch(path, mask)

    event_notifier = Notifier(watch_manager)

    t = threading.Thread(target=check_dialpad_automatical_disable_or_idle_due_inactivity)
    t.daemon = True
    threads.append(t)
    t.start()

    if keyboard:
        t = threading.Thread(target=listen_keyboard_events)
        t.daemon = True
        threads.append(t)
        t.start()

    # check changes in config values
    t = threading.Thread(target=check_config_values_changes)
    t.daemon = True
    threads.append(t)
    t.start()

    t = threading.Thread(target=check_gnome_layout)
    t.daemon = True
    threads.append(t)
    t.start()

    desktop_by_pyatspi = None
    try:
        desktop_by_pyatspi = pyatspi.Registry.getDesktop(0)
    except:
        pass

    if PYATSPI_AVAILABLE and desktop_by_pyatspi:
        # for current window
        window_binary_local, window_title = get_active_window_title()
        window_was_changed(window_binary_local)

        # then listen for window change event
        t = threading.Thread(target=check_window_pyatspi)
        t.daemon = True
        threads.append(t)
        t.start()
    else:
        t = threading.Thread(target=check_window)
        t.daemon = True
        threads.append(t)
        t.start()

    # Start the touchpad listener in a separate thread
    listen_touchpad_events()
except Exception:
    log.exception("Listening touchpad events unexpectedly failed")
finally:
    cleanup()
    log.info("Exiting")
    sys.exit(1)
