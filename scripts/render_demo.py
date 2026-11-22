"""Run the full pipeline + Radar Vision on the sample data and render PNG previews.

    python-qgis.bat scripts\\render_demo.py [output_dir]
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DATA = os.path.join(ROOT, "sample_data")
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs")
os.makedirs(OUT, exist_ok=True)

from qgis.core import (QgsApplication, QgsHillshadeRenderer, QgsMapRendererParallelJob,  # noqa: E402
                       QgsMapSettings, QgsMarkerSymbol, QgsProject, QgsRasterLayer,
                       QgsSingleSymbolRenderer, QgsVectorLayer)
from qgis.PyQt.QtCore import QSize  # noqa: E402
from qgis.PyQt.QtGui import QColor  # noqa: E402

QgsApplication.setPrefixPath(os.environ.get("QGIS_PREFIX_PATH", ""), True)
qgs = QgsApplication([], False)
qgs.initQgis()
sys.path.append(os.path.join(QgsApplication.prefixPath(), "python", "plugins"))
from processing.core.Processing import Processing  # noqa: E402

Processing.initialize()
import processing  # noqa: E402

sys.path.insert(0, ROOT)
from radar_terrain_masking.algorithms import styling  # noqa: E402
from radar_terrain_masking.provider import RadarTerrainProvider  # noqa: E402

PROVIDER = RadarTerrainProvider()
QgsApplication.processingRegistry().addProvider(PROVIDER)

dsm = os.path.join(DATA, "dsm.tif")
radars = os.path.join(DATA, "radars.gpkg")
res = processing.run("radarterrain:full_pipeline", {
    "DSM": dsm, "DEM": os.path.join(DATA, "dem.tif"), "EMITTERS": radars,
    "WIND": os.path.join(DATA, "wind_shear.tif"), "NODES": os.path.join(DATA, "nodes.gpkg"),
    "ORDER_FIELD": "order", "C_TOTAL": os.path.join(OUT, "demo_cost.tif"),
    "ATTENUATION": os.path.join(OUT, "demo_attenuation.tif"),
    "VISIBILITY": os.path.join(OUT, "demo_visibility.tif"),
    "ROUTE": os.path.join(OUT, "demo_route.gpkg")})
vis = processing.run("radarterrain:radar_vision", {
    "INPUT_SURFACE": dsm, "RADAR_SITES": radars, "PROPAGATION_MODE": 1, "MAX_RANGE_M": 20000,
    "FREQ_GHZ": 3.0, "OUTPUT_VISIBILITY": os.path.join(OUT, "demo_rv_visibility.tif"),
    "OUTPUT_LOSS_DB": os.path.join(OUT, "demo_rv_loss.tif"),
    "OUTPUT_ZONES": os.path.join(OUT, "demo_rv_zones.tif")})


def hillshade():
    lyr = QgsRasterLayer(dsm, "hillshade")
    r = QgsHillshadeRenderer(lyr.dataProvider(), 1, 315, 45)
    r.setZFactor(1.5)
    lyr.setRenderer(r)
    return lyr


def points():
    lyr = QgsVectorLayer(radars, "radars", "ogr")
    sym = QgsMarkerSymbol.createSimple({"name": "triangle", "color": "255,255,255",
                                        "outline_color": "0,0,0", "size": "4"})
    lyr.setRenderer(QgsSingleSymbolRenderer(sym))
    return lyr


def render(layers, name):
    ms = QgsMapSettings()
    ms.setLayers(layers)
    ms.setDestinationCrs(layers[-1].crs())
    ms.setExtent(layers[-1].extent())
    ms.setOutputSize(QSize(900, 900))
    ms.setBackgroundColor(QColor(255, 255, 255))
    job = QgsMapRendererParallelJob(ms)
    job.start()
    job.waitForFinished()
    path = os.path.join(OUT, name)
    job.renderedImage().save(path, "png")
    print("wrote", path)


att = QgsRasterLayer(res["ATTENUATION"], "att")
styling.attenuation(att)
route = QgsVectorLayer(res["ROUTE"], "route", "ogr")
styling.route(route)
render([points(), route, att, hillshade()], "demo_attenuation_route.png")

zones = QgsRasterLayer(vis["OUTPUT_ZONES"], "zones")
styling.zones(zones)
render([points(), zones, hillshade()], "demo_radar_vision_zones.png")

feat = next(route.getFeatures())
print({k: round(feat[k], 2) for k in ("length_2d_m", "time_s", "los_pct", "min_atten_db",
                                      "ins_drift_m", "trn_gap_drift_m", "power_factor")})
del att, route, zones, feat
import gc  # noqa: E402

gc.collect()
qgs.exitQgis()
