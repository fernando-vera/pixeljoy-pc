"""MCP server for controlling PixelJoy BLE LED matrix panels (e.g., P0AE_64*16)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from controller import BleController, parse_hex_color
from presets import PresetEffectFactory
from runners import ScenePlayer, TimerRunner
from widgets import NotificationManager, PomodoroRunner, SystemMonitorRunner, fetch_weather_text

mcp = MCPServer("pixeljoy-pc")
ble = BleController()
timer_runner = TimerRunner(ble)
scene_player = ScenePlayer(ble)
sysmon_runner = SystemMonitorRunner(ble)
pomodoro_runner = PomodoroRunner(ble)
notifier = NotificationManager(ble)


def _ensure_connected() -> None:
    if not ble.connected:
        ble.connect("")


@mcp.tool()
def scan_panels(show_all: bool = False) -> list[dict[str, Any]]:
    """Scan for nearby PixelJoy BLE LED matrix panels."""
    return ble.scan(show_all=show_all)


@mcp.tool()
def connect_panel(address: str = "") -> dict[str, Any]:
    """Connect to a PixelJoy panel by BLE address, or auto-connect to the first panel found."""
    return ble.connect(address)


@mcp.tool()
def disconnect_panel() -> dict[str, Any]:
    """Disconnect from the currently connected PixelJoy panel."""
    timer_runner.pause()
    scene_player.stop()
    ble.disconnect()
    return {"ok": True, "connected": False}


@mcp.tool()
def panel_status() -> dict[str, Any]:
    """Get current BLE connection status, orientation, timer, scene, and firmware info."""
    return {**ble.status(), "timer": timer_runner.status(), "scene": scene_player.status()}


@mcp.tool()
def set_orientation(degrees: int) -> dict[str, Any]:
    """Set screen orientation (0, 90, 180, or 270 degrees clockwise for what is 'up')."""
    deg = ble.set_orientation(degrees)
    lw, lh = ble.logical_size()
    return {"ok": True, "orientation": deg, "logical_width": lw, "logical_height": lh}


@mcp.tool()
def set_power(on: bool) -> dict[str, Any]:
    """Turn the LED matrix screen on or off."""
    _ensure_connected()
    ble.power(on)
    return {"ok": True, "power": on}


@mcp.tool()
def set_brightness(level: int) -> dict[str, Any]:
    """Set panel hardware brightness from 1 (dimmest) to 100 (brightest)."""
    _ensure_connected()
    clamped = max(1, min(100, level))
    ble.brightness(clamped)
    return {"ok": True, "brightness": clamped}


@mcp.tool()
def set_dim(percent: int) -> dict[str, Any]:
    """Set global software dimmer (5-100%) applied to all rendered frames (goes dimmer than HW 1%)."""
    pct = ble.set_dim(percent)
    return {"ok": True, "dim": pct}


@mcp.tool()
def display_text(
    text: str,
    color: str = "#00ff88",
    bg_color: str = "#000000",
    font_size: int = 11,
    auto_fit: bool = True,
    scroll: bool = False,
    direction: str = "left",
    speed: int = 40,
) -> dict[str, Any]:
    """Display text on the LED matrix (static with auto-fit/word-wrap, or scrolling left/right/up/down)."""
    _ensure_connected()
    timer_runner.pause()
    scene_player.stop()
    fg = parse_hex_color(color, (0, 255, 136))
    bg = parse_hex_color(bg_color, (0, 0, 0))
    dir_map = {"left": 1, "right": 2, "up": 3, "down": 4, "snow": 5}
    mode = dir_map.get(direction.lower(), 1) if scroll else 0
    ble.show_text(
        text=text,
        color=fg,
        bg_color=bg,
        font_mode=mode,
        speed=max(0, min(100, speed)),
        font_size=font_size,
        auto_fit=auto_fit,
    )
    return {"ok": True, "text": text, "scroll": scroll, "direction": direction, "auto_fit": auto_fit}


@mcp.tool()
def draw_pixels(pixels: list[list[list[int]]]) -> dict[str, Any]:
    """Draw a 2D pixel grid [row][col] = [r, g, b] (e.g., 16 rows x 64 cols) on the panel."""
    _ensure_connected()
    timer_runner.pause()
    scene_player.stop()
    ble.show_pixels(pixels)
    return {"ok": True, "rows": len(pixels)}


@mcp.tool()
def set_clock(
    style: int = 0,
    h24: bool = True,
    show_date: bool = False,
    color: str = "#38bdf8",
) -> dict[str, Any]:
    """Switch the panel to built-in clock mode (style 0-9)."""
    _ensure_connected()
    timer_runner.pause()
    scene_player.stop()
    clamped_style = max(0, min(9, style))
    ble.show_clock(
        style=clamped_style,
        h24=h24,
        date=show_date,
        color=parse_hex_color(color, (56, 189, 248)),
    )
    return {"ok": True, "style": clamped_style}


@mcp.tool()
def list_presets() -> list[dict[str, str]]:
    """List all built-in procedural preset animations."""
    return PresetEffectFactory.list_presets()


@mcp.tool()
def play_preset(preset_id: str = "matrix", speed: int = 50) -> dict[str, Any]:
    """Play a built-in preset animation (matrix, rainbow, fire, starfield, equalizer, heartbeat, eyes)."""
    _ensure_connected()
    timer_runner.pause()
    scene_player.stop()
    lw, lh = ble.logical_size()
    fs = PresetEffectFactory.get(preset_id).render(lw, lh, speed=speed)
    ble.run(ble._send_frame_set(fs, colors=64), timeout=30.0)
    return {"ok": True, "preset_id": preset_id}


@mcp.tool()
def start_timer(mode: str = "countdown", seconds: int = 60, color: str = "#38bdf8") -> dict[str, Any]:
    """Start a live Countdown Timer ('countdown') or Stopwatch ('stopwatch') on the panel."""
    _ensure_connected()
    scene_player.stop()
    return {"ok": True, **timer_runner.start(mode=mode, seconds=seconds, color=color)}


@mcp.tool()
def stop_timer() -> dict[str, Any]:
    """Pause/stop the active timer or stopwatch."""
    return {"ok": True, **timer_runner.pause()}


@mcp.tool()
def play_scene(items: list[dict[str, Any]], loop: bool = True) -> dict[str, Any]:
    """Play a sequence of mixed display items (text, pixels, animation, preset, clock) with durations."""
    _ensure_connected()
    timer_runner.pause()
    return {"ok": True, **scene_player.play(items, loop=loop)}


@mcp.tool()
def stop_scene() -> dict[str, Any]:
    """Stop the currently playing scene playlist."""
    return {"ok": True, **scene_player.stop()}


@mcp.tool()
def notify(text: str, color: str = "#ffcc00", duration: float = 8.0, scroll: bool = True) -> dict[str, Any]:
    """Flash a temporary alert message on the panel for `duration` seconds."""
    _ensure_connected()
    notifier.notify(text, color=color, duration=duration, scroll=scroll)
    return {"ok": True, "text": text, "duration": duration}


@mcp.tool()
def set_scoreboard(
    left_score: int,
    right_score: int,
    left_color: str = "#38bdf8",
    right_color: str = "#ff4da6",
) -> dict[str, Any]:
    """Display a 2-team scoreboard (e.g., 04 - 02) on the panel."""
    _ensure_connected()
    ble.show_scoreboard(
        left_score,
        right_score,
        parse_hex_color(left_color, (56, 189, 248)),
        parse_hex_color(right_color, (255, 77, 166)),
    )
    return {"ok": True, "left": left_score, "right": right_score}


@mcp.tool()
def resume_onboard_carousel() -> dict[str, Any]:
    """Resume the panel's onboard saved flash carousel."""
    _ensure_connected()
    count = ble.resume_carousel()
    return {"ok": True, "items": count}


@mcp.tool()
def start_pomodoro(work_min: int = 25, break_min: int = 5) -> dict[str, Any]:
    """Start a Pomodoro focus/break cycle on the panel."""
    _ensure_connected()
    return {"ok": True, **pomodoro_runner.start(work_min=work_min, break_min=break_min)}


@mcp.tool()
def stop_pomodoro() -> dict[str, Any]:
    """Pause the Pomodoro timer."""
    return {"ok": True, **pomodoro_runner.pause()}


@mcp.tool()
def start_sysmon() -> dict[str, Any]:
    """Start the live PC CPU & RAM system monitor on the panel."""
    _ensure_connected()
    return {"ok": True, **sysmon_runner.start()}


@mcp.tool()
def stop_sysmon() -> dict[str, Any]:
    """Stop the live PC CPU & RAM system monitor."""
    return {"ok": True, **sysmon_runner.stop()}


@mcp.tool()
def show_weather(city: str = "Seattle", color: str = "#38bdf8") -> dict[str, Any]:
    """Fetch live weather for `city` and scroll it on the panel."""
    _ensure_connected()
    weather = fetch_weather_text(city)
    ble.show_text(weather, parse_hex_color(color, (56, 189, 248)), None, font_mode=1, speed=40, auto_fit=True)
    return {"ok": True, "weather": weather}


if __name__ == "__main__":
    mcp.run()
