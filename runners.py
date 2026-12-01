"""Background stateful runners for Countdown Timer / Stopwatch and Scene Playlists."""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from bleak import BleakScanner
from pixeljoy import protocol as P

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


MAPPABLE_REMOTE_KEYS: list[dict[str, str]] = [
    {"id": "button_1", "label": "1"},
    {"id": "button_2", "label": "2"},
    {"id": "button_3", "label": "3"},
    {"id": "sign_left", "label": "↰ Turn Left"},
    {"id": "sign_no_high_beam", "label": "No High Beam"},
    {"id": "sign_right", "label": "↱ Turn Right"},
    {"id": "sign_warning", "label": "⚠ Warning"},
    {"id": "sign_baby", "label": "Baby on Board"},
    {"id": "sign_no_horn", "label": "No Horn"},
]


class RemoteListener:
    """Passive BLE scanner for the 21-key 'LZ' remote that overrides mapped buttons on the panel."""

    def __init__(self, ble: BleController, on_action: Callable[[str, str], None]) -> None:
        self._ble = ble
        self._on_action = on_action
        self._lock = threading.Lock()
        self._scanner: BleakScanner | None = None
        self.running: bool = False
        self.mappings: dict[str, str] = {}
        self.last_press: dict[str, Any] | None = None
        self.last_error: str | None = None
        self._last_seq: dict[str, tuple[int, float]] = {}

    def set_mappings(self, mappings: dict[str, str]) -> dict[str, str]:
        valid = {k["id"] for k in MAPPABLE_REMOTE_KEYS}
        cleaned = {str(k): str(v).strip() for k, v in (mappings or {}).items() if str(k) in valid and str(v).strip()}
        with self._lock:
            self.mappings = cleaned
        return dict(cleaned)

    def handle_advert(self, local_name: str | None, manufacturer_data: dict[int, bytes], address: str) -> bool:
        """Process one BLE advertisement; returns True if a new deduplicated key press was handled."""
        # On Windows WinRT, manufacturer_data (0x02CC) often arrives with local_name=None
        # when the remote sends non-connectable adverts or splits ADV/SCAN_RSP.
        eff_name = local_name
        if not eff_name and P.REMOTE_COMPANY_ID in (manufacturer_data or {}):
            eff_name = P.REMOTE_LOCAL_NAME
        press = P.parse_remote_advert(eff_name, manufacturer_data, address)
        if not press:
            return False
        now = time.monotonic()
        with self._lock:
            prev = self._last_seq.get(press.remote_id)
            if prev and prev[0] == press.seq and (now - prev[1]) < 1.5:
                return False
            self._last_seq[press.remote_id] = (press.seq, now)
            key_name = P.REMOTE_KEYS.get(press.key, f"key_{press.key:02x}")
            target = self.mappings.get(key_name, "")
            print(f"[remote] press key={key_name} (0x{press.key:02x}) seq={press.seq} -> {target or 'default'}", flush=True)
            self.last_press = {
                "key": key_name,
                "target": target or "(default hardware)",
                "remote_id": press.remote_id,
                "time": time.strftime("%I:%M:%S %p"),
            }
            self.last_error = None

        if target:
            def _dispatch() -> None:
                # Let the panel settle after receiving the remote's own broadcast before overriding
                time.sleep(0.28)
                try:
                    self._on_action(key_name, target)
                except Exception as exc:
                    with self._lock:
                        self.last_error = str(exc)

            threading.Thread(target=_dispatch, daemon=True).start()
        return True

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self.running:
                return self.status()

        async def _start_scanner() -> None:
            def _cb(device: Any, adv: Any) -> None:
                self.handle_advert(adv.local_name or device.name, adv.manufacturer_data or {}, device.address)

            scanner = BleakScanner(detection_callback=_cb)
            await scanner.start()
            self._scanner = scanner

        self._ble.run(_start_scanner(), timeout=10.0)
        with self._lock:
            self.running = True
            self.last_error = None
        return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self.running:
                return self.status()

        async def _stop_scanner() -> None:
            if self._scanner is not None:
                try:
                    await self._scanner.stop()
                finally:
                    self._scanner = None

        try:
            self._ble.run(_stop_scanner(), timeout=8.0)
        except Exception:
            pass
        with self._lock:
            self.running = False
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "mappings": dict(self.mappings),
                "last_press": dict(self.last_press) if self.last_press else None,
                "last_error": self.last_error,
                "keys": MAPPABLE_REMOTE_KEYS,
            }
