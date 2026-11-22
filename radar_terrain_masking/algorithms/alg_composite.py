"""Section 4 - unified multi-criteria friction surface C_total."""

import numpy as np
from qgis.core import QgsProcessingParameterRasterLayer

from ..core.cost import composite_cost, normalize_minmax
from . import common as C
from . import styling

IN_VIS, IN_LEAK, IN_SLOPE, IN_TRN = "VISIBILITY_IN", "LEAKAGE_IN", "SLOPE_IN", "TRN_IN"


class CompositeCostAlgorithm(C.RTMAlgorithm):
    HELP = """<p><b>Master composite cost raster (spec eq. 8).</b></p>
<p>C_total = C_base + W_los&middot;V + W_diff&middot;L + W_asp&middot;S + W_wind&middot;Wind_Shear + P_TRN</p>
<p>V, L and S come from <i>B-D Radar occlusion</i>, P_TRN from <i>F - TRN penalty</i>. All layers are
resampled onto the visibility grid. Optional layers left empty contribute 0; NoData inside an
optional layer also contributes 0. Cells where V is NoData become NoData (impassable).</p>"""

    def name(self):
        return "composite_cost"

    def displayName(self):
        return self.tr("Unified friction surface (C_total)")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(IN_VIS, self.tr("Radar visibility V")))
        self.addParameter(QgsProcessingParameterRasterLayer(
            IN_LEAK, self.tr("Diffraction leakage L [optional]"), optional=True))
        self.addParameter(QgsProcessingParameterRasterLayer(
            IN_SLOPE, self.tr("Slope exposure S [optional]"), optional=True))
        self.addParameter(QgsProcessingParameterRasterLayer(
            IN_TRN, self.tr("TRN penalty P_TRN [optional]"), optional=True))
        C.add_cost_params(self)
        self.addParameter(C.raster_out(C.OUT_COST, self.tr("Composite friction C_total")))

    def processAlgorithm(self, parameters, context, feedback):
        vis_layer = self.parameterAsRasterLayer(parameters, IN_VIS, context)
        vis, grid, wkt = C.load_reference(vis_layer, 0.0, feedback, "Visibility")

        def aux(key, label, resample="bilinear"):
            return C.load_aligned(self.parameterAsRasterLayer(parameters, key, context),
                                  grid, wkt, label, resample)

        leak = aux(IN_LEAK, "Leakage")
        slope = aux(IN_SLOPE, "Slope exposure")
        trn = aux(IN_TRN, "TRN penalty", "nearest")
        wind = aux(C.WIND, "Wind shear")
        if wind is not None:
            if np.isnan(wind).mean() > 0.01:
                feedback.pushWarning(self.tr("Wind grid does not cover the full extent; uncovered "
                                             "cells contribute 0."))
            if self.parameterAsBool(parameters, C.NORMALIZE_WIND, context):
                wind = normalize_minmax(wind)
        p = lambda k: self.parameterAsDouble(parameters, k, context)  # noqa: E731
        cost, means = composite_cost(grid.shape, p(C.C_BASE), vis, p(C.W_LOS), leak, p(C.W_DIFF),
                                     slope, p(C.W_ASP), wind, p(C.W_WIND), trn,
                                     valid=np.isfinite(vis))
        for k, v in means.items():
            feedback.pushInfo("  mean {}: {:.3f}".format(k, v))
        results = {}
        C.write_raster(self, parameters, C.OUT_COST, context, cost, grid, wkt, results,
                       self.tr("C_total friction surface"), styling.cost_style(cost))
        return results
