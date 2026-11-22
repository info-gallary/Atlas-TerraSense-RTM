"""Modules E & G - anisotropic EMCON least-cost trajectory."""

from qgis.core import QgsProcessingException, QgsProcessingParameterRasterLayer

from ..core.routing import plan_route
from ..core.terrain import power_factor
from . import common as C
from .workflow import write_route

IN_COST, IN_ILLUM, IN_AZ = "COST_IN", "ILLUMINATION_IN", "AZIMUTH_IN"
IN_VIS, IN_ATT, IN_SIGMA = "VISIBILITY_IN", "ATTENUATION_IN", "SIGMA_IN"


class EmconRouteAlgorithm(C.RTMAlgorithm):
    HELP = """<p><b>Anisotropic least-cost EMCON trajectory (8-neighbour Dijkstra).</b></p>
<p>Edge weight i&rarr;j = L<sub>ij</sub> &middot; (C<sub>i</sub>+C<sub>j</sub>)/2 &middot; F<sub>slope</sub> &middot; F<sub>Doppler</sub> &middot; F<sub>power</sub></p>
<ul><li><b>F<sub>slope</sub></b> (Module G): UAS 1 + &alpha;&middot;max(0,tan&theta;) + &beta;&middot;max(0,-tan&theta;) using the Z_target
gradient; infantry S<sub>flat</sub>/S<sub>Tobler</sub>, S = 6&middot;exp(-3.5&middot;|tan&theta;+0.05|) km/h.</li>
<li><b>F<sub>Doppler</sub></b> (Module E): 1 + W_dop &middot; I &middot; clip((V&middot;|cos(&psi;-Az)| - MDV)/(V - MDV), 0, 1) - moves
tangential to the radar look angle (or slower than the MDV) are cheapest. Needs the illumination
and azimuth rasters from <i>B-D</i>.</li>
<li><b>F<sub>power</sub></b> (Module G, UAS): &radic;(&rho;<sub>0</sub>/&rho;<sub>local</sub>), &rho; from the ISA at Z_target or fixed.</li></ul>
<p>Nodes are visited in order (start, optional waypoints, target). The output is a 3D LineStringZ
(Z = Z_target) per leg with length, time, line-of-sight exposure, minimum attenuation, peak radial
velocity, INS drift (E_drift = &sigma;<sub>INS</sub>&middot;t) and the longest featureless (no-TRN) gap.
Save it as GeoPackage for the spec's .gpkg deliverable.</p>"""

    def name(self):
        return "emcon_route"

    def displayName(self):
        return self.tr("E/G - EMCON least-cost trajectory")

    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(IN_COST, self.tr("Composite cost C_total")))
        self.addParameter(QgsProcessingParameterRasterLayer(
            C.Z_TARGET_IN, self.tr("Z_target flight altitude (Module A)")))
        self.addParameter(QgsProcessingParameterRasterLayer(
            IN_ILLUM, self.tr("Radar illumination I [optional, enables Doppler]"), optional=True))
        self.addParameter(QgsProcessingParameterRasterLayer(
            IN_AZ, self.tr("Dominant radar azimuth [optional, enables Doppler]"), optional=True))
        self.addParameter(C.advanced(QgsProcessingParameterRasterLayer(
            IN_VIS, self.tr("Radar visibility V [optional, statistics]"), optional=True)))
        self.addParameter(C.advanced(QgsProcessingParameterRasterLayer(
            IN_ATT, self.tr("Radar attenuation dB [optional, statistics]"), optional=True)))
        self.addParameter(C.advanced(QgsProcessingParameterRasterLayer(
            IN_SIGMA, self.tr("Terrain heterogeneity sigma [optional, statistics]"), optional=True)))
        self.addParameter(C.advanced(C.number(C.T_MIN, self.tr("TRN threshold T_min (m)"), 1.5, 0.0)))
        C.add_route_params(self)
        C.add_route_output(self)

    def processAlgorithm(self, parameters, context, feedback):
        cost_layer = self.parameterAsRasterLayer(parameters, IN_COST, context)
        cost, grid, wkt = C.load_reference(cost_layer, 0.0, feedback, "C_total")

        def aux(key, label, resample="bilinear"):
            return C.load_aligned(self.parameterAsRasterLayer(parameters, key, context),
                                  grid, wkt, label, resample)

        z = aux(C.Z_TARGET_IN, "Z_target")
        illum, az = aux(IN_ILLUM, "Illumination"), aux(IN_AZ, "Azimuth", "nearest")
        if (illum is None) != (az is None):
            feedback.pushWarning(self.tr("Doppler term needs both illumination and azimuth - disabled."))
            illum = az = None
        layers = {"visibility": aux(IN_VIS, "Visibility", "nearest"),
                  "attenuation_db": aux(IN_ATT, "Attenuation"),
                  "sigma_terrain": aux(IN_SIGMA, "Sigma")}
        nodes = C.read_nodes(self, parameters, context, cost_layer.crs())
        if nodes is None:
            raise QgsProcessingException(self.invalidSourceError(parameters, C.NODES))
        waypoints, ids = nodes
        t_min = self.parameterAsDouble(parameters, C.T_MIN, context)
        rparams = C.read_route_params(self, parameters, context, t_min)
        rho = self.parameterAsDouble(parameters, C.RHO_LOCAL, context)
        power = power_factor(z, rho if rho > 0 else None)
        feedback.setProgressText(self.tr("Building graph and solving Dijkstra..."))
        try:
            legs, _ = plan_route(
                cost, z, grid, waypoints, rparams, illum, az, power, layers,
                corridor_m=self.parameterAsDouble(parameters, C.CORRIDOR, context),
                routing_cell=self.parameterAsDouble(parameters, C.ROUTING_CELL, context),
                log=feedback.pushWarning, is_canceled=feedback.isCanceled)
        except ValueError as e:
            raise QgsProcessingException(str(e))
        results = {}
        write_route(self, parameters, context, feedback, legs, ids, cost_layer.crs(), results)
        return results
