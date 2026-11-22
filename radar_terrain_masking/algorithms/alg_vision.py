"""RADAR-VIS-01 - Radar Vision & Electromagnetic Visibility Engine (dual mode)."""

from qgis.core import (
    QgsCoordinateTransform,
    QgsPointXY,
    QgsProcessing,
    QgsProcessingException,
    QgsProcessingParameterEnum,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterField,
    QgsProcessingParameterRasterLayer,
)

from ..core.vision import MODE_COMPLEX, RadarSite, compute_radar_vision
from . import common as C
from . import styling

INPUT_SURFACE, RADAR_SITES, PROPAGATION_MODE = "INPUT_SURFACE", "RADAR_SITES", "PROPAGATION_MODE"
RADAR_MAST_H, TARGET_ALT_AGL, MAX_RANGE_M = "RADAR_MAST_H", "TARGET_ALT_AGL", "MAX_RANGE_M"
FREQ_GHZ, REFRACTION_K = "FREQ_GHZ", "REFRACTION_K"
SITE_MAST_FIELD, SITE_RANGE_FIELD, SITE_FREQ_FIELD = "SITE_MAST_FIELD", "SITE_RANGE_FIELD", "SITE_FREQ_FIELD"
SITE_NAME_FIELD = "SITE_NAME_FIELD"
OUTPUT_VISIBILITY, OUTPUT_LOSS_DB, OUTPUT_ZONES = "OUTPUT_VISIBILITY", "OUTPUT_LOSS_DB", "OUTPUT_ZONES"


class RadarVisionAlgorithm(C.RTMAlgorithm):
    GROUP = ("vision", "Radar Vision engine (RADAR-VIS-01)")
    HELP = """<p><b>Radar Vision &amp; Electromagnetic Visibility Engine</b> (DRONE-UAV-P2/RADAR-VIS-01).</p>
<p>Z_radar = Z_surface(x0,y0) + RADAR_MAST_H &nbsp;&nbsp; Z_target = Z_surface(x,y) + TARGET_ALT_AGL</p>
<p><b>Mode 1 - Straight line-of-sight</b>: purely geometric ray tracing, no curvature, refraction or
diffraction. V = 1 if &theta;<sub>target</sub> &gt; max &theta;(r), else 0. Output: binary visibility.</p>
<p><b>Mode 2 - Complex radar propagation</b>: k-factor refraction (R_eff = k&middot;6 371 000 m,
&Delta;Z = r&sup2;/2R_eff applied to terrain and target) and ITU-R P.526 knife-edge diffraction over the
dominant ridge (max &theta;<sub>eff</sub>): &nu; = h&middot;&radic;(2(d1+d2)/(&lambda;&middot;d1&middot;d2)),
L = 6.9 + 20&middot;log10(&radic;((&nu;-0.1)&sup2;+1) + &nu; - 0.1) for &nu; &gt; -0.78, else 0.
Multi-radar: L_total = min<sub>k</sub> L<sub>k</sub>. Outputs: continuous diffraction loss (dB),
3-zone Radar Vision map and the refracted binary LoS.</p>
<p><b>Zones</b>: 1 Direct illuminated (&nu; &le; 0, L &le; 6.03 dB) &middot; 2 Diffraction spillover
(0 &lt; &nu; &le; 2.4, L &le; 20.5 dB) &middot; 3 Deep radar blind (&nu; &gt; 2.4) &middot; 0 outside every radar's range.
(The spec's table rounds the dB limits to 6 and 20 dB; zones are classified on &nu; exactly.)</p>
<p>Rays are cast to <i>every</i> perimeter cell of the range window (no polar resampling, so no radial
aliasing at long range). Optional advanced fields let each site override mast height, range and
frequency for multi-radar batches.</p>"""

    def name(self):
        return "radar_vision"

    def displayName(self):
        return self.tr("Radar Vision - dual-mode LoS / refraction + diffraction")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(
            INPUT_SURFACE, self.tr("Input surface - DSM or DEM (projected metric CRS)")))
        self.addParameter(QgsProcessingParameterFeatureSource(
            RADAR_SITES, self.tr("Radar sites"), [QgsProcessing.TypeVectorPoint]))
        self.addParameter(QgsProcessingParameterEnum(
            PROPAGATION_MODE, self.tr("Propagation mode"),
            [self.tr("[0] Straight Line-of-Sight (geometric)"),
             self.tr("[1] Complex Radar (Refraction + Diffraction)")], defaultValue=1))
        self.addParameter(C.number(RADAR_MAST_H, self.tr("Radar mast height above surface (m)"), 10.0, 0.0))
        self.addParameter(C.number(TARGET_ALT_AGL, self.tr("Target flight altitude AGL (m)"), 3.0, 0.0))
        self.addParameter(C.number(MAX_RANGE_M, self.tr("Maximum radar range (m)"), 30000.0, 1.0))
        self.addParameter(C.number(FREQ_GHZ, self.tr("[Mode 2] Carrier frequency (GHz)"), 9.5, 0.001))
        self.addParameter(C.number(REFRACTION_K, self.tr("[Mode 2] Refraction factor k"), 4.0 / 3.0, 0.5, 10.0))
        for key, label in ((SITE_MAST_FIELD, "Per-site mast height field (m) [optional]"),
                           (SITE_RANGE_FIELD, "Per-site max range field (m) [optional]"),
                           (SITE_FREQ_FIELD, "Per-site frequency field (GHz) [optional]")):
            self.addParameter(C.advanced(QgsProcessingParameterField(
                key, self.tr(label), None, RADAR_SITES, QgsProcessingParameterField.Numeric,
                False, True)))
        self.addParameter(C.advanced(QgsProcessingParameterField(
            SITE_NAME_FIELD, self.tr("Site name field [optional]"), None, RADAR_SITES, optional=True)))
        self.addParameter(C.raster_out(OUTPUT_VISIBILITY, self.tr("Binary radar visibility (1 = visible)")))
        self.addParameter(C.raster_out(OUTPUT_LOSS_DB, self.tr("[Mode 2] Diffraction loss (dB)"),
                                       C.BY_DEFAULT))
        self.addParameter(C.raster_out(OUTPUT_ZONES, self.tr("[Mode 2] Radar Vision zones (1/2/3)"),
                                       C.BY_DEFAULT))

    def _sites(self, parameters, context, feedback, crs):
        src = self.parameterAsSource(parameters, RADAR_SITES, context)
        if src is None:
            raise QgsProcessingException(self.invalidSourceError(parameters, RADAR_SITES))
        fields = src.fields()

        def fld(key):
            names = C.param_strings(self, parameters, key, context)
            return names[0] if names and fields.lookupField(names[0]) >= 0 else None

        f_m, f_r, f_f, f_n = fld(SITE_MAST_FIELD), fld(SITE_RANGE_FIELD), fld(SITE_FREQ_FIELD), fld(SITE_NAME_FIELD)
        mast = self.parameterAsDouble(parameters, RADAR_MAST_H, context)
        rng = self.parameterAsDouble(parameters, MAX_RANGE_M, context)
        freq = self.parameterAsDouble(parameters, FREQ_GHZ, context)
        xform = QgsCoordinateTransform(src.sourceCrs(), crs, context.transformContext())
        sites = []
        for feat in src.getFeatures():
            for i, pt in enumerate(C._points(feat.geometry())):
                q = xform.transform(QgsPointXY(pt))
                name = str(feat[f_n]) if f_n and feat[f_n] not in (None, "") else "radar_{}".format(feat.id())
                sites.append(RadarSite(
                    q.x(), q.y(),
                    C._as_float(feat[f_m], mast) if f_m else mast,
                    C._as_float(feat[f_r], rng) if f_r else rng,
                    C._as_float(feat[f_f], freq) if f_f else freq,
                    name + ("_{}".format(i) if i else "")))
        if not sites:
            raise QgsProcessingException(self.tr("The radar site layer has no point features."))
        return sites

    def processAlgorithm(self, parameters, context, feedback):
        layer = self.parameterAsRasterLayer(parameters, INPUT_SURFACE, context)
        surface, grid, wkt = C.load_reference(layer, 0.0, feedback, "Input surface")
        mode = self.parameterAsEnum(parameters, PROPAGATION_MODE, context)
        sites = self._sites(parameters, context, feedback, layer.crs())
        feedback.setProgressText(self.tr("Mode {}: tracing {} radar site(s)...").format(mode + 1, len(sites)))
        prod, reports = compute_radar_vision(
            surface, grid, sites, mode,
            self.parameterAsDouble(parameters, TARGET_ALT_AGL, context),
            self.parameterAsDouble(parameters, REFRACTION_K, context),
            progress=C.Stage(feedback, 0, 95), is_canceled=feedback.isCanceled)
        for r in reports:
            if r.used:
                feedback.pushInfo("  {}: Z_radar {:.1f} m AMSL, visible {:.2f} km2".format(
                    r.name, r.z_radar, r.visible_km2))
            else:
                feedback.pushWarning("  {}: {}".format(r.name, r.message))
        if not any(r.used for r in reports):
            raise QgsProcessingException(self.tr("No radar site lies on valid surface cells."))
        if feedback.isCanceled():
            return {}

        results = {}
        mode_lbl = "geometric LoS" if mode != MODE_COMPLEX else "refracted LoS"
        C.write_raster(self, parameters, OUTPUT_VISIBILITY, context, prod["visibility"], grid, wkt,
                       results, self.tr("Radar visibility ({})").format(mode_lbl), styling.visibility)
        if mode == MODE_COMPLEX:
            C.write_raster(self, parameters, OUTPUT_LOSS_DB, context, prod["loss_db"], grid, wkt,
                           results, self.tr("Radar diffraction loss (dB)"), styling.attenuation)
            C.write_raster(self, parameters, OUTPUT_ZONES, context, prod["zones"], grid, wkt,
                           results, self.tr("Radar Vision zones"), styling.zones)
            z = prod["zones"]
            ok = z == z
            for code, lbl in ((1, "Direct"), (2, "Spillover"), (3, "Blind"), (0, "Out of range")):
                feedback.pushInfo("  Zone {} {}: {:.1f}%".format(code, lbl, 100.0 * (z[ok] == code).mean()))
        return results
