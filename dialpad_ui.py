"""Floating DialPad overlay: feedback from the driver's /tmp/dialpad.sock.

On Wayland compositors with layer-shell (niri, Hyprland, sway, KDE Plasma...)
the overlay is a layer surface that never takes focus (dialpad_overlay_gtk).
Elsewhere (X11, GNOME) it is a frameless Qt window; set DIALPAD_OVERLAY=qt to
always use that one.
"""
import logging
import os
import signal
import socket
import sys

SOCKET_PATH = "/tmp/dialpad.sock"

SYSTEMD_JOURNAL_AVAILABLE = False
try:
    from systemd.journal import JournalHandler
    SYSTEMD_JOURNAL_AVAILABLE = True
except ImportError:
    pass

logging.basicConfig(
    format='%(asctime)s %(levelname)s %(message)s',
    level=os.environ.get('LOG', 'INFO')
)
log = logging.getLogger('asus-dialpad-driver-ui')
if SYSTEMD_JOURNAL_AVAILABLE:
    log.addHandler(JournalHandler())


def run_qt() -> int:
    os.environ.pop("QT_STYLE_OVERRIDE", None)
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    from dialpad_i18n import initialize_i18n, overlay_labels
    from dialpad_overlay import OverlayCanvas
    from dialpad_painter import parse_feedback

    class FloatingWindow(OverlayCanvas):
        def __init__(self):
            super().__init__(show_list=True)
            self.labels = overlay_labels()
            self.setWindowFlags(Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
            self.drag_enabled = False
            self.drag_position = None
            if os.path.exists(SOCKET_PATH):
                os.remove(SOCKET_PATH)
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.sock.bind(SOCKET_PATH)
            self.sock.setblocking(False)
            log.info("Listening on %s", SOCKET_PATH)
            self.timer = QTimer()
            self.timer.timeout.connect(self.read_socket)
            self.timer.start(50)
            # Hidden until the driver reports the DialPad enabled.
            self.enabled = False

        def mouseDoubleClickEvent(self, event):
            if event.button() == Qt.LeftButton:
                self.drag_enabled = not self.drag_enabled
                if self.drag_enabled:
                    self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                else:
                    self.drag_position = None
                event.accept()

        def mousePressEvent(self, event):
            if self.drag_enabled and event.button() == Qt.LeftButton:
                self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()

        def mouseMoveEvent(self, event):
            if self.drag_enabled and self.drag_position is not None:
                self.move(event.globalPosition().toPoint() - self.drag_position)
                event.accept()

        def read_socket(self):
            # Each datagram is one complete JSON object; read everything queued.
            while True:
                try:
                    datagram = self.sock.recv(65536)
                except BlockingIOError:
                    return
                except OSError:
                    log.exception("Socket error")
                    return
                payload = parse_feedback(datagram)
                if payload is None:
                    continue
                log.debug(payload)
                self.set_feedback(payload)
                if payload.get("enabled") is not None:
                    self.setVisible(bool(self.enabled))

    app = QApplication(sys.argv)
    initialize_i18n(app)
    window = FloatingWindow()
    signal.signal(signal.SIGINT, lambda sig, frame: app.quit())
    signal.signal(signal.SIGTERM, lambda sig, frame: app.quit())
    try:
        return app.exec()
    finally:
        window.sock.close()


def main() -> int:
    import dialpad_overlay_gtk

    if dialpad_overlay_gtk.wants_layer_shell(os.environ):
        status = dialpad_overlay_gtk.run()
        if status != dialpad_overlay_gtk.EXIT_UNSUPPORTED:
            return status
        log.info("No layer-shell overlay on this desktop; using the Qt overlay")
        # A fresh process: gtk4-layer-shell may be preloaded into this one.
        environment = dialpad_overlay_gtk.without_preload(os.environ)
        environment["DIALPAD_OVERLAY"] = "qt"
        os.execve(sys.executable, list(sys.orig_argv), environment)
    return run_qt()


if __name__ == "__main__":
    sys.exit(main())
