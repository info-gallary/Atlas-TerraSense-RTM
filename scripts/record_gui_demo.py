"""Record the software demo: the plugin inside the real QGIS desktop, then the TerraSense portal.

    python-qgis.bat scripts\\record_gui_demo.py      (after scripts\\real_dem_demo.py)

1. Starts the real QGIS desktop (qgis-bin.exe) on Qt's offscreen platform with a throw-away
   profile that has this repository's plugin installed - nothing appears on screen and the
   user's own QGIS profile is never touched.
2. This same file, run inside QGIS via ``--code``, drives the real GUI step by step: the
   Raster menu, the Processing Toolbox, the plugin's algorithm dialogs, Run, the layer panel and
   the attribute table. After every step QGIS grabs its own windows (QWidget.grab), so every
   pixel of the UI is real QGIS output.
3. scripts/record_portal_demo.py then records part 2: the TerraSense portal in a headless
   browser, driven with real mouse and keyboard input (MCP tools, decision brief, evidence trail,
   MCP activity log). It needs a Python with the TerraSense requirements: set TERRASENSE_PYTHON
   if that is not the Python on PATH. RTM_DEMO_NO_PORTAL=1 records the QGIS part only.
4. Post-production adds a mouse pointer, click ripples, captions, gentle zooms, title and chapter
   cards and encodes dist/radar_terrain_masking_qgis_demo.mp4 with ffmpeg (PATH or FFMPEG).
   RTM_KEEP_FRAMES=1 keeps the captured frames; RTM_DEMO_POSTONLY=<qgis frames>;<portal frames>
   re-runs only post-production on them.

Algorithm run times quoted in the captions are measured during the recording.
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time

LW, LH = 1536, 864          # logical size of the QGIS main window
SCALE = "1.5"               # QT_SCALE_FACTOR -> frames are captured at ~2400 x 1350
W, H, FPS = 1920, 1080, 30  # output video
DEM_NAME = "copernicus_glo30_kullu_utm43n.tif"
BOUNDS = (691260, 3540090, 718260, 3567090)


# =========================================================================== #
# 1. capture - runs INSIDE QGIS (qgis-bin.exe --code this_file)
# =========================================================================== #
def capture():  # noqa: C901 - a storyboard is long by nature
    import traceback

    from qgis.core import (QgsBilinearRasterResampler, QgsCategorizedSymbolRenderer, QgsColorRampShader,
                           QgsCoordinateReferenceSystem, QgsCubicRasterResampler, QgsHillshadeRenderer, QgsMarkerSymbol, QgsPalLayerSettings, QgsPointXY, QgsProject,
                           QgsRasterLayer, QgsRasterShader, QgsRectangle, QgsRendererCategory,
                           QgsSingleBandPseudoColorRenderer, QgsTextBufferSettings, QgsTextFormat,
                           QgsVectorLayer, QgsVectorLayerSimpleLabeling)
    from qgis.PyQt.QtCore import QEventLoop, QModelIndex, QPoint, QRect, Qt, QTimer
    from qgis.PyQt.QtGui import QColor, QFont, QImage, QPainter, QPen
    from qgis.PyQt.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QDockWidget, QMenu, QScrollArea,
                                     QTableView, QTextEdit)
    from qgis.utils import iface, plugins

    data, out = os.environ["RTM_DEMO_DATA"], os.environ["RTM_DEMO_FRAMES"]
    logf = open(os.path.join(out, "director.log"), "w", encoding="utf-8")

    def log(*a):
        logf.write(" ".join(str(x) for x in a) + "\n")
        logf.flush()

    prj = QgsProject.instance()
    S = {"cursor": (LW * 0.55, LH * 0.55), "click": 0, "cap": None, "zoom": None, "mark": None}
    KEEP = []

    def later(fn):  # run outside the director's timer (dialogs may start a modal loop)
        KEEP.append(fn)
        QTimer.singleShot(0, fn)

    # ------------------------------------------------------------------ setup
    def setup():
        mw = iface.mainWindow()
        mw.showNormal()
        mw.setGeometry(0, 0, LW, LH)
        docks = {d.objectName(): d for d in mw.findChildren(QDockWidget)}
        log("docks", sorted(docks))
        toolbox = plugins["processing"].toolbox
        for name, d in docks.items():
            d.setVisible(d is toolbox or name == "Layers")
        toolbox.setVisible(True)
        mw.addDockWidget(Qt.RightDockWidgetArea, toolbox)
        layers_dock = docks.get("Layers") or iface.layerTreeView().parentWidget()
        while layers_dock is not None and not isinstance(layers_dock, QDockWidget):
            layers_dock = layers_dock.parentWidget()
        if layers_dock is not None:
            layers_dock.setVisible(True)
            mw.resizeDocks([layers_dock, toolbox], [320, 330], Qt.Horizontal)
        keep_tb = {"mFileToolBar", "mMapNavToolBar", "mAttributesToolBar", "mPluginToolBar", "mLayerToolBar",
                   "mDataSourceManagerToolBar"}
        for tb in mw.findChildren(type(iface.pluginToolBar())):
            if tb.parentWidget() is mw and tb.objectName() not in keep_tb:  # leave panel toolbars alone
                tb.setVisible(False)
        iface.pluginToolBar().setVisible(True)

        prj.setCrs(QgsCoordinateReferenceSystem("EPSG:32643"))
        dem = os.path.join(data, DEM_NAME)
        hs = QgsRasterLayer(dem, "Hillshade")
        r = QgsHillshadeRenderer(hs.dataProvider(), 1, 315.0, 38.0)
        r.setZFactor(1.4)
        r.setMultiDirectional(True)
        hs.setRenderer(r)
        for layer in (hs,):
            layer.resampleFilter().setZoomedInResampler(QgsCubicRasterResampler())
            layer.resampleFilter().setZoomedOutResampler(QgsBilinearRasterResampler())
        col = QgsRasterLayer(dem, "Copernicus GLO-30 DEM (30 m)")
        sh = QgsColorRampShader()
        sh.setColorRampType(QgsColorRampShader.Interpolated)
        stops = [(1200, (64, 104, 60)), (2000, (118, 148, 84)), (2800, (190, 176, 122)),
                 (3500, (158, 126, 94)), (4200, (218, 210, 200)), (4912, (252, 252, 252))]
        sh.setColorRampItemList([QgsColorRampShader.ColorRampItem(v, QColor(*c), "{} m".format(v)) for v, c in stops])
        sh.setMinimumValue(1200)
        sh.setMaximumValue(4912)
        rs = QgsRasterShader()
        rs.setRasterShaderFunction(sh)
        pr = QgsSingleBandPseudoColorRenderer(col.dataProvider(), 1, rs)
        pr.setClassificationMin(1200)
        pr.setClassificationMax(4912)
        pr.setOpacity(0.85)
        col.setRenderer(pr)
        col.setBlendMode(QPainter.CompositionMode_Multiply)
        col.resampleFilter().setZoomedInResampler(QgsCubicRasterResampler())
        col.resampleFilter().setZoomedOutResampler(QgsBilinearRasterResampler())

        radars = QgsVectorLayer(os.path.join(data, "radars.gpkg"), "Radar sites", "ogr")
        radars.renderer().setSymbol(QgsMarkerSymbol.createSimple(
            {"name": "triangle", "color": "227,38,43", "outline_color": "255,255,255", "outline_width": "0.7",
             "size": "5.5"}))
        nodes = QgsVectorLayer(os.path.join(data, "nodes.gpkg"), "Mission nodes (start / target)", "ogr")
        nodes.setRenderer(QgsCategorizedSymbolRenderer("role", [
            QgsRendererCategory("start", QgsMarkerSymbol.createSimple(
                {"name": "circle", "color": "24,176,74", "outline_color": "255,255,255", "outline_width": "0.7",
                 "size": "4.4"}), "Start"),
            QgsRendererCategory("target", QgsMarkerSymbol.createSimple(
                {"name": "star", "color": "255,194,26", "outline_color": "60,42,0", "outline_width": "0.5",
                 "size": "7"}), "Target")]))
        for layer, expr in ((radars, 'left("name", 2)'), (nodes, 'upper("role")')):
            s = QgsPalLayerSettings()
            s.fieldName, s.isExpression, s.dist = expr, True, 1.6
            fmt = QgsTextFormat()
            f = QFont("Segoe UI")
            f.setBold(True)
            fmt.setFont(f)
            fmt.setSize(10.5)
            fmt.setColor(QColor(18, 18, 18))
            b = QgsTextBufferSettings()
            b.setEnabled(True)
            b.setSize(1.3)
            b.setColor(QColor(255, 255, 255, 235))
            fmt.setBuffer(b)
            s.setFormat(fmt)
            layer.setLabeling(QgsVectorLayerSimpleLabeling(s))
            layer.setLabelsEnabled(True)

        prj.addMapLayers([hs, col, radars, nodes], False)
        root = prj.layerTreeRoot()
        root.addLayer(nodes)
        root.addLayer(radars)
        grp = root.addGroup("Terrain - Copernicus GLO-30 (Kullu)")
        grp.addLayer(col)
        grp.addLayer(hs)
        grp.setExpanded(False)
        iface.setActiveLayer(nodes)
        canvas = iface.mapCanvas()
        canvas.setDestinationCrs(QgsCoordinateReferenceSystem("EPSG:32643"))
        canvas.setExtent(START_VIEW)
        iface.messageBar().clearWidgets()
        settle()
        return dict(radars=radars, nodes=nodes, toolbox=toolbox)

    RENDERED = [True]
    # extra room at the bottom keeps START clear of the caption bar added in post-production
    START_VIEW = QgsRectangle(BOUNDS[0] - 400, BOUNDS[1] - 4200, BOUNDS[2] + 400, BOUNDS[3] + 400)

    def settle(timeout=5.0):
        canvas = iface.mapCanvas()
        RENDERED[0] = False
        canvas.refresh()
        t = time.time()
        while not RENDERED[0] and time.time() - t < timeout:
            QApplication.processEvents(QEventLoop.AllEvents, 20)
            time.sleep(0.003)

    # -------------------------------------------------------------- compose
    order = []
    TB = 30  # title bar drawn for frameless offscreen dialogs

    def windows():
        tops = [w for w in QApplication.topLevelWidgets()
                if isinstance(w, (QDialog, QMenu)) and w.isVisible() and w.width() > 4]
        for w in tops:
            if not any(w is o for o in order):
                order.append(w)
        order[:] = [o for o in order if any(o is w for w in tops)]
        return sorted(order, key=lambda w: isinstance(w, QMenu))

    def frame(p, g, w):
        outer = QRect(g.x(), g.y() - TB, g.width(), g.height() + TB)
        p.setPen(Qt.NoPen)
        for i in range(14, 0, -1):
            p.setBrush(QColor(0, 0, 0, 7))
            p.drawRoundedRect(outer.adjusted(-i, -i + 5, i, i + 5), 8 + i, 8 + i)
        p.setBrush(QColor(255, 255, 255))
        p.drawRect(QRect(g.x(), g.y() - TB, g.width(), TB))
        icon = w.windowIcon()
        if not icon.isNull():
            p.drawPixmap(g.x() + 10, g.y() - TB + 7, icon.pixmap(16, 16))
        p.setPen(QColor(30, 30, 30))
        f = QFont("Segoe UI")
        f.setPointSizeF(9.5)
        p.setFont(f)
        p.drawText(QRect(g.x() + 34, g.y() - TB, g.width() - 180, TB), Qt.AlignVCenter | Qt.AlignLeft,
                   w.windowTitle())
        pen = QPen(QColor(60, 60, 60))
        pen.setWidthF(1.1)
        p.setPen(pen)
        cy = g.y() - TB // 2
        x = g.right() - 23
        p.drawLine(x - 5, cy - 5, x + 5, cy + 5)
        p.drawLine(x - 5, cy + 5, x + 5, cy - 5)
        p.drawRect(x - 46 - 5, cy - 5, 10, 10)
        p.drawLine(x - 92 - 5, cy, x - 92 + 5, cy)
        p.setPen(QColor(200, 200, 200))
        p.setBrush(Qt.NoBrush)
        p.drawRect(outer.adjusted(0, 0, -1, -1))

    def compose():
        mw = iface.mainWindow()
        base = mw.grab()
        dpr = base.devicePixelRatio()
        img = QImage(round(LW * dpr), round(LH * dpr), QImage.Format_RGB32)
        img.setDevicePixelRatio(dpr)
        img.fill(QColor(240, 240, 240))
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(0, 0, base)
        for w in windows():
            g = w.geometry()
            if isinstance(w, QMenu):
                p.setPen(Qt.NoPen)
                for i in range(6, 0, -1):
                    p.setBrush(QColor(0, 0, 0, 9))
                    p.drawRoundedRect(g.adjusted(-i, -i + 3, i, i + 3), 4 + i, 4 + i)
            else:
                frame(p, g, w)
            p.drawPixmap(g.topLeft(), w.grab())
        p.end()
        return img, dpr

    # ------------------------------------------------------------- director
    class Director:
        def __init__(self, gen):
            self.gen, self.wait, self.until, self.deadline, self.n = gen, 0, None, 0, 0
            self.meta = open(os.path.join(out, "meta.jsonl"), "w", encoding="utf-8")
            self.timer = QTimer()
            self.timer.setInterval(1)
            self.timer.timeout.connect(self.tick)
            self.done = False
            self.t0 = time.time()

        def advance(self):
            r = next(self.gen)
            if callable(r):
                self.until, self.deadline = r, self.n + 1200
            else:
                self.wait = max(int(r or 1), 1) - 1

        def tick(self):
            if self.done:
                return
            try:
                if self.until is not None:
                    if self.until() or self.n > self.deadline:
                        if self.n > self.deadline:
                            log("deadline hit at frame", self.n)
                        self.until = None
                        self.advance()
                elif self.wait > 0:
                    self.wait -= 1
                else:
                    self.advance()
                self.shoot()
            except StopIteration:
                self.finish()
            except Exception:  # noqa: BLE001
                log(traceback.format_exc())
                self.finish()

        def shoot(self):
            img, dpr = compose()
            if self.n == 0:
                self.meta.write(json.dumps({"head": {"lw": LW, "lh": LH, "dpr": dpr,
                                                     "w": img.width(), "h": img.height()}}) + "\n")
            img.save(os.path.join(out, "f%05d.jpg" % self.n), "JPG", 93)
            self.meta.write(json.dumps({"f": self.n, "c": [round(S["cursor"][0], 1), round(S["cursor"][1], 1)],
                                        "k": S["click"], "cap": S["cap"], "z": S["zoom"], "m": S["mark"]}) + "\n")
            S["click"], S["mark"] = 0, None
            self.n += 1
            if self.n >= 4200:
                raise StopIteration

        def finish(self):
            self.done = True
            self.timer.stop()
            self.meta.close()
            log("frames", self.n, "wall", round(time.time() - self.t0, 1), "s")
            logf.close()
            prj.setDirty(False)
            QTimer.singleShot(300, lambda: os._exit(0))  # plain quit() can hang in QGIS shutdown offscreen

    # -------------------------------------------------------------- helpers
    def ease(t):
        return t * t * (3 - 2 * t)

    def move(to, frames=24, arc=True):
        x0, y0 = S["cursor"]
        x1, y1 = to
        lift = min(36.0, math.hypot(x1 - x0, y1 - y0) * 0.08) if arc else 0.0
        for i in range(1, frames + 1):
            t = ease(i / frames)
            S["cursor"] = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t - math.sin(math.pi * t) * lift)
            yield 1

    def hold(sec):
        yield max(1, int(round(sec * FPS)))

    def click(n=1):
        S["click"] = n

    def cap(kicker, text):
        S["cap"] = [kicker, text]

    def gpt(widget, local=None):
        p = widget.mapToGlobal(local if local is not None else widget.rect().center())
        return (p.x(), p.y())

    def grect(widget, title=False):
        tl = widget.mapToGlobal(QPoint(0, 0))
        return [tl.x(), tl.y() - (TB if title else 0), widget.width(), widget.height() + (TB if title else 0)]

    def focus(r, pad=22, minw=1060, bottom=0.17):
        x, y, w, h = r
        x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
        h *= 1 + bottom
        ww = max(w, h * 16 / 9, minw)
        hh = ww * 9 / 16
        if ww >= LW - 1:
            return None
        cx, cy = x + w / 2, y + h / 2
        return [round(min(max(cx - ww / 2, 0), LW - ww), 1), round(min(max(cy - hh / 2, 0), LH - hh), 1),
                round(ww, 1), round(hh, 1)]

    def union(*rs):
        x0 = min(r[0] for r in rs)
        y0 = min(r[1] for r in rs)
        x1 = max(r[0] + r[2] for r in rs)
        y1 = max(r[1] + r[3] for r in rs)
        return [x0, y0, x1 - x0, y1 - y0]

    def map_pt(x, y):
        canvas = iface.mapCanvas()
        px = canvas.getCoordinateTransform().transform(QgsPointXY(x, y))
        return gpt(canvas, QPoint(int(px.x()), int(px.y())))

    def tree_pt(layer):
        view = iface.layerTreeView()
        node = prj.layerTreeRoot().findLayer(layer.id())
        r = view.visualRect(view.node2index(node))
        return gpt(view.viewport(), QPoint(r.left() + 9, r.center().y()))

    def label_pt(layer):
        view = iface.layerTreeView()
        node = prj.layerTreeRoot().findLayer(layer.id())
        r = view.visualRect(view.node2index(node))
        return gpt(view.viewport(), QPoint(r.left() + 70, r.center().y()))

    def toggle(layer, on):
        prj.layerTreeRoot().findLayer(layer.id()).setItemVisibilityChecked(on)

    def to_top(layers):
        root = prj.layerTreeRoot()
        for layer in reversed(layers):
            node = root.findLayer(layer.id())
            clone = node.clone()
            parent = node.parent()
            root.insertChildNode(0, clone)
            parent.removeChildNode(node)

    def new_layers(before, key):
        return [lyr for lid, lyr in prj.mapLayers().items() if lid not in before and key in lyr.name().lower()]

    def find_dialog(cls_hint):
        for w in QApplication.topLevelWidgets():
            if isinstance(w, QDialog) and w.isVisible() and cls_hint in w.__class__.__name__:
                return w
        return None

    def alg_index(tree, alg_id):
        model = tree.model()

        def rec(parent):
            for row in range(model.rowCount(parent)):
                idx = model.index(row, 0, parent)
                alg = tree.algorithmForIndex(idx)
                if alg is not None and alg.id() == alg_id:
                    return idx
                hit = rec(idx)
                if hit is not None:
                    return hit
            return None
        return rec(QModelIndex())

    try:  # headless run times from scripts/real_dem_demo.py, quoted next to the recorded ones
        NORMAL = json.load(open(os.path.join(data, "results.json"), encoding="utf-8"))["timings_s"]
    except Exception:  # noqa: BLE001
        NORMAL = {}

    def qgis_secs(dlg):
        """Run time as reported by QGIS itself in the dialog's log."""
        import re
        for te in dlg.findChildren(QTextEdit):
            m = re.search(r"Execution completed in ([0-9.]+) seconds", te.toPlainText())
            if m:
                return float(m.group(1))
        return None

    def wrapper_widget(dlg, name):
        try:
            w = dlg.mainWidget().wrappers[name]
            ww = w.wrappedWidget() if hasattr(w, "wrappedWidget") else w.widget
            if ww is not None and ww.isVisible():
                return ww
        except Exception:  # noqa: BLE001
            pass
        return None

    def scroll_area(dlg):
        areas = [a for a in dlg.findChildren(QScrollArea) if a.isVisible() and a.verticalScrollBar().maximum() > 0]
        return max(areas, key=lambda a: a.width() * a.height()) if areas else None

    def place(dlg, x, y, w, h):
        dlg.move(x, y)
        dlg.resize(w, h)

    # ------------------------------------------------------------ storyboard
    def story(ctx):  # noqa: C901
        mw, canvas = iface.mainWindow(), iface.mapCanvas()
        toolbox, radars, nodes = ctx["toolbox"], ctx["radars"], ctx["nodes"]
        rad = [(f["name"][:2], f.geometry().asPoint()) for f in radars.getFeatures()]
        nod = {f["role"]: f.geometry().asPoint() for f in nodes.getFeatures()}
        S["cursor"] = map_pt(698000, 3552000)

        # 1 ---- the scene
        cap("LIVE IN QGIS 3.44", "Real Copernicus GLO-30 terrain of the Kullu valley, Himalaya: 27 x 27 km at 30 m")
        yield from hold(1.0)
        yield from move(map_pt(704000, 3557000), 50)
        yield from hold(1.0)
        cap("THE SCENARIO", "Two ridge-top radars (R1, R2) - a drone must fly from START to TARGET without being seen")
        for _, p in rad:
            yield from move(map_pt(p.x(), p.y()), 30)
            yield from hold(0.6)
        for role in ("start", "target"):
            p = nod[role]
            yield from move(map_pt(p.x(), p.y()), 32)
            yield from hold(0.6)
        yield from hold(0.6)

        # 2 ---- plugin entry points: Raster menu + toolbar
        mb, rmenu = mw.menuBar(), iface.rasterMenu()
        ract = rmenu.menuAction()
        rr = mb.actionGeometry(ract)
        cap("PLUGIN ENTRY POINTS", "Raster > Radar Terrain Masking menu, plus toolbar buttons")
        yield from move(gpt(mb, rr.center()), 34)
        click()
        rmenu.popup(mb.mapToGlobal(rr.bottomLeft()))
        rmenu.move(mb.mapToGlobal(rr.bottomLeft()))
        sub_act = [a for a in rmenu.actions() if a.menu() is not None and "Radar Terrain" in a.text()]
        yield from hold(0.3)
        if sub_act:
            sa = sub_act[0]
            sub = sa.menu()
            ag = rmenu.actionGeometry(sa)
            S["zoom"] = focus(union(grect(mb), [rmenu.x(), rmenu.y(), rmenu.width() + 420, rmenu.height()]),
                              bottom=0.25)
            yield from move(gpt(rmenu, ag.center()), 22)
            rmenu.setActiveAction(sa)
            pos = rmenu.mapToGlobal(QPoint(rmenu.width() - 4, ag.top() - 4))
            sub.popup(pos)
            sub.move(pos)
            yield from hold(0.4)
            for a in sub.actions():
                if a.isSeparator():
                    continue
                yield from move(gpt(sub, sub.actionGeometry(a).center()), 12)
                sub.setActiveAction(a)
                yield from hold(0.45)
            yield from hold(0.6)
            sub.hide()
        rmenu.hide()
        acts = [a for a, on_tb in plugins["radar_terrain_masking"].actions if on_tb]
        tb = iface.pluginToolBar()
        btns = [tb.widgetForAction(a) for a in acts if tb.widgetForAction(a) is not None]
        if btns:
            S["zoom"] = focus(union(grect(tb), grect(mb)), bottom=0.6)
            for b in btns:
                yield from move(gpt(b), 22)
                yield from hold(0.5)

        # 3 ---- Processing Toolbox
        tree, search = toolbox.algorithmTree, toolbox.searchBox
        cap("PROCESSING TOOLBOX", "7 algorithms, searchable like any other QGIS tool")
        S["zoom"] = focus(grect(toolbox), minw=1000, bottom=0.1)
        yield from move(gpt(search), 30)
        click()
        search.setFocus()
        for i in range(1, 6):
            search.setText("radar"[:i])
            yield from hold(0.17)
        tree.expandAll()
        yield from hold(0.5)
        idx = alg_index(tree, "radarterrain:full_pipeline")
        names = ["radarterrain:radar_vision", "radarterrain:emcon_route", "radarterrain:full_pipeline"]
        for nm in names:
            i2 = alg_index(tree, nm)
            if i2 is not None:
                r = tree.visualRect(i2)
                yield from move(gpt(tree.viewport(), QPoint(r.left() + 90, r.center().y())), 16)
                yield from hold(0.45)

        # 4 ---- full pipeline dialog
        cap("STEP 1 - FULL PIPELINE", "Double-click the algorithm, then pick the DEM, the radar sites and the start / target nodes")
        if idx is not None:
            tree.setCurrentIndex(idx)
        click(2)
        later(toolbox.executeAlgorithm)
        yield lambda: find_dialog("AlgorithmDialog") is not None
        dlg = find_dialog("AlgorithmDialog")
        place(dlg, 200, 72, 1136, 650)
        dlg.setParameters({"DSM": prj.mapLayersByName("Copernicus GLO-30 DEM (30 m)")[0].id(),
                           "EMITTERS": radars.id(), "NODES": nodes.id(), "ORDER_FIELD": "order", "SPEED": 25.0})
        S["zoom"] = focus(grect(dlg, True), bottom=0.2)
        S["mark"] = "dialog"
        yield from hold(0.8)
        for key in ("DSM", "EMITTERS", "NODES"):
            ww = wrapper_widget(dlg, key)
            if ww is not None:
                yield from move(gpt(ww, QPoint(min(160, ww.width() // 2), min(ww.height() // 2, 16))), 22)
                yield from hold(0.75)
        yield from hold(0.5)
        cap("STEP 1 - FULL PIPELINE",
            "Physics built in: 4/3-Earth refraction, knife-edge diffraction, EMCON stealth weights")
        area = scroll_area(dlg)
        if area is not None:
            sb = area.verticalScrollBar()
            yield from move(gpt(area, QPoint(area.width() // 2, area.height() // 2)), 20)
            top = int(sb.maximum() * 0.62)
            for i in range(1, 76):
                sb.setValue(int(top * ease(i / 75)))
                yield 1
            yield from hold(1.4)
            for i in range(1, 31):
                sb.setValue(int(top * (1 - ease(i / 30))))
                yield 1
        yield from hold(0.3)

        # 5 ---- run
        cap("STEP 2 - RUN", "Runs as a background task - QGIS stays responsive")
        run_btn = dlg.runButton()
        yield from move(gpt(run_btn), 26)
        click()
        before = set(prj.mapLayers())
        t_run = [time.time(), None]
        later(run_btn.click)

        def pipeline_done():
            ok = len(new_layers(before, "trajectory")) > 0 and len(prj.mapLayers()) >= len(before) + 4
            if ok and t_run[1] is None:
                t_run[1] = time.time()
            return ok
        yield pipeline_done
        secs = qgis_secs(dlg) or (t_run[1] or time.time()) - t_run[0]
        log("pipeline run", round(secs, 1), "s")
        cap("STEP 2 - RUN", "Done in {:.1f} s while recording (about {:.0f} s normally) - 810,000 terrain cells, "
            "full route".format(secs, NORMAL.get("full pipeline (EMCON route)", 6.0)))
        yield from hold(2.2)

        # 6 ---- results on the map
        close_btn = dlg.buttonBox().button(QDialogButtonBox.Close)
        if close_btn is not None and close_btn.isVisible():
            yield from move(gpt(close_btn), 22)
            click()
            yield from hold(0.15)
        dlg.close()
        S["zoom"] = None
        route = new_layers(before, "trajectory")[0]
        vis = (new_layers(before, "visibility") or [None])[0]
        att = (new_layers(before, "attenuation") or [None])[0]
        cost = (new_layers(before, "c_total") or [None])[0]
        to_top([route, radars, nodes] + [x for x in (vis, att, cost) if x is not None])
        iface.setActiveLayer(route)
        cap("STEP 3 - RESULTS", "Outputs load automatically, already styled: visibility, attenuation, cost surface, route")
        yield from move(label_pt(route), 34)
        yield from hold(1.8)
        cap("RADAR LINE OF SIGHT", "Red = terrain a radar can see (4/3-Earth refraction, 3 m above ground)")
        for lyr in (cost, att):
            if lyr is not None:
                yield from move(tree_pt(lyr), 18)
                click()
                toggle(lyr, False)
                yield from hold(0.35)
        yield from move(map_pt(709000, 3549500), 34)
        yield from hold(2.4)
        cap("DIFFRACTION", "Attenuation in dB: red = clear line of sight, yellow = grazing, green = terrain blocks 30-60 dB")
        if att is not None:
            yield from move(tree_pt(att), 30)
            click()
            toggle(att, True)
            yield from hold(0.3)
        if vis is not None:
            yield from move(tree_pt(vis), 14)
            click()
            toggle(vis, False)
        yield from move(map_pt(712000, 3556000), 34)
        yield from hold(2.6)
        cap("EMCON ROUTE", "Magenta = stealth route: it threads valleys in radar shadow (24 s in radar view vs 392 s direct)")
        pts = []
        for f in route.getFeatures():
            g = f.geometry()
            for part in (g.constParts() if hasattr(g, "constParts") else []):
                pts.extend(QgsPointXY(v.x(), v.y()) for v in part.vertices())
        if pts:
            step = max(1, len(pts) // 110)
            path = pts[::step] + [pts[-1]]
            yield from move(map_pt(path[0].x(), path[0].y()), 30)
            for p in path[1:]:
                S["cursor"] = map_pt(p.x(), p.y())
                yield 1
        yield from hold(1.2)

        # 7 ---- attribute table
        cap("ROUTE ATTRIBUTES", "Length, flight time and the seconds spent in radar line of sight, per leg")
        yield from move(label_pt(route), 30)
        click()
        tbl_dlg = [None]

        def open_table():
            tbl_dlg[0] = iface.showAttributeTable(route)
        later(open_table)
        yield lambda: tbl_dlg[0] is not None and tbl_dlg[0].isVisible()
        td = tbl_dlg[0]
        place(td, 330, 470, 900, 170)
        views = [v for v in td.findChildren(QTableView) if v.isVisible() and v.model() is not None]
        S["zoom"] = focus(grect(td, True), bottom=0.25)
        yield from hold(0.8)
        if views:
            tv = max(views, key=lambda v: v.width())
            hsb = tv.horizontalScrollBar()
            names_ = [tv.model().headerData(c, Qt.Horizontal) for c in range(tv.model().columnCount())]
            col = names_.index("time_s") if "time_s" in names_ else 10
            tv.scrollTo(tv.model().index(0, col), QTableView.PositionAtTop)
            target = tv.columnViewportPosition(col) + hsb.value()
            hsb.setValue(0)
            target = min(target, hsb.maximum())
            yield from move(gpt(tv.viewport(), QPoint(tv.viewport().width() // 2, 14)), 20)
            for i in range(1, 46):
                hsb.setValue(int(target * ease(i / 45)))
                yield 1
            if "los_time_s" in names_:
                c2 = names_.index("los_time_s")
                x = tv.columnViewportPosition(c2) + tv.columnWidth(c2) // 2
                yield from move(gpt(tv.viewport(), QPoint(x, tv.rowViewportPosition(0) + tv.rowHeight(0) // 2)), 20)
                yield from hold(0.3)
                tv.selectColumn(c2)
        yield from hold(2.4)
        td.close()
        S["zoom"] = None

        # 8 ---- Radar Vision through the toolbar button
        cap("STEP 4 - RADAR VISION", "Toolbar button: Radar Vision (RADAR-VIS-01), Mode 2 = refraction + diffraction")
        vis_act = [a for a, _ in plugins["radar_terrain_masking"].actions if "Vision" in a.text()][0]
        b = tb.widgetForAction(vis_act)
        yield from move(gpt(b), 34)
        click()
        later(vis_act.trigger)
        yield lambda: find_dialog("AlgorithmDialog") is not None
        dlg2 = find_dialog("AlgorithmDialog")
        place(dlg2, 220, 72, 1100, 640)
        dlg2.setParameters({"INPUT_SURFACE": prj.mapLayersByName("Copernicus GLO-30 DEM (30 m)")[0].id(),
                            "RADAR_SITES": radars.id(), "PROPAGATION_MODE": 1, "TARGET_ALT_AGL": 3.0,
                            "SITE_MAST_FIELD": "h_radar", "SITE_RANGE_FIELD": "range_m", "SITE_FREQ_FIELD": "f_GHz",
                            "SITE_NAME_FIELD": "name", "OUTPUT_LOSS_DB": "TEMPORARY_OUTPUT",
                            "OUTPUT_ZONES": "TEMPORARY_OUTPUT"})
        S["zoom"] = focus(grect(dlg2, True), bottom=0.2)
        yield from hold(0.7)
        for key in ("INPUT_SURFACE", "RADAR_SITES", "PROPAGATION_MODE"):
            ww = wrapper_widget(dlg2, key)
            if ww is not None:
                yield from move(gpt(ww, QPoint(min(160, ww.width() // 2), min(ww.height() // 2, 16))), 20)
                yield from hold(0.7)
        yield from hold(0.6)
        run2 = dlg2.runButton()
        yield from move(gpt(run2), 24)
        click()
        before2 = set(prj.mapLayers())
        t2 = [time.time(), None]
        later(run2.click)

        def vision_done():
            ok = len(new_layers(before2, "zone")) > 0
            if ok and t2[1] is None:
                t2[1] = time.time()
            return ok
        yield vision_done
        secs2 = qgis_secs(dlg2) or (t2[1] or time.time()) - t2[0]
        log("vision run", round(secs2, 1), "s")
        cap("STEP 4 - RADAR VISION", "Done in {:.1f} s while recording (about {:.1f} s normally) - visibility, "
            "diffraction loss, zones".format(secs2, NORMAL.get("radar vision mode 2", 2.5)))
        yield from hold(1.8)
        close2 = dlg2.buttonBox().button(QDialogButtonBox.Close)
        if close2 is not None and close2.isVisible():
            yield from move(gpt(close2), 20)
            click()
            yield from hold(0.15)
        dlg2.close()
        S["zoom"] = None

        # 9 ---- zones + route, zoom in
        zones = new_layers(before2, "zone")[0]
        for lyr in list(new_layers(before2, "")) + [x for x in (vis, att, cost) if x is not None]:
            if lyr is not zones:
                toggle(lyr, False)
        to_top([route, radars, nodes, zones])
        cap("RADAR VISION ZONES", "Red: direct vision  -  Orange: diffraction spill-over  -  Green: deep radar blind zone")
        yield from move(label_pt(zones), 30)
        yield from hold(1.6)
        S["mark"] = "zones"
        yield from move(map_pt(704500, 3551000), 30)
        yield from hold(0.6)
        cap("RADAR VISION ZONES", "The stealth route hides in the green blind zones between the two radars")
        e0 = canvas.extent()
        # final view: canvas aspect, inside the DEM horizontally, START kept above the caption bar
        a = canvas.width() / max(1, canvas.height())
        rx = route.extent()
        hh = min(max(rx.height() + 3000, (rx.width() + 3000) / a), (BOUNDS[2] - BOUNDS[0]) / a)
        ww = hh * a
        cx = min(max(rx.center().x(), BOUNDS[0] + ww / 2), BOUNDS[2] - ww / 2)
        e1 = QgsRectangle(cx - ww / 2, BOUNDS[1] - 1500, cx + ww / 2, BOUNDS[1] - 1500 + hh)
        for i in range(1, 61):
            t = ease(i / 60)
            canvas.setExtent(QgsRectangle(e0.xMinimum() + (e1.xMinimum() - e0.xMinimum()) * t,
                                          e0.yMinimum() + (e1.yMinimum() - e0.yMinimum()) * t,
                                          e0.xMaximum() + (e1.xMaximum() - e0.xMaximum()) * t,
                                          e0.yMaximum() + (e1.yMaximum() - e0.yMaximum()) * t))
            settle()
            yield 1
        yield from move(map_pt(nod["target"].x(), nod["target"].y()), 40)
        yield from hold(2.5)

    # ------------------------------------------------------------------ go
    def start():
        try:
            ctx = setup()
            QTimer.singleShot(1500, lambda: begin(ctx))
        except Exception:  # noqa: BLE001
            log(traceback.format_exc())
            os._exit(1)

    def begin(ctx):
        iface.mapCanvas().setExtent(START_VIEW)  # QGIS zooms to the first layer on its own; override that
        settle()
        iface.messageBar().clearWidgets()
        iface.mapCanvas().mapCanvasRefreshed.connect(lambda: RENDERED.__setitem__(0, True))
        d = Director(story(ctx))
        KEEP.append(d)
        d.timer.start()

    iface.mapCanvas().mapCanvasRefreshed.connect(lambda: RENDERED.__setitem__(0, True))
    QTimer.singleShot(5000, start)
    QTimer.singleShot(20 * 60 * 1000, lambda: os._exit(2))  # watchdog


# =========================================================================== #
# 2. post-production - runs in normal Python (PIL + numpy) after QGIS exits
# =========================================================================== #
def _font(size, weight="Regular"):
    from PIL import ImageFont
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    try:
        f = ImageFont.truetype(os.path.join(fonts, "bahnschrift.ttf"), size)
        for name in f.get_variation_names():
            if name == weight.encode():
                f.set_variation_by_name(name)
        return f
    except Exception:  # noqa: BLE001
        bold = weight != "Regular"
        return ImageFont.truetype(os.path.join(fonts, "segoeuib.ttf" if bold else "segoeui.ttf"), size)


ACCENT = (255, 172, 40)
ARROW = [(0, 0), (0, 17), (4.2, 13.2), (7.2, 19.8), (9.6, 18.8), (6.6, 12.4), (12.2, 12.2)]


def _ease(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


CHAPTERS = {  # cards shown before each segment after the first: kicker, title, subtitle, footnote
    1: ("PART 2", "TerraSense portal",
        "Terrain screening over MCP: tool catalogue, decision brief, evidence trail",
        "Captured from the browser - every frame is the real portal"),
}
STILL_PREFIX = ["qgis_demo_", "terrasense_portal_"]


def post(segments, out_mp4, stills=None):  # noqa: C901
    """Turn captured segments (QGIS first, then the TerraSense portal) into one video."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    parts = []
    for folder in segments:
        rows = [json.loads(line) for line in open(os.path.join(folder, "meta.jsonl"), encoding="utf-8")]
        head = rows[0]["head"]
        parts.append((folder, head, rows[1:]))
        print("post: {} captured frames at {}x{} (dpr {:.3f}) from {}".format(
            len(rows) - 1, head["w"], head["h"], head["dpr"], folder))

    f_kick, f_text = _font(23, "Bold"), _font(33, "SemiBold")
    f_title, f_sub, f_small = _font(92, "Bold"), _font(38, "Regular"), _font(26, "SemiBold")

    ff = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
    if not ff:
        sys.exit("ffmpeg not found - put it on PATH or set FFMPEG")
    enc = subprocess.Popen([ff, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", "{}x{}".format(W, H), "-r", str(FPS), "-i", "-", "-c:v", "libx264",
                            "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                            out_mp4], stdin=subprocess.PIPE)
    n_out = [0]

    def emit(img):
        enc.stdin.write(np.asarray(img.convert("RGB")).tobytes())
        n_out[0] += 1

    def load(folder, row):
        return Image.open(os.path.join(folder, "f%05d.jpg" % row["f"])).convert("RGB")

    def full(img):
        return img.resize((W, H), Image.LANCZOS)

    def backdrop(img):
        b = full(img).filter(ImageFilter.GaussianBlur(16))
        return Image.blend(b, Image.new("RGB", (W, H), (6, 10, 20)), 0.62)

    def centered(d, y, text, font, fill):
        tw = d.textlength(text, font=font)
        d.text(((W - tw) / 2, y), text, font=font, fill=fill)

    def card(bd, kicker, title, sub, foot, n=120, fade_from=None, from_black=False):
        """Kicker, title, subtitle and a footnote rising in over a blurred still."""
        img = None
        for k in range(n):
            img = bd.copy().convert("RGBA")
            ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            d = ImageDraw.Draw(ov)
            a = _ease((k - 8) / 22)
            dy = 18 * (1 - a)
            al = int(255 * a)
            centered(d, 330 + dy, kicker, f_small, ACCENT + (al,))
            centered(d, 372 + dy, title, f_title, (255, 255, 255, al))
            a2 = _ease((k - 22) / 22)
            centered(d, 498, sub, f_sub, (220, 228, 240, int(255 * a2)))
            a3 = _ease((k - 36) / 22)
            d.rounded_rectangle([W / 2 - 330, 580, W / 2 + 330, 584], 2, fill=ACCENT + (int(200 * a3),))
            centered(d, 610, foot, f_small, (170, 182, 200, int(255 * a3)))
            img.alpha_composite(ov)
            img = img.convert("RGB")
            if from_black and k < 15:
                img = Image.blend(Image.new("RGB", (W, H), (0, 0, 0)), img, k / 15)
            elif fade_from is not None and k < xf:
                img = Image.blend(fade_from, img, _ease(k / xf))
            emit(img)
        return img

    # ---------------- title card
    xf = 18
    folder0, _, rows0 = parts[0]
    card_last = card(backdrop(load(folder0, rows0[0])), "LIVE SOFTWARE DEMO", "Radar Terrain Masking",
                     "QGIS plugin on real Copernicus DEM data, then the TerraSense portal over MCP",
                     "Every frame is the real software, captured by QGIS and by the browser",
                     from_black=True)

    # ---------------- pointer sprite (white arrow with a soft shadow)
    SP, sc = 8, 1.85
    sprite = Image.new("RGBA", (int(13 * sc) + 2 * SP, int(21 * sc) + 2 * SP), (0, 0, 0, 0))
    ImageDraw.Draw(sprite).polygon([(SP + x * sc + 2.5, SP + y * sc + 3.5) for x, y in ARROW], fill=(0, 0, 0, 90))
    sprite = sprite.filter(ImageFilter.GaussianBlur(2))
    ds = ImageDraw.Draw(sprite)
    poly = [(SP + x * sc, SP + y * sc) for x, y in ARROW]
    ds.polygon(poly, fill=(255, 255, 255, 255), outline=(0, 0, 0, 255))
    ds.line(poly + [poly[0]], fill=(0, 0, 0, 255), width=2, joint="curve")

    # ---------------- captured frames, segment by segment
    last_img = None
    for p_i, (folder, head, rows) in enumerate(parts):
        lw, lh = head["lw"], head["lh"]
        s = head["w"] / lw
        if p_i in CHAPTERS:
            card_last = card(backdrop(load(folder, rows[0])), *CHAPTERS[p_i], fade_from=last_img)
        prefix = STILL_PREFIX[min(p_i, len(STILL_PREFIX) - 1)]
        zoom = [0.0, 0.0, float(lw), float(lh)]
        cap_prev, cap_since = None, 0
        clicks = []
        saved = set()
        for i, r in enumerate(rows):
            tz = r["z"] or [0, 0, lw, lh]
            k_s = 0.085
            zoom = [z + (t - z) * k_s for z, t in zip(zoom, tz)]
            zx, zy, zw, zh = zoom
            src = load(folder, r)
            if r.get("m") and stills and r["m"] not in saved:
                saved.add(r["m"])
                full(src).save(os.path.join(stills, "{}{}.jpg".format(prefix, r["m"])), quality=90)
            img = src.resize((W, H), Image.LANCZOS, box=(zx * s, zy * s, (zx + zw) * s, (zy + zh) * s)).convert("RGBA")
            ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            d = ImageDraw.Draw(ov)
            sx, sy = W / zw, H / zh
            cx, cy = (r["c"][0] - zx) * sx, (r["c"][1] - zy) * sy
            if r["k"]:
                clicks.append((i, cx, cy))
                if r["k"] == 2:
                    clicks.append((i + 5, cx, cy))
            # click ripples
            for (f0, px, py) in clicks:
                t = (i - f0) / 15.0
                if 0 <= t <= 1:
                    rad = 8 + 34 * _ease(t)
                    al = int(230 * (1 - t))
                    d.ellipse([px - rad, py - rad, px + rad, py + rad], outline=ACCENT + (al,), width=4)
                    if t < 0.35:
                        d.ellipse([px - 9, py - 9, px + 9, py + 9], fill=ACCENT + (int(160 * (1 - t / 0.35)),))
            # caption (lower third)
            capt = r["cap"]
            if capt != cap_prev:
                cap_prev, cap_since = capt, i
            if capt:
                a = _ease((i - cap_since) / 9.0)
                kick, text = capt[:2]
                tw = max(d.textlength(text, font=f_text), d.textlength(kick, font=f_kick))
                bx, by = 34 - 24 * (1 - a), (40 if capt[2:] == ["top"] else H - 150)
                bw, bh = tw + 64, 112
                d.rounded_rectangle([bx, by, bx + bw, by + bh], 14, fill=(9, 14, 26, int(222 * a)))
                d.rounded_rectangle([bx, by, bx + 7, by + bh], 3, fill=ACCENT + (int(255 * a),))
                d.text((bx + 34, by + 18), kick, font=f_kick, fill=ACCENT + (int(255 * a),))
                d.text((bx + 34, by + 50), text, font=f_text, fill=(255, 255, 255, int(255 * a)))
            img.alpha_composite(ov)
            img = img.convert("RGB")
            img.paste(sprite, (int(round(cx)) - SP, int(round(cy)) - SP), sprite)  # pointer
            if i < xf:
                img = Image.blend(card_last, img, _ease(i / xf))
            emit(img)
            last_img = img
            if i % 300 == 0:
                print("  part {} frame {}/{}".format(p_i + 1, i, len(rows)), flush=True)

    # ---------------- end card
    folder_l, _, rows_l = parts[-1]
    bd = backdrop(load(folder_l, rows_l[-1]))
    lines = [("98.9 %", "agreement with GRASS r.viewshed on real terrain"),
             ("99.2 %", "agreement with an independent brute-force ray test"),
             ("-94 %", "time in radar view: EMCON route vs radar-blind route")]
    end_n = 180
    for k in range(end_n):
        img = bd.copy().convert("RGBA")
        ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(ov)
        a = _ease((k - 4) / 20)
        centered(d, 250, "VERIFIED ON REAL TERRAIN", f_small, ACCENT + (int(255 * a),))
        for j, (big, txt) in enumerate(lines):
            aj = _ease((k - 14 - 10 * j) / 18)
            y = 320 + j * 110 + 14 * (1 - aj)
            d.text((560, y), big, font=_font(64, "Bold"), fill=(255, 255, 255, int(255 * aj)))
            d.text((830, y + 20), txt, font=f_sub, fill=(214, 224, 238, int(255 * aj)))
        a4 = _ease((k - 60) / 20)
        centered(d, 700, "Radar Terrain Masking v1.0.0 (QGIS 3.40 LTR / 3.44)  -  TerraSense portal + MCP server",
                 f_small, (200, 210, 225, int(255 * a4)))
        centered(d, 742, "github.com/info-gallary/Atlas-TerraSense-RTM", f_small, ACCENT + (int(255 * a4),))
        img.alpha_composite(ov)
        img = img.convert("RGB")
        if k < xf:
            img = Image.blend(last_img, img, _ease(k / xf))
        if k > end_n - 20:
            img = Image.blend(img, Image.new("RGB", (W, H), (0, 0, 0)), (k - (end_n - 20)) / 20)
        emit(img)
    enc.stdin.close()
    enc.wait()
    print("wrote {}  ({:.1f} s, {:.1f} MB)".format(out_mp4, n_out[0] / FPS, os.path.getsize(out_mp4) / 1e6))


# =========================================================================== #
# 3. runner
# =========================================================================== #
def clean_env():
    """The environment minus QGIS's Python settings, so another Python can start cleanly."""
    return {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH", "RTM_DEMO_CAPTURE")}


def portal_python():
    """A Python with the TerraSense requirements; QGIS's own Python usually lacks them."""
    candidates = [[os.environ["TERRASENSE_PYTHON"]]] if os.environ.get("TERRASENSE_PYTHON") else []
    candidates += [[sys.executable], [shutil.which("python") or "python"], ["py", "-3"]]
    for cmd in candidates:
        try:
            ok = subprocess.run(cmd + ["-c", "import fastapi, mcp, rasterio, websockets"], env=clean_env(),
                                capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            return cmd
    return None


def capture_portal(root, frames):
    py = portal_python()
    if py is None:
        sys.exit("no Python with the TerraSense requirements found - set TERRASENSE_PYTHON "
                 "(or RTM_DEMO_NO_PORTAL=1 to record the QGIS part only)")
    print("capturing the TerraSense portal with", " ".join(py), flush=True)
    subprocess.run(py + [os.path.join(root, "scripts", "record_portal_demo.py"), frames], env=clean_env(),
                   cwd=root, check=True, timeout=20 * 60)


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out_mp4 = os.environ.get("RTM_DEMO_OUT") or os.path.join(root, "dist", "radar_terrain_masking_qgis_demo.mp4")
    stills = os.environ.get("RTM_DEMO_STILLS") or os.path.join(root, "docs")
    if os.environ.get("RTM_DEMO_POSTONLY"):  # re-run post-production on kept frames: QGIS[;portal]
        return post(os.environ["RTM_DEMO_POSTONLY"].split(os.pathsep), out_mp4, stills)
    data = os.path.join(root, "real_dem_demo")
    if not os.path.exists(os.path.join(data, DEM_NAME)):
        sys.exit("run scripts/real_dem_demo.py first (it creates real_dem_demo/)")
    o4w = os.environ.get("OSGEO4W_ROOT") or os.path.join(os.environ["LOCALAPPDATA"], "Programs", "OSGeo4W")
    exe = os.path.join(o4w, "bin", "qgis-bin.exe")
    work = tempfile.mkdtemp(prefix="rtm_gui_demo_")
    frames = os.path.join(work, "frames")
    prof = os.path.join(work, "profiles", "profiles", "default")
    os.makedirs(frames)
    os.makedirs(os.path.join(prof, "QGIS"))
    shutil.copytree(os.path.join(root, "radar_terrain_masking"),
                    os.path.join(prof, "python", "plugins", "radar_terrain_masking"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    fonts_src = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    fonts = os.path.join(work, "fonts")
    os.makedirs(fonts)
    for name in ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf", "seguisb.ttf", "seguisbi.ttf",
                 "segoeuil.ttf", "seguisym.ttf"):
        if os.path.exists(os.path.join(fonts_src, name)):
            shutil.copy(os.path.join(fonts_src, name), fonts)
    with open(os.path.join(prof, "QGIS", "QGIS3.ini"), "w") as f:
        f.write("[PythonPlugins]\nradar_terrain_masking=true\n\n"
                "[qgis]\ncheckVersion=false\nstyle=Fusion\nstylesheet\\fontFamily=Segoe UI\n"
                "stylesheet\\fontPointSize=10\n\n"
                "[Processing]\nConfiguration\\KEEP_DIALOG_OPEN=true\n")
    env = dict(os.environ, RTM_DEMO_CAPTURE="1", RTM_DEMO_DATA=data, RTM_DEMO_FRAMES=frames,
               QT_SCALE_FACTOR=SCALE, QT_QPA_PLATFORM="offscreen",
               QT_QPA_FONTDIR=fonts.replace("\\", "/"))
    cmd = [exe, "-platform", "offscreen", "--nologo", "--noversioncheck", "--profiles-path",
           os.path.join(work, "profiles"), "--code", os.path.abspath(__file__).replace("\\", "/")]
    print("capturing (QGIS runs offscreen) ...", flush=True)
    t = time.time()
    try:
        subprocess.run(cmd, env=env, timeout=25 * 60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        print("QGIS timed out")
    print("capture finished in {:.0f} s".format(time.time() - t))
    logp = os.path.join(frames, "director.log")
    if os.path.exists(logp):
        print(open(logp, encoding="utf-8").read())
    if not os.path.exists(os.path.join(frames, "meta.jsonl")):
        sys.exit("no frames captured - see the log above")
    segments = [frames]
    if not os.environ.get("RTM_DEMO_NO_PORTAL"):
        portal = os.path.join(work, "portal")
        capture_portal(root, portal)
        segments.append(portal)
    os.makedirs(os.path.dirname(out_mp4), exist_ok=True)
    post(segments, out_mp4, stills)
    if os.environ.get("RTM_KEEP_FRAMES"):
        print("frames kept in", work)
    else:
        shutil.rmtree(work, ignore_errors=True)


if os.environ.get("RTM_DEMO_CAPTURE") == "1":
    capture()
elif __name__ == "__main__":
    main()
