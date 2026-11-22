"""Cinematic 3D proof video from the outputs of real_dem_demo.py.

    python-qgis.bat scripts\\make_video.py [demo_dir] [output.mp4]

Defaults: demo_dir = real_dem_demo/, output = dist/radar_terrain_masking_real_terrain.mp4 (the video is
attached to the GitHub release instead of being committed). Two stills for the README go to docs/.

Needs the outputs of scripts/real_dem_demo.py, the ``vtk`` Python package (``pip install vtk``; renders
offscreen on the GPU) and ffmpeg on PATH (or the FFMPEG environment variable).
"""

import json
import os
import shutil
import subprocess
import sys
import time

import numpy as np
from osgeo import gdal, ogr
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage

import vtk
from vtk.util import numpy_support as ns

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
DEMO = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "real_dem_demo"))
MP4 = os.path.abspath(sys.argv[2] if len(sys.argv) > 2 else
                      os.path.join(ROOT, "dist", "radar_terrain_masking_real_terrain.mp4"))
DOCS = os.path.join(ROOT, "docs")
os.makedirs(os.path.dirname(MP4), exist_ok=True)
sys.path.insert(0, ROOT)
from radar_terrain_masking.core.coverage import CoverageParams, Emitter, compute_coverage  # noqa: E402
from radar_terrain_masking.core.grid import Grid  # noqa: E402

gdal.UseExceptions()
ogr.UseExceptions()
vtk.vtkObject.GlobalWarningDisplayOff()
W, H, FPS = 1920, 1080, 30
EX = 1.6            # vertical exaggeration of the 3D scene
BAR = 92            # letterbox bar height (px)
TS = 1800           # texture size (2x the 30 m DEM)
XF = 14             # crossfade frames between shots
SPEED = 25.0        # UAS speed used by the analysis (m/s)


def hexrgb(h):
    return np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], np.float32) / 255.0


RED, TEAL, ORANGE, GREEN, CYAN, GOLD, WHITE = map(hexrgb, (
    "#ff3b47", "#2ee6c8", "#ff9f1c", "#3cff7a", "#5ad8ff", "#ffd166", "#ffffff"))
HAZE, SKY_LOW, SKY_HIGH = hexrgb("#cbb7a4"), hexrgb("#e6c7a3"), hexrgb("#0f1d33")


def c8(c, a=1.0):
    return tuple(int(v * 255) for v in c) + (int(255 * max(0.0, min(1.0, a))),)


# --------------------------------------------------------------------------- #
# data
# --------------------------------------------------------------------------- #
def read(name):
    ds = gdal.Open(os.path.join(DEMO, name))
    b = ds.GetRasterBand(1)
    a = b.ReadAsArray().astype(np.float64)
    nd = b.GetNoDataValue()
    if nd is not None:
        a[a == nd] = np.nan
    return a, ds.GetGeoTransform()


dem, gt = read("copernicus_glo30_kullu_utm43n.tif")
rows, cols = dem.shape
CELL = gt[1]
CELL_KM = CELL / 1000.0
X0, Y0 = gt[0], gt[3] - rows * CELL
SIZE = cols * CELL_KM
res = json.load(open(os.path.join(DEMO, "results.json")))
vis = read("visibility.tif")[0] > 0
att = read("attenuation_db.tif")[0]
radars, RT, CK = res["radars"], res["routes"], res["checks"]


def read_route(name):
    ds = ogr.Open(os.path.join(DEMO, name))
    pts = []
    for f in ds.GetLayer(0):
        g = f.GetGeometryRef()
        pts += [g.GetPoint(i) for i in range(g.GetPointCount())]
    return np.array(pts)


def km(x, y):
    return (np.asarray(x) - X0) / 1000.0, (np.asarray(y) - Y0) / 1000.0


ZS = (dem * EX / 1000.0).astype(np.float32)


def tz(x, y):
    """scene height of the terrain at scene (x, y) km"""
    r = (SIZE - np.atleast_1d(y)) / CELL_KM - 0.5
    c = np.atleast_1d(x) / CELL_KM - 0.5
    return ndimage.map_coordinates(ZS, [r, c], order=1, mode="nearest")


print("preparing layers ...")
grid = Grid.from_geotransform(gt, rows, cols)
d32 = dem.astype(np.float32)
per = []
for s in radars:
    prod, _ = compute_coverage(d32, d32 + 3.0, grid, [Emitter(s["x"], s["y"], s["h_radar"], s["f_GHz"],
                                                              s["max_range"] * 1000.0, 1.0, s["name"])],
                               CoverageParams(), base=d32)
    per.append(prod["visibility"] > 0)
RAD = []
for s in radars:
    x, y = km(s["x"], s["y"])
    RAD.append(dict(x=float(x), y=float(y), z=float(tz(x, y)[0]), rng=s["max_range"]))


def up(a, order=1):
    return np.clip(ndimage.zoom(a.astype(np.float32), TS / a.shape[0], order=order), 0, None)


cx9 = (np.arange(cols) + 0.5) * CELL_KM
cy9 = SIZE - (np.arange(rows) + 0.5) * CELL_KM
GX9, GY9 = np.meshgrid(cx9, cy9)
cxu = (np.arange(TS) + 0.5) * SIZE / TS
GXU, GYU = np.meshgrid(cxu, SIZE - cxu)
az9 = [(np.degrees(np.arctan2(GX9 - r["x"], GY9 - r["y"])) + 360) % 360 for r in RAD]
azu = [((np.degrees(np.arctan2(GXU - r["x"], GYU - r["y"])) + 360) % 360).astype(np.float32) for r in RAD]
in_range = np.zeros_like(vis)
for r in RAD:
    in_range |= np.hypot(GX9 - r["x"], GY9 - r["y"]) <= r["rng"]
per_u = [up(p) for p in per]
vis_u = up(vis)
hidden_u = up(~vis & in_range)


def cast_shadow(z, az, el):
    """soft cast-shadow mask for a sun at azimuth az (deg from north) and elevation el (deg)"""
    theta = az - 270.0
    zr = ndimage.rotate(z, theta, reshape=True, order=1, cval=-1e4, prefilter=False)
    drop = np.tan(np.radians(el)) * CELL_KM
    sh = np.zeros_like(zr, np.float32)
    s = np.full(zr.shape[0], -1e9, np.float32)
    for c in range(1, zr.shape[1]):
        s = np.maximum(s - drop, zr[:, c - 1])
        sh[:, c] = zr[:, c] < s
    back = ndimage.rotate(sh, -theta, reshape=True, order=1, prefilter=False)
    r0, c0 = (back.shape[0] - z.shape[0]) // 2, (back.shape[1] - z.shape[1]) // 2
    return np.clip(ndimage.gaussian_filter(back[r0:r0 + z.shape[0], c0:c0 + z.shape[1]], 1.0), 0, 1)


SUN_AZ, SUN_EL = 235.0, 24.0
dem_u = ndimage.zoom(dem.astype(np.float32), TS / rows, order=1)
stops = [(1200, "#2f4a24"), (1800, "#3f5d2c"), (2500, "#63723b"), (3100, "#8b7b56"), (3700, "#908a82"),
         (4200, "#c8c4be"), (4600, "#f3f2ef")]
sz, sc = zip(*stops)
sc = np.array([hexrgb(c) for c in sc])
ALB = np.stack([np.interp(dem_u, sz, sc[:, k]) for k in range(3)], -1).astype(np.float32)
gy, gx = np.gradient(dem_u, SIZE * 1000 / TS)
slope = np.degrees(np.arctan(np.hypot(gx, gy)))
rock = (np.clip((slope - 32) / 14, 0, 1) * (dem_u < 4300))[..., None]
ALB += (hexrgb("#6e6962") - ALB) * 0.55 * rock
snow = (np.clip((dem_u - 4150) / 350, 0, 1) * np.clip((42 - slope) / 12, 0, 1))[..., None]
ALB += (WHITE * 0.95 - ALB) * 0.85 * snow
ALB *= (1 - 0.48 * up(cast_shadow(dem * EX / 1000.0, SUN_AZ, SUN_EL)))[..., None]
del dem_u, gx, gy, slope, rock, snow

import matplotlib  # noqa: E402

from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

DANGER_CMAP = LinearSegmentedColormap.from_list("danger", [(0.0, "#140a33"), (0.35, "#5b1f8f"), (0.62, "#c2306b"),
                                                           (0.82, "#ff5a36"), (1.0, "#ffb347")])
v = np.clip(1 - np.nan_to_num(att, nan=99) / 40.0, 0, 1)
DANGER_RGB = np.stack([up(ch) for ch in np.moveaxis(DANGER_CMAP(v)[..., :3], -1, 0)], -1)
DANGER_A = up(np.where(np.isfinite(att), 0.68, 0))


def compose(layers):
    out = ALB.copy()
    for col, a in layers:
        out += (col - out) * a[..., None]
    return out


TEX_ALB = ALB
TEX_RED = compose([(RED, 0.62 * vis_u)])
TEX_DANGER = compose([(DANGER_RGB, DANGER_A)])
TEX_MISSION = compose([(RED, 0.5 * vis_u)])

# --------------------------------------------------------------------------- #
# VTK scene
# --------------------------------------------------------------------------- #
ren = vtk.vtkRenderer()
rw = vtk.vtkRenderWindow()
rw.SetOffScreenRendering(1)
rw.SetSize(W, H)
rw.SetAlphaBitPlanes(1)
rw.SetMultiSamples(0)
rw.AddRenderer(ren)
ren.SetUseDepthPeeling(1)
ren.SetMaximumNumberOfPeels(6)
ren.UseFXAAOn()
ren.GradientBackgroundOn()
ren.SetBackground(*SKY_LOW.tolist())
ren.SetBackground2(*SKY_HIGH.tolist())
ren.RemoveAllLights()
sun_dir = np.array([np.sin(np.radians(SUN_AZ)) * np.cos(np.radians(SUN_EL)),
                    np.cos(np.radians(SUN_AZ)) * np.cos(np.radians(SUN_EL)), np.sin(np.radians(SUN_EL))])
for direction, color, inten in ((sun_dir, (1.0, 0.9, 0.78), 1.05), (-sun_dir * [1, 1, -0.3], (0.6, 0.7, 0.9), 0.3)):
    lt = vtk.vtkLight()
    lt.SetLightTypeToSceneLight()
    lt.SetPositional(False)
    lt.SetPosition(*(np.array([13.5, 13.5, 0]) + direction * 100).tolist())
    lt.SetFocalPoint(13.5, 13.5, 0)
    lt.SetColor(*color)
    lt.SetIntensity(inten)
    ren.AddLight(lt)
cam = ren.GetActiveCamera()

# terrain mesh (60 m vertices, 30 m texture x2)
step = 2
zt = ZS[::step, ::step]
ny, nx = zt.shape
XX, YY = np.meshgrid((np.arange(nx) * step + 0.5) * CELL_KM, SIZE - (np.arange(ny) * step + 0.5) * CELL_KM)
sg = vtk.vtkStructuredGrid()
sg.SetDimensions(nx, ny, 1)
pts = vtk.vtkPoints()
pts.SetData(ns.numpy_to_vtk(np.column_stack([XX.ravel(), YY.ravel(), zt.ravel()]), deep=True))
sg.SetPoints(pts)
sg.GetPointData().SetTCoords(ns.numpy_to_vtk(np.column_stack([XX.ravel() / SIZE, YY.ravel() / SIZE]), deep=True))
geo = vtk.vtkStructuredGridGeometryFilter()
geo.SetInputData(sg)
nrm = vtk.vtkPolyDataNormals()
nrm.SetInputConnection(geo.GetOutputPort())
nrm.SplittingOff()
tex_img = vtk.vtkImageData()
tex_img.SetDimensions(TS, TS, 1)
tex_arr = ns.numpy_to_vtk(np.zeros((TS * TS, 3), np.uint8), deep=True, array_type=vtk.VTK_UNSIGNED_CHAR)
tex_img.GetPointData().SetScalars(tex_arr)
tex_np = ns.vtk_to_numpy(tex_arr)
tex = vtk.vtkTexture()
tex.SetInputData(tex_img)
tex.InterpolateOn()
tex.MipmapOn()
terrain_map = vtk.vtkPolyDataMapper()
terrain_map.SetInputConnection(nrm.GetOutputPort())
terrain = vtk.vtkActor()
terrain.SetMapper(terrain_map)
terrain.SetTexture(tex)
terrain.GetProperty().SetAmbient(0.32)
terrain.GetProperty().SetDiffuse(0.78)
ren.AddActor(terrain)
_tex_key = [None]


def set_texture(img, key=None):
    if key is not None and key == _tex_key[0]:
        return
    _tex_key[0] = key
    tex_np[:] = (np.clip(np.flipud(img), 0, 1) * 255).astype(np.uint8).reshape(-1, 3)
    tex_arr.Modified()
    tex_img.Modified()


KEEP = []  # VTK sources/filters must outlive the mappers that read from them


def actor_for(source, color, opacity=1.0, emissive=True):
    m = vtk.vtkPolyDataMapper()
    if isinstance(source, vtk.vtkPolyData):
        m.SetInputData(source)
    else:
        KEEP.append(source)
        m.SetInputConnection(source.GetOutputPort())
    a = vtk.vtkActor()
    a.SetMapper(m)
    p = a.GetProperty()
    p.SetColor(*np.asarray(color, float).tolist())
    p.SetOpacity(opacity)
    if emissive:
        p.SetLighting(False)
    ren.AddActor(a)
    a.SetVisibility(False)
    return a


def cylinder(radius, height):
    c = vtk.vtkCylinderSource()
    c.SetRadius(1.0)
    c.SetHeight(1.0)
    c.SetResolution(28)
    t = vtk.vtkTransform()
    t.Scale(radius, radius, height)
    t.Translate(0, 0, 0.5)
    t.RotateX(90)
    f = vtk.vtkTransformFilter()
    f.SetInputConnection(c.GetOutputPort())
    f.SetTransform(t)
    KEEP.extend((c, t))
    return f


def sphere(radius):
    s = vtk.vtkSphereSource()
    s.SetRadius(radius)
    s.SetThetaResolution(32)
    s.SetPhiResolution(24)
    return s


MAST_H = 0.75
for r in RAD:
    r["mast"] = actor_for(cylinder(0.035, MAST_H), (0.85, 0.87, 0.9), emissive=False)
    r["dome"] = actor_for(sphere(0.14), (0.95, 0.96, 0.97), emissive=False)
    r["lamp"] = actor_for(sphere(0.05), RED)
    r["beam_pd"] = vtk.vtkPolyData()
    r["beam"] = actor_for(r["beam_pd"], CYAN, 0.26)
    r["scan_pd"] = vtk.vtkPolyData()
    r["scan"] = actor_for(r["scan_pd"], CYAN)
    r["scan"].GetProperty().SetLineWidth(4)
    r["scan"].GetProperty().SetRenderLinesAsTubes(True)


def place_radar(r, grow, lamp_on=True, t_global=0.0):
    g = max(1e-3, grow)
    r["mast"].SetPosition(r["x"], r["y"], r["z"])
    r["mast"].SetScale(1, 1, g)
    r["dome"].SetPosition(r["x"], r["y"], r["z"] + MAST_H * g)
    r["dome"].SetScale(g, g, g)
    r["lamp"].SetPosition(r["x"], r["y"], r["z"] + MAST_H * g + 0.16 * g)
    blink = 0.5 + 0.5 * np.sin(2 * np.pi * 1.4 * t_global)
    r["lamp"].GetProperty().SetOpacity(0.25 + 0.75 * blink if lamp_on else 0)
    for k in ("mast", "dome", "lamp"):
        r[k].SetVisibility(grow > 0.01)


def set_beam(r, ang, on):
    r["beam"].SetVisibility(on)
    r["scan"].SetVisibility(on)
    if not on:
        return
    top = np.array([r["x"], r["y"], r["z"] + MAST_H + 0.14])
    p = vtk.vtkPoints()
    p.InsertNextPoint(*top.tolist())
    polys = vtk.vtkCellArray()
    lines = vtk.vtkCellArray()
    scan_pts = vtk.vtkPoints()
    for k, da in enumerate((-1.3, 0.0, 1.3)):
        a = np.radians(ang + da)
        d = np.linspace(0.25, r["rng"], 160)
        px, py = r["x"] + d * np.sin(a), r["y"] + d * np.cos(a)
        keep = (px > 0) & (px < SIZE) & (py > 0) & (py < SIZE)
        px, py = px[keep], py[keep]
        if px.size < 2:
            continue
        pz = tz(px, py) + 0.03
        if da == 0.0:
            line = vtk.vtkPolyLine()
            line.GetPointIds().SetNumberOfIds(px.size)
            for i in range(px.size):
                line.GetPointIds().SetId(i, scan_pts.InsertNextPoint(px[i], py[i], pz[i]))
            lines.InsertNextCell(line)
            continue
        ids = [p.InsertNextPoint(px[i], py[i], pz[i]) for i in range(px.size)]
        for i in range(len(ids) - 1):
            tri = vtk.vtkTriangle()
            tri.GetPointIds().SetId(0, 0)
            tri.GetPointIds().SetId(1, ids[i])
            tri.GetPointIds().SetId(2, ids[i + 1])
            polys.InsertNextCell(tri)
    r["beam_pd"].SetPoints(p)
    r["beam_pd"].SetPolys(polys)
    r["beam_pd"].Modified()
    r["scan_pd"].SetPoints(scan_pts)
    r["scan_pd"].SetLines(lines)
    r["scan_pd"].Modified()


class Route:
    def __init__(self, xyz, color):
        x, y = km(xyz[:, 0], xyz[:, 1])
        z = xyz[:, 2] * EX / 1000.0 + 0.07
        self.P = np.column_stack([x, y, z])
        seg = np.hypot(np.diff(x), np.diff(y))
        self.d = np.concatenate([[0], np.cumsum(seg)])
        self.L = self.d[-1]
        mx, my = (xyz[1:, 0] + xyz[:-1, 0]) / 2, (xyz[1:, 1] + xyz[:-1, 1]) / 2
        rr = np.clip(((gt[3] - my) // CELL).astype(int), 0, rows - 1)
        cc = np.clip(((mx - gt[0]) // CELL).astype(int), 0, cols - 1)
        self.exp = vis[rr, cc]
        self.t_exp = np.concatenate([[0], np.cumsum(np.where(self.exp, seg * 1000, 0))]) / SPEED
        su = np.arange(0, self.L, 0.03)
        pu = np.column_stack([np.interp(su, self.d, self.P[:, k]) for k in range(3)])
        self.su, self.Ps = su, ndimage.gaussian_filter1d(pu, 45, axis=0, mode="nearest")
        self.color = color
        self.pd = vtk.vtkPolyData()
        self.tube = vtk.vtkTubeFilter()
        self.tube.SetInputData(self.pd)
        self.tube.SetNumberOfSides(12)
        self.glow_tube = vtk.vtkTubeFilter()
        self.glow_tube.SetInputData(self.pd)
        self.glow_tube.SetNumberOfSides(12)
        self.trail = actor_for(self.tube, color)
        self.glow = actor_for(self.glow_tube, color, 0.2)
        self.drone = actor_for(sphere(0.11), WHITE)
        self.halo = actor_for(sphere(0.34), WHITE, 0.22)

    def at(self, s):
        return np.array([np.interp(s, self.d, self.P[:, k]) for k in range(3)])

    def smooth(self, s):
        return np.array([np.interp(s, self.su, self.Ps[:, k]) for k in range(3)])

    def exposed(self, s):
        i = min(max(int(np.searchsorted(self.d, s)) - 1, 0), self.exp.size - 1)
        return bool(self.exp[i])

    def seen_s(self, s):
        return float(np.interp(s, self.d, self.t_exp))

    def show(self, s, drone=True, detect=0.0, width=1.0):
        self.tube.SetRadius(0.035 * width)
        self.glow_tube.SetRadius(0.11 * width)
        j = int(np.searchsorted(self.d, s))
        P = np.vstack([self.P[:j], self.at(s)[None]]) if j > 0 else self.P[:1]
        p = vtk.vtkPoints()
        p.SetData(ns.numpy_to_vtk(P.copy(), deep=True))
        line = vtk.vtkPolyLine()
        line.GetPointIds().SetNumberOfIds(len(P))
        for i in range(len(P)):
            line.GetPointIds().SetId(i, i)
        cells = vtk.vtkCellArray()
        cells.InsertNextCell(line)
        self.pd.SetPoints(p)
        self.pd.SetLines(cells)
        self.pd.Modified()
        on = len(P) > 1
        self.trail.SetVisibility(on)
        self.glow.SetVisibility(on)
        head = self.at(s)
        col = WHITE + (RED - WHITE) * detect
        for a in (self.drone, self.halo):
            a.SetVisibility(drone)
            a.SetPosition(*head.tolist())
            a.GetProperty().SetColor(*col.tolist())
        self.halo.GetProperty().SetOpacity(0.18 + 0.25 * detect)

    def hide(self):
        for a in (self.trail, self.glow, self.drone, self.halo):
            a.SetVisibility(False)

    def chase(self, s):
        a = self.smooth(s)
        f = self.smooth(min(self.L, s + 0.9)) - self.smooth(max(0.0, s - 0.9))
        f[2] = 0
        f /= max(np.linalg.norm(f), 1e-6)
        c = a - f * 3.9 + np.array([0, 0, 3.3])
        c[2] = max(c[2], tz(c[0], c[1])[0] + 1.5)
        foc = a + f * 1.2
        foc[2] = a[2] + 0.15
        return c, foc


ROUTE_A = Route(read_route("route_blind.gpkg"), ORANGE)
ROUTE_B = Route(read_route("route_emcon.gpkg"), GREEN)
START = np.array([*km(*res["start"]), 0.0])
TARGET = np.array([*km(*res["target"]), 0.0])
BEACONS = []
for p, col in ((START, WHITE), (TARGET, GOLD)):
    p[2] = tz(p[0], p[1])[0]
    BEACONS.append(dict(p=p, pillar=actor_for(cylinder(0.035, 1.6), col, 0.85),
                        glow=actor_for(cylinder(0.11, 1.6), col, 0.18)))


def place_beacons(grow):
    for b, g in zip(BEACONS, grow):
        for k in ("pillar", "glow"):
            b[k].SetVisibility(g > 0.01)
            b[k].SetPosition(*b["p"].tolist())
            b[k].SetScale(1, 1, max(g, 1e-3))


# --------------------------------------------------------------------------- #
# camera, post-processing and overlays
# --------------------------------------------------------------------------- #
def set_cam(pos, foc, va=40.0):
    pos = np.array(pos, float)
    if 0 < pos[0] < SIZE and 0 < pos[1] < SIZE:
        pos[2] = max(pos[2], tz(pos[0], pos[1])[0] + 0.9)
    cam.SetPosition(*pos.tolist())
    cam.SetFocalPoint(*np.asarray(foc, float).tolist())
    cam.SetViewUp(0, 0, 1)
    cam.SetViewAngle(va)
    ren.ResetCameraClippingRange()


def ease(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def env(u, a0, a1, b0=2.0, b1=2.0):
    """0 before a0, ramps to 1 at a1, holds, ramps down from b0 to 0 at b1"""
    up_ = ease((u - a0) / max(a1 - a0, 1e-6))
    dn = 1 - ease((u - b0) / max(b1 - b0, 1e-6)) if b0 < 1.5 else 1.0
    return up_ * dn


def lerp(a, b, t):
    return np.asarray(a, float) + (np.asarray(b, float) - np.asarray(a, float)) * t


yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
rad = np.hypot((xx - W / 2) / (W / 2), (yy - H / 2) / (H / 2)) / np.sqrt(2)
VIGNETTE = (1 - 0.42 * np.clip(rad - 0.25, 0, 1) ** 1.6)[..., None].astype(np.float32)
EDGE = (np.clip((rad - 0.35) / 0.45, 0, 1) ** 1.4)[..., None].astype(np.float32)
del yy, xx, rad


def grab():
    ren.ResetCameraClippingRange()
    rw.Render()
    px = vtk.vtkUnsignedCharArray()
    rw.GetRGBACharPixelData(0, 0, W - 1, H - 1, 0, px)
    img = np.flipud(ns.vtk_to_numpy(px).reshape(H, W, 4)[..., :3]).astype(np.float32) / 255.0
    zb = vtk.vtkFloatArray()
    rw.GetZbufferData(0, 0, W - 1, H - 1, zb)
    z = np.flipud(ns.vtk_to_numpy(zb).reshape(H, W))
    near, far = cam.GetClippingRange()
    dist = near * far / (far - z * (far - near))
    haze = (1 - np.exp(-dist / 55.0)) * 0.62
    haze[z >= 0.99999] = 0
    img += (HAZE - img) * haze[..., None]
    lum = img @ np.array([0.299, 0.587, 0.114], np.float32)
    img = lum[..., None] + (img - lum[..., None]) * 1.1
    img = 0.5 + (img - 0.5) * 1.07
    img[..., 2] += 0.035 * (1 - lum)
    img[..., 0] += 0.02 * lum
    return np.clip(img * VIGNETTE, 0, 1)


def _font(size, bold=False):
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    try:
        f = ImageFont.truetype(os.path.join(fonts, "bahnschrift.ttf"), size)
        want = b"Bold" if bold else b"Regular"
        for name in f.get_variation_names():
            if name == want:
                f.set_variation_by_name(name)
        return f
    except Exception:  # noqa: BLE001
        pass
    for name in (("segoeuib.ttf",) if bold else ("segoeui.ttf",)) + ("arialbd.ttf" if bold else "arial.ttf",):
        try:
            return ImageFont.truetype(os.path.join(fonts, name), size)
        except OSError:
            continue
    return ImageFont.truetype(os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf",
                                           "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), size)


_FC = {}


def F(size, bold=False):
    key = (size, bold)
    if key not in _FC:
        _FC[key] = _font(size, bold)
    return _FC[key]


def text(d, xy, s, size, color=WHITE, a=1.0, bold=False, track=0, anchor="la", shadow=True):
    if a <= 0.01:
        return
    f = F(size, bold)
    x, y = xy
    if track:
        widths = [d.textlength(ch, font=f) for ch in s]
        total = sum(widths) + track * (len(s) - 1)
        if anchor[0] == "m":
            x -= total / 2
        elif anchor[0] == "r":
            x -= total
        for ch, wch in zip(s, widths):
            if shadow:
                d.text((x + 2, y + 2), ch, font=f, fill=(0, 0, 0, int(150 * a)), anchor="l" + anchor[1])
            d.text((x, y), ch, font=f, fill=c8(color, a), anchor="l" + anchor[1])
            x += wch + track
        return
    if shadow:
        d.text((x + 2, y + 2), s, font=f, fill=(0, 0, 0, int(150 * a)), anchor=anchor)
    d.text((x, y), s, font=f, fill=c8(color, a), anchor=anchor)


def panel(d, box, a, radius=18):
    d.rounded_rectangle(box, radius, fill=(8, 12, 20, int(165 * a)), outline=(255, 255, 255, int(28 * a)))


def lower_third(d, title, sub, a, extra=None):
    if a <= 0.01:
        return
    x = 110 - 50 * (1 - a)
    y = H - BAR - 200
    width = max(F(46, True).getlength(title) + 2 * len(title), F(27).getlength(sub),
                F(24).getlength(extra) if extra else 0) + 90
    panel(d, (x - 30, y - 26, x + width, y + 130 + (40 if extra else 0)), a * 0.9)
    d.rectangle((x, y, x + 6, y + 96), fill=c8(CYAN, a))
    text(d, (x + 28, y - 4), title, 46, a=a, bold=True, track=2)
    text(d, (x + 28, y + 58), sub, 27, color=hexrgb("#d6dde6"), a=a)
    if extra:
        text(d, (x + 28, y + 100), extra, 24, color=GOLD, a=a)


def to_screen(p):
    coord = vtk.vtkCoordinate()
    coord.SetCoordinateSystemToWorld()
    coord.SetValue(*np.asarray(p, float).tolist())
    dx, dy = coord.GetComputedDoubleDisplayValue(ren)
    return dx, H - dy


def label3d(d, p, s, color, a, dy=-26, avoid=()):
    if a <= 0.01:
        return
    x, y = to_screen(p)
    if not (40 < x < W - 40 and BAR + 30 < y < H - BAR - 20):
        return
    if any(x0 - 60 < x < x1 + 60 and y0 - 20 < y + dy < y1 + 30 for x0, y0, x1, y1 in avoid):
        return
    text(d, (x, y + dy), s, 26, color=color, a=a, bold=True, track=3, anchor="ms")


MINI = 340
_mini_base = Image.fromarray((np.clip(TEX_MISSION, 0, 1) * 255).astype(np.uint8)).resize((MINI, MINI),
                                                                                           Image.LANCZOS)


def minimap(img, d, routes, a):
    if a <= 0.01:
        return
    x0, y0 = W - 90 - MINI, BAR + 40
    m = _mini_base.copy()
    md = ImageDraw.Draw(m, "RGBA")

    def px(p):
        return p[0] / SIZE * MINI, (SIZE - p[1]) / SIZE * MINI

    for r in RAD:
        x, y = px((r["x"], r["y"]))
        md.polygon([(x, y - 9), (x - 8, y + 6), (x + 8, y + 6)], fill=c8(CYAN), outline=(0, 0, 0, 255))
    for route, s, with_dot in routes:
        j = int(np.searchsorted(route.d, s))
        seq = [px(q) for q in route.P[:j]] + [px(route.at(s))]
        if len(seq) > 1:
            md.line(seq, fill=c8(route.color), width=4, joint="curve")
        if with_dot:
            x, y = px(route.at(s))
            md.ellipse((x - 7, y - 7, x + 7, y + 7), fill=c8(WHITE), outline=(0, 0, 0, 255), width=2)
    for p, col in ((START, WHITE), (TARGET, GOLD)):
        x, y = px(p)
        md.ellipse((x - 6, y - 6, x + 6, y + 6), outline=c8(col), width=3)
    alpha = Image.new("L", (MINI, MINI), int(235 * a))
    img.paste(m, (x0, y0), alpha)
    d.rectangle((x0 - 2, y0 - 2, x0 + MINI + 2, y0 + MINI + 2), outline=(255, 255, 255, int(160 * a)), width=2)
    text(d, (x0, y0 + MINI + 12), "TOP VIEW  |  RED = RADAR CAN SEE", 18, color=hexrgb("#c9d1d9"), a=a, track=2)


# --------------------------------------------------------------------------- #
# writer
# --------------------------------------------------------------------------- #
class Video:
    def __init__(self, path):
        ff = os.environ.get("FFMPEG") or shutil.which("ffmpeg")
        if not ff:
            sys.exit("ffmpeg not found - put it on PATH or set FFMPEG")
        self.p = subprocess.Popen(
            [ff, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "{}x{}".format(W, H),
             "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-tune", "film",
             "-pix_fmt", "yuv420p", "-movflags", "+faststart", path], stdin=subprocess.PIPE)
        self.n = 0
        self.prev = None

    def write(self, frame):
        self.p.stdin.write(frame.tobytes())
        self.n += 1

    def close(self):
        self.p.stdin.close()
        self.p.wait()


SHOTS = []


def shot(seconds, xfade=True):
    def deco(fn):
        SHOTS.append((fn, seconds, xfade))
        return fn
    return deco


STATE = {"cam": None, "detect": 0.0}


# --------------------------------------------------------------------------- #
# the film
# --------------------------------------------------------------------------- #
@shot(7.0, xfade=False)
def s_title(u, d, img, tg):
    set_texture(TEX_ALB, "alb")
    e = ease(u)
    set_cam(lerp((13.5, -19, 15.5), (12.2, -7.5, 10.8), e), lerp((13.5, 12, 3.0), (12.6, 13.2, 3.0), e), 38)
    text(d, (W / 2, H * 0.40), "REAL TERRAIN  \u00b7  COPERNICUS GLO-30 DEM  \u00b7  30 m", 28,
         color=hexrgb("#e8e2d8"), a=env(u, 0.08, 0.2, 0.42, 0.5), track=6, anchor="mm")
    a = env(u, 0.42, 0.55, 0.9, 0.99)
    text(d, (W / 2, H * 0.46), "RADAR TERRAIN MASKING", 104, a=a, bold=True, track=16, anchor="mm")
    text(d, (W / 2, H * 0.555), "BEAS VALLEY  \u00b7  HIMACHAL PRADESH  \u00b7  27 \u00d7 27 km", 30,
         color=hexrgb("#f1d7b5"), a=a, track=8, anchor="mm")
    return dict(fade=ease(u / 0.14), bars=ease(u / 0.25))


def sweep_shot(k, u, d, cam_from, cam_to, foc_from, foc_to, title, sub, tg):
    e = ease(u)
    set_cam(lerp(cam_from, cam_to, e), lerp(foc_from, foc_to, e), 42)
    r = RAD[k]
    place_radar(r, ease(u / 0.12), t_global=tg)
    ang = 360.0 * np.clip((u - 0.13) / 0.78, 0, 1)
    sweeping = 0.13 < u < 0.91
    set_beam(r, ang, sweeping)
    key = None if sweeping else ("sweep", k, ang >= 360)
    if key is None or key != _tex_key[0]:
        done = per_u[0] if k == 1 else np.zeros_like(vis_u)
        set_texture(compose([(RED, 0.62 * np.maximum(done, per_u[k] * (azu[k] <= ang)))]), key)
    frac = (per[k] & (az9[k] <= ang)).mean() * 100
    a = env(u, 0.06, 0.16, 0.86, 0.97)
    lower_third(d, title, sub, a)
    panel(d, (W - 470, BAR + 40, W - 90, BAR + 210), a)
    text(d, (W - 440, BAR + 62), "R{} CAN SEE".format(k + 1), 24, color=hexrgb("#c9d1d9"), a=a, track=4)
    text(d, (W - 440, BAR + 96), "{:.1f} %".format(frac), 86, color=RED, a=a, bold=True)
    label3d(d, (r["x"], r["y"], r["z"] + MAST_H + 0.45), "R{}".format(k + 1), CYAN, ease(u / 0.15))


@shot(7.5)
def s_r1(u, d, img, tg):
    for b in BEACONS:
        b["pillar"].SetVisibility(False)
    return sweep_shot(0, u, d, (25.5, 0.5, 11.8), (23.6, 2.6, 10.2), (12.0, 13.5, 3.2), (11.4, 13.0, 3.0),
                      "R1  \u00b7  S-BAND SURVEILLANCE RADAR",
                      "hypothetical site  \u00b7  ridge top 3,818 m  \u00b7  30 km range", tg)


@shot(6.5)
def s_r2(u, d, img, tg):
    place_radar(RAD[0], 1.0, t_global=tg)
    set_beam(RAD[0], 0, False)
    return sweep_shot(1, u, d, (-7.0, 1.8, 11.8), (-5.6, 3.8, 10.6), (13.0, 15.0, 3.0), (13.6, 15.6, 3.0),
                      "R2  \u00b7  X-BAND TRACKER RADAR",
                      "hypothetical site  \u00b7  ridge top 3,804 m  \u00b7  20 km range", tg)


@shot(6.5)
def s_shadows(u, d, img, tg):
    for r in RAD:
        place_radar(r, 1.0, t_global=tg)
        set_beam(r, 0, False)
    phi = np.radians(232 + 34 * ease(u))
    set_cam((13.5 + 25 * np.cos(phi), 13.0 + 25 * np.sin(phi), 25.5), (13.5, 13.8, 2.6), 40)
    pulse = env(u, 0.18, 0.34) * (0.75 + 0.25 * np.sin(2 * np.pi * 1.1 * tg))
    set_texture(compose([(RED, 0.6 * vis_u), (TEAL, 0.34 * pulse * hidden_u)]), None)
    cov = res["coverage"]["visible_pct"]
    a1, a2 = env(u, 0.06, 0.18, 0.9, 0.99), env(u, 0.26, 0.38, 0.9, 0.99)
    if a1 > 0.01:
        panel(d, (80, BAR + 70, 760, BAR + 520), max(a1, a2) * 0.85)
    text(d, (120, BAR + 100), "{:.0f} %".format(cov), 128, color=RED, a=a1, bold=True)
    text(d, (124, BAR + 245), "OF THE AREA IS WATCHED BY RADAR", 28, a=a1, track=3)
    text(d, (120, BAR + 300), "{:.0f} %".format(100 - cov), 128, color=TEAL, a=a2, bold=True)
    text(d, (124, BAR + 445), "HIDES IN TERRAIN SHADOW", 28, a=a2, track=3)
    a3 = env(u, 0.4, 0.5, 0.9, 0.99)
    text(d, (W / 2, H - BAR - 40), "MODULE B  \u00b7  RAY-TRACED LINE OF SIGHT  \u00b7  4/3-EARTH REFRACTION", 24,
         color=hexrgb("#d6dde6"), a=a3, track=4, anchor="ms")
    for k, r in enumerate(RAD):
        label3d(d, (r["x"], r["y"], r["z"] + MAST_H + 0.45), "R{}".format(k + 1), CYAN, 1.0,
                avoid=[(80, BAR + 70, 760, BAR + 520)])


@shot(7.0)
def s_diffraction(u, d, img, tg):
    for r in RAD:
        place_radar(r, 1.0, t_global=tg)
    e = ease(u)
    set_cam(lerp((5.6, 7.6, 6.4), (7.9, 9.4, 5.5), e), lerp((15.0, 17.2, 3.2), (15.6, 17.8, 3.2), e), 42)
    w = ease(u / 0.28)
    if w < 1:
        set_texture(TEX_RED + (TEX_DANGER - TEX_RED) * w, None)
    else:
        set_texture(TEX_DANGER, "danger")
    a = env(u, 0.12, 0.22, 0.88, 0.98)
    lower_third(d, "SIGNALS BEND OVER RIDGES",
                "knife-edge diffraction (ITU-R P.526) turns shadows into a 0-40 dB danger field",
                a, extra="RADAR-VIS-01 mode 2: {:.0f} km\u00b2 of diffraction spill that pure line of sight "
                         "calls safe".format(res["radar_vision"]["mode2_zone2_km2"]))
    if a > 0.01:
        x0, y0, wd = W - 560, H - BAR - 150, 440
        panel(d, (x0 - 30, y0 - 50, x0 + wd + 30, y0 + 74), a)
        grad = (DANGER_CMAP(np.linspace(1, 0, wd))[:, :3] * 255).astype(np.uint8)
        bar = Image.fromarray(np.repeat(grad[None], 16, 0))
        img.paste(bar, (x0, y0), Image.new("L", bar.size, int(255 * a)))
        text(d, (x0, y0 - 12), "0 dB  ·  in sight", 20, a=a, anchor="ls")
        text(d, (x0 + 0.15 * wd, y0 + 44), "6 dB  ·  grazing", 20, a=a, anchor="ls")
        text(d, (x0 + wd, y0 - 12), "40 dB  ·  deep shadow", 20, a=a, anchor="rs")
        d.line((x0 + 0.15 * wd, y0, x0 + 0.15 * wd, y0 + 24), fill=c8(WHITE, a), width=2)


@shot(6.0)
def s_mission(u, d, img, tg):
    for r in RAD:
        place_radar(r, 1.0, t_global=tg)
    w = ease(u / 0.22)
    if w < 1:
        set_texture(TEX_DANGER + (TEX_MISSION - TEX_DANGER) * w, None)
    else:
        set_texture(TEX_MISSION, "mission")
    place_beacons((ease((u - 0.15) / 0.2), ease((u - 0.27) / 0.2)))
    e = ease(u)
    set_cam(lerp((8.0, -21.0, 21.0), (8.8, -18.5, 19.0), e), lerp((13.5, 9.0, 2.4), (13.5, 9.6, 2.4), e), 40)
    a = env(u, 0.1, 0.22, 0.88, 0.98)
    sub = "fly a drone 18 km from the valley floor to the target, unseen by both radars"
    lower_third(d, "THE MISSION", sub, a)
    avoid = [(80, H - BAR - 226, 200 + F(27).getlength(sub), H - BAR - 70)]
    label3d(d, BEACONS[0]["p"] + [0, 0, 1.75], "START", WHITE, ease((u - 0.25) / 0.15), avoid=avoid)
    label3d(d, BEACONS[1]["p"] + [0, 0, 1.75], "TARGET", GOLD, ease((u - 0.37) / 0.15), avoid=avoid)
    for k, r in enumerate(RAD):
        label3d(d, (r["x"], r["y"], r["z"] + MAST_H + 0.45), "R{}".format(k + 1), CYAN, 1.0, avoid=avoid)


def flight(route, other, u, d, img, tg, tag, title, color):
    set_texture(TEX_MISSION, "mission")
    for r in RAD:
        place_radar(r, 1.0, t_global=tg)
    place_beacons((1, 1))
    s = route.L * np.clip((u - 0.04) / 0.92, 0, 1)
    det_now = route.exposed(s) and 0 < s < route.L
    STATE["detect"] += ((1.0 if det_now else 0.0) - STATE["detect"]) * 0.35
    det = STATE["detect"]
    route.show(s, drone=True, detect=det)
    if other is not None:
        other.show(other.L, drone=False)
    c, f = route.chase(s)
    if STATE.get("owner") is not route:
        STATE.update(owner=route, cam=None, detect=0.0)
    if STATE["cam"] is None or u == 0:
        STATE["cam"] = (c, f)
    pc, pf = STATE["cam"]
    k = 0.12 if u > 0 and not PREVIEW else 1.0
    STATE["cam"] = (pc + (c - pc) * k, pf + (f - pf) * k)
    set_cam(STATE["cam"][0], STATE["cam"][1], 50)
    a = env(u, 0.03, 0.1, 0.94, 1.0)
    text(d, (100, BAR + 46), tag, 26, color=color, a=a, bold=True, track=6)
    text(d, (100, BAR + 80), title, 42, a=a, bold=True, track=1)
    pill_col = RED if det_now else GREEN
    blink = 0.65 + 0.35 * np.sin(2 * np.pi * 3 * tg) if det_now else 1.0
    label = "DETECTED BY RADAR" if det_now else "MASKED BY TERRAIN"
    x1 = 100 + F(24, True).getlength(label) + 70
    d.rounded_rectangle((100, BAR + 142, x1, BAR + 184), 21, fill=c8(pill_col * 0.35, 0.85 * a * blink),
                        outline=c8(pill_col, a * blink), width=2)
    d.ellipse((118, BAR + 155, 134, BAR + 171), fill=c8(pill_col, a * blink))
    text(d, (148, BAR + 163), label, 24, color=pill_col, a=a * blink, bold=True, anchor="lm", shadow=False)
    y0 = H - BAR - 210
    panel(d, (80, y0, 760, H - BAR - 40), a)
    text(d, (110, y0 + 26), "SEEN BY RADAR", 24, color=hexrgb("#c9d1d9"), a=a, track=4)
    text(d, (110, y0 + 58), "{:.0f} s".format(route.seen_s(s)), 92, color=RED if det_now else WHITE, a=a, bold=True)
    text(d, (470, y0 + 26), "DISTANCE", 24, color=hexrgb("#c9d1d9"), a=a, track=4)
    text(d, (470, y0 + 58), "{:.1f} km".format(s), 60, a=a, bold=True)
    routes = [(route, s, True)] + ([(other, other.L, False)] if other is not None else [])
    minimap(img, d, routes, a)
    return dict(tint=det * 0.42)


@shot(10.0)
def s_route_a(u, d, img, tg):
    if u == 0:
        STATE["cam"], STATE["detect"] = None, 0.0
    ROUTE_B.hide()
    return flight(ROUTE_A, None, u, d, img, tg, "ROUTE A", "RADAR-BLIND SHORTEST PATH", ORANGE)


@shot(12.5)
def s_route_b(u, d, img, tg):
    if u == 0:
        STATE["cam"], STATE["detect"] = None, 0.0
    return flight(ROUTE_B, ROUTE_A, u, d, img, tg, "ROUTE B", "EMCON LEAST-COST PATH  \u00b7  THIS PLUGIN", GREEN)


def overview_cam(u, phi0, phi1):
    phi = np.radians(phi0 + (phi1 - phi0) * u)
    return (18.0 + 24 * np.cos(phi), 11.0 + 24 * np.sin(phi), 23.0), (18.2, 11.4, 2.6)


@shot(8.0)
def s_reveal(u, d, img, tg):
    for r in RAD:
        place_radar(r, 1.0, t_global=tg)
    ROUTE_A.show(ROUTE_A.L, drone=False, width=1 + 1.4 * ease(u / 0.5))
    ROUTE_B.show(ROUTE_B.L, drone=False, width=1 + 1.4 * ease(u / 0.5))
    place_beacons((1, 1))
    set_texture(TEX_MISSION, "mission")
    c, f = overview_cam(ease(u), 285, 310)
    set_cam(c, f, 40)
    A, B = RT["radar_blind"]["sampled"], RT["emcon"]["sampled"]
    a = env(u, 0.1, 0.22, 2, 2)
    if a > 0.01:
        x0, y0 = W - 760, BAR + 70
        panel(d, (x0, y0, W - 80, y0 + 700), a)
        g = ease((u - 0.18) / 0.3)
        mx = max(A["los_time_s"], 1.0)
        for k, (lab, r, col) in enumerate((("ROUTE A  \u00b7  RADAR-BLIND", A, ORANGE),
                                           ("ROUTE B  \u00b7  EMCON (PLUGIN)", B, GREEN))):
            yy = y0 + 50 + k * 170
            text(d, (x0 + 40, yy), lab, 26, color=col, a=a, bold=True, track=3)
            wbar = 560 * r["los_time_s"] / mx * g
            d.rounded_rectangle((x0 + 40, yy + 46, x0 + 40 + max(wbar, 8), yy + 80), 8, fill=c8(col, a))
            text(d, (x0 + 40, yy + 96), "{:.1f} km   \u00b7   seen by radar {:.0f} s".format(
                r["length_km"], r["los_time_s"] * g), 26, a=a)
        red_pct = 100 * (1 - B["los_km"] / A["los_km"])
        a2 = env(u, 0.42, 0.55, 2, 2)
        text(d, (x0 + 40, y0 + 400), "-{:.0f} %".format(red_pct), 140, color=GREEN, a=a2, bold=True)
        text(d, (x0 + 44, y0 + 560), "TIME SEEN BY RADAR", 28, a=a2, track=4)
        L = RT["light"]["sampled"]
        text(d, (x0 + 44, y0 + 610), "lighter weights: -{:.0f} % for only {:+.0f} % distance".format(
            100 * (1 - L["los_km"] / A["los_km"]), 100 * (L["length_km"] / A["length_km"] - 1)), 24,
            color=hexrgb("#c9d1d9"), a=a2)
    avoid = [(W - 760, BAR + 70, W - 80, BAR + 770)]
    for k, r in enumerate(RAD):
        label3d(d, (r["x"], r["y"], r["z"] + MAST_H + 0.45), "R{}".format(k + 1), CYAN, 1.0, avoid=avoid)
    label3d(d, BEACONS[1]["p"] + [0, 0, 1.75], "TARGET", GOLD, 1.0, avoid=avoid)


@shot(6.0)
def s_proof(u, d, img, tg):
    for r in RAD:
        place_radar(r, 1.0, t_global=tg)
    c, f = overview_cam(u, 310, 322)
    set_cam(c, f, 40)
    a = env(u, 0.08, 0.2, 0.88, 0.99)
    d.rectangle((0, 0, W, H), fill=(5, 8, 14, int(150 * a)))
    text(d, (W / 2, BAR + 140), "VERIFIED", 40, color=GOLD, a=a, bold=True, track=20, anchor="mm")
    for k, (big, l1, l2) in enumerate((
            ("{:.2f} %".format(100 * CK.get("grass_agreement", float("nan"))), "agreement with GRASS r.viewshed",
             "all 810,000 cells"),
            ("{:.2f} %".format(100 * CK["brute_force_agreement"]), "agreement with brute-force ray tracing",
             "{:,} random cells".format(CK["brute_force_cells"])))):
        xc = W / 2 + (k - 0.5) * 720
        text(d, (xc, H / 2 - 30), big, 120, color=GREEN, a=a, bold=True, anchor="mm")
        text(d, (xc, H / 2 + 60), l1, 30, a=a, anchor="mm")
        text(d, (xc, H / 2 + 100), l2, 24, color=hexrgb("#9aa4b1"), a=a, anchor="mm")
    text(d, (W / 2, H - BAR - 90), "RUNS INSIDE QGIS  \u00b7  FULLY OFFLINE  \u00b7  NUMPY + SCIPY + GDAL", 26,
         color=hexrgb("#d6dde6"), a=a, track=5, anchor="mm")


@shot(5.5)
def s_end(u, d, img, tg):
    c, f = overview_cam(u, 322, 330)
    set_cam(c, f, 40)
    a = env(u, 0.15, 0.32, 0.86, 0.99)
    d.rectangle((0, 0, W, H), fill=(0, 0, 0, int(255 * ease(u / 0.3))))
    text(d, (W / 2, H * 0.40), "RADAR TERRAIN MASKING", 92, a=a, bold=True, track=14, anchor="mm")
    text(d, (W / 2, H * 0.48), "QGIS PROCESSING PLUGIN  \u00b7  v1.0.0", 30, color=CYAN, a=a, track=8, anchor="mm")
    text(d, (W / 2, H * 0.56), "Jayneshkumar Vishwakarma  \u00b7  Nisarg Vashi", 30, a=a, anchor="mm")
    text(d, (W / 2, H - BAR - 70), "Elevation: Copernicus DEM GLO-30 \u00a9 DLR e.V. 2010-2014 and \u00a9 Airbus Defence "
         "and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA.", 19,
         color=hexrgb("#9aa4b1"), a=a, anchor="mm", shadow=False)
    text(d, (W / 2, H - BAR - 40), "Radar sites are hypothetical and do not represent real installations.", 19,
         color=hexrgb("#9aa4b1"), a=a, anchor="mm", shadow=False)
    return dict(fade=1 - ease((u - 0.9) / 0.1))


# --------------------------------------------------------------------------- #
# render
# --------------------------------------------------------------------------- #
class Recorder:
    """Collects overlay drawing calls while a shot sets up the 3D scene; replayed onto the render."""

    def __init__(self):
        self.ops = []
        self._measure = ImageDraw.Draw(Image.new("RGB", (8, 8)))

    def textlength(self, *a, **k):
        return self._measure.textlength(*a, **k)

    def paste(self, *a, **k):
        self.ops.append(("paste", a, k))

    def __getattr__(self, name):
        def record(*a, **k):
            self.ops.append((name, a, k))
        return record

    def replay(self, img):
        d = ImageDraw.Draw(img, "RGBA")
        for name, a, k in self.ops:
            (img.paste if name == "paste" else getattr(d, name))(*a, **k)


STILLS = {("s_shadows", 0.62): "real_terrain_coverage.jpg", ("s_route_b", 0.55): "real_terrain_flight.jpg",
          ("s_reveal", 0.85): "real_terrain_routes.jpg"}
PREVIEW = os.environ.get("RTM_PREVIEW")  # folder: render two stills per shot instead of the video
video = None if PREVIEW else Video(MP4)
t0 = time.time()
tg = 0.0
for fn, seconds, xfade in SHOTS:
    n = int(round(seconds * FPS))
    ts = time.time()
    keys = {round(u_ * (n - 1)): name for (sn, u_), name in STILLS.items() if sn == fn.__name__}
    for k in ([int(0.35 * (n - 1)), int(0.8 * (n - 1))] if PREVIEW else range(n)):
        u = k / (n - 1)
        rec = Recorder()
        g = fn(u, rec, rec, tg) or {}
        base = grab()
        if g.get("tint"):
            base += (RED - base) * (EDGE * g["tint"])
        pic = Image.fromarray((np.clip(base, 0, 1) * 255).astype(np.uint8))
        rec.replay(pic)
        arr = np.asarray(pic, np.float32)
        arr *= g.get("fade", 1.0)
        bars = int(BAR * g.get("bars", 1.0))
        if bars:
            arr[:bars] = 0
            arr[H - bars:] = 0
        out = arr.astype(np.uint8)
        if PREVIEW:
            os.makedirs(PREVIEW, exist_ok=True)
            Image.fromarray(out).save(os.path.join(PREVIEW, "{}_{:03d}.jpg".format(fn.__name__, k)), quality=85)
            tg += 1.0
            continue
        if xfade and video.prev is not None and k < XF:
            wgt = (k + 1) / (XF + 1)
            out = (video.prev.astype(np.float32) * (1 - wgt) + out * wgt).astype(np.uint8)
        video.write(out)
        if k in keys:
            Image.fromarray(out).save(os.path.join(DOCS, keys[k]), quality=88)
        tg += 1.0 / FPS
        if k == n - 1:
            video.prev = out
    print("  {:<14s} {:5.1f} s  ({} frames, {:.2f} s/frame)".format(fn.__name__, time.time() - ts, n,
                                                                    (time.time() - ts) / n))
if video is not None:
    video.close()
    print("wrote {}  ({:.1f} s of video, {:.1f} MB, rendered in {:.0f} s)".format(
        MP4, video.n / FPS, os.path.getsize(MP4) / 1e6, time.time() - t0))
