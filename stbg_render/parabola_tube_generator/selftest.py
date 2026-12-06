"""Self-test: builds tubes in a dedicated scene "Parabola_SelfTest" and prints,
for each case, measured arc length vs requested, endpoint error and maximum
distance of the centerline from the projecting plane.

Run it from the panel (Diagnostics > Run Self-Test), from the Python console
with ``bpy.ops.parabola_tube.self_test()``, or headless:

    blender -b --python-expr "import bpy; bpy.ops.parabola_tube.self_test()"
"""

import math
import types

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector

from . import collision, compat, core
from . import parabola_math as pm

SCENE_NAME = "Parabola_SelfTest"
JOINT_MAX = 1.5      # hose: max curvature jump fitting -> next node (1 = smooth)
PREFIX = "PTG_Test_"


def _settings(**overrides):
    base = dict(
        curve_model='HOSE', stiffness=0.2,
        length_mode='ARC_LENGTH', length=1.5, stub_length=0.05, bend_radius=0.05,
        roundness=0.0,
        diameter=0.05, segments=64,
        sides=16, caps=True, normalize_uv=False, use_default_material=True,
        use_checker=True, checker_scale=20.0, show_plane=False,
        avoid_collisions=False, collision_radius=1.0, collision_clearance=0.0,
        max_extension=15.0, live_update=False,
    )
    base.update(overrides)
    return types.SimpleNamespace(**base)


# --------------------------------------------------------------------------
# Scene helpers
# --------------------------------------------------------------------------
def _fresh_scene():
    old = bpy.data.scenes.get(SCENE_NAME)
    if old is not None:
        for obj in list(old.objects):
            if obj.name.startswith(PREFIX):
                core.remove_object(obj)
        if getattr(bpy.context, "scene", None) != old and len(bpy.data.scenes) > 1:
            bpy.data.scenes.remove(old)
    scene = bpy.data.scenes.get(SCENE_NAME) or bpy.data.scenes.new(SCENE_NAME)
    collision.invalidate()
    return scene


def _empty(scene, name, location, parent=None):
    obj = bpy.data.objects.new(PREFIX + name, None)
    obj.empty_display_type = 'PLAIN_AXES'
    obj.empty_display_size = 0.05
    scene.collection.objects.link(obj)
    if parent is not None:
        obj.parent = parent
        obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.location = location
    return obj


def _box(scene, name, center, size):
    mesh = bpy.data.meshes.new(PREFIX + name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    for v in bm.verts:
        v.co = Vector((v.co.x * size[0], v.co.y * size[1], v.co.z * size[2]))
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(PREFIX + name, mesh)
    obj.location = center
    obj.display_type = 'WIRE'
    scene.collection.objects.link(obj)
    return obj


# --------------------------------------------------------------------------
# Measurements
# --------------------------------------------------------------------------
def _measure(result, settings, requested, p1, p2):
    info = result.info
    plane, path = info["plane"], info["path"]
    obj = bpy.data.objects[info["object"]]
    mesh = obj.data
    sides = settings.sides
    rings = info["ring_count"]

    co = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(np.float64)[: rings * sides]
    centers = co.reshape(rings, sides, 3).mean(axis=1)        # local, origin = S_01

    n = np.array(plane.n)
    offset = np.array(p2) - np.array(p1)
    analytic_len = path.length_numeric(panels=800)             # independent of solver
    poly_len = float(np.linalg.norm(np.diff(centers, axis=0), axis=1).sum())
    origin_err = (Vector(obj.matrix_world.translation) - Vector(p1)).length
    v_max = max(loop.uv[1] for loop in mesh.uv_layers["UVMap"].data)

    # Vertical stubs: ring centres within h of each empty must stay on its
    # vertical line (no horizontal offset) and below it.
    s_vals = np.array([smp.s for smp in info["samples"]])
    h = path.h
    stub_dev = 0.0
    if h > 0.0:
        start = centers[s_vals <= h + 1e-9]
        end = centers[s_vals >= path.total_length - h - 1e-9] - offset
        for part in (start, end):
            stub_dev = max(stub_dev, float(np.abs(part[:, :2]).max()),
                           float(max(part[:, 2].max(), 0.0)))

    return {
        "requested": requested,
        "arc_len": analytic_len,
        "len_err": abs(analytic_len - requested),
        "poly_len": poly_len,
        "end_err": max(float(np.linalg.norm(centers[0])),
                       float(np.linalg.norm(centers[-1] - offset)), origin_err),
        "plane_mesh": float(np.abs(centers @ n).max()),
        "plane_math": info["metrics"]["max_plane_distance"],
        "seg_dev": info["metrics"]["max_segment_deviation"],
        "uv_v_err": abs(v_max - path.total_length),
        "stub_dev": stub_dev,
        "kink": info["metrics"]["junction_angle"],
        "curve_segments": info["curve_segments"],
        "is_hose": info["is_hose"],
        # hose: curvature jump out of the fittings (~1 = smooth, no elbow)
        "clamp_ratio": path.clamp_kink_ratio() if info["is_hose"] else 0.0,
        "min_bend": info["min_bend_radius"],
        "radius": 0.5 * settings.diameter,
    }


def _check(m, settings):
    return (m["len_err"] < pm.LENGTH_TOL and m["end_err"] < pm.ENDPOINT_TOL
            and m["plane_mesh"] < pm.PLANE_TOL and m["plane_math"] < pm.PLANE_TOL
            and m["uv_v_err"] < 1e-5 and m["stub_dev"] < 1e-6
            and m["kink"] < 1e-6 and m["curve_segments"] == settings.segments
            and (not m["is_hose"] or (m["clamp_ratio"] <= JOINT_MAX
                                      and m["min_bend"] > m["radius"])))


# --------------------------------------------------------------------------
# Test run
# --------------------------------------------------------------------------
def run():
    """Run all tests. Returns (passed, lines); also prints the report."""
    lines = []
    passed_all = True

    def out(text=""):
        lines.append(text)
        print(text)

    scene = _fresh_scene()
    out("=" * 96)
    out("Parabola Tube Generator self-test  -  Blender %s" % compat.VERSION_STRING)
    w = compat.version_warning()
    if w:
        out("WARNING: " + w)
    out("=" * 96)

    # ---- empties at different heights / orientations ---------------------
    cases = {}
    cases["A level +X"] = (_empty(scene, "A_S01", (0.0, 0.0, 1.0)),
                           _empty(scene, "A_S02", (0.8, 0.0, 1.0)))
    cases["B rising diag"] = (_empty(scene, "B_S01", (0.0, 2.0, 0.5)),
                              _empty(scene, "B_S02", (0.45, 2.45, 0.9)))
    cases["C falling -X-Y"] = (_empty(scene, "C_S01", (2.0, 5.0, 1.5)),
                               _empty(scene, "C_S02", (1.6, 4.5, 1.2)))
    parent = bpy.data.objects.new(PREFIX + "D_Parent", None)
    scene.collection.objects.link(parent)
    parent.matrix_world = (Matrix.Translation((5.0, 0.0, 0.5))
                           @ Euler((0.3, 0.0, math.radians(35.0))).to_matrix().to_4x4())
    cases["D parented"] = (_empty(scene, "D_S01", (0.1, 0.2, 0.3), parent),
                           _empty(scene, "D_S02", (0.6, -0.1, 0.1), parent))
    compat.update_view_layer(scene)

    # parented empties: matrix_world must include the parent transform
    expected = parent.matrix_world @ Vector((0.1, 0.2, 0.3))
    par_err = (cases["D parented"][0].matrix_world.translation - expected).length
    ok = par_err < 1e-6
    passed_all &= ok
    out("Parented empty world position error: %.3e m  %s" % (par_err, "OK" if ok else "FAIL"))
    out()

    out("Tubes with 5 cm straight end fittings (L = total length). HOSE = physical "
        "shower-hose model (default), PARAB = parabola + 5 cm bends:")
    header = ("%-22s %6s %12s %11s %11s %12s %12s %11s %9s %9s  %s"
              % ("case", "L req", "L measured", "L err mm", "end err mm",
                 "plane mm", "plane(mesh)", "stub dev mm", "joint", "min R m", "result"))
    out(header)
    out("-" * len(header))
    runs = [(c, L, 0.05, 'HOSE') for c in cases for L in (1.0, 1.5, 2.0)]
    runs += [(c, L, 0.05, 'PARABOLA') for c in cases for L in (1.0, 1.5, 2.0)]
    runs += [("A level +X", L, 0.0, 'PARABOLA') for L in (1.0, 1.5, 2.0)]   # no stubs
    for case_name, length, stub, model in runs:
        s1, s2 = cases[case_name]
        settings = _settings(length=length, stub_length=stub, curve_model=model)
        tube = "%s%s_%gm_%s%s" % (PREFIX, case_name.split()[0], length, model.lower(),
                                  "" if stub else "_nostub")
        res = core.generate(scene, settings, s1, s2, tube_name=tube,
                            plane_name=PREFIX + "Plane")
        if not res.ok:
            passed_all = False
            out("%-16s %6.2f  FAILED: %s" % (case_name, length,
                                             "; ".join(t for _, t in res.messages)))
            continue
        p1, p2 = core.world_location(s1), core.world_location(s2)
        m = _measure(res, settings, length, p1, p2)
        ok = _check(m, settings)
        passed_all &= ok
        label = ("HOSE " if model == 'HOSE' else "PARAB ") + (
            case_name if stub else "A no stubs")
        joint = (("%.2f x" % m["clamp_ratio"]) if m["is_hose"]
                 else ("%.0e deg" % math.degrees(m["kink"])))
        out("%-22s %6.2f %12.7f %11.2e %11.2e %12.2e %12.2e %11.2e %9s %9.4f  %s"
            % (label, length, m["arc_len"], m["len_err"] * 1e3,
               m["end_err"] * 1e3, m["plane_math"] * 1e3, m["plane_mesh"] * 1e3,
               m["stub_dev"] * 1e3, joint, m["min_bend"],
               "PASS" if ok else "FAIL"))

    out()
    out("Tolerances: length < 0.1 mm, endpoints < 0.01 mm, plane < 0.001 mm, stubs "
        "vertical < 0.001 mm, curve always %d segments." % _settings().segments)
    out("joint: HOSE = curvature jump fitting -> next segment (must be <= %.1f, ~1 = "
        "no elbow); PARAB = tangent jump (must be 0)." % JOINT_MAX)
    out("HOSE also requires the tightest bend radius (min R) > tube radius.")
    out()

    # ---- shower-hose scenarios from the user's screenshots -----------------
    out("Shower-hose scenarios (stiffness 0.2 m, tube 5 cm):")
    shots = (("wide, 0.75 m apart", (0.0, -4.0, 1.0), (0.75, -4.0, 1.0), 1.5),
             ("narrow, 0.17 m apart", (2.0, -4.0, 1.0), (2.17, -4.0, 1.0), 1.6))
    for k, (name, a, b, length) in enumerate(shots):
        e1 = _empty(scene, "SHOT%d_S01" % k, a)
        e2 = _empty(scene, "SHOT%d_S02" % k, b)
        compat.update_view_layer(scene)
        settings = _settings(length=length)
        res = core.generate(scene, settings, e1, e2,
                            tube_name="%sshot%d" % (PREFIX, k),
                            plane_name=PREFIX + "Plane")
        if not res.ok:
            passed_all = False
            out("  %-22s FAILED: %s" % (name, res.messages[-1][1]))
            continue
        path = res.info["path"]
        r = 0.5 * settings.diameter
        gap = path.min_self_distance(4.0 * r)
        ok = (res.info["min_bend_radius"] > r and gap > 2.0 * r
              and path.clamp_kink_ratio() <= JOINT_MAX
              and not any(lvl == 'WARNING' for lvl, _ in res.messages))
        passed_all &= ok
        out("  %-22s L %.3f  bottom R %.3f m  tightest R %.3f m  legs gap %.3f m  "
            "joint %.2f x  %s" % (name, path.total_length,
                                  1.0 / res.info["vertex_curvature"],
                                  res.info["min_bend_radius"], gap,
                                  path.clamp_kink_ratio(), "PASS" if ok else "FAIL"))
    out()

    # ---- bottom roundness -------------------------------------------------
    out("PARABOLA model, bottom roundness (case B, 1.5 m, stubs on): length must stay exact, "
        "joints smooth, bottom radius must grow with roundness:")
    s1, s2 = cases["B rising diag"]
    radii = []
    for rnd in (-1.0, -0.5, 0.0, 0.5, 0.9):
        settings = _settings(length=1.5, roundness=rnd, curve_model='PARABOLA')
        res = core.generate(scene, settings, s1, s2,
                            tube_name="%sB_round%+.1f" % (PREFIX, rnd),
                            plane_name=PREFIX + "Plane")
        if not res.ok:
            passed_all = False
            out("  roundness %+.1f FAILED: %s" % (rnd, res.messages[-1][1]))
            continue
        m = _measure(res, settings, 1.5,
                     core.world_location(s1), core.world_location(s2))
        kv = res.info["vertex_curvature"]
        radius = 1.0 / kv if kv > 1e-12 else float("inf")
        radii.append(radius)
        ok = _check(m, settings)
        passed_all &= ok
        out("  roundness %+.1f  L %.7f (err %.1e mm)  kink %.1e deg  bottom radius %8.4f m  %s"
            % (rnd, m["arc_len"], m["len_err"] * 1e3, math.degrees(m["kink"]),
               radius, "PASS" if ok else "FAIL"))
    ok = len(radii) == 5 and all(r0 < r1 for r0, r1 in zip(radii, radii[1:]))
    passed_all &= ok
    out("  bottom radius increases with roundness (smoother bottom): %s"
        % ("PASS" if ok else "FAIL"))
    out()

    # ---- sag mode ---------------------------------------------------------
    for case_name, sag in (("A level +X", 0.3), ("B rising diag", 0.2)):
        s1, s2 = cases[case_name]
        settings = _settings(length_mode='SAG_DEPTH', length=sag)
        res = core.generate(scene, settings, s1, s2,
                            tube_name="%s%s_sag" % (PREFIX, case_name.split()[0]),
                            plane_name=PREFIX + "Plane")
        if res.ok:
            err = abs(res.info["sag_below_lower"] - sag)
            ok = err < 1e-6
        else:
            err, ok = float("nan"), False
        passed_all &= ok
        out("Sag mode %-14s sag %.2f m -> measured %.6f m (err %.2e mm)  %s"
            % (case_name, sag, res.info.get("sag_below_lower", float("nan")),
               err * 1e3, "PASS" if ok else "FAIL"))

    # ---- expected errors ----------------------------------------------------
    out()
    s1, s2 = cases["A level +X"]
    res = core.generate(scene, _settings(length=0.8), s1, s2,
                        tube_name=PREFIX + "too_short", plane_name=PREFIX + "Plane")
    ok = not res.ok and bpy.data.objects.get(PREFIX + "too_short") is None
    passed_all &= ok
    out("Length = chord (0.80 m) is rejected, no geometry:  %s" % ("PASS" if ok else "FAIL"))

    v1 = _empty(scene, "V_S01", (3.0, -3.0, 0.0))
    v2 = _empty(scene, "V_S02", (3.0, -3.0, 1.0))
    res = core.generate(scene, _settings(length=2.0), v1, v2,
                        tube_name=PREFIX + "vertical", plane_name=PREFIX + "Plane")
    ok = not res.ok and bpy.data.objects.get(PREFIX + "vertical") is None
    passed_all &= ok
    out("Vertically aligned empties are rejected:           %s" % ("PASS" if ok else "FAIL"))

    # ---- collision avoidance ------------------------------------------------
    out()
    passed_all &= _collision_tests(scene, out)

    out("=" * 96)
    out("SELF-TEST %s" % ("PASSED" if passed_all else "FAILED"))
    out("=" * 96)
    return passed_all, lines


def _collision_tests(scene, out):
    """Empties inside 'flange' boxes (allowed) + obstacles (avoid / give up)."""
    passed = True
    # Place the obstacles relative to the lowest point of the 1.0 m curve.
    ref = _settings(length=1.0)
    plane = pm.ProjectingPlane((0.0, 0.0, 0.0), (0.8, 0.0, 0.0))
    ref_path, _ = core._solve(plane, ref, 1.0)
    x_low, z_low = ref_path.lowest_point
    r = 0.5 * ref.diameter
    hang_bottom = z_low + r - 0.005           # tube surface pokes 5 mm into it
    below_top = z_low - r + 0.01              # curve already 10 mm into it
    scenarios = (
        # name, obstacle center/size (relative to S_01), expectation
        ("flanges only", None, "clear"),
        ("hanging box", ((x_low, 0.0, hang_bottom + 0.1), (0.1, 0.2, 0.2)), "adjust"),
        ("box below", ((x_low, 0.0, below_top - 0.1), (0.2, 0.2, 0.2)), "error"),
    )
    for k, (name, obstacle, expect) in enumerate(scenarios):
        base = Vector((10.0, 6.0 * k, 1.0))
        tag = "COL%d" % k
        s1 = _empty(scene, tag + "_S01", base)
        s2 = _empty(scene, tag + "_S02", base + Vector((0.8, 0.0, 0.0)))
        # the empties sit inside the parts the tube connects
        _box(scene, tag + "_Flange1", base + Vector((-0.05, 0, 0)), (0.2, 0.2, 0.2))
        _box(scene, tag + "_Flange2", base + Vector((0.85, 0, 0)), (0.2, 0.2, 0.2))
        if obstacle is not None:
            _box(scene, tag + "_Obstacle", base + Vector(obstacle[0]), obstacle[1])
        compat.update_view_layer(scene)
        settings = _settings(length=1.0, avoid_collisions=True)
        tube = PREFIX + tag + "_tube"
        res = core.generate(scene, settings, s1, s2, tube_name=tube,
                            plane_name=PREFIX + "Plane")
        if expect == "clear":
            ok = res.ok and abs(res.info["arc_length"] - 1.0) < pm.LENGTH_TOL
            detail = "length kept %.4f m" % res.info.get("arc_length", float("nan"))
        elif expect == "adjust":
            used = res.info.get("arc_length", float("nan"))
            ok = res.ok and 1.0 < used <= 1.15 + 1e-9 and res.info.get("adjusted")
            detail = "length adjusted 1.0000 -> %.4f m" % used
        else:
            ok = (not res.ok) and bpy.data.objects.get(tube) is None
            detail = "rejected: " + (res.messages[-1][1] if res.messages else "")
        passed &= bool(ok)
        out("Collision %-13s %-6s %s  %s" % (name, expect, "PASS" if ok else "FAIL", detail))
    return passed
