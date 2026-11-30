"""Reusable BLE controller and 64x16 Pillow rendering helpers for PixelJoy panels."""

from __future__ import annotations

import asyncio
import io
import threading
from dataclasses import asdict
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from pixeljoy import protocol as P
from pixeljoy.client import Found, PixelJoy, scan as ble_scan
from pixeljoy.render import render_glyphs


def parse_hex_color(value: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    """Parse '#rrggbb' or 'rrggbb' into an (r, g, b) tuple."""
    s = (value or "").strip().lstrip("#")
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return default


def render_text_png(
    text: str,
    width: int,
    height: int,
    color: tuple[int, int, int] = (0, 255, 136),
    bg_color: tuple[int, int, int] = (0, 0, 0),
    font_size: int = 11,
) -> bytes:
    """Render centered static text onto a (width x height) PNG using Pillow."""
    img = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=max(6, min(height, font_size)))
    except TypeError:
        font = ImageFont.load_default()
    msg = text or " "
    bbox = draw.textbbox((0, 0), msg, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = (width - tw) // 2 - bbox[0]
    y = (height - th) // 2 - bbox[1]
    draw.text((x, y), msg, fill=color, font=font)
    px = img.load()
    return P.simple_png([[px[ix, iy] for ix in range(width)] for iy in range(height)])


class BleController:
    """Manages a persistent PixelJoy BLE session on a dedicated asyncio thread."""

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
        """Execute an async BLE coroutine on the background loop and wait for its result."""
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

    def _require_panel(self) -> PixelJoy:
        if not self.connected or self._pj is None:
            raise RuntimeError("Not connected to a PixelJoy panel. Scan and connect first.")
        return self._pj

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

    async def _connect(self, address: str = "") -> dict[str, Any]:
        await self._disconnect()
        target = address.strip()
        found = self._last_scan.get(target) if target else None

        if found is None or found.model is None:
            all_found = await ble_scan(timeout=6.0, show_all=False)
            for item in all_found:
                self._last_scan[item.device.address] = item
                if not target or item.device.address.lower() == target.lower():
                    found = item
                    break

        if found is None or found.model is None:
            raise RuntimeError(
                f"Device {target or '(auto)'} not found as a PixelJoy panel. Check power and close the phone app."
            )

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
        font_size: int = 11,
        use_png_for_static: bool = False,
    ) -> None:
        pj = self._require_panel()
        if use_png_for_static and font_mode == 0:
            png = render_text_png(
                text=text,
                width=pj.model.width,
                height=pj.model.height,
                color=color,
                bg_color=bg_color or (0, 0, 0),
                font_size=font_size,
            )
            await pj.show_png(png)
            return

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

    # Synchronous convenience wrappers for Flask & MCP tools
    def scan(self, show_all: bool = False) -> list[dict[str, Any]]:
        return self.run(self._scan(show_all=show_all), timeout=15.0)

    def connect(self, address: str = "") -> dict[str, Any]:
        return self.run(self._connect(address), timeout=25.0)

    def disconnect(self) -> None:
        self.run(self._disconnect(), timeout=10.0)

    def power(self, on: bool) -> None:
        self.run(self._power(on))

    def brightness(self, level: int) -> None:
        self.run(self._brightness(level))

    def show_text(
        self,
        text: str,
        color: tuple[int, int, int],
        bg_color: tuple[int, int, int] | None,
        font_mode: int,
        speed: int,
        font_size: int = 11,
        use_png_for_static: bool = False,
    ) -> None:
        self.run(
            self._show_text(
                text=text,
                color=color,
                bg_color=bg_color,
                font_mode=font_mode,
                speed=speed,
                font_size=font_size,
                use_png_for_static=use_png_for_static,
            )
        )

    def show_clock(self, style: int, h24: bool, date: bool, color: tuple[int, int, int]) -> None:
        self.run(self._show_clock(style, h24, date, color))

    def show_pixels(self, grid: list[list[list[int]]]) -> None:
        self.run(self._show_pixels(grid))

    def show_image(self, raw_bytes: bytes, filename: str, fit: str) -> None:
        self.run(self._show_image(raw_bytes, filename, fit), timeout=25.0)
