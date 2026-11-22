"""One-click pipeline: Modules A-G, composite cost and EMCON least-cost path."""

import numpy as np
from qgis.core import QgsProcessing, QgsProcessingException, QgsProcessingParameterFeatureSink

from ..core.cost import composite_cost, normalize_minmax
from ..core.flight_floor import flight_floor
from ..core.routing import plan_route
from ..core.terrain import local_std, power_factor, trn_penalty
from . import common as C
from . import styling
from .workflow import FORMULA_HELP, run_coverage, write_route


class FullPipelineAlgorithm(C.RTMAlgorithm):
    GROUP = ("pipeline", "One-click pipeline")
    HELP = ("""<p><b>Complete 3D terrain-aspect radar occlusion &amp; low-altitude trajectory
workflow</b> in one run: flight floor &rarr; refracted line-of-sight &rarr; aspect exposure &rarr;
knife-edge diffraction &rarr; TRN penalty &rarr; composite friction surface &rarr; anisotropic
least-cost EMCON route.</p>
<p><b>Minimum input</b>: a projected DSM (metres) and a radar point layer. Add start/target nodes
to get the trajectory. Field names <code>h_radar</code>, <code>f_GHz</code>, <code>max_range</code>
(km) and <code>weight</code> are picked up automatically.</p>""" + FORMULA_HELP +
            """<p>Intermediate rasters marked <i>[optional]</i> are skipped unless you choose an output.
All step-by-step modules are also available individually in the toolbox.</p>""")

    def name(self):
        return "full_pipeline"

    def displayName(self):
        return self.tr("Radar terrain masking - full pipeline (A-G + route)")

    def initAlgorithm(self, config=None):
        C.add_surface_params(self)
        C.add_emitter_params(self)
        C.add_flight_floor_params(self)
        C.add_coverage_params(self)
        C.add_trn_params(self)
        C.add_cost_params(self)
        C.add_route_params(self, nodes_optional=True)
        C.add_processing_cell(self)
        self.addParameter(C.raster_out(C.OUT_COST, self.tr("Composite friction surface C_total")))
        self.addParameter(C.raster_out(C.OUT_ATT, self.tr("Continuous radar attenuation (dB)")))
        self.addParameter(C.raster_out(C.OUT_VIS, self.tr("Radar visibility V")))
        self.addParameter(QgsProcessingParameterFeatureSink(
            C.OUT_ROUTE, self.tr("EMCON trajectory (3D LineStringZ)"),
            QgsProcessing.TypeVectorLine, QgsProcessing.TEMPORARY_OUTPUT, True, True))
        for key, label in ((C.OUT_Z, "Z_target flight floor [optional]"),
                           (C.OUT_LEAK, "Diffraction leakage L [optional]"),
                           (C.OUT_SLOPE, "Slope exposure S [optional]"),
                           (C.OUT_ILLUM, "Radar illumination I [optional]"),
                           (C.OUT_AZ, "Dominant radar azimuth [optional]"),
                           (C.OUT_SIGMA, "Terrain heterogeneity sigma [optional]"),
                           (C.OUT_TRN, "TRN penalty P_TRN [optional]"),
                           (C.OUT_POWER, "Air-density power factor [optional]")):
            self.addParameter(C.raster_out(key, self.tr(label), False))

    def processAlgorithm(self, parameters, context, feedback):
        p = lambda k: self.parameterAsDouble(parameters, k, context)  # noqa: E731
        dsm_layer = self.parameterAsRasterLayer(parameters, C.DSM, context)
        crs = dsm_layer.crs()

        # ---- inputs ------------------------------------------------------- #
        feedback.setProgressText(self.tr("Loading elevation data..."))
        dsm, grid, wkt = C.load_reference(dsm_layer, p(C.PROC_CELL), feedback)
        dem = C.load_aligned(self.parameterAsRasterLayer(parameters, C.DEM, context), grid, wkt, "DEM")
        feedback.setProgress(3)

        # ---- Module A ------------------------------------------------------ #
        sector, lac, loc = C.read_flight_floor_params(self, parameters, context)
        z, notes = flight_floor(sector, dsm, dem, lac, loc)
        for n in notes:
            feedback.pushWarning(n)
        feedback.pushInfo(self.tr("Module A: {} flight floor computed.").format(sector))

        # ---- Modules B, C, D ---------------------------------------------- #
        prod, _, _ = run_coverage(self, parameters, context, feedback, dsm, dem, z, grid, wkt,
                                  crs, C.Stage(feedback, 5, 70))
        if feedback.isCanceled():
            return {}

        # ---- Module F ------------------------------------------------------ #
        feedback.setProgressText(self.tr("Module F: terrain heterogeneity..."))
        kernel = self.parameterAsInt(parameters, C.KERNEL, context) | 1
        t_min = p(C.T_MIN)
        sigma = local_std(dsm, kernel)
        p_trn = trn_penalty(sigma, t_min, p(C.P_TRN))
        feedback.setProgress(75)

        # ---- wind + composite ---------------------------------------------- #
        wind = C.load_aligned(self.parameterAsRasterLayer(parameters, C.WIND, context), grid, wkt,
                              "Wind shear")
        if wind is not None and self.parameterAsBool(parameters, C.NORMALIZE_WIND, context):
            wind = normalize_minmax(wind)
        valid = np.isfinite(dsm) & np.isfinite(z)
        cost, means = composite_cost(grid.shape, p(C.C_BASE), prod["visibility"], p(C.W_LOS),
                                     prod["leakage"], p(C.W_DIFF), prod["slope_exposure"],
                                     p(C.W_ASP), wind, p(C.W_WIND), p_trn, valid)
        feedback.pushInfo(self.tr("Composite cost - mean contribution per term:"))
        for k, v in means.items():
            feedback.pushInfo("  {}: {:.3f}".format(k, v))

        # ---- Module G ------------------------------------------------------ #
        rho = p(C.RHO_LOCAL)
        power = power_factor(z, rho if rho > 0 else None)
        feedback.setProgress(80)

        results = {}
        # ---- routing ------------------------------------------------------- #
        nodes = C.read_nodes(self, parameters, context, crs)
        if nodes is not None:
            feedback.setProgressText(self.tr("Solving anisotropic least-cost path..."))
            waypoints, ids = nodes
            rparams = C.read_route_params(self, parameters, context, t_min)
            try:
                legs, _ = plan_route(
                    cost, z, grid, waypoints, rparams, prod["illumination"], prod["azimuth"],
                    power, {"visibility": prod["visibility"],
                            "attenuation_db": prod["attenuation_db"], "sigma_terrain": sigma},
                    corridor_m=p(C.CORRIDOR), routing_cell=p(C.ROUTING_CELL),
                    log=feedback.pushWarning, is_canceled=feedback.isCanceled)
            except ValueError as e:
                raise QgsProcessingException(str(e))
            write_route(self, parameters, context, feedback, legs, ids, crs, results)
        else:
            feedback.pushInfo(self.tr("No start/target nodes given - trajectory skipped."))
        feedback.setProgress(92)

        # ---- outputs ------------------------------------------------------- #
        feedback.setProgressText(self.tr("Writing rasters..."))
        out = [
            (C.OUT_COST, cost, "C_total friction surface", styling.cost_style(cost)),
            (C.OUT_ATT, prod["attenuation_db"], "Radar attenuation (dB)", styling.attenuation),
            (C.OUT_VIS, prod["visibility"], "Radar visibility V", styling.visibility),
            (C.OUT_Z, z, "Z_target flight floor ({})".format(sector), None),
            (C.OUT_LEAK, prod["leakage"], "Diffraction leakage L", styling.leakage),
            (C.OUT_SLOPE, prod["slope_exposure"], "Slope exposure S", styling.slope_exposure),
            (C.OUT_ILLUM, prod["illumination"], "Radar illumination I", styling.illumination),
            (C.OUT_AZ, prod["azimuth"], "Dominant radar azimuth", None),
            (C.OUT_SIGMA, sigma, "Terrain heterogeneity sigma", None),
            (C.OUT_TRN, p_trn, "TRN penalty P_TRN", styling.trn),
            (C.OUT_POWER, power, "Air-density power factor", None),
        ]
        for key, arr, label, style in out:
            C.write_raster(self, parameters, key, context, arr, grid, wkt, results,
                           self.tr(label), style)
        feedback.setProgress(100)
        return results
