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

import app as web_app
import controller as C
import mcp_server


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
        with patch.object(web_app.ble, "power") as m_power, \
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
        with patch.object(web_app.ble, "show_pan_gif") as m_pan:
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


if __name__ == "__main__":
    unittest.main()
