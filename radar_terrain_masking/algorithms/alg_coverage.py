"""Modules B, C, D - radar occlusion, aspect exposure and knife-edge diffraction."""

from qgis.core import QgsProcessingParameterRasterLayer

from ..core.flight_floor import flight_floor
from . import common as C
from . import styling
from .workflow import run_coverage


class RadarCoverageAlgorithm(C.RTMAlgorithm):
    HELP = """<p><b>Modules B-D - Radar occlusion &amp; continuous attenuation.</b></p>
<p><b>B</b> - every emitter is ray-traced with the k-factor effective Earth radius
(R_eff = k&middot;6 371 000 m, drop = d&sup2;/2R_eff). The antenna sits at DEM (or DSM) + h_radar,
the DSM occludes and targets fly at Z_target (Module A, or a supplied Z_target raster).</p>
<p><b>C</b> - Slope_Exposure_Angle = |Aspect - Radar_Azimuth| wrapped to 0-180&deg;.
The <i>slope exposure</i> output is (angle/180) &times; illumination (0-1).</p>
<p><b>D</b> - for each cell the dominant knife edge gives &nu; = h&middot;&radic;(2/&lambda;(1/d1+1/d2)) and the
loss J(&nu;). Shadow cells receive a leakage index L in [0,1] (1 at the shadow boundary,
0 at A_mask dB, or 1 - D_shadow/D_max with the EDT model); P_diff = W_diff&middot;L.</p>
<p>Emitter attributes (h_radar, f_GHz, max_range, weight) are read from the chosen
fields; missing values fall back to the defaults. Multi-emitter aggregation: maximum
(worst case) or weighted sum.</p>
<p><b>Outputs</b>: visibility V, attenuation (dB, min over emitters, NoData beyond range),
leakage L, slope exposure S, illumination I (1 = LoS, L in shadow), dominant-radar azimuth
(used by the Doppler router), optional exposure angle and dominant emitter id.</p>"""

    def name(self):
        return "radar_coverage"

    def displayName(self):
        return self.tr("B-D - Radar occlusion, aspect exposure & diffraction")

    def initAlgorithm(self, config=None):
        C.add_surface_params(self)
        self.addParameter(QgsProcessingParameterRasterLayer(
            C.Z_TARGET_IN, self.tr("Z_target raster from Module A [optional - else computed]"),
            optional=True))
        C.add_flight_floor_params(self)
        C.add_emitter_params(self)
        C.add_coverage_params(self)
        C.add_processing_cell(self)
        self.addParameter(C.raster_out(C.OUT_VIS, self.tr("Radar visibility V")))
        self.addParameter(C.raster_out(C.OUT_ATT, self.tr("Continuous radar attenuation (dB)")))
        self.addParameter(C.raster_out(C.OUT_LEAK, self.tr("Diffraction leakage L (0-1)")))
        self.addParameter(C.raster_out(C.OUT_SLOPE, self.tr("Slope exposure S (0-1)")))
        self.addParameter(C.raster_out(C.OUT_ILLUM, self.tr("Radar illumination I (0-1)")))
        self.addParameter(C.raster_out(C.OUT_AZ, self.tr("Dominant radar azimuth (deg)")))
        self.addParameter(C.raster_out(C.OUT_ANGLE, self.tr("Slope exposure angle (deg)"), False))
        self.addParameter(C.raster_out(C.OUT_DOM, self.tr("Dominant emitter id"), False))

    def processAlgorithm(self, parameters, context, feedback):
        dsm_layer = self.parameterAsRasterLayer(parameters, C.DSM, context)
        cell = self.parameterAsDouble(parameters, C.PROC_CELL, context)
        dsm, grid, wkt = C.load_reference(dsm_layer, cell, feedback)
        dem = C.load_aligned(self.parameterAsRasterLayer(parameters, C.DEM, context), grid, wkt, "DEM")
        z_layer = self.parameterAsRasterLayer(parameters, C.Z_TARGET_IN, context)
        if z_layer is not None:
            z = C.load_aligned(z_layer, grid, wkt, "Z_target")
        else:
            sector, lac, loc = C.read_flight_floor_params(self, parameters, context)
            z, notes = flight_floor(sector, dsm, dem, lac, loc)
            for n in notes:
                feedback.pushWarning(n)
        products, _, _ = run_coverage(self, parameters, context, feedback, dsm, dem, z, grid,
                                      wkt, dsm_layer.crs(), C.Stage(feedback, 2, 95))
        if feedback.isCanceled():
            return {}
        results = {}
        out = [
            (C.OUT_VIS, "visibility", "Radar visibility V", styling.visibility),
            (C.OUT_ATT, "attenuation_db", "Radar attenuation (dB)", styling.attenuation),
            (C.OUT_LEAK, "leakage", "Diffraction leakage L", styling.leakage),
            (C.OUT_SLOPE, "slope_exposure", "Slope exposure S", styling.slope_exposure),
            (C.OUT_ILLUM, "illumination", "Radar illumination I", styling.illumination),
            (C.OUT_AZ, "azimuth", "Dominant radar azimuth", None),
            (C.OUT_ANGLE, "exposure_angle", "Slope exposure angle", None),
            (C.OUT_DOM, "dominant_emitter", "Dominant emitter id", None),
        ]
        for key, prod, label, style in out:
            C.write_raster(self, parameters, key, context, products[prod], grid, wkt, results,
                           self.tr(label), style)
        return results
