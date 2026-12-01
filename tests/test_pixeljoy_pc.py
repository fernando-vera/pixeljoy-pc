"""Unit tests covering controller.py, app.py, and mcp_server.py without requiring BLE hardware."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_animator
import app as web_app
import controller as C
import mcp_server
from presets import PresetEffectFactory
from runners import ScenePlayer, TimerRunner, format_mmss
from widgets import NotificationManager, PomodoroRunner, SystemMonitorRunner, render_sysmon_frame


class TestHelpers(unittest.TestCase):
    def test_parse_hex_color(self) -> None:
        self.assertEqual(C.parse_hex_color("#ff00aa"), (255, 0, 170))
        self.assertEqual(C.parse_hex_color("00ff88"), (0, 255, 136))
        self.assertEqual(C.parse_hex_color("bad", (1, 2, 3)), (1, 2, 3))

    def test_split_two_lines(self) -> None:
        self.assertIsNone(C.split_two_lines("SINGLEWORD"))
        self.assertEqual(C.split_two_lines("HELLO SUNNY!"), ("HELLO", "SUNNY!"))
        self.assertEqual(C.split_two_lines("A B C D"), ("A B", "C D"))

    def test_orient_image_dimensions(self) -> None:
        horiz = Image.new("RGB", (64, 16), (0, 0, 0))
        self.assertEqual(C.orient_image(horiz, 0).size, (64, 16))
        self.assertEqual(C.orient_image(horiz, 180).size, (64, 16))

        vert = Image.new("RGB", (16, 64), (0, 0, 0))
        self.assertEqual(C.orient_image(vert, 90).size, (64, 16))
        self.assertEqual(C.orient_image(vert, 270).size, (64, 16))

    def test_speed_to_timing_clamps(self) -> None:
        slow_ms, slow_gif = C.speed_to_timing(-10)
        fast_ms, fast_gif = C.speed_to_timing(200)
        self.assertGreater(slow_ms, fast_ms)
        self.assertLess(slow_gif, fast_gif)


class TestTextEffectsAndFrameSet(unittest.TestCase):
    def test_all_six_modes_produce_valid_frames_and_encodings(self) -> None:
        for mode in range(6):
            req = C.TextRequest(text="HELLO SUNNY!", width=64, height=16, speed=50, auto_fit=True)
            fs = C.TextEffectFactory.create(mode).render(req)
            payload = fs.to_preview_payload()
            self.assertEqual(payload["width"], 64)
            self.assertEqual(payload["height"], 16)
            self.assertGreaterEqual(len(payload["frames"]), 1)

            if mode == 0:
                self.assertFalse(fs.is_animated)
                png = fs.to_png_bytes(orientation=0)
                self.assertTrue(png.startswith(b"\x89PNG"))
            else:
                self.assertTrue(fs.is_animated)
                gif, speed = fs.to_gif_bytes(orientation=0)
                self.assertTrue(gif.startswith(b"GIF8"))
                self.assertGreater(speed, 0)

    def test_portrait_orientation_encodes_to_physical_64x16(self) -> None:
        req = C.TextRequest(text="HI", width=16, height=64, auto_fit=True)
        fs = C.TextEffectFactory.create(0).render(req)
        png = fs.to_png_bytes(orientation=90)
        im = Image.open(io.BytesIO(png))
        self.assertEqual(im.size, (64, 16))

    def test_snow_flicker_adds_white_pixels_to_background(self) -> None:
        req = C.TextRequest(text="HI", width=64, height=16, color=(0, 255, 0), bg_color=(0, 0, 0))
        fs = C.SnowFlickerTextEffect().render(req)
        self.assertEqual(len(fs.frames), 12)
        has_snow = any(
            fs.frames[0].getpixel((x, y)) in ((255, 255, 255), (150, 150, 150))
            for x in range(64)
            for y in range(16)
        )
        self.assertTrue(has_snow)

    def test_scroll_left_and_right_differ(self) -> None:
        req = C.TextRequest(text="TEST", width=64, height=16)
        left = C.ScrollTextEffect("left").render(req)
        right = C.ScrollTextEffect("right").render(req)
        self.assertEqual(len(left.frames), len(right.frames))
        self.assertNotEqual(left.frames[1].tobytes(), right.frames[1].tobytes())


class TestPanGif(unittest.TestCase):
    def _sample_jpeg(self) -> bytes:
        buf = io.BytesIO()
        img = Image.new("RGB", (200, 200), (10, 20, 30))
        img.save(buf, format="JPEG")
        return buf.getvalue()

    def test_render_pan_frames_bounce_and_loop(self) -> None:
        raw = self._sample_jpeg()
        fs_bounce = C.render_pan_frames(raw, (0, 0, 160, 40), (0, 80, 160, 40), 64, 16, steps=8, bounce=True, speed=50)
        self.assertEqual(len(fs_bounce.frames), 14)  # 8 + (8 - 2)
        gif, _ = fs_bounce.to_gif_bytes(orientation=0, colors=64)
        self.assertTrue(gif.startswith(b"GIF8"))

        fs_loop = C.render_pan_frames(raw, (0, 0, 160, 40), (0, 80, 160, 40), 64, 16, steps=8, bounce=False, speed=50)
        self.assertEqual(len(fs_loop.frames), 8)


class TestFlaskApi(unittest.TestCase):
    def setUp(self) -> None:
        self.client = web_app.app.test_client()
        web_app.ble.set_orientation(0)

    def test_index_and_status(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 200)
        res = self.client.get("/api/status").get_json()
        self.assertTrue(res["ok"])
        self.assertEqual(res["orientation"], 0)

    def test_orientation_endpoint(self) -> None:
        res = self.client.post("/api/orientation", json={"degrees": 90})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["logical_width"], 16)
        self.assertEqual(data["logical_height"], 64)

        bad = self.client.post("/api/orientation", json={"degrees": 45})
        self.assertEqual(bad.status_code, 400)

    def test_preview_text_all_modes(self) -> None:
        for mode in range(6):
            res = self.client.post(
                "/api/preview/text",
                json={"text": "HELLO SUNNY!", "font_mode": mode, "auto_fit": True, "speed": 50},
            )
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertTrue(data["ok"])
            self.assertGreaterEqual(len(data["frames"]), 1)

    def test_hardware_endpoints_call_controller(self) -> None:
        with patch.object(web_app, "_auto_connect_if_needed"), \
             patch.object(web_app.ble, "power") as m_power, \
             patch.object(web_app.ble, "brightness") as m_bright, \
             patch.object(web_app.ble, "show_text") as m_text, \
             patch.object(web_app.ble, "show_clock") as m_clock, \
             patch.object(web_app.ble, "show_pixels") as m_px:
            self.assertEqual(self.client.post("/api/power", json={"on": True}).status_code, 200)
            self.assertEqual(self.client.post("/api/brightness", json={"level": 80}).status_code, 200)
            self.assertEqual(self.client.post("/api/text", json={"text": "HI", "font_mode": 5}).status_code, 200)
            self.assertEqual(self.client.post("/api/clock", json={"style": 1}).status_code, 200)
            self.assertEqual(self.client.post("/api/pixels", json={"grid": [[[255, 0, 0]]]}).status_code, 200)
            m_power.assert_called_once_with(True)
            m_bright.assert_called_once_with(80)
            m_text.assert_called_once()
            m_clock.assert_called_once()
            m_px.assert_called_once()

    def test_image_pan_endpoint(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (100, 100), (255, 0, 0)).save(buf, format="JPEG")
        buf.seek(0)
        with patch.object(web_app, "_auto_connect_if_needed"), \
             patch.object(web_app.ble, "show_pan_gif") as m_pan:
            res = self.client.post(
                "/api/image-pan",
                data={
                    "file": (buf, "photo.jpg"),
                    "start_rect": json.dumps([0, 0, 64, 16]),
                    "end_rect": json.dumps([0, 40, 64, 16]),
                    "steps": "10",
                    "bounce": "true",
                    "speed": "50",
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(res.status_code, 200)
            m_pan.assert_called_once()


class TestMcpTools(unittest.TestCase):
    def test_mcp_tools_delegate_to_controller(self) -> None:
        res_orient = mcp_server.set_orientation(270)
        self.assertEqual(res_orient["orientation"], 270)
        self.assertEqual(res_orient["logical_width"], 16)
        mcp_server.set_orientation(0)

        with patch.object(mcp_server, "_ensure_connected"), \
             patch.object(mcp_server.ble, "power") as m_power, \
             patch.object(mcp_server.ble, "brightness") as m_bright, \
             patch.object(mcp_server.ble, "show_text") as m_text, \
             patch.object(mcp_server.ble, "show_pixels") as m_px, \
             patch.object(mcp_server.ble, "show_clock") as m_clock:
            self.assertTrue(mcp_server.set_power(True)["ok"])
            self.assertEqual(mcp_server.set_brightness(150)["brightness"], 100)
            self.assertTrue(mcp_server.display_text("HI", scroll=True, direction="right")["ok"])
            self.assertTrue(mcp_server.draw_pixels([[[0, 255, 0]]])["ok"])
            self.assertTrue(mcp_server.set_clock(style=2)["ok"])
            m_power.assert_called_once_with(True)
            m_bright.assert_called_once_with(100)
            m_text.assert_called_once()
            m_px.assert_called_once()
            m_clock.assert_called_once()

    def test_mcp_studio_tools(self) -> None:
        presets = mcp_server.list_presets()
        self.assertGreaterEqual(len(presets), 7)
        def _close_coro(coro, **_kw):
            coro.close()
        with patch.object(mcp_server, "_ensure_connected"), \
             patch.object(mcp_server.ble, "run", side_effect=_close_coro) as m_run:
            self.assertTrue(mcp_server.play_preset("matrix", speed=60)["ok"])
            m_run.assert_called_once()
            st = mcp_server.start_timer(mode="countdown", seconds=30)
            self.assertTrue(st["ok"])
            self.assertTrue(st["running"])
            self.assertFalse(mcp_server.stop_timer()["running"])
            sc = mcp_server.play_scene([{"type": "preset", "label": "Matrix", "duration": 2, "params": {"preset_id": "matrix"}}])
            self.assertTrue(sc["ok"])
            self.assertTrue(sc["playing"])
            self.assertFalse(mcp_server.stop_scene()["playing"])


class TestPresetsAnimationTimerAndScenes(unittest.TestCase):
    def test_all_presets_render_and_encode(self) -> None:
        presets = PresetEffectFactory.list_presets()
        self.assertGreaterEqual(len(presets), 20)
        for p in presets:
            fs = PresetEffectFactory.get(p["id"]).render(64, 16, speed=50)
            self.assertTrue(fs.is_animated)
            gif, _ = fs.to_gif_bytes(orientation=0, colors=64)
            self.assertTrue(gif.startswith(b"GIF8"))
        with self.assertRaises(ValueError):
            PresetEffectFactory.get("nonexistent")

    def test_seamless_presets_have_periodic_continuity(self) -> None:
        """Rule: presets marked seamless_loop=True must not jump at frame N-1 -> frame 0."""
        def frame_diff(a: Image.Image, b: Image.Image) -> float:
            ba, bb = a.tobytes(), b.tobytes()
            return sum(abs(x - y) for x, y in zip(ba, bb)) / len(ba)

        for p in PresetEffectFactory.list_presets():
            effect = PresetEffectFactory.get(p["id"])
            if not effect.seamless_loop:
                continue
            fs = effect.render(64, 16, speed=50)
            step_diffs = [frame_diff(fs.frames[i], fs.frames[i + 1]) for i in range(len(fs.frames) - 1)]
            seam_diff = frame_diff(fs.frames[-1], fs.frames[0])
            max_step = max(step_diffs) if step_diffs else 0.0
            self.assertLessEqual(
                seam_diff,
                max_step * 1.5 + 1.0,
                f"Preset '{p['id']}' has a loop seam jump (seam={seam_diff:.2f}, max_step={max_step:.2f})",
            )

    def test_grids_to_frame_set_and_bounce(self) -> None:
        g1 = [[[255, 0, 0]]]
        g2 = [[[0, 255, 0]]]
        g3 = [[[0, 0, 255]]]
        fs = C.grids_to_frame_set([g1, g2, g3], 64, 16, speed=60, bounce=True)
        self.assertEqual(len(fs.frames), 4)  # 3 + (3 - 2)
        gif, _ = fs.to_gif_bytes(orientation=0)
        self.assertTrue(gif.startswith(b"GIF8"))

    def test_timer_runner_countdown_and_stopwatch(self) -> None:
        self.assertEqual(format_mmss(65), "01:05")
        ble = C.BleController()
        tr = TimerRunner(ble)
        st = tr.start(mode="countdown", seconds=10, color="#38bdf8")
        self.assertTrue(st["running"])
        self.assertEqual(st["display"], "00:10")
        fs = tr.render_current_frame()
        self.assertEqual(fs.frames[0].size, (64, 16))
        self.assertFalse(tr.pause()["running"])
        rst = tr.reset(seconds=25)
        self.assertEqual(rst["display"], "00:25")

    def test_scene_player_lifecycle(self) -> None:
        ble = C.BleController()
        sp = ScenePlayer(ble)
        with self.assertRaises(ValueError):
            sp.play([])
        st = sp.play([{"type": "text", "label": "Hi", "duration": 2, "params": {"text": "Hi"}}], loop=False)
        self.assertTrue(st["playing"])
        self.assertEqual(st["count"], 1)
        self.assertFalse(sp.stop()["playing"])

    def test_studio_flask_endpoints(self) -> None:
        client = web_app.app.test_client()
        self.assertEqual(client.get("/api/presets").status_code, 200)
        thumb = client.get("/api/preset/pacman/thumb.gif")
        self.assertEqual(thumb.status_code, 200)
        self.assertEqual(thumb.mimetype, "image/gif")
        self.assertTrue(thumb.data.startswith(b"GIF8"))
        prev = client.post("/api/preview/preset", json={"preset_id": "rainbow", "speed": 50})
        self.assertEqual(prev.status_code, 200)
        self.assertGreater(len(prev.get_json()["frames"]), 1)

        with patch.object(web_app, "_auto_connect_if_needed"), \
             patch.object(web_app.ble, "show_animation") as m_anim:
            res = client.post("/api/animation", json={"frames": [[[[255, 0, 0]]], [[[0, 255, 0]]]], "speed": 50, "bounce": True})
            self.assertEqual(res.status_code, 200)
            m_anim.assert_called_once()

        self.assertEqual(client.post("/api/timer/start", json={"mode": "countdown", "seconds": 15}).status_code, 200)
        self.assertEqual(client.get("/api/timer/status").status_code, 200)
        self.assertEqual(client.post("/api/timer/pause").status_code, 200)
        self.assertEqual(client.post("/api/timer/reset", json={"seconds": 30}).status_code, 200)

        self.assertEqual(client.post("/api/scene/play", json={"items": [{"type": "preset", "label": "Fire", "duration": 2, "params": {"preset_id": "fire"}}]}).status_code, 200)
        self.assertEqual(client.get("/api/scene/status").status_code, 200)
        self.assertEqual(client.post("/api/scene/stop").status_code, 200)


class TestWidgetsScoreboardAudioAndAlerts(unittest.TestCase):
    def test_font_styles_render_cleanly(self) -> None:
        for style in ("pixel", "bold", "smooth"):
            req = C.TextRequest(text="HI!", width=64, height=16, font_style=style)
            fs = C.StaticTextEffect().render(req)
            self.assertEqual(fs.frames[0].size, (64, 16))

    def test_scoreboard_and_spectrum_renderers(self) -> None:
        sb = C.render_scoreboard_frame(4, 2, 64, 16)
        self.assertEqual(sb.frames[0].size, (64, 16))
        sp = C.render_spectrum_frame([0.1, 0.5, 0.9, 0.3] * 4, 64, 16)
        self.assertEqual(sp.frames[0].size, (64, 16))

    def test_sysmon_pomodoro_and_notifier(self) -> None:
        ble = C.BleController()
        fs_sm = render_sysmon_frame(42, 68, 64, 16)
        self.assertEqual(fs_sm.frames[0].size, (64, 16))

        sm = SystemMonitorRunner(ble)
        st = sm.start()
        self.assertTrue(st["running"])
        self.assertFalse(sm.stop()["running"])

        pomo = PomodoroRunner(ble)
        pst = pomo.start(work_min=20, break_min=5)
        self.assertTrue(pst["running"])
        self.assertEqual(pst["phase"], "focus")
        self.assertEqual(pomo.render_current_frame().frames[0].size, (64, 16))
        self.assertFalse(pomo.pause()["running"])
        self.assertEqual(pomo.reset(work_min=25)["display"], "25:00")

        nm = NotificationManager(ble)
        started = []
        fs_n = nm.notify("TEST ALERT", duration=5.0, on_start=lambda: started.append(True))
        self.assertEqual(started, [True])
        self.assertGreaterEqual(len(fs_n.frames), 1)
        if nm._timer:
            nm._timer.cancel()

    def test_widget_and_export_flask_endpoints(self) -> None:
        client = web_app.app.test_client()
        # Export GIF
        exp = client.post("/api/animation/export", json={"frames": [[[[255, 0, 0]]], [[[0, 255, 0]]]], "speed": 50})
        self.assertEqual(exp.status_code, 200)
        self.assertEqual(exp.mimetype, "image/gif")
        self.assertTrue(exp.data.startswith(b"GIF8"))

        # Scoreboard & Audio
        self.assertEqual(client.post("/api/preview/scoreboard", json={"left": 3, "right": 5}).status_code, 200)
        self.assertEqual(client.post("/api/audio-frame", json={"bars": [0.2, 0.8, 0.5, 0.9]}).status_code, 200)

        # SysMon & Pomodoro
        self.assertEqual(client.post("/api/widget/sysmon/start").status_code, 200)
        self.assertEqual(client.get("/api/widget/sysmon/status").status_code, 200)
        self.assertEqual(client.post("/api/widget/sysmon/stop").status_code, 200)

        self.assertEqual(client.post("/api/widget/pomodoro/start", json={"work_min": 25, "break_min": 5}).status_code, 200)
        self.assertEqual(client.get("/api/widget/pomodoro/status").status_code, 200)
        self.assertEqual(client.post("/api/widget/pomodoro/pause").status_code, 200)
        self.assertEqual(client.post("/api/widget/pomodoro/reset").status_code, 200)

        # Weather (mocked network) & Notify
        with patch.object(web_app, "fetch_weather_text", return_value="Seattle: +58F Clear"):
            wres = client.post("/api/widget/weather", json={"city": "Seattle", "send": False})
            self.assertEqual(wres.status_code, 200)
            self.assertEqual(wres.get_json()["weather"], "Seattle: +58F Clear")

        nres = client.post("/api/notify", json={"text": "HELLO!", "duration": 2})
        self.assertEqual(nres.status_code, 200)
        if web_app.notifier._timer:
            web_app.notifier._timer.cancel()

        with patch.object(web_app, "_auto_connect_if_needed"), \
             patch.object(web_app.ble, "resume_carousel", return_value=3):
            cres = client.post("/api/carousel/resume")
            self.assertEqual(cres.status_code, 200)
            self.assertEqual(cres.get_json()["items"], 3)

    def test_new_mcp_widget_tools(self) -> None:
        with patch.object(mcp_server, "_ensure_connected"), \
             patch.object(mcp_server.ble, "show_scoreboard") as m_sb, \
             patch.object(mcp_server.ble, "resume_carousel", return_value=2), \
             patch.object(mcp_server.ble, "show_text") as m_txt, \
             patch.object(mcp_server, "fetch_weather_text", return_value="Seattle: +60F Sunny"):
            self.assertTrue(mcp_server.set_scoreboard(5, 3)["ok"])
            self.assertEqual(mcp_server.resume_onboard_carousel()["items"], 2)
            self.assertTrue(mcp_server.show_weather("Seattle")["ok"])
            self.assertTrue(mcp_server.start_pomodoro(25, 5)["running"])
            self.assertFalse(mcp_server.stop_pomodoro()["running"])
            self.assertTrue(mcp_server.start_sysmon()["running"])
            self.assertFalse(mcp_server.stop_sysmon()["running"])
            self.assertTrue(mcp_server.notify("PING", duration=2)["ok"])
            if mcp_server.notifier._timer:
                mcp_server.notifier._timer.cancel()
            m_sb.assert_called_once()
            m_txt.assert_called_once()

    def test_global_dim_auto_animate_and_local_sprite_library(self) -> None:
        # Global dim scales output pixels
        white = Image.new("RGB", (64, 16), (200, 100, 50))
        fs = C.DisplayFrameSet(frames=[white])
        dim_png = fs.to_png_bytes(orientation=0, dim=0.25)
        px = Image.open(io.BytesIO(dim_png)).convert("RGB").getpixel((0, 0))
        self.assertEqual(px, (50, 25, 12))

        self.assertEqual(mcp_server.set_dim(30)["dim"], 30)
        mcp_server.set_dim(100)

        # Auto-animate all 7 styles
        sample_grid = [[[0, 120, 255] if x > 32 else [240, 220, 160] for x in range(64)] for _ in range(16)]
        for style in ("wave", "shimmer", "bounce", "scroll_left", "scroll_right", "pulse", "snow"):
            frames = C.auto_animate_grid(sample_grid, style, 64, 16, num_frames=8)
            self.assertEqual(len(frames), 8)
            self.assertEqual(len(frames[0]), 16)
            self.assertEqual(len(frames[0][0]), 64)

        # Flask endpoints: /api/dim, /api/animation/auto, /api/sprites CRUD, lan_url in /api/status
        client = web_app.app.test_client()
        st = client.get("/api/status").get_json()
        self.assertIn("lan_url", st)
        self.assertIn("dim", st)

        self.assertEqual(client.post("/api/dim", json={"percent": 40}).get_json()["dim"], 40)
        client.post("/api/dim", json={"percent": 100})

        ares = client.post("/api/animation/auto", json={"grid": sample_grid, "style": "wave", "frames": 8})
        self.assertEqual(ares.status_code, 200)
        self.assertEqual(len(ares.get_json()["frames"]), 8)

        sres = client.post("/api/sprites", json={"name": "unit_test_beach", "frames": [sample_grid, sample_grid]})
        self.assertEqual(sres.status_code, 200)
        sprites_list = client.get("/api/sprites").get_json()["sprites"]
        names = [s["name"] for s in sprites_list]
        self.assertIn("unit_test_beach", names)
        tres = client.get("/api/sprites/unit_test_beach/thumb.gif")
        self.assertEqual(tres.status_code, 200)
        self.assertEqual(tres.mimetype, "image/gif")
        self.assertTrue(tres.data.startswith(b"GIF8"))
        with patch.object(web_app, "_auto_connect_if_needed"), \
             patch.object(web_app.ble, "run", return_value=None):
            send_res = client.post("/api/sprites/unit_test_beach/send", json={})
            self.assertEqual(send_res.status_code, 200)
            self.assertTrue(send_res.get_json()["ok"])
            self.assertIn("preview", send_res.get_json())
        gres = client.get("/api/sprites/unit_test_beach")
        self.assertEqual(gres.status_code, 200)
        self.assertEqual(len(gres.get_json()["frames"]), 2)
        dres = client.delete("/api/sprites/unit_test_beach")
        self.assertEqual(dres.status_code, 200)

    def test_ai_animator_sandbox_and_endpoint(self) -> None:
        img = Image.new("RGB", (64, 16), (0, 0, 0))
        img.putpixel((10, 5), (255, 80, 160))
        self.assertIn("rgb(", ai_animator.summarize_drawing(img))

        good_code = (
            "```python\n"
            "def render_frame(base_img, t, num_frames, w, h):\n"
            "    out = base_img.copy()\n"
            "    out.putpixel((t % w, 0), (0, 255, 100))\n"
            "    return out\n"
            "```"
        )
        extracted = ai_animator.extract_python_code(good_code)
        frames = ai_animator.execute_frame_script(extracted, img, 64, 16, num_frames=4)
        self.assertEqual(len(frames), 4)
        self.assertEqual(frames[2][0][2], [0, 255, 100])

        # Sandbox blocks imports
        with self.assertRaises(ValueError):
            ai_animator.execute_frame_script("import os\ndef render_frame(b,t,n,w,h): return b", img, 64, 16, 2)

        client = web_app.app.test_client()
        # Google Antigravity CLI is #1 default
        with patch.object(ai_animator, "call_antigravity_cli", return_value=good_code):
            res = client.post("/api/animation/ai", json={"prompt": "sparkle", "mode": "generate", "frames": 4})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["provider"], "google-antigravity")
            self.assertEqual(len(res.get_json()["frames"]), 4)

        # Refine mode passes previous_code and previous_prompts in prompt
        captured = {}
        def _fake_agy(prompt: str) -> str:
            captured["prompt"] = prompt
            return good_code

        with patch.object(ai_animator, "call_antigravity_cli", side_effect=_fake_agy):
            res_ref = client.post(
                "/api/animation/ai",
                json={
                    "prompt": "keep the black rings around the eyes",
                    "mode": "refine",
                    "previous_code": extracted,
                    "previous_prompts": ["animate the squid swimming"],
                    "frames": 4,
                },
            )
            self.assertEqual(res_ref.status_code, 200)
            self.assertIn("Previous working Python code", captured["prompt"])
            self.assertIn("animate the squid swimming", captured["prompt"])
            self.assertIn("keep the black rings around the eyes", captured["prompt"])

        # Multi-frame sequence editing passes each frame t as base_img
        f0 = [[[255, 0, 0] for _ in range(64)] for _ in range(16)]
        f1 = [[[0, 0, 255] for _ in range(64)] for _ in range(16)]
        with patch.object(ai_animator, "call_antigravity_cli", return_value=good_code):
            res_seq = client.post(
                "/api/animation/ai",
                json={"prompt": "add sparkles", "mode": "animate", "base_frames": [f0, f1], "frames": 2},
            )
            self.assertEqual(res_seq.status_code, 200)
            out_frames = res_seq.get_json()["frames"]
            self.assertEqual(len(out_frames), 2)
            # Pixel (5,5) preserves frame 0 red and frame 1 blue while (t,0) got green sparkle
            self.assertEqual(out_frames[0][5][5], [255, 0, 0])
            self.assertEqual(out_frames[1][5][5], [0, 0, 255])
            self.assertEqual(out_frames[1][0][1], [0, 255, 100])

        # Comb-gap auto-healer repairs striped glitch frame without altering clean frames
        solid = [[[220, 40, 60] if 10 <= x <= 30 and 4 <= y <= 11 else [5, 12, 30] for x in range(64)] for y in range(16)]
        glitched = [[[5, 12, 30] if (10 <= x <= 30 and x % 2 == 1) else solid[y][x] for x in range(64)] for y in range(16)]
        healed = ai_animator._repair_comb_gaps([glitched, [r[:] for r in solid], [r[:] for r in solid], [r[:] for r in solid]])
        self.assertEqual(healed[0][7][15], [220, 40, 60])

        # Auto-fallback Google -> Claude Haiku
        with patch.object(ai_animator, "call_antigravity_cli", side_effect=RuntimeError("auth")), \
             patch.object(ai_animator, "call_claude_cli", return_value=good_code):
            res_fb = client.post("/api/animation/ai", json={"prompt": "sparkle", "mode": "generate", "frames": 4})
            self.assertEqual(res_fb.status_code, 200)
            self.assertEqual(res_fb.get_json()["provider"], "claude-haiku")

        # Auto-fallback Google -> Claude -> Gemini API -> Ollama -> Script when all LLMs fail
        sample_grid = [[[56, 189, 248] for _ in range(64)] for _ in range(16)]
        with patch.object(ai_animator, "call_antigravity_cli", side_effect=RuntimeError("auth")), \
             patch.object(ai_animator, "call_claude_cli", side_effect=RuntimeError("quota")), \
             patch.object(ai_animator, "call_gemini_api", side_effect=RuntimeError("no key")), \
             patch.object(ai_animator, "call_ollama", side_effect=RuntimeError("offline")):
            res2 = client.post("/api/animation/ai", json={"prompt": "ocean waves", "mode": "animate", "grid": sample_grid, "frames": 6})
            self.assertEqual(res2.status_code, 200)
            self.assertIn("script-fallback", res2.get_json()["provider"])
            self.assertEqual(len(res2.get_json()["frames"]), 6)

    def test_remote_listener_dedup_and_mappings_endpoints(self) -> None:
        from runners import RemoteListener
        from pixeljoy import protocol as P

        dispatched = []
        rl = RemoteListener(web_app.ble, lambda k, t: dispatched.append((k, t)))
        rl.set_mappings({"button_1": "sprite:Whale_vs_Squid", "sign_baby": "preset:matrix"})
        # Simulate LZ remote BLE advert: seq=7, id=2 bytes, key=0x0D (button_1)
        adv = {P.REMOTE_COMPANY_ID: bytes([7, 0x11, 0x22, 0x0D, 0, 0, 0, 0])}
        self.assertTrue(rl.handle_advert(P.REMOTE_LOCAL_NAME, adv, "AA:BB:CC:DD:EE:FF"))
        # Duplicate burst with same seq is deduplicated
        self.assertFalse(rl.handle_advert(P.REMOTE_LOCAL_NAME, adv, "AA:BB:CC:DD:EE:FF"))
        self.assertEqual(rl.status()["last_press"]["key"], "button_1")

        client = web_app.app.test_client()
        st = client.get("/api/remote/listener")
        self.assertEqual(st.status_code, 200)
        self.assertIn("keys", st.get_json())
        with patch.object(web_app, "_save_remote_map"):
            mp = client.post("/api/remote/mappings", json={"mappings": {"button_1": "preset:rainbow"}})
            self.assertEqual(mp.status_code, 200)
            self.assertEqual(mp.get_json()["mappings"]["button_1"], "preset:rainbow")


if __name__ == "__main__":
    unittest.main()
