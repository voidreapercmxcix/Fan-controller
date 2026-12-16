# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Takes screenshots of each tab for design review (developer tool).

Usage: QT_QPA_PLATFORM=offscreen python3 -m tests.screenshot SOCKET OUTDIR
"""
import sys

from PySide6 import QtCore, QtWidgets

from fancontrol import gui

sock, out = sys.argv[1], sys.argv[2]
app = QtWidgets.QApplication(["shot"])
gui.apply_theme(app)
w = gui.MainWindow(sock)
w.resize(1150, 820)
w.show()


def shot(i, name):
    w.tabs.setCurrentIndex(i)
    if i == 2:
        w._redraw_history()
    QtCore.QTimer.singleShot(400, lambda: w.grab().save(f"{out}/{name}.png"))


def curve():
    w.editor.mode_curve.setChecked(True)
    QtCore.QTimer.singleShot(400, lambda: w.grab().save(f"{out}/curve.png"))


QtCore.QTimer.singleShot(9000, lambda: shot(0, "overview"))
QtCore.QTimer.singleShot(10000, lambda: shot(1, "groups"))
QtCore.QTimer.singleShot(11000, curve)
QtCore.QTimer.singleShot(12000, lambda: shot(2, "history"))
QtCore.QTimer.singleShot(13500, app.quit)
app.exec()
