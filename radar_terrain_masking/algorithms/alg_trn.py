"""Module F - terrain heterogeneity and TRN navigation-loss penalty."""

from ..core.terrain import local_std, trn_penalty
from . import common as C
from . import styling


class TerrainNavigationAlgorithm(C.RTMAlgorithm):
    HELP = """<p><b>Module F - Navigation drift &amp; topographic variance (GNSS-denied).</b></p>
<p>&sigma;<sub>terrain</sub>(x,y) = moving-window standard deviation of the DSM (default 5&times;5).
Cells with &sigma; &lt; T_min (default 1.5 m) cannot support terrain-referenced navigation and
receive the penalty P_TRN; all other cells get 0.</p>
<p>The window statistic is computed with box filters in float64 on a de-meaned surface - identical
to <code>generic_filter(np.std)</code> but orders of magnitude faster.</p>"""

    def name(self):
        return "trn_penalty"

    def displayName(self):
        return self.tr("F - Terrain heterogeneity & TRN penalty")

    def initAlgorithm(self, config=None):
        C.add_surface_params(self, dem=False)
        C.add_trn_params(self)
        C.add_processing_cell(self)
        self.addParameter(C.raster_out(C.OUT_SIGMA, self.tr("Terrain heterogeneity sigma (m)")))
        self.addParameter(C.raster_out(C.OUT_TRN, self.tr("TRN navigation-loss penalty P_TRN")))

    def processAlgorithm(self, parameters, context, feedback):
        dsm_layer = self.parameterAsRasterLayer(parameters, C.DSM, context)
        cell = self.parameterAsDouble(parameters, C.PROC_CELL, context)
        dsm, grid, wkt = C.load_reference(dsm_layer, cell, feedback)
        kernel = self.parameterAsInt(parameters, C.KERNEL, context)
        if kernel % 2 == 0:
            kernel += 1
            feedback.pushWarning(self.tr("Window size must be odd - using {}.").format(kernel))
        sigma = local_std(dsm, kernel)
        t_min = self.parameterAsDouble(parameters, C.T_MIN, context)
        p = trn_penalty(sigma, t_min, self.parameterAsDouble(parameters, C.P_TRN, context))
        valid = sigma == sigma
        feedback.pushInfo(self.tr("Featureless cells (sigma < {:.2f} m): {:.1f}%")
                          .format(t_min, 100.0 * (sigma[valid] < t_min).mean() if valid.any() else 0))
        results = {}
        C.write_raster(self, parameters, C.OUT_SIGMA, context, sigma, grid, wkt, results,
                       self.tr("Terrain heterogeneity sigma"))
        C.write_raster(self, parameters, C.OUT_TRN, context, p, grid, wkt, results,
                       self.tr("TRN penalty P_TRN"), styling.trn)
        return results
