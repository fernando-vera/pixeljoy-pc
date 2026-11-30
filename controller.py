"""Reusable BLE controller and Pillow rendering helpers for PixelJoy panels."""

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

VALID_ORIENTATIONS = (0, 90, 180, 270)


def parse_hex_color(value: str, default: tuple[int, int, int] = (255, 255, 255)) -> tuple[int, int, int]:
    """Parse '#rrggbb' or 'rrggbb' into an (r, g, b) tuple."""
    s = (value or "").strip().lstrip("#")
    if len(s) != 6:
        return default
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return default


def _load_font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    sz = max(4, size)
    try:
        return ImageFont.load_default(size=sz)
    except TypeError:
        return ImageFont.load_default()


def _orient_image(img: Image.Image, orientation: int) -> Image.Image:
    """Rotate a logical-orientation image back to the physical panel coordinates."""
    deg = orientation % 360
    if deg == 90:
        return img.rotate(-90, expand=True)
    if deg == 180:
        return img.rotate(180)
    if deg == 270:
        return img.rotate(-270, expand=True)
    return img


def _draw_crisp_text(
    img: Image.Image,
    pos: tuple[int, int],
    msg: str,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
    color: tuple[int, int, int],
) -> None:
    d = ImageDraw.Draw(img)
    d.fontmode = "1"
    d.text(pos, msg, fill=color, font=font)


def _split_two_lines(msg: str) -> tuple[str, str] | None:
    words = msg.split()
    if len(words) < 2:
        return None
    best = None
    best_diff = 10**9
    for i in range(1, len(words)):
        a = " ".join(words[:i])
        b = " ".join(words[i:])
        diff = abs(len(a) - len(b))
        if diff < best_diff:
            best_diff = diff
            best = (a, b)
    return best


def render_text_png(
    text: str,
    logical_w: int,
    logical_h: int,
    color: tuple[int, int, int] = (0, 255, 136),
    bg_color: tuple[int, int, int] = (0, 0, 0),
    font_size: int = 11,
    orientation: int = 0,
    auto_fit: bool = False,
) -> bytes:
    """Render centered static text onto a logical frame, then rotate to physical panel."""
    img = render_text_image(
        text=text,
        logical_w=logical_w,
        logical_h=logical_h,
        color=color,
        bg_color=bg_color,
        font_size=font_size,
        auto_fit=auto_fit,
    )
    phys = _orient_image(img, orientation)
    px = phys.load()
    pw, ph = phys.size
    return P.simple_png([[px[ix, iy] for ix in range(pw)] for iy in range(ph)])


def render_text_image(
    text: str,
    logical_w: int,
    logical_h: int,
    color: tuple[int, int, int] = (0, 255, 136),
    bg_color: tuple[int, int, int] = (0, 0, 0),
    font_size: int = 11,
    auto_fit: bool = False,
) -> Image.Image:
    """Render centered static text onto a (logical_w x logical_h) RGB Image."""
    img = Image.new("RGB", (logical_w, logical_h), bg_color)
    draw = ImageDraw.Draw(img)
    msg = text or " "

    if auto_fit:
        # 1. Try single line at readable sizes (logical_h down to 10px)
        chosen_font = None
        for sz in range(logical_h, 9, -1):
            candidate = _load_font(sz)
            b = draw.textbbox((0, 0), msg, font=candidate)
            if (b[2] - b[0]) <= logical_w - 2 and (b[3] - b[1]) <= logical_h:
                chosen_font = candidate
                break

        # 2. If single line won't fit at >= 8px and there are multiple words, wrap to 2 lines
        lines = _split_two_lines(msg) if chosen_font is None else None
        if lines is not None:
            l1, l2 = lines
            line_max_h = max(6, logical_h // 2)
            two_font = _load_font(6)
            for sz in range(line_max_h + 1, 5, -1):
                cand = _load_font(sz)
                b1 = draw.textbbox((0, 0), l1, font=cand)
                b2 = draw.textbbox((0, 0), l2, font=cand)
                if max(b1[2] - b1[0], b2[2] - b2[0]) <= logical_w - 2 and (b1[3] - b1[1] + b2[3] - b2[1]) <= logical_h - 1:
                    two_font = cand
                    break
            b1 = draw.textbbox((0, 0), l1, font=two_font)
            b2 = draw.textbbox((0, 0), l2, font=two_font)
            h1, h2 = b1[3] - b1[1], b2[3] - b2[1]
            top_pad = max(0, (logical_h - (h1 + h2 + 1)) // 2)
            x1 = (logical_w - (b1[2] - b1[0])) // 2 - b1[0]
            y1 = top_pad - b1[1]
            x2 = (logical_w - (b2[2] - b2[0])) // 2 - b2[0]
            y2 = top_pad + h1 + 1 - b2[1]
            _draw_crisp_text(img, (x1, y1), l1, two_font, color)
            _draw_crisp_text(img, (x2, y2), l2, two_font, color)
            return img

        if chosen_font is None:
            for sz in range(9, 3, -1):
                candidate = _load_font(sz)
                b = draw.textbbox((0, 0), msg, font=candidate)
                if (b[2] - b[0]) <= logical_w - 2 and (b[3] - b[1]) <= logical_h:
                    chosen_font = candidate
                    break
        font = chosen_font or _load_font(6)
    else:
        font = _load_font(min(logical_h, font_size))

    bbox = draw.textbbox((0, 0), msg, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    if tw > logical_w and auto_fit:
        wide = Image.new("RGB", (tw + 2, logical_h), bg_color)
        wy = (logical_h - th) // 2 - bbox[1]
        _draw_crisp_text(wide, (1 - bbox[0], wy), msg, font, color)
        img = wide.resize((logical_w, logical_h), Image.Resampling.BILINEAR)
    else:
        x = (logical_w - tw) // 2 - bbox[0]
        y = (logical_h - th) // 2 - bbox[1]
        _draw_crisp_text(img, (x, y), msg, font, color)
    return img


def render_scrolling_text_frames(
    text: str,
    logical_w: int,
    logical_h: int,
    color: tuple[int, int, int] = (0, 255, 136),
    bg_color: tuple[int, int, int] = (0, 0, 0),
    font_size: int = 11,
    direction: str = "left",
    auto_fit: bool = False,
) -> list[Image.Image]:
    """Build logical (logical_w x logical_h) RGB frames for clean looping scroll."""
    msg = text or " "
    probe = Image.new("RGB", (1, 1), bg_color)
    probe_draw = ImageDraw.Draw(probe)
    probe_draw.fontmode = "1"

    if auto_fit:
        font = _load_font(min(logical_h, 11))
        for sz in range(logical_h, 7, -1):
            cand = _load_font(sz)
            b = probe_draw.textbbox((0, 0), msg, font=cand)
            if (b[3] - b[1]) <= logical_h - 2:
                font = cand
                break
    else:
        font = _load_font(min(logical_h, font_size))

    bbox = probe_draw.textbbox((0, 0), msg, font=font)
    tw, th = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])

    gap = max(16, logical_w // 2)
    strip_w = tw + gap
    strip = Image.new("RGB", (strip_w, logical_h), bg_color)
    y = (logical_h - th) // 2 - bbox[1]
    _draw_crisp_text(strip, (-bbox[0], y), msg, font, color)

    step = 2 if strip_w > 24 else 1
    offsets = list(range(0, strip_w, step))
    if direction == "right":
        offsets = [(-off) % strip_w for off in offsets]

    repeats = (logical_w // strip_w) + 3
    tiled = Image.new("RGB", (strip_w * repeats, logical_h), bg_color)
    for r in range(repeats):
        tiled.paste(strip, (r * strip_w, 0))

    return [tiled.crop((off, 0, off + logical_w, logical_h)) for off in offsets]


def render_scrolling_text_gif(
    text: str,
    logical_w: int,
    logical_h: int,
    color: tuple[int, int, int] = (0, 255, 136),
    bg_color: tuple[int, int, int] = (0, 0, 0),
    font_size: int = 11,
    direction: str = "left",
    speed: int = 50,
    orientation: int = 0,
    auto_fit: bool = False,
) -> tuple[bytes, int]:
    """Render clean looping scroll-left or scroll-right text as an animated GIF.

    Returns (gif_bytes, gif_speed_param).
    """
    logical_frames = render_scrolling_text_frames(
        text=text,
        logical_w=logical_w,
        logical_h=logical_h,
        color=color,
        bg_color=bg_color,
        font_size=font_size,
        direction=direction,
        auto_fit=auto_fit,
    )
    frames = [
        _orient_image(crop, orientation).convert("P", palette=Image.ADAPTIVE, colors=32)
        for crop in logical_frames
    ]

    # Map speed 0..100 -> frame delay 140ms..25ms and pixeljoy gif speed 200..950
    clamped = max(0, min(100, speed))
    duration_ms = int(140 - (clamped / 100.0) * 115)
    gif_speed = int(200 + (clamped / 100.0) * 750)

    buf = io.BytesIO()
    frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        disposal=2,
    )
    return buf.getvalue(), gif_speed


def render_pan_gif(
    raw_bytes: bytes,
    start_rect: tuple[float, float, float, float],
    end_rect: tuple[float, float, float, float],
    logical_w: int,
    logical_h: int,
    steps: int = 20,
    bounce: bool = True,
    speed: int = 45,
    orientation: int = 0,
) -> tuple[bytes, int]:
    """Render an animated GIF panning/zooming between start_rect and end_rect."""
    src = Image.open(io.BytesIO(raw_bytes))
    src = ImageOps.exif_transpose(src).convert("RGB")
    n = max(2, min(40, int(steps)))
    sx0, sy0, sw0, sh0 = start_rect
    sx1, sy1, sw1, sh1 = end_rect

    frames: list[Image.Image] = []
    for i in range(n):
        t = i / (n - 1)
        x = sx0 + (sx1 - sx0) * t
        y = sy0 + (sy1 - sy0) * t
        w = max(1.0, sw0 + (sw1 - sw0) * t)
        h = max(1.0, sh0 + (sh1 - sh0) * t)
        cropped = src.transform(
            (logical_w, logical_h),
            Image.Transform.EXTENT,
            (x, y, x + w, y + h),
            resample=Image.Resampling.BICUBIC,
        )
        frames.append(_orient_image(cropped, orientation).convert("P", palette=Image.ADAPTIVE, colors=64))

    if bounce and len(frames) > 2:
        frames = frames + frames[-2:0:-1]

    clamped = max(0, min(100, int(speed)))
    duration_ms = int(160 - (clamped / 100.0) * 130)
    gif_speed = int(200 + (clamped / 100.0) * 750)

    buf = io.BytesIO()
    frames[0].save(
        buf,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        disposal=2,
    )
    return buf.getvalue(), gif_speed


class BleController:
    """Manages a persistent PixelJoy BLE session on a dedicated asyncio thread."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._pj: PixelJoy | None = None
        self._device_info: dict[str, Any] | None = None
        self._last_scan: dict[str, Found] = {}
        self.orientation: int = 0

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro, timeout: float = 25.0) -> Any:
        """Execute an async BLE coroutine on the background loop and wait for its result."""
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    @property
    def connected(self) -> bool:
        return self._pj is not None and self._pj._client.is_connected

    def logical_size(self) -> tuple[int, int]:
        w = self._pj.model.width if self._pj else 64
        h = self._pj.model.height if self._pj else 16
        return (h, w) if self.orientation in (90, 270) else (w, h)

    def set_orientation(self, degrees: int) -> int:
        deg = int(degrees) % 360
        if deg not in VALID_ORIENTATIONS:
            raise ValueError(f"Orientation must be one of {VALID_ORIENTATIONS}")
        self.orientation = deg
        return self.orientation

    def status(self) -> dict[str, Any]:
        lw, lh = self.logical_size()
        return {
            "connected": self.connected,
            "orientation": self.orientation,
            "logical_width": lw,
            "logical_height": lh,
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
        auto_fit: bool = False,
    ) -> None:
        pj = self._require_panel()
        lw, lh = self.logical_size()
        bg = bg_color or (0, 0, 0)
        if font_mode == 0:
            png = render_text_png(
                text=text,
                logical_w=lw,
                logical_h=lh,
                color=color,
                bg_color=bg,
                font_size=font_size,
                orientation=self.orientation,
                auto_fit=auto_fit,
            )
            await pj.show_png(png)
            return

        if font_mode in (1, 2):
            direction = "right" if font_mode == 2 else "left"
            gif_bytes, gif_speed = render_scrolling_text_gif(
                text=text,
                logical_w=lw,
                logical_h=lh,
                color=color,
                bg_color=bg,
                font_size=font_size,
                direction=direction,
                speed=speed,
                orientation=self.orientation,
                auto_fit=auto_fit,
            )
            await pj.show_gif(gif_bytes, speed=gif_speed)
            return

        # Firmware text effects (e.g., 3=Scroll Up, 4=Scroll Down, 5=Snow / Flicker)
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
        lw, lh = self.logical_size()
        img = Image.new("RGB", (lw, lh), (0, 0, 0))
        px = img.load()
        for y in range(lh):
            src_row = grid[y] if y < len(grid) else []
            for x in range(lw):
                if x < len(src_row) and len(src_row[x]) >= 3:
                    r, g, b = int(src_row[x][0]), int(src_row[x][1]), int(src_row[x][2])
                    px[x, y] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
        phys = _orient_image(img, self.orientation)
        ppx = phys.load()
        pw, ph = phys.size
        await pj.show_png(P.simple_png([[ppx[ix, iy] for ix in range(pw)] for iy in range(ph)]))

    async def _show_image(self, raw_bytes: bytes, filename: str, fit: str) -> None:
        pj = self._require_panel()
        if filename.lower().endswith(".gif"):
            await pj.show_gif(raw_bytes)
            return
        lw, lh = self.logical_size()
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
        if fit == "contain":
            img = ImageOps.pad(img, (lw, lh), Image.LANCZOS, color=(0, 0, 0))
        elif fit == "cover":
            img = ImageOps.fit(img, (lw, lh), Image.LANCZOS)
        else:
            img = img.resize((lw, lh), Image.LANCZOS)
        phys = _orient_image(img, self.orientation)
        px = phys.load()
        pw, ph = phys.size
        png = P.simple_png([[px[ix, iy] for ix in range(pw)] for iy in range(ph)])
        await pj.show_png(png)

    async def _show_pan_gif(
        self,
        raw_bytes: bytes,
        start_rect: tuple[float, float, float, float],
        end_rect: tuple[float, float, float, float],
        steps: int,
        bounce: bool,
        speed: int,
    ) -> None:
        pj = self._require_panel()
        lw, lh = self.logical_size()
        gif_bytes, gif_speed = render_pan_gif(
            raw_bytes=raw_bytes,
            start_rect=start_rect,
            end_rect=end_rect,
            logical_w=lw,
            logical_h=lh,
            steps=steps,
            bounce=bounce,
            speed=speed,
            orientation=self.orientation,
        )
        await pj.show_gif(gif_bytes, speed=gif_speed)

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
        auto_fit: bool = False,
    ) -> None:
        self.run(
            self._show_text(
                text=text,
                color=color,
                bg_color=bg_color,
                font_mode=font_mode,
                speed=speed,
                font_size=font_size,
                auto_fit=auto_fit,
            ),
            timeout=30.0,
        )

    def show_clock(self, style: int, h24: bool, date: bool, color: tuple[int, int, int]) -> None:
        self.run(self._show_clock(style, h24, date, color))

    def show_pixels(self, grid: list[list[list[int]]]) -> None:
        self.run(self._show_pixels(grid))

    def show_image(self, raw_bytes: bytes, filename: str, fit: str) -> None:
        self.run(self._show_image(raw_bytes, filename, fit), timeout=25.0)

    def show_pan_gif(
        self,
        raw_bytes: bytes,
        start_rect: tuple[float, float, float, float],
        end_rect: tuple[float, float, float, float],
        steps: int = 20,
        bounce: bool = True,
        speed: int = 45,
    ) -> None:
        self.run(self._show_pan_gif(raw_bytes, start_rect, end_rect, steps, bounce, speed), timeout=35.0)
