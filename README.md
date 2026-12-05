# Atlas TerraSense · Radar Terrain Masking (RTM)

This repository holds the **Radar Terrain Masking QGIS plugin** (TerraSense TS-01) and **TerraSense**, a local terrain-screening workspace built on the same numerical core. Both are by Atlas AI Research.

## Radar Terrain Masking — QGIS Processing plugin

A QGIS Processing plugin that implements two specifications by Jayneshkumar Vishwakarma:

1. **3D Terrain-Aspect Radar Occlusion & Low-Altitude Trajectory Plugin.** Covers Modules A–G, the unified friction surface and an anisotropic least-cost EMCON route.
2. **Radar Vision & Electromagnetic Visibility Engine (DRONE-UAV-P2/RADAR-VIS-01).** A dual-mode engine: geometric line of sight, or refraction plus diffraction with a 3-zone map.

**Atlas TerraSense** is Atlas's planning intelligence MCP tool. Its first workflow reuses the plugin's terrain calculations for civilian survey planning. See the [TerraSense setup guide](terrasense/README.md).

The plugin runs **fully air-gapped**. It needs only the NumPy, SciPy and GDAL that ship with QGIS. GRASS `r.viewshed` is an optional second line-of-sight engine.

| Attenuation + EMCON route (full pipeline) | Radar Vision zones (Mode 2) |
| --- | --- |
| ![route](docs/demo_attenuation_route.png) | ![zones](docs/demo_radar_vision_zones.png) |
| Red = direct line of sight, green = masked; magenta = least-cost route | Red = Class 1 direct, orange = Class 2 spillover, green = Class 3 blind |

**Demo videos** (attached to the v1.0.0 release):
- `radar_terrain_masking_qgis_demo.mp4`: the plugin running in the real QGIS 3.44 desktop app on real terrain. It covers the menu, the toolbox, the dialogs, a run, styled results, the attribute table and Radar Vision. Part 2 shows the TerraSense portal over MCP: the tool catalogue, a decision brief with the evidence trail of tool calls behind it, and the MCP activity log. See [section 8](#8-proof-on-real-terrain-copernicus-dem).
- `radar_terrain_masking_real_terrain.mp4`: a cinematic 3D explainer of the same results.

---

## 1. Install

1. In QGIS, open **Plugins ▸ Manage and Install Plugins ▸ Install from ZIP**.
2. Choose `dist/radar_terrain_masking-1.0.0.zip` and click **Install Plugin**.
3. The tools appear in the **Processing Toolbox** under *Radar Terrain Masking*. They're also in **Raster ▸ Radar Terrain Masking** and on two toolbar buttons.

Requirements: QGIS 3.22 or newer. It has been tested on **QGIS 3.44.3 and 3.40.11 LTR** on Windows (OSGeo4W). No extra Python packages are needed.

## 2. Quick start with the demo data

`sample_data/` is a synthetic 15 × 15 km Ladakh-style theatre in UTM 43N at 25 m resolution, with elevations of 3,970–5,540 m. It includes a ridge-and-valley system, a featureless snowfield, a forest band, a wind-shear grid, two radars and start/target nodes.

1. Load `dsm.tif`, `dem.tif`, `wind_shear.tif`, `radars.gpkg` and `nodes.gpkg`.
2. Run **Radar terrain masking – full pipeline (A-G + route)** with:
   - DSM = `dsm`, DEM = `dem`
   - Radar emitter nodes = `radars`
   - Wind shear grid = `wind_shear`
   - Start & target nodes = `nodes`, node order field = `order`
3. Click **Run**. On a laptop it takes about 5 s. The outputs load already styled: C_total, attenuation in dB, visibility and the 3D route.

Regenerate the data at any time with `python scripts/make_sample_data.py`.

## 3. Your own data

| Input | Requirement |
| --- | --- |
| DSM | GeoTIFF (or any GDAL raster) in a **projected CRS in metres**, such as the local UTM zone. Obstacle-inclusive. 2–12.5 m works well. |
| DEM (optional) | Bare earth. It is used for the LoC flight floor and for the antenna base (h_radar is AGL). It's resampled to the DSM grid automatically. |
| Radar emitters | Point layer in any CRS (reprojected on the fly). The fields `h_radar` (m AGL), `f_GHz`, `max_range` (km by default, or m) and `weight` are picked up automatically. Empty or missing values use the defaults in the dialog. |
| Start & target nodes | Point layer. Nodes are visited in order: start, optional waypoints, target. Use the *order field* or feature order. One output line is produced per leg. |
| Wind shear (optional) | Any raster. It's resampled to the DSM grid and normalised to 0–1 by default. |

Large DSMs: memory use is about 10 float32 copies of the grid. Above roughly 40 M cells, set **Processing cell size** (an advanced parameter). Routing grids above 6 M cells are coarsened automatically, or you can set a *search corridor* or a *routing cell size*.

## 4. Tools in the toolbox

| Tool | Spec | What it produces |
| --- | --- | --- |
| **Radar terrain masking – full pipeline** | §3–§5 | Everything below in one run |
| **Radar Vision – dual-mode** | RADAR-VIS-01 | Binary visibility; in Mode 2, diffraction loss in dB and zones 1/2/3 |
| A – Adaptive flight floor | Module A | `Z_target` = DSM + 3 m (LAC) or DEM + H_buffer, 5–7 m (LoC) |
| B-D – Radar occlusion, aspect & diffraction | Modules B, C, D | V, attenuation (dB), leakage L, slope exposure S, illumination I, dominant-radar azimuth |
| F – Terrain heterogeneity & TRN penalty | Module F | σ_terrain (5×5 std-dev), P_TRN |
| Unified friction surface | §4 eq. 8 | C_total |
| E/G – EMCON least-cost trajectory | Modules E, G, §4 | 3D `LineStringZ` (Z = Z_target) with mission statistics |

Every tool supports batch mode and the graphical modeler, and can be scripted with `processing.run("radarterrain:<id>", {...})`. Each tool's help panel lists its formulas.

### Route attributes

`length_2d_m`, `length_3d_m`, `climb_m`, `descent_m`, `time_s`, `cost`, `los_length_m`, `los_pct`, `los_time_s` (time in direct line of sight), `min_atten_db`, `max_radial_ms` (peak Doppler radial velocity while illuminated), `below_mdv_pct`, `ins_drift_m` (E_drift = σ_INS·t), `trn_gap_s` / `trn_gap_drift_m` (longest stretch over featureless terrain), `power_factor` (mean √(ρ₀/ρ)).

To get the spec's GeoPackage deliverable, save the route output as `.gpkg`.

## 5. Method

**Line of sight (Module B).**

- Rays are cast from the antenna to *every perimeter cell* of the range window. This is a radial sweep in the Franklin–Ray R2 family, the scheme GDAL and GRASS use, vectorised in NumPy.
- The DSM occludes, and the target flies at the per-cell `Z_target`.
- Heights are corrected by d²/(2·k·R_earth) with k = 4/3.
- A target is visible if its elevation-angle tangent is at least the maximum over the terrain samples in front of it.

**Diffraction (Module D).**

- The obstacle that sets that maximum is the dominant knife edge.
- Its height above the radar–target ray, h, is exact in the flattened frame. It gives ν = h·√(2/λ·(1/d₁+1/d₂)) for *every* cell: negative in the clear, positive in shadow.
- The loss is J(ν) from ITU-R P.526-15. The result is the continuous attenuation raster (minimum over all radars).
- For the cost surface, shadow cells get a leakage index L: 1 at the shadow boundary (≈6 dB), falling linearly in dB to 0 at *A_mask* (30 dB by default). P_diff = W_diff·L.
- The spec's fast EDT approximation is also available: L = 1 − D_shadow/D_max.

**Aspect (Module C).** Slope exposure = |aspect − radar azimuth| wrapped to 0–180°, divided by 180 and multiplied by illumination. Only cells the radar actually reaches pay this penalty. Flat cells (slope < 1°) count as neutral (90°).

**Multiple radars.**

- *Maximum* (the worst-case default): V, L and S are maxima over emitters. Leakage is not added on top of direct line of sight.
- *Weighted sum*: Σ w_k·layer_k.

**Routing.**

- Each edge i→j has weight L·(Cᵢ+Cⱼ)/2·F_slope·F_Doppler·F_power. It is solved with `scipy.sparse.csgraph.dijkstra` on the directed 8-neighbour graph, so uphill and downhill moves cost differently.
- F_Doppler = 1 + W_dop·I·clip((V·|cos(ψ−Az)| − MDV)/(V − MDV), 0, 1). Moves tangential to the radar's look direction, or slower than the MDV, are cheapest.
- F_power = √(ρ₀/ρ_ISA(Z_target)), which is ≈ 1.25 at 4,500 m.

## 6. Corrections and clarifications to the specifications

These came up during implementation and were verified numerically. Please review them.

1. **GRASS refraction coefficient (spec §5).**
   - The spec says `refraction_coeff=0.14286` is "equivalent to k = 4/3". It is not. r.viewshed lowers targets by d²·(1−c)/(2R), so k = 1/(1−c).
   - 0.14286 (1/7, the *optical* value) gives k = 7/6. **k = 4/3 needs c = 0.25.**
   - This was verified on smooth terrain (30 m mast, 3 m target). GRASS with c = 0.14286 puts the horizon at 27,800 m; analytic k = 7/6 gives 27,812 m. With c = 0.25 it's 29,700 m against an analytic 29,732 m for k = 4/3.
   - The plugin's GRASS engine passes c = 1 − 1/k.
2. **Knife-edge loss formula (spec eq. 4).**
   - −20·log10(0.225/ν) is the large-ν branch of Lee's approximation, accurate only for ν > 2.4. At the spec's threshold ν = 0.78 it under-states the loss by about 1.6 dB.
   - The default is therefore ITU-R P.526 J(ν), which RADAR-VIS-01 prescribes and which converges to the spec formula (< 0.1 dB apart for ν > 3).
   - The full Lee piecewise model is available as an option.
3. **RADAR-VIS-01 zone limits.** The exact loss at ν = 0 is 6.03 dB, and at ν = 2.4 it's 20.54 dB. The spec table rounds these to 6 and 20 dB. Zones are classified on ν, which is exact and equivalent to classifying on L_total = min_k L_k.
4. **RADAR-VIS-01 sampling.**
   - The blueprint casts 720–1440 polar rays and interpolates the results back onto the grid. That aliases at long range and smears shadow edges.
   - The plugin casts one ray per perimeter cell instead: about 16,000 rays at a 2,000-cell range, with no polar resampling.
   - It agrees with an exhaustive per-cell line-of-sight reference on 99.4% of cells.
5. **σ_terrain (Module F).** `generic_filter(np.std)` is replaced by an equivalent box-filter formula. On a 400×400 grid it measured **216× faster** and identical to within 3×10⁻⁸ m. It's computed in float64 on a de-meaned surface. A naive single-precision version erred by **up to 2.2 m** at 5,000 m elevations, where the true σ is about 0.3 m. That would flip cells across the 1.5 m TRN threshold.
6. **For your review — LoC flight floor.**
   - Z_target = DEM + 5–7 m is implemented exactly as specified. Note that it sits *below* a typical 15–25 m forest canopy.
   - Because the occluder is the obstacle-inclusive DSM, LoC targets under canopy are hidden by the trees.
   - If the intent is "5–7 m above the canopy top", use LAC-style DSM + clearance instead. The *LAC surface clearance* parameter is adjustable.

## 7. Validation

| Check | Result |
| --- | --- |
| Unit tests (numerical core, `tests/test_core.py`) | 29 / 29 pass |
| Integration tests in real QGIS + GRASS (`tests/run_qgis_integration.py`) | 35 / 35 pass on QGIS 3.44.3 and on 3.40.11 LTR |
| Smooth-Earth radar horizon vs √(2R_eff·h₁)+√(2R_eff·h₂) | within ±2 cells |
| Fresnel ν behind a knife edge vs hand calculation | matches to 1e-3 |
| Built-in tracer vs exhaustive per-cell line of sight (rugged fractal terrain) | 99.41 % of cells agree |
| Built-in tracer vs GRASS r.viewshed (demo DSM, 2 radars, LAC) | 98.83 % of cells agree |
| C_total vs eq. 8 recomputed by hand; LAC/LoC Z_target; ISA density 0.777 kg/m³ at 4,500 m | exact |

Run everything with `scripts\run_tests.bat [OSGeo4W folder]`. Set `QGIS_APP=qgis-ltr` first to test the LTR build.

## 8. Proof on real terrain (Copernicus DEM)

The plugin was also run on real elevation data:
- **Data:** a 27 × 27 km window of the Copernicus GLO-30 DEM over the Beas valley near Kullu, Himachal Pradesh. That's 900 × 900 cells at 30 m, with elevations of 1,208–4,912 m.
- **Radars:** two hypothetical sites on ridge tops, R1 (S-band surveillance, 30 km range) and R2 (X-band tracker, 20 km range).
- **Mission:** a UAS flies from the valley floor to a side valley 18 km away.

The script calls the plugin's own Processing algorithms headlessly, exactly as the toolbox does.

**Software demo (1080p, ~3 min):** `radar_terrain_masking_qgis_demo.mp4`, attached to the **v1.0.0 release**. Part 1 is the real QGIS desktop application with the plugin installed, working on this data:
- the Raster menu and toolbar entries, and the Processing Toolbox search
- the full-pipeline dialog, a run, and the styled outputs
- toggling layers and reading the route's attribute table
- Radar Vision Mode 2 from the toolbar

Part 2 is the [TerraSense portal](terrasense/README.md) on its bundled synthetic dataset:
- the seven MCP tools, and the client configuration that gives an AI agent the same tools
- terrain layers and user-placed candidate sites, each screened by an MCP tool
- a decision brief, with the evidence trail of MCP calls behind its figures
- the live MCP activity log, and the 3D terrain view

A script drives the GUI, and QGIS captures its own windows frame by frame. The portal is driven the same way in a headless browser, which captures the page. Only the pointer, captions and zooms are added afterwards. The run times shown are measured during the recording, so they are slower than normal.

| Full-pipeline dialog in QGIS | Radar Vision zones + EMCON route in QGIS |
| --- | --- |
| ![dialog](docs/qgis_demo_dialog.jpg) | ![zones](docs/qgis_demo_zones.jpg) |

| TerraSense: decision brief with its evidence trail | TerraSense: MCP activity log |
| --- | --- |
| ![evidence trail](docs/terrasense_portal_evidence_trail.jpg) | ![MCP activity](docs/terrasense_portal_mcp_activity.jpg) |

**3D video (1080p, ~80 s):** `radar_terrain_masking_real_terrain.mp4`, also attached to the release. It shows the radars sweeping the real valley, the diffraction field, and a chase-camera flight of both routes with a live "seen by radar" counter. Both videos are kept out of the repository to keep it small.

![Radar coverage on real terrain](docs/real_terrain_coverage.jpg)

| Chase camera: EMCON route hidden by terrain | Both routes compared |
| --- | --- |
| ![flight](docs/real_terrain_flight.jpg) | ![routes](docs/real_terrain_routes.jpg) |

**The visibility is correct.**

| Check | Result |
| --- | --- |
| Plugin vs GRASS r.viewshed, all 810,000 cells | 98.92 % agree |
| Plugin vs an independent brute-force ray test (bilinear terrain every 5 m, 4,000 random in-range cells) | 99.15 % agree |

The disagreements are mostly isolated cells along visibility edges, where rays graze the terrain.

**The routing hides the aircraft.** All routes share the same 3 m flight floor and fly at 25 m/s.

| Route | Length | Time in radar line of sight | Path exposed |
| --- | --- | --- | --- |
| Straight line (reference) | 18.4 km | 434 s | 59.0 % |
| Radar-blind least-cost (all radar weights 0) | 21.8 km | 392 s | 45.1 % |
| Light stealth (every default weight ÷ 50) | 24.0 km | 146 s | 15.2 % |
| **EMCON, plugin defaults** | 39.9 km | **24 s** | **1.5 %** |

The weights set the trade-off between stealth and distance:
- **Light weights:** 63 % less time in radar line of sight for only 10 % extra distance.
- **Default weights (W_los = 100):** a hidden cell is about 100 times cheaper than a visible one. The route therefore cuts exposure by 94 %, but takes an 83 % longer path through the deep shadow below R1's ridge.

**RADAR-VIS-01 on the same terrain:**
- **Mode 1** (geometric line of sight) sees 324.9 km².
- **Mode 2** (k = 4/3 refraction with diffraction) splits the area into zone 1, clear (324.0 km²); zone 2, diffraction (25.0 km²); and zone 3, deep shadow (380.0 km²).
- The 25 km² of zone 2 is ground the geometric mode reports as safe but diffraction still reaches.

To reproduce, run these with the OSGeo4W `python-qgis.bat`. You need internet access the first time, to download the DEM tiles from the public AWS open-data bucket.

```bat
python-qgis.bat scripts\real_dem_demo.py     :: about 3 min; writes real_dem_demo\ (DEM, visibility, attenuation, 3 routes, results.json, summary.md)
python-qgis.bat scripts\make_video.py        :: 3D render (needs: pip install vtk, and ffmpeg on PATH); writes dist\radar_terrain_masking_real_terrain.mp4 + docs\ stills
python-qgis.bat scripts\record_gui_demo.py   :: ~15 min; drives the real QGIS GUI offscreen (nothing appears on screen, your profile is untouched), then the TerraSense portal in headless Chrome or Edge; writes dist\radar_terrain_masking_qgis_demo.mp4 + docs\qgis_demo_*.jpg + docs\terrasense_portal_*.jpg (needs ffmpeg)
python scripts\brand_videos.py --adopt qgis_demo   :: adds the Atlas opening card, badge and closing card to the new render
```

The portal part runs under a Python with `terrasense/requirements.txt` installed. QGIS's Python usually lacks them, so set `TERRASENSE_PYTHON` to that Python, or `RTM_DEMO_NO_PORTAL=1` to record the QGIS part only.

The plugin itself needs neither VTK nor ffmpeg; they are only used to make the videos.

Two notes on the data:
- Copernicus GLO-30 is a surface model, so it serves as both DSM and DEM here.
- Copernicus DEM GLO-30 © DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH 2014–2018, provided under COPERNICUS by the European Union and ESA. The radar sites are invented for the demonstration.

## 9. Limitations

- **Single dominant knife edge.** Multi-ridge paths are not modelled with the Deygout or Epstein-Peterson methods, so the loss is under-estimated there. That errs on the safe side for the aircraft.
- **Exposure, not detection probability.** Antenna patterns, the radar equation and RCS, clutter statistics and multipath are not modelled. The outputs describe geometric and propagation exposure.
- **Projected CRS required.** The DSM must use a projected CRS with vertical units in metres. Geographic (degree) rasters are rejected with a clear message.
- **Staircase routes.** The route follows the 8-neighbour lattice at raster resolution and is not smoothed.
- **GRASS engine in LoC mode.** It can only place targets at a constant height above its input surface, so for LoC it approximates DSM + offset. Use the built-in engine (the default) for the exact flight floor.

## 10. Repository layout

```text
radar_terrain_masking/      the plugin (install this folder or the zip)
  core/                     QGIS-independent NumPy/SciPy engine (unit-tested)
  algorithms/               Processing algorithms, styling, GRASS bridge
tests/                      unit + QGIS integration tests
scripts/                    sample data, demo rendering, real-DEM proof, both videos, packaging, test runner
terrasense/                 TerraSense: local terrain-screening workspace + MCP server (own requirements)
sample_data/                synthetic demo theatre
docs/                       README images (synthetic demo, real-terrain stills, QGIS GUI stills)
dist/                       installable zip
```

Licence: all rights reserved. You need written permission from the authors to use, copy, modify or redistribute this work; see [LICENSE](LICENSE). The QGIS plugin (`radar_terrain_masking/`) and the few scripts that run inside QGIS stay under GPL-2.0-or-later, because QGIS's own licence requires it. Versions published up to commit `ff2a3fc` were released under GPL-2.0-or-later.

Contacts: Jayneshkumar Vishwakarma (<jayneshvivishwakarma@gmail.com>), Nisarg Vashi (<vashi.nisarg7@gmail.com>).
