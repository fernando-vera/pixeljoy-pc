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


class OceanWavesPreset(PresetEffect):
    id = "ocean"
    name = "Ocean Waves"
    description = "Rolling blue & cyan waves with foam crests"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            img = Image.new("RGB", (width, height), (2, 8, 28))
            px = img.load()
            for x in range(width):
                kx = (x / max(1, width)) * 4 * math.pi
                h1 = int(height * (0.48 + 0.22 * math.sin(kx - theta)))
                h2 = int(height * (0.62 + 0.18 * math.sin(kx * 1.5 + theta)))
                for y in range(height):
                    if y >= h2:
                        px[x, y] = (0, 140, 220) if y > h2 else (140, 235, 255)
                    elif y >= h1:
                        px[x, y] = (0, 65, 160) if y > h1 else (56, 189, 248)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class PlasmaPreset(PresetEffect):
    id = "plasma"
    name = "Neon Plasma"
    description = "Swirling cyan, magenta & violet plasma"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            for y in range(height):
                ny = (y / max(1, height)) * 2 * math.pi
                for x in range(width):
                    nx = (x / max(1, width)) * 2 * math.pi
                    v = (math.sin(nx + theta) + math.sin(ny - theta) + math.sin(nx + ny + theta)) / 3.0
                    hue = (0.55 + 0.25 * v) % 1.0
                    r, g, b = colorsys.hsv_to_rgb(hue, 0.95, 0.9)
                    px[x, y] = (int(r * 255), int(g * 255), int(b * 255))
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class ScannerPreset(PresetEffect):
    id = "scanner"
    name = "Knight Scanner"
    description = "Sweeping red laser beam with glowing trail"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            cx = (0.5 - 0.45 * math.cos(theta)) * (width - 1)
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            y0, y1 = max(1, height // 4), min(height - 1, (height * 3) // 4)
            for x in range(width):
                dist = abs(x - cx)
                if dist < 9:
                    intensity = max(0.0, 1.0 - dist / 9.0) ** 1.6
                    r = int(255 * intensity)
                    g = int(45 * intensity * intensity)
                    for y in range(y0, y1):
                        px[x, y] = (r, g, 0)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class ConfettiPreset(PresetEffect):
    id = "confetti"
    name = "Party Confetti"
    description = "Colorful falling celebration confetti"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        rng = random.Random(77)
        num_frames = 32
        palette = [
            (255, 59, 48), (255, 149, 0), (255, 230, 0),
            (34, 197, 94), (56, 189, 248), (168, 85, 247), (255, 77, 166),
        ]
        pieces = [
            (rng.randrange(width), rng.randrange(height), rng.choice((1, 2)), rng.choice(palette), rng.randrange(num_frames))
            for _ in range(max(24, (width * height) // 30))
        ]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            frac = t / num_frames
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            for x0, y0, loops, col, ph in pieces:
                y = int(round(y0 + frac * height * loops)) % height
                x = (x0 + int(round(math.sin(2 * math.pi * ((t + ph) / num_frames))))) % width
                px[x, y] = col
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class PacChompPreset(PresetEffect):
    id = "pacman"
    name = "Pac-Chomp"
    description = "Pac-Man eats dots across the strip, exits, then dots fade back in"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        mid_y = height // 2
        r = max(3, min(5, height // 3))
        ghost_gap = 15
        start_x = -r - 2
        end_x = width + ghost_gap + r + 2
        chase_frames = 36
        blank_frames = 4
        fade_frames = 8
        total_frames = chase_frames + blank_frames + fade_frames
        dot_xs = list(range(4, width - 2, 6))

        frames: list[Image.Image] = []
        for t in range(total_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(img)

            if t < chase_frames:
                frac = t / (chase_frames - 1)
                px_x = int(round(start_x + frac * (end_x - start_x)))
                gx = px_x - ghost_gap

                # Dots disappear once Pac-Man's mouth reaches them
                for dx in dot_xs:
                    if dx > px_x + 1:
                        draw.rectangle([dx, mid_y, dx + 1, mid_y + 1], fill=(255, 210, 150))

                # Pac-Man (only when overlapping screen)
                mouth_open = (t % 4) in (0, 1)
                if -r <= px_x <= width + r:
                    draw.ellipse([px_x - r, mid_y - r, px_x + r, mid_y + r], fill=(255, 225, 0))
                    if mouth_open:
                        draw.polygon(
                            [(px_x, mid_y), (px_x + r + 1, mid_y - r + 1), (px_x + r + 1, mid_y + r - 1)],
                            fill=(0, 0, 0),
                        )

                # Trailing cyan ghost
                if -r <= gx <= width + r:
                    draw.rounded_rectangle([gx - r + 1, mid_y - r, gx + r - 1, mid_y + r], radius=2, fill=(0, 220, 255))
                    draw.point([(gx - 1, mid_y - 1), (gx + 1, mid_y - 1)], fill=(255, 255, 255))
            elif t >= chase_frames + blank_frames:
                # Characters are off-screen; smoothly fade dots back in for a seamless loop
                fade_step = t - (chase_frames + blank_frames) + 1
                alpha = fade_step / fade_frames
                dot_col = (int(255 * alpha), int(210 * alpha), int(150 * alpha))
                for dx in dot_xs:
                    draw.rectangle([dx, mid_y, dx + 1, mid_y + 1], fill=dot_col)

            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class AuroraPreset(PresetEffect):
    id = "aurora"
    name = "Northern Lights"
    description = "Shimmering green, teal & violet aurora curtains"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            img = Image.new("RGB", (width, height), (0, 4, 12))
            px = img.load()
            for x in range(width):
                nx = (x / max(1, width)) * 2 * math.pi
                curtain = 0.5 + 0.5 * math.sin(nx * 2 + theta) * math.cos(nx - theta)
                for y in range(height):
                    vert = 1.0 - abs((y / max(1, height - 1)) - (0.35 + 0.25 * math.sin(nx + theta))) * 1.7
                    glow = max(0.0, curtain * vert)
                    if glow > 0.05:
                        r = int(min(255, 110 * glow * (0.5 + 0.5 * math.sin(nx + theta))))
                        g = int(min(255, 240 * glow))
                        b = int(min(255, 190 * glow))
                        px[x, y] = (r, g, b)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class FireworksPreset(PresetEffect):
    id = "fireworks"
    name = "Fireworks"
    description = "Colorful bursting fireworks with fading sparks"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 32
        bursts = [
            (width // 4, height // 2, 0, (255, 80, 120)),
            (width // 2, max(3, height // 3), 10, (56, 220, 255)),
            ((width * 3) // 4, height // 2, 20, (255, 220, 40)),
        ]
        angles = [i * (2 * math.pi / 10) for i in range(10)]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 6))
            px = img.load()
            for bx, by, start_t, (cr, cg, cb) in bursts:
                age = (t - start_t) % num_frames
                if age < 4:
                    # Rising rocket
                    ry = int(height - 1 - (age / 4.0) * (height - 1 - by))
                    if 0 <= bx < width and 0 <= ry < height:
                        px[bx, ry] = (255, 255, 220)
                elif age < 16:
                    # Expanding & fading burst ring
                    p = (age - 4) / 12.0
                    rad = 1.0 + p * min(height * 0.6, 8.0)
                    fade = max(0.0, 1.0 - p)
                    col = (int(cr * fade), int(cg * fade), int(cb * fade))
                    for ang in angles:
                        sx = int(round(bx + math.cos(ang) * rad * 1.4))
                        sy = int(round(by + math.sin(ang) * rad * 0.75 + p * 1.5))
                        if 0 <= sx < width and 0 <= sy < height:
                            px[sx, sy] = col
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class NeonSnakePreset(PresetEffect):
    id = "snake"
    name = "Neon Snake"
    description = "Glowing arcade snake weaving across the strip"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 32
        tail_len = 14
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            for k in range(tail_len):
                frac = ((t - k * 0.5) / num_frames) % 1.0
                x = int(round(frac * width)) % width
                y = int(round((height - 1) * (0.5 + 0.36 * math.sin(frac * 4 * math.pi))))
                fade = 1.0 - (k / tail_len)
                col = (200, 255, 180) if k == 0 else (0, int(255 * fade), int(120 * fade))
                px[x, y] = col
                if y + 1 < height:
                    px[x, y + 1] = col
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class RetroPongPreset(PresetEffect):
    id = "pong"
    name = "Retro Pong"
    description = "Classic 2-paddle Pong rally"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 32
        pad_h = max(4, height // 3)
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            # Triangle wave 0 -> 1 -> 0 for constant-speed horizontal rally
            tri = 1.0 - abs(((t / num_frames) * 2.0) - 1.0)
            bx = int(round(3 + tri * (width - 7)))
            by = int(round(1 + (0.5 + 0.45 * math.sin(theta * 2)) * (height - 3)))
            ly = max(0, min(height - pad_h, by - pad_h // 2))
            ry = max(0, min(height - pad_h, int(round(height / 2 + (by - height / 2) * (0.4 + 0.6 * tri))) - pad_h // 2))

            img = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(img)
            # Center net
            for y in range(0, height, 3):
                draw.point((width // 2, y), fill=(40, 50, 70))
            # Paddles & ball
            draw.rectangle([1, ly, 2, ly + pad_h - 1], fill=(56, 189, 248))
            draw.rectangle([width - 3, ry, width - 2, ry + pad_h - 1], fill=(255, 77, 166))
            draw.rectangle([bx, by, min(width - 1, bx + 1), min(height - 1, by + 1)], fill=(255, 255, 255))
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class DnaHelixPreset(PresetEffect):
    id = "dna"
    name = "DNA Helix"
    description = "Rotating cyan & magenta double helix"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            img = Image.new("RGB", (width, height), (0, 0, 0))
            px = img.load()
            for x in range(width):
                ang = (x / max(1, width)) * 4 * math.pi - theta
                y1 = int(round((height - 1) * (0.5 + 0.38 * math.sin(ang))))
                y2 = int(round((height - 1) * (0.5 - 0.38 * math.sin(ang))))
                if x % 4 == 0:
                    lo, hi = min(y1, y2), max(y1, y2)
                    for ry in range(lo + 1, hi):
                        px[x, ry] = (70, 90, 120)
                px[x, y1] = (0, 230, 255)
                px[x, y2] = (255, 60, 180)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class LavaLampPreset(PresetEffect):
    id = "lava"
    name = "Lava Lamp"
    description = "Warm glowing blobs floating and merging"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        frames: list[Image.Image] = []
        for t in range(num_frames):
            theta = (t / num_frames) * 2 * math.pi
            blobs = [
                (width * (0.25 + 0.15 * math.sin(theta)), height * (0.5 + 0.3 * math.cos(theta))),
                (width * (0.55 + 0.18 * math.cos(theta)), height * (0.5 - 0.3 * math.sin(theta))),
                (width * (0.80 - 0.14 * math.sin(theta)), height * (0.5 + 0.25 * math.sin(theta))),
            ]
            img = Image.new("RGB", (width, height), (25, 0, 35))
            px = img.load()
            for y in range(height):
                for x in range(width):
                    field = sum(24.0 / (1.0 + ((x - bx) * 0.55) ** 2 + (y - by) ** 2) for bx, by in blobs)
                    if field > 1.8:
                        px[x, y] = (255, 220, 60)
                    elif field > 1.1:
                        px[x, y] = (255, 90, 40)
                    elif field > 0.7:
                        px[x, y] = (180, 20, 110)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class ThunderStormPreset(PresetEffect):
    id = "lightning"
    name = "Thunder Storm"
    description = "Stormy rain with bright lightning flashes"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        rng = random.Random(303)
        num_frames = 24
        drops = [(rng.randrange(width), rng.randrange(height), rng.choice((1, 2))) for _ in range(max(16, width // 2))]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            flash = t in (6, 7, 17)
            bg = (25, 35, 60) if flash else (4, 8, 18)
            img = Image.new("RGB", (width, height), bg)
            draw = ImageDraw.Draw(img)
            px = img.load()
            # Top storm clouds
            cloud_col = (120, 140, 180) if flash else (35, 45, 70)
            draw.rectangle([0, 0, width - 1, 2], fill=cloud_col)
            # Seamless rain
            frac = t / num_frames
            for rx, ry, loops in drops:
                y = int(round(ry + frac * height * loops)) % height
                if y >= 3:
                    px[rx, y] = (80, 150, 230)
            # Lightning bolt on flash frames
            if flash:
                bx = width // 3 if t < 12 else (width * 2) // 3
                pts = [(bx, 2), (bx - 2, height // 3), (bx + 2, (height * 2) // 3), (bx - 1, height - 1)]
                draw.line(pts, fill=(230, 250, 255), width=2)
            frames.append(img)
        delay_ms, _ = speed_to_timing(speed)
        return DisplayFrameSet(frames=frames, delay_ms=delay_ms, speed=speed, label=f"Preset: {self.name}")


class BouncingOrbsPreset(PresetEffect):
    id = "orbs"
    name = "Bouncing Orbs"
    description = "Colorful glowing orbs bouncing with gravity"

    def render(self, width: int, height: int, speed: int = 50) -> DisplayFrameSet:
        num_frames = 24
        orbs = [
            (0.12, 0.0, (255, 60, 60)),
            (0.31, 0.2, (255, 190, 0)),
            (0.50, 0.4, (34, 220, 120)),
            (0.69, 0.6, (56, 189, 248)),
            (0.88, 0.8, (210, 90, 255)),
        ]
        frames: list[Image.Image] = []
        for t in range(num_frames):
            img = Image.new("RGB", (width, height), (0, 0, 0))
            draw = ImageDraw.Draw(img)
            for xf, phase, col in orbs:
                u = ((t / num_frames) + phase) % 1.0
                # Parabolic bounce: 0 at u=0 and u=1, peak 1 at u=0.5
                arc = 4.0 * u * (1.0 - u)
                cx = int(round(xf * (width - 1)))
                cy = int(round((height - 3) - arc * (height - 5)))
                draw.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=col)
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
            OceanWavesPreset(),
            PlasmaPreset(),
            ScannerPreset(),
            ConfettiPreset(),
            PacChompPreset(),
            AuroraPreset(),
            FireworksPreset(),
            NeonSnakePreset(),
            RetroPongPreset(),
            DnaHelixPreset(),
            LavaLampPreset(),
            ThunderStormPreset(),
            BouncingOrbsPreset(),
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
