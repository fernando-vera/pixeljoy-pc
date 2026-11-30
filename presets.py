"""OOP Preset Animation Strategies returning unified DisplayFrameSet objects."""

from __future__ import annotations

import colorsys
import math
import random
from abc import ABC, abstractmethod

from PIL import Image, ImageDraw

from controller import DisplayFrameSet, speed_to_timing


class PresetEffect(ABC):
    """Strategy interface for built-in procedural LED animations.

    Rule: Any preset that can loop continuously (seamless_loop=True) must wrap
    mathematically from frame N-1 back to frame 0 with no visible jump.
    Presets with a real beginning and end should set seamless_loop=False.
    """

    id: str = ""
    name: str = ""
    description: str = ""
    seamless_loop: bool = True

    @abstractmethod
    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        """Generate a looping DisplayFrameSet for (width x height)."""


class MatrixRainPreset(PresetEffect):
    id = "matrix"
    name = "Matrix Rain"
    description = "Seamless looping green digital rain trails"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        rng = random.Random(7)
        num_frames = 32
        drops = [
            (rng.randrange(num_frames), rng.randint(4, 7), rng.choice((1, 1, 2)))
            for _ in range(width)
        ]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            for x in range(width):
                if x % 2 == 1 and width >= 32:
                    continue
                phase, tail, loops = drops[x]
                span = height + tail
                head_y = int(round(((phase + t * loops) / num_frames) * span)) % span
                for k in range(tail):
                    y = head_y - k
                    if 0 <= y < height:
                        if k == 0:
                            px[x, y] = (180, 255, 180)
                        else:
                            g = max(25, int(230 * (1 - k / tail)))
                            px[x, y] = (0, g, 0)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class RainbowWavePreset(PresetEffect):
    id = "rainbow"
    name = "Rainbow Wave"
    description = "Smooth flowing HSV spectrum"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 16
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            shift = t / num_frames
            for y in range(height):
                for x in range(width):
                    hue = ((x / max(1, width)) + (y / max(1, height * 2)) - shift) % 1.0
                    r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 0.9)
                    px[x, y] = (int(r * 255), int(g * 255), int(b * 255))
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class FirePreset(PresetEffect):
    id = "fire"
    name = "Fire & Embers"
    description = "Seamless flickering warm flames rising upward"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        rng = random.Random(19)
        num_frames = 24
        col_phase = [rng.uniform(0, 2 * math.pi) for _ in range(width)]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            for x in range(width):
                wave = 0.5 + 0.35 * math.sin(x * 0.4 + theta) + 0.15 * math.sin(col_phase[x] + 2 * theta)
                flame_h = max(2, int(height * (0.35 + 0.6 * wave)))
                for y in range(height):
                    dist_from_bottom = height - 1 - y
                    if dist_from_bottom < flame_h:
                        ratio = dist_from_bottom / max(1, flame_h)
                        r = 255
                        g = int(max(0, 220 * (1 - ratio * 0.9)))
                        b = int(max(0, 80 * (1 - ratio * 1.6)))
                        px[x, y] = (r, g, b)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class StarfieldPreset(PresetEffect):
    id = "starfield"
    name = "Starfield"
    description = "Seamless looping parallax stars drifting across space"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        rng = random.Random(101)
        num_frames = 32
        # (start_x, y, loops_per_cycle, phase, twinkle_cycles) — integer loops guarantee a seamless loop
        stars = [
            (
                rng.randrange(width),
                rng.randrange(height),
                rng.choice((1, 1, 2, 3)),
                rng.randrange(num_frames),
                rng.choice((1, 2)),
            )
            for _ in range(max(20, (width * height) // 32))
        ]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            frac = t / num_frames
            img = Image.new("RGB", (width, height), (0, 0, 8))
            px = img.load()
            for sx, sy, loops, phase, tw_cycles in stars:
                x = int(round(sx - frac * width * loops)) % width
                twinkle = 0.45 + 0.55 * abs(math.sin(math.pi * ((t + phase) / num_frames) * tw_cycles))
                depth_scale = 0.55 if loops == 1 else 0.8 if loops == 2 else 1.0
                val = int(255 * twinkle * depth_scale)
                px[x, sy] = (val, val, min(255, val + 30))
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class EqualizerPreset(PresetEffect):
    id = "equalizer"
    name = "Equalizer Bars"
    description = "Rhythmic spectrum bars with peak caps"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 16
        bar_w = 3 if width >= 32 else 2
        gap = 1
        stride = bar_w + gap
        num_bars = max(4, width // stride)
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(img)
            for b in range(num_bars):
                phase = (t / num_frames) * 2 * math.pi + b * 0.7
                level = 0.2 + 0.75 * abs(math.sin(phase) * math.cos(phase * 0.5 + b))
                bar_h = max(1, int(level * (height - 1)))
                x0 = b * stride
                x1 = min(width - 1, x0 + bar_w - 1)
                for y in range(height - bar_h, height):
                    frac = (height - 1 - y) / max(1, height - 1)
                    color = (255, 60, 40) if frac > 0.72 else (255, 200, 0) if frac > 0.42 else (0, 230, 120)
                    draw.line([(x0, y), (x1, y)], fill=color)
                peak_y = max(0, height - bar_h - 1)
                draw.line([(x0, peak_y), (x1, peak_y)], fill=(255, 255, 255))
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class HeartbeatPreset(PresetEffect):
    id = "heartbeat"
    name = "Heartbeat"
    description = "Seamless pulsing heart with ECG waveform"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        heart_small = ["01010", "11111", "11111", "01110", "00100"]
        heart_big = ["01100110", "11111111", "11111111", "11111111", "01111110", "00111100", "00011000"]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            mid_y = height // 2
            # ECG line (24 * 3 = 72, exact multiple of 24 -> seamless loop)
            for x in range(width):
                pos = (x - t * 3) % 24
                dy = -4 if pos == 6 else 3 if pos == 8 else -2 if pos == 10 else 0
                y = max(0, min(height - 1, mid_y + dy))
                px[x, y] = (0, 200, 120)
            # Pulsing heart on left/center (double-beat twice per 24-frame cycle)
            beat = (t % 12) in (2, 3, 5)
            pat = heart_big if beat else heart_small
            ox = max(1, width // 6 - len(pat[0]) // 2)
            oy = max(0, (height - len(pat)) // 2)
            col = (255, 30, 80) if beat else (190, 20, 60)
            for ry, row in enumerate(pat):
                for rx, ch in enumerate(row):
                    if ch == "1" and 0 <= ox + rx < width and 0 <= oy + ry < height:
                        px[ox + rx, oy + ry] = col
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class BlinkingEyesPreset(PresetEffect):
    id = "eyes"
    name = "Blinking Eyes"
    description = "Animated LED eyes looking around & blinking"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        # Sequence of (pupil_dx, blink_closed)
        script = [
            (0, False), (0, False), (-2, False), (-2, False), (0, False),
            (0, True), (0, False), (2, False), (2, False), (0, False),
            (0, False), (0, True),
        ]
        frames: list[Image.Image] = []
        ew = max(4, min(12, width // 4))
        eh = max(6, min(12, height - 4))
        y0 = (height - eh) // 2
        centers = [width // 3, (width * 2) // 3] if width >= height else [width // 2]

        for dx, closed in script:
            img = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(img)
            for cx in centers:
                x0, x1 = cx - ew // 2, cx + ew // 2
                if closed:
                    draw.line([(x0, height // 2), (x1, height // 2)], fill=(56, 189, 248), width=2)
                else:
                    draw.rounded_rectangle([x0, y0, x1, y0 + eh], radius=2, fill=(56, 189, 248))
                    px0 = max(x0 + 1, min(x1 - 3, cx - 1 + dx))
                    py0 = y0 + eh // 2 - 1
                    draw.rectangle([px0, py0, px0 + 2, py0 + 2], fill=(5, 10, 20))
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class PresetEffectFactory:
    """Registry of all built-in procedural animation presets."""

    _PRESETS: dict[str, PresetEffect] = {
        p.id: p
        for p in (
            MatrixRainPreset(),
            RainbowWavePreset(),
            FirePreset(),
            StarfieldPreset(),
            EqualizerPreset(),
            HeartbeatPreset(),
            BlinkingEyesPreset(),
        )
    }

    @classmethod
    def list_presets(cls) -> list[dict[str, str]]:
        return [{"id": p.id, "name": p.name, "description": p.description} for p in cls._PRESETS.values()]

    @classmethod
    def get(cls, preset_id: str) -> PresetEffect:
        key = (preset_id or "").strip().lower()
        if key not in cls._PRESETS:
            raise ValueError(f"Unknown preset '{preset_id}'. Available: {', '.join(cls._PRESETS)}")
        return cls._PRESETS[key]
