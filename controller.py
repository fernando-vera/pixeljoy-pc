"""Object-oriented BLE controller and unified frame rendering pipeline for PixelJoy panels."""

from __future__ import annotations

import asyncio
import io
import json
import random
import threading
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont, ImageOps

from pixeljoy import protocol as P
from pixeljoy.client import Found, PixelJoy, scan as ble_scan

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


def load_font(size: int, style: str = "pixel") -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    """Load a scalable font ('pixel', 'bold', or 'smooth') clamped to a safe minimum size."""
    sz = max(4, size)
    if style == "bold":
        for fname in ("arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf"):
            try:
                return ImageFont.truetype(fname, sz)
            except OSError:
                continue
    elif style == "smooth":
        for fname in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(fname, sz)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=sz)
    except TypeError:
        return ImageFont.load_default()


def orient_image(img: Image.Image, orientation: int) -> Image.Image:
    """Rotate a logical-orientation image back to physical panel coordinates."""
    deg = orientation % 360
    if deg == 90:
        return img.rotate(-90, expand=True)
    if deg == 180:
        return img.rotate(180)
    if deg == 270:
        return img.rotate(-270, expand=True)
    return img


def draw_crisp_text(
    img: Image.Image,
    pos: tuple[int, int],
    msg: str,
    font: ImageFont.ImageFont | ImageFont.FreeTypeFont,
    color: tuple[int, int, int],
    smooth: bool = False,
) -> None:
    """Draw 1-bit monochrome hint-aligned text (or smooth anti-aliased text)."""
    d = ImageDraw.Draw(img)
    d.fontmode = "L" if smooth else "1"
    d.text(pos, msg, fill=color, font=font)


def split_two_lines(msg: str) -> tuple[str, str] | None:
    """Split a multi-word string into two balanced lines."""
    words = msg.split()
    if len(words) < 2:
        return None
    best: tuple[str, str] | None = None
    best_diff = 10**9
    for i in range(1, len(words)):
        a = " ".join(words[:i])
        b = " ".join(words[i:])
        diff = abs(len(a) - len(b))
        if diff < best_diff:
            best_diff = diff
            best = (a, b)
    return best


def speed_to_timing(speed: int) -> tuple[int, int]:
    """Map UI speed (0..100) to (frame_delay_ms, pixeljoy_gif_speed)."""
    clamped = max(0, min(100, int(speed)))
    duration_ms = int(160 - (clamped / 100.0) * 130)
    gif_speed = int(200 + (clamped / 100.0) * 750)
    return duration_ms, gif_speed


@dataclass
class DisplayFrameSet:
    """Unified output of every renderer: drives both live preview and BLE upload."""

    frames: list[Image.Image]
    delay_ms: int = 0
    speed: int = 50
    label: str = ""

    @property
    def is_animated(self) -> bool:
        return len(self.frames) > 1

    def to_preview_payload(self) -> dict[str, Any]:
        """Serialize logical frames to JSON-friendly RGB grids for the web simulator."""
        if not self.frames:
            return {"width": 0, "height": 0, "delay_ms": 0, "frames": [], "label": self.label}
        lw, lh = self.frames[0].size
        out_frames = []
        for im in self.frames:
            px = im.load()
            out_frames.append([[list(px[x, y]) for x in range(lw)] for y in range(lh)])
        return {
            "width": lw,
            "height": lh,
            "delay_ms": self.delay_ms,
            "label": self.label,
            "frames": out_frames,
        }

    def _apply_dim(self, img: Image.Image, dim: float) -> Image.Image:
        factor = max(0.05, min(1.0, float(dim)))
        if factor >= 0.999:
            return img
        return img.point(lambda v: int(round(v * factor)))

    def to_png_bytes(self, orientation: int = 0, dim: float = 1.0) -> bytes:
        """Encode the first frame as a panel-oriented PNG."""
        phys = orient_image(self._apply_dim(self.frames[0], dim), orientation)
        px = phys.load()
        pw, ph = phys.size
        return P.simple_png([[px[ix, iy] for ix in range(pw)] for iy in range(ph)])

    def to_gif_bytes(self, orientation: int = 0, colors: int = 32, dim: float = 1.0) -> tuple[bytes, int]:
        """Encode all frames as a panel-oriented looping GIF."""
        _, gif_speed = speed_to_timing(self.speed)
        pal_frames = [
            orient_image(self._apply_dim(f, dim), orientation).convert("P", palette=Image.ADAPTIVE, colors=colors)
            for f in self.frames
        ]
        buf = io.BytesIO()
        pal_frames[0].save(
            buf,
            format="GIF",
            save_all=True,
            append_images=pal_frames[1:],
            duration=max(20, self.delay_ms),
            loop=0,
            disposal=2,
        )
        return buf.getvalue(), gif_speed


@dataclass(frozen=True)
class TextRequest:
    """Parameters for rendering text onto the LED panel."""

    text: str
    width: int
    height: int
    color: tuple[int, int, int] = (0, 255, 136)
    bg_color: tuple[int, int, int] = (0, 0, 0)
    font_size: int = 11
    auto_fit: bool = True
    speed: int = 40
    font_style: str = "pixel"  # "pixel" | "bold" | "smooth"


class TextEffect(ABC):
    """Strategy interface for text rendering modes."""

    label: str = "Text"

    @abstractmethod
    def render(self, req: TextRequest) -> DisplayFrameSet:
        """Render a TextRequest into a DisplayFrameSet."""

    @staticmethod
    def _measure(msg: str, font: ImageFont.ImageFont | ImageFont.FreeTypeFont, smooth: bool = False) -> tuple[int, int, int, int]:
        probe = Image.new("RGB", (1, 1))
        d = ImageDraw.Draw(probe)
        d.fontmode = "L" if smooth else "1"
        return d.textbbox((0, 0), msg, font=font)

    @classmethod
    def _pick_height_font(cls, msg: str, req: TextRequest) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
        smooth = req.font_style == "smooth"
        if not req.auto_fit:
            return load_font(min(req.height, req.font_size), req.font_style)
        for sz in range(req.height, 7, -1):
            cand = load_font(sz, req.font_style)
            b = cls._measure(msg, cand, smooth)
            if (b[3] - b[1]) <= req.height - 2:
                return cand
        return load_font(min(req.height, 11), req.font_style)

    @classmethod
    def _render_static_image(cls, req: TextRequest) -> Image.Image:
        img = Image.new("RGB", (req.width, req.height), req.bg_color)
        msg = req.text or " "
        smooth = req.font_style == "smooth"

        if req.auto_fit:
            chosen_font = None
            for sz in range(req.height, 9, -1):
                cand = load_font(sz, req.font_style)
                b = cls._measure(msg, cand, smooth)
                if (b[2] - b[0]) <= req.width - 2 and (b[3] - b[1]) <= req.height:
                    chosen_font = cand
                    break

            lines = split_two_lines(msg) if chosen_font is None else None
            if lines is not None:
                l1, l2 = lines
                line_max_h = max(6, req.height // 2)
                two_font = load_font(6, req.font_style)
                for sz in range(line_max_h + 1, 5, -1):
                    cand = load_font(sz, req.font_style)
                    b1 = cls._measure(l1, cand, smooth)
                    b2 = cls._measure(l2, cand, smooth)
                    if max(b1[2] - b1[0], b2[2] - b2[0]) <= req.width - 2 and (
                        b1[3] - b1[1] + b2[3] - b2[1]
                    ) <= req.height - 1:
                        two_font = cand
                        break
                b1 = cls._measure(l1, two_font, smooth)
                b2 = cls._measure(l2, two_font, smooth)
                h1, h2 = b1[3] - b1[1], b2[3] - b2[1]
                top_pad = max(0, (req.height - (h1 + h2 + 1)) // 2)
                draw_crisp_text(img, ((req.width - (b1[2] - b1[0])) // 2 - b1[0], top_pad - b1[1]), l1, two_font, req.color, smooth)
                draw_crisp_text(img, ((req.width - (b2[2] - b2[0])) // 2 - b2[0], top_pad + h1 + 1 - b2[1]), l2, two_font, req.color, smooth)
                return img

            if chosen_font is None:
                for sz in range(9, 3, -1):
                    cand = load_font(sz, req.font_style)
                    b = cls._measure(msg, cand, smooth)
                    if (b[2] - b[0]) <= req.width - 2 and (b[3] - b[1]) <= req.height:
                        chosen_font = cand
                        break
            font = chosen_font or load_font(6, req.font_style)
        else:
            font = load_font(min(req.height, req.font_size), req.font_style)

        bbox = cls._measure(msg, font, smooth)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if tw > req.width and req.auto_fit:
            wide = Image.new("RGB", (tw + 2, req.height), req.bg_color)
            wy = (req.height - th) // 2 - bbox[1]
            draw_crisp_text(wide, (1 - bbox[0], wy), msg, font, req.color, smooth)
            return wide.resize((req.width, req.height), Image.Resampling.BILINEAR)

        x = (req.width - tw) // 2 - bbox[0]
        y = (req.height - th) // 2 - bbox[1]
        draw_crisp_text(img, (x, y), msg, font, req.color, smooth)
        return img


class StaticTextEffect(TextEffect):
    """Mode 0: Centered static text (auto-wraps to 2 lines if needed)."""

    label = "Text (Static)"

    def render(self, req: TextRequest) -> DisplayFrameSet:
        return DisplayFrameSet(frames=[self._render_static_image(req)], delay_ms=0, speed=req.speed, label=self.label)


class ScrollTextEffect(TextEffect):
    """Modes 1-4: Smooth looping scroll in left, right, up, or down direction."""

    def __init__(self, direction: str) -> None:
        self.direction = direction
        self.label = f"Text (Scroll {direction.title()})"

    def render(self, req: TextRequest) -> DisplayFrameSet:
        delay_ms, _ = speed_to_timing(req.speed)
        msg = req.text or " "

        if self.direction in ("left", "right"):
            smooth = req.font_style == "smooth"
            font = self._pick_height_font(msg, req)
            bbox = self._measure(msg, font, smooth)
            tw, th = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
            gap = max(16, req.width // 2)
            strip_w = tw + gap
            strip = Image.new("RGB", (strip_w, req.height), req.bg_color)
            draw_crisp_text(strip, (-bbox[0], (req.height - th) // 2 - bbox[1]), msg, font, req.color, smooth)

            step = 2 if strip_w > 24 else 1
            offsets = list(range(0, strip_w, step))
            if self.direction == "right":
                offsets = [(-off) % strip_w for off in offsets]

            repeats = (req.width // strip_w) + 3
            tiled = Image.new("RGB", (strip_w * repeats, req.height), req.bg_color)
            for r in range(repeats):
                tiled.paste(strip, (r * strip_w, 0))
            frames = [tiled.crop((off, 0, off + req.width, req.height)) for off in offsets]
            return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=req.speed, label=self.label)

        # Vertical scroll ("up" or "down") using static/wrapped base image
        base = self._render_static_image(req)
        gap_h = max(4, req.height // 2)
        strip_h = req.height + gap_h
        tiled = Image.new("RGB", (req.width, strip_h * 2), req.bg_color)
        tiled.paste(base, (0, 0))
        tiled.paste(base, (0, strip_h))
        offsets = list(range(0, strip_h))
        if self.direction == "down":
            offsets = [(-off) % strip_h for off in offsets]
        frames = [tiled.crop((0, off, req.width, off + req.height)) for off in offsets]
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=req.speed, label=self.label)


class SnowFlickerTextEffect(TextEffect):
    """Mode 5: Crisp text with twinkling/falling snow pixels."""

    label = "Text (Snow / Flicker)"

    def render(self, req: TextRequest) -> DisplayFrameSet:
        base = self._render_static_image(req)
        delay_ms, _ = speed_to_timing(req.speed)
        rng = random.Random(42)
        num_frames = 12
        flake_count = max(10, (req.width * req.height) // 55)
        flakes = [(rng.randrange(req.width), rng.randrange(req.height)) for _ in range(flake_count)]

        frames: list[Image.Image] = []
        for step in range(num_frames):
            frame = base.copy()
            px = frame.load()
            for idx, (fx, fy) in enumerate(flakes):
                sy = (fy + step + (idx % 3)) % req.height
                sx = (fx + ((step + idx) % 2)) % req.width
                # Twinkle only on background pixels so text stays crisp
                if px[sx, sy] == req.bg_color:
                    bright = 255 if (idx + step) % 3 == 0 else 150
                    px[sx, sy] = (bright, bright, bright)
            frames.append(frame)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=req.speed, label=self.label)


class TextEffectFactory:
    """Registry mapping mode IDs to TextEffect strategies."""

    _REGISTRY: dict[int, TextEffect] = {
        0: StaticTextEffect(),
        1: ScrollTextEffect("left"),
        2: ScrollTextEffect("right"),
        3: ScrollTextEffect("up"),
        4: ScrollTextEffect("down"),
        5: SnowFlickerTextEffect(),
    }

    @classmethod
    def create(cls, mode: int) -> TextEffect:
        return cls._REGISTRY.get(mode, cls._REGISTRY[0])


def render_pan_frames(
    raw_bytes: bytes,
    start_rect: tuple[float, float, float, float],
    end_rect: tuple[float, float, float, float],
    logical_w: int,
    logical_h: int,
    steps: int = 20,
    bounce: bool = True,
    speed: int = 45,
) -> DisplayFrameSet:
    """Render a DisplayFrameSet panning/zooming between start_rect and end_rect."""
    src = ImageOps.exif_transpose(Image.open(io.BytesIO(raw_bytes))).convert("RGB")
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
        frames.append(
            src.transform(
                (logical_w, logical_h),
                Image.Transform.EXTENT,
                (x, y, x + w, y + h),
                resample=Image.Resampling.BICUBIC,
            )
        )
    if bounce and len(frames) > 2:
        frames = frames + frames[-2:0:-1]
    delay_ms, _ = speed_to_timing(speed)
    return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label="Image Pan")


def grids_to_frame_set(
    grids: list[list[list[list[int]]]],
    logical_w: int,
    logical_h: int,
    speed: int = 50,
    bounce: bool = False,
) -> DisplayFrameSet:
    """Convert a list of 2D RGB pixel grids into a DisplayFrameSet (PNG or looping GIF)."""
    if not grids:
        raise ValueError("Animation requires at least 1 frame.")
    frames: list[Image.Image] = []
    for grid in grids:
        img = Image.new("RGB", (logical_w, logical_h), (0, 0, 0))
        px = img.load()
        for y in range(logical_h):
            src_row = grid[y] if y < len(grid) else []
            for x in range(logical_w):
                if x < len(src_row) and len(src_row[x]) >= 3:
                    r, g, b = int(src_row[x][0]), int(src_row[x][1]), int(src_row[x][2])
                    px[x, y] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
        frames.append(img)
    if bounce and len(frames) > 2:
        frames = frames + frames[-2:0:-1]
    delay_ms, _ = speed_to_timing(speed)
    return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label="Draw Animation")


def render_scoreboard_frame(
    left_score: int,
    right_score: int,
    logical_w: int,
    logical_h: int,
    left_color: tuple[int, int, int] = (56, 189, 248),
    right_color: tuple[int, int, int] = (255, 77, 166),
) -> DisplayFrameSet:
    """Render a crisp 2-team scoreboard ('04 - 02') onto (logical_w x logical_h)."""
    img = Image.new("RGB", (logical_w, logical_h), (0, 0, 0))
    font = load_font(min(logical_h - 2, 13), "pixel")
    ls = f"{max(0, min(999, int(left_score))):02d}"
    rs = f"{max(0, min(999, int(right_score))):02d}"
    sep = "-"
    probe = ImageDraw.Draw(img)
    probe.fontmode = "1"
    bl = probe.textbbox((0, 0), ls, font=font)
    bs = probe.textbbox((0, 0), sep, font=font)
    br = probe.textbbox((0, 0), rs, font=font)
    lw_t, lh_t = bl[2] - bl[0], bl[3] - bl[1]
    sw_t, sh_t = bs[2] - bs[0], bs[3] - bs[1]
    rw_t, rh_t = br[2] - br[0], br[3] - br[1]
    gap = 4
    total_w = lw_t + gap + sw_t + gap + rw_t
    start_x = (logical_w - total_w) // 2
    draw_crisp_text(img, (start_x - bl[0], (logical_h - lh_t) // 2 - bl[1]), ls, font, left_color)
    draw_crisp_text(img, (start_x + lw_t + gap - bs[0], (logical_h - sh_t) // 2 - bs[1]), sep, font, (160, 175, 200))
    draw_crisp_text(img, (start_x + lw_t + gap + sw_t + gap - br[0], (logical_h - rh_t) // 2 - br[1]), rs, font, right_color)
    return DisplayFrameSet(frames=[img], delay_ms=0, label=f"Scoreboard {ls} - {rs}")


def render_spectrum_frame(
    bars: list[float],
    logical_w: int,
    logical_h: int,
) -> DisplayFrameSet:
    """Render live normalized audio FFT bars (0.0..1.0) onto (logical_w x logical_h)."""
    img = Image.new("RGB", (logical_w, logical_h), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    count = max(1, len(bars))
    stride = max(2, logical_w // count)
    bar_w = max(1, stride - 1)
    for i, raw in enumerate(bars):
        x0 = i * stride
        if x0 >= logical_w:
            break
        x1 = min(logical_w - 1, x0 + bar_w - 1)
        level = max(0.0, min(1.0, float(raw)))
        bar_h = int(round(level * (logical_h - 1)))
        for y in range(logical_h - bar_h, logical_h):
            frac = (logical_h - 1 - y) / max(1, logical_h - 1)
            col = (255, 60, 40) if frac > 0.72 else (255, 205, 0) if frac > 0.42 else (0, 235, 130)
            draw.line([(x0, y), (x1, y)], fill=col)
        if bar_h > 0:
            peak_y = max(0, logical_h - bar_h - 1)
            draw.line([(x0, peak_y), (x1, peak_y)], fill=(255, 255, 255))
    return DisplayFrameSet(frames=[img], delay_ms=0, label="Live Audio Visualizer")


def auto_animate_grid(
    grid: list[list[list[int]]],
    style: str,
    logical_w: int,
    logical_h: int,
    num_frames: int = 16,
) -> list[list[list[list[int]]]]:
    """Procedurally animate a single 2D RGB drawing into a seamless multi-frame animation.

    Supported styles: 'wave', 'shimmer', 'bounce', 'scroll_left', 'scroll_right', 'pulse', 'snow'.
    """
    import math

    # Normalize base grid to exact logical_h x logical_w
    base = [
        [
            list(grid[y][x][:3]) if (y < len(grid) and x < len(grid[y]) and len(grid[y][x]) >= 3) else [0, 0, 0]
            for x in range(logical_w)
        ]
        for y in range(logical_h)
    ]
    n = max(4, min(32, int(num_frames)))
    key = (style or "wave").strip().lower()
    rng = random.Random(2026)
    flakes = [(rng.randrange(logical_w), rng.randrange(logical_h), rng.choice((1, 2))) for _ in range(max(12, logical_w // 4))]
    sparkle_pts = [(x, y, rng.randrange(n)) for y in range(logical_h) for x in range(logical_w) if sum(base[y][x]) > 40 and rng.random() < 0.22]

    out: list[list[list[list[int]]]] = []
    for t in range(n):
        theta = (t / n) * 2 * math.pi
        frame = [[[0, 0, 0] for _ in range(logical_w)] for _ in range(logical_h)]
        if key == "wave":
            for y in range(logical_h):
                dx = int(round(math.sin(theta + y * 0.65) * 1.4))
                for x in range(logical_w):
                    sx = max(0, min(logical_w - 1, x - dx))
                    frame[y][x] = list(base[y][sx])
        elif key == "shimmer":
            for y in range(logical_h):
                for x in range(logical_w):
                    frame[y][x] = list(base[y][x])
            for sx, sy, ph in sparkle_pts:
                tw = 0.5 + 0.5 * math.sin(theta + (ph / n) * 2 * math.pi)
                if tw > 0.72:
                    r, g, b = base[sy][sx]
                    boost = int(110 * (tw - 0.72) / 0.28)
                    frame[sy][sx] = [min(255, r + boost), min(255, g + boost), min(255, b + boost)]
        elif key == "bounce":
            dy = int(round(math.sin(theta) * 1.6))
            for y in range(logical_h):
                sy = y - dy
                if 0 <= sy < logical_h:
                    for x in range(logical_w):
                        frame[y][x] = list(base[sy][x])
        elif key in ("scroll_left", "scroll_right"):
            shift = int(round((t / n) * logical_w))
            if key == "scroll_right":
                shift = -shift
            for y in range(logical_h):
                for x in range(logical_w):
                    frame[y][x] = list(base[y][(x + shift) % logical_w])
        elif key == "pulse":
            scale = 0.35 + 0.65 * (0.5 + 0.5 * math.sin(theta))
            for y in range(logical_h):
                for x in range(logical_w):
                    r, g, b = base[y][x]
                    frame[y][x] = [int(r * scale), int(g * scale), int(b * scale)]
        elif key == "snow":
            for y in range(logical_h):
                for x in range(logical_w):
                    frame[y][x] = list(base[y][x])
            frac = t / n
            for fx, fy, loops in flakes:
                sy = int(round(fy + frac * logical_h * loops)) % logical_h
                sx = (fx + int(round(math.sin(theta + fy)))) % logical_w
                frame[sy][sx] = [235, 245, 255]
        else:
            frame = [[list(px) for px in row] for row in base]
        out.append(frame)
    return out


class BleController:
    """Manages a persistent PixelJoy BLE session on a dedicated asyncio thread."""

    _STATE_FILE = Path(__file__).resolve().parent / ".pixeljoy_last_device.json"

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._pj: PixelJoy | None = None
        self._device_info: dict[str, Any] | None = None
        self._last_scan: dict[str, Found] = {}
        self.orientation: int = 0
        self.dim: float = 1.0  # Global software dimmer (0.05..1.0)
        self.last_address: str = self._load_last_address()

    def _load_last_address(self) -> str:
        try:
            if self._STATE_FILE.exists():
                return str(json.loads(self._STATE_FILE.read_text(encoding="utf-8")).get("address", ""))
        except Exception:
            pass
        return ""

    def _save_last_address(self, address: str) -> None:
        self.last_address = address
        try:
            self._STATE_FILE.write_text(json.dumps({"address": address}), encoding="utf-8")
        except Exception:
            pass

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro, timeout: float = 25.0) -> Any:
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

    def set_dim(self, percent: int) -> int:
        pct = max(5, min(100, int(percent)))
        self.dim = pct / 100.0
        return pct

    def status(self) -> dict[str, Any]:
        lw, lh = self.logical_size()
        return {
            "connected": self.connected,
            "orientation": self.orientation,
            "dim": int(round(self.dim * 100)),
            "logical_width": lw,
            "logical_height": lh,
            "last_address": self.last_address,
            "device": self._device_info if self.connected else None,
        }

    def render_text_frames(
        self,
        text: str,
        color: tuple[int, int, int],
        bg_color: tuple[int, int, int] | None,
        font_mode: int,
        speed: int,
        font_size: int = 11,
        auto_fit: bool = True,
        font_style: str = "pixel",
    ) -> DisplayFrameSet:
        """Render any text mode through the unified Strategy pipeline."""
        lw, lh = self.logical_size()
        req = TextRequest(
            text=text,
            width=lw,
            height=lh,
            color=color,
            bg_color=bg_color or (0, 0, 0),
            font_size=font_size,
            auto_fit=auto_fit,
            speed=speed,
            font_style=font_style,
        )
        return TextEffectFactory.create(font_mode).render(req)

    def _require_panel(self) -> PixelJoy:
        if not self.connected or self._pj is None:
            raise RuntimeError("Not connected to a PixelJoy panel. Scan and connect first.")
        return self._pj

    async def _send_frame_set(self, frame_set: DisplayFrameSet, colors: int = 32) -> None:
        pj = self._require_panel()
        if frame_set.is_animated:
            gif_bytes, gif_speed = frame_set.to_gif_bytes(self.orientation, colors=colors, dim=self.dim)
            await pj.show_gif(gif_bytes, speed=gif_speed)
        else:
            await pj.show_png(frame_set.to_png_bytes(self.orientation, dim=self.dim))

    async def _scan(self, show_all: bool = False) -> list[dict[str, Any]]:
        found = await ble_scan(timeout=6.0, show_all=show_all)
        self._last_scan = {f.device.address: f for f in found}
        results = [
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
            for f in found
        ]
        results.sort(key=lambda d: (not d["matched"], -(d["rssi"] or -999)))
        return results

    async def _connect(self, address: str = "") -> dict[str, Any]:
        await self._disconnect()
        target = address.strip()
        found = self._last_scan.get(target) if target else None
        if found is None or found.model is None:
            for item in await ble_scan(timeout=6.0, show_all=False):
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
        self._save_last_address(found.device.address)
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

    async def _show_clock(self, style: int, h24: bool, date: bool, color: tuple[int, int, int]) -> None:
        await self._require_panel().show_clock(style=style, h24=h24, date=date, color=color)

    async def _show_pixels(self, grid: list[list[list[int]]]) -> None:
        lw, lh = self.logical_size()
        img = Image.new("RGB", (lw, lh), (0, 0, 0))
        px = img.load()
        for y in range(lh):
            src_row = grid[y] if y < len(grid) else []
            for x in range(lw):
                if x < len(src_row) and len(src_row[x]) >= 3:
                    r, g, b = int(src_row[x][0]), int(src_row[x][1]), int(src_row[x][2])
                    px[x, y] = (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
        await self._send_frame_set(DisplayFrameSet(frames=[img]))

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
        await self._send_frame_set(DisplayFrameSet(frames=[img]))

    # Synchronous convenience wrappers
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

    def ensure_connected(self, address: str = "") -> dict[str, Any] | None:
        """Auto-connect to the given or last-used address if not already connected."""
        if self.connected:
            return self._device_info
        return self.connect(address or self.last_address)

    def show_text(
        self,
        text: str,
        color: tuple[int, int, int],
        bg_color: tuple[int, int, int] | None,
        font_mode: int,
        speed: int,
        font_size: int = 11,
        auto_fit: bool = True,
        font_style: str = "pixel",
    ) -> None:
        frame_set = self.render_text_frames(text, color, bg_color, font_mode, speed, font_size, auto_fit, font_style)
        self.run(self._send_frame_set(frame_set, colors=32), timeout=30.0)

    def show_scoreboard(
        self,
        left_score: int,
        right_score: int,
        left_color: tuple[int, int, int] = (56, 189, 248),
        right_color: tuple[int, int, int] = (255, 77, 166),
    ) -> DisplayFrameSet:
        lw, lh = self.logical_size()
        fs = render_scoreboard_frame(left_score, right_score, lw, lh, left_color, right_color)
        self.run(self._send_frame_set(fs), timeout=15.0)
        return fs

    def show_spectrum(self, bars: list[float]) -> DisplayFrameSet:
        lw, lh = self.logical_size()
        fs = render_spectrum_frame(bars, lw, lh)
        if self.connected:
            self.run(self._send_frame_set(fs), timeout=10.0)
        return fs

    def resume_carousel(self) -> int:
        items = self.run(self._require_panel().resume_carousel(), timeout=15.0)
        return len(items)

    def read_carousel(self) -> list[dict[str, Any]]:
        items = self.run(self._require_panel().read_carousel(), timeout=15.0)
        return [{"name": it.name, "type": it.type, "play_cnt": it.play_cnt} for it in items]

    def read_remote(self) -> dict[str, Any]:
        async def _read() -> dict[str, Any]:
            pj = self._require_panel()
            await pj._write(P.frame(P.Cmd.READ_REMOTE, b"\x01"))
            r = await pj._expect(cmd=P.Cmd.READ_REMOTE, timeout=4.0)
            return {"hex": r.payload.hex(" "), "ascii": r.payload.decode("utf-8", "replace")}
        return self.run(_read(), timeout=10.0)

    def clear_carousel(self) -> None:
        async def _clear() -> None:
            pj = self._require_panel()
            await pj._send_cmd(P.Cmd.CLEAR_CAROUSEL, b"\x01")
        self.run(_clear(), timeout=15.0)

    def add_frame_set_to_carousel(
        self,
        frame_set: DisplayFrameSet,
        play_cnt: int = 3,
        colors: int = 64,
    ) -> list[dict[str, Any]]:
        """Upload a DisplayFrameSet into the panel's onboard flash memory and append it to the carousel."""
        async def _add() -> list[dict[str, Any]]:
            pj = self._require_panel()
            existing = await pj.read_carousel()
            dim = self.dim
            if frame_set.is_animated:
                data, gif_speed = frame_set.to_gif_bytes(self.orientation, colors=colors, dim=dim)
                fname = P.file_name("gif")
                ftype = 3  # 1=txt, 2=img(PNG), 3=dyn(GIF)
                await pj.show_gif(data, speed=gif_speed, name=fname)
            else:
                data = frame_set.to_png_bytes(self.orientation, dim=dim)
                fname = P.file_name("png")
                ftype = 2  # 2=img(PNG)
                await pj.show_png(data, name=fname)
            await asyncio.sleep(0.25)
            fname_b = fname.encode("utf-8")
            await pj._write(P.frame(P.Cmd.ADD_TO_CAROUSEL, bytes([ftype, len(fname_b)]) + fname_b))
            try:
                ack = await pj._expect(cmd=P.Cmd.ADD_TO_CAROUSEL, timeout=4.0)
                add_ok = ack.payload.hex(" ")
            except Exception as exc:
                add_ok = f"err:{exc}"
            print(f"[carousel] ADD_TO_CAROUSEL fname={fname} ftype={ftype} ack={add_ok}", flush=True)
            new_item = P.CarouselItem(name=fname, type=ftype, play_cnt=max(1, min(99, int(play_cnt))))
            updated = list(existing) + [new_item]
            await pj._send_cmd(P.Cmd.PLAY_CAROUSEL, P.play_carousel_payload(updated))
            return [{"name": it.name, "type": it.type, "play_cnt": it.play_cnt} for it in updated]
        return self.run(_add(), timeout=35.0)

    def show_clock(self, style: int, h24: bool, date: bool, color: tuple[int, int, int]) -> None:
        self.run(self._show_clock(style, h24, date, color))

    def show_pixels(self, grid: list[list[list[int]]]) -> None:
        self.run(self._show_pixels(grid))

    def show_animation(
        self,
        grids: list[list[list[list[int]]]],
        speed: int = 50,
        bounce: bool = False,
    ) -> None:
        lw, lh = self.logical_size()
        frame_set = grids_to_frame_set(grids, lw, lh, speed=speed, bounce=bounce)
        self.run(self._send_frame_set(frame_set, colors=64), timeout=35.0)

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
        lw, lh = self.logical_size()
        frame_set = render_pan_frames(raw_bytes, start_rect, end_rect, lw, lh, steps, bounce, speed)
        self.run(self._send_frame_set(frame_set, colors=64), timeout=35.0)
