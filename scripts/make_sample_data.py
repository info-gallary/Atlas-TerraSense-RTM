"""Generate a synthetic but realistic demo theater for the plugin.

Creates ``sample_data/`` with:

* ``dsm.tif``   obstacle-inclusive surface (25 m, EPSG:32643 UTM 43N, ~3900-5300 m)
* ``dem.tif``   bare-earth elevation (DSM without canopy/boulders)
* ``wind_shear.tif``  leeward rotor / ridge shear index
* ``radars.gpkg``     two emitters with spec field names h_radar, f_GHz, max_range (km), weight, name
* ``nodes.gpkg``      start / target nodes with an ``order`` field

Usage:  python scripts/make_sample_data.py [output_dir]
"""

import os
import sys

import numpy as np
from osgeo import gdal, ogr, osr
from scipy import ndimage

gdal.UseExceptions()
ogr.UseExceptions()

EPSG = 32643
X0, Y0, CELL, N = 440_000.0, 3_790_000.0, 25.0, 600


def fractal(n, seed):
    rng = np.random.default_rng(seed)
    z = np.zeros((n, n))
    for octave in range(1, 8):
        s = 2 ** octave
        coarse = rng.standard_normal((s + 1, s + 1)) / octave ** 1.6
        z += ndimage.zoom(coarse, n / (s + 1), order=3)[:n, :n]
    return (z - z.min()) / (z.max() - z.min())


def terrain():
    rr, cc = np.mgrid[0:N, 0:N].astype(np.float64)
    xs, ys = cc / N, rr / N
    dem = 4000.0 + 900.0 * fractal(N, 42)
    # NE-SW main ridge and a parallel valley that offers terrain masking
    ridge = np.exp(-((xs + ys - 1.05) / 0.08) ** 2)
    valley = np.exp(-((xs + ys - 1.35) / 0.06) ** 2)
    dem += 650.0 * ridge - 280.0 * valley
    # featureless snowfield / plain in the SW corner (TRN-denied)
    plain = np.clip((0.22 - np.hypot(xs - 0.14, ys - 0.84)) / 0.06, 0, 1)
    plain = ndimage.gaussian_filter(plain, 4)
    flat_level = 4050.0
    ripples = 0.25 * fractal(N, 99)  # sub-metre snow sastrugi
    dem = dem * (1 - plain) + (flat_level + ripples) * plain
    # canopy band at low elevation + scattered boulders => DSM
    rng = np.random.default_rng(7)
    canopy_mask = ndimage.gaussian_filter((dem < 4250).astype(float) * (1 - plain), 3) > 0.5
    canopy = np.where(canopy_mask, 12.0 + 6.0 * rng.random((N, N)), 0.0)
    boulders = (rng.random((N, N)) > 0.985) * rng.uniform(2, 6, (N, N)) * (1 - plain)
    dsm = dem + ndimage.uniform_filter(canopy, 3) + boulders
    # wind shear: strongest on lee (east-facing) slopes near crests
    gy, gx = np.gradient(dem, CELL)
    lee = np.clip(-gx, 0, None)  # terrain falling to the east (westerly wind)
    wind = ndimage.gaussian_filter(lee * (1 + 2 * ridge), 2)
    return dem.astype(np.float32), dsm.astype(np.float32), wind.astype(np.float32)


def write_tif(path, arr, srs):
    drv = gdal.GetDriverByName("GTiff")
    ds = drv.Create(path, N, N, 1, gdal.GDT_Float32, ["COMPRESS=DEFLATE", "TILED=YES"])
    ds.SetGeoTransform((X0, CELL, 0, Y0, 0, -CELL))
    ds.SetProjection(srs.ExportToWkt())
    b = ds.GetRasterBand(1)
    b.SetNoDataValue(-9999)
    b.WriteArray(arr)
    ds = None


def write_points(path, layer_name, srs, fields, rows):
    if os.path.exists(path):
        os.remove(path)
    ds = ogr.GetDriverByName("GPKG").CreateDataSource(path)
    lyr = ds.CreateLayer(layer_name, srs, ogr.wkbPoint)
    for name, kind in fields:
        lyr.CreateField(ogr.FieldDefn(name, kind))
    for (x, y), attrs in rows:
        f = ogr.Feature(lyr.GetLayerDefn())
        for k, v in attrs.items():
            f.SetField(k, v)
        g = ogr.Geometry(ogr.wkbPoint)
        g.AddPoint_2D(x, y)
        f.SetGeometry(g)
        lyr.CreateFeature(f)
    ds = None


def cell_xy(r, c):
    return X0 + (c + 0.5) * CELL, Y0 - (r + 0.5) * CELL


def main(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(EPSG)
    dem, dsm, wind = terrain()
    write_tif(os.path.join(out_dir, "dem.tif"), dem, srs)
    write_tif(os.path.join(out_dir, "dsm.tif"), dsm, srs)
    write_tif(os.path.join(out_dir, "wind_shear.tif"), wind, srs)

    # radar 1: hill-top S-band surveillance, radar 2: X-band fire-control
    r1 = np.unravel_index(np.argmax(dem[60:200, 380:560]), (140, 180))
    r1 = (r1[0] + 60, r1[1] + 380)
    r2 = np.unravel_index(np.argmax(dem[300:420, 470:580]), (120, 110))
    r2 = (r2[0] + 300, r2[1] + 470)
    write_points(os.path.join(out_dir, "radars.gpkg"), "radars", srs,
                 [("name", ogr.OFTString), ("h_radar", ogr.OFTReal), ("f_GHz", ogr.OFTReal),
                  ("max_range", ogr.OFTReal), ("weight", ogr.OFTReal)],
                 [(cell_xy(*r1), dict(name="S-band surveillance", h_radar=15.0, f_GHz=3.0,
                                      max_range=20.0, weight=1.0)),
                  (cell_xy(*r2), dict(name="X-band fire control", h_radar=8.0, f_GHz=9.5,
                                      max_range=12.0, weight=1.0))])
    write_points(os.path.join(out_dir, "nodes.gpkg"), "nodes", srs,
                 [("order", ogr.OFTInteger), ("role", ogr.OFTString)],
                 [(cell_xy(520, 40), dict(order=1, role="start")),
                  (cell_xy(95, 455), dict(order=2, role="target"))])
    print("Sample data written to", os.path.abspath(out_dir))
    print("  DSM range {:.0f}-{:.0f} m, radars at cells {} and {}".format(
        float(dsm.min()), float(dsm.max()), r1, r2))


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "..", "sample_data"))
