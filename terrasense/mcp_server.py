"""Atlas TerraSense MCP server. Run with python -m terrasense.mcp_server."""

from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import terrain

server = FastMCP("Atlas TerraSense Planning Intelligence", instructions=(
    "Planning intelligence for civilian field surveys and environmental monitoring. "
    "Use the read-only terrain tools to assess evidence and compare candidate sites. "
    "Coordinates x and y are fractions of raster width and height measured from the upper left. "
    "List datasets first. Values describe elevation screening and require field validation."
))
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
Fraction = Annotated[float, Field(ge=0, le=1)]
Slope = Annotated[float, Field(ge=0, le=90)]
Roughness = Annotated[float, Field(ge=0, le=1000)]
Layer = Literal["relief", "elevation", "slope", "roughness", "screening"]


class SiteInput(BaseModel):
    """A candidate site: a short label and its position as map fractions."""

    name: Annotated[str, Field(min_length=1, max_length=40)]
    x: Fraction
    y: Fraction


Sites = Annotated[list[SiteInput], Field(min_length=1, max_length=terrain.MAX_SITES)]


@server.tool(title="Dataset catalog", annotations=READ_ONLY, structured_output=True)
def list_terrain_datasets() -> dict[str, Any]:
    """Return the bundled demo and configured local elevation rasters."""
    return {"datasets": terrain.catalog()}


@server.tool(title="Terrain overview", annotations=READ_ONLY, structured_output=True)
def describe_terrain(dataset: str = terrain.DEMO) -> dict[str, Any]:
    """Report elevation range, raster geometry, slope, coverage, and source."""
    return terrain.overview(dataset)


@server.tool(title="Point inspection", annotations=READ_ONLY, structured_output=True)
def inspect_terrain_point(x: Fraction, y: Fraction, dataset: str = terrain.DEMO) -> dict[str, Any]:
    """Read the elevation, slope, compass aspect, and roughness at one map point."""
    return terrain.inspect(terrain.get_terrain(dataset), x, y)


@server.tool(title="Elevation profile", annotations=READ_ONLY, structured_output=True)
def sample_elevation_profile(
    start: tuple[Fraction, Fraction], end: tuple[Fraction, Fraction],
    samples: Annotated[int, Field(ge=2, le=256)] = 96, dataset: str = terrain.DEMO,
) -> dict[str, Any]:
    """Sample elevation and distance along a straight terrain transect."""
    return terrain.profile(terrain.get_terrain(dataset), start, end, samples)


@server.tool(title="Survey site screening", annotations=READ_ONLY, structured_output=True)
def screen_survey_sites(
    slope_limit: Slope = 18, roughness_limit: Roughness = 15, dataset: str = terrain.DEMO,
    sites: Sites | None = None,
) -> dict[str, Any]:
    """Compare candidate sites and measure DEM area meeting two user-defined limits.

    Pass up to eight sites as map fractions; without them, three reference sites are compared.
    """
    chosen = [site.model_dump() for site in sites] if sites else None
    return terrain.screen(dataset, slope_limit, roughness_limit, chosen)


@server.tool(title="Terrain map layer", annotations=READ_ONLY, structured_output=True)
def render_terrain_layer(
    layer: Layer = "relief", dataset: str = terrain.DEMO,
    slope_limit: Slope = 18, roughness_limit: Roughness = 15,
) -> dict[str, Any]:
    """Return a PNG map with a legend. The screening layer uses both supplied limits."""
    return terrain.map_layer(terrain.get_terrain(dataset), layer, slope_limit, roughness_limit)


@server.tool(title="Perspective terrain mesh", annotations=READ_ONLY, structured_output=True)
def sample_terrain_mesh(dataset: str = terrain.DEMO) -> dict[str, Any]:
    """Return sampled elevation rows for a perspective terrain display."""
    return {"heights_m": terrain.terrain_mesh(terrain.get_terrain(dataset))}


if __name__ == "__main__":
    server.run(transport="stdio")
