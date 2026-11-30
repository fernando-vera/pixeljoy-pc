"""Local PC web controller for PixelJoy BLE LED matrix panels (e.g., P0AE_64*16)."""

from __future__ import annotations

import threading
import webbrowser

from flask import Flask, jsonify, render_template, request
import json

from controller import (
    BleController,
    parse_hex_color,
    render_scrolling_text_frames,
    render_text_image,
)

app = Flask(__name__)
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
    lw, lh = ble.logical_size()

    if font_mode in (1, 2):
        direction = "right" if font_mode == 2 else "left"
        imgs = render_scrolling_text_frames(
            text=text,
            logical_w=lw,
            logical_h=lh,
            color=color,
            bg_color=bg_color,
            font_size=font_size,
            direction=direction,
            auto_fit=auto_fit,
        )
        delay_ms = int(140 - (max(0, min(100, speed)) / 100.0) * 115)
    else:
        imgs = [
            render_text_image(
                text=text,
                logical_w=lw,
                logical_h=lh,
                color=color,
                bg_color=bg_color,
                font_size=font_size,
                auto_fit=auto_fit,
            )
        ]
        delay_ms = 0

    frames = []
    for im in imgs:
        px = im.load()
        frames.append([[list(px[x, y]) for x in range(lw)] for y in range(lh)])
    return jsonify({"ok": True, "width": lw, "height": lh, "delay_ms": delay_ms, "frames": frames})


@app.post("/api/text")
def api_text():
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
    body = request.get_json(silent=True) or {}
    grid = body.get("grid")
    if not isinstance(grid, list):
        return api_error(ValueError("Missing pixel grid"))
    try:
        ble.show_pixels(grid)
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
        ble.show_image(f.read(), f.filename or "img.png", fit)
        return jsonify({"ok": True})
    except Exception as exc:
        return api_error(exc)


@app.post("/api/image-pan")
def api_image_pan():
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


if __name__ == "__main__":
    url = "http://127.0.0.1:5055"
    print(f"PixelJoy PC Controller running at {url}")
    threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=5055, debug=False, use_reloader=False)
