"""Live PC Widgets (System Monitor, Pomodoro, Weather Ticker) and Temporary Alert Manager."""

from __future__ import annotations

import ctypes
import threading
import urllib.parse
import urllib.request
from typing import Any, Callable

from PIL import Image, ImageDraw

from controller import BleController, DisplayFrameSet, draw_crisp_text, load_font, parse_hex_color
from runners import format_mmss


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]


def _ft_to_int(ft: _FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


def read_ram_percent() -> int:
    """Read current system RAM usage percent (0..100) via Win32 GlobalMemoryStatusEx."""
    try:
        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return int(max(0, min(100, stat.dwMemoryLoad)))
    except Exception:
        pass
    return 0


def read_cpu_times() -> tuple[int, int, int]:
    """Return (idle, kernel, user) ticks via Win32 GetSystemTimes."""
    try:
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        if ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return _ft_to_int(idle), _ft_to_int(kernel), _ft_to_int(user)
    except Exception:
        pass
    return (0, 0, 0)


def render_sysmon_frame(cpu_pct: int, ram_pct: int, width: int, height: int) -> DisplayFrameSet:
    """Render a crisp 2-row CPU/RAM bar monitor onto (width x height)."""
    img = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    font = load_font(7, "pixel")
    cpu = max(0, min(100, int(cpu_pct)))
    ram = max(0, min(100, int(ram_pct)))

    # Top row: CPU
    draw_crisp_text(img, (1, 0), f"C{cpu:02d}", font, (56, 189, 248))
    bar_x0 = 22
    bar_w = max(8, width - bar_x0 - 2)
    draw.rectangle([bar_x0, 2, bar_x0 + bar_w, 5], outline=(35, 45, 65))
    fill_c = int(round((cpu / 100.0) * (bar_w - 2)))
    if fill_c > 0:
        col_c = (255, 60, 40) if cpu > 80 else (255, 190, 0) if cpu > 50 else (56, 189, 248)
        draw.rectangle([bar_x0 + 1, 3, bar_x0 + 1 + fill_c, 4], fill=col_c)

    # Bottom row: RAM
    mid = height // 2
    draw_crisp_text(img, (1, mid), f"R{ram:02d}", font, (34, 220, 120))
    draw.rectangle([bar_x0, mid + 2, bar_x0 + bar_w, min(height - 1, mid + 5)], outline=(35, 45, 65))
    fill_r = int(round((ram / 100.0) * (bar_w - 2)))
    if fill_r > 0:
        col_r = (255, 60, 40) if ram > 85 else (255, 190, 0) if ram > 65 else (34, 220, 120)
        draw.rectangle([bar_x0 + 1, mid + 3, bar_x0 + 1 + fill_r, min(height - 2, mid + 4)], fill=col_r)

    return DisplayFrameSet(frames=[img], delay_ms=0, label=f"SysMon CPU {cpu}% RAM {ram}%")


class SystemMonitorRunner:
    """Background 2s PC CPU/RAM monitor widget."""

    def __init__(self, ble: BleController) -> None:
        self._ble = ble
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.running: bool = False
        self.cpu_pct: int = 0
        self.ram_pct: int = read_ram_percent()
        self._prev_times = read_cpu_times()

    def _sample(self) -> tuple[int, int]:
        idle, kernel, user = read_cpu_times()
        p_idle, p_kernel, p_user = self._prev_times
        self._prev_times = (idle, kernel, user)
        d_total = (kernel - p_kernel) + (user - p_user)
        d_idle = idle - p_idle
        cpu = int(round(100.0 * (1.0 - (d_idle / d_total)))) if d_total > 0 else self.cpu_pct
        ram = read_ram_percent()
        with self._lock:
            self.cpu_pct = max(0, min(100, cpu))
            self.ram_pct = ram
            return self.cpu_pct, self.ram_pct

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"running": self.running, "cpu": self.cpu_pct, "ram": self.ram_pct}

    def render_current_frame(self) -> DisplayFrameSet:
        lw, lh = self._ble.logical_size()
        with self._lock:
            return render_sysmon_frame(self.cpu_pct, self.ram_pct, lw, lh)

    def _push(self) -> None:
        if not self._ble.connected:
            return
        try:
            fs = self.render_current_frame()
            self._ble.run(self._ble._send_frame_set(fs), timeout=10.0)
        except Exception:
            pass

    def start(self) -> dict[str, Any]:
        self.stop()
        self._prev_times = read_cpu_times()
        self._sample()
        with self._lock:
            self.running = True
            self._stop_event.clear()
        self._push()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        with self._lock:
            self.running = False
        return self.status()

    def _loop(self) -> None:
        while not self._stop_event.wait(2.0):
            self._sample()
            self._push()


class PomodoroRunner:
    """25m Focus / 5m Break Pomodoro timer with color-coded phases."""

    def __init__(self, ble: BleController) -> None:
        self._ble = ble
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.running: bool = False
        self.work_min: int = 25
        self.break_min: int = 5
        self.phase: str = "focus"  # "focus" | "break"
        self.seconds_left: int = 25 * 60
        self.cycles_done: int = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "phase": self.phase,
                "seconds_left": self.seconds_left,
                "display": format_mmss(self.seconds_left),
                "work_min": self.work_min,
                "break_min": self.break_min,
                "cycles_done": self.cycles_done,
            }

    def render_current_frame(self) -> DisplayFrameSet:
        lw, lh = self._ble.logical_size()
        with self._lock:
            tag = "W" if self.phase == "focus" else "B"
            col = (255, 110, 40) if self.phase == "focus" else (34, 220, 130)
            txt = f"{tag} {format_mmss(self.seconds_left)}"
        fs = self._ble.render_text_frames(txt, col, (0, 0, 0), font_mode=0, speed=40, auto_fit=True)
        fs.label = f"Pomodoro ({self.phase.title()}): {format_mmss(self.seconds_left)}"
        return fs

    def _push(self) -> None:
        if not self._ble.connected:
            return
        try:
            self._ble.run(self._ble._send_frame_set(self.render_current_frame()), timeout=10.0)
        except Exception:
            pass

    def start(self, work_min: int | None = None, break_min: int | None = None) -> dict[str, Any]:
        self.pause()
        with self._lock:
            if work_min is not None:
                self.work_min = max(1, min(90, int(work_min)))
                if not self.running and self.phase == "focus":
                    self.seconds_left = self.work_min * 60
            if break_min is not None:
                self.break_min = max(1, min(30, int(break_min)))
            self.running = True
            self._stop_event.clear()
        self._push()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self.status()

    def pause(self) -> dict[str, Any]:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        with self._lock:
            self.running = False
        return self.status()

    def reset(self, work_min: int | None = None, break_min: int | None = None) -> dict[str, Any]:
        self.pause()
        with self._lock:
            if work_min is not None:
                self.work_min = max(1, min(90, int(work_min)))
            if break_min is not None:
                self.break_min = max(1, min(30, int(break_min)))
            self.phase = "focus"
            self.seconds_left = self.work_min * 60
            self.cycles_done = 0
        self._push()
        return self.status()

    def _loop(self) -> None:
        while not self._stop_event.wait(1.0):
            with self._lock:
                if not self.running:
                    break
                if self.seconds_left > 1:
                    self.seconds_left -= 1
                else:
                    if self.phase == "focus":
                        self.phase = "break"
                        self.seconds_left = self.break_min * 60
                        self.cycles_done += 1
                    else:
                        self.phase = "focus"
                        self.seconds_left = self.work_min * 60
            self._push()


def fetch_weather_text(city: str = "Seattle") -> str:
    """Fetch a compact ASCII weather string from wttr.in."""
    q = urllib.parse.quote((city or "Seattle").strip())
    url = f"https://wttr.in/{q}?format=%l:+%t+%C"
    req = urllib.request.Request(url, headers={"User-Agent": "PixelJoy-Studio/1.0"})
    with urllib.request.urlopen(req, timeout=6.0) as resp:
        raw = resp.read().decode("utf-8", errors="ignore").strip()
    # Keep printable ASCII so 1-bit pixel font renders cleanly
    cleaned = "".join(ch for ch in raw if 32 <= ord(ch) < 127)
    return " ".join(cleaned.split()) or f"{city}: N/A"


class NotificationManager:
    """Flashes a temporary alert on the panel, then invokes resume_callback when finished."""

    def __init__(self, ble: BleController) -> None:
        self._ble = ble
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self.active_message: str | None = None

    def notify(
        self,
        text: str,
        color: str = "#ffcc00",
        duration: float = 8.0,
        scroll: bool = True,
        on_start: Callable[[], None] | None = None,
        on_done: Callable[[], None] | None = None,
    ) -> DisplayFrameSet:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self.active_message = text

        if on_start:
            on_start()

        fg = parse_hex_color(color, (255, 204, 0))
        fs = self._ble.render_text_frames(
            text=text,
            color=fg,
            bg_color=(0, 0, 0),
            font_mode=1 if scroll else 0,
            speed=45,
            auto_fit=True,
        )
        fs.label = f"Alert: {text}"
        if self._ble.connected:
            self._ble.run(self._ble._send_frame_set(fs, colors=32), timeout=20.0)

        def _finish() -> None:
            with self._lock:
                self.active_message = None
                self._timer = None
            if on_done:
                on_done()

        t = threading.Timer(max(1.0, float(duration)), _finish)
        t.daemon = True
        with self._lock:
            self._timer = t
        t.start()
        return fs
