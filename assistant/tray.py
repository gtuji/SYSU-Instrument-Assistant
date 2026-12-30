"""Zero-dependency Windows taskbar notification area (system tray) icon."""
import os
import struct
import threading
from pathlib import Path

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)

    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_USER = 0x0400
    WM_TRAY = WM_USER + 20

    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_INFO = 0x00000010
    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIIF_INFO = 0x00000001

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    IDI_APPLICATION = 32512

    MF_STRING = 0x0000
    MF_SEPARATOR = 0x0800
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    TPM_RIGHTBUTTON = 0x0002

    ID_SHOW = 1001
    ID_EXIT = 1002

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HICON),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    kernel32 = ctypes.windll.kernel32
    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = wintypes.HICON
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL


def build_ico_bytes():
    """Build a crisp 16x16 32-bit BGRA Windows ICO (teal badge with white clock mark)."""
    w = h = 16
    teal = bytes((0x60, 0x6C, 0x00, 0xFF))
    white = bytes((0xFF, 0xFF, 0xFF, 0xFF))
    clear = bytes((0x00, 0x00, 0x00, 0x00))
    rows = []
    # BMP pixel data is stored bottom-to-top
    for y in range(h - 1, -1, -1):
        row = bytearray()
        for x in range(w):
            corner = (x in (0, 15) and y in (0, 15))
            if corner:
                row.extend(clear)
            else:
                dx, dy = x - 7.5, y - 7.5
                dist2 = dx * dx + dy * dy
                ring = 20.0 <= dist2 <= 32.0
                hand_v = (x in (7, 8) and 4 <= y <= 8)
                hand_h = (y in (7, 8) and 7 <= x <= 11)
                row.extend(white if (ring or hand_v or hand_h) else teal)
        rows.append(bytes(row))
    xor_bits = b"".join(rows)
    and_bits = b"\x00" * (h * 4)  # 16px width padded to 32-bit row boundary = 4 bytes/row
    dib_header = struct.pack(
        "<IIIHHIIIIII",
        40, w, h * 2, 1, 32, 0, len(xor_bits) + len(and_bits), 0, 0, 0, 0,
    )
    image_data = dib_header + xor_bits + and_bits
    ico_header = struct.pack("<HHH", 0, 1, 1)
    ico_entry = struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(image_data), 6 + 16)
    return ico_header + ico_entry + image_data


def ensure_icon_file(directory):
    path = Path(directory) / "tray.ico"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = build_ico_bytes()
        if not path.exists() or path.read_bytes() != data:
            path.write_bytes(data)
        return str(path)
    except OSError:
        return ""


class TrayIcon:
    """Manages a single Windows taskbar tray icon on a dedicated Win32 message thread."""
    supported = os.name == "nt"

    def __init__(self, on_restore, on_exit, directory, title="仪器预约助手"):
        self.on_restore = on_restore
        self.on_exit = on_exit
        self.directory = directory
        self.title = title
        self._lock = threading.Lock()
        self._thread = None
        self._hwnd = None
        self._hicon = None
        self._custom_icon = False
        self._tip = title
        self._ready = threading.Event()
        self._started_ok = False
        self._counter = 0

    @property
    def visible(self):
        with self._lock:
            return self._thread is not None and self._thread.is_alive() and self._hwnd is not None

    def show(self, tip="", balloon=""):
        if not self.supported:
            return False
        if tip:
            self._tip = tip[:127]
        with self._lock:
            if self._thread is not None and self._thread.is_alive() and self._hwnd is not None:
                self._modify_icon(self._tip, balloon)
                return True
            self._ready.clear()
            self._started_ok = False
            self._counter += 1
            cls_name = f"SYSUInstrumentAssistantTray_{os.getpid()}_{self._counter}"
            self._thread = threading.Thread(
                target=self._run, args=(cls_name, self._tip, balloon), daemon=True
            )
            self._thread.start()
        self._ready.wait(timeout=3.0)
        return self._started_ok

    def update_tip(self, tip):
        if not self.supported:
            return
        self._tip = tip[:127]
        with self._lock:
            if self._hwnd:
                self._modify_icon(self._tip, "")

    def hide(self):
        if not self.supported:
            return
        with self._lock:
            hwnd = self._hwnd
            thread = self._thread
        if hwnd:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if thread and thread.is_alive() and threading.current_thread() is not thread:
            thread.join(timeout=2.0)

    def _nid(self, hwnd, flags, tip="", balloon=""):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = flags
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._hicon
        nid.szTip = tip[:127]
        if balloon:
            nid.uFlags |= NIF_INFO
            nid.szInfoTitle = self.title[:63]
            nid.szInfo = balloon[:255]
            nid.dwInfoFlags = NIIF_INFO
        return nid

    def _modify_icon(self, tip, balloon):
        if not self._hwnd:
            return
        nid = self._nid(self._hwnd, NIF_TIP | (NIF_INFO if balloon else 0), tip, balloon)
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _show_menu(self, hwnd):
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, ID_SHOW, "显示主窗口")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "退出程序")
            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            user32.TrackPopupMenu(
                menu, TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                pt.x, pt.y, 0, hwnd, None,
            )
            user32.PostMessageW(hwnd, 0, 0, 0)
        finally:
            user32.DestroyMenu(menu)

    def _run(self, cls_name, tip, balloon):
        hinst = kernel32.GetModuleHandleW(None)
        hwnd = None
        registered = False

        def wnd_proc(h, msg, wparam, lparam):
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.on_restore()
                elif event == WM_RBUTTONUP:
                    self._show_menu(h)
                return 0
            if msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == ID_SHOW:
                    self.on_restore()
                elif cmd == ID_EXIT:
                    self.on_exit()
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(h)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(h, msg, wparam, lparam)

        proc_ref = WNDPROC(wnd_proc)
        try:
            wc = WNDCLASSW()
            wc.lpfnWndProc = proc_ref
            wc.hInstance = hinst
            wc.lpszClassName = cls_name
            if not user32.RegisterClassW(ctypes.byref(wc)):
                self._ready.set()
                return
            registered = True
            hwnd = user32.CreateWindowExW(
                0, cls_name, self.title, 0, 0, 0, 0, 0, None, None, hinst, None
            )
            if not hwnd:
                self._ready.set()
                return
            ico_path = ensure_icon_file(self.directory)
            hicon = None
            custom = False
            if ico_path:
                hicon = user32.LoadImageW(None, ico_path, IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
                custom = bool(hicon)
            if not hicon:
                hicon = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            with self._lock:
                self._hwnd = hwnd
                self._hicon = hicon
                self._custom_icon = custom
            nid = self._nid(hwnd, NIF_MESSAGE | NIF_ICON | NIF_TIP, tip, balloon)
            if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                user32.DestroyWindow(hwnd)
                self._ready.set()
                return
            self._started_ok = True
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if hwnd:
                nid = self._nid(hwnd, 0)
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            with self._lock:
                if self._custom_icon and self._hicon:
                    user32.DestroyIcon(self._hicon)
                self._hwnd = None
                self._hicon = None
                self._custom_icon = False
                self._thread = None
            if registered:
                user32.UnregisterClassW(cls_name, hinst)
            self._ready.set()
