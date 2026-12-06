"""Global hotkey: Win+O via a low-level keyboard hook (Windows reserves Win+O, so RegisterHotKey can't take it).
Ctrl+Alt+Space is registered as a backup."""
import ctypes
import logging
import threading
from ctypes import wintypes as wt

log = logging.getLogger("tidy")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wt.WPARAM, wt.LPARAM)


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD), ("flags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = LRESULT
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE

WH_KEYBOARD_LL = 13
WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_HOTKEY, WM_QUIT = 0x312, 0x12
VK_LWIN, VK_RWIN, VK_SHIFT, VK_CONTROL, VK_MENU, VK_SPACE = 0x5B, 0x5C, 0x10, 0x11, 0x12, 0x20
VK_MASK = 0xE8          # unassigned key: tapping it stops the Start menu opening when Win is released
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000


def _down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


class HotkeyListener:
    def __init__(self, on_trigger, vk=ord("O")):
        self.on_trigger = on_trigger
        self.vk = vk
        self.hook_ok = False
        self.fallback_ok = False
        self._held = False
        self._tid = None
        self._proc = HOOKPROC(self._hook)   # keep a reference so it isn't garbage collected
        started = threading.Event()
        self._thread = threading.Thread(target=self._loop, args=(started,), name="tidy-hotkey", daemon=True)
        self._thread.start()
        started.wait(3)

    def _fire(self):
        try:
            self.on_trigger()
        except Exception:
            log.exception("hotkey callback failed")

    def _hook(self, n_code, w_param, l_param):
        try:
            if n_code == 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if kb.vkCode == self.vk:
                    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        if self._held:
                            return 1                       # swallow auto-repeat
                        if (_down(VK_LWIN) or _down(VK_RWIN)) and not (_down(VK_CONTROL) or _down(VK_MENU) or _down(VK_SHIFT)):
                            self._held = True
                            user32.keybd_event(VK_MASK, 0, 0, 0)
                            user32.keybd_event(VK_MASK, 0, 2, 0)
                            self._fire()
                            return 1
                    elif w_param in (WM_KEYUP, WM_SYSKEYUP) and self._held:
                        self._held = False
                        return 1
        except Exception:
            pass
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _loop(self, started):
        self._tid = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, kernel32.GetModuleHandleW(None), 0)
        self.hook_ok = bool(hook)
        self.fallback_ok = bool(user32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE))
        log.info("hotkey: Win+O hook=%s, Ctrl+Alt+Space=%s", self.hook_ok, self.fallback_ok)
        started.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                self._fire()
        if hook:
            user32.UnhookWindowsHookEx(hook)
        if self.fallback_ok:
            user32.UnregisterHotKey(None, 1)

    def stop(self):
        if self._tid:
            user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
