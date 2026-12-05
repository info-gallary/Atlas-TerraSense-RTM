"""Exercise the application's real MCP connection and optional provider boundary.

TerraSense has its own dependencies (terrasense/requirements.txt). The plugin's test runner uses
QGIS's Python, which usually lacks them, so these tests skip there instead of failing.
"""

import importlib.util
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

DEPENDENCIES = ("fastapi", "mcp", "openai", "rasterio", "httpx")
MISSING = [name for name in DEPENDENCIES if importlib.util.find_spec(name) is None]

if not MISSING:
    from fastapi.testclient import TestClient

    from terrasense.app import Brief, app
else:  # keep the names defined so the module still imports
    Brief = app = TestClient = None


@unittest.skipIf(MISSING, "TerraSense dependencies not installed: " + ", ".join(MISSING))
class TerraSenseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()
        cls.addClassCleanup(cls.client.__exit__, None, None, None)

    def test_mcp_catalog_and_terrain_outputs(self):
        session = self.client.get("/api/session").json()
        self.assertEqual(len(session["tools"]), 7)
        self.assertTrue(session["datasets"][0]["synthetic"])

        overview = self.client.get("/api/overview").json()
        self.assertEqual(overview["area_km2"], 225)
        self.assertEqual(overview["cell_m"], [25, 25])
        point = self.client.get("/api/point", params={"x": .5, "y": .5})
        self.assertEqual(point.json(), overview["center"])
        self.assertEqual(self.client.get("/api/point?x=-1&y=0").status_code, 422)

        layer = self.client.get("/api/map/slope")
        self.assertEqual(layer.headers["content-type"], "image/png")
        self.assertTrue(layer.content.startswith(b"\x89PNG"))
        self.assertEqual(json.loads(layer.headers["x-terrain-legend"])["unit"], "°")
        tight_layer = self.client.get("/api/map/screening?slope=0&roughness=0")
        wide_layer = self.client.get("/api/map/screening?slope=90&roughness=1000")
        self.assertEqual(tight_layer.status_code, 200)
        self.assertNotEqual(tight_layer.content, wide_layer.content)
        mesh = self.client.get("/api/mesh").json()["heights_m"]
        self.assertEqual((len(mesh), len(mesh[0])), (75, 90))

        profile = self.client.get("/api/profile?x1=0&y1=.5&x2=1&y2=.5").json()
        self.assertEqual(profile["distance_m"], 15000)
        self.assertEqual(len(profile["samples"]), 96)

    def test_local_brief_uses_screening_limits(self):
        tight = self.client.post("/api/brief", json={"slope": 0, "roughness": 0}).json()
        wide = self.client.post("/api/brief", json={"slope": 90, "roughness": 1000}).json()
        self.assertEqual(tight["mode"], "Local MCP")
        self.assertLess(tight["screening"]["eligible_pct"], wide["screening"]["eligible_pct"])
        self.assertEqual(wide["screening"]["eligible_pct"], 100)
        self.assertEqual(len(wide["screening"]["sites"]), 3)

    def test_brief_cites_its_mcp_calls_and_activity_logs_them(self):
        last = max([c["id"] for c in self.client.get("/api/activity").json()["calls"]], default=0)
        sites = [{"name": "Bench", "x": .2, "y": .2}, {"name": "Floor", "x": .5, "y": .9}]
        brief = self.client.post("/api/brief", json={"slope": 18, "roughness": 15, "sites": sites}).json()
        trace = brief["trace"]
        self.assertEqual(sorted(c["tool"] for c in trace), ["describe_terrain", "screen_survey_sites"])
        self.assertTrue(all(c["ok"] and c["ms"] >= 0 for c in trace))
        screen = next(c for c in trace if c["tool"] == "screen_survey_sites")
        # Site lists are counted in the log, not copied into it.
        self.assertEqual(screen["arguments"], {"dataset": "ladakh", "slope_limit": 18, "roughness_limit": 15,
                                               "sites": 2})

        calls = self.client.get("/api/activity", params={"after": last}).json()["calls"]
        self.assertEqual({c["id"] for c in trace}, {c["id"] for c in calls})
        self.assertEqual([c["id"] for c in calls], sorted((c["id"] for c in calls), reverse=True))
        self.assertEqual(self.client.get("/api/activity", params={"after": calls[0]["id"]}).json()["calls"], [])

    def test_failed_tool_call_is_logged(self):
        self.assertEqual(self.client.get("/api/overview", params={"dataset": "nowhere"}).status_code, 422)
        newest = self.client.get("/api/activity").json()["calls"][0]
        self.assertEqual((newest["tool"], newest["ok"]), ("describe_terrain", False))

    def test_user_placed_sites_are_screened(self):
        sites = [{"name": "North bench", "x": .2, "y": .2},
                 {"name": "Valley floor", "x": .5, "y": .9},
                 {"name": "Saddle", "x": .9, "y": .1},
                 {"name": "Ridge", "x": .48, "y": .53}]
        result = self.client.post("/api/screen", json={"slope": 90, "roughness": 1000, "sites": sites})
        self.assertEqual(result.status_code, 200)
        screened = result.json()["sites"]
        self.assertEqual([s["id"] for s in screened], ["A", "B", "C", "D"])
        self.assertEqual([s["name"] for s in screened], [s["name"] for s in sites])
        self.assertTrue(all(s["status"] == "Within limits" for s in screened))
        point = self.client.get("/api/point", params={"x": .5, "y": .9}).json()
        self.assertEqual(screened[1]["elevation_m"], point["elevation_m"])

        brief = self.client.post("/api/brief", json={"slope": 0, "roughness": 0, "sites": sites[:2]}).json()
        self.assertEqual(len(brief["screening"]["sites"]), 2)
        self.assertIn("None of the 2 candidate sites", brief["summary"])

    def test_site_list_is_validated(self):
        too_many = [{"name": f"S{i}", "x": .5, "y": .5} for i in range(9)]
        self.assertEqual(self.client.post("/api/screen", json={"sites": too_many}).status_code, 422)
        off_map = [{"name": "Off map", "x": 1.4, "y": .5}]
        self.assertEqual(self.client.post("/api/screen", json={"sites": off_map}).status_code, 422)
        unnamed = [{"name": "", "x": .5, "y": .5}]
        self.assertEqual(self.client.post("/api/brief", json={"sites": unnamed}).status_code, 422)
        # Without a list, the three reference sites are screened.
        self.assertEqual(len(self.client.post("/api/screen", json={}).json()["sites"]), 3)

    @patch("terrasense.app.AsyncOpenAI")
    def test_provider_receives_summary_and_key_stays_out_of_results(self, provider):
        key = "sk-example-for-test"
        parse = AsyncMock(return_value=SimpleNamespace(
            output_parsed=Brief(headline="Survey review", summary="Check the documented limits.",
                                next_steps=["Confirm access.", "Verify ground conditions."]),
        ))
        provider.return_value.__aenter__.return_value.responses.parse = parse
        result = self.client.post("/api/brief", json={"api_key": key})
        self.assertEqual(result.json()["mode"], "OpenAI + MCP")
        self.assertEqual(provider.call_args.kwargs["api_key"], key)
        kwargs = parse.call_args.kwargs
        self.assertFalse(kwargs["store"])
        self.assertNotIn(key, kwargs["input"])
        self.assertNotIn("latitude", kwargs["input"])
        self.assertNotIn(key, result.text)

    def test_validation_does_not_reflect_invalid_key(self):
        key = "sk-" + "q" * 520
        result = self.client.post("/api/brief", json={"api_key": key})
        self.assertEqual(result.status_code, 422)
        self.assertNotIn(key, result.text)
