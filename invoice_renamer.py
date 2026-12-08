import ctypes
from datetime import datetime
import json
import logging
import math
import os
import queue
import re
import socket
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

if sys.platform == "win32":
    import winreg
else:
    winreg = None

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    Image = None
    ImageDraw = None
    ImageTk = None
    HAS_PIL = False

# ==============================================================================
# Logging & Application Constants
# ==============================================================================
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("InvoiceRenamer")

APP_TITLE = "Invoice Renamer v7.0 — أداة إعادة تسمية الفواتير الإلكترونية"
FOOTER_TEXT = "Invoice Renamer v7.0 | Release Date: December 8, 2026 | Copyright © mostafaadel"

IS_WINDOWS = sys.platform == "win32"

MUTEX_NAME = r"Local\InvoiceRenamerV6_SingleInstanceMutex"
ERROR_ALREADY_EXISTS = 183
IPC_HOST = "127.0.0.1"
IPC_PORT = 47829

CONTEXT_MENU_KEY_NAME = "InvoiceRenamer"
CONTEXT_MENU_LABEL = "Rename with Invoice Renamer"
REGISTRY_PDF_SHELL_PATH = rf"Software\Classes\SystemFileAssociations\.pdf\shell\{CONTEXT_MENU_KEY_NAME}"

# Windows Messages & UIPI Constants
WM_DROPFILES = 0x0233
WM_COPYGLOBALDATA = 0x0049
WM_COPYDATA = 0x004A
MSGFLT_ALLOW = 1
GWLP_WNDPROC = -4

LRESULT_T = ctypes.c_ssize_t
WPARAM_T = ctypes.c_size_t
LPARAM_T = ctypes.c_ssize_t
HWND_T = ctypes.c_void_p
HDROP_T = ctypes.c_void_p

# Pre-compiled Regex Patterns for Fast Parsing & Cleaning
_RE_INVALID_FILENAME_CHARS = re.compile(r'[\\/*?:"<>|]')
_RE_WHITESPACE_COLLAPSE = re.compile(r"\s+")
_RE_HEADER_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*-\s*\(")
_RE_DASH_OPEN_PAREN = re.compile(r"\s*-\s*\(")
_RE_TRAILING_PDF = re.compile(r"\.pdf$", re.IGNORECASE)
_RE_UNDEFINED_PARTY = re.compile(r"^undefined(?:\s+(.+))?$", re.IGNORECASE)
_RE_REG_PREFIX = re.compile(r"^[A-Za-z0-9_-]+\s+(.+)$")


# ==============================================================================
# High-DPI Initialization (Windows)
# ==============================================================================
def enable_high_dpi():
    """Enable sharp High-DPI rendering on Windows 10/11."""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ==============================================================================
# 64-Bit Safe Windows Native Drag & Drop (WM_DROPFILES)
# ==============================================================================
def enable_windows_drag_drop(window, on_files_dropped_callback):
    """
    Attach a 64-bit safe native Windows WM_DROPFILES hook to `window`.
    Returns a controller dict with `.restore()` to unhook cleanly on close.
    """
    if not IS_WINDOWS or window is None:
        return None

    window.update_idletasks()

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32

    user32.GetParent.argtypes = [HWND_T]
    user32.GetParent.restype = HWND_T

    raw_hwnd = int(window.winfo_id())
    parent_hwnd = user32.GetParent(HWND_T(raw_hwnd))
    hwnd_val = int(parent_hwnd) if parent_hwnd else raw_hwnd

    if hasattr(user32, "ChangeWindowMessageFilterEx"):
        user32.ChangeWindowMessageFilterEx.argtypes = [
            HWND_T,
            ctypes.c_uint,
            ctypes.c_uint32,
            ctypes.c_void_p,
        ]
        user32.ChangeWindowMessageFilterEx.restype = ctypes.c_int
        for msg_id in (WM_DROPFILES, WM_COPYGLOBALDATA, WM_COPYDATA):
            user32.ChangeWindowMessageFilterEx(HWND_T(hwnd_val), msg_id, MSGFLT_ALLOW, None)
    elif hasattr(user32, "ChangeWindowMessageFilter"):
        user32.ChangeWindowMessageFilter.argtypes = [ctypes.c_uint, ctypes.c_uint32]
        user32.ChangeWindowMessageFilter.restype = ctypes.c_int
        for msg_id in (WM_DROPFILES, WM_COPYGLOBALDATA, WM_COPYDATA):
            user32.ChangeWindowMessageFilter(msg_id, MSGFLT_ALLOW)

    shell32.DragAcceptFiles.argtypes = [HWND_T, ctypes.c_int]
    shell32.DragAcceptFiles.restype = None

    shell32.DragQueryFileW.argtypes = [
        HDROP_T,
        ctypes.c_uint,
        ctypes.c_wchar_p,
        ctypes.c_uint,
    ]
    shell32.DragQueryFileW.restype = ctypes.c_uint

    shell32.DragFinish.argtypes = [HDROP_T]
    shell32.DragFinish.restype = None

    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT_T,
        HWND_T,
        ctypes.c_uint,
        WPARAM_T,
        LPARAM_T,
    )

    set_wndproc = (
        user32.SetWindowLongPtrW
        if hasattr(user32, "SetWindowLongPtrW")
        else user32.SetWindowLongW
    )
    set_wndproc.argtypes = [HWND_T, ctypes.c_int, WNDPROC]
    set_wndproc.restype = LRESULT_T

    restore_wndproc = (
        user32.SetWindowLongPtrW
        if hasattr(user32, "SetWindowLongPtrW")
        else user32.SetWindowLongW
    )
    restore_wndproc.argtypes = [HWND_T, ctypes.c_int, ctypes.c_void_p]
    restore_wndproc.restype = LRESULT_T

    call_wndproc = user32.CallWindowProcW
    call_wndproc.argtypes = [
        ctypes.c_void_p,
        HWND_T,
        ctypes.c_uint,
        WPARAM_T,
        LPARAM_T,
    ]
    call_wndproc.restype = LRESULT_T

    def_wndproc = user32.DefWindowProcW
    def_wndproc.argtypes = [
        HWND_T,
        ctypes.c_uint,
        WPARAM_T,
        LPARAM_T,
    ]
    def_wndproc.restype = LRESULT_T

    hook_state = {
        "hwnd": hwnd_val,
        "prev_proc": 0,
        "restored": False,
    }

    def _wnd_proc(h_wnd, msg, wparam, lparam):
        try:
            if int(msg) == WM_DROPFILES:
                h_drop = HDROP_T(int(wparam))
                dropped_paths = []
                try:
                    item_count = shell32.DragQueryFileW(h_drop, 0xFFFFFFFF, None, 0)
                    for idx in range(int(item_count)):
                        char_len = shell32.DragQueryFileW(h_drop, idx, None, 0)
                        buf = ctypes.create_unicode_buffer(int(char_len) + 1)
                        shell32.DragQueryFileW(h_drop, idx, buf, int(char_len) + 1)
                        if buf.value:
                            dropped_paths.append(buf.value)
                finally:
                    shell32.DragFinish(h_drop)

                if dropped_paths and callable(on_files_dropped_callback):
                    try:
                        window.after(50, lambda p=list(dropped_paths): on_files_dropped_callback(p))
                    except tk.TclError:
                        pass
                return int(0)

            prev_val = int(hook_state["prev_proc"])
            if prev_val:
                return int(
                    call_wndproc(
                        ctypes.c_void_p(prev_val),
                        HWND_T(int(h_wnd)),
                        ctypes.c_uint(int(msg)),
                        WPARAM_T(int(wparam)),
                        LPARAM_T(int(lparam)),
                    )
                )
            return int(
                def_wndproc(
                    HWND_T(int(h_wnd)),
                    ctypes.c_uint(int(msg)),
                    WPARAM_T(int(wparam)),
                    LPARAM_T(int(lparam)),
                )
            )
        except Exception as exc:
            logger.exception("Unhandled error in _wnd_proc (msg=%s): %s", msg, exc)
            try:
                return int(
                    def_wndproc(
                        HWND_T(int(h_wnd)),
                        ctypes.c_uint(int(msg)),
                        WPARAM_T(int(wparam)),
                        LPARAM_T(int(lparam)),
                    )
                )
            except Exception:
                return int(0)

    def _restore():
        if hook_state["restored"]:
            return
        hook_state["restored"] = True
        try:
            shell32.DragAcceptFiles(HWND_T(hwnd_val), 0)
        except Exception:
            pass
        prev_val = int(hook_state["prev_proc"])
        if prev_val:
            try:
                restore_wndproc(HWND_T(hwnd_val), GWLP_WNDPROC, ctypes.c_void_p(prev_val))
            except Exception:
                pass
        window._wnd_proc_ref = None

    hook_state["restore"] = _restore

    callback_obj = WNDPROC(_wnd_proc)
    window._wnd_proc_ref = callback_obj
    prev_proc = set_wndproc(HWND_T(hwnd_val), GWLP_WNDPROC, callback_obj)
    hook_state["prev_proc"] = int(prev_proc)

    if not hasattr(window, "_native_dnd_controllers"):
        window._native_dnd_controllers = []
    window._native_dnd_controllers.append(hook_state)

    shell32.DragAcceptFiles(HWND_T(hwnd_val), 1)
    return hook_state


# ==============================================================================
# Single-Instance Mutex & IPC Client
# ==============================================================================
def acquire_single_instance_mutex():
    """
    Create a named Windows Mutex.
    Returns (is_primary: bool, mutex_handle: int | None).
    """
    if not IS_WINDOWS:
        return True, None

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.GetLastError.restype = ctypes.c_uint32

    handle = kernel32.CreateMutexW(None, 0, MUTEX_NAME)
    last_err = kernel32.GetLastError()
    if handle and last_err == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return False, None
    return True, handle


def send_args_to_primary_instance(args_list, timeout_total=6.0):
    """Send CLI file paths (JSON-encoded, newline-terminated) to the primary instance."""
    clean_paths = [os.path.abspath(p.strip().strip('"')) for p in args_list if p and p.strip()]
    payload_obj = {"action": "open_files", "paths": clean_paths}
    wire_bytes = (json.dumps(payload_obj, ensure_ascii=False) + "\n").encode("utf-8")

    deadline = time.monotonic() + timeout_total
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((IPC_HOST, IPC_PORT), timeout=0.6) as sock:
                sock.sendall(wire_bytes)
                sock.shutdown(socket.SHUT_WR)
                ack = sock.recv(16)
                if ack.startswith(b"OK"):
                    return True
        except OSError:
            time.sleep(0.12)
    return False


# ==============================================================================
# Windows Explorer Right-Click Context Menu Integration (HKCU - No Admin Needed)
# ==============================================================================
def get_launch_command():
    """Build the command executed by Windows Explorer when right-clicking a .pdf file."""
    if getattr(sys, "frozen", False):
        exe_path = os.path.abspath(sys.executable)
        return f'"{exe_path}" "%1"'

    python_exe = os.path.abspath(sys.executable)
    if IS_WINDOWS and python_exe.lower().endswith("python.exe"):
        pythonw_candidate = python_exe[:-10] + "pythonw.exe"
        if os.path.exists(pythonw_candidate):
            python_exe = pythonw_candidate

    script_path = os.path.abspath(__file__)
    return f'"{python_exe}" "{script_path}" "%1"'


def get_icon_registry_value():
    """Return an icon path for the Windows Explorer context menu if available."""
    if getattr(sys, "frozen", False):
        return f'"{os.path.abspath(sys.executable)}",0'
    script_dir = os.path.dirname(os.path.abspath(__file__))
    ico_candidate = os.path.join(script_dir, "invoice_renamer.ico")
    if os.path.exists(ico_candidate):
        return f'"{ico_candidate}",0'
    return None


def is_context_menu_enabled():
    """Check whether the HKCU .pdf right-click entry exists."""
    if not IS_WINDOWS or winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REGISTRY_PDF_SHELL_PATH, 0, winreg.KEY_READ):
            return True
    except OSError:
        return False


def _delete_registry_tree(root_key, subkey):
    """Recursively delete a registry key and its subkeys."""
    with winreg.OpenKey(root_key, subkey, 0, winreg.KEY_ALL_ACCESS) as key:
        while True:
            try:
                child = winreg.EnumKey(key, 0)
                _delete_registry_tree(key, child)
            except OSError:
                break
    winreg.DeleteKey(root_key, subkey)


def set_context_menu_enabled(enabled):
    """Register or unregister 'Rename with Invoice Renamer' for .pdf files in HKCU."""
    if not IS_WINDOWS or winreg is None:
        raise RuntimeError("Windows Registry integration is only supported on Windows.")

    if enabled:
        cmd_str = get_launch_command()
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            REGISTRY_PDF_SHELL_PATH,
            0,
            winreg.KEY_WRITE,
        ) as shell_key:
            winreg.SetValueEx(shell_key, None, 0, winreg.REG_SZ, CONTEXT_MENU_LABEL)
            winreg.SetValueEx(shell_key, "MUIVerb", 0, winreg.REG_SZ, CONTEXT_MENU_LABEL)
            icon_val = get_icon_registry_value()
            if icon_val:
                winreg.SetValueEx(shell_key, "Icon", 0, winreg.REG_SZ, icon_val)

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            rf"{REGISTRY_PDF_SHELL_PATH}\command",
            0,
            winreg.KEY_WRITE,
        ) as cmd_key:
            winreg.SetValueEx(cmd_key, None, 0, winreg.REG_SZ, cmd_str)
    else:
        try:
            _delete_registry_tree(winreg.HKEY_CURRENT_USER, REGISTRY_PDF_SHELL_PATH)
        except FileNotFoundError:
            pass


# ==============================================================================
# Self-Contained Vector-Style Icon Factory (Pillow + Pure Tk PhotoImage Fallback)
# ==============================================================================
class IconFactory:
    """Generates crisp UI icons in memory with zero external file dependencies."""

    def __init__(self, scale=1.0):
        self.scale = max(1.0, scale)
        self._cache = {}

    def get(self, name, size=18, color="#FFFFFF"):
        key = (name, size, color)
        if key in self._cache:
            return self._cache[key]

        px = max(14, int(round(size * self.scale)))
        if HAS_PIL:
            photo = self._render_pil(name, px, color)
        else:
            photo = self._render_tk_fallback(name, px, color)

        self._cache[key] = photo
        return photo

    def _render_pil(self, name, px, color):
        ss = 4
        w = px * ss
        img = Image.new("RGBA", (w, w), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        lw = max(2, int(w * 0.085))
        pad = int(w * 0.14)

        if name == "add_file":
            draw.rounded_rectangle(
                [pad, int(w * 0.1), int(w * 0.72), int(w * 0.88)],
                radius=int(w * 0.1),
                outline=color,
                width=lw,
            )
            cx, cy, r = int(w * 0.74), int(w * 0.74), int(w * 0.21)
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill="#10B981")
            arm = int(r * 0.55)
            draw.line([cx - arm, cy, cx + arm, cy], fill="#FFFFFF", width=lw)
            draw.line([cx, cy - arm, cx, cy + arm], fill="#FFFFFF", width=lw)

        elif name == "folder":
            draw.rounded_rectangle(
                [pad, int(w * 0.28), w - pad, int(w * 0.84)],
                radius=int(w * 0.1),
                outline=color,
                width=lw,
            )
            draw.polygon(
                [
                    (pad, int(w * 0.28)),
                    (int(w * 0.42), int(w * 0.28)),
                    (int(w * 0.50), int(w * 0.18)),
                    (pad, int(w * 0.18)),
                ],
                fill=color,
            )

        elif name == "clear":
            draw.line([int(w * 0.2), int(w * 0.26), int(w * 0.8), int(w * 0.26)], fill=color, width=lw)
            draw.rectangle([int(w * 0.38), int(w * 0.15), int(w * 0.62), int(w * 0.26)], outline=color, width=lw)
            draw.rounded_rectangle(
                [int(w * 0.26), int(w * 0.28), int(w * 0.74), int(w * 0.86)],
                radius=int(w * 0.08),
                outline=color,
                width=lw,
            )
            draw.line([int(w * 0.42), int(w * 0.40), int(w * 0.42), int(w * 0.74)], fill=color, width=lw)
            draw.line([int(w * 0.58), int(w * 0.40), int(w * 0.58), int(w * 0.74)], fill=color, width=lw)

        elif name == "play_rename":
            draw.ellipse([pad, pad, w - pad, w - pad], outline=color, width=lw)
            draw.polygon(
                [
                    (int(w * 0.41), int(w * 0.32)),
                    (int(w * 0.41), int(w * 0.68)),
                    (int(w * 0.70), int(w * 0.50)),
                ],
                fill=color,
            )

        elif name == "settings":
            cx, cy = w // 2, w // 2
            outer_r = int(w * 0.34)
            inner_r = int(w * 0.15)
            for deg in range(0, 360, 45):
                rad = math.radians(deg)
                x1 = cx + int(math.cos(rad) * (outer_r - lw))
                y1 = cy + int(math.sin(rad) * (outer_r - lw))
                x2 = cx + int(math.cos(rad) * (outer_r + lw))
                y2 = cy + int(math.sin(rad) * (outer_r + lw))
                draw.line([x1, y1, x2, y2], fill=color, width=int(lw * 1.25))
            draw.ellipse([cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r], outline=color, width=lw)
            draw.ellipse([cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r], outline=color, width=lw)

        elif name == "pdf_badge":
            draw.rounded_rectangle(
                [int(w * 0.14), int(w * 0.08), int(w * 0.86), int(w * 0.92)],
                radius=int(w * 0.14),
                fill="#DC2626",
            )
            draw.line([int(w * 0.28), int(w * 0.38), int(w * 0.72), int(w * 0.38)], fill="#FFFFFF", width=lw)
            draw.line([int(w * 0.28), int(w * 0.56), int(w * 0.72), int(w * 0.56)], fill="#FFFFFF", width=lw)
            draw.line([int(w * 0.28), int(w * 0.74), int(w * 0.55), int(w * 0.74)], fill="#FFFFFF", width=lw)

        elif name == "drop_cloud":
            cx = w // 2
            draw.rounded_rectangle(
                [int(w * 0.14), int(w * 0.56), int(w * 0.86), int(w * 0.84)],
                radius=int(w * 0.10),
                outline=color,
                width=lw,
            )
            draw.line([cx, int(w * 0.20), cx, int(w * 0.64)], fill=color, width=lw)
            draw.polygon(
                [
                    (cx, int(w * 0.14)),
                    (int(w * 0.34), int(w * 0.34)),
                    (int(w * 0.66), int(w * 0.34)),
                ],
                fill=color,
            )

        elif name == "status_ready":
            draw.ellipse([pad, pad, w - pad, w - pad], fill="#2563EB")
            draw.ellipse([int(w * 0.38), int(w * 0.38), int(w * 0.62), int(w * 0.62)], fill="#FFFFFF")

        elif name == "status_success":
            draw.ellipse([pad, pad, w - pad, w - pad], fill="#16A34A")
            draw.line(
                [
                    (int(w * 0.30), int(w * 0.52)),
                    (int(w * 0.45), int(w * 0.67)),
                    (int(w * 0.72), int(w * 0.36)),
                ],
                fill="#FFFFFF",
                width=lw,
            )

        elif name == "status_warning":
            draw.polygon(
                [
                    (w // 2, int(w * 0.14)),
                    (int(w * 0.88), int(w * 0.84)),
                    (int(w * 0.12), int(w * 0.84)),
                ],
                fill="#D97706",
            )
            draw.line([w // 2, int(w * 0.38), w // 2, int(w * 0.60)], fill="#FFFFFF", width=lw)
            draw.ellipse([w // 2 - lw // 2, int(w * 0.68), w // 2 + lw // 2, int(w * 0.76)], fill="#FFFFFF")

        elif name == "status_error":
            draw.ellipse([pad, pad, w - pad, w - pad], fill="#DC2626")
            draw.line([int(w * 0.34), int(w * 0.34), int(w * 0.66), int(w * 0.66)], fill="#FFFFFF", width=lw)
            draw.line([int(w * 0.66), int(w * 0.34), int(w * 0.34), int(w * 0.66)], fill="#FFFFFF", width=lw)

        resized = img.resize((px, px), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(resized)

    def _render_tk_fallback(self, name, px, color):
        """Pure-Tkinter PhotoImage fallback if Pillow is not installed."""
        img = tk.PhotoImage(width=px, height=px)
        fill_map = {
            "pdf_badge": "#DC2626",
            "status_ready": "#2563EB",
            "status_success": "#16A34A",
            "status_warning": "#D97706",
            "status_error": "#DC2626",
        }
        c = fill_map.get(name, color)
        m = max(2, px // 6)
        img.put(c, to=(m, m, px - m, px - m))
        return img


# ==============================================================================
# Main Desktop Application
# ==============================================================================
class InvoiceRenamerApp:
    BG_APP = "#F1F5F9"
    BG_CARD = "#FFFFFF"
    BG_SUBTLE = "#F8FAFC"
    BG_DROP_IDLE = "#F8FAFC"
    BG_DROP_ACTIVE = "#EFF6FF"
    BORDER_DEFAULT = "#CBD5E1"
    BORDER_ACTIVE = "#2563EB"
    TEXT_PRIMARY = "#0F172A"
    TEXT_SECONDARY = "#475569"
    TEXT_MUTED = "#808080"

    PRIMARY_BLUE = "#2563EB"
    EMERALD = "#059669"
    TEAL = "#0D9488"
    DANGER = "#DC2626"
    SLATE_BTN = "#475569"

    def __init__(self, root, initial_files=None):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1060x680")
        self.root.minsize(880, 560)
        self.root.configure(bg=self.BG_APP)

        self.msg_queue = queue.Queue()
        self.queue_items = []
        self._queued_paths_norm = set()

        self._ipc_server_socket = None
        self._ipc_stop_event = threading.Event()
        self._highlight_timer_id = None
        self._poll_timer_id = None
        self._closing = False
        self._dnd_hook = None

        try:
            dpi = self.root.winfo_fpixels("1i")
            self.dpi_scale = max(1.0, dpi / 96.0)
        except Exception:
            self.dpi_scale = 1.0

        self.icons = IconFactory(scale=self.dpi_scale)

        self._configure_ttk_styles()
        self._build_ui()
        self._dnd_hook = enable_windows_drag_drop(self.root, self.handle_dropped_files)
        self._start_ipc_server()

        self._poll_timer_id = self.root.after(100, self.process_queue)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        if initial_files:
            self.msg_queue.put({"type": "add_files", "paths": list(initial_files), "bring_to_front": False})

    # --------------------------------------------------------------------------
    # Styling & Layout Construction
    # --------------------------------------------------------------------------
    def _configure_ttk_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        row_h = max(30, int(32 * self.dpi_scale))
        style.configure(
            "Modern.Treeview",
            background=self.BG_CARD,
            foreground=self.TEXT_PRIMARY,
            fieldbackground=self.BG_CARD,
            borderwidth=0,
            relief="flat",
            rowheight=row_h,
            font=("Segoe UI", 10),
        )
        style.map(
            "Modern.Treeview",
            background=[("selected", "#DBEAFE")],
            foreground=[("selected", "#1E3A8A")],
        )
        style.configure(
            "Modern.Treeview.Heading",
            background="#E2E8F0",
            foreground=self.TEXT_PRIMARY,
            relief="flat",
            borderwidth=0,
            padding=(10, 8),
            font=("Segoe UI", 10, "bold"),
        )
        style.map("Modern.Treeview.Heading", background=[("active", "#CBD5E1")])

    def _build_ui(self):
        # 1. Fixed Bottom Footer
        footer_wrapper = tk.Frame(self.root, bg=self.BG_SUBTLE)
        footer_wrapper.pack(side=tk.BOTTOM, fill=tk.X)

        tk.Frame(footer_wrapper, bg="#E2E8F0", height=1).pack(side=tk.TOP, fill=tk.X)

        self.footer_label = tk.Label(
            footer_wrapper,
            text=FOOTER_TEXT,
            fg=self.TEXT_MUTED,
            bg=self.BG_SUBTLE,
            font=("Segoe UI", 8),
            pady=5,
            padx=12,
            anchor="center",
        )
        self.footer_label.pack(fill=tk.X)

        # 2. Main Content Container
        main_container = tk.Frame(self.root, bg=self.BG_APP, padx=16, pady=12)
        main_container.pack(fill=tk.BOTH, expand=True)

        # 3. Header & Action Toolbar Card
        header_card = tk.Frame(
            main_container,
            bg=self.BG_CARD,
            padx=16,
            pady=12,
            highlightbackground="#E2E8F0",
            highlightthickness=1,
        )
        header_card.pack(fill=tk.X, pady=(0, 10))

        title_row = tk.Frame(header_card, bg=self.BG_CARD)
        title_row.pack(fill=tk.X, pady=(0, 10))

        title_left = tk.Frame(title_row, bg=self.BG_CARD)
        title_left.pack(side=tk.LEFT)

        tk.Label(
            title_left,
            image=self.icons.get("pdf_badge", size=24),
            bg=self.BG_CARD,
        ).pack(side=tk.LEFT, padx=(0, 10))

        title_text_box = tk.Frame(title_left, bg=self.BG_CARD)
        title_text_box.pack(side=tk.LEFT)

        tk.Label(
            title_text_box,
            text="Invoice Renamer",
            bg=self.BG_CARD,
            fg=self.TEXT_PRIMARY,
            font=("Segoe UI", 14, "bold"),
            anchor="w",
        ).pack(anchor="w")

        tk.Label(
            title_text_box,
            text="أداة إعادة تسمية الفواتير الإلكترونية تلقائياً حسب الصيغة القياسية",
            bg=self.BG_CARD,
            fg=self.TEXT_SECONDARY,
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(anchor="w")

        self.counter_badge = tk.Label(
            title_row,
            text="0 جاهز  /  0 إجمالي",
            bg="#EFF6FF",
            fg=self.PRIMARY_BLUE,
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=5,
        )
        self.counter_badge.pack(side=tk.RIGHT, anchor="center")

        toolbar_row = tk.Frame(header_card, bg=self.BG_CARD)
        toolbar_row.pack(fill=tk.X)

        self.btn_select_files = self._make_button(
            toolbar_row,
            text="اختيار ملفات PDF",
            icon=self.icons.get("add_file", size=17, color="#FFFFFF"),
            bg=self.PRIMARY_BLUE,
            fg="#FFFFFF",
            command=self.select_files,
        )
        self.btn_select_files.pack(side=tk.RIGHT, padx=(6, 0))

        self.btn_select_folder = self._make_button(
            toolbar_row,
            text="اختيار مجلد كامل",
            icon=self.icons.get("folder", size=17, color="#FFFFFF"),
            bg=self.EMERALD,
            fg="#FFFFFF",
            command=self.select_folder,
        )
        self.btn_select_folder.pack(side=tk.RIGHT, padx=6)

        self.btn_context_menu = self._make_button(
            toolbar_row,
            text="",
            icon=self.icons.get("settings", size=17, color="#FFFFFF"),
            bg=self.SLATE_BTN,
            fg="#FFFFFF",
            command=self.toggle_context_menu,
        )
        self.btn_context_menu.pack(side=tk.RIGHT, padx=6)
        self.refresh_context_menu_button()

        self.btn_clear = self._make_button(
            toolbar_row,
            text="مسح القائمة",
            icon=self.icons.get("clear", size=17, color="#FFFFFF"),
            bg=self.DANGER,
            fg="#FFFFFF",
            command=self.clear_list,
        )
        self.btn_clear.pack(side=tk.LEFT)

        # 4. Main Workspace Card (Drag-and-Drop Zone + File Preview Table)
        workspace_card = tk.Frame(
            main_container,
            bg=self.BG_CARD,
            padx=14,
            pady=14,
            highlightbackground="#E2E8F0",
            highlightthickness=1,
        )
        workspace_card.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        self.drop_zone = tk.Frame(
            workspace_card,
            bg=self.BG_DROP_IDLE,
            highlightbackground=self.BORDER_DEFAULT,
            highlightcolor=self.BORDER_DEFAULT,
            highlightthickness=2,
            padx=14,
            pady=10,
            cursor="hand2",
        )
        self.drop_zone.pack(fill=tk.X, pady=(0, 10))

        drop_inner = tk.Frame(self.drop_zone, bg=self.BG_DROP_IDLE)
        drop_inner.pack()

        self.drop_icon_label = tk.Label(
            drop_inner,
            image=self.icons.get("drop_cloud", size=22, color=self.PRIMARY_BLUE),
            bg=self.BG_DROP_IDLE,
            cursor="hand2",
        )
        self.drop_icon_label.pack(side=tk.LEFT, padx=(0, 10))

        self.drop_text_label = tk.Label(
            drop_inner,
            text="Drag & Drop PDF files or folders here or click to browse  •  اسحب ملفات أو مجلدات PDF وأفلتها هنا",
            bg=self.BG_DROP_IDLE,
            fg=self.TEXT_SECONDARY,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self.drop_text_label.pack(side=tk.LEFT)

        for w in (self.drop_zone, drop_inner, self.drop_icon_label, self.drop_text_label):
            w.bind("<Button-1>", lambda _e: self.select_files())

        tree_container = tk.Frame(
            workspace_card,
            bg=self.BG_CARD,
            highlightbackground="#E2E8F0",
            highlightthickness=1,
        )
        tree_container.pack(fill=tk.BOTH, expand=True)

        columns = ("new_name", "old_name", "status")
        self.tree = ttk.Treeview(
            tree_container,
            columns=columns,
            show="tree headings",
            style="Modern.Treeview",
            selectmode="extended",
        )
        self.tree.heading("#0", text="نوع الملف")
        self.tree.heading("new_name", text="الاسم الجديد المقترح")
        self.tree.heading("old_name", text="الاسم الحالي")
        self.tree.heading("status", text="الحالة")

        self.tree.column("#0", width=95, minwidth=85, stretch=False, anchor="center")
        self.tree.column("new_name", width=430, minwidth=240, anchor="e")
        self.tree.column("old_name", width=360, minwidth=200, anchor="e")
        self.tree.column("status", width=120, minwidth=100, stretch=False, anchor="center")

        self.tree.tag_configure("ready", foreground="#0F172A")
        self.tree.tag_configure("skip", foreground="#B45309", background="#FFFBEB")
        self.tree.tag_configure("done", foreground="#15803D", background="#F0FDF4")
        self.tree.tag_configure("error", foreground="#B91C1C", background="#FEF2F2")

        scrollbar = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.LEFT, fill=tk.Y)
        self.tree.pack(fill=tk.BOTH, expand=True)

        # 5. Primary Execution Bar
        action_bar = tk.Frame(main_container, bg=self.BG_APP)
        action_bar.pack(fill=tk.X)

        self.status_hint = tk.Label(
            action_bar,
            text="جاهز لاستقبال الفواتير بصيغة PDF",
            bg=self.BG_APP,
            fg=self.TEXT_SECONDARY,
            font=("Segoe UI", 9),
        )
        self.status_hint.pack(side=tk.LEFT, pady=6)

        self.btn_execute = self._make_button(
            action_bar,
            text="تنفيذ إعادة التسمية الآن",
            icon=self.icons.get("play_rename", size=19, color="#FFFFFF"),
            bg=self.PRIMARY_BLUE,
            fg="#FFFFFF",
            font=("Segoe UI", 11, "bold"),
            padx=24,
            pady=9,
            command=self.rename_files,
        )
        self.btn_execute.pack(side=tk.RIGHT)

    def _make_button(
        self,
        parent,
        text,
        icon,
        bg,
        fg,
        command,
        font=("Segoe UI", 10, "bold"),
        padx=14,
        pady=7,
    ):
        return tk.Button(
            parent,
            text=f"  {text}",
            image=icon,
            compound=tk.LEFT,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            cursor="hand2",
            font=font,
            padx=padx,
            pady=pady,
        )

    # --------------------------------------------------------------------------
    # Native Drop Handler & Visual Feedback
    # --------------------------------------------------------------------------
    def _collect_pdf_paths(self, entries):
        """Recursively scan folders and filter files strictly for .pdf (case-insensitive)."""
        pdf_paths = []
        append_pdf = pdf_paths.append
        for raw in entries or []:
            if not raw:
                continue
            try:
                clean = os.path.abspath(str(raw).strip().strip('"'))
                if not os.path.exists(clean):
                    continue
                if os.path.isfile(clean):
                    if clean.lower().endswith(".pdf"):
                        append_pdf(clean)
                elif os.path.isdir(clean):
                    for root_dir, _dirs, files in os.walk(clean):
                        join_path = os.path.join
                        for fn in files:
                            if fn.lower().endswith(".pdf"):
                                append_pdf(join_path(root_dir, fn))
            except Exception as exc:
                logger.warning("Skipping invalid dropped entry %r: %s", raw, exc)
        return pdf_paths

    def _highlight_drop_zone(self, status_msg):
        if self._closing:
            return
        try:
            if self._highlight_timer_id is not None:
                self.root.after_cancel(self._highlight_timer_id)
                self._highlight_timer_id = None

            self.drop_zone.config(
                bg=self.BG_DROP_ACTIVE,
                highlightbackground=self.BORDER_ACTIVE,
                highlightcolor=self.BORDER_ACTIVE,
                highlightthickness=3,
            )
            for child in self.drop_zone.winfo_children():
                child.config(bg=self.BG_DROP_ACTIVE)
            self.drop_icon_label.config(bg=self.BG_DROP_ACTIVE)
            self.drop_text_label.config(bg=self.BG_DROP_ACTIVE, fg=self.PRIMARY_BLUE)
            self.status_hint.config(text=status_msg)

            def _reset():
                self._highlight_timer_id = None
                if self._closing:
                    return
                try:
                    self.drop_zone.config(
                        bg=self.BG_DROP_IDLE,
                        highlightbackground=self.BORDER_DEFAULT,
                        highlightcolor=self.BORDER_DEFAULT,
                        highlightthickness=2,
                    )
                    for child in self.drop_zone.winfo_children():
                        child.config(bg=self.BG_DROP_IDLE)
                    self.drop_icon_label.config(bg=self.BG_DROP_IDLE)
                    self.drop_text_label.config(bg=self.BG_DROP_IDLE, fg=self.TEXT_SECONDARY)
                except tk.TclError:
                    pass

            self._highlight_timer_id = self.root.after(1200, _reset)
        except tk.TclError:
            pass

    def handle_dropped_files(self, dropped_entries):
        """Runs strictly on the main Tkinter thread after DragFinish(hDrop) completes."""
        if self._closing:
            return
        try:
            pdf_paths = self._collect_pdf_paths(dropped_entries)
            added = self.add_files(pdf_paths)
            self._highlight_drop_zone(f"Added {added} PDF file(s)")
        except Exception as exc:
            logger.exception("Error handling dropped files: %s", exc)
            try:
                self.status_hint.config(text=f"خطأ أثناء معالجة الملفات المسحوبة: {exc}")
            except tk.TclError:
                pass

    # --------------------------------------------------------------------------
    # Thread-Safe Queue Processing (Main GUI Thread Only)
    # --------------------------------------------------------------------------
    def process_queue(self):
        """Poll self.msg_queue safely from the Tkinter main thread."""
        if self._closing:
            return
        try:
            while True:
                msg = self.msg_queue.get_nowait()
                msg_type = msg.get("type")

                if msg_type == "add_files":
                    pdf_paths = self._collect_pdf_paths(msg.get("paths", []))
                    added = self.add_files(pdf_paths)
                    if msg.get("bring_to_front"):
                        self._bring_window_to_front()
                    if added > 0:
                        self.status_hint.config(text=f"Added {added} PDF file(s)")

                elif msg_type == "status":
                    self.status_hint.config(text=msg.get("text", ""))
        except queue.Empty:
            pass
        except Exception as exc:
            logger.exception("Error processing UI message queue: %s", exc)
            try:
                self.status_hint.config(text=f"تنبيه: {exc}")
            except tk.TclError:
                pass
        finally:
            if not self._closing and not self._ipc_stop_event.is_set():
                try:
                    self._poll_timer_id = self.root.after(100, self.process_queue)
                except tk.TclError:
                    pass

    def _bring_window_to_front(self):
        """Restore and focus the single open application window safely on the main thread."""
        if self._closing:
            return
        try:
            if self.root.state() == "iconic":
                self.root.deiconify()
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(150, self._clear_topmost_safe)
            self.root.focus_force()
        except tk.TclError:
            pass

    def _clear_topmost_safe(self):
        if self._closing:
            return
        try:
            self.root.attributes("-topmost", False)
        except tk.TclError:
            pass

    # --------------------------------------------------------------------------
    # Background TCP IPC Listener (Strict No-Tkinter-Access Zone)
    # --------------------------------------------------------------------------
    def _start_ipc_server(self):
        """Start daemon socket server that ONLY pushes parsed paths into self.msg_queue."""
        def server_loop():
            srv = None
            try:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.settimeout(0.5)
                srv.bind((IPC_HOST, IPC_PORT))
                srv.listen(16)
                self._ipc_server_socket = srv
            except OSError:
                return

            while not self._ipc_stop_event.is_set():
                try:
                    conn, _addr = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break

                threading.Thread(
                    target=self._handle_ipc_client,
                    args=(conn,),
                    daemon=True,
                ).start()

        threading.Thread(target=server_loop, daemon=True).start()

    def _handle_ipc_client(self, conn):
        """Read newline-delimited JSON payloads from a secondary instance and enqueue paths."""
        try:
            conn.settimeout(2.0)
            chunks = []
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                chunks.append(data)

            raw_text = b"".join(chunks).decode("utf-8", errors="replace")
            collected_paths = []

            for line in raw_text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict) and isinstance(obj.get("paths"), list):
                        collected_paths.extend(str(p) for p in obj["paths"] if p)
                except json.JSONDecodeError:
                    collected_paths.append(line)

            if collected_paths and not self._ipc_stop_event.is_set():
                self.msg_queue.put({
                    "type": "add_files",
                    "paths": collected_paths,
                    "bring_to_front": True,
                })

            try:
                conn.sendall(b"OK\n")
            except OSError:
                pass
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    # --------------------------------------------------------------------------
    # Windows Context Menu Toggle
    # --------------------------------------------------------------------------
    def refresh_context_menu_button(self):
        if is_context_menu_enabled():
            self.btn_context_menu.config(
                text="  قائمة النقر الأيمن: مفعّلة",
                bg=self.TEAL,
                activebackground=self.TEAL,
            )
        else:
            self.btn_context_menu.config(
                text="  تفعيل قائمة النقر الأيمن (.pdf)",
                bg=self.SLATE_BTN,
                activebackground=self.SLATE_BTN,
            )

    def toggle_context_menu(self):
        target = not is_context_menu_enabled()
        try:
            set_context_menu_enabled(target)
            self.refresh_context_menu_button()
            if target:
                messagebox.showinfo(
                    "تم التفعيل بنجاح",
                    "تمت إضافة خيار 'Rename with Invoice Renamer' إلى قائمة النقر بزر الماوس الأيمن لملفات PDF في Windows Explorer.",
                )
            else:
                messagebox.showinfo(
                    "تم الإيقاف",
                    "تمت إزالة خيار 'Rename with Invoice Renamer' من قائمة النقر بزر الماوس الأيمن.",
                )
        except Exception as exc:
            messagebox.showerror("خطأ", f"تعذر تحديث سجل Windows:\n{exc}")

    # --------------------------------------------------------------------------
    # Invoice Filename Parsing & Queue Management
    # --------------------------------------------------------------------------
    @staticmethod
    def clean_filename(name):
        return _RE_WHITESPACE_COLLAPSE.sub(" ", _RE_INVALID_FILENAME_CHARS.sub("-", name)).strip()

    @staticmethod
    def _extract_balanced_blocks(text, start_pos, expected_count=4):
        """
        Extract balanced parenthesized blocks starting at `start_pos` (index of first '(').
        Supports nested parentheses inside party names (e.g., '(352256648 فيرست (اون لاين))').
        """
        blocks = []
        n = len(text)
        idx = start_pos

        while idx < n and len(blocks) < expected_count:
            if text[idx] != "(":
                return None
            depth = 1
            content_start = idx + 1
            pos = content_start
            while pos < n and depth > 0:
                ch = text[pos]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0:
                        blocks.append(text[content_start:pos])
                        pos += 1
                        break
                pos += 1

            if depth != 0:
                return None

            if len(blocks) < expected_count:
                sep_match = _RE_DASH_OPEN_PAREN.match(text, pos)
                if not sep_match:
                    return None
                idx = sep_match.end() - 1
            else:
                idx = pos

        trailing = text[idx:].strip()
        if trailing and trailing != "-":
            return None
        return blocks

    @staticmethod
    def _extract_party_name(raw_party):
        """
        Clean and normalize party text (seller/buyer):
        - Strips outer/extra whitespace.
        - Handles 'undefined <descriptor>' by discarding 'undefined' and keeping descriptor.
        - Strips leading registration ID (numeric or alphanumeric/foreign like GB364877743)
          while preserving nested parentheses inside the name.
        """
        cleaned = _RE_WHITESPACE_COLLAPSE.sub(" ", raw_party).strip()
        if not cleaned:
            return ""

        undef_match = _RE_UNDEFINED_PARTY.match(cleaned)
        if undef_match:
            descriptor = (undef_match.group(1) or "").strip()
            return descriptor

        reg_match = _RE_REG_PREFIX.match(cleaned)
        if reg_match:
            return reg_match.group(1).strip()

        return cleaned

    def parse_invoice_name(self, filename):
        stem = _RE_TRAILING_PDF.sub("", filename).strip()
        header_match = _RE_HEADER_PREFIX.match(stem)
        if not header_match:
            return None

        date_str = header_match.group(1)
        blocks = self._extract_balanced_blocks(stem, header_match.end() - 1, expected_count=4)
        if not blocks or len(blocks) != 4:
            return None

        inv_num_raw, seller_raw, buyer_raw, doc_type_raw = blocks
        inv_num = _RE_WHITESPACE_COLLAPSE.sub(" ", inv_num_raw).strip()
        doc_type = _RE_WHITESPACE_COLLAPSE.sub(" ", doc_type_raw).strip()

        if not inv_num:
            return None

        seller = self._extract_party_name(seller_raw)
        buyer = self._extract_party_name(buyer_raw)
        if not seller or not buyer:
            return None

        if "فاتورة استيراد" in doc_type:
            doc_label = "فاتورة استيراد"
        elif "اشعار دائن" in doc_type:
            doc_label = "اشعار دائن"
        elif "اشعار مدين" in doc_type:
            doc_label = "اشعار مدين"
        else:
            doc_label = "فاتورة"

        dt = datetime.strptime(date_str, "%Y-%m-%d")
        formatted_date = f"{dt.day}-{dt.month}-{dt.year}"

        new_name = (
            f"{doc_label} {seller} الي {buyer} "
            f"بتاريخ {formatted_date} رقم {inv_num}.pdf"
        )
        return self.clean_filename(new_name)

    def _update_counter_badge(self):
        ready_count = sum(1 for item in self.queue_items if item["valid"] and item["status"] == "ready")
        total_count = len(self.queue_items)
        self.counter_badge.config(text=f"{ready_count} جاهز  /  {total_count} إجمالي")

    def add_files(self, file_paths):
        """Deduplicate, validate, and insert PDF files into the preview list safely."""
        added_count = 0
        queued_set = self._queued_paths_norm
        items_list = self.queue_items
        tree_insert = self.tree.insert
        icon_pdf = self.icons.get("pdf_badge", size=16)
        icon_warn = self.icons.get("status_warning", size=16)
        parse_fn = self.parse_invoice_name
        path_abs = os.path.abspath
        path_isfile = os.path.isfile
        path_normcase = os.path.normcase
        path_dirname = os.path.dirname
        path_basename = os.path.basename

        for raw_path in file_paths or []:
            if not raw_path:
                continue
            try:
                clean_path = path_abs(str(raw_path).strip().strip('"'))
                if not clean_path.lower().endswith(".pdf"):
                    continue
                if not path_isfile(clean_path):
                    continue

                norm_key = path_normcase(clean_path)
                if norm_key in queued_set:
                    continue

                folder = path_dirname(clean_path)
                old_name = path_basename(clean_path)
                new_name = parse_fn(old_name)

                queued_set.add(norm_key)

                if new_name:
                    item_id = tree_insert(
                        "",
                        tk.END,
                        text="  PDF",
                        image=icon_pdf,
                        values=(new_name, old_name, "جاهز للتسمية"),
                        tags=("ready",),
                    )
                    items_list.append({
                        "path": clean_path,
                        "norm_key": norm_key,
                        "folder": folder,
                        "old_name": old_name,
                        "new_name": new_name,
                        "valid": True,
                        "status": "ready",
                        "item_id": item_id,
                    })
                else:
                    item_id = tree_insert(
                        "",
                        tk.END,
                        text="  PDF",
                        image=icon_warn,
                        values=("--- لا يطابق الصيغة القياسية ---", old_name, "تخطي"),
                        tags=("skip",),
                    )
                    items_list.append({
                        "path": clean_path,
                        "norm_key": norm_key,
                        "folder": folder,
                        "old_name": old_name,
                        "new_name": None,
                        "valid": False,
                        "status": "skip",
                        "item_id": item_id,
                    })

                added_count += 1
            except Exception as exc:
                logger.exception("Failed adding file %r: %s", raw_path, exc)

        self._update_counter_badge()
        return added_count

    def select_files(self):
        files = filedialog.askopenfilenames(
            title="اختر ملفات الفواتير (PDF)",
            filetypes=[("ملفات PDF", "*.pdf")],
        )
        if files:
            pdf_paths = self._collect_pdf_paths(files)
            added = self.add_files(pdf_paths)
            self.status_hint.config(text=f"Added {added} PDF file(s)")

    def select_folder(self):
        folder = filedialog.askdirectory(title="اختر المجلد المحتوي على الفواتير")
        if folder:
            pdf_paths = self._collect_pdf_paths([folder])
            added = self.add_files(pdf_paths)
            self.status_hint.config(text=f"Added {added} PDF file(s)")

    def clear_list(self):
        self.queue_items.clear()
        self._queued_paths_norm.clear()
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        self._update_counter_badge()
        self.status_hint.config(text="تم مسح القائمة.")

    def rename_files(self):
        ready_items = [it for it in self.queue_items if it["valid"] and it["status"] == "ready"]
        if not ready_items:
            messagebox.showwarning("تنبيه", "لا توجد ملفات صالحة وجاهزة لإعادة التسمية في القائمة.")
            return

        success_count = 0
        errors = []
        icon_ok = self.icons.get("status_success", size=16)
        icon_err = self.icons.get("status_error", size=16)
        path_join = os.path.join
        path_exists = os.path.exists
        path_normcase = os.path.normcase
        path_splitext = os.path.splitext
        path_basename = os.path.basename
        os_rename = os.rename
        tree_item = self.tree.item

        for item in ready_items:
            folder = item["folder"]
            old_name = item["old_name"]
            new_name = item["new_name"]
            old_path = path_join(folder, old_name)
            new_path = path_join(folder, new_name)

            try:
                counter = 1
                base, ext = path_splitext(new_name)
                norm_old = path_normcase(old_path)
                while path_exists(new_path) and norm_old != path_normcase(new_path):
                    new_path = path_join(folder, f"{base} ({counter}){ext}")
                    counter += 1

                final_new_name = path_basename(new_path)
                os_rename(old_path, new_path)
                item["status"] = "done"
                item["path"] = new_path
                item["old_name"] = final_new_name
                success_count += 1
                tree_item(
                    item["item_id"],
                    image=icon_ok,
                    values=(final_new_name, old_name, "تمت التسمية ✓"),
                    tags=("done",),
                )
            except Exception as exc:
                item["status"] = "error"
                errors.append(f"{old_name}: {exc}")
                tree_item(
                    item["item_id"],
                    image=icon_err,
                    values=(new_name, old_name, "فشل التنفيذ ✕"),
                    tags=("error",),
                )

        self._update_counter_badge()
        self.status_hint.config(text=f"اكتملت العملية: تمت إعادة تسمية {success_count} ملف بنجاح.")

        msg = f"تمت إعادة تسمية {success_count} فاتورة بنجاح."
        if errors:
            msg += f"\n\nحدثت أخطاء في {len(errors)} ملف:\n" + "\n".join(errors[:5])
        messagebox.showinfo("اكتملت العملية", msg)

    def on_close(self):
        self._closing = True
        self._ipc_stop_event.set()

        for timer_id in (self._poll_timer_id, self._highlight_timer_id):
            if timer_id is not None:
                try:
                    self.root.after_cancel(timer_id)
                except Exception:
                    pass
        self._poll_timer_id = None
        self._highlight_timer_id = None

        if self._dnd_hook and callable(self._dnd_hook.get("restore")):
            try:
                self._dnd_hook["restore"]()
            except Exception:
                pass

        if self._ipc_server_socket is not None:
            try:
                self._ipc_server_socket.close()
            except OSError:
                pass

        try:
            self.root.destroy()
        except Exception:
            pass


# ==============================================================================
# Application Entry Point
# ==============================================================================
if __name__ == "__main__":
    enable_high_dpi()
    cli_args = [arg for arg in sys.argv[1:] if arg.strip()]

    is_primary, mutex_handle = acquire_single_instance_mutex()

    if not is_primary:
        send_args_to_primary_instance(cli_args, timeout_total=6.0)
        sys.exit(0)

    try:
        root = tk.Tk()
        app = InvoiceRenamerApp(root, initial_files=cli_args)
        root.mainloop()
    finally:
        if IS_WINDOWS and mutex_handle:
            try:
                ctypes.windll.kernel32.ReleaseMutex(mutex_handle)
                ctypes.windll.kernel32.CloseHandle(mutex_handle)
            except Exception:
                pass