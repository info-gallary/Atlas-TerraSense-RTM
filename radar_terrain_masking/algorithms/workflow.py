"""Workflow steps shared by the module algorithms and the full pipeline."""

import math

import numpy as np
from qgis.core import (
    QgsFeature,
    QgsFeatureSink,
    QgsGeometry,
    QgsLineString,
    QgsPoint,
    QgsProcessingException,
    QgsWkbTypes,
)

from ..core.coverage import compute_coverage
from . import common as C
from . import grass_bridge, styling


def run_coverage(alg, parameters, context, feedback, dsm, dem, z_target, grid, wkt, crs, progress):
    emitters = C.read_emitters(alg, parameters, context, feedback, crs)
    cparams = C.read_coverage_params(alg, parameters, context)
    override = None
    if alg.parameterAsEnum(parameters, C.ENGINE, context) == 1:
        feedback.setProgressText(C.tr("Running GRASS r.viewshed..."))
        override = grass_bridge.viewsheds(dsm, z_target, dem, grid, wkt, crs, emitters,
                                          cparams.k_factor, context, feedback)
    feedback.setProgressText(C.tr("Tracing {} radar emitter(s)...").format(len(emitters)))
    products, reports = compute_coverage(dsm, z_target, grid, emitters, cparams, base=dem,
                                         visibility_override=override, progress=progress,
                                         is_canceled=feedback.isCanceled)
    log_reports(feedback, reports)
    if not any(r.used for r in reports):
        raise QgsProcessingException(C.tr("No usable radar emitter inside the DSM extent."))
    return products, reports, cparams


def log_reports(feedback, reports):
    for r in reports:
        if r.used:
            feedback.pushInfo(
                "  {}: antenna {:.1f} m AMSL, coverage {:.2f} km2, line-of-sight {:.2f} km2, "
                "shadow {:.2f} km2".format(r.name, r.z_antenna, r.covered_km2, r.visible_km2,
                                           r.stats.get("shadow_km2", 0.0)))
        else:
            feedback.pushWarning("  {}: {}".format(r.name, r.message))


def _clean(v):
    if v is None:
        return None
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def write_route(alg, parameters, context, feedback, legs, node_ids, crs, results):
    # explicitly skipped by the user (a missing key means "use the default")
    if C.OUT_ROUTE in parameters and parameters[C.OUT_ROUTE] is None:
        feedback.pushInfo(C.tr("Trajectory output skipped."))
        return None
    fields, names = C.route_fields()
    sink, dest = alg.parameterAsSink(parameters, C.OUT_ROUTE, context, fields,
                                     QgsWkbTypes.LineStringZ, crs)
    if sink is None:
        raise QgsProcessingException(alg.invalidSinkError(parameters, C.OUT_ROUTE))
    for leg in legs:
        st = dict(leg["stats"])
        i = st["leg"]
        st["from_node"] = int(node_ids[i - 1])
        st["to_node"] = int(node_ids[i])
        xyz = leg["xyz"]
        if len(xyz) == 1:
            xyz = np.vstack([xyz, xyz])
        feat = QgsFeature(fields)
        feat.setGeometry(QgsGeometry(QgsLineString([QgsPoint(float(x), float(y), float(z))
                                                    for x, y, z in xyz])))
        feat.setAttributes([_clean(st.get(n)) for n in names])
        sink.addFeature(feat, QgsFeatureSink.FastInsert)
        feedback.pushInfo(
            "  Leg {}: {:.0f} m (3D {:.0f} m), {:.0f} s, LoS {:.1f}% ({:.0f} s), "
            "min attenuation {} dB, INS drift {:.0f} m (longest TRN gap {:.0f} m)".format(
                i, st.get("length_2d_m", 0), st.get("length_3d_m", 0), st.get("time_s", 0),
                st.get("los_pct", float("nan")), st.get("los_time_s", float("nan")),
                "{:.1f}".format(st["min_atten_db"]) if _clean(st.get("min_atten_db")) is not None else "n/a",
                st.get("ins_drift_m", 0), st.get("trn_gap_drift_m", float("nan"))))
    results[C.OUT_ROUTE] = dest
    styling.attach(context, dest, C.tr("EMCON trajectory (3D)"), styling.route)
    return dest


FORMULA_HELP = """
<p><b>Specification modules</b></p>
<ul>
<li><b>A</b> Z_target = DSM + 3 m (LAC) or DEM + H_buffer, 5-7 m (LoC)</li>
<li><b>B</b> k = 4/3 effective Earth, drop = d&sup2;/(2&middot;k&middot;R<sub>earth</sub>); radial-sweep ray tracing to every perimeter cell</li>
<li><b>C</b> Slope exposure = |Aspect - Radar_Azimuth| wrapped to 0-180&deg; (180&deg; = facing the beam)</li>
<li><b>D</b> &nu; = h&middot;&radic;(2/&lambda;&middot;(1/d<sub>1</sub>+1/d<sub>2</sub>)), loss J(&nu;) (ITU-R P.526) - continuous attenuation raster</li>
<li><b>E</b> V<sub>radial</sub> = V&middot;|cos(&psi; - Radar_Azimuth)| vs MDV - directional edge multiplier</li>
<li><b>F</b> &sigma;<sub>terrain</sub> = 5&times;5 std-dev of DSM; P_TRN where &sigma; &lt; T_min</li>
<li><b>G</b> P = P<sub>0</sub>&middot;&radic;(&rho;<sub>0</sub>/&rho;) (ISA); C_slope = 1 + &alpha;&middot;max(0,tan&theta;) + &beta;&middot;max(0,-tan&theta;)</li>
</ul>
<p><b>C_total</b> = C_base + W_los&middot;V + W_diff&middot;L + W_asp&middot;S + W_wind&middot;Wind + P_TRN</p>
"""
