# The driver as an RPM package (Fedora). Build it from a clone with
#   bash packaging/rpm/build.sh
# which makes the source tarball with git archive and sets dialpad_version
# (packaging/version.sh, like the Arch package's pkgver).

%{!?dialpad_version: %global dialpad_version 0}

Name:           asus-dialpad-driver
Version:        %{dialpad_version}
Release:        1%{?dist}
Summary:        Linux driver for the DialPad of ASUS laptops
License:        GPL-2.0-only
URL:            https://github.com/asus-linux-drivers/asus-dialpad-driver
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  python3-devel
BuildRequires:  systemd-rpm-macros
BuildRequires:  desktop-file-utils

Requires:       python3
Requires:       python3-libevdev
Requires:       python3-pyinotify
Requires:       python3-xkbcommon
Requires:       python3-gobject
Requires:       i2c-tools
Requires:       systemd
Recommends:     python3-cairo
Recommends:     python3-pyside6
# SVG icons in the layout manager and the Qt floating overlay.
Recommends:     qt6-qtsvg
# The floating overlay without keyboard focus on KDE Plasma 6, Hyprland, sway and niri;
# gobject-introspection has the cairo typelib the GTK 4 typelib needs, librsvg2 draws SVG icons.
Recommends:     gtk4-layer-shell
Recommends:     gobject-introspection
Recommends:     librsvg2
Recommends:     python3-systemd
Recommends:     python3-pywayland
Recommends:     python3-xlib
Recommends:     python3-xcffib
Recommends:     xinput

%description
Turns the DialPad of ASUS laptops into a tool ring: rotation and the centre
button send keys, scrolling or commands per application, with groups, macros
and window-title contexts. A floating overlay shows the ring without taking
the keyboard focus on Wayland compositors with layer-shell (KDE Plasma 6,
Hyprland, sway, niri); the layout manager edits layouts, skins and calibrates
the dial.

After installing, each user who wants the driver runs asus-dialpad-setup once.

%prep
%autosetup -n %{name}-%{version}

%build
# Plain files, nothing to build.

%install
# The file list is shared with the Arch and Debian packages.
bash packaging/install-files.sh %{buildroot} --no-bytecode
%py_byte_compile %{python3} %{buildroot}%{_datadir}/%{name}

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/asus-dialpad-layout-manager.desktop

%post
# Groups i2c and uinput of the udev rules; device access and the kernel
# modules now rather than after the next boot (fails harmlessly in containers).
systemd-sysusers %{name}.conf >/dev/null 2>&1 || :
%udev_rules_update
udevadm trigger --subsystem-match=misc --subsystem-match=i2c-dev --subsystem-match=hidraw >/dev/null 2>&1 || :
modprobe -a uinput i2c-dev >/dev/null 2>&1 || :
if [ "$1" -eq 1 ]; then
    echo
    echo "==> Finish the setup once as your user (not root):"
    echo "      asus-dialpad-setup"
    echo "    then log out and back in if it adds you to new groups."
    echo
else
    echo "==> Restart the driver with 'systemctl --user restart asus_dialpad_driver@\$USER asus_dialpad_driver_ui@\$USER'."
fi

%preun
if [ "$1" -eq 0 ]; then
    echo "==> Users of the driver: run 'systemctl --user disable --now asus_dialpad_driver@\$USER asus_dialpad_driver_ui@\$USER' (configuration in ~/.config/asus-dialpad-driver stays)."
fi

%postun
%udev_rules_update

%files
%license LICENSE.md
%doc %{_docdir}/%{name}
%{_datadir}/%{name}
%{_datadir}/applications/asus-dialpad-layout-manager.desktop
%{_userunitdir}/asus_dialpad_driver@.service
%{_userunitdir}/asus_dialpad_driver_ui@.service
%{_udevrulesdir}/70-%{name}.rules
%{_modulesloaddir}/%{name}.conf
%{_sysusersdir}/%{name}.conf
%{_bindir}/asus-dialpad-driver
%{_bindir}/asus-dialpad-layout
%{_bindir}/asus-dialpad-layout-manager
%{_bindir}/asus-dialpad-setup
