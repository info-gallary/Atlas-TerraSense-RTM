"""Local TerraSense application and MCP client."""

import asyncio
import base64
import itertools
import json
import os
import sys
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from openai import APIError, AsyncOpenAI
from pydantic import BaseModel, Field, SecretStr
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .mcp_server import Fraction, Layer, Roughness, Sites, Slope
from .terrain import DEMO, ROOT

WEB = Path(__file__).with_name("web")
OBJECTIVES = {
    "field": "Field survey staging",
    "monitoring": "Environmental monitoring site",
    "sampling": "Terrain sampling campaign",
}
FIELD_CHECKS = {
    "field": "Verify pedestrian access and the usable footprint at qualifying sites.",
    "monitoring": "Check drainage, access for maintenance, and instrument installation conditions.",
    "sampling": "Verify that the shortlisted sites represent the terrain units you plan to sample.",
}


@asynccontextmanager
async def lifespan(app):
    servers_env = {key: value for key, value in os.environ.items()
                   if key in {"TERRASENSE_DEM_DIR"}}
    config = StdioServerParameters(command=sys.executable,
                                   args=["-m", "terrasense.mcp_server"],
                                   cwd=str(ROOT), env=servers_env)
    async with stdio_client(config) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            app.state.mcp = session
            yield


app = FastAPI(title="Atlas TerraSense Planning Intelligence", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
app.mount("/assets", StaticFiles(directory=WEB), name="assets")
# Every MCP tool call the workspace makes, newest last, so the evidence behind a result can be audited.
app.state.activity = deque(maxlen=60)
app.state.call_ids = itertools.count(1)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, error: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": "Check the input values and try again."})


def summarize(arguments):
    """Tool inputs as they appear in the activity log: site lists are counted, not copied."""
    out = {}
    for key, value in arguments.items():
        if key == "sites":
            out[key] = len(value)
        elif isinstance(value, (list, tuple)):
            out[key] = [round(v, 4) if isinstance(v, float) else v for v in value]
        else:
            out[key] = round(value, 4) if isinstance(value, float) else value
    return out


async def call(request, name, trace=None, **arguments):
    state = request.app.state
    entry = {"id": next(state.call_ids), "tool": name, "arguments": summarize(arguments),
             "at": round(time.time(), 3)}
    started = time.perf_counter()
    result = await state.mcp.call_tool(name, arguments)
    entry["ms"] = round((time.perf_counter() - started) * 1000, 1)
    entry["ok"] = not result.isError and result.structuredContent is not None
    state.activity.append(entry)
    if trace is not None:
        trace.append(entry)
    if not entry["ok"]:
        raise HTTPException(422, "The MCP tool could not read this terrain or input. Check the dataset and try again.")
    return result.structuredContent


@app.get("/")
async def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/session")
async def session_info(request: Request):
    tools, data = await asyncio.gather(request.app.state.mcp.list_tools(),
                                       call(request, "list_terrain_datasets"))
    return {**data, "tools": [{"name": t.name, "title": t.title, "description": t.description,
                               "inputSchema": t.inputSchema} for t in tools.tools]}


@app.get("/api/activity")
async def activity(request: Request, after: int = 0):
    """Recent MCP tool calls, newest first. Pass the last id you saw as `after` to get only new ones."""
    return {"calls": [entry for entry in reversed(request.app.state.activity) if entry["id"] > after]}


@app.get("/api/overview")
async def overview(request: Request, dataset: str = DEMO):
    return await call(request, "describe_terrain", dataset=dataset)


@app.get("/api/map/{layer}")
async def map_layer(request: Request, layer: Layer, dataset: str = DEMO,
                    slope: Slope = 18, roughness: Roughness = 15):
    result = await call(request, "render_terrain_layer", dataset=dataset, layer=layer,
                        slope_limit=slope, roughness_limit=roughness)
    return Response(base64.b64decode(result["png"]), media_type="image/png",
                    headers={"X-Terrain-Legend": json.dumps({k: result[k] for k in
                                                             ("legend", "unit", "palette")})})


@app.get("/api/mesh")
async def mesh(request: Request, dataset: str = DEMO):
    return await call(request, "sample_terrain_mesh", dataset=dataset)


@app.get("/api/point")
async def point(request: Request, x: Fraction, y: Fraction, dataset: str = DEMO):
    return await call(request, "inspect_terrain_point", dataset=dataset, x=x, y=y)


@app.get("/api/profile")
async def profile(request: Request, x1: Fraction, y1: Fraction, x2: Fraction, y2: Fraction,
                  dataset: str = DEMO):
    return await call(request, "sample_elevation_profile", dataset=dataset,
                      start=[x1, y1], end=[x2, y2])


async def run_screen(request, slope, roughness, dataset, sites=None, trace=None):
    arguments = {"dataset": dataset, "slope_limit": slope, "roughness_limit": roughness}
    if sites:
        arguments["sites"] = [site.model_dump() for site in sites]
    return await call(request, "screen_survey_sites", trace, **arguments)


@app.get("/api/screen")
async def screen(request: Request, slope: Slope = 18, roughness: Roughness = 15, dataset: str = DEMO):
    """Screen the three reference sites."""
    return await run_screen(request, slope, roughness, dataset)


class ScreenRequest(BaseModel):
    dataset: str = DEMO
    slope: Slope = 18
    roughness: Roughness = 15
    sites: Sites | None = None


@app.post("/api/screen")
async def screen_sites(request: Request, body: ScreenRequest):
    """Screen the user's own candidate sites (up to eight)."""
    return await run_screen(request, body.slope, body.roughness, body.dataset, body.sites)


class BriefRequest(BaseModel):
    dataset: str = DEMO
    objective: Literal["field", "monitoring", "sampling"] = "field"
    slope: Slope = 18
    roughness: Roughness = 15
    sites: Sites | None = None
    api_key: SecretStr | None = Field(default=None, max_length=512, min_length=1)


class Brief(BaseModel):
    headline: str
    summary: str
    next_steps: list[str]


def local_brief(screening, objective):
    sites = screening["sites"]
    qualifying = [site["name"] for site in sites if site["status"] == "Within limits"]
    share = screening["eligible_pct"]
    area = f"{share}% of analyzed terrain met the same criteria." if share is not None else (
        "The raster has no cells with valid slope and roughness.")
    headline = "Advance qualifying sites to field checks"
    summary = f"{', '.join(qualifying)} met both limits. {area}"
    if not qualifying:
        headline = "Review the candidate sites before fieldwork"
        summary = f"None of the {len(sites)} candidate sites met both limits. {area}"
    next_step = FIELD_CHECKS[objective] if qualifying else (
        "Inspect the slope and roughness layers to identify other candidate sites."
    )
    return Brief(headline=headline, summary=summary, next_steps=[
        next_step, "Verify permissions and ground conditions before visiting a site.",
    ])


@app.post("/api/brief")
async def brief(request: Request, body: BriefRequest):
    # Keep credentials out of MCP arguments and send only a compact evidence summary.
    trace = []
    study, screening = await asyncio.gather(
        call(request, "describe_terrain", trace, dataset=body.dataset),
        run_screen(request, body.slope, body.roughness, body.dataset, body.sites, trace),
    )
    result = local_brief(screening, body.objective)
    mode, notice = "Local MCP", None
    if body.api_key:
        evidence = {
            "objective": OBJECTIVES[body.objective], "synthetic": study["synthetic"],
            "resolution_m": study["cell_m"], "valid_coverage_pct": study["coverage_pct"],
            "screen": {k: v for k, v in screening.items() if k != "sites"},
            "sites": [{k: site[k] for k in ("id", "status", "slope_deg", "roughness_m")}
                      for site in screening["sites"]],
        }
        try:
            async with AsyncOpenAI(api_key=body.api_key.get_secret_value(),
                                   base_url="https://api.openai.com/v1", timeout=25,
                                   max_retries=0) as client:
                completion = await client.responses.parse(
                    model="gpt-4.1-mini", store=False, max_output_tokens=650,
                    instructions=("Write a short civilian field survey brief using only the supplied "
                                  "MCP evidence. Preserve the screening statuses and thresholds, "
                                  "distinguish synthetic data, avoid guarantees, and give two next steps."),
                    input=json.dumps(evidence), text_format=Brief,
                )
            if completion.output_parsed:
                result, mode = completion.output_parsed, "OpenAI + MCP"
            else:
                notice = "OpenAI did not return a complete brief. Showing the local MCP brief."
        except (APIError, ValueError):
            notice = "OpenAI could not generate a brief. Check your key and account access. Showing the local MCP brief."
    return {**result.model_dump(), "mode": mode, "notice": notice,
            "objective": OBJECTIVES[body.objective], "overview": study, "screening": screening,
            "trace": sorted(trace, key=lambda entry: entry["id"])}


def main(argv=None):
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(prog="python -m terrasense.app",
                                     description="Run the TerraSense workspace on this computer.")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TERRASENSE_PORT", 8765)),
                        help="local port (default 8765, or TERRASENSE_PORT)")
    args = parser.parse_args(argv)
    print(f"TerraSense is starting at http://127.0.0.1:{args.port}/  (Ctrl+C to stop)")
    # Bound to 127.0.0.1 on purpose: the workspace and its MCP server stay on this computer.
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
