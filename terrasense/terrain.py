"""Civil terrain screening using the QGIS plugin's numerical core."""

import base64
import io
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.warp import transform

from radar_terrain_masking.core.grid import Grid
from radar_terrain_masking.core.terrain import horn_gradient, local_std, slope_aspect

ROOT = Path(__file__).resolve().parents[1]
DEMO = "ladakh"
SITE_POSITIONS = ((.16, .35), (.48, .53), (.76, .71))
MAX_SITES = 8
SITE_IDS = "ABCDEFGH"


def reference_sites():
    """The three fixed comparison sites used when the caller supplies none."""
    return [{"name": f"Site {SITE_IDS[i]}", "x": x, "y": y} for i, (x, y) in enumerate(SITE_POSITIONS)]


def datasets():
    catalog = {DEMO: ("Ladakh Highlands", ROOT / "sample_data" / "dem.tif")}
    directory = os.environ.get("TERRASENSE_DEM_DIR")
    if directory:
        for path in sorted(Path(directory).glob("*")):
            if path.is_file() and path.suffix.lower() in {".tif", ".tiff"}:
                catalog[f"dem:{path.name}"] = (path.stem.replace("_", " "), path)
    return catalog


def catalog():
    return [{"id": key, "name": title, "synthetic": key == DEMO}
            for key, (title, _) in datasets().items()]


@dataclass(frozen=True)
class Terrain:
    name: str
    grid: Grid
    crs: object
    elevation: np.ndarray
    slope: np.ndarray
    aspect: np.ndarray
    roughness: np.ndarray


def get_terrain(dataset):
    entry = datasets().get(dataset)
    if entry is None:
        raise ValueError("Choose an elevation dataset from the catalog.")
    title, path = entry
    return read_terrain(title, path, path.stat().st_mtime_ns)


@lru_cache(maxsize=3)
def read_terrain(title, path, modified_ns):
    # modified_ns invalidates cached derivatives when a DEM changes on disk.
    with rasterio.open(path, driver="GTiff") as src:
        if not src.crs or not src.crs.is_projected or src.crs.linear_units_factor[1] != 1:
            raise ValueError("Use a projected GeoTIFF with horizontal units in metres.")
        if min(src.width, src.height) < 5 or src.width * src.height > 4_000_000:
            raise ValueError("Use a raster at least 5 × 5 cells and at most 4 million cells.")
        grid = Grid.from_geotransform(src.transform.to_gdal(), src.height, src.width)
        if grid.dx_m <= 0:
            raise ValueError("Use a north-up GeoTIFF with positive cell width.")
        heights = src.read(1, masked=True, out_dtype="float32").filled(np.nan)
        heights = heights * src.scales[0] + src.offsets[0]
        heights[~np.isfinite(heights)] = np.nan
        if not np.isfinite(heights).any():
            raise ValueError("The elevation band contains no valid cells.")
        crs = src.crs
    slope, aspect = slope_aspect(heights, grid.dx_m, grid.dy_m)
    return Terrain(title, grid, crs, heights, slope, aspect, local_std(heights))


def number(value, digits=1):
    return round(float(value), digits) if np.isfinite(value) else None


def inspect(terrain, x, y):
    grid = terrain.grid
    row = min(int(y * grid.rows), grid.rows - 1)
    col = min(int(x * grid.cols), grid.cols - 1)
    east, north = grid.cell_center(row, col)
    lon, lat = transform(terrain.crs, "EPSG:4326", [float(east)], [float(north)])
    return {
        "x": x, "y": y, "latitude": number(lat[0], 5), "longitude": number(lon[0], 5),
        "elevation_m": number(terrain.elevation[row, col]),
        "slope_deg": number(terrain.slope[row, col]),
        "aspect_deg": number(terrain.aspect[row, col]),
        "roughness_m": number(terrain.roughness[row, col]),
    }


def overview(dataset):
    terrain = get_terrain(dataset)
    grid = terrain.grid
    valid = np.isfinite(terrain.elevation)
    return {
        "id": dataset, "name": terrain.name, "synthetic": dataset == DEMO,
        "source": "Bundled synthetic QGIS DEM" if dataset == DEMO else "Local GeoTIFF, band 1",
        "crs": terrain.crs.to_string(), "columns": grid.cols, "rows": grid.rows,
        "width_km": number(grid.dx_m * grid.cols / 1000, 2),
        "height_km": number(grid.dy_m * grid.rows / 1000, 2),
        "area_km2": number(valid.sum() * grid.dx_m * grid.dy_m / 1e6, 2),
        "cell_m": [grid.dx_m, grid.dy_m],
        "coverage_pct": number(100 * valid.mean()),
        "min_m": number(np.nanmin(terrain.elevation)), "max_m": number(np.nanmax(terrain.elevation)),
        "mean_slope_deg": number(np.nanmean(terrain.slope)),
        "center": inspect(terrain, .5, .5),
    }


def profile(terrain, start, end, samples):
    grid = terrain.grid
    x, y = np.linspace(start, end, samples).T
    rows = np.minimum((y * grid.rows).astype(int), grid.rows - 1)
    cols = np.minimum((x * grid.cols).astype(int), grid.cols - 1)
    length = np.hypot((end[0] - start[0]) * grid.cols * grid.dx_m,
                      (end[1] - start[1]) * grid.rows * grid.dy_m)
    return {
        "start": start, "end": end, "distance_m": number(length),
        "samples": [{"distance_m": number(distance), "elevation_m": number(height)}
                    for distance, height in zip(np.linspace(0, length, samples),
                                                terrain.elevation[rows, cols])],
    }


def screening_masks(terrain, slope_limit, roughness_limit):
    valid = np.isfinite(terrain.slope) & np.isfinite(terrain.roughness)
    eligible = valid & (terrain.slope <= slope_limit) & (terrain.roughness <= roughness_limit)
    return valid, eligible


def screen(dataset, slope_limit, roughness_limit, sites=None):
    """Screen candidate sites against both limits and measure the qualifying area.

    ``sites`` is a list of ``{"name", "x", "y"}`` (map fractions); the three
    reference sites are used when it is empty or missing.
    """
    terrain = get_terrain(dataset)
    valid, eligible = screening_masks(terrain, slope_limit, roughness_limit)
    grid = terrain.grid
    candidates = list(sites or reference_sites())
    if len(candidates) > MAX_SITES:
        raise ValueError(f"Screen at most {MAX_SITES} sites at a time.")
    screened = []
    for index, candidate in enumerate(candidates):
        x, y = float(candidate["x"]), float(candidate["y"])
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("Site coordinates must be map fractions between 0 and 1.")
        site = inspect(terrain, x, y)
        row = min(int(y * grid.rows), grid.rows - 1)
        col = min(int(x * grid.cols), grid.cols - 1)
        status = "No data"
        if valid[row, col]:
            status = "Within limits" if eligible[row, col] else "Needs review"
        name = str(candidate.get("name") or f"Site {SITE_IDS[index]}").strip()[:40]
        screened.append({"id": SITE_IDS[index], "name": name, "status": status, **site})
    analysed = int(valid.sum())
    return {
        "slope_limit_deg": slope_limit, "roughness_limit_m": roughness_limit,
        "eligible_pct": number(100 * eligible.sum() / analysed) if analysed else None,
        "eligible_km2": number(eligible.sum() * grid.dx_m * grid.dy_m / 1e6, 2),
        "sites": screened,
        "method": "Horn slope and 5 × 5 elevation standard deviation from the QGIS numerical core.",
        "limitations": "Desktop screening only. Verify ground conditions, access, land permissions and weather in the field.",
    }


PALETTES = {
    "relief": ("142b31", "2b4d48", "536956", "8b8162", "c2af86", "e4d6b2"),
    "elevation": ("172b49", "204a68", "397f86", "74b5a3", "ccb982", "f4e6b7"),
    "slope": ("14263a", "244966", "367c86", "a8bb76", "e8a15a", "ef695b"),
    "roughness": ("17253a", "2d405e", "3c6c87", "66a9ae", "c3adb8", "f0b5c1"),
}


def png_result(rgb, legend, unit, palette):
    buffer = io.BytesIO()
    Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8)).save(buffer, format="PNG")
    return {"png": base64.b64encode(buffer.getvalue()).decode("ascii"),
            "legend": legend, "unit": unit, "palette": ["#" + value for value in palette]}


def map_layer(terrain, layer, slope_limit, roughness_limit):
    grid = terrain.grid
    stride = max(1, int(np.ceil(max(grid.shape) / 720)))
    z = terrain.elevation[::stride, ::stride]
    if layer == "screening":
        valid, eligible = screening_masks(terrain, slope_limit, roughness_limit)
        palette = ("865843", "63cbb7")
        colors = np.array([list(bytes.fromhex(color)) for color in palette])
        rgb = colors[eligible[::stride, ::stride].astype(np.int8)]
        rgb[~valid[::stride, ::stride]] = (12, 23, 34)
        return png_result(rgb, ["Review", "Within limits"], "", palette)
    values = {"relief": z, "elevation": z, "slope": terrain.slope[::stride, ::stride],
              "roughness": terrain.roughness[::stride, ::stride]}[layer]
    if not np.isfinite(values).any():
        return png_result(np.full((*z.shape, 3), (12, 23, 34)),
                          [None, None], "", PALETTES[layer])
    valid = np.isfinite(values)
    low, high = np.nanpercentile(values, [1, 99])
    scale = np.clip((np.where(valid, values, low) - low) / max(high - low, .01), 0, 1)
    colors = np.array([list(bytes.fromhex(color)) for color in PALETTES[layer]])
    stops = np.linspace(0, 1, len(colors))
    rgb = np.stack([np.interp(scale, stops, channel) for channel in colors.T], axis=-1)
    gx, gy = horn_gradient(z, grid.dx_m * stride, grid.dy_m * stride)
    shade = (.66 + .48 * gx - .47 * gy) / np.sqrt(1 + gx * gx + gy * gy)
    rgb *= np.clip(.58 + .71 * shade, .43, 1.23)[..., None]
    rgb[~valid] = (12, 23, 34)
    units = {"relief": "m", "elevation": "m", "slope": "°", "roughness": "m"}
    return png_result(rgb, [number(low), number(high)], units[layer], PALETTES[layer])


def terrain_mesh(terrain):
    # Sample exact grid positions for the browser's perspective terrain view.
    grid = terrain.grid
    rows = np.linspace(0, grid.rows - 1, min(75, grid.rows)).astype(int)
    cols = np.linspace(0, grid.cols - 1, min(90, grid.cols)).astype(int)
    heights = terrain.elevation[np.ix_(rows, cols)]
    return [[number(height) for height in row] for row in heights]
