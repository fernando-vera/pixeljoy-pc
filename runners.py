"""Background stateful runners for Countdown Timer / Stopwatch and Scene Playlists."""

from __future__ import annotations

import threading
import time
from typing import Any

from controller import BleController, DisplayFrameSet, TextEffectFactory, TextRequest, parse_hex_color
from presets import PresetEffectFactory


def format_mmss(total_seconds: int) -> str:
    sec = max(0, int(total_seconds))
    mins, rem = divmod(sec, 60)
    return f"{mins:02d}:{rem:02d}"


class TimerRunner:
    """Runs a 1-second Countdown Timer or Stopwatch, updating both simulator and BLE panel."""

    def __init__(self, ble: BleController) -> None:
        self._ble = ble
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self.mode: str = "countdown"  # "countdown" | "stopwatch"
        self.running: bool = False
        self.seconds: int = 60
        self.initial_seconds: int = 60
        self.color: tuple[int, int, int] = (56, 189, 248)
        self.finished: bool = False

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self.mode,
                "running": self.running,
                "seconds": self.seconds,
                "display": "DONE!" if self.finished else format_mmss(self.seconds),
                "finished": self.finished,
            }

    def render_current_frame(self) -> DisplayFrameSet:
        with self._lock:
            text = "DONE!" if self.finished else format_mmss(self.seconds)
            color = (255, 60, 60) if self.finished else self.color
        lw, lh = self._ble.logical_size()
        req = TextRequest(text=text, width=lw, height=lh, color=color, bg_color=(0, 0, 0), auto_fit=True)
        fs = TextEffectFactory.create(0).render(req)
        fs.label = f"{self.mode.title()}: {text}"
        return fs

    def _push_if_connected(self) -> None:
        if not self._ble.connected:
            return
        try:
            fs = self.render_current_frame()
            self._ble.run(self._ble._send_frame_set(fs), timeout=10.0)
        except Exception:
            pass

    def start(self, mode: str = "countdown", seconds: int | None = None, color: str = "#38bdf8") -> dict[str, Any]:
        self.pause()
        with self._lock:
            self.mode = "stopwatch" if mode == "stopwatch" else "countdown"
            if seconds is not None:
                self.seconds = max(0, int(seconds))
                self.initial_seconds = self.seconds
            self.color = parse_hex_color(color, (56, 189, 248))
            self.finished = False
            self.running = True
            self._stop_event.clear()

        self._push_if_connected()
        self._thread = threading.Thread(target=self._tick_loop, daemon=True)
        self._thread.start()
        return self.status()

    def pause(self) -> dict[str, Any]:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        with self._lock:
            self.running = False
        return self.status()

    def reset(self, seconds: int | None = None) -> dict[str, Any]:
        self.pause()
        with self._lock:
            if seconds is not None:
                self.initial_seconds = max(0, int(seconds))
            self.seconds = 0 if self.mode == "stopwatch" else self.initial_seconds
            self.finished = False
        self._push_if_connected()
        return self.status()

    def _tick_loop(self) -> None:
        while not self._stop_event.wait(1.0):
            with self._lock:
                if not self.running:
                    break
                if self.mode == "stopwatch":
                    self.seconds += 1
                else:
                    if self.seconds > 0:
                        self.seconds -= 1
                    if self.seconds == 0:
                        self.finished = True
                        self.running = False
            self._push_if_connected()
            with self._lock:
                if not self.running:
                    break


class ScenePlayer:
    """Sequences mixed SceneItems (text, pixels, animation, preset, clock) on a loop."""

    def __init__(self, ble: BleController) -> None:
        self._ble = ble
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self.playing: bool = False
        self.loop: bool = True
        self.items: list[dict[str, Any]] = []
        self.current_index: int = -1
        self.last_error: str | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            cur = self.items[self.current_index] if 0 <= self.current_index < len(self.items) else None
            return {
                "playing": self.playing,
                "loop": self.loop,
                "count": len(self.items),
                "current_index": self.current_index,
                "current_label": cur.get("label") if cur else None,
                "last_error": self.last_error,
            }

    def play(self, items: list[dict[str, Any]], loop: bool = True) -> dict[str, Any]:
        if not items:
            raise ValueError("Scene has no items to play.")
        self.stop()
        with self._lock:
            self.items = list(items)
            self.loop = bool(loop)
            self.playing = True
            self.current_index = 0
            self.last_error = None
            self._stop_event.clear()

        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        return self.status()

    def stop(self) -> dict[str, Any]:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        with self._lock:
            self.playing = False
            self.current_index = -1
        return self.status()

    def _execute_item(self, item: dict[str, Any]) -> None:
        if not self._ble.connected:
            return
        kind = item.get("type", "")
        p = item.get("params") or {}
        if kind == "text":
            color = parse_hex_color(p.get("color", "#00ff88"))
            bg = parse_hex_color(p.get("bg_color", "#000000"), (0, 0, 0)) if p.get("use_bg") else None
            self._ble.show_text(
                text=str(p.get("text", "")),
                color=color,
                bg_color=bg,
                font_mode=int(p.get("font_mode", 0)),
                speed=int(p.get("speed", 40)),
                font_size=int(p.get("font_size", 11)),
                auto_fit=bool(p.get("auto_fit", True)),
            )
        elif kind == "pixels":
            self._ble.show_pixels(p.get("grid") or [])
        elif kind == "animation":
            self._ble.show_animation(
                grids=p.get("frames") or [],
                speed=int(p.get("speed", 50)),
                bounce=bool(p.get("bounce", False)),
            )
        elif kind == "preset":
            lw, lh = self._ble.logical_size()
            fs = PresetEffectFactory.get(str(p.get("preset_id", "matrix"))).render(
                lw, lh, speed=int(p.get("speed", 50))
            )
            self._ble.run(self._ble._send_frame_set(fs, colors=64), timeout=30.0)
        elif kind == "clock":
            self._ble.show_clock(
                style=int(p.get("style", 0)),
                h24=bool(p.get("h24", True)),
                date=bool(p.get("date", False)),
                color=parse_hex_color(p.get("color", "#38bdf8")),
            )

    def _run_loop(self) -> None:
        idx = 0
        while not self._stop_event.is_set():
            with self._lock:
                if idx >= len(self.items):
                    if not self.loop:
                        self.playing = False
                        self.current_index = -1
                        break
                    idx = 0
                item = self.items[idx]
                self.current_index = idx
            duration = max(1.0, float(item.get("duration", 5)))
            try:
                self._execute_item(item)
            except Exception as exc:
                with self._lock:
                    self.last_error = str(exc)
            if self._stop_event.wait(duration):
                break
            idx += 1
        with self._lock:
            self.playing = False
            self.current_index = -1
