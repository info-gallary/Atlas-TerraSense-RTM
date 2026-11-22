"""Module A - adaptive 3D flight floor."""

from ..core.flight_floor import flight_floor
from . import common as C


class FlightFloorAlgorithm(C.RTMAlgorithm):
    HELP = """<p><b>Module A - Adaptive 3D flight floor buffer.</b> Computes the target
flight altitude Z_target (AMSL) for every cell.</p>
<ul><li><b>LAC</b>: Z_target = DSM + 3.0 m (surface-hugging over rock, maximises ground clutter).</li>
<li><b>LoC</b>: Z_target = DEM + H_buffer, H_buffer in [5, 7] m (bare-earth clearance).
If no DEM is given the DSM is used and a warning is issued.</li></ul>
<p>The DEM is resampled onto the DSM grid automatically.</p>"""

    def name(self):
        return "flight_floor"

    def displayName(self):
        return self.tr("A - Adaptive flight floor (Z_target)")

    def initAlgorithm(self, config=None):
        C.add_surface_params(self)
        C.add_flight_floor_params(self)
        C.add_processing_cell(self)
        self.addParameter(C.raster_out(C.OUT_Z, self.tr("Z_target flight altitude (m AMSL)")))

    def processAlgorithm(self, parameters, context, feedback):
        dsm_layer = self.parameterAsRasterLayer(parameters, C.DSM, context)
        cell = self.parameterAsDouble(parameters, C.PROC_CELL, context)
        dsm, grid, wkt = C.load_reference(dsm_layer, cell, feedback)
        dem = C.load_aligned(self.parameterAsRasterLayer(parameters, C.DEM, context), grid, wkt, "DEM")
        sector, lac, loc = C.read_flight_floor_params(self, parameters, context)
        z, notes = flight_floor(sector, dsm, dem, lac, loc)
        for n in notes:
            feedback.pushWarning(n)
        results = {}
        C.write_raster(self, parameters, C.OUT_Z, context, z, grid, wkt, results,
                       self.tr("Z_target flight floor ({})").format(sector))
        return results
