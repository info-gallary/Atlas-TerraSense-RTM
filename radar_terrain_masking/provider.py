"""Processing provider registering all Radar Terrain Masking algorithms."""

import os

from qgis.core import QgsProcessingProvider

from .algorithms import ALGORITHMS
from .algorithms.common import PLUGIN_DIR, plugin_icon

PROVIDER_ID = "radarterrain"


class RadarTerrainProvider(QgsProcessingProvider):
    def id(self):
        return PROVIDER_ID

    def name(self):
        return "Radar Terrain Masking"

    def longName(self):
        return "Radar Terrain Masking & Radar Vision (k-factor, knife-edge, EMCON routing)"

    def icon(self):
        return plugin_icon()

    def svgIconPath(self):
        return os.path.join(PLUGIN_DIR, "icons", "icon.svg")

    def loadAlgorithms(self):
        for cls in ALGORITHMS:
            self.addAlgorithm(cls())
