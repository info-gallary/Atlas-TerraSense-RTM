"""QGIS plugin wrapper: registers the provider and adds menu/toolbar shortcuts."""

from qgis.core import QgsApplication
from qgis.PyQt.QtWidgets import QAction

from .algorithms.common import plugin_icon
from .provider import PROVIDER_ID, RadarTerrainProvider

MENU = "&Radar Terrain Masking"


class RadarTerrainMaskingPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.provider = None
        self.actions = []

    def initProcessing(self):  # noqa: N802 (QGIS API name)
        self.provider = RadarTerrainProvider()
        QgsApplication.processingRegistry().addProvider(self.provider)

    def initGui(self):  # noqa: N802
        self.initProcessing()
        icon = plugin_icon()
        entries = [
            ("Full radar-masking pipeline (A-G + route)...", "full_pipeline", True),
            ("Radar Vision - dual-mode LoS / diffraction...", "radar_vision", True),
            ("Radar occlusion & diffraction (B-D)...", "radar_coverage", False),
            ("EMCON least-cost trajectory...", "emcon_route", False),
        ]
        for text, alg, toolbar in entries:
            action = QAction(icon, text, self.iface.mainWindow())
            action.triggered.connect(lambda _=False, a=alg: self.open_algorithm(a))
            self.iface.addPluginToRasterMenu(MENU, action)
            if toolbar:
                self.iface.addToolBarIcon(action)
            self.actions.append((action, toolbar))

    def unload(self):
        for action, toolbar in self.actions:
            self.iface.removePluginRasterMenu(MENU, action)
            if toolbar:
                self.iface.removeToolBarIcon(action)
        self.actions = []
        if self.provider is not None:
            QgsApplication.processingRegistry().removeProvider(self.provider)
            self.provider = None

    @staticmethod
    def open_algorithm(name):
        import processing

        processing.execAlgorithmDialog("{}:{}".format(PROVIDER_ID, name))
