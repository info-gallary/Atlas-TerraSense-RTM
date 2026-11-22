"""End-to-end integration test inside a real (headless) QGIS + GRASS install.

Run with the OSGeo4W QGIS Python, e.g.:

    C:\\OSGeo4W\\bin\\python-qgis.bat tests\\run_qgis_integration.py [output_dir]
"""

import os
import sys
import tempfile
import time
import traceback

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DATA = os.path.join(ROOT, "sample_data")
OUT = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="rtm_it_")
os.makedirs(OUT, exist_ok=True)

from qgis.core import QgsApplication, QgsRasterLayer, QgsVectorLayer, QgsWkbTypes  # noqa: E402

QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", ""), True)
qgs = QgsApplication([], False)
qgs.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402

Processing.initialize()
import processing  # noqa: E402

reg = QgsApplication.processingRegistry()
if reg.algorithmById("grass:r.viewshed") is None and reg.algorithmById("grass7:r.viewshed") is None:
    try:
        from grassprovider.grass_provider import GrassProvider
        reg.addProvider(GrassProvider())
    except Exception as e:  # noqa: BLE001
        print("GRASS provider unavailable:", e)

sys.path.insert(0, ROOT)
from osgeo import gdal  # noqa: E402

from radar_terrain_masking import classFactory  # noqa: E402
from radar_terrain_masking.algorithms.grass_bridge import grass_algorithm_id  # noqa: E402
from radar_terrain_masking.core import radar  # noqa: E402
from radar_terrain_masking.provider import RadarTerrainProvider  # noqa: E402

provider = RadarTerrainProvider()
reg.addProvider(provider)

PASSED, FAILED = [], []


def check(name, cond, detail=""):
    (PASSED if cond else FAILED).append(name)
    print("  [{}] {} {}".format("PASS" if cond else "FAIL", name, detail))


def read(path):
    ds = gdal.Open(path)
    b = ds.GetRasterBand(1)
    a = b.ReadAsArray().astype(np.float64)
    nd = b.GetNoDataValue()
    if nd is not None:
        a[a == nd] = np.nan
    return a


def out(name):
    return os.path.join(OUT, name)


def run(alg, params, label):
    t = time.time()
    try:
        res = processing.run("radarterrain:" + alg, params)
        print("  ran {} in {:.1f}s".format(label, time.time() - t))
        return res
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        check(label + " runs", False)
        return None


DSM, DEM, WIND = (os.path.join(DATA, n) for n in ("dsm.tif", "dem.tif", "wind_shear.tif"))
RADARS, NODES = os.path.join(DATA, "radars.gpkg"), os.path.join(DATA, "nodes.gpkg")
dsm = read(DSM)

print("\n== Provider ==")
algs = sorted(a.id() for a in provider.algorithms())
print("  ", algs)
check("7 algorithms registered", len(algs) == 7)

print("\n== Plugin GUI hooks (stub iface) ==")


class StubIface:
    def __init__(self):
        self.menu, self.toolbar = [], []

    def mainWindow(self):  # noqa: N802
        return None

    def addPluginToRasterMenu(self, m, a):  # noqa: N802
        self.menu.append(a)

    def removePluginRasterMenu(self, m, a):  # noqa: N802
        self.menu.remove(a)

    def addToolBarIcon(self, a):  # noqa: N802
        self.toolbar.append(a)

    def removeToolBarIcon(self, a):  # noqa: N802
        self.toolbar.remove(a)


iface = StubIface()
plugin = classFactory(iface)
reg.removeProvider(provider)
plugin.initGui()
check("initGui adds menu + toolbar", len(iface.menu) == 4 and len(iface.toolbar) == 2)
check("provider registered by plugin", reg.providerById("radarterrain") is not None)
plugin.unload()
check("unload cleans up", not iface.menu and not iface.toolbar and reg.providerById("radarterrain") is None)
provider = RadarTerrainProvider()
reg.addProvider(provider)

print("\n== A: flight floor ==")
r = run("flight_floor", {"DSM": DSM, "DEM": DEM, "SECTOR": 0, "Z_TARGET": out("z_lac.tif")}, "flight_floor LAC")
if r:
    check("LAC Z = DSM + 3", np.allclose(read(r["Z_TARGET"]), dsm + 3.0, atol=1e-3))
r = run("flight_floor", {"DSM": DSM, "DEM": DEM, "SECTOR": 1, "LOC_BUFFER": 6.0,
                         "Z_TARGET": out("z_loc.tif")}, "flight_floor LoC")
if r:
    check("LoC Z = DEM + 6", np.allclose(read(r["Z_TARGET"]), read(DEM) + 6.0, atol=1e-3))

print("\n== B-D: radar coverage ==")
cov = run("radar_coverage", {
    "DSM": DSM, "DEM": DEM, "SECTOR": 0, "EMITTERS": RADARS,
    "VISIBILITY": out("vis.tif"), "ATTENUATION": out("att.tif"), "LEAKAGE": out("leak.tif"),
    "SLOPE_EXPOSURE": out("slope.tif"), "ILLUMINATION": out("illum.tif"), "AZIMUTH": out("az.tif"),
    "EXPOSURE_ANGLE": out("angle.tif"), "DOMINANT_EMITTER": out("dom.tif")}, "radar_coverage")
if cov:
    v, a, lk, s = (read(cov[k]) for k in ("VISIBILITY", "ATTENUATION", "LEAKAGE", "SLOPE_EXPOSURE"))
    check("V is binary", set(np.unique(v[np.isfinite(v)])) <= {0.0, 1.0})
    check("some LoS and some shadow", 0.02 < np.nanmean(v) < 0.98, "LoS share {:.1%}".format(np.nanmean(v)))
    check("attenuation >= 0 dB", np.nanmin(a) >= 0)
    J0 = float(radar.knife_edge_loss_itu(0.0))  # 6.0329 dB (ITU J at grazing)
    check("visible cells <= J(0)", np.nanmax(a[v == 1]) <= J0 + 1e-4)
    check("leakage in [0,1] & only in shadow", np.nanmin(lk) >= 0 and np.nanmax(lk) <= 1 and np.nanmax(lk[v == 1]) == 0)
    check("slope exposure in [0,1]", np.nanmin(s) >= 0 and np.nanmax(s) <= 1)
    ang = read(cov["EXPOSURE_ANGLE"])
    check("exposure angle in [0,180]", np.nanmin(ang) >= 0 and np.nanmax(ang) <= 180)

print("\n== F: TRN ==")
trn = run("trn_penalty", {"DSM": DSM, "SIGMA_TERRAIN": out("sigma.tif"), "TRN_PENALTY": out("trn.tif")}, "trn_penalty")
if trn:
    sig, pt = read(trn["SIGMA_TERRAIN"]), read(trn["TRN_PENALTY"])
    check("P_TRN where sigma < 1.5", np.array_equal(pt == 30.0, sig < 1.5))
    check("featureless plain detected", (sig < 1.5).mean() > 0.01, "{:.1%} of cells".format((sig < 1.5).mean()))

print("\n== Composite cost ==")
if cov and trn:
    cc = run("composite_cost", {"VISIBILITY_IN": cov["VISIBILITY"], "LEAKAGE_IN": cov["LEAKAGE"],
                                "SLOPE_IN": cov["SLOPE_EXPOSURE"], "TRN_IN": trn["TRN_PENALTY"],
                                "WIND": WIND, "NORMALIZE_WIND": True, "C_TOTAL": out("cost.tif")}, "composite_cost")
    if cc:
        w = read(WIND)
        wn = (w - np.nanmin(w)) / (np.nanmax(w) - np.nanmin(w))
        manual = 1 + 100 * v + 50 * lk + 20 * s + 10 * wn + pt
        check("C_total = eq. 8", np.allclose(read(cc["C_TOTAL"]), manual, atol=1e-3, equal_nan=True))

print("\n== E/G: route ==")
if cov:
    rt = run("emcon_route", {"COST_IN": out("cost.tif"), "Z_TARGET_IN": out("z_lac.tif"),
                             "ILLUMINATION_IN": cov["ILLUMINATION"], "AZIMUTH_IN": cov["AZIMUTH"],
                             "VISIBILITY_IN": cov["VISIBILITY"], "ATTENUATION_IN": cov["ATTENUATION"],
                             "SIGMA_IN": out("sigma.tif"), "NODES": NODES, "ORDER_FIELD": "order",
                             "ROUTE": out("route.gpkg")}, "emcon_route")
    if rt:
        lyr = QgsVectorLayer(rt["ROUTE"], "route", "ogr")
        feats = list(lyr.getFeatures())
        check("route written as LineStringZ", lyr.wkbType() == QgsWkbTypes.LineStringZ and len(feats) == 1)
        f = feats[0]
        verts = list(f.geometry().vertices())
        zt = read(out("z_lac.tif"))
        ok = True
        for p in verts[::25]:
            c = int((p.x() - 440000.0) / 25.0)
            rr = int((3790000.0 - p.y()) / 25.0)
            ok &= abs(p.z() - zt[rr, c]) < 1e-3
        check("vertex Z = Z_target", ok)
        print("    length {:.0f} m, LoS {:.1f}%, time {:.0f} s, drift {:.0f} m".format(
            f["length_2d_m"], f["los_pct"], f["time_s"], f["ins_drift_m"]))
        a_, b_ = verts[0], verts[-1]
        straight = np.hypot(b_.x() - a_.x(), b_.y() - a_.y())
        check("route length plausible", straight <= f["length_2d_m"] + 1e-6 < 3 * straight,
              "{:.0f} m vs straight {:.0f} m".format(f["length_2d_m"], straight))

print("\n== Full pipeline ==")
pp = run("full_pipeline", {"DSM": DSM, "DEM": DEM, "EMITTERS": RADARS, "WIND": WIND,
                           "NODES": NODES, "ORDER_FIELD": "order",
                           "C_TOTAL": out("p_cost.tif"), "ATTENUATION": out("p_att.tif"),
                           "VISIBILITY": out("p_vis.tif"), "ROUTE": out("p_route.gpkg"),
                           "Z_TARGET": out("p_z.tif"), "POWER_FACTOR": out("p_power.tif")}, "full_pipeline")
if pp:
    check("pipeline outputs exist", all(os.path.exists(pp[k]) for k in ("C_TOTAL", "ATTENUATION", "VISIBILITY", "Z_TARGET")))
    if cov:
        check("pipeline V == module V", np.array_equal(np.nan_to_num(read(pp["VISIBILITY"]), nan=-1),
                                                     np.nan_to_num(read(cov["VISIBILITY"]), nan=-1)))
    pw = read(pp["POWER_FACTOR"])
    check("power factor ~ sqrt(1.225/rho(4-5.5 km))", 1.2 < np.nanmin(pw) and np.nanmax(pw) < 1.45,
          "{:.3f}-{:.3f}".format(np.nanmin(pw), np.nanmax(pw)))
    pl = QgsVectorLayer(pp["ROUTE"], "p", "ogr")
    pf = next(pl.getFeatures())
    check("pipeline route avoids LoS better than straight line", pf["los_pct"] < 50.0,
          "LoS {:.1f}%".format(pf["los_pct"]))
pp2 = run("full_pipeline", {"DSM": DSM, "EMITTERS": RADARS, "SECTOR": 1, "DIFFRACTION": 2,
                            "AGGREGATION": 1, "MODE": 1, "PROCESSING_CELL": 50.0,
                            "NODES": NODES, "C_TOTAL": out("p2_cost.tif"),
                            "ATTENUATION": out("p2_att.tif"), "VISIBILITY": out("p2_vis.tif"),
                            "ROUTE": out("p2_route.gpkg")}, "full_pipeline (LoC, EDT, sum, infantry, 50 m)")
if pp2:
    g = gdal.Open(pp2["C_TOTAL"])
    check("processing cell size honoured", abs(g.GetGeoTransform()[1] - 50.0) < 1e-6)

print("\n== Radar Vision (RADAR-VIS-01) ==")
v1 = run("radar_vision", {"INPUT_SURFACE": DSM, "RADAR_SITES": RADARS, "PROPAGATION_MODE": 0,
                          "MAX_RANGE_M": 15000, "OUTPUT_VISIBILITY": out("rv1_vis.tif")}, "radar_vision mode 1")
v2 = run("radar_vision", {"INPUT_SURFACE": DSM, "RADAR_SITES": RADARS, "PROPAGATION_MODE": 1,
                          "MAX_RANGE_M": 15000, "FREQ_GHZ": 1.0,
                          "OUTPUT_VISIBILITY": out("rv2_vis.tif"), "OUTPUT_LOSS_DB": out("rv2_loss.tif"),
                          "OUTPUT_ZONES": out("rv2_zones.tif")}, "radar_vision mode 2")
if v1 and v2:
    z = read(v2["OUTPUT_ZONES"])
    L = read(v2["OUTPUT_LOSS_DB"])
    check("mode 1 writes only visibility", "OUTPUT_LOSS_DB" not in v1)
    check("zones in {0,1,2,3}", set(np.unique(z[np.isfinite(z)])) <= {0, 1, 2, 3})
    J0 = float(radar.knife_edge_loss_itu(0.0))
    J24 = float(radar.knife_edge_loss_itu(2.4))
    check("zone 1 <=> loss <= J(0) = {:.3f} dB".format(J0),
          np.all(L[z == 1] <= J0 + 1e-4) and np.all(L[z == 2] >= J0 - 1e-4))
    check("zone 3 loss > J(2.4) = {:.2f} dB".format(J24), np.all(L[z == 3] >= J24 - 1e-4))
    check("mode 2 binary == zone 1", np.array_equal(read(v2["OUTPUT_VISIBILITY"]) == 1, z == 1))
    print("    zone shares: " + ", ".join("{}={:.1%}".format(k, (z == k).mean()) for k in (0, 1, 2, 3)))

print("\n== GRASS r.viewshed cross-check ==")
gid = grass_algorithm_id()
if gid is None:
    print("  GRASS provider not available - skipped")
else:
    # (1) refraction coefficient semantics on smooth sea-level terrain
    from osgeo import osr
    n, cell = 801, 100.0
    flat = os.path.join(OUT, "flat.tif")
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(32643)
    ds = gdal.GetDriverByName("GTiff").Create(flat, n, n, 1, gdal.GDT_Float32)
    ds.SetGeoTransform((400000, cell, 0, 3800000, 0, -cell))
    ds.SetProjection(srs.ExportToWkt())
    ds.GetRasterBand(1).WriteArray(np.zeros((n, n), np.float32))
    ds = None
    cx, cy = 400000 + 400.5 * cell, 3800000 - 400.5 * cell
    horizons = {}
    for coeff in (0.14286, 0.25):
        res = processing.run(gid, {
            "input": flat, "coordinates": "{},{} [EPSG:32643]".format(cx, cy),
            "observer_elevation": 30.0, "target_elevation": 3.0, "max_distance": 40000,
            "refraction_coeff": coeff, "-c": True, "-r": True, "-b": True, "-e": False,
            "output": os.path.join(OUT, "flat_vs_{}.tif".format(coeff)),
            "GRASS_REGION_PARAMETER": "400000,480100,3719900,3800000 [EPSG:32643]",
            "GRASS_REGION_CELLSIZE_PARAMETER": cell})
        row = read(res["output"])[400]
        vis_cols = np.where(row[400:] == 1)[0]
        horizons[coeff] = vis_cols.max() * cell if vis_cols.size else 0
    a = 6378137.0
    for coeff, k in ((0.14286, 7 / 6), (0.25, 4 / 3)):
        exp = radar.radar_horizon(30, 3, k, a)
        check("GRASS c={} => k={:.4f} horizon".format(coeff, k), abs(horizons[coeff] - exp) <= 1.5 * cell,
              "GRASS {:.0f} m vs analytic {:.0f} m".format(horizons[coeff], exp))
    print("    k=4/3 analytic horizon {:.0f} m; c=0.14286 gives {:.0f} m (k=7/6, optical)".format(
        radar.radar_horizon(30, 3, 4 / 3, a), horizons[0.14286]))

    # (2) built-in tracer vs GRASS on the real demo DSM (LAC => identical target model)
    if cov:
        gr = run("radar_coverage", {"DSM": DSM, "SECTOR": 0, "EMITTERS": RADARS, "ENGINE": 1,
                                    "VISIBILITY": out("vis_grass.tif"), "ATTENUATION": out("att_grass.tif")},
                 "radar_coverage (GRASS engine)")
        builtin = run("radar_coverage", {"DSM": DSM, "SECTOR": 0, "EMITTERS": RADARS,
                                         "VISIBILITY": out("vis_builtin_nodem.tif")}, "radar_coverage (built-in, no DEM)")
        if gr and builtin:
            vg, vb = read(gr["VISIBILITY"]), read(builtin["VISIBILITY"])
            m = np.isfinite(vg) & np.isfinite(vb)
            agree = (vg[m] == vb[m]).mean()
            check("built-in vs GRASS agreement > 95%", agree > 0.95, "{:.2%}".format(agree))

print("\n== Output styling / load-on-completion post-processors ==")
try:
    from qgis.core import QgsProcessingContext, QgsProcessingFeedback, QgsProject

    from radar_terrain_masking.algorithms import styling

    ctx = QgsProcessingContext()
    ctx.setProject(QgsProject.instance())
    fb = QgsProcessingFeedback()
    cases = [(out("att.tif"), styling.attenuation), (out("vis.tif"), styling.visibility),
             (out("leak.tif"), styling.leakage), (out("trn.tif"), styling.trn),
             (out("rv2_zones.tif"), styling.zones), (out("cost.tif"), styling.cost_style(read(out("cost.tif"))))]
    ok = True
    for path, style in cases:
        ctx.addLayerToLoadOnCompletion(path, QgsProcessingContext.LayerDetails("tmp", QgsProject.instance(), "tmp"))
        styling.attach(ctx, path, "Styled " + os.path.basename(path), style)
        det = ctx.layerToLoadOnCompletionDetails(path)
        lyr = QgsRasterLayer(path, "x")
        det.postProcessor().postProcessLayer(lyr, ctx, fb)
        ok &= lyr.renderer().type() == "singlebandpseudocolor" and det.name.startswith("Styled")
    check("raster styles + layer names applied", ok)
    rl = QgsVectorLayer(out("route.gpkg"), "r", "ogr")
    styling.route(rl)
    check("route style applied", rl.renderer().symbol().color().name() == "#ff00ff")
except Exception:  # noqa: BLE001
    traceback.print_exc()
    check("styling", False)

print("\n== Scripted pipeline call with default outputs ==")
pd = run("full_pipeline", {"DSM": DSM, "EMITTERS": RADARS, "NODES": NODES}, "full_pipeline (defaults only)")
check("defaults produce temp outputs incl. route",
      bool(pd) and all(k in pd for k in ("C_TOTAL", "ATTENUATION", "VISIBILITY", "ROUTE")))

print("\n==== {} passed, {} failed ====".format(len(PASSED), len(FAILED)))
for name in FAILED:
    print("  FAILED:", name)
print("Outputs in", OUT)
# release map layers & contexts before QGIS teardown (avoids exit-time crashes)
for _n in ("lyr", "rl", "pl", "f", "pf", "feats", "ctx", "det", "fb", "plugin", "iface"):
    globals().pop(_n, None)
import gc  # noqa: E402

gc.collect()
qgs.exitQgis()
sys.exit(1 if FAILED else 0)
