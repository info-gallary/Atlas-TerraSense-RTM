"""Raster grid geometry helpers (north-up rasters only)."""

from dataclasses import dataclass

import numpy as np


@dataclass
class Grid:
    """A north-up raster grid.

    ``x0, y0`` is the upper-left corner, ``xres``/``yres`` are positive cell
    sizes in CRS units and ``unit_m`` converts CRS units to metres.
    Cell (row i, col j) has its centre at
    ``(x0 + (j + 0.5) * xres, y0 - (i + 0.5) * yres)``.
    """

    x0: float
    y0: float
    xres: float
    yres: float
    rows: int
    cols: int
    unit_m: float = 1.0

    # ------------------------------------------------------------------ #
    @classmethod
    def from_geotransform(cls, gt, rows, cols, unit_m=1.0):
        if abs(gt[2]) > 1e-12 or abs(gt[4]) > 1e-12:
            raise ValueError(
                "Rotated/sheared rasters are not supported - warp the raster "
                "to a north-up grid first."
            )
        if gt[5] >= 0:
            raise ValueError("Raster must be north-up (negative pixel height).")
        return cls(gt[0], gt[3], gt[1], -gt[5], int(rows), int(cols), float(unit_m))

    @property
    def geotransform(self):
        return (self.x0, self.xres, 0.0, self.y0, 0.0, -self.yres)

    @property
    def shape(self):
        return (self.rows, self.cols)

    @property
    def dx_m(self):
        """Cell width in metres."""
        return self.xres * self.unit_m

    @property
    def dy_m(self):
        """Cell height in metres."""
        return self.yres * self.unit_m

    @property
    def extent(self):
        """(xmin, ymin, xmax, ymax) in CRS units."""
        return (
            self.x0,
            self.y0 - self.rows * self.yres,
            self.x0 + self.cols * self.xres,
            self.y0,
        )

    # ------------------------------------------------------------------ #
    def xy_to_cell(self, x, y):
        """Return the (row, col) of the cell containing ``(x, y)``.

        Returns ``None`` when the point lies outside the grid.
        """
        col = int(np.floor((x - self.x0) / self.xres))
        row = int(np.floor((self.y0 - y) / self.yres))
        if 0 <= row < self.rows and 0 <= col < self.cols:
            return row, col
        return None

    def cell_center(self, row, col):
        """Map coordinates of a cell centre (works with arrays too)."""
        x = self.x0 + (np.asarray(col) + 0.5) * self.xres
        y = self.y0 - (np.asarray(row) + 0.5) * self.yres
        return x, y

    def window(self, r0, r1, c0, c1):
        """Return a sub-grid for rows r0..r1-1 and cols c0..c1-1."""
        return Grid(
            self.x0 + c0 * self.xres,
            self.y0 - r0 * self.yres,
            self.xres,
            self.yres,
            r1 - r0,
            c1 - c0,
            self.unit_m,
        )
