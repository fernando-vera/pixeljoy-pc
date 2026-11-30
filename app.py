"""Local PC web studio for PixelJoy BLE LED matrix panels (e.g., P0AE_64*16)."""

from __future__ import annotations

import json
import threading
import webbrowser

from flask import Flask, Response, jsonify, render_template, request

from controller import BleController, parse_hex_color
from presets import PresetEffectFactory
from runners import ScenePlayer, TimerRunner

app = Flask(__name__)
ble = BleController()
timer_runner = TimerRunner(ble)
scene_player = ScenePlayer(ble)


def _stop_background_shows() -> None:
    if timer_runner.running:
        timer_runner.pause()
    if scene_player.playing:
        scene_player.stop()


def api_error(exc: Exception, code: int = 400):
    return jsonify({"ok": False, "error": str(exc)}), code


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/status")
def api_status():
    return jsonify(
        {
            "ok": True,
            **ble.status(),
            "timer": timer_runner.status(),
            "scene": scene_player.status(),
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
    address = (body.get("address") or "").strip()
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
def api_power():
    body = request.get_json(silent=True) or {}
    on = bool(body.get("on", True))
    try:
        ble.power(on)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/brightness")
def api_brightness():
    body = request.get_json(silent=True) or {}
    level = int(body.get("level", 50))
    try:
        ble.brightness(level)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/orientation")
def api_orientation():
    body = request.get_json(silent=True) or {}
    degrees = int(body.get("degrees", 0))
    try:
        deg = ble.set_orientation(degrees)
        lw, lh = ble.logical_size()
        return jsonify({"ok": True, "orientation": deg, "logical_width": lw, "logical_height": lh})
    except Exception as exc:
        return api_error(exc)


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
    frame_set = ble.render_text_frames(text, color, bg_color, font_mode, speed, font_size, auto_fit)
    return jsonify({"ok": True, **frame_set.to_preview_payload()})


@app.post("/api/text")
def api_text():
    _stop_background_shows()
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", ""))
    color = parse_hex_color(body.get("color", "#00ff88"))
    use_bg = bool(body.get("use_bg", False))
    bg_color = parse_hex_color(body.get("bg_color", "#000000"), (0, 0, 0)) if use_bg else None
    font_mode = int(body.get("font_mode", 1))
    speed = int(body.get("speed", 50))
    font_size = int(body.get("font_size", 11))
    auto_fit = bool(body.get("auto_fit", False))
    try:
        ble.show_text(
            text=text,
            color=color,
            bg_color=bg_color,
            font_mode=font_mode,
            speed=speed,
            font_size=font_size,
            auto_fit=auto_fit,
        )
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/clock")
def api_clock():
    _stop_background_shows()
    body = request.get_json(silent=True) or {}
    style = int(body.get("style", 0))
    h24 = bool(body.get("h24", True))
    date = bool(body.get("date", False))
    color = parse_hex_color(body.get("color", "#ffffff"))
    try:
        ble.show_clock(style, h24, date, color)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/pixels")
def api_pixels():
    _stop_background_shows()
    body = request.get_json(silent=True) or {}
    grid = body.get("grid")
    if not isinstance(grid, list):
        return api_error(ValueError("Missing pixel grid"))
    try:
        ble.show_pixels(grid)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/animation")
def api_animation():
    _stop_background_shows()
    body = request.get_json(silent=True) or {}
    frames = body.get("frames")
    if not isinstance(frames, list) or not frames:
        return api_error(ValueError("Missing animation frames"))
    speed = int(body.get("speed", 50))
    bounce = bool(body.get("bounce", False))
    try:
        ble.show_animation(frames, speed=speed, bounce=bounce)
        return jsonify({"ok": True, "frames": len(frames)})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/image")
def api_image():
    _stop_background_shows()
    if "file" not in request.files:
        return api_error(ValueError("Missing image file"))
    f = request.files["file"]
    fit = request.form.get("fit", "contain")
    try:
        ble.show_image(f.read(), f.filename or "img.png", fit)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/image-pan")
def api_image_pan():
    _stop_background_shows()
    if "file" not in request.files:
        return api_error(ValueError("Missing image file"))
    f = request.files["file"]
    try:
        start_rect = tuple(float(v) for v in json.loads(request.form["start_rect"]))
        end_rect = tuple(float(v) for v in json.loads(request.form["end_rect"]))
        if len(start_rect) != 4 or len(end_rect) != 4:
            raise ValueError("start_rect and end_rect must have 4 numbers [x, y, w, h]")
        steps = int(request.form.get("steps", 20))
        bounce = request.form.get("bounce", "true").lower() in ("1", "true", "yes")
        speed = int(request.form.get("speed", 45))
        ble.show_pan_gif(f.read(), start_rect, end_rect, steps=steps, bounce=bounce, speed=speed)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


# --- Preset Animations ---


@app.get("/api/presets")
def api_list_presets():
    return jsonify({"ok": True, "presets": PresetEffectFactory.list_presets()})


_PRESET_THUMB_CACHE: dict[str, bytes] = {}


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
def api_send_preset():
    _stop_background_shows()
    body = request.get_json(silent=True) or {}
    preset_id = str(body.get("preset_id", "matrix"))
    speed = int(body.get("speed", 50))
    try:
        lw, lh = ble.logical_size()
        fs = PresetEffectFactory.get(preset_id).render(lw, lh, speed=speed)
        ble.run(ble._send_frame_set(fs, colors=64), timeout=30.0)
        return jsonify({"ok": True, "preset_id": preset_id})
    except Exception as exc:
        return api_error(exc)


# --- Timer & Stopwatch ---


@app.get("/api/timer/status")
def api_timer_status():
    return jsonify({"ok": True, **timer_runner.status(), **timer_runner.render_current_frame().to_preview_payload()})


@app.post("/api/timer/start")
def api_timer_start():
    if scene_player.playing:
        scene_player.stop()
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
def api_scene_play():
    if timer_runner.running:
        timer_runner.pause()
    body = request.get_json(silent=True) or {}
    items = body.get("items") or []
    loop = bool(body.get("loop", True))
    try:
        st = scene_player.play(items, loop=loop)
        return jsonify({"ok": True, **st})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/scene/stop")
def api_scene_stop():
    st = scene_player.stop()
    return jsonify({"ok": True, **st})


if __name__ == "__main__":
    url = "http://127.0.0.1:5055"
    print(f"PixelJoy Studio running at {url}")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=5055, debug=False, use_reloader=False)
