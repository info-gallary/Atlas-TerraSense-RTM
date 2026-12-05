# Atlas TerraSense Planning Intelligence

TerraSense is Atlas's planning intelligence MCP tool. Its first workflow combines an interactive elevation workspace with a local MCP server to compare candidate sites and prepare briefs for civilian field surveys and environmental monitoring. It reuses the QGIS plugin's Horn slope and aspect, grid geometry, and moving-window elevation standard deviation. The application runs without QGIS.

## Run locally

From the repository root, use Python 3.11 or newer.

```powershell
python -m pip install -r terrasense/requirements.txt
python -m terrasense.app
```

Open [TerraSense](http://127.0.0.1:8765/). The app starts its own MCP client and server over stdio. The bundled Ladakh Highlands dataset is synthetic and covers 225 km² at 25 m resolution.

To use another port, pass `--port 8800` or set `TERRASENSE_PORT`. The app only listens on `127.0.0.1`, so it is not reachable from other computers.

- Switch among relief, elevation, slope, roughness, and screening. The screening layer highlights terrain within the limits of the current brief. Drag to pan in 2D and to rotate in 3D.
- Select a site or click anywhere on the 2D map to inspect the underlying raster cell.
- **Place a site** adds your own candidate site where you click, up to eight in total. Each site is screened straight away and can be removed with ×. **Back to reference sites** restores the three fixed sites.
- **Draw transect** samples a straight line between two points. Hover the profile to read the distance and elevation at any point.
- Set the survey objective and the slope and roughness limits to generate a brief. Changing a limit re-screens the sites. The brief lists every candidate site and the share of analyzed terrain within both limits. **Report** downloads it as a readable Markdown file; **JSON** downloads the full evidence with source metadata and method notes.
- Under each brief, the **evidence trail** lists the MCP tool calls the brief was built from, with their inputs and run times. TerraSense drafts the recommendation; the decision stays with you after field checks.
- **MCP Tools** in the sidebar counts the tool calls made this session. It has three tabs: **Tools** shows the server's catalogue, **Activity** is a live log of every call the workspace makes (also available as JSON at `/api/activity`), and **Connect an agent** gives the client configuration from [Connect an MCP client](#connect-an-mcp-client).
- **API key** optionally enables an OpenAI interpretation. Enter your own OpenAI key. The application uses the key for the current page session and sends it to OpenAI only when generating a brief. The request includes the objective, thresholds, and summarized terrain evidence. It omits the raster, coordinates and API credentials from MCP calls. Opening a new tab or reloading clears the key. The local MCP brief remains available if the provider request fails.

Reference sites are fixed raster positions provided for comparison. Screening evaluates their raster cells and measures the area within the specified limits. Field checks establish access, permissions, and actual ground conditions.

## Use your own elevation model

Point `TERRASENSE_DEM_DIR` to a folder of north-up GeoTIFFs before launching the application or server. Choose a raster from the dataset selector after startup.

```powershell
$env:TERRASENSE_DEM_DIR = 'C:/data/elevation'
python -m terrasense.app
```

TerraSense reads band 1 of a projected raster with metre units, assumes elevations are in metres, applies band scale and offset, and preserves NoData. Raster dimensions must be at least 5 × 5 and contain up to 4 million cells.

## Connect an MCP client

Launch the server independently from the repository root with `python -m terrasense.mcp_server`. The following example uses a Windows Python environment and an MCP client that supports `cwd` in its stdio configuration. Substitute your local paths.

```json
{
  "mcpServers": {
    "terrasense": {
      "command": "C:/path/to/python.exe",
      "args": ["-m", "terrasense.mcp_server"],
      "cwd": "C:/path/to/Jainesh-QGIS"
    }
  }
}
```

Clients that do not support `cwd` can set `PYTHONPATH` to the repository root in the server environment. Start with `list_terrain_datasets` and pass the returned dataset ID to subsequent tools.

| MCP tool | Output |
| --- | --- |
| `list_terrain_datasets` | Dataset IDs, names, and synthetic-data flag |
| `describe_terrain` | Source, CRS, resolution, area, coverage, and terrain statistics |
| `inspect_terrain_point` | Elevation, slope, aspect, roughness, and coordinates |
| `sample_elevation_profile` | Elevation samples and distance along a transect |
| `screen_survey_sites` | Up to eight candidate sites (or the three reference sites) compared against two limits, plus the qualifying area and method |
| `render_terrain_layer` | Relief, terrain derivatives, or screening as a base64-encoded PNG with a legend |
| `sample_terrain_mesh` | Elevation samples for rendering 3D terrain |

Map input coordinates range from 0 to 1. The origin is the upper-left raster edge. Increasing x moves east and increasing y moves south.

## Tests

With the requirements installed, run `python -m pytest tests/test_terrasense.py` from the repository root. The tests start the real MCP server. When the plugin's test runner (`scripts\run_tests.bat`) uses QGIS's Python, which usually lacks these packages, the TerraSense tests are skipped rather than failing.

## Licence

TerraSense is not open source. All rights are reserved, and using, copying, modifying, hosting or redistributing it needs written permission from the authors. See [LICENSE](../LICENSE) for the terms and contacts.
