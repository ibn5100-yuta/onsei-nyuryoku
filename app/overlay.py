"""録音中の画面表示。画面の下中央に小さく出す。焦点（前面の窓）は奪わない。"""
import ctypes
import logging
import math

log = logging.getLogger("onsei")

W, H = 280, 44
NOTICE_SEC = 2.0  # 「クリップボードに残しました」を出す秒数
# 焦点を奪わない・タスクバーに出さない・最前面・クリックを下へ抜く・半透明
EX_STYLE = 0x08000000 | 0x00000080 | 0x00000008 | 0x00000020 | 0x00080000


def level_ratio(rms):
    """直近の音の大きさ（RMS）を棒の長さ 0〜1 にする（-60 dB で 0、-10 dB で 1）。"""
    db = 20 * math.log10(max(rms, 1e-6))
    return min(1.0, max(0.0, (db + 60) / 50))


def overlay_view(recording, elapsed, level, notice, converting):
    """状態 → 表示（文字, 棒の長さ or None）。何も出さない時は None。notice = 出す知らせの文（無ければ空）。"""
    if recording:
        return f"● 録音中 {elapsed:.1f}秒", level_ratio(level)
    if notice:
        return notice, None
    if converting:
        return "変換中…", None
    return None


def bottom_center(work):
    """作業領域（左, 上, 右, 下）→ 表示の左上の位置（下の中央・タスクバーの上）。"""
    left, _top, right, bottom = work
    return (left + right - W) // 2, bottom - H - 24


def foreground():
    from ctypes import wintypes
    ctypes.windll.user32.GetForegroundWindow.restype = wintypes.HWND
    return ctypes.windll.user32.GetForegroundWindow()


def is_own_window(hwnd):
    import os
    from ctypes import wintypes
    pid = wintypes.DWORD()
    ctypes.windll.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value == os.getpid()


def give_back_focus(before):
    """前面が音声入力アプリ自身の（見えない）窓になっていたら、before の窓へ前面を返す。"""
    from ctypes import wintypes
    now = foreground()
    if now and now != before and is_own_window(now) and before and not is_own_window(before):
        ctypes.windll.user32.SetForegroundWindow(wintypes.HWND(before))


def run_gui(overlay, requests):
    """GUI のスレッド。録音中の表示（Win32 の窓）と辞書の画面（tkinter）を、このスレッドだけで扱う。
    overlay: Overlay か None（表示を消す設定の時）。requests: root を受け取る関数の queue（ほかのスレッドから頼む）。"""
    import queue
    import tkinter as tk
    before = foreground()
    root = tk.Tk()
    root.withdraw()  # 土台の窓は出さない
    root.update()
    give_back_focus(before)  # 隠した土台でも Windows が前面にすることがある → 元の窓へ返す
    if overlay is not None:
        try:
            overlay.create()
        except Exception:
            log.exception("録音中の表示を作れなかった")

    def poll():
        while True:
            try:
                job = requests.get_nowait()
            except queue.Empty:
                break
            try:
                job(root)
            except Exception:
                log.exception("画面の処理に失敗")
        root.after(100, poll)
    root.after(100, poll)
    root.mainloop()  # この中で Win32 の窓のメッセージ（タイマー・描画）も配られる


class Overlay:
    def __init__(self, view):
        self.view = view   # 引数なしで呼ぶと表示（overlay_view の戻り値）を返す
        self.cur = None
        self.hwnd = None

    def create(self):
        """窓を作る。run_gui のスレッドから呼ぶ（メッセージは tkinter の mainloop が配る）。"""
        import win32api
        import win32con
        import win32gui
        hinst = win32api.GetModuleHandle(None)
        wc = win32gui.WNDCLASS()
        wc.hInstance, wc.lpszClassName, wc.lpfnWndProc = hinst, "OnseiOverlay", self._proc
        win32gui.RegisterClass(wc)
        x, y = bottom_center(win32api.GetMonitorInfo(win32api.MonitorFromPoint((0, 0), 1))["Work"])
        self.hwnd = win32gui.CreateWindowEx(EX_STYLE, "OnseiOverlay", "音声入力アプリ", win32con.WS_POPUP,
                                            x, y, W, H, 0, 0, hinst, None)
        win32gui.SetLayeredWindowAttributes(self.hwnd, 0, 225, win32con.LWA_ALPHA)
        lf = win32gui.LOGFONT()
        lf.lfFaceName, lf.lfHeight, lf.lfWeight = "Yu Gothic UI", -17, 600
        self.font = win32gui.CreateFontIndirect(lf)
        self.bg = win32gui.CreateSolidBrush(win32api.RGB(30, 30, 30))
        self.bar_bg = win32gui.CreateSolidBrush(win32api.RGB(80, 80, 80))
        self.bar_fg = win32gui.CreateSolidBrush(win32api.RGB(64, 192, 87))
        ctypes.windll.user32.SetTimer(self.hwnd, 1, 50, None)  # 50 ミリ秒ごとに状態を見る

    def move_to_active_monitor(self):
        """今使っている窓がある画面へ移す（画面が何枚もある時、見ていない画面に出さない）。分からなければ主モニタ。"""
        import win32api
        import win32gui
        x, y = bottom_center(win32api.GetMonitorInfo(win32api.MonitorFromWindow(foreground() or 0, 1))["Work"])
        win32gui.SetWindowPos(self.hwnd, -1, x, y, W, H, 0x0010)  # -1 = 最前面・0x0010 = 焦点を奪わない

    def _proc(self, hwnd, msg, wp, lp):
        import win32con
        import win32gui
        try:
            if msg == win32con.WM_TIMER:
                self._tick()
                return 0
            if msg == win32con.WM_PAINT:
                self._paint()
                return 0
        except Exception:
            log.exception("録音中の表示の更新に失敗")
        return win32gui.DefWindowProc(hwnd, msg, wp, lp)

    def _tick(self):
        import win32gui
        try:
            v = self.view()
        except Exception:
            log.exception("録音中の表示の状態を読めなかった")
            v = None
        if v == self.cur:
            return
        was, self.cur = self.cur, v
        if v is None:
            win32gui.ShowWindow(self.hwnd, 0)  # SW_HIDE
            return
        win32gui.InvalidateRect(self.hwnd, None, True)
        if was is None or (v[1] is not None and was[1] is None):  # 出し始めと、変換中のまま次の録音を始めた時
            try:
                self.move_to_active_monitor()
            except Exception:
                log.exception("表示を今の画面へ移せなかった")  # 前の位置に出す
        if was is None:
            win32gui.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE（焦点を奪わずに出す）

    def _paint(self):
        import win32api
        import win32con
        import win32gui
        hdc, ps = win32gui.BeginPaint(self.hwnd)
        try:
            win32gui.FillRect(hdc, (0, 0, W, H), self.bg)
            if self.cur:
                text, ratio = self.cur
                win32gui.SetBkMode(hdc, win32con.TRANSPARENT)
                win32gui.SetTextColor(hdc, win32api.RGB(255, 255, 255))
                old = win32gui.SelectObject(hdc, self.font)
                right = 170 if ratio is not None else W - 12
                flags = win32con.DT_SINGLELINE | win32con.DT_VCENTER | (
                    win32con.DT_LEFT if ratio is not None else win32con.DT_CENTER)
                win32gui.DrawText(hdc, text, -1, (14, 0, right, H), flags)
                win32gui.SelectObject(hdc, old)
                if ratio is not None:  # 音量の棒
                    win32gui.FillRect(hdc, (176, H // 2 - 5, W - 14, H // 2 + 5), self.bar_bg)
                    win32gui.FillRect(hdc, (176, H // 2 - 5, 176 + int((W - 190) * ratio), H // 2 + 5), self.bar_fg)
        finally:
            win32gui.EndPaint(self.hwnd, ps)
