"""Local PC web studio for PixelJoy BLE LED matrix panels (e.g., P0AE_64*16)."""

from __future__ import annotations

import json
import re
import socket
import threading
import webbrowser
from functools import wraps
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request

from ai_animator import ai_generate_or_animate
from controller import BleController, auto_animate_grid, grids_to_frame_set, parse_hex_color, render_scoreboard_frame
from presets import PresetEffectFactory
from runners import RemoteListener, ScenePlayer, TimerRunner
from widgets import NotificationManager, PomodoroRunner, SystemMonitorRunner, fetch_weather_text

app = Flask(__name__)
app.config["TEMPLATES_AUTO_RELOAD"] = True
ble = BleController()
timer_runner = TimerRunner(ble)
scene_player = ScenePlayer(ble)
sysmon_runner = SystemMonitorRunner(ble)
pomodoro_runner = PomodoroRunner(ble)
notifier = NotificationManager(ble)

_PRESET_THUMB_CACHE: dict[str, bytes] = {}
_SPRITE_THUMB_CACHE: dict[tuple[str, int], bytes] = {}
_AUDIO_STREAM_ACTIVE: bool = False
SAVED_SPRITES_DIR = Path(__file__).resolve().parent / "saved_sprites"
SAVED_SPRITES_DIR.mkdir(exist_ok=True)
CAROUSEL_MAP_FILE = SAVED_SPRITES_DIR / "_carousel_map.json"
REMOTE_MAP_FILE = SAVED_SPRITES_DIR / "_remote_map.json"


def _load_remote_map() -> dict[str, str]:
    if REMOTE_MAP_FILE.exists():
        try:
            data = json.loads(REMOTE_MAP_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def _save_remote_map(mapping: dict[str, str]) -> None:
    REMOTE_MAP_FILE.write_text(json.dumps(mapping, indent=2), encoding="utf-8")


def _dispatch_remote_override(key_name: str, target: str) -> None:
    _stop_background_shows()
    _auto_connect_if_needed()
    if target.startswith("sprite:"):
        safe = _safe_sprite_name(target.split(":", 1)[1])
        path = SAVED_SPRITES_DIR / f"{safe}.json"
        if not path.exists():
            raise FileNotFoundError(f"Sprite '{safe}' not found")
        d = json.loads(path.read_text(encoding="utf-8"))
        frames = d.get("frames") or []
        if not frames:
            raise ValueError("Sprite has no frames")
        fs = grids_to_frame_set(
            frames,
            int(d.get("width", 64)),
            int(d.get("height", 16)),
            speed=int(d.get("speed", 35)),
            bounce=bool(d.get("bounce", False)),
        )
        ble.run(ble._send_frame_set(fs, colors=64), timeout=35.0)
    elif target.startswith("preset:"):
        pid = target.split(":", 1)[1]
        lw, lh = ble.logical_size()
        fs = PresetEffectFactory.get(pid).render(lw, lh, speed=50)
        ble.run(ble._send_frame_set(fs, colors=64), timeout=30.0)


remote_listener = RemoteListener(ble, _dispatch_remote_override)
remote_listener.set_mappings(_load_remote_map())


def _load_carousel_map() -> dict[str, str]:
    if CAROUSEL_MAP_FILE.exists():
        try:
            data = json.loads(CAROUSEL_MAP_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items()}
        except Exception:
            pass
    return {}


def _save_carousel_map(mapping: dict[str, str]) -> None:
    CAROUSEL_MAP_FILE.write_text(json.dumps(mapping, indent=2), encoding="utf-8")


def _enrich_carousel_items(items: list[dict]) -> list[dict]:
    cmap = _load_carousel_map()
    out = []
    for it in items:
        sprite = cmap.get(it["name"])
        if sprite and not (SAVED_SPRITES_DIR / f"{_safe_sprite_name(sprite)}.json").exists():
            sprite = None
        out.append({**it, "sprite": sprite})
    return out


def get_lan_ip() -> str:
    """Return this PC's local Wi-Fi/LAN IPv4 address for phones/iPads on the same network."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def _safe_sprite_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "").strip()).strip("_")
    return cleaned[:48] or "untitled"


def _stop_background_shows() -> None:
    global _AUDIO_STREAM_ACTIVE
    _AUDIO_STREAM_ACTIVE = False
    if timer_runner.running:
        timer_runner.pause()
    if scene_player.playing:
        scene_player.stop()
    if sysmon_runner.running:
        sysmon_runner.stop()
    if pomodoro_runner.running:
        pomodoro_runner.pause()


def _auto_connect_if_needed() -> None:
    if not ble.connected and ble.last_address:
        ble.ensure_connected()


def api_error(exc: Exception, code: int = 400):
    return jsonify({"ok": False, "error": str(exc)}), code


def display_route(*, stop_shows: bool = True, connect: bool = True):
    """Decorator for panel display routes: yields background shows, auto-connects BLE, and formats errors."""
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                if stop_shows:
                    _stop_background_shows()
                if connect:
                    _auto_connect_if_needed()
                return fn(*args, **kwargs)
            except FileNotFoundError as exc:
                return api_error(exc, 404)
            except Exception as exc:
                return api_error(exc, 400)
        return wrapper
    return decorator


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def api_status():
    return jsonify(
        {
            "ok": True,
            **ble.status(),
            "lan_url": f"http://{get_lan_ip()}:5055",
            "timer": timer_runner.status(),
            "scene": scene_player.status(),
            "sysmon": sysmon_runner.status(),
            "pomodoro": pomodoro_runner.status(),
        }
    )


@app.post("/api/scan")
def api_scan():
    body = request.get_json(silent=True) or {}
    show_all = bool(body.get("show_all", False))
    try:
        devices = ble.scan(show_all=show_all)
        return jsonify({"ok": True, "devices": devices})
    except Exception as exc:
        return api_error(exc, 500)


@app.post("/api/connect")
def api_connect():
    body = request.get_json(silent=True) or {}
    address = (body.get("address") or "").strip() or ble.last_address
    if not address:
        return api_error(ValueError("Missing device address"))
    try:
        info = ble.connect(address)
        return jsonify({"ok": True, "device": info})
    except Exception as exc:
        return api_error(exc, 500)


@app.post("/api/disconnect")
def api_disconnect():
    _stop_background_shows()
    try:
        ble.disconnect()
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc, 500)


@app.post("/api/power")
@display_route(stop_shows=False, connect=True)
def api_power():
    body = request.get_json(silent=True) or {}
    ble.power(bool(body.get("on", True)))
    return jsonify({"ok": True})


@app.post("/api/brightness")
@display_route(stop_shows=False, connect=True)
def api_brightness():
    body = request.get_json(silent=True) or {}
    ble.brightness(int(body.get("level", 50)))
    return jsonify({"ok": True})


@app.post("/api/orientation")
@display_route(stop_shows=False, connect=False)
def api_orientation():
    body = request.get_json(silent=True) or {}
    deg = ble.set_orientation(int(body.get("degrees", 0)))
    lw, lh = ble.logical_size()
    return jsonify({"ok": True, "orientation": deg, "logical_width": lw, "logical_height": lh})


@app.post("/api/dim")
@display_route(stop_shows=False, connect=False)
def api_dim():
    body = request.get_json(silent=True) or {}
    pct = ble.set_dim(int(body.get("percent", 100)))
    return jsonify({"ok": True, "dim": pct})


@app.get("/api/remote")
@display_route(stop_shows=False, connect=True)
def api_remote_read():
    return jsonify({"ok": True, **ble.read_remote()})


@app.get("/api/remote/listener")
def api_remote_listener_status():
    return jsonify({"ok": True, **remote_listener.status()})


@app.post("/api/remote/listener/start")
@display_route(stop_shows=False, connect=False)
def api_remote_listener_start():
    return jsonify({"ok": True, **remote_listener.start()})


@app.post("/api/remote/listener/stop")
def api_remote_listener_stop():
    return jsonify({"ok": True, **remote_listener.stop()})


@app.post("/api/remote/mappings")
def api_remote_mappings():
    body = request.get_json(silent=True) or {}
    saved = remote_listener.set_mappings(body.get("mappings") or {})
    _save_remote_map(saved)
    return jsonify({"ok": True, **remote_listener.status()})


@app.get("/api/carousel")
@display_route(stop_shows=False, connect=True)
def api_carousel_list():
    items = _enrich_carousel_items(ble.read_carousel())
    return jsonify({"ok": True, "items": items})


@app.post("/api/carousel/add")
@display_route()
def api_carousel_add():
    body = request.get_json(silent=True) or {}
    sprite_name = str(body.get("sprite", "")).strip()
    play_cnt = int(body.get("play_cnt", 3))
    if not sprite_name:
        raise ValueError("Missing sprite name")
    safe = _safe_sprite_name(sprite_name)
    path = SAVED_SPRITES_DIR / f"{safe}.json"
    if not path.exists():
        raise FileNotFoundError(f"Sprite '{sprite_name}' not found")
    d = json.loads(path.read_text(encoding="utf-8"))
    frames = d.get("frames") or []
    if not frames:
        raise ValueError("Sprite has no frames")
    fs = grids_to_frame_set(
        frames,
        int(d.get("width", 64)),
        int(d.get("height", 16)),
        speed=int(body.get("speed", d.get("speed", 35))),
        bounce=bool(body.get("bounce", d.get("bounce", False))),
    )
    items = ble.add_frame_set_to_carousel(fs, play_cnt=play_cnt)
    if items:
        cmap = _load_carousel_map()
        cmap[items[-1]["name"]] = safe
        _save_carousel_map(cmap)
    return jsonify({"ok": True, "added": safe, "items": _enrich_carousel_items(items)})


@app.post("/api/carousel/clear")
@display_route()
def api_carousel_clear():
    ble.clear_carousel()
    _save_carousel_map({})
    return jsonify({"ok": True, "items": []})


@app.post("/api/carousel/resume")
@display_route()
def api_carousel_resume():
    count = ble.resume_carousel()
    return jsonify({"ok": True, "items": count})


@app.post("/api/preview/text")
def api_preview_text():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", ""))
    color = parse_hex_color(body.get("color", "#00ff88"))
    use_bg = bool(body.get("use_bg", False))
    bg_color = parse_hex_color(body.get("bg_color", "#000000"), (0, 0, 0)) if use_bg else (0, 0, 0)
    font_mode = int(body.get("font_mode", 1))
    speed = int(body.get("speed", 40))
    font_size = int(body.get("font_size", 11))
    auto_fit = bool(body.get("auto_fit", False))
    font_style = str(body.get("font_style", "pixel"))
    frame_set = ble.render_text_frames(text, color, bg_color, font_mode, speed, font_size, auto_fit, font_style)
    return jsonify({"ok": True, **frame_set.to_preview_payload()})


@app.post("/api/text")
@display_route()
def api_text():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", ""))
    color = parse_hex_color(body.get("color", "#00ff88"))
    use_bg = bool(body.get("use_bg", False))
    bg_color = parse_hex_color(body.get("bg_color", "#000000"), (0, 0, 0)) if use_bg else None
    ble.show_text(
        text=text,
        color=color,
        bg_color=bg_color,
        font_mode=int(body.get("font_mode", 1)),
        speed=int(body.get("speed", 50)),
        font_size=int(body.get("font_size", 11)),
        auto_fit=bool(body.get("auto_fit", False)),
        font_style=str(body.get("font_style", "pixel")),
    )
    return jsonify({"ok": True})


@app.post("/api/clock")
@display_route()
def api_clock():
    body = request.get_json(silent=True) or {}
    ble.show_clock(
        int(body.get("style", 0)),
        bool(body.get("h24", True)),
        bool(body.get("date", False)),
        parse_hex_color(body.get("color", "#ffffff")),
    )
    return jsonify({"ok": True})


@app.post("/api/pixels")
@display_route()
def api_pixels():
    body = request.get_json(silent=True) or {}
    grid = body.get("grid")
    if not isinstance(grid, list):
        raise ValueError("Missing pixel grid")
    ble.show_pixels(grid)
    return jsonify({"ok": True})


@app.post("/api/animation")
@display_route()
def api_animation():
    body = request.get_json(silent=True) or {}
    frames = body.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError("Missing animation frames")
    ble.show_animation(frames, speed=int(body.get("speed", 50)), bounce=bool(body.get("bounce", False)))
    return jsonify({"ok": True, "frames": len(frames)})


@app.post("/api/animation/export")
def api_animation_export():
    body = request.get_json(silent=True) or {}
    frames = body.get("frames")
    if not isinstance(frames, list) or not frames:
        return api_error(ValueError("Missing animation frames"))
    speed = int(body.get("speed", 50))
    bounce = bool(body.get("bounce", False))
    try:
        lw, lh = ble.logical_size()
        fs = grids_to_frame_set(frames, lw, lh, speed=speed, bounce=bounce)
        gif_bytes, _ = fs.to_gif_bytes(orientation=0, colors=64)
        return Response(
            gif_bytes,
            mimetype="image/gif",
            headers={"Content-Disposition": 'attachment; filename="pixeljoy-sprite.gif"'},
        )
    except Exception as exc:
        return api_error(exc)


@app.post("/api/animation/auto")
def api_animation_auto():
    body = request.get_json(silent=True) or {}
    grid = body.get("grid")
    if not isinstance(grid, list):
        return api_error(ValueError("Missing base pixel grid"))
    style = str(body.get("style", "wave"))
    num_frames = int(body.get("frames", 16))
    lw, lh = ble.logical_size()
    frames = auto_animate_grid(grid, style=style, logical_w=lw, logical_h=lh, num_frames=num_frames)
    return jsonify({"ok": True, "style": style, "frames": frames})


@app.post("/api/animation/ai")
def api_animation_ai():
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt", "")).strip()
    raw_mode = str(body.get("mode", "generate")).lower()
    mode = raw_mode if raw_mode in ("animate", "generate", "refine") else "generate"
    grid = body.get("grid") if mode in ("animate", "refine") else None
    base_frames = body.get("base_frames") if (mode in ("animate", "refine") and isinstance(body.get("base_frames"), list)) else None
    previous_code = str(body.get("previous_code", "") or "")
    previous_prompts = body.get("previous_prompts") if isinstance(body.get("previous_prompts"), list) else None
    num_frames = int(body.get("frames", 16))
    lw, lh = ble.logical_size()
    try:
        res = ai_generate_or_animate(
            prompt,
            mode=mode,
            base_grid=grid,
            width=lw,
            height=lh,
            num_frames=num_frames,
            previous_code=previous_code,
            previous_prompts=previous_prompts,
            base_frames=base_frames,
        )
        return jsonify({"ok": True, **res})
    except Exception as exc:
        return api_error(exc, 500)


# --- Local Saved Sprite Library (shared across LAN devices) ---


@app.get("/api/sprites")
def api_list_sprites():
    items = []
    for p in sorted(SAVED_SPRITES_DIR.glob("*.json")):
        if p.name.startswith("_"):
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            frame_count = len(d.get("frames") or [])
            items.append(
                {
                    "name": p.stem,
                    "frames": frame_count,
                    "kind": "animation" if frame_count > 1 else "image",
                    "width": d.get("width", 64),
                    "height": d.get("height", 16),
                    "speed": d.get("speed", 35),
                    "bounce": bool(d.get("bounce", False)),
                    "updated": int(p.stat().st_mtime),
                }
            )
        except Exception:
            continue
    return jsonify({"ok": True, "sprites": items})


@app.get("/api/sprites/<name>/thumb.gif")
def api_sprite_thumb(name: str):
    safe = _safe_sprite_name(name)
    path = SAVED_SPRITES_DIR / f"{safe}.json"
    if not path.exists():
        return api_error(FileNotFoundError(f"Sprite '{name}' not found"), 404)
    try:
        key = (safe, path.stat().st_mtime_ns)
        if key not in _SPRITE_THUMB_CACHE:
            d = json.loads(path.read_text(encoding="utf-8"))
            frames = d.get("frames") or []
            if not frames:
                return api_error(ValueError("Sprite has no frames"), 400)
            fs = grids_to_frame_set(
                frames,
                int(d.get("width", 64)),
                int(d.get("height", 16)),
                speed=int(d.get("speed", 35)),
                bounce=bool(d.get("bounce", False)),
            )
            gif_bytes, _ = fs.to_gif_bytes(orientation=0, colors=64)
            _SPRITE_THUMB_CACHE[key] = gif_bytes
        return Response(_SPRITE_THUMB_CACHE[key], mimetype="image/gif", headers={"Cache-Control": "no-cache"})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/sprites/<name>/send")
@display_route()
def api_send_sprite(name: str):
    safe = _safe_sprite_name(name)
    path = SAVED_SPRITES_DIR / f"{safe}.json"
    if not path.exists():
        raise FileNotFoundError(f"Sprite '{name}' not found")
    body = request.get_json(silent=True) or {}
    d = json.loads(path.read_text(encoding="utf-8"))
    frames = d.get("frames") or []
    if not frames:
        raise ValueError("Sprite has no frames")
    fs = grids_to_frame_set(
        frames,
        int(d.get("width", 64)),
        int(d.get("height", 16)),
        speed=int(body.get("speed", d.get("speed", 35))),
        bounce=bool(body.get("bounce", d.get("bounce", False))),
    )
    ble.run(ble._send_frame_set(fs, colors=64), timeout=35.0)
    return jsonify({"ok": True, "name": safe, "preview": fs.to_preview_payload()})


@app.post("/api/sprites")
def api_save_sprite():
    body = request.get_json(silent=True) or {}
    name = _safe_sprite_name(body.get("name", ""))
    frames = body.get("frames")
    if not isinstance(frames, list) or not frames:
        return api_error(ValueError("Missing frames"))
    lw, lh = ble.logical_size()
    payload = {
        "name": name,
        "width": int(body.get("width", lw)),
        "height": int(body.get("height", lh)),
        "speed": int(body.get("speed", 35)),
        "bounce": bool(body.get("bounce", False)),
        "frames": frames,
    }
    if isinstance(body.get("ai_context"), dict) and body["ai_context"].get("code"):
        payload["ai_context"] = {
            "code": str(body["ai_context"].get("code", "")),
            "prompts": list(body["ai_context"].get("prompts") or []),
            "baseGrid": body["ai_context"].get("baseGrid"),
            "baseFrames": body["ai_context"].get("baseFrames"),
        }
    (SAVED_SPRITES_DIR / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")
    return jsonify({"ok": True, "name": name, "frames": len(frames)})


@app.get("/api/sprites/<name>")
def api_get_sprite(name: str):
    path = SAVED_SPRITES_DIR / f"{_safe_sprite_name(name)}.json"
    if not path.exists():
        return api_error(FileNotFoundError(f"Sprite '{name}' not found"), 404)
    return jsonify({"ok": True, **json.loads(path.read_text(encoding="utf-8"))})


@app.delete("/api/sprites/<name>")
def api_delete_sprite(name: str):
    path = SAVED_SPRITES_DIR / f"{_safe_sprite_name(name)}.json"
    if path.exists():
        path.unlink()
    return jsonify({"ok": True, "name": name})


@app.post("/api/image")
@display_route()
def api_image():
    if "file" not in request.files:
        raise ValueError("Missing image file")
    f = request.files["file"]
    ble.show_image(f.read(), f.filename or "img.png", request.form.get("fit", "contain"))
    return jsonify({"ok": True})


@app.post("/api/image-pan")
@display_route()
def api_image_pan():
    if "file" not in request.files:
        raise ValueError("Missing image file")
    f = request.files["file"]
    start_rect = tuple(float(v) for v in json.loads(request.form["start_rect"]))
    end_rect = tuple(float(v) for v in json.loads(request.form["end_rect"]))
    if len(start_rect) != 4 or len(end_rect) != 4:
        raise ValueError("start_rect and end_rect must have 4 numbers [x, y, w, h]")
    steps = int(request.form.get("steps", 20))
    bounce = request.form.get("bounce", "true").lower() in ("1", "true", "yes")
    speed = int(request.form.get("speed", 45))
    ble.show_pan_gif(f.read(), start_rect, end_rect, steps=steps, bounce=bounce, speed=speed)
    return jsonify({"ok": True})


# --- Preset Animations ---


@app.get("/api/presets")
def api_list_presets():
    return jsonify({"ok": True, "presets": PresetEffectFactory.list_presets()})


@app.get("/api/preset/<preset_id>/thumb.gif")
def api_preset_thumb(preset_id: str):
    try:
        if preset_id not in _PRESET_THUMB_CACHE:
            fs = PresetEffectFactory.get(preset_id).render(64, 16, speed=55)
            gif_bytes, _ = fs.to_gif_bytes(orientation=0, colors=64)
            _PRESET_THUMB_CACHE[preset_id] = gif_bytes
        return Response(_PRESET_THUMB_CACHE[preset_id], mimetype="image/gif")
    except Exception as exc:
        return api_error(exc, 404)


@app.post("/api/preview/preset")
def api_preview_preset():
    body = request.get_json(silent=True) or {}
    preset_id = str(body.get("preset_id", "matrix"))
    speed = int(body.get("speed", 50))
    try:
        lw, lh = ble.logical_size()
        fs = PresetEffectFactory.get(preset_id).render(lw, lh, speed=speed)
        return jsonify({"ok": True, **fs.to_preview_payload()})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/preset")
@display_route()
def api_send_preset():
    body = request.get_json(silent=True) or {}
    preset_id = str(body.get("preset_id", "matrix"))
    speed = int(body.get("speed", 50))
    lw, lh = ble.logical_size()
    fs = PresetEffectFactory.get(preset_id).render(lw, lh, speed=speed)
    ble.run(ble._send_frame_set(fs, colors=64), timeout=30.0)
    return jsonify({"ok": True, "preset_id": preset_id})


# --- Timer & Stopwatch ---


@app.get("/api/timer/status")
def api_timer_status():
    return jsonify({"ok": True, **timer_runner.status(), **timer_runner.render_current_frame().to_preview_payload()})


@app.post("/api/timer/start")
def api_timer_start():
    if scene_player.playing:
        scene_player.stop()
    if sysmon_runner.running:
        sysmon_runner.stop()
    if pomodoro_runner.running:
        pomodoro_runner.pause()
    body = request.get_json(silent=True) or {}
    mode = str(body.get("mode", "countdown"))
    seconds = body.get("seconds")
    color = str(body.get("color", "#38bdf8"))
    st = timer_runner.start(mode=mode, seconds=int(seconds) if seconds is not None else None, color=color)
    return jsonify({"ok": True, **st, **timer_runner.render_current_frame().to_preview_payload()})


@app.post("/api/timer/pause")
def api_timer_pause():
    st = timer_runner.pause()
    return jsonify({"ok": True, **st})


@app.post("/api/timer/reset")
def api_timer_reset():
    body = request.get_json(silent=True) or {}
    seconds = body.get("seconds")
    st = timer_runner.reset(seconds=int(seconds) if seconds is not None else None)
    return jsonify({"ok": True, **st, **timer_runner.render_current_frame().to_preview_payload()})


# --- Scene Playlist Sequencer ---


@app.get("/api/scene/status")
def api_scene_status():
    return jsonify({"ok": True, **scene_player.status()})


@app.post("/api/scene/play")
@display_route(stop_shows=True, connect=False)
def api_scene_play():
    body = request.get_json(silent=True) or {}
    st = scene_player.play(body.get("items") or [], loop=bool(body.get("loop", True)))
    return jsonify({"ok": True, **st})


@app.post("/api/scene/stop")
def api_scene_stop():
    st = scene_player.stop()
    return jsonify({"ok": True, **st})


# --- Scoreboard, Audio Visualizer, Live Widgets & Temporary Notifications ---


@app.post("/api/preview/scoreboard")
def api_preview_scoreboard():
    body = request.get_json(silent=True) or {}
    lw, lh = ble.logical_size()
    fs = render_scoreboard_frame(
        int(body.get("left", 0)),
        int(body.get("right", 0)),
        lw,
        lh,
        parse_hex_color(body.get("left_color", "#38bdf8")),
        parse_hex_color(body.get("right_color", "#ff4da6")),
    )
    return jsonify({"ok": True, **fs.to_preview_payload()})


@app.post("/api/scoreboard")
@display_route()
def api_scoreboard():
    body = request.get_json(silent=True) or {}
    fs = ble.show_scoreboard(
        int(body.get("left", 0)),
        int(body.get("right", 0)),
        parse_hex_color(body.get("left_color", "#38bdf8")),
        parse_hex_color(body.get("right_color", "#ff4da6")),
    )
    return jsonify({"ok": True, **fs.to_preview_payload()})


@app.post("/api/audio/start")
def api_audio_start():
    global _AUDIO_STREAM_ACTIVE
    _stop_background_shows()
    _AUDIO_STREAM_ACTIVE = True
    return jsonify({"ok": True, "active": True})


@app.post("/api/audio/stop")
def api_audio_stop():
    global _AUDIO_STREAM_ACTIVE
    _AUDIO_STREAM_ACTIVE = False
    return jsonify({"ok": True, "active": False})


@app.post("/api/audio-frame")
def api_audio_frame():
    body = request.get_json(silent=True) or {}
    bars = body.get("bars") or []
    # If another tab/device sent a new display, stop letting stale audio frames overwrite it
    if not _AUDIO_STREAM_ACTIVE and not body.get("preview_only"):
        return jsonify({"ok": True, "superseded": True})
    try:
        fs = ble.show_spectrum(bars)
        return jsonify({"ok": True, **fs.to_preview_payload()})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/notify")
def api_notify():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", "ALERT!"))
    color = str(body.get("color", "#ffcc00"))
    duration = float(body.get("duration", 8.0))
    scroll = bool(body.get("scroll", True))

    resume_scene_items = list(scene_player.items) if scene_player.playing else None
    resume_scene_loop = scene_player.loop
    resume_sysmon = sysmon_runner.running

    def _on_start() -> None:
        if scene_player.playing:
            scene_player.stop()
        if sysmon_runner.running:
            sysmon_runner.stop()

    def _on_done() -> None:
        if resume_scene_items:
            try:
                scene_player.play(resume_scene_items, loop=resume_scene_loop)
            except Exception:
                pass
        elif resume_sysmon:
            sysmon_runner.start()

    try:
        fs = notifier.notify(text, color=color, duration=duration, scroll=scroll, on_start=_on_start, on_done=_on_done)
        return jsonify({"ok": True, "text": text, "duration": duration, **fs.to_preview_payload()})
    except Exception as exc:
        return api_error(exc)


@app.get("/api/widget/sysmon/status")
def api_sysmon_status():
    return jsonify({"ok": True, **sysmon_runner.status(), **sysmon_runner.render_current_frame().to_preview_payload()})


@app.post("/api/widget/sysmon/start")
def api_sysmon_start():
    _stop_background_shows()
    st = sysmon_runner.start()
    return jsonify({"ok": True, **st, **sysmon_runner.render_current_frame().to_preview_payload()})


@app.post("/api/widget/sysmon/stop")
def api_sysmon_stop():
    return jsonify({"ok": True, **sysmon_runner.stop()})


@app.get("/api/widget/pomodoro/status")
def api_pomodoro_status():
    return jsonify({"ok": True, **pomodoro_runner.status(), **pomodoro_runner.render_current_frame().to_preview_payload()})


@app.post("/api/widget/pomodoro/start")
def api_pomodoro_start():
    _stop_background_shows()
    body = request.get_json(silent=True) or {}
    st = pomodoro_runner.start(
        work_min=int(body["work_min"]) if "work_min" in body else None,
        break_min=int(body["break_min"]) if "break_min" in body else None,
    )
    return jsonify({"ok": True, **st, **pomodoro_runner.render_current_frame().to_preview_payload()})


@app.post("/api/widget/pomodoro/pause")
def api_pomodoro_pause():
    return jsonify({"ok": True, **pomodoro_runner.pause()})


@app.post("/api/widget/pomodoro/reset")
def api_pomodoro_reset():
    body = request.get_json(silent=True) or {}
    st = pomodoro_runner.reset(
        work_min=int(body["work_min"]) if "work_min" in body else None,
        break_min=int(body["break_min"]) if "break_min" in body else None,
    )
    return jsonify({"ok": True, **st, **pomodoro_runner.render_current_frame().to_preview_payload()})


@app.post("/api/widget/weather")
def api_weather():
    body = request.get_json(silent=True) or {}
    city = str(body.get("city", "Seattle"))
    color = parse_hex_color(body.get("color", "#38bdf8"))
    send = bool(body.get("send", False))
    try:
        weather_text = fetch_weather_text(city)
        fs = ble.render_text_frames(weather_text, color, (0, 0, 0), font_mode=1, speed=40, auto_fit=True)
        fs.label = f"Weather: {weather_text}"
        if send:
            _stop_background_shows()
            _auto_connect_if_needed()
            ble.run(ble._send_frame_set(fs, colors=32), timeout=25.0)
        return jsonify({"ok": True, "weather": weather_text, **fs.to_preview_payload()})
    except Exception as exc:
        return api_error(exc, 502)


if __name__ == "__main__":
    lan_ip = get_lan_ip()
    local_url = "http://127.0.0.1:5055"
    print(f"PixelJoy Studio running locally at {local_url}")
    print(f"Network (Phone / iPad / PC):     http://{lan_ip}:5055")
    threading.Timer(0.8, lambda: webbrowser.open(local_url)).start()
    try:
        remote_listener.start()
        print("Remote Button Override Listener: ON (listening for LZ remote)")
    except Exception as exc:
        print(f"Remote Button Override Listener skipped: {exc}")
    app.run(host="0.0.0.0", port=5055, debug=False, use_reloader=False)
