"""Render the PNG icon and package the plugin as an installable QGIS zip.

    python-qgis.bat scripts\\build_plugin.py

Produces ``dist/radar_terrain_masking-<version>.zip`` (install via
Plugins > Manage and Install Plugins > Install from ZIP).
"""

import configparser
import os
import shutil
import sys
import zipfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PLUGIN = "radar_terrain_masking"
SRC = os.path.join(ROOT, PLUGIN)
DIST = os.path.join(ROOT, "dist")


def render_icon():
    from qgis.core import QgsApplication
    from qgis.PyQt.QtCore import Qt
    from qgis.PyQt.QtGui import QImage, QPainter
    from qgis.PyQt.QtSvg import QSvgRenderer

    app = QgsApplication([], False)  # noqa: F841 - painting needs an application object
    svg = os.path.join(SRC, "icons", "icon.svg")
    png = os.path.join(SRC, "icons", "icon.png")
    img = QImage(128, 128, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing)
    QSvgRenderer(svg).render(painter)
    painter.end()
    if not img.save(png, "PNG"):
        raise RuntimeError("could not write " + png)
    print("icon:", png)


def clean():
    for dirpath, dirnames, filenames in os.walk(SRC):
        for d in list(dirnames):
            if d == "__pycache__":
                shutil.rmtree(os.path.join(dirpath, d))
                dirnames.remove(d)


def package():
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(SRC, "metadata.txt"), encoding="utf-8")
    version = cfg["general"]["version"]
    os.makedirs(DIST, exist_ok=True)
    out = os.path.join(DIST, "{}-{}.zip".format(PLUGIN, version))
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, _, filenames in os.walk(SRC):
            for f in sorted(filenames):
                if f.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(dirpath, f)
                z.write(full, os.path.relpath(full, ROOT))
        readme = os.path.join(ROOT, "README.md")
        if os.path.exists(readme):
            z.write(readme, os.path.join(PLUGIN, "README.md"))
    print("package:", out, "({:.0f} kB)".format(os.path.getsize(out) / 1024))
    return out


if __name__ == "__main__":
    if "--no-icon" not in sys.argv:
        render_icon()
    clean()
    package()
