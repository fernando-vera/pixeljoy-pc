"""AI pixel-art generator and drawing animator (Google Antigravity CLI default -> Claude CLI fallback)."""

from __future__ import annotations

import colorsys
import json
import math
import os
import random
import re
import shutil
import subprocess
import time
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from controller import auto_animate_grid

SAFE_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "enumerate": enumerate,
    "float": float,
    "int": int,
    "isinstance": isinstance,
    "len": len,
    "list": list,
    "max": max,
    "min": min,
    "pow": pow,
    "range": range,
    "reversed": reversed,
    "round": round,
    "set": set,
    "sorted": sorted,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
}


def grid_to_image(grid: list[list[list[int]]] | None, width: int, height: int) -> Image.Image:
    """Convert a 2D [y][x] = [r,g,b] grid into an RGB PIL Image."""
    img = Image.new("RGB", (width, height), (0, 0, 0))
    if not grid:
        return img
    px = img.load()
    for y in range(min(height, len(grid))):
        row = grid[y]
        for x in range(min(width, len(row))):
            c = row[x]
            if len(c) >= 3:
                px[x, y] = (
                    max(0, min(255, int(c[0]))),
                    max(0, min(255, int(c[1]))),
                    max(0, min(255, int(c[2]))),
                )
    return img


def image_to_grid(img: Image.Image, width: int, height: int) -> list[list[list[int]]]:
    rgb = img.convert("RGB")
    if rgb.size != (width, height):
        rgb = rgb.resize((width, height), Image.Resampling.NEAREST)
    px = rgb.load()
    return [[list(px[x, y]) for x in range(width)] for y in range(height)]


def summarize_drawing(img: Image.Image) -> str:
    """Summarize non-black color regions (bounding boxes & pixel counts) for compact LLM prompts."""
    w, h = img.size
    px = img.load()
    # Quantize slightly to group near-identical shades
    stats: dict[tuple[int, int, int], list[int]] = {}
    counts: dict[tuple[int, int, int], int] = defaultdict(int)
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if r + g + b < 20:
                continue
            key = ((r // 16) * 16, (g // 16) * 16, (b // 16) * 16)
            counts[key] += 1
            if key not in stats:
                stats[key] = [x, y, x, y]
            else:
                b0 = stats[key]
                b0[0] = min(b0[0], x)
                b0[1] = min(b0[1], y)
                b0[2] = max(b0[2], x)
                b0[3] = max(b0[3], y)

    if not counts:
        return "(blank canvas)"
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:8]
    lines = []
    for col, cnt in top:
        x0, y0, x1, y1 = stats[col]
        lines.append(f"- rgb{col}: x={x0}..{x1}, y={y0}..{y1} ({cnt} px)")
    return "\n".join(lines)


def extract_python_code(raw: str) -> str:
    """Extract Python source code from a markdown-fenced or plain LLM response."""
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", raw, re.DOTALL | re.IGNORECASE)
    return (m.group(1) if m else raw).strip()


def build_prompt(
    user_prompt: str,
    mode: str,
    width: int,
    height: int,
    num_frames: int,
    summary: str,
    previous_code: str = "",
    previous_prompts: list[str] | None = None,
    sequence_len: int = 1,
) -> str:
    black_rule = (
        "CRITICAL PIXEL RULE: Do NOT blindly treat all black (0,0,0) pixels in `base_img` as transparent background! "
        "Enclosed black pixels inside a character/object (like eye rings, pupils, outlines) are part of the artwork and "
        "MUST be preserved when copying/moving the sprite — only exterior background pixels flood-filled from the canvas "
        "border should be replaced with background effects (water, sky, etc.).\n"
        "SOLID RENDER RULE: Always draw solid shapes (`ImageDraw.ellipse`/`polygon`/`rectangle`) or iterate over "
        "destination `(x, y)` pixels — NEVER forward-map scaled source pixels (`int(x * scale)`), which leaves striped gaps.\n"
    )
    seq_note = (
        f"MULTI-FRAME SEQUENCE: The user already has a {sequence_len}-frame animation! "
        f"For each frame index t, `base_img` is ALREADY frame t of their existing animation. "
        f"Preserve the existing animation in `base_img` and layer/apply the user's requested edit or effect onto each frame.\n"
        if sequence_len > 1
        else ""
    )
    if mode == "refine" and previous_code.strip():
        hist = ""
        if previous_prompts:
            hist = "Prior requests:\n" + "\n".join(f"- {p}" for p in previous_prompts[-5:]) + "\n"
        base_note = (
            f"Original drawing color regions in `base_img`:\n{summary}\n"
            if summary and summary != "(blank canvas)"
            else ""
        )
        task = (
            f"Refine the existing {width}x{height} pixel-art animation code below based on the user's follow-up edit.\n"
            f"{seq_note}{base_note}{hist}{black_rule}"
            f"Previous working Python code:\n```python\n{previous_code.strip()}\n```\n"
            "Keep everything that already works well and apply ONLY the user's requested changes/fixes.\n"
        )
    elif mode == "animate":
        task = (
            f"Animate the existing {width}x{height} pixel drawing in `base_img` according to the user's request.\n"
            f"{seq_note}"
            f"Existing drawing color regions:\n{summary}\n"
            f"Preserve the original drawing's recognizable shapes and colors while animating it smoothly.\n"
            f"{black_rule}"
        )
    else:
        task = f"Generate a brand-new {width}x{height} pixel-art animation from scratch matching the user's request.\n"

    return (
        "You are a pixel-art animation programmer for a 64x16 RGB LED matrix.\n"
        f"{task}"
        f"User request: {user_prompt}\n\n"
        "Output ONLY valid Python code (no explanation) defining ONE function:\n"
        "def render_frame(base_img, t, num_frames, w, h):\n"
        "    # base_img: PIL.Image (RGB, size w x h) of the original drawing\n"
        "    # t: frame index 0 .. num_frames-1 (make it a seamless loop using 2*math.pi*t/num_frames)\n"
        "    # Available globals: Image, ImageDraw, math, random, colorsys\n"
        "    # Do NOT import anything or access files/network.\n"
        "    # Return a PIL.Image (RGB, size w x h).\n"
    )


_HARMLESS_IMPORT_RE = re.compile(
    r"^\s*(?:import\s+(?:math|random|colorsys)(?:\s*,\s*(?:math|random|colorsys))*"
    r"|from\s+(?:math|random|colorsys|PIL)\s+import\s+[A-Za-z0-9_,\s*]+)\s*$"
)


def _strip_harmless_imports(code: str) -> str:
    """Strip safe stdlib/PIL imports that LLMs occasionally emit even when told globals are preloaded."""
    return "\n".join(line for line in code.splitlines() if not _HARMLESS_IMPORT_RE.match(line))


def _color_dist(a: list[int], b: list[int]) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def _count_comb_gaps(frame: list[list[list[int]]]) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Find 1px vertical/horizontal comb-stripe gaps where neighbors share a bright color but center is dark/bg."""
    h, w = len(frame), len(frame[0])
    v_gaps: list[tuple[int, int]] = []
    h_gaps: list[tuple[int, int]] = []
    for y in range(h):
        row = frame[y]
        for x in range(1, w - 1):
            l, c, r = row[x - 1], row[x], row[x + 1]
            if _color_dist(l, r) <= 55 and _color_dist(c, l) >= 120 and (l[0] + l[1] + l[2]) > (c[0] + c[1] + c[2]) + 80:
                v_gaps.append((x, y))
    for y in range(1, h - 1):
        for x in range(w):
            u, c, d = frame[y - 1][x], frame[y][x], frame[y + 1][x]
            if _color_dist(u, d) <= 55 and _color_dist(c, u) >= 120 and (u[0] + u[1] + u[2]) > (c[0] + c[1] + c[2]) + 80:
                h_gaps.append((x, y))
    return v_gaps, h_gaps


def _repair_comb_gaps(frames: list[list[list[list[int]]]]) -> list[list[list[list[int]]]]:
    """Auto-heal frames that spike with 1px forward-mapping comb-stripe gaps relative to peer frames."""
    if len(frames) < 3:
        return frames
    stats = [_count_comb_gaps(f) for f in frames]
    v_counts = sorted(len(v) for v, _ in stats)
    h_counts = sorted(len(h) for _, h in stats)
    med_v = v_counts[len(v_counts) // 2]
    med_h = h_counts[len(h_counts) // 2]

    for idx, (v_gaps, h_gaps) in enumerate(stats):
        f = frames[idx]
        if len(v_gaps) >= 10 and len(v_gaps) > max(med_v * 2.2, med_v + 8):
            for x, y in v_gaps:
                l, r = f[y][x - 1], f[y][x + 1]
                f[y][x] = [(l[0] + r[0]) // 2, (l[1] + r[1]) // 2, (l[2] + r[2]) // 2]
        if len(h_gaps) >= 10 and len(h_gaps) > max(med_h * 2.2, med_h + 8):
            for x, y in h_gaps:
                u, d = f[y - 1][x], f[y + 1][x]
                f[y][x] = [(u[0] + d[0]) // 2, (u[1] + d[1]) // 2, (u[2] + d[2]) // 2]
    return frames


def execute_frame_script(
    code: str,
    base_img: Image.Image,
    width: int,
    height: int,
    num_frames: int = 16,
    base_images: list[Image.Image] | None = None,
) -> list[list[list[list[int]]]]:
    """Run an LLM-generated render_frame() function inside a restricted namespace."""
    code = _strip_harmless_imports(code)
    # Reject obvious escape attempts before exec
    for forbidden in ("import ", "__", "open(", "eval(", "exec(", "compile(", "getattr(", "setattr("):
        if forbidden in code:
            raise ValueError(f"Generated code contained disallowed token: {forbidden.strip()}")

    ns: dict[str, Any] = {
        "__builtins__": SAFE_BUILTINS,
        "Image": Image,
        "ImageDraw": ImageDraw,
        "math": math,
        "random": random,
        "colorsys": colorsys,
    }
    exec(code, ns, ns)  # noqa: S102
    fn = ns.get("render_frame")
    if not callable(fn):
        raise ValueError("Generated code did not define render_frame(base_img, t, num_frames, w, h)")

    frames: list[list[list[list[int]]]] = []
    total = max(2, min(32, int(num_frames)))
    for t in range(total):
        src_img = base_images[t % len(base_images)] if base_images else base_img
        res = fn(src_img.copy(), t, total, width, height)
        if not isinstance(res, Image.Image):
            raise ValueError("render_frame must return a PIL.Image")
        frames.append(image_to_grid(res, width, height))
    return _repair_comb_gaps(frames)


DEFAULT_AGY_MODEL = "gemini-4-hydrogen-low"


def _run_agy(exe: str, prompt: str, model: str, timeout: float) -> subprocess.CompletedProcess[str]:
    cmd = [
        exe,
        "-p",
        prompt,
        "--output-format",
        "text",
        "--disable-slash-commands",
        "--print-timeout",
        f"{int(timeout)}s",
    ]
    if model:
        cmd += ["--model", model]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout + 10,
        stdin=subprocess.DEVNULL,
    )


def call_antigravity_cli(prompt: str, model: str | None = None, timeout: float = 65.0) -> str:
    """Invoke Google Antigravity CLI (`agy`) using the user's signed-in Google account."""
    exe = shutil.which("agy")
    if not exe and os.name == "nt":
        candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe"
        if candidate.exists():
            exe = str(candidate)
    if not exe:
        raise RuntimeError("`agy` (Antigravity CLI) not found.")
    mdl = model if model is not None else (_load_dotenv_key("AGY_MODEL") or DEFAULT_AGY_MODEL)
    proc = _run_agy(exe, prompt, mdl, timeout)
    # If Google rotates model IDs, transparently retry once with agy's active default model
    if proc.returncode != 0 and mdl and "invalid model selection" in (proc.stderr or proc.stdout or "").lower():
        proc = _run_agy(exe, prompt, "", timeout)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Antigravity CLI failed (exit {proc.returncode}): {err[:240]}")
    out = proc.stdout.strip()
    if not out:
        raise RuntimeError("Antigravity CLI returned empty output.")
    return out


def call_claude_cli(prompt: str, model: str = "haiku", timeout: float = 75.0) -> str:
    """Invoke the locally installed Claude Code CLI using the user's subscription (default: haiku)."""
    exe = shutil.which("claude")
    if not exe:
        raise RuntimeError("`claude` CLI not found in PATH.")
    cmd = [exe, "-p", prompt, "--output-format", "text"]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Claude CLI failed (exit {proc.returncode}): {err[:240]}")
    return proc.stdout.strip()


def _load_dotenv_key(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if val:
        return val
    env_file = Path(__file__).resolve().parent / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if s.startswith(f"{name}="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def call_gemini_api(prompt: str, model: str = "gemini-2.5-flash", timeout: float = 45.0) -> str:
    """Call Google Gemini API (free tier available via Google AI Studio) using GEMINI_API_KEY."""
    api_key = _load_dotenv_key("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY not set in environment or .env")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = data["candidates"][0]["content"]["parts"]
    return "".join(p.get("text", "") for p in parts).strip()


def call_ollama(prompt: str, model: str | None = None, timeout: float = 60.0) -> str:
    """Call a locally running Ollama server if available."""
    mdl = model or _load_dotenv_key("OLLAMA_MODEL") or "qwen2.5-coder:7b"
    payload = json.dumps({"model": mdl, "prompt": prompt, "stream": False}).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return str(data.get("response", "")).strip()


def _pick_script_style_from_prompt(prompt: str) -> str:
    p = prompt.lower()
    if any(k in p for k in ("wave", "ocean", "water", "sea", "ripple", "flag", "swim", "wiggle")):
        return "wave"
    if any(k in p for k in ("sparkle", "shimmer", "twinkle", "star", "glitter", "glow")):
        return "shimmer"
    if any(k in p for k in ("snow", "rain", "fall", "winter", "storm")):
        return "snow"
    if any(k in p for k in ("bounce", "jump", "hop", "bob", "dance")):
        return "bounce"
    if any(k in p for k in ("right",)):
        return "scroll_right"
    if any(k in p for k in ("scroll", "left", "move", "walk", "run", "fly")):
        return "scroll_left"
    if any(k in p for k in ("pulse", "breathe", "beat", "flash")):
        return "pulse"
    return "wave"


def _has_lit_pixels(img: Image.Image) -> bool:
    px = img.load()
    w, h = img.size
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if r + g + b >= 20:
                return True
    return False


def ai_generate_or_animate(
    user_prompt: str,
    mode: str,
    base_grid: list[list[list[int]]] | None,
    width: int,
    height: int,
    num_frames: int = 16,
    previous_code: str = "",
    previous_prompts: list[str] | None = None,
    base_frames: list[list[list[list[int]]]] | None = None,
) -> dict[str, Any]:
    """Generate, animate, or refine pixel art with fallback: Google Antigravity CLI -> Claude CLI -> Gemini API -> Ollama -> Script."""
    text = (user_prompt or "").strip()
    if not text:
        raise ValueError("Please enter a prompt describing what to generate, animate, or refine.")
    base_images: list[Image.Image] | None = None
    if base_frames and len(base_frames) > 1:
        base_images = [grid_to_image(g, width, height) for g in base_frames[:32]]
        base_img = base_images[0]
        num_frames = len(base_images)
    else:
        base_img = grid_to_image(base_grid, width, height)
    sequence_len = len(base_images) if base_images else 1
    summary = summarize_drawing(base_img) if (mode in ("animate", "refine") and (base_grid or base_images)) else ""
    prompt = build_prompt(
        text,
        mode,
        width,
        height,
        num_frames,
        summary,
        previous_code=previous_code,
        previous_prompts=previous_prompts,
        sequence_len=sequence_len,
    )

    t0 = time.monotonic()
    agy_model = _load_dotenv_key("AGY_MODEL") or DEFAULT_AGY_MODEL
    errors: list[str] = []
    providers = [
        ("google-antigravity", agy_model, lambda: call_antigravity_cli(prompt)),
        ("claude-haiku", "haiku", lambda: call_claude_cli(prompt)),
        ("gemini-api", "gemini-2.5-flash", lambda: call_gemini_api(prompt)),
        ("ollama", _load_dotenv_key("OLLAMA_MODEL") or "qwen2.5-coder:7b", lambda: call_ollama(prompt)),
    ]
    for name, mdl, fn in providers:
        try:
            raw = fn()
            code = extract_python_code(raw)
            frames = execute_frame_script(
                code, base_img, width, height, num_frames=num_frames, base_images=base_images
            )
            return {
                "frames": frames,
                "code": code,
                "mode": mode,
                "provider": name,
                "model": mdl,
                "elapsed_s": round(time.monotonic() - t0, 1),
            }
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    # Graceful offline fallback ONLY when animating an existing non-blank drawing
    if mode == "animate" and base_grid and _has_lit_pixels(base_img):
        style = _pick_script_style_from_prompt(text)
        frames = auto_animate_grid(base_grid, style=style, logical_w=width, logical_h=height, num_frames=num_frames)
        return {
            "frames": frames,
            "code": "",
            "mode": mode,
            "provider": f"script-fallback ({style})",
            "model": style,
            "elapsed_s": round(time.monotonic() - t0, 1),
            "fallback_reason": "; ".join(errors),
        }

    raise RuntimeError(
        "No AI provider succeeded (" + " | ".join(errors) + "). "
        "Sign in with Google by running `gemini` in PowerShell, or refresh Claude with `claude auth login`."
    )
