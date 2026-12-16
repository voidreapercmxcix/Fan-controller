# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Fan Controller window.

The window never touches hardware. It asks the background service for
readings and sends it new settings; the service does the rest.
"""
from __future__ import annotations

import argparse
import copy
import csv
import os
import sys
import time
from collections import deque

# PySide6 must load before pyqtgraph. Otherwise pyqtgraph may pick up a
# different Qt binding (e.g. a pip-installed PyQt6) and the two Qt versions clash.
os.environ["PYQTGRAPH_QT_LIB"] = "PySide6"
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from PySide6.QtCore import Qt  # noqa: E402

import numpy as np  # noqa: E402
import pyqtgraph as pg  # noqa: E402

from . import config as cfgmod
from .client import Client, ServiceUnavailable
from .daemon import DEFAULT_SOCKET

# ---------------------------------------------------------------- look
BG = "#1B2230"
PANEL = "#232C3C"
LINE = "#34405A"
TEXT = "#E4E8EF"
MUTED = "#8D99AE"
ACCENT = "#6FA8DC"

SERIES_COLOURS = ["#6FA8DC", "#E0B454", "#E05A5A", "#9BC49B", "#C792EA", "#E88A4A",
                  "#5FC4C4", "#D4D4D4", "#F28FB1", "#A3B86C"]


def temp_colour(t):
    """Colour carries meaning here: cool blue, then amber, orange and red."""
    if t is None:
        return QtGui.QColor(MUTED)
    if t < 60:
        return QtGui.QColor("#6FA8DC")
    if t < 78:
        return QtGui.QColor("#E0B454")
    if t < 88:
        return QtGui.QColor("#E88A4A")
    return QtGui.QColor("#E05A5A")


STYLE = f"""
QWidget {{ background: {BG}; color: {TEXT}; font-size: 10pt; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 8px 18px; border: none;
               border-bottom: 2px solid transparent; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTableWidget, QListWidget {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 6px;
                             gridline-color: {LINE}; selection-background-color: #2F3D55; }}
QListWidget::item {{ padding: 2px; }}
QListWidget::item:selected {{ color: {TEXT}; background: #2F3D55; }}
QListWidget::indicator {{ width: 13px; height: 13px; border-radius: 3px; }}
QListWidget::indicator:unchecked {{ border: 1px solid {MUTED}; background: {BG}; }}
QListWidget::indicator:checked {{ border: 1px solid {ACCENT}; background: {ACCENT}; }}
QListWidget::indicator:disabled {{ border: 1px solid #3A4556; background: {PANEL}; }}
QHeaderView::section {{ background: {PANEL}; color: {MUTED}; border: none;
                        border-bottom: 1px solid {LINE}; padding: 6px; }}
QPushButton {{ background: #2C374B; border: 1px solid {LINE}; border-radius: 5px; padding: 6px 12px; }}
QPushButton:hover {{ border-color: {ACCENT}; }}
QPushButton:disabled {{ color: #5C667A; border-color: #2A3345; }}
QPushButton#primary {{ background: {ACCENT}; color: #10233A; border: none; font-weight: 600; }}
QPushButton#primary:disabled {{ background: #34455E; color: #6D7A90; }}
QLineEdit {{ background: {PANEL}; border: 1px solid {LINE};
                                                  border-radius: 4px; padding: 4px; }}
QGroupBox {{ border: 1px solid {LINE}; border-radius: 6px; margin-top: 16px; padding: 10px 8px 8px 8px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {MUTED}; }}
QLabel#muted {{ color: {MUTED}; }}
QFrame#panel {{ background: {PANEL}; border: 1px solid {LINE}; border-radius: 8px; }}
QFrame#panel QLabel, QFrame#panel QSlider {{ background: transparent; }}
QSlider::groove:horizontal {{ height: 6px; background: {LINE}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {ACCENT}; border-radius: 3px; }}
QSlider::handle:horizontal {{ background: {TEXT}; width: 16px; margin: -6px 0; border-radius: 8px; }}
QLabel#heading {{ font-size: 12pt; font-weight: 600; }}
QLabel#banner {{ background: #3A2E1C; border: 1px solid #B98B35; border-radius: 6px;
                 padding: 10px; color: #F1D9A4; }}
QLabel#info {{ background: #1F3048; border: 1px solid #3E5F86; border-radius: 6px;
               padding: 10px; color: #CFE2F5; }}
QLabel#error {{ color: #F08A8A; }}
QLabel#ok {{ color: #9BC49B; }}
"""


def apply_theme(app):
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    roles = QtGui.QPalette.ColorRole
    for role, colour in ((roles.Window, BG), (roles.WindowText, TEXT), (roles.Base, PANEL),
                         (roles.AlternateBase, BG), (roles.Text, TEXT), (roles.Button, "#2C374B"),
                         (roles.ButtonText, TEXT), (roles.Highlight, ACCENT),
                         (roles.HighlightedText, "#10233A"), (roles.ToolTipBase, PANEL),
                         (roles.ToolTipText, TEXT), (roles.PlaceholderText, MUTED), (roles.Mid, LINE),
                         (roles.Dark, "#151B26"), (roles.Light, "#3A4760")):
        pal.setColor(role, QtGui.QColor(colour))
    for role in (roles.Text, roles.WindowText, roles.ButtonText):
        pal.setColor(QtGui.QPalette.ColorGroup.Disabled, role, QtGui.QColor("#5C667A"))
    app.setPalette(pal)
    app.setStyleSheet(STYLE)


pg.setConfigOptions(antialias=True, background=PANEL, foreground=MUTED)


# ------------------------------------------------------------ click guard
class GuardedSpinBox(QtWidgets.QSpinBox):
    """Ignores the mouse wheel until clicked, so scrolling the page never
    changes a value by accident. The wheel scrolls the page instead."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)   # hovering/wheel won't focus it

    def wheelEvent(self, e):
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()          # passes the scroll on to the page


class GuardedSlider(QtWidgets.QSlider):
    """Slider with the same click guard: the wheel scrolls the page until it's clicked."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, e):
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()


class GuardedComboBox(QtWidgets.QComboBox):
    """Same guard for dropdowns."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, e):
        if self.hasFocus():
            super().wheelEvent(e)
        else:
            e.ignore()


# ------------------------------------------------------------ boost meter
class BoostMeter(QtWidgets.QWidget):
    """Shows where a group's temperature sits relative to its trigger points."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(78)
        self.group = None
        self.state = {}
        self.sensor_label = ""

    def set_data(self, group: dict, state: dict, sensor_label: str):
        self.group, self.state, self.sensor_label = group, state or {}, sensor_label
        self.update()

    def _status_text(self):
        text = self._base_status()
        floor = (self.state or {}).get("pump_floor")
        if floor is not None and self.group["enabled"]:
            text += f". Pump kept at {floor:.0f}%"
        return text

    def _base_status(self):
        g, st = self.group, self.state
        if not g["enabled"]:
            return "Off. These fans stay on BIOS control."
        if st.get("failsafe"):
            return "Temperature reading lost. Running at 100% to be safe."
        out = st.get("output")
        if out is None:
            return "Starting..."
        if g["mode"] == "curve":
            return f"Following the curve at {out:.0f}%"
        s, pending = g["simple"], st.get("pending")
        if st.get("stage") == "boost":
            text = f"Boost at {out:.0f}%"
            if pending is not None:
                text += f", back to normal in {max(0, s['hold_down'] - pending):.0f} s"
        else:
            text = f"Normal at {out:.0f}%"
            if pending is not None:
                text += f", boosting in {max(0, s['hold_up'] - pending):.0f} s"
        return text

    def paintEvent(self, _):
        if not self.group:
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        r = QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(QtGui.QPen(QtGui.QColor(LINE)))
        p.setBrush(QtGui.QColor(PANEL))
        p.drawRoundedRect(r, 8, 8)

        pad = 16
        g, st = self.group, self.state
        temp = st.get("temp")
        title = QtGui.QFont(self.font())
        title.setBold(True)
        p.setFont(title)
        p.setPen(QtGui.QColor(TEXT))
        p.drawText(QtCore.QRectF(pad, 8, r.width() / 2, 22), Qt.AlignmentFlag.AlignVCenter, g["name"])
        p.setFont(self.font())
        p.setPen(QtGui.QColor(MUTED if not g["enabled"] else TEXT))
        p.drawText(QtCore.QRectF(r.width() / 2, 8, r.width() / 2 - pad, 22),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._status_text())

        bar = QtCore.QRectF(pad, 40, r.width() - 2 * pad, 8)
        if g["mode"] == "simple":
            lo, hi = g["simple"]["off_temp"] - 15, g["simple"]["on_temp"] + 10
        else:
            lo, hi = g["curve"]["points"][0][0], g["curve"]["points"][-1][0]
        if temp is not None:
            lo, hi = min(lo, temp - 2), max(hi, temp + 2)
        span = max(1.0, hi - lo)

        def x(t):
            return bar.left() + (min(max(t, lo), hi) - lo) / span * bar.width()

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QtGui.QColor(LINE))
        p.drawRoundedRect(bar, 4, 4)

        small = QtGui.QFont(self.font())
        small.setPointSizeF(max(7.0, self.font().pointSizeF() - 1.5))
        if g["mode"] == "simple":
            off, on = g["simple"]["off_temp"], g["simple"]["on_temp"]
            zone = QtCore.QRectF(x(off), bar.top(), x(on) - x(off), bar.height())
            p.setBrush(QtGui.QColor(141, 153, 174, 70))
            p.drawRect(zone)
            p.setFont(small)
            for t, label in ((off, f"{off:.0f}° normal"), (on, f"{on:.0f}° boost")):
                p.setPen(QtGui.QPen(QtGui.QColor(MUTED), 1))
                p.drawLine(QtCore.QPointF(x(t), bar.top() - 3), QtCore.QPointF(x(t), bar.bottom() + 3))
                p.drawText(QtCore.QRectF(x(t) - 60, bar.bottom() + 4, 120, 16),
                           Qt.AlignmentFlag.AlignHCenter, label)

        if temp is not None and g["enabled"]:
            col = temp_colour(temp)
            fill = QtGui.QColor(col)
            fill.setAlpha(150)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(QtCore.QRectF(bar.left(), bar.top(), x(temp) - bar.left(), bar.height()), 4, 4)
            p.setBrush(col)
            p.drawRoundedRect(QtCore.QRectF(x(temp) - 2, bar.top() - 6, 4, bar.height() + 12), 2, 2)
            p.setFont(small)
            p.setPen(col)
            p.drawText(QtCore.QRectF(pad, bar.bottom() + 4, 200, 16), Qt.AlignmentFlag.AlignLeft,
                       f"{self.sensor_label} {temp:.0f}°C")


# ------------------------------------------------------------ curve editor
class _DragGraph(pg.GraphItem):
    """Curve points you can drag. Points can't pass their neighbours."""

    def __init__(self, on_change):
        super().__init__()
        self.on_change = on_change
        self.pts = np.zeros((0, 2))
        self._drag = None

    def set_points(self, pts):
        self.pts = np.array(pts, dtype=float)
        self._refresh()

    def _refresh(self):
        n = len(self.pts)
        adj = np.array([[i, i + 1] for i in range(n - 1)], dtype=int) if n > 1 else np.zeros((0, 2), dtype=int)
        super().setData(pos=self.pts, adj=adj, size=14, symbol="o", pxMode=True,
                        symbolBrush=pg.mkBrush(ACCENT), symbolPen=pg.mkPen(TEXT, width=1.5),
                        pen=pg.mkPen(ACCENT, width=2), data=np.arange(n))

    def mouseDragEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            ev.ignore()
            return
        if ev.isStart():
            hits = self.scatter.pointsAt(ev.buttonDownPos())
            if len(hits) == 0:
                ev.ignore()
                return
            self._drag = int(hits[0].data())
        elif self._drag is None:
            ev.ignore()
            return
        i, pos = self._drag, ev.pos()
        lo = self.pts[i - 1][0] + 1 if i > 0 else 20
        hi = self.pts[i + 1][0] - 1 if i < len(self.pts) - 1 else 110
        self.pts[i] = [round(min(max(pos.x(), lo), hi)), round(min(max(pos.y(), 0), 100))]
        self._refresh()
        ev.accept()
        if ev.isFinish():
            self._drag = None
        self.on_change(self.pts.tolist())


class CurveEditor(QtWidgets.QWidget):
    changed = QtCore.Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.plot = pg.PlotWidget()
        self.plot.setMouseEnabled(False, False)
        self.plot.setMenuEnabled(False)
        self.plot.hideButtons()
        self.plot.setXRange(20, 110, padding=0.02)
        self.plot.setYRange(0, 100, padding=0.04)
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setLabel("bottom", "Temperature", units="°C")
        self.plot.setLabel("left", "Fan speed", units="%")
        self.plot.setFixedHeight(280)
        self.graph = _DragGraph(self._emit)
        self.plot.addItem(self.graph)
        self.now_line = pg.InfiniteLine(angle=90, pen=pg.mkPen("#E0B454", width=1, style=Qt.PenStyle.DashLine))
        self.now_line.hide()
        self.plot.addItem(self.now_line)

        add = QtWidgets.QPushButton("Add point")
        remove = QtWidgets.QPushButton("Remove last point")
        add.clicked.connect(self._add)
        remove.clicked.connect(self._remove)
        hint = QtWidgets.QLabel("Drag the points to shape the curve. The dashed line is the current temperature.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        buttons = QtWidgets.QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addStretch()
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.plot)
        lay.addWidget(hint)
        lay.addLayout(buttons)

    def set_points(self, pts):
        self.graph.set_points(pts)

    def set_current_temp(self, t):
        if t is None:
            self.now_line.hide()
        else:
            self.now_line.setValue(t)
            self.now_line.show()

    def _emit(self, pts):
        self.changed.emit([[float(a), float(b)] for a, b in pts])

    def _add(self):
        pts = self.graph.pts.tolist()
        if len(pts) >= 10:
            return
        last = pts[-1] if pts else [40, 30]
        if last[0] >= 108:
            return
        pts.append([min(110, last[0] + 5), min(100, last[1] + 10)])
        self.graph.set_points(pts)
        self._emit(pts)

    def _remove(self):
        pts = self.graph.pts.tolist()
        if len(pts) > 2:
            pts.pop()
            self.graph.set_points(pts)
            self._emit(pts)


# ------------------------------------------------------------ group editor
class GroupEditor(QtWidgets.QWidget):
    changed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.group = None
        self._loading = False

        self.name = QtWidgets.QLineEdit()
        self.enabled = QtWidgets.QCheckBox("Let this app control these fans")
        self.fans = QtWidgets.QListWidget()
        self.sensors = QtWidgets.QListWidget()
        for w in (self.fans, self.sensors):
            w.setMinimumHeight(140)

        self.mode_simple = QtWidgets.QRadioButton("Two speeds (normal and boost)")
        self.mode_curve = QtWidgets.QRadioButton("Curve")

        def spin(lo, hi, suffix, step=1):
            s = GuardedSpinBox()
            s.setRange(lo, hi)
            s.setSuffix(suffix)
            s.setSingleStep(step)
            s.setMaximumWidth(190)
            return s

        self.low = spin(0, 100, " %", 5)
        self.high = spin(0, 100, " %", 5)
        self.on_temp = spin(20, 110, " °C")
        self.off_temp = spin(20, 110, " °C")
        self.hold_up = spin(0, 600, " s")
        self.hold_down = spin(0, 600, " s")
        self.ignore_blips = spin(0, 30, " s")
        self.ignore_blips.setToolTip("A countdown only restarts if the temperature stays on the "
                                     "wrong side for longer than this. Shorter spikes are ignored.")
        self.smoothing = spin(0, 120, " s")
        self.min_pct = spin(0, 100, " %", 5)
        self.ramp_up = spin(1, 100, " % per second")
        self.ramp_down = spin(1, 100, " % per second")
        self.curve = CurveEditor()

        simple_box = QtWidgets.QGroupBox("Two speeds")
        f = QtWidgets.QFormLayout(simple_box)
        f.addRow("Normal speed", self.low)
        f.addRow("Boost speed", self.high)
        f.addRow("Boost when temperature reaches", self.on_temp)
        f.addRow("Back to normal below", self.off_temp)
        f.addRow("Wait before boosting", self.hold_up)
        f.addRow("Wait before going back", self.hold_down)
        f.addRow("Ignore spikes shorter than", self.ignore_blips)

        curve_box = QtWidgets.QGroupBox("Curve")
        cl = QtWidgets.QVBoxLayout(curve_box)
        cl.addWidget(self.curve)
        cf = QtWidgets.QFormLayout()
        cf.addRow("Temperature averaging", self.smoothing)
        cl.addLayout(cf)

        self.mode_stack = QtWidgets.QStackedWidget()
        self.mode_stack.addWidget(simple_box)
        self.mode_stack.addWidget(curve_box)
        self.mode_stack.currentChanged.connect(self._fit_stack)
        self._fit_stack(0)

        safety = QtWidgets.QGroupBox("Limits")
        sf = QtWidgets.QFormLayout(safety)
        sf.addRow("Never slower than", self.min_pct)
        sf.addRow("Speed up by at most", self.ramp_up)
        sf.addRow("Slow down by at most", self.ramp_down)

        top = QtWidgets.QFormLayout()
        top.addRow("Name", self.name)
        top.addRow("", self.enabled)

        lists = QtWidgets.QHBoxLayout()
        fan_col = QtWidgets.QVBoxLayout()
        fan_col.addWidget(QtWidgets.QLabel("Fans in this group"))
        fan_col.addWidget(self.fans)
        sen_col = QtWidgets.QVBoxLayout()
        sen_col.addWidget(QtWidgets.QLabel("Follow the hottest of"))
        sen_col.addWidget(self.sensors)
        lists.addLayout(fan_col)
        lists.addLayout(sen_col)

        modes = QtWidgets.QHBoxLayout()
        modes.addWidget(QtWidgets.QLabel("How the speed is chosen:"))
        modes.addWidget(self.mode_simple)
        modes.addWidget(self.mode_curve)
        modes.addStretch()

        inner = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(inner)
        lay.addLayout(top)
        lay.addLayout(lists)
        lay.addLayout(modes)
        lay.addWidget(self.mode_stack)
        lay.addWidget(safety)
        lay.addStretch()
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setWidget(inner)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self.name.textEdited.connect(self._store)
        self.enabled.toggled.connect(self._store)
        self.fans.itemChanged.connect(self._store)
        self.sensors.itemChanged.connect(self._store)
        self.mode_simple.toggled.connect(self._store)
        for s in (self.low, self.high, self.on_temp, self.off_temp, self.hold_up, self.hold_down,
                  self.ignore_blips,
                  self.smoothing, self.min_pct, self.ramp_up, self.ramp_down):
            s.valueChanged.connect(self._store)
        self.curve.changed.connect(self._curve_changed)

    # fans: list of (id, label, note_or_None). note means it's used elsewhere.
    def load(self, group: dict, fans, sensors):
        self._loading = True
        self.group = group
        self.name.setText(group["name"])
        self.enabled.setChecked(group["enabled"])
        self.fans.clear()
        for fid, label, used_by in fans:
            item = QtWidgets.QListWidgetItem(label if not used_by else f"{label}  (in {used_by})")
            item.setData(Qt.ItemDataRole.UserRole, fid)
            item.setToolTip(fid)
            flags = Qt.ItemFlag.ItemIsUserCheckable
            if not used_by or fid in group["fans"]:
                flags |= Qt.ItemFlag.ItemIsEnabled
            item.setFlags(flags)
            item.setCheckState(Qt.CheckState.Checked if fid in group["fans"] else Qt.CheckState.Unchecked)
            self.fans.addItem(item)
        self.sensors.clear()
        for sid, label in sensors:
            item = QtWidgets.QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, sid)
            item.setToolTip(sid)
            item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(Qt.CheckState.Checked if sid in group["sensors"] else Qt.CheckState.Unchecked)
            self.sensors.addItem(item)
        (self.mode_simple if group["mode"] == "simple" else self.mode_curve).setChecked(True)
        self.mode_stack.setCurrentIndex(0 if group["mode"] == "simple" else 1)
        s = group["simple"]
        for w, k in ((self.low, "low"), (self.high, "high"), (self.on_temp, "on_temp"),
                     (self.off_temp, "off_temp"), (self.hold_up, "hold_up"), (self.hold_down, "hold_down"),
                     (self.ignore_blips, "ignore_blips")):
            w.setValue(int(round(s[k])))
        self.smoothing.setValue(int(round(group["curve"]["smoothing"])))
        self.curve.set_points(group["curve"]["points"])
        self.min_pct.setValue(int(round(group["min_percent"])))
        self.ramp_up.setValue(int(round(group["ramp_up"])))
        self.ramp_down.setValue(int(round(group["ramp_down"])))
        self._loading = False

    def _fit_stack(self, index):
        ignored = QtWidgets.QSizePolicy.Policy.Ignored
        preferred = QtWidgets.QSizePolicy.Policy.Preferred
        for i in range(self.mode_stack.count()):
            pol = preferred if i == index else ignored
            self.mode_stack.widget(i).setSizePolicy(preferred, pol)
        self.mode_stack.adjustSize()

    def _checked(self, lw):
        return [lw.item(i).data(Qt.ItemDataRole.UserRole) for i in range(lw.count())
                if lw.item(i).checkState() == Qt.CheckState.Checked]

    def _store(self, *_):
        if self._loading or self.group is None:
            return
        g = self.group
        g["name"] = self.name.text().strip() or "Unnamed group"
        g["enabled"] = self.enabled.isChecked()
        g["fans"] = self._checked(self.fans)
        g["sensors"] = self._checked(self.sensors)
        g["mode"] = "simple" if self.mode_simple.isChecked() else "curve"
        self.mode_stack.setCurrentIndex(0 if g["mode"] == "simple" else 1)
        g["simple"] = {"low": self.low.value(), "high": self.high.value(),
                       "on_temp": self.on_temp.value(), "off_temp": self.off_temp.value(),
                       "hold_up": self.hold_up.value(), "hold_down": self.hold_down.value(),
                       "ignore_blips": self.ignore_blips.value()}
        g["curve"]["smoothing"] = self.smoothing.value()
        g["min_percent"] = self.min_pct.value()
        g["ramp_up"] = self.ramp_up.value()
        g["ramp_down"] = self.ramp_down.value()
        self.changed.emit()

    def _curve_changed(self, pts):
        if self.group is not None and not self._loading:
            self.group["curve"]["points"] = pts
            self.changed.emit()


# ------------------------------------------------------------ main window
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, socket_path: str):
        super().__init__()
        self.setWindowTitle("Fan Controller")
        self.resize(1100, 760)
        self.client = Client(socket_path)
        self.status = None
        self.service_cfg = None      # what the service is running
        self.cfg = None              # the copy being edited
        self.dirty = False
        self.controllable = []
        self.temp_sensors = []
        self.labels = {}
        self.history = deque(maxlen=4000)
        self._fan_ids = []
        self.show_hidden = False
        self._sensor_ids = []
        self._meters = {}

        self.stack = QtWidgets.QStackedWidget()
        self.setCentralWidget(self.stack)
        self.stack.addWidget(self._build_offline())
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self._build_overview(), "Overview")
        self.tabs.addTab(self._build_groups(), "Fan groups")
        self.tabs.addTab(self._build_history(), "History")
        self.stack.addWidget(self.tabs)

        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(1000)
        self.hist_timer = QtCore.QTimer(self)
        self.hist_timer.timeout.connect(self.fetch_history)
        self.hist_timer.start(2000)
        self.tick()

    # ---------------------------------------------------------- pages
    def _build_offline(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.addStretch()
        self.offline_title = QtWidgets.QLabel("Can't reach the fan service")
        self.offline_title.setObjectName("heading")
        self.offline_detail = QtWidgets.QLabel()
        self.offline_detail.setWordWrap(True)
        self.offline_detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hint = QtWidgets.QLabel("Start it with:  sudo systemctl start fan-controller\n"
                                "This window will connect on its own once it's running.")
        hint.setObjectName("muted")
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        for x in (self.offline_title, self.offline_detail, hint):
            x.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(x)
        lay.addStretch()
        return w

    def _build_overview(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(12)
        self.banner = QtWidgets.QLabel()
        self.banner.setWordWrap(True)
        self.banner.setMargin(4)
        self.banner.hide()
        lay.addWidget(self.banner)

        self.meter_box = QtWidgets.QVBoxLayout()
        self.meter_box.setSpacing(8)
        self.no_groups = QtWidgets.QLabel("No fan groups yet. Every fan is on BIOS control. "
                                          "Open Fan groups to set one up.")
        self.no_groups.setObjectName("muted")
        self.meter_box.addWidget(self.no_groups)
        lay.addLayout(self.meter_box)
        lay.addWidget(self._build_power_panel())

        cols = QtWidgets.QHBoxLayout()
        cols.setSpacing(12)

        temp_col = QtWidgets.QVBoxLayout()
        temp_col.addWidget(self._heading("Temperatures"))
        self.temp_table = QtWidgets.QTableWidget(0, 2)
        self.temp_table.setHorizontalHeaderLabels(["Sensor", "Now"])
        self._table_style(self.temp_table)
        self.temp_table.cellDoubleClicked.connect(lambda r, c: self._rename(self._sensor_ids, r))
        temp_col.addWidget(self.temp_table)

        fan_col = QtWidgets.QVBoxLayout()
        fan_col.addWidget(self._heading("Fans"))
        self.fan_table = QtWidgets.QTableWidget(0, 5)
        self.fan_table.setHorizontalHeaderLabels(["Fan", "Speed", "Power", "Controlled by", ""])
        self._table_style(self.fan_table)
        self.fan_table.cellDoubleClicked.connect(lambda r, c: self._fan_settings(r))
        fan_col.addWidget(self.fan_table)
        self.hidden_btn = QtWidgets.QPushButton()
        self.hidden_btn.clicked.connect(self._toggle_hidden)
        self.hidden_btn.hide()
        hb = QtWidgets.QHBoxLayout()
        hb.addWidget(self.hidden_btn)
        hb.addStretch()
        fan_col.addLayout(hb)
        tip = QtWidgets.QLabel("Double-click a fan to rename it or mark it as a pump. Identify stops a "
                               "fan for 6 seconds so you can see which one it is. Pumps are never "
                               "stopped; they run at full speed instead.")
        tip.setObjectName("muted")
        tip.setWordWrap(True)
        fan_col.addWidget(tip)

        cols.addLayout(temp_col, 2)
        cols.addLayout(fan_col, 3)
        lay.addLayout(cols, 1)
        return w

    def _build_groups(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)
        lay.setContentsMargins(14, 14, 14, 14)
        lay.setSpacing(14)

        left = QtWidgets.QVBoxLayout()
        left.addWidget(self._heading("Groups"))
        self.group_list = QtWidgets.QListWidget()
        self.group_list.setFixedWidth(230)
        self.group_list.currentRowChanged.connect(self._select_group)
        left.addWidget(self.group_list, 1)
        add = QtWidgets.QPushButton("New group")
        self.remove_btn = QtWidgets.QPushButton("Delete group")
        add.clicked.connect(self._add_group)
        self.remove_btn.clicked.connect(self._remove_group)
        left.addWidget(add)
        left.addWidget(self.remove_btn)

        right = QtWidgets.QVBoxLayout()
        self.editor = GroupEditor()
        self.editor.changed.connect(self._edited)
        self.empty_editor = QtWidgets.QLabel("Create a group to choose which fans this app controls "
                                             "and which temperature they follow.")
        self.empty_editor.setObjectName("muted")
        self.empty_editor.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.editor_stack = QtWidgets.QStackedWidget()
        self.editor_stack.addWidget(self.empty_editor)
        self.editor_stack.addWidget(self.editor)
        right.addWidget(self.editor_stack, 1)

        bar = QtWidgets.QHBoxLayout()
        self.save_msg = QtWidgets.QLabel()
        self.save_msg.setWordWrap(True)
        self.discard_btn = QtWidgets.QPushButton("Discard changes")
        self.save_btn = QtWidgets.QPushButton("Save and apply")
        self.save_btn.setObjectName("primary")
        self.discard_btn.clicked.connect(self._discard)
        self.save_btn.clicked.connect(self._save)
        bar.addWidget(self.save_msg, 1)
        bar.addWidget(self.discard_btn)
        bar.addWidget(self.save_btn)
        right.addLayout(bar)

        lay.addLayout(left)
        lay.addLayout(right, 1)
        self._set_dirty(False)
        return w

    def _build_history(self):
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(14, 14, 14, 14)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(QtWidgets.QLabel("Show the last"))
        self.range_box = GuardedComboBox()
        for label, mins in (("10 minutes", 10), ("30 minutes", 30), ("60 minutes", 60)):
            self.range_box.addItem(label, mins)
        self.range_box.setCurrentIndex(1)
        self.range_box.currentIndexChanged.connect(self._redraw_history)
        top.addWidget(self.range_box)
        top.addStretch()
        note = QtWidgets.QLabel("The service keeps the last hour. Longer logs are saved to "
                                "/var/lib/fan-controller/history.csv")
        note.setObjectName("muted")
        top.addWidget(note)
        export = QtWidgets.QPushButton("Export as CSV")
        export.clicked.connect(self._export)
        top.addWidget(export)
        lay.addLayout(top)

        self.temp_plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        self.temp_plot.setLabel("left", "Temperature", units="°C")
        self.temp_plot.showGrid(x=True, y=True, alpha=0.15)
        self.temp_plot.addLegend(offset=(10, 10))
        self.fan_plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        self.fan_plot.setLabel("left", "Fan speed", units="%")
        self.fan_plot.setYRange(0, 100)
        self.fan_plot.showGrid(x=True, y=True, alpha=0.15)
        self.fan_plot.addLegend(offset=(10, 10))
        self.fan_plot.setXLink(self.temp_plot)
        for plot in (self.temp_plot, self.fan_plot):
            plot.getAxis("left").setWidth(60)
        lay.addWidget(self.temp_plot, 3)
        lay.addWidget(self.fan_plot, 2)
        self._temp_curves = {}
        self._fan_curves = {}
        return w

    # ---------------------------------------------------------- helpers
    def _heading(self, text):
        l = QtWidgets.QLabel(text)
        l.setObjectName("heading")
        return l

    def _table_style(self, t):
        t.verticalHeader().hide()
        t.setShowGrid(False)
        t.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.NoSelection)
        t.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        h = t.horizontalHeader()
        h.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        for i in range(1, t.columnCount()):
            h.setSectionResizeMode(i, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        h.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft)

    def _item(self, text, colour=None):
        it = QtWidgets.QTableWidgetItem(text)
        if colour is not None:
            it.setForeground(colour)
        return it

    # ---------------------------------------------------------- polling
    def tick(self):
        try:
            st = self.client.request("status")
            self.labels = {x["id"]: x["label"] for x in st["sensors"] + st["fans"]}
            if self.service_cfg is None:
                self._load_config()
        except ServiceUnavailable as e:
            self.offline_detail.setText(str(e))
            self.stack.setCurrentIndex(0)
            self.service_cfg = None
            return
        self.status = st
        self.stack.setCurrentIndex(1)
        self._update_banner(st)
        self._update_meters(st)
        self._update_temps(st)
        self._update_fans(st)
        self._update_power(st)
        self._update_editor_live(st)

    def _load_config(self):
        resp = self.client.request("get_config")
        self.service_cfg = resp["config"]
        self.controllable = resp["controllable_fans"]
        self.temp_sensors = resp["temp_sensors"]
        if not self.dirty:
            self.cfg = copy.deepcopy(self.service_cfg)
            self._refresh_group_list()

    def fetch_history(self):
        if self.status is None:
            return
        since = self.history[-1]["t"] if self.history else 0
        try:
            samples = self.client.request("history", since=since)["samples"]
        except ServiceUnavailable:
            return
        self.history.extend(samples)
        if self.tabs.currentIndex() == 2:
            self._redraw_history()

    # ---------------------------------------------------------- overview
    def _update_banner(self, st):
        if st.get("blocked"):
            names = ", ".join("CoolerControl" if c == "coolercontrold" else c for c in st["conflicts"])
            self.banner.setObjectName("banner")
            self.banner.setText(f"{names} is running, so this app is only watching for now. "
                                "Two fan controllers would fight each other. Stop it with "
                                "sudo systemctl disable --now coolercontrold to let this app take over.")
        elif st.get("dry_run"):
            self.banner.setObjectName("info")
            self.banner.setText("Test mode. The service shows what it would do, but never changes a fan speed.")
        else:
            self.banner.hide()
            return
        self.banner.style().unpolish(self.banner)
        self.banner.style().polish(self.banner)
        self.banner.show()

    def _update_meters(self, st):
        groups = self.service_cfg["groups"] if self.service_cfg else []
        states = {g["name"]: g for g in st["groups"]}
        names = [g["name"] for g in groups]
        if list(self._meters) != names:
            for m in self._meters.values():
                m.setParent(None)
            self._meters = {}
            for n in names:
                m = BoostMeter()
                self._meters[n] = m
                self.meter_box.addWidget(m)
        self.no_groups.setVisible(not groups)
        for g in groups:
            sensor = g["sensors"][0] if len(g["sensors"]) == 1 else None
            label = self.labels.get(sensor, "") if sensor else "Hottest"
            self._meters[g["name"]].set_data(g, states.get(g["name"]), label)

    def _update_temps(self, st):
        rows = st["sensors"]
        ids = [s["id"] for s in rows]
        if ids != self._sensor_ids:
            self._sensor_ids = ids
            self.temp_table.setRowCount(len(rows))
        for r, s in enumerate(rows):
            v = s["value"]
            if s["kind"] == "power":
                text, col = ("n/a" if v is None else f"{v:.0f} W"), QtGui.QColor(TEXT)
            else:
                text, col = ("n/a" if v is None else f"{v:.1f} °C"), temp_colour(v)
            name = self._item(s["label"])
            name.setToolTip(s["id"] if v is not None else f"{s['id']}: no reading right now")
            self.temp_table.setItem(r, 0, name)
            self.temp_table.setItem(r, 1, self._item(text, col))

    def _toggle_hidden(self):
        self.show_hidden = not self.show_hidden
        self.tick()

    def _update_fans(self, st):
        hidden = set(self.service_cfg.get("hidden", [])) if self.service_cfg else set()
        n_hidden = sum(1 for f in st["fans"] if f["id"] in hidden)
        rows = [f for f in st["fans"] if self.show_hidden or f["id"] not in hidden]
        self.hidden_btn.setVisible(n_hidden > 0)
        self.hidden_btn.setText("Hide them again" if self.show_hidden
                                else f"Show hidden fans ({n_hidden})")
        ids = [f["id"] for f in rows]
        if ids != self._fan_ids:
            self._fan_ids = ids
            self.fan_table.setRowCount(0)        # clears old Identify buttons
            self.fan_table.setRowCount(len(rows))
            for r, f in enumerate(rows):
                if f["controllable"]:
                    b = QtWidgets.QPushButton("Identify")
                    b.setToolTip("Stop this fan for 6 seconds so you can see which one it is")
                    b.clicked.connect(lambda _=False, fid=f["id"]: self._identify(fid))
                    self.fan_table.setCellWidget(r, 4, b)
        for r, f in enumerate(rows):
            rpm = "n/a" if f["rpm"] is None else ("stopped" if f["rpm"] == 0 else f"{f['rpm']} rpm")
            pct = "" if f["percent"] is None else f"{f['percent']:.0f}%"
            name = self._item(f["label"] + ("  (pump)" if f.get("pump") else "")
                              + (f"  (follows {f['follows_label']})" if f.get("follows") else "")
                              + ("  (hidden)" if f["id"] in hidden else ""))
            name.setToolTip(f["id"])
            self.fan_table.setItem(r, 0, name)
            button = self.fan_table.cellWidget(r, 4)
            if button is not None:
                button.setToolTip("Run this pump at full speed for 6 seconds" if f.get("pump")
                                  else "Stop this fan for 6 seconds so you can see which one it is")
            self.fan_table.setItem(r, 1, self._item(rpm, QtGui.QColor(MUTED) if f["rpm"] in (None, 0) else None))
            self.fan_table.setItem(r, 2, self._item(pct))
            by = f["controlled_by"]
            col = QtGui.QColor(ACCENT) if by not in ("BIOS", "GPU", "Kraken") else QtGui.QColor(MUTED)
            if f.get("error"):
                by, col = "Error: " + f["error"], QtGui.QColor("#F08A8A")
            self.fan_table.setItem(r, 3, self._item(by, col))

    def _identify(self, fid):
        try:
            resp = self.client.request("identify", fan=fid, seconds=6)
        except ServiceUnavailable as e:
            resp = {"ok": False, "error": str(e)}
        if not resp.get("ok"):
            QtWidgets.QMessageBox.information(self, "Can't identify that fan", resp.get("error", ""))

    def _fan_settings(self, row):
        if row >= len(self._fan_ids) or self.service_cfg is None:
            return
        fid = self._fan_ids[row]
        fan = next((f for f in self.status["fans"] if f["id"] == fid), None)
        if fan is None:
            return
        pump_min = self.service_cfg.get("pump_min", 60)

        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Fan settings")
        form = QtWidgets.QFormLayout(dlg)
        name = QtWidgets.QLineEdit(fan["label"])
        name.setPlaceholderText(fan["default_label"])
        form.addRow("Name", name)
        form.addRow("", self._muted_label(f"Connected to {fan['default_label']}. "
                                          "Leave the name empty to use that."))
        builtin = fan.get("builtin_pump", False)
        pump = QtWidgets.QCheckBox("This is a pump (reported by the cooler)" if builtin
                                   else "This is a pump")
        pump.setChecked(builtin or fid in self.service_cfg["pumps"])
        pump.setEnabled(not builtin)
        pump_floor = GuardedSpinBox()
        pump_floor.setRange(30, 100)
        pump_floor.setSingleStep(5)
        pump_floor.setSuffix(" %")
        pump_floor.setMaximumWidth(120)
        pump_floor.setValue(int(round(pump_min)))
        if fan["controllable"]:
            form.addRow("", pump)
            form.addRow("Pumps never below", pump_floor)
            form.addRow("", self._muted_label(
                "This minimum applies to every pump, whatever its group says. "
                "Identify runs a pump at full speed instead of stopping it."))
            pump.toggled.connect(pump_floor.setEnabled)
            pump_floor.setEnabled(pump.isChecked())
        follows = None
        if not fan["controllable"]:
            follows = GuardedComboBox()
            follows.addItem("Nothing (speed reading only)", None)
            for other in self.status["fans"]:
                if other["controllable"]:
                    follows.addItem(other["label"], other["id"])
            current = self.service_cfg.get("links", {}).get(fid)
            follows.setCurrentIndex(max(0, follows.findData(current)) if current else 0)
            form.addRow("Follows", follows)
            form.addRow("", self._muted_label(
                "This app can't set this fan's speed directly. If it copies another "
                "header's speed (like CPU_OPT copying CPU_FAN on ASUS boards), pick that "
                "header here and control that one instead."))
        hide = QtWidgets.QCheckBox("Hide from the list")
        hide.setChecked(fid in self.service_cfg.get("hidden", []))
        form.addRow("", hide)
        form.addRow("", self._muted_label(
            "Useful for duplicate readings, like a pump's speed wire on a fan header. "
            "Hidden fans can be shown again from below the fans list."))
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Save
                                             | QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        dlg.setMinimumWidth(420)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return

        cfg = copy.deepcopy(self.service_cfg)
        if name.text().strip():
            cfg["names"][fid] = name.text().strip()
        else:
            cfg["names"].pop(fid, None)
        pumps = set(cfg["pumps"])
        if fan["controllable"]:
            (pumps.add if pump.isChecked() else pumps.discard)(fid)
        cfg["pumps"] = sorted(pumps)
        if fan["controllable"] and pump.isChecked():
            cfg["pump_min"] = pump_floor.value()
        if follows is not None:
            links = dict(cfg.get("links", {}))
            if follows.currentData():
                links[fid] = follows.currentData()
            else:
                links.pop(fid, None)
            cfg["links"] = links
        hidden = set(cfg.get("hidden", []))
        (hidden.add if hide.isChecked() else hidden.discard)(fid)
        cfg["hidden"] = sorted(hidden)
        self._save_settings_only(cfg, "Couldn't save fan settings")

    def _muted_label(self, text):
        l = QtWidgets.QLabel(text)
        l.setObjectName("muted")
        l.setWordWrap(True)
        return l

    def _save_settings_only(self, cfg, error_title):
        """Save names/pumps/power limit without touching any unsaved group edits."""
        try:
            resp = self.client.request("set_config", config=cfg)
        except ServiceUnavailable as e:
            resp = {"ok": False, "error": str(e)}
        if not resp.get("ok"):
            QtWidgets.QMessageBox.warning(self, error_title, resp.get("error", ""))
            return False
        self.service_cfg = resp["config"]
        if self.cfg is not None:
            for key in ("names", "pumps", "pump_min", "hidden", "links", "gpu_power_cap"):
                self.cfg[key] = copy.deepcopy(self.service_cfg[key])
        if not self.dirty:
            self._refresh_group_list()
        self.tick()
        return True

    # ---------------------------------------------------------- GPU power limit
    def _build_power_panel(self):
        self.power_panel = QtWidgets.QFrame()
        self.power_panel.setObjectName("panel")
        lay = QtWidgets.QVBoxLayout(self.power_panel)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        top = QtWidgets.QHBoxLayout()
        title = QtWidgets.QLabel("GPU power limit")
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        self.power_draw = QtWidgets.QLabel()
        top.addWidget(title)
        top.addStretch()
        top.addWidget(self.power_draw)
        lay.addLayout(top)

        row = QtWidgets.QHBoxLayout()
        self.power_slider = GuardedSlider(Qt.Orientation.Horizontal)
        self.power_slider.setSingleStep(5)
        self.power_slider.setPageStep(10)
        self.power_slider.setTickPosition(QtWidgets.QSlider.TickPosition.TicksBelow)
        self.power_slider.setTickInterval(10)
        self.power_slider.valueChanged.connect(self._power_moved)
        self.power_value = QtWidgets.QLabel()
        self.power_value.setMinimumWidth(60)
        self.power_apply = QtWidgets.QPushButton("Apply")
        self.power_apply.setObjectName("primary")
        self.power_apply.clicked.connect(self._power_save)
        self.power_reset = QtWidgets.QPushButton("Reset to card default")
        self.power_reset.clicked.connect(self._power_reset_default)
        row.addWidget(self.power_slider, 1)
        row.addWidget(self.power_value)
        row.addWidget(self.power_apply)
        row.addWidget(self.power_reset)
        lay.addLayout(row)

        self.power_note = QtWidgets.QLabel()
        self.power_note.setObjectName("muted")
        self.power_note.setWordWrap(True)
        lay.addWidget(self.power_note)

        self._power_dirty = False
        self.power_panel.hide()
        return self.power_panel

    def _power_moved(self, value):
        self.power_value.setText(f"{value} W")
        if not self._power_setting:
            self._power_dirty = True
            self.power_apply.setEnabled(True)

    _power_setting = False

    def _update_power(self, st):
        p = st.get("gpu_power")
        if not p or p.get("min") is None or p.get("max") is None:
            self.power_panel.hide()
            return
        self.power_panel.show()
        lo, hi = int(round(p["min"])), int(round(p["max"]))
        target, current = p.get("target"), p.get("current")
        self._power_setting = True
        self.power_slider.setRange(lo, hi)
        if not self._power_dirty:
            shown = target if target is not None else current
            if shown is not None:
                self.power_slider.setValue(int(round(shown)))
        self._power_setting = False
        self.power_value.setText(f"{self.power_slider.value()} W")
        self.power_apply.setEnabled(self._power_dirty)
        self.power_reset.setEnabled(target is not None)

        draw = p.get("draw")
        now = "unknown" if current is None else f"{current:.0f} W"
        self.power_draw.setText(f"Limit now {now}" + ("" if draw is None else f", drawing {draw:.0f} W"))
        default = p.get("default")
        span = f"The card allows {lo} to {hi} W" + ("" if default is None else f", default {default:.0f} W")
        if p.get("error"):
            self.power_note.setObjectName("error")
            note = f"Couldn't set the limit: {p['error']}"
        elif self._power_dirty:
            self.power_note.setObjectName("muted")
            note = f"Not applied yet. Press Apply to set {self.power_slider.value()} W. {span}."
        elif target is None:
            self.power_note.setObjectName("muted")
            note = f"Not managed: the card uses its own setting. {span}."
        else:
            self.power_note.setObjectName("muted")
            note = (f"Kept at {target:.0f} W, including after reboots and driver resets. {span}.")
            if st.get("dry_run"):
                note += " Test mode: the card isn't actually changed."
        self.power_note.setText(note)
        self.power_note.style().unpolish(self.power_note)
        self.power_note.style().polish(self.power_note)

    def _power_save(self):
        if self.service_cfg is None:
            return
        cfg = copy.deepcopy(self.service_cfg)
        cfg["gpu_power_cap"] = self.power_slider.value()
        if self._save_settings_only(cfg, "Couldn't set the power limit"):
            self._power_dirty = False
            self.tick()

    def _power_reset_default(self):
        if self.service_cfg is None:
            return
        cfg = copy.deepcopy(self.service_cfg)
        cfg["gpu_power_cap"] = None
        if self._save_settings_only(cfg, "Couldn't reset the power limit"):
            self._power_dirty = False
            self.tick()

    def _rename(self, ids, row):
        if row >= len(ids) or self.service_cfg is None:
            return
        sid = ids[row]
        current = self.labels.get(sid, sid)
        text, ok = QtWidgets.QInputDialog.getText(self, "Rename", f"New name for {sid}\n"
                                                  "(leave empty to use the original name)",
                                                  text=current)
        if not ok:
            return
        cfg = copy.deepcopy(self.service_cfg)
        if text.strip():
            cfg["names"][sid] = text.strip()
        else:
            cfg["names"].pop(sid, None)
        self._save_settings_only(cfg, "Couldn't rename")

    # ---------------------------------------------------------- groups
    def _refresh_group_list(self, select=None):
        row = self.group_list.currentRow() if select is None else select
        self.group_list.blockSignals(True)
        self.group_list.clear()
        for g in self.cfg["groups"]:
            self.group_list.addItem(g["name"] + ("" if g["enabled"] else "  (off)"))
        self.group_list.blockSignals(False)
        if self.cfg["groups"]:
            self.group_list.setCurrentRow(max(0, min(row, len(self.cfg["groups"]) - 1)))
            self._select_group(self.group_list.currentRow())
        else:
            self.editor_stack.setCurrentIndex(0)
        self.remove_btn.setEnabled(bool(self.cfg["groups"]))

    def _select_group(self, row):
        if self.cfg is None or not (0 <= row < len(self.cfg["groups"])):
            self.editor_stack.setCurrentIndex(0)
            return
        g = self.cfg["groups"][row]
        used = {f: other["name"] for other in self.cfg["groups"] if other is not g and other["enabled"]
                for f in other["fans"]}
        pumps = set(self.cfg.get("pumps", [])) | {
            f["id"] for f in (self.status or {}).get("fans", []) if f.get("builtin_pump")}
        pump_min = self.cfg.get("pump_min", 60)
        hidden = set(self.cfg.get("hidden", []))
        riders = {}
        for follower, leader in self.cfg.get("links", {}).items():
            riders.setdefault(leader, []).append(self.labels.get(follower, follower))
        fans = [(f, self.labels.get(f, f)
                 + (f"  (pump, never below {pump_min:.0f}%)" if f in pumps else "")
                 + "".join(f"  + {r}" for r in riders.get(f, [])),
                 used.get(f)) for f in self.controllable if f not in hidden or f in g["fans"]]
        sensors = [(s, self.labels.get(s, s)) for s in self.temp_sensors]
        self.editor.load(g, fans, sensors)
        self.editor_stack.setCurrentIndex(1)

    def _edited(self):
        row = self.group_list.currentRow()
        if 0 <= row < len(self.cfg["groups"]):
            g = self.cfg["groups"][row]
            self.group_list.item(row).setText(g["name"] + ("" if g["enabled"] else "  (off)"))
        self._set_dirty(True)

    def _add_group(self):
        if self.cfg is None:
            return
        taken = {g["name"] for g in self.cfg["groups"]}
        n = 1
        while f"Group {n}" in taken:
            n += 1
        self.cfg["groups"].append(cfgmod.new_group(f"Group {n}"))
        self._refresh_group_list(select=len(self.cfg["groups"]) - 1)
        self._set_dirty(True)

    def _remove_group(self):
        row = self.group_list.currentRow()
        if self.cfg is None or not (0 <= row < len(self.cfg["groups"])):
            return
        name = self.cfg["groups"][row]["name"]
        if QtWidgets.QMessageBox.question(
                self, "Delete group", f"Delete {name}? Its fans go back to BIOS control once you save.") \
                != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        del self.cfg["groups"][row]
        self._refresh_group_list(select=row - 1)
        self._set_dirty(True)

    def _set_dirty(self, dirty):
        self.dirty = dirty
        self.save_btn.setEnabled(dirty)
        self.discard_btn.setEnabled(dirty)
        if dirty:
            self.save_msg.setObjectName("muted")
            self.save_msg.setText("Unsaved changes. The fans keep their current settings until you save.")
        self.save_msg.style().unpolish(self.save_msg)
        self.save_msg.style().polish(self.save_msg)

    def _save(self):
        try:
            resp = self.client.request("set_config", config=self.cfg)
        except ServiceUnavailable as e:
            resp = {"ok": False, "error": str(e)}
        if resp.get("ok"):
            self.service_cfg = resp["config"]
            self.cfg = copy.deepcopy(self.service_cfg)
            self._set_dirty(False)
            self._refresh_group_list()
            self.save_msg.setObjectName("ok")
            self.save_msg.setText("Saved. The new settings are running now.")
        else:
            self.save_msg.setObjectName("error")
            self.save_msg.setText("Not saved: " + resp.get("error", "unknown problem"))
        self.save_msg.style().unpolish(self.save_msg)
        self.save_msg.style().polish(self.save_msg)

    def _discard(self):
        self.cfg = copy.deepcopy(self.service_cfg)
        self._set_dirty(False)
        self.save_msg.setText("")
        self._refresh_group_list()

    def _update_editor_live(self, st):
        g = self.editor.group
        if g is None:
            return
        readings = {s["id"]: s["value"] for s in st["sensors"]}
        vals = [readings.get(s) for s in g["sensors"] if readings.get(s) is not None]
        self.editor.curve.set_current_temp(max(vals) if vals else None)

    # ---------------------------------------------------------- history
    PREFERRED_TEMPS = ["gpu.junction", "gpu.edge", "gpu.mem", "cpu.tctl", "kraken.coolant", "board.system"]

    def _redraw_history(self):
        if not self.history:
            return
        samples = list(self.history)
        ts = np.array([s["t"] for s in samples])
        present = set(samples[-1]["s"])
        temps = [t for t in self.PREFERRED_TEMPS if t in present]
        for i, sid in enumerate(temps):
            ys = np.array([np.nan if s["s"].get(sid) is None else s["s"][sid] for s in samples])
            if sid not in self._temp_curves:
                self._temp_curves[sid] = self.temp_plot.plot(
                    pen=pg.mkPen(SERIES_COLOURS[i % len(SERIES_COLOURS)], width=2),
                    name=self.labels.get(sid, sid), connect="finite")
            self._temp_curves[sid].setData(ts, ys)

        fans = [f for f in samples[-1]["p"]
                if f == "gpu.fan" or (f in self.controllable and any(s["f"].get(f) for s in samples[-30:]))]
        for i, fid in enumerate(fans):
            ys = np.array([np.nan if s["p"].get(fid) is None else s["p"][fid] for s in samples])
            if fid not in self._fan_curves:
                self._fan_curves[fid] = self.fan_plot.plot(
                    pen=pg.mkPen(SERIES_COLOURS[i % len(SERIES_COLOURS)], width=2),
                    name=self.labels.get(fid, fid), connect="finite")
            self._fan_curves[fid].setData(ts, ys)

        mins = self.range_box.currentData()
        now = ts[-1]
        self.temp_plot.setXRange(now - mins * 60, now, padding=0)

    def _export(self):
        if not self.history:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export history", time.strftime("fan-history-%Y%m%d-%H%M.csv"), "CSV files (*.csv)")
        if not path:
            return
        samples = list(self.history)
        sensors = sorted(samples[-1]["s"])
        fans = sorted(samples[-1]["f"])
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time"] + [self.labels.get(s, s) for s in sensors]
                       + [f"{self.labels.get(f, f)} rpm" for f in fans]
                       + [f"{self.labels.get(f, f)} %" for f in fans])
            for s in samples:
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(s["t"]))]
                           + [s["s"].get(x) for x in sensors]
                           + [s["f"].get(f) for f in fans] + [s["p"].get(f) for f in fans])

    def closeEvent(self, e):
        if self.dirty and QtWidgets.QMessageBox.question(
                self, "Unsaved changes", "You have unsaved group changes. Close without saving?") \
                != QtWidgets.QMessageBox.StandardButton.Yes:
            e.ignore()
            return
        self.client.close()
        e.accept()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fan Controller window")
    ap.add_argument("--socket", default=DEFAULT_SOCKET)
    args, qt_args = ap.parse_known_args(argv)
    app = QtWidgets.QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName("Fan Controller")
    app.setDesktopFileName("fan-controller")
    apply_theme(app)
    win = MainWindow(args.socket)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
