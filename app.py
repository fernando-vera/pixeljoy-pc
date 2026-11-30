"""Local PC web controller for PixelJoy BLE LED matrix panels (e.g., P0AE_64*16)."""

from __future__ import annotations

import asyncio
import io
import threading
import webbrowser
from dataclasses import asdict
from typing import Any

from flask import Flask, jsonify, render_template, request
from PIL import Image, ImageOps

from pixeljoy import protocol as P
from pixeljoy.client import Found, PixelJoy, scan as ble_scan
from pixeljoy.render import render_glyphs

app = Flask(__name__)


def parse_hex_color(value: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    s = (value or "").strip().lstrip("#")
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return default


class BleController:
    """Runs bleak / PixelJoy on a dedicated background asyncio event loop thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._pj: PixelJoy | None = None
        self._device_info: dict[str, Any] | None = None
        self._last_scan: dict[str, Found] = {}

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro, timeout: float = 20.0) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    @property
    def connected(self) -> bool:
        return self._pj is not None and self._pj._client.is_connected

    def status(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "device": self._device_info if self.connected else None,
        }

    async def _scan(self, show_all: bool = False) -> list[dict[str, Any]]:
        found = await ble_scan(timeout=6.0, show_all=show_all)
        self._last_scan = {f.device.address: f for f in found}
        results = []
        for f in found:
            results.append(
                {
                    "address": f.device.address,
                    "name": f.name or "(unnamed)",
                    "rssi": f.rssi,
                    "matched": f.model is not None,
                    "model": f.model.name if f.model else None,
                    "width": f.model.width if f.model else None,
                    "height": f.model.height if f.model else None,
                    "service_uuids": f.service_uuids,
                }
            )
        results.sort(key=lambda d: (not d["matched"], -(d["rssi"] or -999)))
        return results

    async def _connect(self, address: str) -> dict[str, Any]:
        await self._disconnect()
        found = self._last_scan.get(address)
        if found is None or found.model is None:
            # Re-scan specifically for PixelJoy panels if not in cache
            all_found = await ble_scan(timeout=6.0, show_all=False)
            for item in all_found:
                self._last_scan[item.device.address] = item
                if item.device.address.lower() == address.lower():
                    found = item
                    break
        if found is None or found.model is None:
            raise RuntimeError(f"Device {address} is not a recognized PixelJoy panel. Scan again first.")

        pj = PixelJoy(found.device, found.model)
        await pj.connect()
        fw = await pj.firmware_version()
        self._pj = pj
        self._device_info = {
            "address": found.device.address,
            "name": found.name,
            "model": found.model.name,
            "width": found.model.width,
            "height": found.model.height,
            "firmware": fw,
            "properties": {
                k: (v.hex() if isinstance(v, bytes) else v)
                for k, v in asdict(pj.properties).items()
            }
            if pj.properties
            else {},
        }
        return self._device_info

    async def _disconnect(self) -> None:
        if self._pj is not None:
            try:
                await asyncio.wait_for(self._pj._client.disconnect(), 5.0)
            except Exception:
                pass
            self._pj = None
            self._device_info = None

    def _require_panel(self) -> PixelJoy:
        if not self.connected or self._pj is None:
            raise RuntimeError("Not connected to a PixelJoy panel.")
        return self._pj

    async def _power(self, on: bool) -> None:
        await self._require_panel().power(on)

    async def _brightness(self, level: int) -> None:
        await self._require_panel().brightness(max(1, min(100, level)))

    async def _show_text(
        self,
        text: str,
        color: tuple[int, int, int],
        bg_color: tuple[int, int, int] | None,
        font_mode: int,
        speed: int,
    ) -> None:
        pj = self._require_panel()
        glyphs = render_glyphs(text or " ", height=pj.model.height)
        style = P.TextStyle(
            color=color,
            bg_color=bg_color,
            font_mode=font_mode,
            speed=speed,
        )
        await pj.show_text(glyphs, style)

    async def _show_clock(self, style: int, h24: bool, date: bool, color: tuple[int, int, int]) -> None:
        await self._require_panel().show_clock(style=style, h24=h24, date=date, color=color)

    async def _show_pixels(self, grid: list[list[list[int]]]) -> None:
        pj = self._require_panel()
        w, h = pj.model.width, pj.model.height
        rows: list[list[tuple[int, int, int]]] = []
        for y in range(h):
            src_row = grid[y] if y < len(grid) else []
            row: list[tuple[int, int, int]] = []
            for x in range(w):
                if x < len(src_row) and len(src_row[x]) >= 3:
                    r, g, b = int(src_row[x][0]), int(src_row[x][1]), int(src_row[x][2])
                    row.append((max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))))
                else:
                    row.append((0, 0, 0))
            rows.append(row)
        await pj.show_png(P.simple_png(rows))

    async def _show_image(self, raw_bytes: bytes, filename: str, fit: str) -> None:
        pj = self._require_panel()
        w, h = pj.model.width, pj.model.height
        if filename.lower().endswith(".gif"):
            await pj.show_gif(raw_bytes)
            return
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        if fit == "contain":
            img = ImageOps.pad(img, (w, h), Image.LANCZOS, color=(0, 0, 0))
        elif fit == "cover":
            img = ImageOps.fit(img, (w, h), Image.LANCZOS)
        else:
            img = img.resize((w, h), Image.LANCZOS)
        px = img.load()
        png = P.simple_png([[px[x, y] for x in range(w)] for y in range(h)])
        await pj.show_png(png)


ble = BleController()


def api_error(exc: Exception, code: int = 400):
    return jsonify({"ok": False, "error": str(exc)}), code


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def api_status():
    return jsonify({"ok": True, **ble.status()})


@app.post("/api/scan")
def api_scan():
    body = request.get_json(silent=True) or {}
    show_all = bool(body.get("show_all", False))
    try:
        devices = ble.run(ble._scan(show_all=show_all), timeout=15.0)
        return jsonify({"ok": True, "devices": devices})
    except Exception as exc:
        return api_error(exc, 500)


@app.post("/api/connect")
def api_connect():
    body = request.get_json(silent=True) or {}
    address = (body.get("address") or "").strip()
    if not address:
        return api_error(ValueError("Missing device address"))
    try:
        info = ble.run(ble._connect(address), timeout=25.0)
        return jsonify({"ok": True, "device": info})
    except Exception as exc:
        return api_error(exc, 500)


@app.post("/api/disconnect")
def api_disconnect():
    try:
        ble.run(ble._disconnect(), timeout=10.0)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc, 500)


@app.post("/api/power")
def api_power():
    body = request.get_json(silent=True) or {}
    on = bool(body.get("on", True))
    try:
        ble.run(ble._power(on))
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/brightness")
def api_brightness():
    body = request.get_json(silent=True) or {}
    level = int(body.get("level", 50))
    try:
        ble.run(ble._brightness(level))
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/text")
def api_text():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", ""))
    color = parse_hex_color(body.get("color", "#00ff88"))
    use_bg = bool(body.get("use_bg", False))
    bg_color = parse_hex_color(body.get("bg_color", "#000000"), (0, 0, 0)) if use_bg else None
    font_mode = int(body.get("font_mode", 1))
    speed = int(body.get("speed", 50))
    try:
        ble.run(ble._show_text(text, color, bg_color, font_mode, speed))
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/clock")
def api_clock():
    body = request.get_json(silent=True) or {}
    style = int(body.get("style", 0))
    h24 = bool(body.get("h24", True))
    date = bool(body.get("date", False))
    color = parse_hex_color(body.get("color", "#ffffff"))
    try:
        ble.run(ble._show_clock(style, h24, date, color))
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/pixels")
def api_pixels():
    body = request.get_json(silent=True) or {}
    grid = body.get("grid")
    if not isinstance(grid, list):
        return api_error(ValueError("Missing pixel grid"))
    try:
        ble.run(ble._show_pixels(grid))
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/image")
def api_image():
    if "file" not in request.files:
        return api_error(ValueError("Missing image file"))
    f = request.files["file"]
    fit = request.form.get("fit", "contain")
    try:
        ble.run(ble._show_image(f.read(), f.filename or "img.png", fit), timeout=25.0)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


if __name__ == "__main__":
    url = "http://127.0.0.1:5055"
    print(f"PixelJoy PC Controller running at {url}")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=5055, debug=False, use_reloader=False)
