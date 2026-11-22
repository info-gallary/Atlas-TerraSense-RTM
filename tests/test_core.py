"""Unit tests for the QGIS-independent numerical core.

Run with any Python that has numpy + scipy (+ GDAL for the I/O test):

    python -m unittest discover -s tests -v
"""

import os
import sys
import tempfile
import unittest

import numpy as np
from scipy import ndimage

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from radar_terrain_masking.core import cost, coverage, flight_floor, radar, routing, terrain  # noqa: E402
from radar_terrain_masking.core.grid import Grid  # noqa: E402
from radar_terrain_masking.core.viewshed import trace_emitter  # noqa: E402

NO_CURVE = 1e9  # k-factor that effectively disables Earth curvature


def flat_grid(n, cell):
    return Grid(0.0, n * cell, cell, cell, n, n, 1.0)


def fractal(n, seed=1, relief=400.0):
    rng = np.random.default_rng(seed)
    z = np.zeros((n, n))
    for octave in range(1, 7):
        s = 2 ** octave
        coarse = rng.standard_normal((s + 1, s + 1)) / octave ** 1.2
        z += ndimage.zoom(coarse, n / (s + 1), order=3)[:n, :n]
    z = (z - z.min()) / (z.max() - z.min())
    return (3000.0 + relief * z).astype(np.float32)


class TestFlightFloor(unittest.TestCase):
    def test_lac(self):
        dsm = np.array([[100.0, 200.0]], np.float32)
        z, notes = flight_floor.flight_floor("LAC", dsm)
        np.testing.assert_allclose(z, [[103.0, 203.0]])
        self.assertEqual(notes, [])

    def test_loc_uses_dem(self):
        dsm = np.array([[120.0]], np.float32)
        dem = np.array([[100.0]], np.float32)
        z, _ = flight_floor.flight_floor("LoC", dsm, dem, loc_buffer=6.0)
        np.testing.assert_allclose(z, [[106.0]])

    def test_loc_fallback(self):
        z, notes = flight_floor.flight_floor("LoC", np.array([[50.0]], np.float32), None, loc_buffer=5.0)
        np.testing.assert_allclose(z, [[55.0]])
        self.assertTrue(any("DEM" in n for n in notes))


class TestRefraction(unittest.TestCase):
    def test_effective_radius(self):
        self.assertAlmostEqual(radar.effective_radius(), 8_494_666.67, places=1)
        self.assertAlmostEqual(float(radar.curvature_drop(10_000.0)), 5.8860, places=3)

    def test_smooth_earth_horizon(self):
        """Flat (sea-level) DSM: LoS must end at sqrt(2Re h1)+sqrt(2Re h2)."""
        cell = 100.0
        n = 801
        g = flat_grid(n, cell)
        dsm = np.zeros((n, n), np.float32)
        tgt = dsm + 3.0
        h_ant = 30.0
        res = trace_emitter(dsm, tgt, g, 400, 400, h_ant, 40_000.0, 0.1)
        d_hor = radar.radar_horizon(h_ant, 3.0)
        dist = res.distance
        inside = res.covered & (dist < d_hor - 2 * cell)
        outside = res.covered & (dist > d_hor + 2 * cell)
        self.assertTrue(res.visible[inside].all(), "cells inside the horizon must be visible")
        self.assertFalse(res.visible[outside].any(), "cells beyond the horizon must be hidden")
        # nu must be ~0 at the horizon and grow beyond it
        ring = res.covered & (np.abs(dist - d_hor) < cell)
        self.assertLess(np.nanmax(np.abs(res.nu[ring])), 1.5)


class TestKnifeEdge(unittest.TestCase):
    def setUp(self):
        self.cell = 10.0
        n = 301
        self.g = flat_grid(n, self.cell)
        self.dsm = np.zeros((n, n), np.float32)
        self.dsm[:, 150 + 100] = 30.0  # N-S wall 1000 m east of the radar
        self.tgt = self.dsm + 3.0
        self.lam = radar.wavelength(3.0)
        self.res = trace_emitter(self.dsm, self.tgt, self.g, 150, 150, 50.0, 1500.0,
                                 self.lam, k_factor=NO_CURVE)

    def test_shadow_extent(self):
        # flat-earth geometry: hidden for 1000 < x < 2.35*1000 m
        row = self.res.visible[150 - self.res.r0]
        cols = np.arange(row.size) + self.res.c0
        x = (cols - 150) * self.cell
        self.assertTrue(row[(x > 0) & (x < 1000)].all())
        self.assertFalse(row[(x > 1005) & (x <= 1500)].any())

    def test_fresnel_nu_matches_analytic(self):
        x = 1500.0
        los_at_wall = 50.0 + (3.0 - 50.0) * 1000.0 / x
        h = 30.0 - los_at_wall
        nu_true = float(radar.fresnel_nu(h, 1000.0, x - 1000.0, self.lam))
        nu = self.res.nu[150 - self.res.r0, 150 + 150 - self.res.c0]
        self.assertAlmostEqual(float(nu), nu_true, places=3)

    def test_loss_models(self):
        self.assertAlmostEqual(float(radar.knife_edge_loss_itu(0.0)), 6.03, places=2)
        self.assertAlmostEqual(float(radar.knife_edge_loss_itu(-0.78)), 0.0, places=2)
        self.assertEqual(float(radar.knife_edge_loss_itu(-3.0)), 0.0)
        spec = 20 * np.log10(3.0 / 0.225)  # spec eq. 4 at nu = 3
        self.assertAlmostEqual(float(radar.knife_edge_loss_lee(3.0)), spec, places=6)
        self.assertLess(abs(float(radar.knife_edge_loss_itu(3.0)) - spec), 0.1)
        nus = np.linspace(-0.7, 10, 500)
        self.assertTrue(np.all(np.diff(radar.knife_edge_loss_itu(nus)) > 0))

    def test_leakage(self):
        att = np.array([6.02, 18.0, 30.0, 40.0])
        lk = radar.leakage_from_attenuation(att, np.ones(4, bool), 30.0)
        np.testing.assert_allclose(lk, [1.0, 0.5, 0.0, 0.0], atol=1e-3)
        vis = np.zeros((1, 11), bool)
        vis[0, 0] = True
        lk = radar.leakage_from_edt(vis, ~vis, 10.0, 10.0, 50.0)
        np.testing.assert_allclose(lk[0, :7], [0, 0.8, 0.6, 0.4, 0.2, 0, 0], atol=1e-9)


class TestAgainstBruteForce(unittest.TestCase):
    """R2 radial sweep vs exhaustive per-cell line sampling (R3 reference)."""

    def test_agreement(self):
        n, cell = 121, 30.0
        g = flat_grid(n, cell)
        dsm = fractal(n, seed=7)
        tgt = dsm + 3.0
        orow = ocol = 60
        h_ant = 15.0
        z0 = float(dsm[orow, ocol]) + h_ant
        res = trace_emitter(dsm, tgt, g, orow, ocol, z0, 10_000.0, 0.1)
        re2 = 2 * radar.effective_radius()
        ref = np.zeros((n, n), bool)
        rr, cc = np.mgrid[0:n, 0:n]
        for r, c in zip(rr.ravel(), cc.ravel()):
            dr_, dc_ = r - orow, c - ocol
            L = max(abs(dr_), abs(dc_))
            if L == 0:
                ref[r, c] = True
                continue
            t = np.linspace(0, 1, 8 * L + 1)[1:-1]
            pr, pc = orow + dr_ * t, ocol + dc_ * t
            zs = ndimage.map_coordinates(dsm.astype(np.float64), [pr, pc], order=1)
            d = t * np.hypot(dr_, dc_) * cell
            s = (zs - z0 - d * d / re2) / d
            dt = np.hypot(dr_, dc_) * cell
            st = (tgt[r, c] - z0 - dt * dt / re2) / dt
            ref[r, c] = st >= s.max()
        agree = (res.visible == ref).mean()
        print("\n    R2 sweep vs exhaustive LoS agreement: {:.2%}".format(agree), end=" ")
        self.assertGreater(agree, 0.97, "agreement {:.3%}".format(agree))


class TestAspect(unittest.TestCase):
    def test_slope_facing_radar(self):
        n, cell = 21, 10.0
        x = np.arange(n) * cell
        z = np.tile(0.5 * x, (n, 1)).astype(np.float32)  # rises to the east => faces west
        slope, aspect = terrain.slope_aspect(z, cell, cell)
        self.assertAlmostEqual(float(aspect[10, 10]), 270.0, places=4)
        self.assertAlmostEqual(float(slope[10, 10]), np.degrees(np.arctan(0.5)), places=4)
        az = radar.radar_azimuth(100.0, 0.0, -1000.0, 0.0)  # radar to the west
        self.assertAlmostEqual(float(az), 90.0)
        self.assertAlmostEqual(float(radar.exposure_angle(aspect[10, 10], az)), 180.0, places=4)
        self.assertAlmostEqual(float(radar.exposure_angle(np.nan, az)), 90.0)

    def test_north_facing(self):
        n, cell = 21, 10.0
        y_south = np.arange(n) * cell
        z = np.tile((0.3 * y_south)[:, None], (1, n)).astype(np.float32)  # rises southward
        _, aspect = terrain.slope_aspect(z, cell, cell)
        self.assertAlmostEqual(float(aspect[10, 10]) % 360.0, 0.0, places=4)


class TestModuleF(unittest.TestCase):
    def test_local_std_equals_generic_filter(self):
        z = fractal(64, seed=3, relief=60.0).astype(np.float64) + 2000.0
        fast = terrain.local_std(z, 5)
        slow = ndimage.generic_filter(z, np.std, size=5, mode="nearest")
        np.testing.assert_allclose(fast, slow, atol=1e-4)

    def test_trn_penalty(self):
        sig = np.array([0.5, 1.49, 1.5, 3.0, np.nan], np.float32)
        out = terrain.trn_penalty(sig, 1.5, 40.0)
        np.testing.assert_array_equal(out[:4], [40, 40, 0, 0])
        self.assertTrue(np.isnan(out[4]))


class TestModuleG(unittest.TestCase):
    def test_isa_density(self):
        self.assertAlmostEqual(float(terrain.isa_density(0.0)), 1.225, places=4)
        self.assertAlmostEqual(float(terrain.isa_density(1000.0)), 1.1117, places=3)
        self.assertAlmostEqual(float(terrain.isa_density(4500.0)), 0.7768, places=3)
        self.assertAlmostEqual(float(terrain.power_factor(rho_local=0.7)), np.sqrt(1.225 / 0.7))

    def test_slope_models(self):
        self.assertAlmostEqual(float(terrain.uas_slope_factor(0.2, 5, 1)), 2.0)
        self.assertAlmostEqual(float(terrain.uas_slope_factor(-0.2, 5, 1)), 1.2)
        self.assertAlmostEqual(float(terrain.tobler_speed_kmh(-0.05)), 6.0)
        self.assertAlmostEqual(float(terrain.tobler_slope_factor(0.0)), 1.0)


class TestCoverage(unittest.TestCase):
    def test_multi_emitter_aggregation(self):
        n, cell = 101, 50.0
        g = flat_grid(n, cell)
        dsm = fractal(n, seed=11, relief=300.0)
        tgt = dsm + 3.0
        x1, y1 = g.cell_center(20, 20)
        x2, y2 = g.cell_center(80, 80)
        ems = [coverage.Emitter(float(x1), float(y1), 20, 3.0, 4000.0, 1.0, "a"),
               coverage.Emitter(float(x2), float(y2), 20, 9.4, 4000.0, 1.0, "b")]
        pmax, rep = coverage.compute_coverage(dsm, tgt, g, ems, coverage.CoverageParams())
        psum, _ = coverage.compute_coverage(dsm, tgt, g, ems, coverage.CoverageParams(aggregation="sum"))
        self.assertTrue(all(r.used for r in rep))
        self.assertLessEqual(np.nanmax(pmax["visibility"]), 1.0)
        self.assertTrue(np.all(psum["visibility"] >= pmax["visibility"] - 1e-6))
        self.assertTrue(np.all((pmax["leakage"] >= 0) & (pmax["leakage"] <= 1)))
        self.assertTrue(np.nanmin(pmax["attenuation_db"]) >= 0.0)
        vis = pmax["visibility"] > 0
        self.assertTrue(np.all(pmax["illumination"][vis] == 1.0))
        j0 = float(radar.knife_edge_loss_itu(0.0))
        self.assertTrue(np.nanmax(pmax["attenuation_db"][vis]) <= j0 + 1e-6)
        self.assertEqual(float(np.max(pmax["leakage"][vis])), 0.0)  # worst-case: no stacking
        self.assertGreater(float(np.sum(psum["leakage"][vis])), 0.0)  # sum mode accumulates

    def test_outside_emitter_skipped(self):
        g = flat_grid(10, 10.0)
        dsm = np.zeros((10, 10), np.float32)
        _, rep = coverage.compute_coverage(dsm, dsm + 3, g, [coverage.Emitter(-500, -500)])
        self.assertFalse(rep[0].used)


class TestRouting(unittest.TestCase):
    def test_straight_on_uniform_cost(self):
        n, cell = 41, 10.0
        g = flat_grid(n, cell)
        c = np.ones((n, n), np.float32)
        z = np.zeros((n, n), np.float32)
        a = g.cell_center(20, 2)
        b = g.cell_center(20, 38)
        legs, _ = routing.plan_route(c, z, g, [a, b], routing.RouteParams(use_power=False))
        self.assertAlmostEqual(legs[0]["stats"]["length_2d_m"], 360.0, places=6)
        self.assertAlmostEqual(legs[0]["stats"]["cost"], 360.0, places=6)

    def test_detour_through_gap(self):
        n, cell = 41, 10.0
        g = flat_grid(n, cell)
        c = np.ones((n, n), np.float32)
        c[:, 20] = 1000.0
        c[35, 20] = 1.0  # gap
        z = np.zeros((n, n), np.float32)
        legs, _ = routing.plan_route(c, z, g, [g.cell_center(5, 2), g.cell_center(5, 38)],
                                     routing.RouteParams(use_power=False))
        xyz = legs[0]["xyz"]
        gap_x, gap_y = g.cell_center(35, 20)
        self.assertTrue(np.any(np.isclose(xyz[:, 0], gap_x) & np.isclose(xyz[:, 1], gap_y)))

    def test_anisotropy(self):
        n, cell = 3, 10.0
        g = flat_grid(n, cell)
        c = np.ones((1, n), np.float32)
        z = np.array([[0.0, 2.0, 4.0]], np.float32)  # 0.2 grade eastward
        p = routing.RouteParams(alpha=5.0, beta=1.0, use_power=False)
        G, _ = routing.build_graph(c, z, cell, cell, p)
        self.assertAlmostEqual(G[0, 1], 10.0 * 2.0)   # uphill 1 + 5*0.2
        self.assertAlmostEqual(G[1, 0], 10.0 * 1.2)   # downhill 1 + 1*0.2

    def test_doppler_prefers_tangential(self):
        n, cell = 3, 10.0
        c = np.ones((n, n), np.float32)
        z = np.zeros((n, n), np.float32)
        illum = np.ones((n, n), np.float32)
        az = np.zeros((n, n), np.float32)  # radar due south of every cell
        p = routing.RouteParams(w_doppler=2.0, mdv_ms=0.0, use_power=False)
        G, _ = routing.build_graph(c, z, cell, cell, p, illum, az)
        north = G[4, 1]   # centre -> cell above (radial)
        east = G[4, 5]    # centre -> cell right (tangential)
        self.assertAlmostEqual(north, 10.0 * 3.0)
        self.assertAlmostEqual(east, 10.0 * 1.0)

    def test_mdv(self):
        self.assertEqual(float(routing.doppler_factor(90.0, 0.0, 25.0, 3.0)), 0.0)
        self.assertAlmostEqual(float(routing.doppler_factor(0.0, 0.0, 25.0, 3.0)), 1.0)
        self.assertEqual(float(routing.doppler_factor(0.0, 0.0, 2.0, 3.0)), 0.0)

    def test_coarsen(self):
        a = np.arange(16, dtype=np.float32).reshape(4, 4)
        np.testing.assert_allclose(routing.coarsen(a, 2), [[2.5, 4.5], [10.5, 12.5]])
        ang = np.array([[350.0, 10.0], [350.0, 10.0]])
        self.assertAlmostEqual(float(routing.coarsen(ang, 2, "circular")[0, 0]) % 360, 0.0, places=4)


class TestCost(unittest.TestCase):
    def test_composite(self):
        shape = (2, 2)
        V = np.array([[1, 0], [0, 0]], np.float32)
        L = np.array([[0, 0.5], [0, 0]], np.float32)
        S = np.array([[1, 0], [0, 0.25]], np.float32)
        P = np.array([[0, 0], [30, 0]], np.float32)
        C, _ = cost.composite_cost(shape, 1.0, V, 100.0, L, 50.0, S, 20.0, None, 10.0, P)
        np.testing.assert_allclose(C, [[121.0, 26.0], [31.0, 6.0]])


class TestRadarVision(unittest.TestCase):
    """RADAR-VIS-01 dual-mode engine."""

    def test_mode1_ignores_curvature_mode2_has_horizon(self):
        from radar_terrain_masking.core import vision
        cell, n = 100.0, 801
        g = flat_grid(n, cell)
        dsm = np.zeros((n, n), np.float32)
        x, y = g.cell_center(400, 400)
        site = vision.RadarSite(float(x), float(y), mast_h=30.0, max_range_m=40_000.0, freq_ghz=1.0)
        p1, _ = vision.compute_radar_vision(dsm, g, [site], vision.MODE_GEOMETRIC, 3.0)
        p2, _ = vision.compute_radar_vision(dsm, g, [site], vision.MODE_COMPLEX, 3.0)
        rr, cc = np.mgrid[0:n, 0:n]
        d = np.hypot(rr - 400, cc - 400) * cell
        far = (d > 32_000) & (d <= 39_000)
        self.assertTrue(np.all(p1["visibility"][far] == 1), "Mode 1 has no Earth curvature")
        self.assertTrue(np.all(p2["visibility"][far] == 0), "Mode 2 must hide cells past the horizon")
        self.assertTrue(np.all(p2["zones"][far] >= vision.ZONE_SPILLOVER))
        self.assertTrue(np.all(p2["zones"][d > 40_100] == vision.ZONE_OUT_OF_RANGE))
        self.assertNotIn("loss_db", p1)

    def test_three_zones_behind_ridge(self):
        from radar_terrain_masking.core import vision
        cell, n = 10.0, 601
        g = flat_grid(n, cell)
        dsm = np.zeros((n, n), np.float32)
        dsm[:, 300 + 100] = 30.0  # wall 1000 m east of the radar
        x, y = g.cell_center(300, 300)
        site = vision.RadarSite(float(x), float(y), 50.0, 2900.0, 3.0)
        p, _ = vision.compute_radar_vision(dsm, g, [site], vision.MODE_COMPLEX, 3.0)
        zone = lambda dx_m: p["zones"][300, 300 + int(dx_m / cell)]  # noqa: E731
        self.assertEqual(zone(500), vision.ZONE_DIRECT)
        self.assertEqual(zone(1500), vision.ZONE_BLIND)       # nu = 2.78 analytic
        self.assertEqual(zone(2300), vision.ZONE_SPILLOVER)   # shallow shadow edge
        self.assertEqual(zone(2700), vision.ZONE_DIRECT)      # beyond the shadow
        self.assertAlmostEqual(float(p["loss_db"][300, 300 + 50]), 0.0, places=6)
        nu = float(p["nu"][300, 450])
        self.assertAlmostEqual(float(p["loss_db"][300, 450]),
                               float(radar.knife_edge_loss_itu(nu)), places=4)

    def test_multi_radar_min_loss(self):
        from radar_terrain_masking.core import vision
        cell, n = 10.0, 601
        g = flat_grid(n, cell)
        dsm = np.zeros((n, n), np.float32)
        dsm[:, 400] = 30.0
        a = vision.RadarSite(*map(float, g.cell_center(300, 300)), 50.0, 2900.0, 3.0)
        b = vision.RadarSite(*map(float, g.cell_center(300, 560)), 50.0, 2900.0, 3.0)
        p, rep = vision.compute_radar_vision(dsm, g, [a, b], vision.MODE_COMPLEX, 3.0)
        self.assertEqual(len([r for r in rep if r.used]), 2)
        # radar b, east of the wall, sees what radar a cannot
        self.assertEqual(p["zones"][300, 450], vision.ZONE_DIRECT)
        self.assertEqual(p["visibility"][300, 450], 1.0)


class TestRasterIO(unittest.TestCase):
    def test_roundtrip(self):
        try:
            from radar_terrain_masking.core import raster_io
        except ImportError:
            self.skipTest("GDAL not available")
        g = Grid(500000.0, 3800000.0, 12.5, 12.5, 4, 5, 1.0)
        a = np.arange(20, dtype=np.float32).reshape(4, 5)
        a[0, 0] = np.nan
        from osgeo import osr
        srs = osr.SpatialReference()
        srs.ImportFromEPSG(32643)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "t.tif")
            raster_io.write_band(p, a, g, srs.ExportToWkt())
            b, g2, _ = raster_io.read_band(p)
            np.testing.assert_allclose(b, a, equal_nan=True)
            self.assertEqual(g2.geotransform, g.geotransform)
            c = raster_io.warp_to_grid(p, g, srs.ExportToWkt(), resample="nearest")
            np.testing.assert_allclose(c, a, equal_nan=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
