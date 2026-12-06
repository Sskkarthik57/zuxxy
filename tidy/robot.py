"""The animated robot: drawn with QPainter, no image files needed."""
import math
import random
import time

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QRadialGradient
from PySide6.QtWidgets import QMenu, QWidget

MOOD_COLORS = {"idle": "#5B8CFF", "thinking": "#FFB020", "working": "#FF8A3D", "happy": "#2ED47A",
               "sad": "#FF5A6E", "waiting": "#B46CFF"}
EYE = QColor("#7CF3FF")


class RobotPainter:
    W, H = 120, 130

    def __init__(self):
        self.mood = "idle"
        self.blink_until = 0.0
        self.next_blink = time.time() + 2.5
        self.wave_until = 0.0
        self.look = [0.0, 0.0]
        self.look_target = [0.0, 0.0]
        self.next_look = time.time() + 3

    def tick(self, now):
        if now > self.next_blink:
            self.blink_until = now + 0.13
            self.next_blink = now + random.uniform(2.2, 5.0)
        if now > self.next_look:
            self.look_target = [random.choice([-3, 0, 0, 3]), random.choice([-2, 0, 0, 1])]
            self.next_look = now + random.uniform(1.5, 4.0)
        for i in range(2):
            self.look[i] += (self.look_target[i] - self.look[i]) * 0.15

    def paint(self, p: QPainter, w, h, t, static=False):
        now = time.time()
        p.setRenderHint(QPainter.Antialiasing)
        s = min(w / self.W, h / self.H)
        p.save()
        p.translate((w - self.W * s) / 2, (h - self.H * s) / 2)
        p.scale(s, s)
        mood = self.mood
        accent = QColor(MOOD_COLORS.get(mood, "#5B8CFF"))
        speed = {"working": 6.0, "thinking": 3.4, "happy": 4.0}.get(mood, 2.2)
        bob = 0 if static else math.sin(t * speed) * (2.0 if mood == "working" else 3.0)
        if mood == "happy" and not static:
            bob = -abs(math.sin(t * 5)) * 5     # little hops

        # shadow
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(20, 30, 60, 50))
        p.drawEllipse(QPointF(60, 124), 24 + bob * 0.8, 4)
        p.translate(0, bob)
        outline = QPen(QColor("#C9D3E8"), 2)

        # arms
        swing = 0 if static else math.sin(t * speed) * 8
        waving = now < self.wave_until and not static
        self._arm(p, QPointF(41, 92), 22 + swing)
        right = (-150 + math.sin(t * 14) * 25) if waving else (-22 - swing)
        if mood == "happy" and not static:
            right = -140 + math.sin(t * 10) * 15
        self._arm(p, QPointF(79, 92), right)

        # body
        grad = QLinearGradient(0, 84, 0, 114)
        grad.setColorAt(0, QColor("#FFFFFF"))
        grad.setColorAt(1, QColor("#E2E8F5"))
        p.setPen(outline)
        p.setBrush(grad)
        p.drawRoundedRect(QRectF(40, 84, 40, 30), 13, 13)
        p.setPen(Qt.NoPen)
        p.setBrush(accent)
        p.drawEllipse(QPointF(60, 99), 4.2, 4.2)

        # antenna
        p.setPen(QPen(QColor("#AEB9CF"), 3, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(60, 24), QPointF(60, 11))
        pulse = 1.0 if static else 0.55 + 0.45 * math.sin(t * (6 if mood in ("thinking", "working") else 3))
        glow = QRadialGradient(QPointF(60, 9), 13)
        gc = QColor(accent)
        gc.setAlpha(int(120 * pulse))
        glow.setColorAt(0, gc)
        glow.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(glow)
        p.drawEllipse(QPointF(60, 9), 13, 13)
        p.setBrush(accent)
        p.drawEllipse(QPointF(60, 9), 5, 5)
        p.setBrush(QColor(255, 255, 255, 170))
        p.drawEllipse(QPointF(58.5, 7.5), 1.6, 1.6)

        # ears
        p.setBrush(QColor("#9DB2FF"))
        p.drawRoundedRect(QRectF(13, 44, 10, 22), 4, 4)
        p.drawRoundedRect(QRectF(97, 44, 10, 22), 4, 4)

        # head
        g2 = QLinearGradient(0, 22, 0, 86)
        g2.setColorAt(0, QColor("#FFFFFF"))
        g2.setColorAt(1, QColor("#E4EAF6"))
        p.setPen(outline)
        p.setBrush(g2)
        p.drawRoundedRect(QRectF(20, 22, 80, 62), 25, 25)
        # face screen
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1C2541"))
        p.drawRoundedRect(QRectF(29, 31, 62, 44), 17, 17)
        p.setBrush(QColor(255, 255, 255, 18))
        p.drawRoundedRect(QRectF(33, 33, 40, 9), 4, 4)

        self._face(p, t, now, static)
        p.restore()

    def _arm(self, p, shoulder, angle):
        p.save()
        p.translate(shoulder)
        p.rotate(angle)
        p.setPen(QPen(QColor("#C9D3E8"), 1.5))
        p.setBrush(QColor("#F3F6FC"))
        p.drawRoundedRect(QRectF(-4.5, -2, 9, 21), 4.5, 4.5)
        p.restore()

    def _face(self, p, t, now, static):
        mood = self.mood
        lx, ly = (0, 0) if static else self.look
        if mood == "thinking":
            lx, ly = 3, -3
        elif mood == "working" and not static:
            lx, ly = math.sin(t * 4) * 4, 0
        ey = 50
        pen = QPen(EYE, 3.2, Qt.SolidLine, Qt.RoundCap)

        if mood == "happy":
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            for x in (47, 73):
                path = QPainterPath(QPointF(x - 6, ey + 3))
                path.quadTo(QPointF(x, ey - 7), QPointF(x + 6, ey + 3))
                p.drawPath(path)
        elif mood == "waiting":
            p.setPen(Qt.NoPen)
            for x in (47, 73):
                p.setBrush(EYE)
                p.drawEllipse(QPointF(x + lx, ey + ly), 6.5, 6.5)
                p.setBrush(QColor("#FFFFFF"))
                p.drawEllipse(QPointF(x + lx + 2, ey + ly - 2.5), 2, 2)
        else:
            open_ = 0.15 if (now < self.blink_until and not static) else 1.0
            eh = (9 if mood == "sad" else 14) * open_
            p.setPen(Qt.NoPen)
            p.setBrush(EYE)
            for x in (47, 73):
                p.drawRoundedRect(QRectF(x - 4.5 + lx, ey - eh / 2 + ly + (2 if mood == "sad" else 0), 9, max(eh, 2)), 4, 4)
            if mood == "sad":
                p.setPen(QPen(EYE, 2.2, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(QPointF(41, 42), QPointF(51, 45))
                p.drawLine(QPointF(79, 42), QPointF(69, 45))

        # blush
        if mood in ("idle", "happy", "waiting"):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 120, 160, 95))
            p.drawEllipse(QPointF(37.5, 62), 4.5, 2.6)
            p.drawEllipse(QPointF(82.5, 62), 4.5, 2.6)

        # mouth
        mp = QPen(EYE, 2.4, Qt.SolidLine, Qt.RoundCap)
        p.setBrush(Qt.NoBrush)
        if mood == "thinking":
            p.setPen(Qt.NoPen)
            for i in range(3):
                a = 0.3 + 0.7 * max(0.0, math.sin(t * 5 - i * 0.9))
                c = QColor(EYE)
                c.setAlphaF(1.0 if static else a)
                p.setBrush(c)
                p.drawEllipse(QPointF(54 + i * 6, 64), 1.8, 1.8)
        elif mood == "working":
            p.setPen(mp)
            p.drawLine(QPointF(56, 64), QPointF(64, 64))
        elif mood == "sad":
            p.setPen(mp)
            path = QPainterPath(QPointF(54, 66))
            path.quadTo(QPointF(60, 61), QPointF(66, 66))
            p.drawPath(path)
        elif mood == "happy":
            p.setPen(Qt.NoPen)
            p.setBrush(EYE)
            path = QPainterPath(QPointF(52, 61))
            path.quadTo(QPointF(60, 71), QPointF(68, 61))
            path.closeSubpath()
            p.drawPath(path)
        else:
            p.setPen(mp)
            path = QPainterPath(QPointF(55, 62.5))
            path.quadTo(QPointF(60, 67), QPointF(65, 62.5))
            p.drawPath(path)


def robot_image(size=256, mood="idle"):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    rp = RobotPainter()
    rp.mood = mood
    p = QPainter(img)
    rp.paint(p, size, size, 0, static=True)
    p.end()
    return img


def robot_pixmap(size, mood="idle"):
    return QPixmap.fromImage(robot_image(size * 2, mood)).scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class RobotWindow(QWidget):
    clicked = Signal()
    moved = Signal()
    new_chat = Signal()
    minimize_requested = Signal()
    hide_requested = Signal()
    quit_requested = Signal()

    FULL = (124, 134)
    ICON = (62, 67)     # docked "icon" size at the bottom of the screen

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.compact = False
        self.setFixedSize(*self.FULL)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Zuxxy · click to chat · drag to move · right-click for menu")
        self.rp = RobotPainter()
        self.t0 = time.time()
        self._mood_token = 0
        self._press = None
        self._start = None
        self._dragging = False
        self.user_moved = False
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)

    # ---- size: full robot <-> small docked icon (keeps its bottom-centre where it is)
    def set_compact(self, compact):
        if compact == self.compact:
            return
        self.compact = compact
        anchor = QPoint(self.x() + self.width() // 2, self.y() + self.height())
        w, h = self.ICON if compact else self.FULL
        self.setFixedSize(w, h)
        self.move(anchor.x() - w // 2, anchor.y() - h)
        self.update()

    # ---- mood
    def set_mood(self, mood, hold_ms=None):
        self.rp.mood = mood
        self._mood_token += 1
        if mood in ("happy", "sad") and hold_ms is None:
            hold_ms = 2600 if mood == "happy" else 3500
        if hold_ms:
            token = self._mood_token
            QTimer.singleShot(hold_ms, lambda: self._revert(token))
        self.update()

    def _revert(self, token):
        if token == self._mood_token:
            self.rp.mood = "idle"

    def wave(self, ms=1800):
        self.rp.wave_until = time.time() + ms / 1000

    # ---- animation
    def showEvent(self, e):
        self.timer.start(33)
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def _tick(self):
        self.rp.tick(time.time())
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        self.rp.paint(p, self.width(), self.height(), time.time() - self.t0)
        p.end()

    # ---- mouse
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._start = self.pos()
            self._dragging = False
        elif e.button() == Qt.RightButton:
            self._menu(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e):
        if self._press is None:
            return
        delta = e.globalPosition().toPoint() - self._press
        if self._dragging or delta.manhattanLength() > 5:
            self._dragging = True
            self.user_moved = True
            self.move(self._start + delta)
            self.moved.emit()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton and self._press is not None:
            if not self._dragging:
                self.clicked.emit()
            self._press = None
            self._dragging = False

    def _menu(self, pos: QPoint):
        m = QMenu(self)
        m.setStyleSheet("QMenu{background:#fff;border:1px solid #E1E5EE;border-radius:8px;padding:4px}"
                        "QMenu::item{padding:6px 18px;border-radius:5px;color:#1E2433}"
                        "QMenu::item:selected{background:#EEF2FF}")
        for label, sig in (("New chat", self.new_chat), ("Minimize to icon  (Esc)", self.minimize_requested),
                           ("Hide to tray", self.hide_requested), ("Quit Zuxxy", self.quit_requested)):
            a = QAction(label, m)
            a.triggered.connect(sig.emit)
            m.addAction(a)
        m.exec(pos)
