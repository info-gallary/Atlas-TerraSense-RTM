"""GDAL based raster reading, grid alignment and writing.

All arrays handed to the numerical core are ``float32`` with ``NaN`` for
NoData. Every auxiliary raster is resampled onto a single reference grid
(normally the DSM) so cell-by-cell algebra is exact.
"""

import os

import numpy as np
from osgeo import gdal, osr

from .grid import Grid

gdal.UseExceptions()

DEFAULT_NODATA = -9999.0

_RESAMPLE = {
    "nearest": gdal.GRA_NearestNeighbour,
    "bilinear": gdal.GRA_Bilinear,
    "cubic": gdal.GRA_Cubic,
    "average": gdal.GRA_Average,
    "max": gdal.GRA_Max,
}


def srs_from_wkt(wkt):
    srs = osr.SpatialReference()
    if wkt:
        srs.ImportFromWkt(wkt)
        srs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    return srs


def linear_unit_m(wkt):
    """Metres per CRS linear unit; raises for geographic CRSs."""
    srs = srs_from_wkt(wkt)
    if not wkt:
        return 1.0
    if srs.IsGeographic():
        raise ValueError(
            "The elevation raster uses a geographic CRS (degrees). Distances, "
            "slopes and Earth-curvature corrections need a projected CRS in "
            "metres - reproject the DSM/DEM (e.g. to the local UTM zone) first."
        )
    factor = srs.GetLinearUnits()
    return float(factor) if factor and factor > 0 else 1.0


def read_band(path, band=1, crs_wkt=None):
    """Read one band as float32 (NaN = NoData).

    Returns ``(array, Grid, crs_wkt)``. ``crs_wkt`` overrides the CRS stored
    in the file (QGIS lets users assign a CRS to a layer without one).
    """
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("Cannot open raster: {}".format(path))
    wkt = crs_wkt or ds.GetProjection()
    rb = ds.GetRasterBand(band)
    arr = rb.ReadAsArray().astype(np.float32)
    nd = rb.GetNoDataValue()
    if nd is not None:
        if np.isnan(nd):
            pass
        else:
            arr[arr == np.float32(nd)] = np.nan
    arr[~np.isfinite(arr)] = np.nan
    grid = Grid.from_geotransform(
        ds.GetGeoTransform(), ds.RasterYSize, ds.RasterXSize, linear_unit_m(wkt)
    )
    ds = None
    return arr, grid, wkt


def read_grid(path, crs_wkt=None):
    """Return ``(Grid, crs_wkt)`` without reading pixel data."""
    ds = gdal.Open(path, gdal.GA_ReadOnly)
    if ds is None:
        raise IOError("Cannot open raster: {}".format(path))
    wkt = crs_wkt or ds.GetProjection()
    grid = Grid.from_geotransform(
        ds.GetGeoTransform(), ds.RasterYSize, ds.RasterXSize, linear_unit_m(wkt)
    )
    ds = None
    return grid, wkt


def resampled_grid(grid, cell_size):
    """Grid covering the same extent with a new (CRS-unit) cell size."""
    if not cell_size or cell_size <= 0:
        return grid
    xmin, ymin, xmax, ymax = grid.extent
    cols = max(1, int(round((xmax - xmin) / cell_size)))
    rows = max(1, int(round((ymax - ymin) / cell_size)))
    return Grid(xmin, ymax, (xmax - xmin) / cols, (ymax - ymin) / rows, rows, cols, grid.unit_m)


def warp_to_grid(path, grid, dst_wkt, src_wkt=None, resample="bilinear", band=1):
    """Resample a raster (any CRS/resolution) onto ``grid`` in ``dst_wkt``.

    Cells not covered by the source raster become NaN.
    """
    src = gdal.Open(path, gdal.GA_ReadOnly)
    if src is None:
        raise IOError("Cannot open raster: {}".format(path))
    if band != 1:
        src = gdal.Translate("", src, format="VRT", bandList=[band])
    xmin, ymin, xmax, ymax = grid.extent
    opts = gdal.WarpOptions(
        format="MEM",
        outputBounds=(xmin, ymin, xmax, ymax),
        width=grid.cols,
        height=grid.rows,
        dstSRS=dst_wkt or None,
        srcSRS=src_wkt or None,
        resampleAlg=_RESAMPLE.get(resample, gdal.GRA_Bilinear),
        dstNodata=DEFAULT_NODATA,
        outputType=gdal.GDT_Float32,
        multithread=True,
    )
    out = gdal.Warp("", src, options=opts)
    arr = out.GetRasterBand(1).ReadAsArray().astype(np.float32)
    arr[(arr == np.float32(DEFAULT_NODATA)) | ~np.isfinite(arr)] = np.nan
    out = None
    src = None
    return arr


def driver_for_path(path):
    ext = os.path.splitext(path)[1].lower()
    return {
        ".tif": "GTiff",
        ".tiff": "GTiff",
        ".img": "HFA",
        ".asc": "AAIGrid",
        ".sdat": "SAGA",
        ".nc": "netCDF",
        ".vrt": "GTiff",
        ".gpkg": "GPKG",
    }.get(ext, "GTiff")


def write_band(path, array, grid, crs_wkt, nodata=DEFAULT_NODATA, dtype=gdal.GDT_Float32,
               description=None):
    """Write a single-band raster. NaN cells are written as ``nodata``."""
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    drv_name = driver_for_path(path)
    drv = gdal.GetDriverByName(drv_name)
    create_opts = []
    if drv_name == "GTiff":
        create_opts = ["COMPRESS=DEFLATE", "TILED=YES", "BIGTIFF=IF_SAFER", "PREDICTOR=1"]
    rows, cols = array.shape
    if drv_name in ("GTiff", "HFA", "GPKG", "netCDF"):
        ds = drv.Create(path, cols, rows, 1, dtype, options=create_opts)
        _fill(ds, array, grid, crs_wkt, nodata, description)
        ds.FlushCache()
        ds = None
    else:  # drivers that only support CreateCopy
        mem = gdal.GetDriverByName("MEM").Create("", cols, rows, 1, dtype)
        _fill(mem, array, grid, crs_wkt, nodata, description)
        drv.CreateCopy(path, mem)
        mem = None
    return path


def _fill(ds, array, grid, crs_wkt, nodata, description):
    ds.SetGeoTransform(grid.geotransform)
    if crs_wkt:
        ds.SetProjection(crs_wkt)
    band = ds.GetRasterBand(1)
    data = np.array(array, dtype=np.float64, copy=True)
    data[~np.isfinite(data)] = nodata
    band.SetNoDataValue(nodata)
    band.WriteArray(data)
    if description:
        band.SetDescription(description)
