"""Shared parameter definitions, readers and output helpers."""

import math
import os

from qgis.core import (
    Qgis,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsField,
    QgsFields,
    QgsPointXY,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterDefinition,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterField,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterRasterLayer,
)
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QIcon

from ..core import raster_io
from ..core.coverage import AGG_MAX, AGG_SUM, CoverageParams, Emitter
from ..core.flight_floor import (LAC_CLEARANCE_M, LOC_BUFFER_DEFAULT_M, LOC_BUFFER_MAX_M,
                                 LOC_BUFFER_MIN_M, SECTOR_LAC, SECTOR_LOC)
from ..core.radar import DIFF_EDT, DIFF_ITU, DIFF_LEE
from ..core.routing import MODE_FOOT, MODE_UAS, RouteParams
from . import styling

PLUGIN_DIR = os.path.dirname(os.path.dirname(__file__))

# ----------------------------------------------------------------------------
# Parameter keys
# ----------------------------------------------------------------------------
DSM, DEM, Z_TARGET_IN = "DSM", "DEM", "Z_TARGET_IN"
SECTOR, LAC_CLEARANCE, LOC_BUFFER = "SECTOR", "LAC_CLEARANCE", "LOC_BUFFER"
EMITTERS = "EMITTERS"
FIELD_HEIGHT, DEFAULT_HEIGHT = "FIELD_HEIGHT", "DEFAULT_HEIGHT"
FIELD_FREQ, DEFAULT_FREQ = "FIELD_FREQ", "DEFAULT_FREQ"
FIELD_RANGE, RANGE_UNITS, DEFAULT_RANGE = "FIELD_RANGE", "RANGE_UNITS", "DEFAULT_RANGE"
FIELD_WEIGHT, FIELD_NAME = "FIELD_WEIGHT", "FIELD_NAME"
K_FACTOR, DIFFRACTION, A_MASK, D_MAX = "K_FACTOR", "DIFFRACTION", "A_MASK", "D_MAX"
AGGREGATION, ENGINE, PROC_CELL = "AGGREGATION", "ENGINE", "PROCESSING_CELL"
KERNEL, T_MIN, P_TRN = "KERNEL", "T_MIN", "P_TRN"
WIND, NORMALIZE_WIND = "WIND", "NORMALIZE_WIND"
C_BASE, W_LOS, W_DIFF, W_ASP, W_WIND = "C_BASE", "W_LOS", "W_DIFF", "W_ASP", "W_WIND"
NODES, ORDER_FIELD = "NODES", "ORDER_FIELD"
MODE, SPEED, MDV, W_DOP = "MODE", "SPEED", "MDV", "W_DOP"
ALPHA, BETA, USE_POWER, RHO_LOCAL = "ALPHA", "BETA", "USE_POWER", "RHO_LOCAL"
SIGMA_INS, CORRIDOR, ROUTING_CELL = "SIGMA_INS", "CORRIDOR", "ROUTING_CELL"

# outputs
OUT_Z, OUT_VIS, OUT_ATT, OUT_LEAK = "Z_TARGET", "VISIBILITY", "ATTENUATION", "LEAKAGE"
OUT_SLOPE, OUT_ILLUM, OUT_AZ = "SLOPE_EXPOSURE", "ILLUMINATION", "AZIMUTH"
OUT_ANGLE, OUT_DOM = "EXPOSURE_ANGLE", "DOMINANT_EMITTER"
OUT_SIGMA, OUT_TRN, OUT_COST, OUT_POWER, OUT_ROUTE = (
    "SIGMA_TERRAIN", "TRN_PENALTY", "C_TOTAL", "POWER_FACTOR", "ROUTE")

SECTORS = [SECTOR_LAC, SECTOR_LOC]
DIFF_MODELS = [DIFF_ITU, DIFF_LEE, DIFF_EDT]
AGGS = [AGG_MAX, AGG_SUM]
MODES = [MODE_UAS, MODE_FOOT]


def tr(text):
    return QCoreApplication.translate("RadarTerrainMasking", text)


def plugin_icon():
    return QIcon(os.path.join(PLUGIN_DIR, "icons", "icon.svg"))


def advanced(p):
    try:
        flag = Qgis.ProcessingParameterFlag.Advanced
    except AttributeError:  # QGIS < 3.36
        flag = QgsProcessingParameterDefinition.FlagAdvanced
    p.setFlags(p.flags() | flag)
    return p


def number(name, desc, default, minimum=None, maximum=None, integer=False, optional=False):
    kind = QgsProcessingParameterNumber.Integer if integer else QgsProcessingParameterNumber.Double
    p = QgsProcessingParameterNumber(name, desc, kind, default, optional)
    if minimum is not None:
        p.setMinimum(minimum)
    if maximum is not None:
        p.setMaximum(maximum)
    return p


def numeric_field(name, desc, parent, default):
    return QgsProcessingParameterField(name, desc, default, parent,
                                       QgsProcessingParameterField.Numeric, False, True)


MAIN, BY_DEFAULT, ON_REQUEST = "main", "default", "request"


def raster_out(name, desc, kind=MAIN):
    """Raster destination.

    * MAIN       - mandatory, defaults to a temporary file (also from scripts)
    * BY_DEFAULT - optional, pre-set to a temporary file in the dialog
    * ON_REQUEST - optional, skipped unless the user picks a file
    """
    if kind is True:
        kind = MAIN
    elif kind is False:
        kind = ON_REQUEST
    if kind == MAIN:
        return QgsProcessingParameterRasterDestination(name, desc, QgsProcessing.TEMPORARY_OUTPUT)
    if kind == BY_DEFAULT:
        return QgsProcessingParameterRasterDestination(name, desc, QgsProcessing.TEMPORARY_OUTPUT,
                                                       True, True)
    return QgsProcessingParameterRasterDestination(name, desc, None, True, False)


def param_strings(alg, parameters, key, context):
    """Field-name list from a field parameter (parameterAsStrings on QGIS >= 3.36)."""
    fn = getattr(alg, "parameterAsStrings", None)
    if fn is None or Qgis.QGIS_VERSION_INT < 33600:
        fn = alg.parameterAsFields
    return fn(parameters, key, context) or []


# ----------------------------------------------------------------------------
# Base class
# ----------------------------------------------------------------------------
class RTMAlgorithm(QgsProcessingAlgorithm):
    GROUP = ("modules", "Modules (step by step)")
    HELP = ""

    def tr(self, text):
        return tr(text)

    def createInstance(self):
        return self.__class__()

    def group(self):
        return self.tr(self.GROUP[1])

    def groupId(self):
        return self.GROUP[0]

    def icon(self):
        return plugin_icon()

    def shortHelpString(self):
        return self.tr(self.HELP)


# ----------------------------------------------------------------------------
# Parameter groups
# ----------------------------------------------------------------------------
def add_surface_params(alg, dem=True):
    alg.addParameter(QgsProcessingParameterRasterLayer(
        DSM, tr("Surface elevation - DSM (obstacle-inclusive, projected CRS in metres)")))
    if dem:
        alg.addParameter(QgsProcessingParameterRasterLayer(
            DEM, tr("Bare-earth DEM (LoC floor & antenna base) [optional]"), optional=True))


def add_flight_floor_params(alg):
    alg.addParameter(QgsProcessingParameterEnum(
        SECTOR, tr("Theater sector mode"),
        [tr("LAC - surface-hugging alpine rock (Z_target = DSM + 3 m)"),
         tr("LoC - canopy-clearing forest (Z_target = DEM + H_buffer)")], defaultValue=0))
    alg.addParameter(advanced(number(LAC_CLEARANCE, tr("LAC surface clearance (m)"),
                                     LAC_CLEARANCE_M, 0.0)))
    alg.addParameter(number(LOC_BUFFER, tr("LoC H_buffer above bare earth (m, spec range 5-7)"),
                            LOC_BUFFER_DEFAULT_M, LOC_BUFFER_MIN_M, LOC_BUFFER_MAX_M))


def add_emitter_params(alg):
    alg.addParameter(QgsProcessingParameterFeatureSource(
        EMITTERS, tr("Radar emitter nodes"), [QgsProcessing.TypeVectorPoint]))
    alg.addParameter(numeric_field(FIELD_HEIGHT, tr("Antenna mast height AGL field (h_radar, m)"),
                                   EMITTERS, "h_radar"))
    alg.addParameter(number(DEFAULT_HEIGHT, tr("Default mast height AGL (m) when field empty"),
                            10.0, 0.0))
    alg.addParameter(numeric_field(FIELD_FREQ, tr("Operating frequency field (f_GHz)"),
                                   EMITTERS, "f_GHz"))
    alg.addParameter(number(DEFAULT_FREQ, tr("Default frequency (GHz)"), 3.0, 0.001))
    alg.addParameter(numeric_field(FIELD_RANGE, tr("Maximum range field"), EMITTERS, "max_range"))
    alg.addParameter(QgsProcessingParameterEnum(
        RANGE_UNITS, tr("Maximum range field units"), [tr("kilometres"), tr("metres")],
        defaultValue=0))
    alg.addParameter(number(DEFAULT_RANGE, tr("Default maximum range (km)"), 50.0, 0.01))
    alg.addParameter(advanced(numeric_field(FIELD_WEIGHT, tr("Threat weight field (w_k)"),
                                            EMITTERS, "weight")))
    alg.addParameter(advanced(QgsProcessingParameterField(
        FIELD_NAME, tr("Emitter name field"), "name", EMITTERS, optional=True)))


def add_coverage_params(alg):
    alg.addParameter(QgsProcessingParameterEnum(
        DIFFRACTION, tr("Diffraction model (Module D)"),
        [tr("Fresnel-Kirchhoff knife edge - ITU-R P.526 J(nu) (recommended)"),
         tr("Fresnel-Kirchhoff knife edge - Lee piecewise (spec eq. 4 for nu > 2.4)"),
         tr("Fast EDT shadow-depth approximation (spec optimisation)")], defaultValue=0))
    alg.addParameter(QgsProcessingParameterEnum(
        AGGREGATION, tr("Multi-emitter aggregation"),
        [tr("Maximum - worst-case emitter, V_total = max_k(V_k)"),
         tr("Weighted summation, sum_k(w_k * Exposure_k)")], defaultValue=0))
    alg.addParameter(advanced(number(K_FACTOR, tr("Effective Earth radius factor k (4/3 = standard)"),
                                     4.0 / 3.0, 0.5, 10.0)))
    alg.addParameter(advanced(number(A_MASK, tr("Diffraction masking threshold A_mask (dB)"),
                                     30.0, 7.0, 200.0)))
    alg.addParameter(advanced(number(D_MAX, tr("EDT model: shadow depth D_max (m)"), 500.0, 1.0)))
    alg.addParameter(advanced(QgsProcessingParameterEnum(
        ENGINE, tr("Line-of-sight engine (Module B)"),
        [tr("Built-in NumPy ray tracer (air-gapped, exact per-cell Z_target)"),
         tr("GRASS r.viewshed for binary V (+ built-in Fresnel nu)")], defaultValue=0)))


def add_processing_cell(alg):
    alg.addParameter(advanced(number(
        PROC_CELL, tr("Processing cell size (CRS units, 0 = native DSM resolution)"), 0.0, 0.0)))


def add_trn_params(alg):
    alg.addParameter(advanced(number(KERNEL, tr("TRN window size (cells, odd)"), 5, 3, 51,
                                     integer=True)))
    alg.addParameter(number(T_MIN, tr("TRN heterogeneity threshold T_min (m)"), 1.5, 0.0))
    alg.addParameter(number(P_TRN, tr("Navigation-loss penalty P_TRN"), 30.0, 0.0))


def add_cost_params(alg, wind=True):
    if wind:
        alg.addParameter(QgsProcessingParameterRasterLayer(
            WIND, tr("Wind shear grid [optional]"), optional=True))
        alg.addParameter(advanced(QgsProcessingParameterBoolean(
            NORMALIZE_WIND, tr("Normalise wind shear to 0-1 before weighting"), True)))
    alg.addParameter(number(C_BASE, tr("C_base (cost of a free cell, > 0)"), 1.0, 1e-6))
    alg.addParameter(number(W_LOS, tr("W_los - direct line-of-sight weight"), 100.0, 0.0))
    alg.addParameter(number(W_DIFF, tr("W_diff - diffraction leakage weight"), 50.0, 0.0))
    alg.addParameter(number(W_ASP, tr("W_asp - aspect (slope exposure) weight"), 20.0, 0.0))
    alg.addParameter(number(W_WIND, tr("W_wind - wind shear weight"), 10.0, 0.0))


def add_route_params(alg, nodes_optional=False):
    alg.addParameter(QgsProcessingParameterFeatureSource(
        NODES, tr("Start & target nodes (visited in order: start, waypoints..., target)"),
        [QgsProcessing.TypeVectorPoint], optional=nodes_optional))
    alg.addParameter(QgsProcessingParameterField(
        ORDER_FIELD, tr("Node order field [optional, default = feature order]"), None, NODES,
        QgsProcessingParameterField.Any, False, True))
    alg.addParameter(QgsProcessingParameterEnum(
        MODE, tr("Platform model"),
        [tr("UAS - anisotropic slope energy (alpha/beta) + air-density power"),
         tr("Infantry - Tobler hiking function (80 kg system)")], defaultValue=0))
    alg.addParameter(number(SPEED, tr("Platform speed V (m/s)"), 25.0, 0.01))
    alg.addParameter(number(MDV, tr("Radar minimum detectable velocity MDV (m/s)"), 3.0, 0.0))
    alg.addParameter(number(W_DOP, tr("W_doppler - radial-velocity edge multiplier"), 2.0, 0.0))
    alg.addParameter(advanced(number(ALPHA, tr("alpha - climb cost coefficient"), 5.0, 0.0)))
    alg.addParameter(advanced(number(BETA, tr("beta - descent cost coefficient"), 1.0, 0.0)))
    alg.addParameter(advanced(QgsProcessingParameterBoolean(
        USE_POWER, tr("Scale UAS cost by air density, P = P0 * sqrt(rho0/rho)"), True)))
    alg.addParameter(advanced(number(
        RHO_LOCAL, tr("Fixed air density rho_local (kg/m3, 0 = ISA from Z_target)"), 0.0, 0.0, 1.5)))
    alg.addParameter(advanced(number(SIGMA_INS, tr("INS drift rate sigma_INS (m/s)"), 0.5, 0.0)))
    alg.addParameter(advanced(number(
        CORRIDOR, tr("Search corridor buffer around nodes (m, 0 = whole raster)"), 0.0, 0.0)))
    alg.addParameter(advanced(number(
        ROUTING_CELL, tr("Routing cell size (CRS units, 0 = native, auto-coarsened > 6M cells)"),
        0.0, 0.0)))


def add_route_output(alg):
    alg.addParameter(QgsProcessingParameterFeatureSink(
        OUT_ROUTE, tr("EMCON trajectory (3D LineStringZ)"), QgsProcessing.TypeVectorLine,
        QgsProcessing.TEMPORARY_OUTPUT))


# ----------------------------------------------------------------------------
# Readers
# ----------------------------------------------------------------------------
def crs_wkt(crs):
    if crs is None or not crs.isValid():
        return ""
    try:
        return crs.toWkt(QgsCoordinateReferenceSystem.WKT_PREFERRED_GDAL)
    except (AttributeError, TypeError):
        return crs.toWkt()


def layer_path(layer, label):
    if layer is None:
        return None
    if layer.providerType() != "gdal":
        raise QgsProcessingException(tr(
            "{} must be a file-based (GDAL) raster; provider '{}' is not supported.")
            .format(label, layer.providerType()))
    return layer.source()


def check_projected(layer, label):
    crs = layer.crs()
    if crs.isValid() and crs.isGeographic():
        raise QgsProcessingException(tr(
            "{} uses a geographic CRS ({}). Distances, slopes and Earth-curvature corrections "
            "need a projected CRS in metres - reproject it (e.g. to the local UTM zone) first.")
            .format(label, crs.authid()))


def load_reference(layer, cell_size=0.0, feedback=None, label="DSM"):
    """Read the reference raster (optionally resampled). Returns (arr, grid, wkt)."""
    check_projected(layer, label)
    path = layer_path(layer, label)
    wkt = crs_wkt(layer.crs())
    try:
        grid, wkt = raster_io.read_grid(path, wkt)
        if cell_size and cell_size > 0 and abs(cell_size - grid.xres) > 1e-9:
            new = raster_io.resampled_grid(grid, cell_size)
            how = "average" if cell_size > grid.xres else "bilinear"
            arr = raster_io.warp_to_grid(path, new, wkt, src_wkt=wkt, resample=how)
            if feedback:
                feedback.pushInfo(tr("{} resampled from {:.3f} to {:.3f} CRS units ({} x {} cells).")
                                  .format(label, grid.xres, new.xres, new.cols, new.rows))
            grid = new
        else:
            arr, grid, wkt = raster_io.read_band(path, 1, wkt)
    except ValueError as e:
        raise QgsProcessingException(str(e))
    if not (arr == arr).any():
        raise QgsProcessingException(tr("{} contains only NoData.").format(label))
    cells = grid.rows * grid.cols
    if feedback:
        feedback.pushInfo(tr("{}: {} x {} cells, {:.2f} x {:.2f} m.")
                          .format(label, grid.cols, grid.rows, grid.dx_m, grid.dy_m))
        if cells > 40_000_000:
            feedback.pushWarning(tr(
                "{:,} cells - this needs several GB of RAM. Consider a coarser "
                "'Processing cell size' (advanced parameter).").format(cells))
    return arr, grid, wkt


def load_aligned(layer, grid, wkt, label, resample="bilinear"):
    """Resample an auxiliary raster onto the reference grid (None if no layer)."""
    if layer is None:
        return None
    # auxiliary rasters may use any CRS - gdal.Warp reprojects onto the DSM grid
    path = layer_path(layer, label)
    try:
        return raster_io.warp_to_grid(path, grid, wkt, src_wkt=crs_wkt(layer.crs()) or None,
                                      resample=resample)
    except (RuntimeError, ValueError) as e:
        raise QgsProcessingException(tr("Could not align {}: {}").format(label, e))


def _as_float(value, default):
    try:
        if value is None:
            return default
        if hasattr(value, "isNull") and value.isNull():
            return default
        x = float(value)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _field_name(alg, parameters, key, context, fields, feedback, label):
    names = param_strings(alg, parameters, key, context)
    name = names[0] if names else None
    if name and fields.lookupField(name) < 0:
        feedback.pushInfo(tr("Field '{}' ({}) not found - default value used.").format(name, label))
        return None
    return name


def _points(geom):
    if geom is None or geom.isNull() or geom.isEmpty():
        return []
    if geom.isMultipart():
        return list(geom.asMultiPoint())
    return [geom.asPoint()]


def read_emitters(alg, parameters, context, feedback, dest_crs):
    src = alg.parameterAsSource(parameters, EMITTERS, context)
    if src is None:
        raise QgsProcessingException(alg.invalidSourceError(parameters, EMITTERS))
    fields = src.fields()
    f_h = _field_name(alg, parameters, FIELD_HEIGHT, context, fields, feedback, "h_radar")
    f_f = _field_name(alg, parameters, FIELD_FREQ, context, fields, feedback, "f_GHz")
    f_r = _field_name(alg, parameters, FIELD_RANGE, context, fields, feedback, "max range")
    f_w = _field_name(alg, parameters, FIELD_WEIGHT, context, fields, feedback, "weight")
    f_n = _field_name(alg, parameters, FIELD_NAME, context, fields, feedback, "name")
    h0 = alg.parameterAsDouble(parameters, DEFAULT_HEIGHT, context)
    fq0 = alg.parameterAsDouble(parameters, DEFAULT_FREQ, context)
    rng0 = alg.parameterAsDouble(parameters, DEFAULT_RANGE, context) * 1000.0
    rng_scale = 1000.0 if alg.parameterAsEnum(parameters, RANGE_UNITS, context) == 0 else 1.0
    xform = QgsCoordinateTransform(src.sourceCrs(), dest_crs, context.transformContext())

    emitters = []
    for feat in src.getFeatures():
        for i, pt in enumerate(_points(feat.geometry())):
            try:
                p = xform.transform(QgsPointXY(pt))
            except Exception as e:  # noqa: BLE001 - QgsCsException
                feedback.reportError(tr("Emitter {} could not be transformed: {}").format(feat.id(), e))
                continue
            rng = _as_float(feat[f_r], None) if f_r else None
            name = str(feat[f_n]) if f_n and feat[f_n] not in (None, "") else "radar_{}".format(feat.id())
            if i:
                name += "_{}".format(i)
            emitters.append(Emitter(
                x=p.x(), y=p.y(),
                height_agl=_as_float(feat[f_h], h0) if f_h else h0,
                freq_ghz=_as_float(feat[f_f], fq0) if f_f else fq0,
                max_range_m=rng * rng_scale if rng is not None else rng0,
                weight=_as_float(feat[f_w], 1.0) if f_w else 1.0,
                name=name))
    if not emitters:
        raise QgsProcessingException(tr("The emitter layer contains no point features."))
    return emitters


def read_nodes(alg, parameters, context, dest_crs):
    src = alg.parameterAsSource(parameters, NODES, context)
    if src is None:
        return None
    names = param_strings(alg, parameters, ORDER_FIELD, context)
    order_field = names[0] if names and src.fields().lookupField(names[0]) >= 0 else None
    xform = QgsCoordinateTransform(src.sourceCrs(), dest_crs, context.transformContext())
    items = []
    for n, feat in enumerate(src.getFeatures()):
        for pt in _points(feat.geometry()):
            p = xform.transform(QgsPointXY(pt))
            key = feat[order_field] if order_field else n
            if hasattr(key, "isNull") and key.isNull():
                key = None
            items.append((key if key is not None else float("inf"), n, feat.id(), (p.x(), p.y())))
    try:
        items.sort(key=lambda t: (t[0], t[1]))
    except TypeError:
        items.sort(key=lambda t: (str(t[0]), t[1]))
    if len(items) < 2:
        raise QgsProcessingException(tr("The node layer needs at least a start and a target point."))
    return [it[3] for it in items], [it[2] for it in items]


def read_flight_floor_params(alg, parameters, context):
    return (SECTORS[alg.parameterAsEnum(parameters, SECTOR, context)],
            alg.parameterAsDouble(parameters, LAC_CLEARANCE, context),
            alg.parameterAsDouble(parameters, LOC_BUFFER, context))


def read_coverage_params(alg, parameters, context):
    return CoverageParams(
        k_factor=alg.parameterAsDouble(parameters, K_FACTOR, context),
        diffraction_model=DIFF_MODELS[alg.parameterAsEnum(parameters, DIFFRACTION, context)],
        a_mask_db=alg.parameterAsDouble(parameters, A_MASK, context),
        d_max_m=alg.parameterAsDouble(parameters, D_MAX, context),
        aggregation=AGGS[alg.parameterAsEnum(parameters, AGGREGATION, context)],
    )


def read_route_params(alg, parameters, context, t_min=1.5):
    return RouteParams(
        mode=MODES[alg.parameterAsEnum(parameters, MODE, context)],
        alpha=alg.parameterAsDouble(parameters, ALPHA, context),
        beta=alg.parameterAsDouble(parameters, BETA, context),
        speed_ms=alg.parameterAsDouble(parameters, SPEED, context),
        mdv_ms=alg.parameterAsDouble(parameters, MDV, context),
        w_doppler=alg.parameterAsDouble(parameters, W_DOP, context),
        use_power=alg.parameterAsBool(parameters, USE_POWER, context),
        sigma_ins=alg.parameterAsDouble(parameters, SIGMA_INS, context),
        t_min=t_min,
    )


# ----------------------------------------------------------------------------
# Progress / output helpers
# ----------------------------------------------------------------------------
class Stage:
    """Maps a 0..1 sub-task fraction onto a slice of the progress bar."""

    def __init__(self, feedback, start, end):
        self.feedback, self.start, self.end = feedback, start, end

    def __call__(self, fraction):
        f = min(1.0, max(0.0, fraction))
        self.feedback.setProgress(self.start + (self.end - self.start) * f)


def write_raster(alg, parameters, key, context, array, grid, wkt, results,
                 layer_name=None, style=None):
    path = alg.parameterAsOutputLayer(parameters, key, context)
    if not path:
        return None
    raster_io.write_band(path, array, grid, wkt, description=layer_name)
    results[key] = path
    styling.attach(context, path, layer_name, style)
    return path


def route_fields():
    spec = [("leg", "int"), ("from_node", "int"), ("to_node", "int"), ("cost", "double"),
            ("length_2d_m", "double"), ("length_3d_m", "double"), ("climb_m", "double"),
            ("descent_m", "double"), ("z_min", "double"), ("z_max", "double"),
            ("time_s", "double"), ("los_length_m", "double"), ("los_pct", "double"),
            ("los_time_s", "double"), ("min_atten_db", "double"), ("max_radial_ms", "double"),
            ("below_mdv_pct", "double"), ("ins_drift_m", "double"), ("trn_gap_s", "double"),
            ("trn_gap_drift_m", "double"), ("power_factor", "double"), ("n_vertices", "int")]
    fields = QgsFields()
    new_api = Qgis.QGIS_VERSION_INT >= 33800
    if new_api:
        from qgis.PyQt.QtCore import QMetaType
        types = {"int": QMetaType.Type.Int, "double": QMetaType.Type.Double}
    else:
        from qgis.PyQt.QtCore import QVariant
        types = {"int": QVariant.Int, "double": QVariant.Double}
    for name, kind in spec:
        fields.append(QgsField(name, types[kind]))
    return fields, [s[0] for s in spec]
