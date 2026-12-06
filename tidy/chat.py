"""The white chat bubble: messages, clickable result lists, confirm cards and quick-reply chips."""
import os
import subprocess
from functools import partial

from PySide6.QtCore import QFileInfo, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (QFileIconProvider, QFrame, QHBoxLayout, QLabel, QLayout, QLineEdit, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

ACCENT = "#5B7CFA"

STYLE = f"""
QWidget {{ font-family: 'Segoe UI'; }}
#title {{ font-size: 15px; font-weight: 700; color: #1E2433; }}
#status {{ font-size: 11px; color: #8A93A6; }}
#content, QScrollArea {{ background: transparent; }}
QLabel#botBubble {{ background: #F1F3F9; color: #1E2433; border-radius: 14px; padding: 8px 12px; font-size: 13px; }}
QLabel#userBubble {{ background: {ACCENT}; color: white; border-radius: 14px; padding: 8px 12px; font-size: 13px; }}
QLabel#note {{ color: #98A1B3; font-size: 11px; padding: 2px 8px; }}
QPushButton#chip {{ background: #FFFFFF; color: #4A63E0; border: 1.5px solid #C9D3FF; border-radius: 13px;
                    padding: 5px 12px; font-size: 12px; }}
QPushButton#chip:hover {{ background: #EEF2FF; }}
QPushButton#chip:disabled {{ color: #AEB5C5; border-color: #E6E9F0; }}
QPushButton#chip[picked="true"] {{ background: {ACCENT}; color: white; border-color: {ACCENT}; }}
QLineEdit#input {{ border: 1.5px solid #E1E5EE; border-radius: 18px; padding: 8px 14px; font-size: 13px;
                   background: #F7F8FC; color: #1E2433; }}
QLineEdit#input:focus {{ border-color: #93A6FF; background: #FFFFFF; }}
QPushButton#send {{ background: {ACCENT}; color: white; border: none; border-radius: 18px; font-size: 15px; font-weight: 700; }}
QPushButton#send:hover {{ background: #4A69EE; }}
QPushButton#send[stop="true"] {{ background: #F0506E; }}
QPushButton#mic {{ background: #EEF2FF; color: #4A63E0; border: 1.5px solid #C9D3FF; border-radius: 18px; font-size: 16px; }}
QPushButton#mic:hover {{ background: #E0E7FF; }}
QPushButton#mic[voice="listening"] {{ background: #F0506E; color: white; border-color: #F0506E; }}
QPushButton#mic[voice="transcribing"] {{ background: #FFF4DB; color: #B7791F; border-color: #FFE1A6; }}
QPushButton#hdr {{ border: none; color: #8A93A6; font-size: 15px; background: transparent; border-radius: 13px; }}
QPushButton#hdr:hover {{ background: #F1F3F8; color: #1E2433; }}
QFrame#card {{ background: #FAFBFE; border: 1px solid #E6E9F2; border-radius: 12px; }}
QLabel#cardTitle {{ font-size: 12px; font-weight: 700; color: #1E2433; }}
QLabel#cardHeading {{ font-size: 11px; font-weight: 600; color: #6B7488; padding-top: 4px; }}
QFrame#row {{ border-radius: 8px; background: transparent; }}
QFrame#row:hover {{ background: #EEF2FF; }}
QLabel#rowName {{ font-size: 12px; color: #1E2433; font-weight: 600; }}
QLabel#rowDetail {{ font-size: 10px; color: #8A93A6; }}
QLabel#tagKeep {{ font-size: 10px; color: #1C9C5A; background: #E3F8EC; border-radius: 6px; padding: 1px 6px; }}
QLabel#tagCopy {{ font-size: 10px; color: #C2410C; background: #FFEDE3; border-radius: 6px; padding: 1px 6px; }}
QPushButton#more {{ border: none; color: {ACCENT}; font-size: 11px; background: transparent; text-align: left; padding: 4px; }}
QFrame#confirm {{ background: #FFF9EC; border: 1px solid #FFE1A6; border-radius: 12px; }}
QFrame#confirm[danger="true"] {{ background: #FFF3F5; border: 1px solid #FFC8D1; }}
QLabel#confirmTitle {{ font-size: 13px; font-weight: 700; color: #1E2433; }}
QLabel#confirmLines {{ font-size: 12px; color: #4B5468; }}
QLabel#confirmDone {{ font-size: 11px; color: #6B7488; font-weight: 600; }}
QPushButton#yes {{ background: {ACCENT}; color: white; border: none; border-radius: 12px; padding: 6px 14px; font-weight: 600; font-size: 12px; }}
QPushButton#yes[danger="true"] {{ background: #F0506E; }}
QPushButton#yes:disabled, QPushButton#all:disabled, QPushButton#no:disabled {{ background: #EEF0F4; color: #AEB5C5; border: none; }}
QPushButton#all {{ background: white; color: #4A63E0; border: 1px solid #C9D3FF; border-radius: 12px; padding: 6px 12px; font-size: 12px; }}
QPushButton#no {{ background: white; color: #5A6378; border: 1px solid #DDE2EC; border-radius: 12px; padding: 6px 14px; font-size: 12px; }}
QScrollBar:vertical {{ width: 6px; background: transparent; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #D5DAE5; border-radius: 3px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QToolTip {{ background: #1E2433; color: white; border: none; padding: 4px 8px; border-radius: 4px; }}
"""

_ICONS = None


def file_icon(path):
    global _ICONS
    if _ICONS is None:
        _ICONS = QFileIconProvider()
    return _ICONS.icon(QFileInfo(path))


def reveal(path):
    if os.path.isdir(path):
        os.startfile(path)
    elif os.path.exists(path):
        subprocess.Popen(f'explorer /select,"{path}"')


def restyle(w):
    w.style().unpolish(w)
    w.style().polish(w)


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self.setSpacing(spacing)
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._layout(QRect(0, 0, w, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        return size

    def _layout(self, rect, test):
        x, y, line_h, sp = rect.x(), rect.y(), 0, self.spacing()
        for it in self._items:
            hint = it.sizeHint()
            if x + hint.width() > rect.right() + 1 and line_h > 0:
                x, y, line_h = rect.x(), y + line_h + sp, 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + sp
            line_h = max(line_h, hint.height())
        return y + line_h - rect.y()


class Bubble(QWidget):
    def __init__(self, text, who):
        super().__init__()
        self.who = who
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel(objectName="userBubble" if who == "user" else "botBubble")
        self.label.setWordWrap(True)
        self.label.setMaximumWidth(272)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.label.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        if who == "user":
            lay.addStretch(1)
            lay.addWidget(self.label)
        else:
            lay.addWidget(self.label)
            lay.addStretch(1)
        self.set_text(text)

    def set_text(self, text):
        if self.who == "bot":
            self.label.setTextFormat(Qt.MarkdownText)
            self.label.setText(text.replace("\\", "\\\\"))
        else:
            self.label.setTextFormat(Qt.PlainText)
            self.label.setText(text)
        # QLabel word-wrap picks a narrow width by default; size the bubble to its longest line instead
        plain = text.replace("**", "").replace("`", "")
        fm = self.label.fontMetrics()
        longest = max((fm.horizontalAdvance(line) for line in plain.split("\n")), default=0)
        self.label.setMinimumWidth(min(longest + 30, 272))


class TypingBubble(Bubble):
    def __init__(self):
        super().__init__("•", "bot")
        self.label.setTextFormat(Qt.PlainText)
        self._n = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._step)
        self._timer.start(350)
        self._step()

    def _step(self):
        self._n = self._n % 3 + 1
        self.label.setText("  ".join(["●"] * self._n) + "   " * (3 - self._n))


class ItemRow(QFrame):
    def __init__(self, item):
        super().__init__(objectName="row")
        self.path = item["path"]
        self.setAttribute(Qt.WA_Hover)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(f"{self.path}\nClick to show in File Explorer")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(file_icon(self.path).pixmap(20, 20))
        icon.setFixedSize(22, 22)
        lay.addWidget(icon)
        col = QVBoxLayout()
        col.setSpacing(0)
        name = QLabel(objectName="rowName")
        detail = QLabel(objectName="rowDetail")
        for lbl, text, width in ((name, item.get("name", ""), 215), (detail, item.get("detail", ""), 235)):
            lbl.ensurePolished()
            lbl.setText(lbl.fontMetrics().elidedText(text, Qt.ElideMiddle, width))
        col.addWidget(name)
        col.addWidget(detail)
        lay.addLayout(col, 1)
        tag = item.get("tag")
        if tag:
            t = QLabel(tag, objectName="tagKeep" if tag == "keep" else "tagCopy")
            lay.addWidget(t, 0, Qt.AlignTop)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            reveal(self.path)


class ResultCard(QFrame):
    INITIAL = 6

    def __init__(self, data):
        super().__init__(objectName="card")
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(8, 8, 8, 6)
        self.v.setSpacing(1)
        title = QLabel(data.get("title", "Results"), objectName="cardTitle")
        title.setWordWrap(True)
        self.v.addWidget(title)
        self.entries = []   # ("heading", text) | ("item", dict)
        for sec in data.get("sections", []):
            if sec.get("heading"):
                self.entries.append(("heading", sec["heading"]))
            for it in sec.get("items", []):
                self.entries.append(("item", it))
        self.shown = 0
        self.more = QPushButton(objectName="more")
        self.more.setCursor(Qt.PointingHandCursor)
        self.more.clicked.connect(lambda: self._show(len(self.entries)))
        self._show(self.INITIAL)
        self.v.addWidget(self.more)

    def _show(self, upto):
        upto = min(upto, len(self.entries), 300)
        items_seen = 0
        while self.shown < upto:
            kind, val = self.entries[self.shown]
            w = QLabel(val, objectName="cardHeading") if kind == "heading" else ItemRow(val)
            self.v.insertWidget(self.v.count() - (1 if hasattr(self, "more") and self.more.parent() else 0), w)
            self.shown += 1
            items_seen += 1
        left = len([e for e in self.entries[self.shown:] if e[0] == "item"])
        self.more.setVisible(left > 0)
        self.more.setText(f"Show {left} more ▾")


class ConfirmCard(QFrame):
    decided = Signal(str)

    def __init__(self, data):
        super().__init__(objectName="confirm")
        danger = bool(data.get("danger"))
        self.setProperty("danger", danger)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 10)
        v.setSpacing(6)
        t = QLabel(data.get("title", "Are you sure?"), objectName="confirmTitle")
        t.setWordWrap(True)
        v.addWidget(t)
        lines = data.get("lines") or []
        if lines:
            body = QLabel("\n".join(lines), objectName="confirmLines")
            body.setWordWrap(True)
            body.setTextFormat(Qt.PlainText)
            v.addWidget(body)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.yes = QPushButton("Delete" if danger else "Yes, do it", objectName="yes")
        self.yes.setProperty("danger", danger)
        self.all = QPushButton("Yes to all", objectName="all")
        self.all.setToolTip("Approve this and any other steps in this request")
        self.no = QPushButton("No", objectName="no")
        for b, val in ((self.yes, "yes"), (self.all, "all"), (self.no, "no")):
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(partial(self._click, val))
            row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        self.done = QLabel(objectName="confirmDone")
        self.done.hide()
        v.addWidget(self.done)

    def _click(self, val):
        self.lock(val)
        self.decided.emit(val)

    def lock(self, val):
        for b in (self.yes, self.all, self.no):
            b.setEnabled(False)
        self.done.setText({"yes": "✓ Approved", "all": "✓ Approved (all steps)"}.get(val, "✕ Cancelled"))
        self.done.show()


class ChipRow(QWidget):
    chosen = Signal(str)

    def __init__(self, options):
        super().__init__()
        self.flow = FlowLayout(self, 6)
        self.buttons = []
        for o in options:
            b = QPushButton(str(o), objectName="chip")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(partial(self._pick, str(o)))
            self.flow.addWidget(b)
            self.buttons.append(b)

    def _pick(self, o):
        self.lock(o)
        self.chosen.emit(o)

    def lock(self, chosen=None):
        for b in self.buttons:
            b.setEnabled(False)
            if chosen and b.text().lower() == str(chosen).lower():
                b.setProperty("picked", True)
                b.setEnabled(True)
                b.setAttribute(Qt.WA_TransparentForMouseEvents)
                restyle(b)


YES_WORDS = {"y", "yes", "yeah", "yep", "ok", "okay", "sure", "do it", "go", "go ahead", "yes please", "confirm"}


class ChatWindow(QWidget):
    user_text = Signal(str)
    reply = Signal(object)
    stop = Signal()
    new_chat = Signal()
    hide_me = Signal()
    mic = Signal()

    M = 14        # room for the soft shadow
    TAIL = 12     # speech-bubble tail pointing at the robot
    TAIL_X = 78   # distance of the tail from the right edge

    def __init__(self, avatar):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(384, 548)
        self.setStyleSheet(STYLE)
        self._live = None
        self._pending = None
        self._busy = False
        self._last_note = None
        self._suggest = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(self.M, self.M, self.M, self.M + self.TAIL)
        panel = QWidget()
        outer.addWidget(panel)
        v = QVBoxLayout(panel)
        v.setContentsMargins(14, 12, 12, 12)
        v.setSpacing(8)

        # header
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        av = QLabel()
        av.setPixmap(avatar)
        hdr.addWidget(av)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(QLabel("Zuxxy", objectName="title"))
        self.status = QLabel("Starting…", objectName="status")
        names.addWidget(self.status)
        hdr.addLayout(names, 1)
        for text, tip, sig in (("↻", "New chat", self.new_chat), ("✕", "Minimize to icon (Esc)", self.hide_me)):
            b = QPushButton(text, objectName="hdr")
            b.setFixedSize(26, 26)
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(sig.emit)
            hdr.addWidget(b)
        v.addLayout(hdr)
        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#EEF0F5;")
        v.addWidget(line)

        # messages
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.content = QWidget(objectName="content")
        self.vbox = QVBoxLayout(self.content)
        self.vbox.setContentsMargins(0, 4, 6, 4)
        self.vbox.setSpacing(8)
        self.vbox.addStretch(1)
        self.scroll.setWidget(self.content)
        self.scroll.viewport().setAutoFillBackground(False)
        self.content.setAutoFillBackground(False)
        sb = self.scroll.verticalScrollBar()
        sb.rangeChanged.connect(lambda _a, b: sb.setValue(b))
        v.addWidget(self.scroll, 1)

        # input
        row = QHBoxLayout()
        row.setSpacing(8)
        self.input = QLineEdit(objectName="input")
        self.input.setPlaceholderText("Ask me to organise something…")
        self.input.returnPressed.connect(self._on_send)
        self.input.textChanged.connect(lambda _t: self._update_send())
        row.addWidget(self.input, 1)
        self.mic_btn = QPushButton("🎤", objectName="mic")
        self.mic_btn.setFixedSize(36, 36)
        self.mic_btn.setCursor(Qt.PointingHandCursor)
        self.mic_btn.setToolTip("Talk to Zuxxy (Ctrl+M). Stop talking and I'll send it.")
        self.mic_btn.clicked.connect(self.mic.emit)
        row.addWidget(self.mic_btn)
        self.send_btn = QPushButton("➤", objectName="send")
        self.send_btn.setFixedSize(36, 36)
        self.send_btn.setCursor(Qt.PointingHandCursor)
        self.send_btn.clicked.connect(self._on_send_button)
        row.addWidget(self.send_btn)
        v.addLayout(row)

        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.hide_me.emit)
        QShortcut(QKeySequence("Ctrl+M"), self, activated=self.mic.emit)

    # ---------------------------------------------------------------- painting (shadow, white panel, tail)
    def _render_background(self):
        dpr = self.devicePixelRatioF()
        pm = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.M, self.M, self.width() - 2 * self.M, self.height() - 2 * self.M - self.TAIL)
        p.setPen(Qt.NoPen)
        for i in range(self.M, 0, -1):          # soft shadow: stacked translucent layers
            p.setBrush(QColor(25, 35, 70, 4))
            p.drawRoundedRect(r.adjusted(-i, -i + 4, i, i + 4), 20 + i, 20 + i)
        tail = QPainterPath()
        tx = r.right() - self.TAIL_X
        tail.moveTo(tx - 13, r.bottom() - 2)
        tail.lineTo(tx + 13, r.bottom() - 2)
        tail.lineTo(tx + 22, r.bottom() + self.TAIL + 4)
        tail.closeSubpath()
        shape = QPainterPath()
        shape.addRoundedRect(r, 20, 20)
        shape = shape.united(tail)
        p.setPen(QPen(QColor("#E3E7F0"), 1))
        p.setBrush(QColor("#FFFFFF"))
        p.drawPath(shape)
        p.end()
        return pm

    def paintEvent(self, e):
        if getattr(self, "_bg", None) is None or self._bg_dpr != self.devicePixelRatioF():
            self._bg, self._bg_dpr = self._render_background(), self.devicePixelRatioF()
        p = QPainter(self)
        p.drawPixmap(0, 0, self._bg)
        p.end()

    def tail_tip(self):
        """Point (in window coords) where the tail ends - the controller aligns the robot with it."""
        return QPoint(int(self.width() - self.M - self.TAIL_X + 22), self.height() - self.M + 4)

    # ---------------------------------------------------------------- message helpers
    def _insert(self, w):
        self.vbox.insertWidget(self.vbox.count() - 1, w)
        return w

    def _remove(self, w):
        if w is not None:
            w.hide()
            self.vbox.removeWidget(w)
            w.deleteLater()

    def add_user(self, text):
        self._remove(self._suggest)
        self._suggest = None
        return self._insert(Bubble(text, "user"))

    def add_bot(self, text):
        return self._insert(Bubble(text, "bot"))

    def add_note(self, text):
        lbl = QLabel(text, objectName="note")
        lbl.setWordWrap(True)
        lbl.setAlignment(Qt.AlignCenter)
        self._last_note = lbl
        return self._insert(lbl)

    def update_progress(self, text):
        if self._last_note is not None:
            self._last_note.setText(text)
        else:
            self.add_note(text)

    def thinking(self):
        if self._live is None:
            self._live = self._insert(TypingBubble())

    def partial(self, text):
        if isinstance(self._live, TypingBubble):
            self._remove(self._live)
            self._live = None
        if self._live is None:
            self._live = self.add_bot(text)
        else:
            self._live.set_text(text)

    def final(self, text):
        if isinstance(self._live, TypingBubble):
            self._remove(self._live)
            self._live = None
        if self._live is not None:
            self._live.set_text(text)
        else:
            self.add_bot(text)
        self._live = None

    def seal(self):
        if isinstance(self._live, TypingBubble):
            self._remove(self._live)
        self._live = None

    def add_card(self, data):
        self.seal()
        self._insert(ResultCard(data))

    def add_confirm(self, data):
        self.seal()
        card = ConfirmCard(data)
        card.decided.connect(self._answer_pending)
        self._pending = card
        self._insert(card)
        self.input.setPlaceholderText("Click a button, or type yes / no…")

    def add_ask(self, data):
        self.seal()
        self.add_bot(data.get("question", "?"))
        chips = ChipRow(data.get("options") or [])
        chips.chosen.connect(lambda o: (self.add_user(o), self._answer_pending(o)))
        self._pending = chips
        self._insert(chips)
        self.input.setPlaceholderText("Pick an option or type your answer…")

    def show_suggestions(self, options):
        self._remove(self._suggest)
        chips = ChipRow(options)
        chips.chosen.connect(self._suggestion_chosen)
        self._suggest = self._insert(chips)

    def _suggestion_chosen(self, text):
        self.add_user(text)
        self.user_text.emit(text)

    def _answer_pending(self, value):
        self._pending = None
        self.input.setPlaceholderText("Ask me to organise something…")
        self.reply.emit(value)

    def clear(self):
        while self.vbox.count() > 1:
            item = self.vbox.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._live = self._pending = self._last_note = self._suggest = None

    def set_status(self, text):
        self.status.setText(text)

    def set_busy(self, busy):
        self._busy = busy
        if not busy and isinstance(self._live, TypingBubble):
            self.seal()
        self._update_send()

    def _update_send(self):
        stop = self._busy and not self.input.text().strip() and self._pending is None
        self.send_btn.setText("■" if stop else "➤")
        self.send_btn.setToolTip("Stop" if stop else "Send")
        self.send_btn.setProperty("stop", stop)
        restyle(self.send_btn)

    # ---------------------------------------------------------------- input
    def _on_send_button(self):
        if self.send_btn.property("stop"):
            self.stop.emit()
        else:
            self._on_send()

    def _on_send(self):
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        pending = self._pending
        if pending is not None:
            self.add_user(text)
            if isinstance(pending, ConfirmCard):
                val = "yes" if text.lower().strip("!. ") in YES_WORDS else "no"
                pending.lock(val)
                self._answer_pending(val)
            else:
                pending.lock(text)
                self._answer_pending(text)
            return
        self.add_user(text)
        self.user_text.emit(text)

    # ---------------------------------------------------------------- voice
    def set_voice_state(self, state):
        self.mic_btn.setProperty("voice", state)
        self.mic_btn.setText({"listening": "■", "transcribing": "…"}.get(state, "🎤"))
        self.mic_btn.setEnabled(state != "transcribing")
        self.mic_btn.setToolTip({"listening": "Listening… click to stop now",
                                 "transcribing": "Turning your words into text…"}.get(
            state, "Talk to Zuxxy (Ctrl+M). Stop talking and I'll send it."))
        restyle(self.mic_btn)
        if state == "listening":
            self._placeholder_before = self.input.placeholderText()
            self.input.setPlaceholderText("Listening… just talk 🎙️")
        elif state == "transcribing":
            self.input.setPlaceholderText("Turning your words into text…")
        else:
            self.input.setPlaceholderText(getattr(self, "_placeholder_before", None) or "Ask me to organise something…")

    def voice_text(self, text):
        """Speech was recognised: send it exactly as if it had been typed (also answers confirm cards)."""
        self.input.setText(text)
        self._on_send()

    def focus_input(self):
        self.activateWindow()
        self.raise_()
        self.input.setFocus(Qt.ActiveWindowFocusReason)
