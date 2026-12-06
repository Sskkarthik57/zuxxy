"""Zuxxy app: wires the robot, chat bubble, hotkey and agent together."""
import ctypes
import logging
import logging.handlers
import sys
import threading

from PySide6.QtCore import QEasingCurve, QParallelAnimationGroup, QPoint, QPropertyAnimation, Qt, QTimer
from PySide6.QtGui import QAction, QCursor, QFont, QGuiApplication, QIcon, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from .agent import Agent, Bridge
from .chat import ChatWindow
from .config import FALLBACK_HOTKEY_LABEL, HOTKEY_LABEL, ICON_FILE, LOG_FILE
from .hotkey import HotkeyListener
from .robot import RobotWindow, robot_image, robot_pixmap
from .voice import VoiceInput

log = logging.getLogger("tidy")
INSTANCE_NAME = "ZuxxyFileRobot-SingleInstance"
SUGGESTIONS = ["Sort my Downloads", "Find big files", "Find duplicates in Downloads", "Find a file for me"]


def setup_logging():
    handler = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(threadName)s: %(message)s"))
    root = logging.getLogger("tidy")
    root.setLevel(logging.INFO)
    root.addHandler(handler)

    def excepthook(t, v, tb):
        log.error("uncaught", exc_info=(t, v, tb))
    sys.excepthook = excepthook
    threading.excepthook = lambda a: log.error("thread crash", exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def force_foreground(hwnd):
    """Windows normally blocks background apps from stealing focus; attach to the foreground thread to allow it."""
    try:
        u, k = ctypes.windll.user32, ctypes.windll.kernel32
        fg = u.GetForegroundWindow()
        fg_tid = u.GetWindowThreadProcessId(fg, None)
        me = k.GetCurrentThreadId()
        if fg_tid and fg_tid != me:
            u.AttachThreadInput(fg_tid, me, True)
            u.BringWindowToTop(hwnd)
            u.SetForegroundWindow(hwnd)
            u.AttachThreadInput(fg_tid, me, False)
        else:
            u.SetForegroundWindow(hwnd)
    except Exception:
        log.exception("force_foreground failed")


class Controller:
    def __init__(self, app):
        self.app = app
        self.bridge = Bridge()
        self.agent = Agent(self.bridge)
        self.robot = RobotWindow()
        self.chat = ChatWindow(robot_pixmap(34))
        self._anims = []
        self._hiding = False
        self._rest_pos = None      # where the robot sat before "Hide to tray"

        b, c, r = self.bridge, self.chat, self.robot
        b.status.connect(c.set_status)
        b.mood.connect(r.set_mood)
        b.thinking.connect(c.thinking)
        b.partial.connect(c.partial)
        b.final.connect(c.final)
        b.seal.connect(c.seal)
        b.note.connect(c.add_note)
        b.progress.connect(c.update_progress)
        b.card.connect(c.add_card)
        b.confirm.connect(self._on_prompt(c.add_confirm))
        b.ask.connect(self._on_prompt(c.add_ask))
        b.busy.connect(c.set_busy)
        b.suggest.connect(c.show_suggestions)
        b.say.connect(c.add_bot)
        b.hotkey.connect(self.toggle)
        b.activate.connect(lambda: self.show_all())

        c.user_text.connect(self.agent.submit)
        c.reply.connect(self.agent.respond)
        c.stop.connect(self.agent.cancel)
        c.new_chat.connect(self.new_chat)
        c.hide_me.connect(self.collapse)

        self.voice = VoiceInput(app)
        c.mic.connect(self.voice.toggle)
        self.voice.state.connect(c.set_voice_state)
        self.voice.state.connect(lambda s: r.set_mood("waiting") if s == "listening" else None)
        self.voice.text.connect(c.voice_text)
        self.voice.error.connect(c.add_note)
        self.voice.error.connect(lambda _m: r.set_mood("idle"))

        r.clicked.connect(self.toggle_chat)
        r.moved.connect(self._place_chat)
        r.new_chat.connect(self.new_chat)
        r.minimize_requested.connect(self.collapse)
        r.hide_requested.connect(self.hide_all)
        r.quit_requested.connect(self.quit)

        self._make_tray()
        self.hotkey = HotkeyListener(lambda: self.bridge.hotkey.emit())
        self.agent.start()

    def _make_tray(self):
        """Icon in the taskbar's notification area: always there while Zuxxy runs."""
        self.tray = QSystemTrayIcon(QIcon(robot_pixmap(64)), self.app)
        self.tray.setToolTip("Zuxxy · click to chat")
        self.tray_menu = QMenu()
        for label, fn in (("Open Zuxxy", self.show_all), ("New chat", lambda: (self.show_all(), self.new_chat())),
                          ("Show robot icon", self.collapse), ("Hide robot (keep in tray)", self.hide_all),
                          (None, None), ("Quit Zuxxy", self.quit)):
            if label is None:
                self.tray_menu.addSeparator()
                continue
            a = QAction(label, self.tray_menu)
            a.triggered.connect(fn)
            self.tray_menu.addAction(a)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self._tray_clicked)
        self.tray.show()

    def _tray_clicked(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            if self.chat.isVisible() and not self._hiding:
                self.collapse()
            else:
                self.show_all()

    # ---------------------------------------------------------------- helpers
    def _on_prompt(self, add):
        def handler(data):
            add(data)
            if not self.chat.isVisible():
                self.show_all()
        return handler

    def _screen_rect(self):
        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def _robot_home(self):
        g = self._screen_rect()
        return QPoint(g.right() - self.robot.width() - 18, g.bottom() - self.robot.height() - 6)

    def _place_chat(self):
        tip = self.chat.tail_tip()
        rx = self.robot.x() + self.robot.width() // 2
        x = rx - tip.x() + 4
        y = self.robot.y() - tip.y() + 22
        g = self._screen_rect()
        x = max(g.left(), min(x, g.right() - self.chat.width()))
        y = max(g.top(), y)
        self.chat.move(x, y)

    def _animate(self, *anims, done=None):
        group = QParallelAnimationGroup()
        for a in anims:
            group.addAnimation(a)
        if done:
            group.finished.connect(done)
        group.finished.connect(lambda: self._anims.remove(group) if group in self._anims else None)
        self._anims.append(group)
        group.start()

    @staticmethod
    def _anim(target, prop, start, end, ms, curve):
        a = QPropertyAnimation(target, prop)
        a.setDuration(ms)
        a.setStartValue(start)
        a.setEndValue(end)
        a.setEasingCurve(curve)
        return a

    # ---------------------------------------------------------------- show / hide
    def greet(self, first=False):
        if first:
            hk = HOTKEY_LABEL if self.hotkey.hook_ok else FALLBACK_HOTKEY_LABEL
            self.chat.add_bot(f"Hi! I'm **Zuxxy** 🤖 your little file buddy.\n\n"
                              f"Press **{hk}** to call me and **{hk}** again to make me disappear. "
                              f"**Esc** shrinks me into a little icon at the bottom of your screen. What should we tidy?")
        else:
            self.chat.add_bot("Fresh start! ✨ What should we tidy?")
        self.chat.show_suggestions(SUGGESTIONS)

    def show_all(self):
        self._hiding = False
        self.agent.prewarm()
        if self.robot.isVisible() and self.robot.windowOpacity() > 0.99:
            if self.robot.compact:                       # grow from the docked icon back into the full robot
                self.robot.set_compact(False)
                if not self.robot.user_moved:
                    self.robot.move(self._robot_home())
                self.robot.wave()
            self.show_chat()
            return
        if self._rest_pos is not None:               # undo the drop-out offset from hide_all
            self.robot.move(self._rest_pos)
            self._rest_pos = None
        self.robot.set_compact(False)
        home = self.robot.pos() if self.robot.user_moved else self._robot_home()
        start = home + QPoint(0, 170)
        self.robot.setWindowOpacity(0.0)
        self.robot.move(start)
        self.robot.show()
        self.robot.wave()
        self._animate(self._anim(self.robot, b"pos", start, home, 560, QEasingCurve.OutBack),
                      self._anim(self.robot, b"windowOpacity", 0.0, 1.0, 260, QEasingCurve.OutCubic),
                      done=self.show_chat)

    def show_chat(self):
        if self._hiding:
            return
        self._place_chat()
        if self.chat.isVisible():
            self._focus()
            return
        end = self.chat.pos()
        start = end + QPoint(0, 14)
        self.chat.setWindowOpacity(0.0)
        self.chat.move(start)
        self.chat.show()
        self._animate(self._anim(self.chat, b"pos", start, end, 230, QEasingCurve.OutCubic),
                      self._anim(self.chat, b"windowOpacity", 0.0, 1.0, 200, QEasingCurve.OutCubic))
        QTimer.singleShot(30, self._focus)

    def _focus(self):
        self.chat.raise_()
        force_foreground(int(self.chat.winId()))
        self.chat.focus_input()

    def hide_chat(self, done=None):
        self.voice.cancel()          # never keep the mic open behind a closed chat
        if not self.chat.isVisible():
            if done:
                done()
            return

        def finish():
            self.chat.hide()
            if done:
                done()
        self._animate(self._anim(self.chat, b"windowOpacity", self.chat.windowOpacity(), 0.0, 140, QEasingCurve.InCubic), done=finish)

    def collapse(self):
        """Close the chat and shrink the robot into a small icon docked at the bottom of the screen."""
        self._hiding = False

        def dock():
            if self._hiding:
                return
            if self._rest_pos is not None:
                self.robot.move(self._rest_pos)
                self._rest_pos = None
            self.robot.set_compact(True)
            if not self.robot.user_moved:
                self.robot.move(self._robot_home())
            if not self.robot.isVisible():
                self.robot.setWindowOpacity(1.0)
                self.robot.show()
            self.robot.raise_()
        self.hide_chat(dock)

    def hide_all(self):
        """Hide everything; Zuxxy keeps running in the tray (and on the hotkey)."""
        self._hiding = True

        def hide_robot():
            if not self._hiding:
                return
            pos = self.robot.pos()
            self._rest_pos = QPoint(pos)
            self._animate(self._anim(self.robot, b"pos", pos, pos + QPoint(0, 170), 320, QEasingCurve.InBack),
                          self._anim(self.robot, b"windowOpacity", 1.0, 0.0, 300, QEasingCurve.InCubic),
                          done=lambda: self._finish_hide(pos))
        self.hide_chat(hide_robot)

    def _finish_hide(self, pos):
        if self._hiding:
            self.robot.hide()
            self.robot.move(pos)

    def toggle(self):
        """Win + O: first press shows Zuxxy with the chat open, the next press makes it disappear completely."""
        if self.chat.isVisible() and not self._hiding:
            self.hide_all()
        else:
            self.show_all()

    def toggle_chat(self):
        if self.chat.isVisible():
            self.collapse()
        else:
            self.show_all()

    def new_chat(self):
        self.voice.cancel()
        self.agent.cancel()
        self.agent.new_chat()
        self.chat.clear()
        self.greet()

    def quit(self):
        log.info("quitting")
        self.tray.hide()
        self.hotkey.stop()
        self.agent.shutdown()
        self.app.quit()


def main():
    setup_logging()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("Zuxxy")
    app.setFont(QFont("Segoe UI", 10))
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Zuxxy.FileRobot")
    except Exception:
        pass

    # single instance: if Zuxxy is already running, just ask it to pop up
    sock = QLocalSocket()
    sock.connectToServer(INSTANCE_NAME)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        return 0

    if not ICON_FILE.exists():
        robot_image(256).save(str(ICON_FILE))
    app.setWindowIcon(QIcon(QPixmap.fromImage(robot_image(256))))

    ctl = Controller(app)
    QLocalServer.removeServer(INSTANCE_NAME)
    server = QLocalServer()
    server.listen(INSTANCE_NAME)
    server.newConnection.connect(lambda: (server.nextPendingConnection(), ctl.show_all()))

    log.info("Zuxxy started (hotkey hook=%s)", ctl.hotkey.hook_ok)
    ctl.greet(first=True)
    ctl.show_all()
    code = app.exec()
    ctl.hotkey.stop()
    ctl.agent.shutdown()
    return code
