import os
import time
import threading
import ctypes
import signal
import sys
import json
import tempfile
import numpy as np
import mss
import tkinter as tk
from tkinter import colorchooser, ttk
from pynput import keyboard
from pynput.mouse import Controller as MouseController

# ================== НАСТРОЙКИ ПО УМОЛЧАНИЮ ==================
SOUND_FILE = "1230.MP3"
SETTINGS_FILE = "settings.json"

DEFAULT_COLOR = "#00BFFF"
DEFAULT_SIZE = 30
DEFAULT_SHAPE = "square"
DEFAULT_DIFF_THRESHOLD = 30      # %
DEFAULT_PIXEL_DIFF = 25          # 0..255
DEFAULT_DELAY_MS = 0             # задержка перед кликом, мс
POLL_INTERVAL = 0.003
DEFAULT_HOTKEY_NAME = "f8"
CONFIRM_FRAMES = 1
TRIGGER_COOLDOWN = 0.0

DEFAULT_SETTINGS = {
    "color": DEFAULT_COLOR,
    "size": DEFAULT_SIZE,
    "shape": DEFAULT_SHAPE,
    "diff_threshold": DEFAULT_DIFF_THRESHOLD,
    "pixel_diff": DEFAULT_PIXEL_DIFF,
    "delay_ms": DEFAULT_DELAY_MS,
    "hotkey": DEFAULT_HOTKEY_NAME,
}
# ============================================================

# --- WinAPI ---
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010

# --- Звук ---
sound_ready = False
sound_engine = None


def resource_path(relative_path: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, relative_path)


def init_sound():
    global sound_ready, sound_engine
    path = resource_path(SOUND_FILE)
    if not os.path.exists(path):
        print(f"[!] Звук не найден: {path}")
        return
    try:
        import pygame
        pygame.mixer.init()
        sound_engine = ("pygame", pygame.mixer.Sound(path))
        sound_ready = True
        print(f"[+] Звук загружен (pygame): {path}")
        return
    except Exception:
        pass
    try:
        from playsound import playsound  # noqa
        sound_engine = ("playsound", path)
        sound_ready = True
        print(f"[+] Звук загружен (playsound): {path}")
        return
    except Exception:
        pass
    print("[!] Не удалось инициализировать звук.")


def play_sound():
    if not sound_ready or sound_engine is None:
        return
    engine, obj = sound_engine
    try:
        if engine == "pygame":
            obj.play()
        elif engine == "playsound":
            from playsound import playsound
            threading.Thread(target=playsound, args=(obj,), daemon=True).start()
    except Exception as e:
        print(f"[!] Ошибка звука: {e}")


# ================== НАСТРОЙКИ: ЗАГРУЗКА / СОХРАНЕНИЕ ==================
def _is_valid_hotkey(name: str) -> bool:
    if not name:
        return False
    if name.startswith("f") and name[1:].isdigit():
        try:
            n = int(name[1:])
            return 1 <= n <= 24
        except Exception:
            return False
    if len(name) == 1:
        return True
    return name in {
        "space", "enter", "tab", "esc", "backspace", "delete",
        "insert", "home", "end", "page_up", "page_down",
        "up", "down", "left", "right", "caps_lock", "num_lock",
        "scroll_lock", "print_screen", "pause", "menu",
    }


def _validate_settings(data: dict) -> dict:
    out = dict(DEFAULT_SETTINGS)
    try:
        color = str(data.get("color", DEFAULT_COLOR))
        if color:
            out["color"] = color
    except Exception:
        pass
    try:
        size = int(data.get("size", DEFAULT_SIZE))
        out["size"] = max(8, min(600, size))
    except Exception:
        pass
    shape = str(data.get("shape", DEFAULT_SHAPE)).lower()
    if shape in ("square", "circle"):
        out["shape"] = shape
    try:
        out["diff_threshold"] = max(1, min(100, int(data.get("diff_threshold", DEFAULT_DIFF_THRESHOLD))))
    except Exception:
        pass
    try:
        out["pixel_diff"] = max(1, min(255, int(data.get("pixel_diff", DEFAULT_PIXEL_DIFF))))
    except Exception:
        pass
    try:
        out["delay_ms"] = max(0, min(5000, int(data.get("delay_ms", DEFAULT_DELAY_MS))))
    except Exception:
        pass
    hotkey = str(data.get("hotkey", DEFAULT_HOTKEY_NAME)).strip().lower()
    if not _is_valid_hotkey(hotkey):
        hotkey = DEFAULT_HOTKEY_NAME
    out["hotkey"] = hotkey
    return out


def load_settings() -> dict:
    if not os.path.exists(SETTINGS_FILE):
        save_settings(DEFAULT_SETTINGS)
        return dict(DEFAULT_SETTINGS)
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return _validate_settings(raw)
    except Exception as e:
        print(f"[settings] Ошибка загрузки: {e}. Используются значения по умолчанию.")
        return dict(DEFAULT_SETTINGS)


def _atomic_write_json(path: str, data: dict):
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except Exception:
            pass
        raise


def save_settings(settings: dict):
    try:
        _atomic_write_json(SETTINGS_FILE, settings)
    except Exception as e:
        print(f"[settings] Ошибка сохранения: {e}")


# --- Общее состояние ---
_loaded = load_settings()
state = {
    "armed": False,
    "color": _loaded["color"],
    "size": _loaded["size"],
    "shape": _loaded["shape"],
    "diff_threshold": _loaded["diff_threshold"],
    "pixel_diff": _loaded["pixel_diff"],
    "delay_ms": _loaded["delay_ms"],
    "hotkey": _loaded["hotkey"],
}
lock = threading.Lock()
running = True
mouse_ctrl = MouseController()
_main_thread_id = threading.get_ident()

# --- Tk ---
root = None
border_win = None
border_canvas = None
border_hwnd = None
border_visible = False

var_color = None
var_size = None
var_shape = None
var_diff = None
var_pix = None
var_delay = None
var_hotkey = None
var_status = None
var_armed_btn = None
var_settings_summary = None

region = None
capturing_hotkey = False
hotkey_capture_lock = threading.Lock()
hotkey_listener = None


# ================== ОТЛОЖЕННЫЙ КЛИК (отдельный поток) ==================
class DelayedClickWorker:
    def __init__(self):
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._pending_until = None
        self._thread = None

    def schedule(self, delay_ms: int, click_fn):
        with self._lock:
            self._cancel_event.set()
            new_event = threading.Event()
            self._cancel_event = new_event
            target = time.perf_counter() + max(0, delay_ms) / 1000.0
            self._pending_until = target
            t = threading.Thread(
                target=self._run, args=(target, new_event, click_fn), daemon=True
            )
            self._thread = t
        t.start()

    def _run(self, target, cancel_event, click_fn):
        remaining = target - time.perf_counter()
        if remaining > 0:
            if cancel_event.wait(remaining):
                with self._lock:
                    if self._cancel_event is cancel_event:
                        self._pending_until = None
                return
        if cancel_event.is_set():
            with self._lock:
                if self._cancel_event is cancel_event:
                    self._pending_until = None
            return
        try:
            click_fn()
        except Exception as e:
            print(f"[click] Ошибка клика: {e}")
        with self._lock:
            if self._cancel_event is cancel_event:
                self._pending_until = None

    def cancel(self):
        with self._lock:
            self._cancel_event.set()
            self._pending_until = None

    def is_pending(self) -> bool:
        with self._lock:
            return self._pending_until is not None

    def remaining_ms(self):
        with self._lock:
            if self._pending_until is None:
                return None
            return max(0, int((self._pending_until - time.perf_counter()) * 1000))


click_worker = DelayedClickWorker()


# ================== ЛОГИКА КЛИКА ==================
def send_mouse_click():
    try:
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_void_p),
            ]

        class INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [
                ("type", ctypes.c_ulong),
                ("u", INPUT_UNION),
            ]

        INPUT_MOUSE = 0
        MOUSEEVENTF_LEFTDOWN = 0x0002
        MOUSEEVENTF_LEFTUP = 0x0004

        user32 = ctypes.windll.user32
        inputs = (INPUT * 2)()
        inputs[0].type = INPUT_MOUSE
        inputs[0].mi = MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, None)
        inputs[1].type = INPUT_MOUSE
        inputs[1].mi = MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, None)
        sent = user32.SendInput(2, ctypes.byref(inputs), ctypes.sizeof(INPUT))
        if sent != 2:
            raise RuntimeError(f"SendInput вернул {sent}")
    except Exception:
        try:
            user32 = ctypes.windll.user32
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
        except Exception as e:
            print(f"[click] Не удалось выполнить клик: {e}")


def _perform_trigger_click():
    with lock:
        armed = state["armed"]
    if not armed:
        return
    send_mouse_click()
    play_sound()
    set_armed(False)


# ================== ГЕОМЕТРИЯ / ОБОДОК ==================
def compute_region():
    global region
    with mss.mss() as sct:
        mon = sct.monitors[1]
        cx = mon["left"] + mon["width"] // 2
        cy = mon["top"] + mon["height"] // 2
        with lock:
            size = state["size"]
            region = {
                "left": cx - size // 2,
                "top": cy - size // 2,
                "width": size,
                "height": size,
            }
    return dict(region)


def force_topmost(hwnd):
    if not hwnd:
        return
    user32 = ctypes.windll.user32
    # SW_SHOWNOACTIVATE = 4 — показать, не активируя
    user32.ShowWindow(hwnd, 4)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def create_border_window():
    global border_win, border_canvas, border_hwnd
    border_win = tk.Toplevel(root)
    border_win.overrideredirect(True)
    border_win.attributes("-topmost", True)

    transparent = "#010203"
    try:
        border_win.attributes("-transparentcolor", transparent)
        border_win.config(bg=transparent)
    except tk.TclError:
        transparent = "black"
        border_win.attributes("-alpha", 0.01)
        border_win.config(bg=transparent)

    border_canvas = tk.Canvas(border_win, bg=transparent, highlightthickness=0, bd=0)
    border_canvas.pack(fill="both", expand=True)

    # ВАЖНО: дать Tk создать окно и HWND, прежде чем трогать стили.
    border_win.update_idletasks()

    # Для Toplevel winfo_id() — это child HWND; top-level получаем через GetParent.
    hwnd_child = border_win.winfo_id()
    hwnd_top = ctypes.windll.user32.GetParent(hwnd_child)
    border_hwnd = hwnd_top if hwnd_top else hwnd_child

    try:
        style = ctypes.windll.user32.GetWindowLongW(border_hwnd, GWL_EXSTYLE)
        style |= (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        ctypes.windll.user32.SetWindowLongW(border_hwnd, GWL_EXSTYLE, style)
    except Exception as e:
        print(f"[border] Не удалось применить extended style: {e}")

    # Показать окно (не withdraw!) и сразу поставить поверх.
    border_win.deiconify()
    border_win.lift()
    force_topmost(border_hwnd)
    border_win.withdraw()

    redraw_border()


def redraw_border():
    if border_canvas is None or region is None:
        return
    with lock:
        size = state["size"]
        color = state["color"]
        shape = state["shape"]
    bw = 3
    outer = size + bw * 2
    x = region["left"] - bw
    y = region["top"] - bw

    border_win.geometry(f"{outer}x{outer}+{x}+{y}")
    border_canvas.delete("all")

    if shape == "circle":
        border_canvas.create_oval(bw, bw, outer - bw, outer - bw,
                                  outline=color, width=bw)
    else:
        border_canvas.create_rectangle(0, 0, outer - 1, outer - 1,
                                       outline=color, width=bw)
    # Принудительно перерисовать canvas
    border_canvas.update_idletasks()


def poll_border():
    global border_visible
    with lock:
        is_armed = state["armed"]

    if is_armed and not border_visible:
        redraw_border()
        border_win.deiconify()
        border_win.lift()
        border_win.attributes("-topmost", True)
        force_topmost(border_hwnd)
        border_visible = True
    elif not is_armed and border_visible:
        border_win.withdraw()
        border_visible = False
    elif is_armed:
        force_topmost(border_hwnd)

    update_status_ui()
    root.after(50, poll_border)


# ================== СТАТУС / НАСТРОЙКИ В GUI ==================
def _current_settings_summary() -> str:
    with lock:
        return (f"Цвет: {state['color']} | Форма: {state['shape']} | "
                f"Размер: {state['size']}px | %: {state['diff_threshold']} | "
                f"Пиксель: {state['pixel_diff']} | Задержка: {state['delay_ms']}мс | "
                f"Клавиша: {state['hotkey'].upper()}")


def _apply_status_now(prefix=None):
    if var_status is None:
        return
    with lock:
        armed = state["armed"]
    rem = click_worker.remaining_ms()

    parts = []
    if prefix:
        parts.append(prefix)
    parts.append("Триггер: " + ("ВКЛ" if armed else "ВЫКЛ"))
    if rem is not None:
        parts.append(f"Ожидание клика: ~{rem} мс")
    else:
        parts.append("Ожидание клика: нет")
    try:
        var_status.set(" | ".join(parts))
    except Exception:
        pass


def update_status_ui(prefix: str = None):
    if root is None or var_status is None:
        return
    if threading.get_ident() == _main_thread_id:
        _apply_status_now(prefix)
        return
    try:
        root.after(0, lambda: _apply_status_now(prefix))
    except tk.TclError:
        pass


def update_settings_summary_ui():
    if root is None or var_settings_summary is None:
        return
    summary = _current_settings_summary()
    if threading.get_ident() == _main_thread_id:
        try:
            var_settings_summary.set(summary)
        except Exception:
            pass
        return
    try:
        root.after(0, lambda: var_settings_summary.set(summary))
    except tk.TclError:
        pass


# ================== ПРИМЕНЕНИЕ НАСТРОЕК ==================
def apply_settings():
    with lock:
        state["color"] = var_color.get() or DEFAULT_COLOR
        try:
            size = int(var_size.get())
        except Exception:
            size = DEFAULT_SIZE
        state["size"] = max(8, min(600, size))
        state["shape"] = var_shape.get() or DEFAULT_SHAPE
        try:
            state["diff_threshold"] = max(1, min(100, int(var_diff.get())))
        except Exception:
            state["diff_threshold"] = DEFAULT_DIFF_THRESHOLD
        try:
            state["pixel_diff"] = max(1, min(255, int(var_pix.get())))
        except Exception:
            state["pixel_diff"] = DEFAULT_PIXEL_DIFF
        try:
            state["delay_ms"] = max(0, min(5000, int(var_delay.get())))
        except Exception:
            state["delay_ms"] = DEFAULT_DELAY_MS
        hk = (var_hotkey.get() or DEFAULT_HOTKEY_NAME).strip().lower()
        if not _is_valid_hotkey(hk):
            hk = DEFAULT_HOTKEY_NAME
        state["hotkey"] = hk

    compute_region()
    redraw_border()
    # Сохранение только при выходе — schedule_save() отсюда убран.
    update_settings_summary_ui()
    update_status_ui(prefix="Применено")


def choose_color():
    color = colorchooser.askcolor(color=var_color.get(), title="Цвет ободка")[1]
    if color:
        var_color.set(color)
        apply_settings()


def set_armed(val: bool):
    with lock:
        state["armed"] = bool(val)
        hotkey = state["hotkey"].upper()
        armed_now = state["armed"]

    if not armed_now:
        click_worker.cancel()

    if root is None:
        return

    def update_widgets():
        try:
            if armed_now:
                var_armed_btn.config(text=f"Выключить ({hotkey})")
            else:
                var_armed_btn.config(text=f"Включить ({hotkey})")
        except Exception:
            pass

    if threading.get_ident() == _main_thread_id:
        update_widgets()
    else:
        try:
            root.after(0, update_widgets)
        except tk.TclError:
            pass

    update_status_ui()


# ================== ГОРЯЧАЯ КЛАВИША ==================
def _key_matches(pressed, target_name: str) -> bool:
    if target_name.startswith("f") and target_name[1:].isdigit():
        return getattr(pressed, "name", None) == target_name
    if hasattr(pressed, "char") and pressed.char:
        return pressed.char.lower() == target_name
    return getattr(pressed, "name", None) == target_name


def on_press(key):
    global capturing_hotkey
    try:
        with hotkey_capture_lock:
            is_capturing = capturing_hotkey
        if is_capturing:
            name = None
            if getattr(key, "char", None):
                name = key.char.lower()
            elif getattr(key, "name", None):
                name = key.name
            if name:
                def finish_capture():
                    global capturing_hotkey
                    if not _is_valid_hotkey(name):
                        capturing_hotkey = False
                        update_status_ui(prefix=f"Недопустимая клавиша: {name}")
                        return
                    var_hotkey.set(name)
                    capturing_hotkey = False
                    apply_settings()
                    update_status_ui(prefix=f"Клавиша захвачена: {name.upper()}")
                root.after(0, finish_capture)
            return

        with lock:
            target = state["hotkey"]
        if _key_matches(key, target):
            root.after(0, lambda: set_armed(not state["armed"]))
    except Exception:
        pass


def start_capture():
    global capturing_hotkey
    with hotkey_capture_lock:
        capturing_hotkey = True
    update_status_ui(prefix="Нажми любую клавишу для назначения...")


# ================== ЦИКЛ ЗАХВАТА ==================
def monitor_loop():
    global running
    with mss.mss() as sct:
        prev = None
        while running:
            with lock:
                is_armed = state["armed"]
                diff_threshold = state["diff_threshold"] / 100.0
                pixel_diff = state["pixel_diff"]
                delay_ms = state["delay_ms"]
                reg = dict(region) if region else None

            if not is_armed or not reg:
                prev = None
                time.sleep(0.005)
                continue

            if click_worker.is_pending():
                time.sleep(POLL_INTERVAL)
                continue

            try:
                img = np.asarray(sct.grab(reg), dtype=np.uint8)[:, :, :3]
            except Exception:
                prev = None
                time.sleep(0.01)
                continue

            if prev is None or prev.shape != img.shape:
                prev = img
                time.sleep(POLL_INTERVAL)
                continue

            delta = np.abs(img.astype(np.int16) - prev.astype(np.int16))
            changed = np.max(delta, axis=2) > pixel_diff
            changed_ratio = float(np.count_nonzero(changed)) / changed.size
            prev = img

            if changed_ratio >= diff_threshold:
                click_worker.schedule(delay_ms, _perform_trigger_click)
                update_status_ui(prefix="Триггер сработал")
                prev = None
                continue

            time.sleep(POLL_INTERVAL)


def poll_border():
    global border_visible
    with lock:
        is_armed = state["armed"]

    if is_armed and not border_visible:
        redraw_border()
        border_win.deiconify()
        force_topmost(border_hwnd)
        border_visible = True
    elif not is_armed and border_visible:
        border_win.withdraw()
        border_visible = False
    elif is_armed:
        force_topmost(border_hwnd)

    update_status_ui()

    root.after(50, poll_border)


# ================== GUI ==================
def build_gui():
    global root, var_color, var_size, var_shape, var_diff, var_pix, var_delay
    global var_hotkey, var_status, var_armed_btn, var_settings_summary

    root = tk.Tk()
    root.title("Триггер по изменению области")
    root.geometry("420x580")
    root.resizable(False, False)

    frm = ttk.Frame(root, padding=10)
    frm.pack(fill="both", expand=True)

    # Цвет
    ttk.Label(frm, text="Цвет ободка:").grid(row=0, column=0, sticky="w", pady=4)
    var_color = tk.StringVar(value=state["color"])
    ttk.Entry(frm, textvariable=var_color, width=12).grid(row=0, column=1, sticky="w")
    ttk.Button(frm, text="Выбрать…", command=choose_color).grid(row=0, column=2, sticky="w", padx=6)

    # Форма
    ttk.Label(frm, text="Форма:").grid(row=1, column=0, sticky="w", pady=4)
    var_shape = tk.StringVar(value=state["shape"])
    shape_frame = ttk.Frame(frm)
    shape_frame.grid(row=1, column=1, columnspan=2, sticky="w")
    ttk.Radiobutton(shape_frame, text="Квадрат", variable=var_shape, value="square",
                    command=apply_settings).pack(side="left")
    ttk.Radiobutton(shape_frame, text="Круг", variable=var_shape, value="circle",
                    command=apply_settings).pack(side="left", padx=8)

    # Размер
    ttk.Label(frm, text="Размер / диаметр (px):").grid(row=2, column=0, sticky="w", pady=4)
    var_size = tk.StringVar(value=str(state["size"]))
    ttk.Entry(frm, textvariable=var_size, width=8).grid(row=2, column=1, sticky="w")
    ttk.Button(frm, text="Применить", command=apply_settings).grid(row=2, column=2, sticky="w", padx=6)

    # Порог %
    ttk.Label(frm, text="Порог изменения (%):").grid(row=3, column=0, sticky="w", pady=4)
    var_diff = tk.StringVar(value=str(state["diff_threshold"]))
    ttk.Entry(frm, textvariable=var_diff, width=8).grid(row=3, column=1, sticky="w")

    # Порог пикселя
    ttk.Label(frm, text="Порог пикселя (0-255):").grid(row=4, column=0, sticky="w", pady=4)
    var_pix = tk.StringVar(value=str(state["pixel_diff"]))
    ttk.Entry(frm, textvariable=var_pix, width=8).grid(row=4, column=1, sticky="w")

    # Задержка
    ttk.Label(frm, text="Задержка перед кликом (мс):").grid(row=5, column=0, sticky="w", pady=4)
    var_delay = tk.StringVar(value=str(state["delay_ms"]))
    ttk.Entry(frm, textvariable=var_delay, width=8).grid(row=5, column=1, sticky="w")

    # Клавиша активации
    ttk.Label(frm, text="Клавиша активации:").grid(row=6, column=0, sticky="w", pady=4)
    var_hotkey = tk.StringVar(value=state["hotkey"])
    hotkey_entry = ttk.Entry(frm, textvariable=var_hotkey, width=10, state="readonly")
    hotkey_entry.grid(row=6, column=1, sticky="w")
    ttk.Button(frm, text="Захватить", command=start_capture).grid(row=6, column=2, sticky="w", padx=6)

    # Кнопка вкл/выкл
    var_armed_btn = ttk.Button(frm, text=f"Включить ({state['hotkey'].upper()})",
                               command=lambda: set_armed(not state["armed"]))
    var_armed_btn.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(12, 4))

    # Статус
    var_status = tk.StringVar(value="Готов.")
    ttk.Label(frm, textvariable=var_status, foreground="#555", wraplength=380).grid(
        row=8, column=0, columnspan=3, sticky="w")

    ttk.Separator(frm, orient="horizontal").grid(row=9, column=0, columnspan=3, sticky="ew", pady=8)

    # Сводка текущих настроек
    ttk.Label(frm, text="Текущие настройки:").grid(row=10, column=0, columnspan=3, sticky="w")
    var_settings_summary = tk.StringVar(value=_current_settings_summary())
    ttk.Label(frm, textvariable=var_settings_summary, foreground="#333",
              wraplength=380, justify="left").grid(row=11, column=0, columnspan=3, sticky="w", pady=(2, 8))

    ttk.Separator(frm, orient="horizontal").grid(row=12, column=0, columnspan=3, sticky="ew", pady=8)
    ttk.Label(frm, text=f"Звук при срабатывании: {SOUND_FILE}\n"
                        "Ободок поверх всех окон, click-through.\n"
                        "Срабатывание: первый обнаруженный переход; опрос: целевой ~3 мс.\n"
                        "Клавиша ловится глобально (в любом окне).\n"
                        f"Настройки сохраняются при выходе: {SETTINGS_FILE}",
              foreground="#777", justify="left").grid(row=13, column=0, columnspan=3, sticky="w")

    # ВАЖНО: сначала создаём окно ободка, потом применяем настройки,
    # чтобы redraw_border() реально нарисовал фигуру.
    create_border_window()
    apply_settings()

    global hotkey_listener
    hotkey_listener = keyboard.Listener(on_press=on_press)
    hotkey_listener.start()

    t = threading.Thread(target=monitor_loop, daemon=True)
    t.start()

    root.after(50, poll_border)


def shutdown():
    global running, capturing_hotkey
    running = False
    with hotkey_capture_lock:
        capturing_hotkey = False
    click_worker.cancel()

    # Синхронизируем state с текущими значениями в полях GUI,
    # чтобы сохранить именно то, что выбрал пользователь.
    try:
        if var_color is not None:
            with lock:
                state["color"] = var_color.get() or DEFAULT_COLOR
                try:
                    state["size"] = max(8, min(600, int(var_size.get())))
                except Exception:
                    pass
                state["shape"] = var_shape.get() or DEFAULT_SHAPE
                try:
                    state["diff_threshold"] = max(1, min(100, int(var_diff.get())))
                except Exception:
                    pass
                try:
                    state["pixel_diff"] = max(1, min(255, int(var_pix.get())))
                except Exception:
                    pass
                try:
                    state["delay_ms"] = max(0, min(5000, int(var_delay.get())))
                except Exception:
                    pass
                hk = (var_hotkey.get() or DEFAULT_HOTKEY_NAME).strip().lower()
                if _is_valid_hotkey(hk):
                    state["hotkey"] = hk
    except Exception:
        pass

    try:
        with lock:
            snapshot = {k: state[k] for k in DEFAULT_SETTINGS.keys()}
        save_settings(snapshot)
    except Exception:
        pass

    try:
        if hotkey_listener is not None:
            hotkey_listener.stop()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass


def _sigint(*_):
    try:
        root.after(0, shutdown)
    except Exception:
        shutdown()


def main():
    global root
    signal.signal(signal.SIGINT, _sigint)
    init_sound()
    build_gui()
    root.protocol("WM_DELETE_WINDOW", shutdown)
    root.mainloop()


if __name__ == "__main__":
    main()
