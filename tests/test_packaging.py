"""Distribution packages and the hardening of every user service."""

import configparser
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parent.parent
HARDENING = {"NoNewPrivileges": "yes", "LockPersonality": "yes", "RestrictRealtime": "yes",
             "RestrictSUIDSGID": "yes", "SystemCallArchitectures": "native"}
RPM_MACROS = {
    "%{_bindir}": "/usr/bin", "%{_datadir}": "/usr/share", "%{_docdir}": "/usr/share/doc",
    "%{_userunitdir}": "/usr/lib/systemd/user", "%{_udevrulesdir}": "/usr/lib/udev/rules.d",
    "%{_modulesloaddir}": "/usr/lib/modules-load.d", "%{_sysusersdir}": "/usr/lib/sysusers.d",
    "%{name}": "asus-dialpad-driver",
}


def unit(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    # Installer templates hold a $LOG_ENV_LINE placeholder line.
    parser.read_string("\n".join(line for line in path.read_text().splitlines() if not line.startswith("$")))
    return parser


@unittest.skipUnless(shutil.which("bash"), "Bash is required for the packaging scripts")
class PackageFilesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        subprocess.run(["bash", "packaging/install-files.sh", str(cls.root), "--no-bytecode"], cwd=REPO, check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def installed(self):
        return {"/" + str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file()}

    def test_every_user_service_cannot_gain_privileges(self):
        units = sorted(REPO.glob("asus_dialpad_driver*.service")) + sorted(
            (self.root / "usr/lib/systemd/user").glob("*.service"))
        self.assertEqual(len(units), 8)
        for path in units:
            with self.subTest(unit=path.name):
                service = unit(path)["Service"]
                self.assertEqual({key: service.get(key) for key in HARDENING}, HARDENING)

    def test_packaged_driver_service_uses_the_users_configuration(self):
        path = self.root / "usr/lib/systemd/user/asus_dialpad_driver@.service"
        self.assertEqual(unit(path)["Service"]["ExecStart"], "/usr/bin/asus-dialpad-driver")
        # Environment= may repeat, which configparser cannot keep.
        self.assertIn('Environment="DIALPAD_CONFIG_DIR=%E/asus-dialpad-driver"', path.read_text().splitlines())
        launcher = (self.root / "usr/bin/asus-dialpad-driver").read_text()
        compile(launcher, "asus-dialpad-driver", "exec")
        self.assertTrue(launcher.startswith("#!/usr/bin/python3\n"))

    def test_package_carries_every_runtime_module_and_data_file(self):
        installed = self.installed()
        data = "/usr/share/asus-dialpad-driver/"
        for path in [*REPO.glob("dialpad*.py"), *REPO.glob("dialpad_*.json"), *REPO.glob("layouts/*.py"),
                     *(REPO / "locales").glob("*.json")]:
            with self.subTest(path=path.name):
                self.assertIn(data + str(path.relative_to(REPO)), installed)
        for name in ("bundled-layouts.json", "laptop_dialpad_layouts", "laptop_touchpad_dialpad_layouts.csv"):
            self.assertIn(data + name, installed)
        for tool in ("asus-dialpad-driver", "asus-dialpad-layout", "asus-dialpad-layout-manager", "asus-dialpad-setup"):
            self.assertTrue((self.root / "usr/bin" / tool).stat().st_mode & 0o111, tool)

    def test_rpm_file_list_matches_the_installed_files(self):
        spec = (REPO / "packaging/rpm/asus-dialpad-driver.spec").read_text()
        entries = []
        for line in spec.split("%files", 1)[1].splitlines():
            line = re.sub(r"^%(doc|dir) ", "", line.strip())
            if not line or line.startswith(("%license", "#")):
                continue
            for macro, value in RPM_MACROS.items():
                line = line.replace(macro, value)
            entries.append(line)
        installed = self.installed()
        for entry in entries:
            with self.subTest(entry=entry):
                self.assertTrue(any(path == entry or path.startswith(entry + "/") for path in installed))
        unpackaged = [path for path in installed
                      if not any(path == entry or path.startswith(entry + "/") for entry in entries)]
        self.assertEqual(unpackaged, [])

    def test_file_check_fails_when_i2c_group_is_missing(self):
        # Run the package checker against the actual staged files, not /usr.
        command = """
test() { builtin test "${@:1:$#-1}" "$STAGE${!#}"; }
grep() { command grep "${@:1:$#-1}" "$STAGE${!#}"; }
getent() { echo "checking $*" >&2; [[ "$*" == 'group uinput' ]]; }
source "$1"
"""
        result = subprocess.run(["bash", "-c", command, "file-test", str(REPO / "packaging/check-files.sh")],
                                env=dict(os.environ, STAGE=str(self.root)), text=True, capture_output=True)
        self.assertIn("checking group i2c", result.stderr)
        self.assertNotEqual(result.returncode, 0, result.stdout)

    def test_setup_only_enables_an_importable_overlay(self):
        for desktop, available, force_qt, enabled, missing in (
            ("x11", {"qt"}, False, False, "python-cairo"),
            ("x11", {"cairo"}, False, False, "pyside6"),
            ("x11", {"cairo", "qt"}, False, True, ""),
            ("wayland", {"cairo", "gtk"}, False, True, ""),
            ("wayland", {"cairo", "qt"}, False, True, ""),
            ("wayland", {"cairo"}, False, False, "gtk4-layer-shell"),
            ("wayland", {"cairo", "gtk"}, True, False, "pyside6"),
        ):
            with self.subTest(desktop=desktop, available=available, force_qt=force_qt), tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                # Simulate the optional system modules without requiring the UI packages.
                for module, dependency, body in (
                    ("cairo.py", "cairo", ""),
                    ("PySide6/__init__.py", "qt", ""),
                    ("PySide6/QtWidgets.py", "qt", "QApplication = object\n"),
                    ("gi/__init__.py", "gtk", "def require_version(*args): pass\ndef require_foreign(*args): pass\n"),
                    ("gi/repository/__init__.py", "gtk", "Gtk = Gtk4LayerShell = object\n"),
                ):
                    path = directory / module
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(body if dependency in available else "raise ImportError\n")
                command = """
id() { if [[ $1 == -u ]]; then echo 1000; else echo 'input i2c uinput'; fi; }
sudo() { return 1; }
systemctl() { echo "$*" >> "$HOME/services"; }
asus-dialpad-layout() { echo "$*" >> "$HOME/layout"; }
source "$0"
"""
                env = dict(HOME=tmp, PATH=os.defpath, USER="tester", PYTHONPATH=tmp,
                           XDG_SESSION_TYPE=desktop, XDG_CURRENT_DESKTOP="niri" if desktop == "wayland" else "",
                           WAYLAND_DISPLAY="wayland-0" if desktop == "wayland" else "",
                           DIALPAD_OVERLAY="qt" if force_qt else "")
                result = subprocess.run(["bash", "-c", command, str(REPO / "packaging/asus-dialpad-setup")],
                                        cwd=tmp, env=env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual((directory / "layout").read_text().splitlines(),
                                 [f"config-set socket_enabled {int(enabled)}"])
                services = (directory / "services").read_text().splitlines()
                self.assertIn("--user enable asus_dialpad_driver@tester.service", services)
                overlay = "asus_dialpad_driver_ui@tester.service"
                self.assertEqual(f"--user enable {overlay}" in services, enabled)
                self.assertEqual(f"--user restart {overlay}" in services, enabled)
                if not enabled:
                    self.assertIn(f"--user disable --now {overlay}", services)
                    self.assertIn(missing, result.stdout + result.stderr)

    def test_version_follows_the_latest_release_and_commit(self):
        if not (REPO / ".git").exists() or not shutil.which("git"):
            self.skipTest("Needs the git clone")
        version = subprocess.run(["bash", "packaging/version.sh", "."], cwd=REPO, check=True,
                                 capture_output=True, text=True).stdout.strip()
        release = re.search(r"^## (\d[\d.]*) ", (REPO / "CHANGELOG.md").read_text(), re.MULTILINE).group(1)
        self.assertRegex(version, rf"^{re.escape(release)}\.r\d+\.g[0-9a-f]{{7}}$")


if __name__ == "__main__":
    unittest.main()
