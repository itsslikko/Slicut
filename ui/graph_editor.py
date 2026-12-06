# slicut/ui/graph_editor.py
import math
from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget
from keyframes import BEZIER_PRESETS, cubic_bezier_y


class BezierGraphCanvas(QWidget):
    curve_changed = Signal(tuple)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.p1 = [0.42, 0.0]
        self.p2 = [0.58, 1.0]
        self._dragging = None
        self.setFixedHeight(124)
        self.setMinimumWidth(180)
        self.setMouseTracking(True)

    def set_points(self, x1, y1, x2, y2):
        self.p1 = [float(x1), float(y1)]
        self.p2 = [float(x2), float(y2)]
        self.update()

    def get_points(self) -> tuple:
        return (round(self.p1[0], 2), round(self.p1[1], 2), round(self.p2[0], 2), round(self.p2[1], 2))

    def _box(self) -> QRectF:
        return QRectF(14, 16, max(20, self.width() - 28), max(20, self.height() - 32))

    def _to_screen(self, x: float, y: float) -> QPointF:
        b = self._box()
        return QPointF(b.x() + x * b.width(), b.bottom() - y * b.height())

    def _from_screen(self, pt: QPointF) -> tuple[float, float]:
        b = self._box()
        x = max(0.0, min(1.0, (pt.x() - b.x()) / max(1.0, b.width())))
        y = max(-0.4, min(1.4, (b.bottom() - pt.y()) / max(1.0, b.height())))
        return x, y

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#0E1014"))
        b = self._box()

        painter.setPen(QPen(QColor("#242832"), 1))
        painter.drawRect(b)
        for frac in (0.25, 0.5, 0.75):
            painter.drawLine(QPointF(b.x() + b.width() * frac, b.top()), QPointF(b.x() + b.width() * frac, b.bottom()))
            painter.drawLine(QPointF(b.left(), b.y() + b.height() * frac), QPointF(b.right(), b.y() + b.height() * frac))

        start = self._to_screen(0.0, 0.0)
        end = self._to_screen(1.0, 1.0)
        h1 = self._to_screen(self.p1[0], self.p1[1])
        h2 = self._to_screen(self.p2[0], self.p2[1])

        painter.setPen(QPen(QColor("#64748B"), 1.2, Qt.DashLine))
        painter.drawLine(start, h1)
        painter.drawLine(end, h2)

        path = QPainterPath()
        path.moveTo(start)
        steps = 36
        for i in range(1, steps + 1):
            t = i / steps
            y = cubic_bezier_y(t, self.p1[0], self.p1[1], self.p2[0], self.p2[1])
            path.lineTo(self._to_screen(t, y))
        painter.setPen(QPen(QColor("#E53935"), 2.2))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)

        painter.setPen(QPen(QColor("#FFFFFF"), 1.5))
        painter.setBrush(QBrush(QColor("#F59E0B")))
        painter.drawEllipse(h1, 5.5, 5.5)
        painter.setBrush(QBrush(QColor("#E53935")))
        painter.drawEllipse(h2, 5.5, 5.5)

    def mousePressEvent(self, event):
        pos = event.position()
        h1 = self._to_screen(self.p1[0], self.p1[1])
        h2 = self._to_screen(self.p2[0], self.p2[1])
        if math.hypot(pos.x() - h1.x(), pos.y() - h1.y()) <= 12:
            self._dragging = "p1"
        elif math.hypot(pos.x() - h2.x(), pos.y() - h2.y()) <= 12:
            self._dragging = "p2"

    def mouseMoveEvent(self, event):
        if not self._dragging:
            return
        x, y = self._from_screen(event.position())
        if self._dragging == "p1":
            self.p1 = [x, y]
        else:
            self.p2 = [x, y]
        self.update()
        self.curve_changed.emit(self.get_points())

    def mouseReleaseEvent(self, event):
        self._dragging = None


class BezierGraphEditor(QWidget):
    curve_changed = Signal(tuple)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.addWidget(QLabel("Bezier Speed Curve:"))
        self.lbl_vals = QLabel("(0.42, 0.00, 0.58, 1.00)")
        self.lbl_vals.setStyleSheet("color: #8A909E; font-size: 11px; font-family: monospace;")
        hdr.addStretch()
        hdr.addWidget(self.lbl_vals)
        lay.addLayout(hdr)

        self.canvas = BezierGraphCanvas()
        self.canvas.curve_changed.connect(self._on_curve)
        lay.addWidget(self.canvas)

        prow = QHBoxLayout()
        for label, key in [("Lin", "Linear"), ("Ease", "Smooth (Ease In-Out)"), ("Punch", "Punch (Fast Out)"), ("Bounce", "Bounce")]:
            b = QPushButton(label)
            b.setStyleSheet("padding: 3px 6px; font-size: 11px;")
            b.clicked.connect(lambda _, k=key: self.apply_preset(k))
            prow.addWidget(b)
        lay.addLayout(prow)

    def apply_preset(self, name: str):
        pts = BEZIER_PRESETS.get(name, (0.42, 0.0, 0.58, 1.0))
        self.canvas.set_points(*pts)
        self._on_curve(pts)

    def _on_curve(self, pts: tuple):
        self.lbl_vals.setText(f"({pts[0]:.2f}, {pts[1]:.2f}, {pts[2]:.2f}, {pts[3]:.2f})")
        self.curve_changed.emit(pts)

    def get_bezier(self) -> tuple:
        return self.canvas.get_points()
