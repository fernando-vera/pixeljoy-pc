# PixelJoy PC Controller & MCP Server

PC web controller and Model Context Protocol (MCP) server for PixelJoy BLE LED matrix panels (such as `P0AE_64*16`).

## Setup

```powershell
pip install -r requirements.txt
```

> Make sure your panel is powered (5V/2A USB adapter recommended) and close the PixelJoy phone app so it isn't holding the BLE connection.

## 1. Web UI

```powershell
python app.py
```

Opens `http://127.0.0.1:5055` with BLE scan/connect, power/brightness controls, clock mode, text sender, live `64×16` pixel canvas, and image/GIF upload.

## 2. MCP Server (for LLMs)

Run directly over `stdio`:

```powershell
python mcp_server.py
```

Example MCP client config (Claude Desktop / Cursor / Antigravity):

```json
{
  "mcpServers": {
    "pixeljoy": {
      "command": "python",
      "args": ["C:\\AndroidDev\\pixeljoy-pc\\mcp_server.py"]
    }
  }
}
```

### Available MCP Tools
* `scan_panels(show_all=False)`
* `connect_panel(address="")`
* `disconnect_panel()`
* `panel_status()`
* `set_power(on)`
* `set_brightness(level)`
* `display_text(text, color="#00ff88", bg_color="#000000", font_size=11, scroll=False, speed=20)`
* `draw_pixels(pixels)`
* `set_clock(style=0, h24=True, show_date=False, color="#38bdf8")`
