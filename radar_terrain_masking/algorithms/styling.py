"""Automatic symbology for output layers (applied when QGIS loads them)."""

import math

import numpy as np
from qgis.core import (
    QgsColorRampShader,
    QgsLineSymbol,
    QgsProcessingLayerPostProcessorInterface,
    QgsRasterLayer,
    QgsRasterShader,
    QgsSingleBandPseudoColorRenderer,
    QgsSingleSymbolRenderer,
    QgsVectorLayer,
)
from qgis.PyQt.QtGui import QColor

_KEEP_ALIVE = []  # post-processors must outlive processAlgorithm()
INF = float("inf")
CLEAR = (0, 0, 0, 0)


class _PostProcessor(QgsProcessingLayerPostProcessorInterface):
    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def postProcessLayer(self, layer, context, feedback):  # noqa: N802
        try:
            self.fn(layer)
        except Exception as e:  # noqa: BLE001 - styling must never fail a run
            feedback.reportError("Could not style '{}': {}".format(layer.name(), e))


def attach(context, dest, name=None, style=None):
    """Rename and style an output when it is loaded on completion."""
    if not dest or not context.willLoadLayerOnCompletion(dest):
        return
    details = context.layerToLoadOnCompletionDetails(dest)
    if name:
        details.name = name
        if hasattr(details, "forceName"):
            details.forceName = True
    if style is not None:
        pp = _PostProcessor(style)
        _KEEP_ALIVE.append(pp)
        details.setPostProcessor(pp)


# --------------------------------------------------------------------------- #
def _pseudocolor(layer, items, discrete=False, opacity=1.0):
    if not isinstance(layer, QgsRasterLayer):
        return
    shader = QgsColorRampShader()
    shader.setColorRampType(QgsColorRampShader.Discrete if discrete
                            else QgsColorRampShader.Interpolated)
    shader.setColorRampItemList([
        QgsColorRampShader.ColorRampItem(float(v), QColor(*c), label) for v, c, label in items])
    finite = [v for v, _, _ in items if math.isfinite(v)]
    shader.setMinimumValue(min(finite))
    shader.setMaximumValue(max(finite))
    raster_shader = QgsRasterShader()
    raster_shader.setRasterShaderFunction(shader)
    renderer = QgsSingleBandPseudoColorRenderer(layer.dataProvider(), 1, raster_shader)
    renderer.setClassificationMin(min(finite))
    renderer.setClassificationMax(max(finite))
    renderer.setOpacity(opacity)
    layer.setRenderer(renderer)
    layer.triggerRepaint()


def visibility(layer):
    _pseudocolor(layer, [(0.5, CLEAR, "Radar shadow (V = 0)"),
                         (1.5, (220, 30, 30, 170), "Direct line of sight (V = 1)"),
                         (INF, (120, 0, 0, 210), "Seen by several radars (sum mode)")], True)


def attenuation(layer):
    _pseudocolor(layer, [(0.0, (215, 25, 28), "0 dB - clear line of sight"),
                         (6.03, (253, 174, 97), "6 dB - grazing / shadow edge"),
                         (20.5, (255, 255, 191), "20.5 dB - deep shadow onset"),
                         (30.0, (166, 217, 106), "30 dB - masked"),
                         (60.0, (26, 150, 65), ">= 60 dB")], False, 0.85)


def unit_ramp(color):
    def _style(layer):
        _pseudocolor(layer, [(0.0, CLEAR, "0"), (1.0, color, "1")], False, 0.9)
    return _style


leakage = unit_ramp((118, 42, 131, 220))
slope_exposure = unit_ramp((230, 85, 13, 220))
illumination = unit_ramp((215, 25, 28, 200))


def trn(layer):
    _pseudocolor(layer, [(0.5, CLEAR, "Feature-rich terrain (TRN available)"),
                         (INF, (49, 130, 189, 170), "Featureless terrain (P_TRN)")], True)


def zones(layer):
    _pseudocolor(layer, [(0.5, (150, 150, 150, 60), "Outside radar range"),
                         (1.5, (215, 25, 28, 200), "Class 1 - Direct illuminated vision"),
                         (2.5, (253, 174, 97, 200), "Class 2 - Diffraction spillover"),
                         (INF, (26, 150, 65, 200), "Class 3 - Deep radar blind zone")], True)


def cost_style(array):
    """Interpolated ramp with percentile stops (cost is strongly skewed)."""
    data = np.asarray(array, dtype=np.float64)
    data = data[np.isfinite(data)]
    if data.size == 0:
        return None
    qs = np.unique(np.percentile(data, [0, 50, 80, 95, 100]))
    colors = [(68, 1, 84), (59, 82, 139), (33, 145, 140), (94, 201, 98), (253, 231, 37)]
    if qs.size == 1:
        qs = np.array([qs[0], qs[0] + 1])
    pick = np.linspace(0, len(colors) - 1, qs.size).round().astype(int)
    items = [(float(q), colors[i], "{:.1f}".format(q)) for q, i in zip(qs, pick)]

    def _style(layer):
        _pseudocolor(layer, items, False, 1.0)
    return _style


def route(layer):
    if not isinstance(layer, QgsVectorLayer):
        return
    sym = QgsLineSymbol.createSimple({"line_color": "255,0,255", "line_width": "0.9",
                                      "capstyle": "round", "joinstyle": "round"})
    layer.setRenderer(QgsSingleSymbolRenderer(sym))
    layer.triggerRepaint()
