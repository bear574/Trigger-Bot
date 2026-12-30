import os
import time
import threading
import ctypes
import signal
import sys
import numpy as np
import mss
import tkinter as tk
from tkinter import colorchooser, ttk
from pynput import keyboard
from pynput.mouse import Controller as MouseController

# ================== НАСТРОЙКИ ПО УМОЛЧАНИЮ ==================
SOUND_FILE = "1230.MP3"          # путь к звуку (рядом со скриптом)
DEFAULT_COLOR = "#00BFFF"
DEFAULT_SIZE = 30
DEFAULT_DIFF_THRESHOLD = 30      # %
DEFAULT_PIXEL_DIFF = 25          # 0..255
DEFAULT_DELAY_MS = 0             # задержка перед кликом, мс
POLL_INTERVAL = 0.003  # целевой интервал ~3 мс; реальная частота зависит от захвата экрана
DEFAULT_HOTKEY_NAME = "f8"
CONFIRM_FRAMES = 1       # срабатывание по первому обнаруженному изменению
TRIGGER_COOLDOWN = 0.0   # одноразовое срабатывание отключает триггер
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

import os, sys

def resource_path(relative_path: str) -> str:
    """Путь к ресурсу и в обычном запуске, и в PyInstaller-сборке."""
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


# --- Общее состояние ---
state = {
    "armed": False,
    "color": DEFAULT_COLOR,
    "size": DEFAULT_SIZE,
    "shape": "square",
    "diff_threshold": DEFAULT_DIFF_THRESHOLD,
    "pixel_diff": DEFAULT_PIXEL_DIFF,
    "delay_ms": DEFAULT_DELAY_MS,
    "hotkey": DEFAULT_HOTKEY_NAME,   # строка: "f8", "f6", "insert", "a" и т.п.
}
lock = threading.Lock()
running = True
mouse_ctrl = MouseController()

# --- Tk ---
root = None
border_win = None
border_canvas = None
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

region = None
capturing_hotkey = False
hotkey_capture_lock = threading.Lock()
hotkey_listener = None


def compute_region():
    global region
    with mss.mss() as sct:
        mon = sct.monitors[1]  # основной монитор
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
    user32 = ctypes.windll.user32
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    user32.ShowWindow(hwnd, 5)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def create_border_window():
    global border_win, border_canvas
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

    border_canvas = tk.Canvas(border_win, bg=transparent, highlightthickness=0, bd=0)
    border_canvas.pack(fill="both", expand=True)

    hwnd = ctypes.windll.user32.GetParent(border_win.winfo_id())
    style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    style |= (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
    ctypes.windll.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)

    border_win.withdraw()


def redraw_border():
    if border_canvas is None or region is None:
        return
    size = state["size"]
    bw = 3
    outer = size + bw * 2
    x = region["left"] - bw
    y = region["top"] - bw

    border_win.geometry(f"{outer}x{outer}+{x}+{y}")
    border_canvas.delete("all")

    color = state["color"]
    if state["shape"] == "circle":
        border_canvas.create_oval(bw, bw, outer - bw, outer - bw,
                                  outline=color, width=bw)
    else:
        border_canvas.create_rectangle(0, 0, outer - 1, outer - 1,
                                       outline=color, width=bw)


def apply_settings():
    with lock:
        state["color"] = var_color.get()
        try:
            size = int(var_size.get())
        except Exception:
            size = DEFAULT_SIZE
        size = max(8, min(600, size))
        state["size"] = size
        state["shape"] = var_shape.get()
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
        state["hotkey"] = (var_hotkey.get() or DEFAULT_HOTKEY_NAME).strip().lower()

    compute_region()
    redraw_border()
    var_status.set(f"Применено: {state['shape']}, {state['size']}px, "
                   f"задержка {state['delay_ms']}мс, клавиша {state['hotkey'].upper()}")


def choose_color():
    color = colorchooser.askcolor(color=var_color.get(), title="Цвет ободка")[1]
    if color:
        var_color.set(color)
        apply_settings()


def set_armed(val: bool):
    with lock:
        state["armed"] = bool(val)
        hotkey = state["hotkey"].upper()
    if root is None:
        return
    def update_widgets():
        if val:
            var_status.set(f"Триггер ВКЛЮЧЁН ({hotkey})")
            var_armed_btn.config(text=f"Выключить ({hotkey})")
        else:
            var_status.set("Триггер выключен")
            var_armed_btn.config(text=f"Включить ({hotkey})")
    try:
        root.after(0, update_widgets)
    except tk.TclError:
        pass


# --- Глобальный хоткей с динамической сменой ---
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
                    var_hotkey.set(name)
                    capturing_hotkey = False
                    apply_settings()
                    var_status.set(f"Клавиша захвачена: {name.upper()}")
                root.after(0, finish_capture)
            return

        with lock:
            target = state["hotkey"]
            cur = state["armed"]
        if _key_matches(key, target):
            root.after(0, lambda: set_armed(not cur))
    except Exception:
        pass


def start_capture():
    global capturing_hotkey
    with hotkey_capture_lock:
        capturing_hotkey = True
    var_status.set("Нажми любую клавишу для назначения...")


def monitor_loop():
    """
    Быстрый режим обнаружения перехода:
    - сравниваем текущий кадр с непосредственно предыдущим;
    - не ждём второго подтверждающего кадра (иначе короткий переход теряется);
    - при превышении порога сразу отправляем один клик;
    - после срабатывания триггер выключается.
    """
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

            try:
                # MSS отдаёт BGRA. Берём только цветовые каналы.
                img = np.asarray(sct.grab(reg), dtype=np.uint8)[:, :, :3]
            except Exception:
                prev = None
                time.sleep(0.01)
                continue

            if prev is None or prev.shape != img.shape:
                prev = img
                continue

            # Считаем изменившиеся пиксели без преобразования всего массива в int16.
            # int16 нужен только для разности, чтобы не было переполнения uint8.
            delta = np.abs(img.astype(np.int16) - prev.astype(np.int16))
            changed = np.max(delta, axis=2) > pixel_diff
            changed_ratio = float(np.count_nonzero(changed)) / changed.size

            # Обновляем предыдущий кадр каждый цикл: фиксируем именно переход,
            # а не ждём, пока изменённая картинка продержится несколько кадров.
            prev = img

            if changed_ratio >= diff_threshold:
                if delay_ms:
                    time.sleep(delay_ms / 1000.0)

                # Отправляем down/up через SendInput — более надёжный WinAPI-ввод.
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
                        _fields_ = [
                            ("type", ctypes.c_ulong),
                            ("union", INPUT_UNION),
                        ]

                    INPUT_MOUSE = 0
                    MOUSEEVENTF_LEFTDOWN = 0x0002
                    MOUSEEVENTF_LEFTUP = 0x0004

                    user32 = ctypes.windll.user32
                    inputs = (INPUT * 2)()
                    inputs[0].type = INPUT_MOUSE
                    inputs[0].union.mi = MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTDOWN, 0, None)
                    inputs[1].type = INPUT_MOUSE
                    inputs[1].union.mi = MOUSEINPUT(0, 0, 0, MOUSEEVENTF_LEFTUP, 0, None)
                    user32.SendInput(2, ctypes.byref(inputs), ctypes.sizeof(INPUT))
                except Exception:
                    # Запасной вариант для старых/нестандартных окружений Windows.
                    user32 = ctypes.windll.user32
                    user32.mouse_event(0x0002, 0, 0, 0, 0)
                    user32.mouse_event(0x0004, 0, 0, 0, 0)

                play_sound()
                set_armed(False)
                prev = None
                continue


def poll_border():
    global border_visible
    with lock:
        is_armed = state["armed"]

    hwnd = ctypes.windll.user32.GetParent(border_win.winfo_id())

    if is_armed and not border_visible:
        border_win.deiconify()
        force_topmost(hwnd)
        border_visible = True
    elif not is_armed and border_visible:
        border_win.withdraw()
        border_visible = False
    elif is_armed:
        force_topmost(hwnd)

    root.after(50, poll_border)


def build_gui():
    global root, var_color, var_size, var_shape, var_diff, var_pix, var_delay, var_hotkey, var_status, var_armed_btn

    root = tk.Tk()
    root.title("Триггер по изменению области")
    root.geometry("400x520")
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
    ttk.Label(frm, textvariable=var_status, foreground="#555").grid(row=8, column=0, columnspan=3, sticky="w")

    ttk.Separator(frm, orient="horizontal").grid(row=9, column=0, columnspan=3, sticky="ew", pady=8)
    ttk.Label(frm, text=f"Звук при срабатывании: {SOUND_FILE}\n"
                        "Ободок поверх всех окон, click-through.\n"
                        "Срабатывание: первый обнаруженный переход; опрос: целевой ~3 мс.\n"
                        "Клавиша ловится глобально (в любом окне).",
              foreground="#777", justify="left").grid(row=10, column=0, columnspan=3, sticky="w")

    apply_settings()
    create_border_window()

    global hotkey_listener
    hotkey_listener = keyboard.Listener(on_press=on_press)
    hotkey_listener.start()

    t = threading.Thread(target=monitor_loop, daemon=True)
    t.start()

    root.after(50, poll_border)


def shutdown():
    global running
    running = False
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