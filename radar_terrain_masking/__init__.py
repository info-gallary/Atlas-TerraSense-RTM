"""Radar Terrain Masking - QGIS Processing plugin entry point."""


def classFactory(iface):  # noqa: N802 (QGIS API name)
    from .plugin import RadarTerrainMaskingPlugin

    return RadarTerrainMaskingPlugin(iface)
