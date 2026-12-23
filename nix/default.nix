{ lib
, python3Packages
, ibus
, libevdev
, curl
, xinput # xorg.xinput can passed in with override for old version of Nixpkgs
, i2c-tools
, libxml2
, libxkbcommon
, waylandSupport ? false
, x11Support ? true
}:

python3Packages.buildPythonPackage {
  pname = "asus-dialpad-driver";
  version = "2.7.0";

  src =
    let fs = lib.fileset; in
    fs.toSource {
      root = ../.;
      fileset = fs.unions [
        (fs.fileFilter (f: f.hasExt "py" || f.hasExt "csv") ../.)
        ../layouts
        ../laptop_dialpad_layouts
      ];
    };

  pyproject = false;

  dependencies = with python3Packages; [
    numpy
    python3Packages.libevdev
    pyinotify
    pyasyncore
    xkbcommon
    systemd-python
  ] ++ lib.optionals x11Support [
    xlib
    xcffib
  ] ++ lib.optional waylandSupport pywayland;

  buildInputs = [
    ibus
    libevdev
    curl
    xinput
    i2c-tools
    libxml2
    libxkbcommon
  ];

  # Install files for driver and layouts
  installPhase = ''
    mkdir -p $out/share/asus-dialpad-driver

    # Copy the driver script
    install -Dm755 dialpad.py $out/share/asus-dialpad-driver/dialpad.py

    # Copy the layout detection and its tables
    install -Dm644 -t $out/share/asus-dialpad-driver layout_detection.py laptop_dialpad_layouts laptop_touchpad_dialpad_layouts.csv

    # Copy layouts directory if it exists, and remove __pycache__ if present
    if [ -d layouts ]; then
      cp -r layouts $out/share/asus-dialpad-driver/
      rm -rf $out/share/asus-dialpad-driver/layouts/__pycache__
    fi
  '';

  preFixup = ''
    # Change line endings to Unix format
    sed -i 's/\r$//' $out/share/asus-dialpad-driver/dialpad.py
  '';

  # Patch shebangs (defaults to files in $out/bin)
  postFixup = ''
    wrapPythonProgramsIn "$out/share/asus-dialpad-driver" "$out $pythonPath"
  '';

  meta = {
    homepage = "https://github.com/asus-linux-drivers/asus-dialpad-driver";
    description = "Linux driver for DialPad on Asus laptops.";
    license = lib.licenses.gpl2;
    platforms = lib.platforms.linux;
    maintainers = with lib.maintainers; [asus-linux-drivers];
    mainProgram = "dialpad.py";
  };
}
