"""QGIS Processing algorithms of the Radar Terrain Masking provider."""

from .alg_composite import CompositeCostAlgorithm
from .alg_coverage import RadarCoverageAlgorithm
from .alg_flight_floor import FlightFloorAlgorithm
from .alg_pipeline import FullPipelineAlgorithm
from .alg_route import EmconRouteAlgorithm
from .alg_trn import TerrainNavigationAlgorithm
from .alg_vision import RadarVisionAlgorithm

ALGORITHMS = (
    FullPipelineAlgorithm,
    RadarVisionAlgorithm,
    FlightFloorAlgorithm,
    RadarCoverageAlgorithm,
    TerrainNavigationAlgorithm,
    CompositeCostAlgorithm,
    EmconRouteAlgorithm,
)
