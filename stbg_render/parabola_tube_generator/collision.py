"""Collision avoidance against the convex hulls of nearby objects.

Rules
-----
* Only objects whose world bounding box is within ``search_radius`` (default
  1 m) of the curve are considered.
* Each object is approximated by the CONVEX HULL of its evaluated mesh
  (modifiers applied). Hulls are computed once in local space and cached;
  moving an obstacle only re-transforms its planes (cheap during live update).
* A centerline point collides with a hull when its distance to the hull is
  smaller than tube radius + clearance. The distance used is
  max_k(n_k . p - o_k) over the hull face planes: exact for points inside or
  facing a face, slightly conservative near hull edges/corners.
* The empties normally sit INSIDE the geometry the tube connects. If S_01 (or
  S_02) is inside/near a hull, the run of curve that starts at that endpoint
  while still touching that same hull is allowed. Only contacts OUTSIDE those
  end runs count as collisions.
"""

import math

import bmesh
import numpy as np

COLLIDER_TYPES = {'MESH', 'CURVE', 'SURFACE', 'META', 'FONT'}
FLAT_EPS = 1e-4          # thickness given to flat objects (planes) - 0.1 mm

# name -> (key, LocalHull)
_HULL_CACHE = {}


def invalidate(name=None):
    """Drop cached hulls (all, or only one object's)."""
    if name is None:
        _HULL_CACHE.clear()
    else:
        _HULL_CACHE.pop(name, None)


# --------------------------------------------------------------------------
# Hull construction (local space)
# --------------------------------------------------------------------------
class LocalHull:
    __slots__ = ("normals", "points", "is_box")

    def __init__(self, normals, points, is_box=False):
        self.normals = normals      # (F, 3) outward unit normals, local space
        self.points = points        # (F, 3) a point on each face plane
        self.is_box = is_box


def _box_hull(co):
    lo = co.min(axis=0) - FLAT_EPS
    hi = co.max(axis=0) + FLAT_EPS
    normals = np.array([[1, 0, 0], [-1, 0, 0], [0, 1, 0],
                        [0, -1, 0], [0, 0, 1], [0, 0, -1]], dtype=np.float64)
    points = np.array([hi, lo, hi, lo, hi, lo], dtype=np.float64)
    return LocalHull(normals, points, is_box=True)


def _convex_hull(co):
    """Convex hull planes of points ``co`` (N, 3); box fallback if degenerate."""
    if len(co) < 4:
        return _box_hull(co)
    extent = co.max(axis=0) - co.min(axis=0)
    if extent.min() < 1e-6:            # flat object (e.g. a floor plane)
        return _box_hull(co)
    bm = bmesh.new()
    try:
        for p in co:
            bm.verts.new(p)
        res = bmesh.ops.convex_hull(bm, input=bm.verts[:], use_existing_faces=False)
        faces = [g for g in res.get("geom", []) if isinstance(g, bmesh.types.BMFace)]
        centroid = co.mean(axis=0)
        normals, points = [], []
        for f in faces:
            f.normal_update()
            n = np.array(f.normal, dtype=np.float64)
            length = np.linalg.norm(n)
            if length < 1e-12:
                continue
            n /= length
            p = np.array(f.verts[0].co, dtype=np.float64)
            if np.dot(n, centroid - p) > 0.0:   # make sure it points outward
                n = -n
            normals.append(n)
            points.append(p)
    finally:
        bm.free()
    if len(normals) < 4:
        return _box_hull(co)
    return LocalHull(np.array(normals), np.array(points))


def _local_vertices(obj, depsgraph):
    """Evaluated mesh vertex coordinates (local space) as (N, 3) float64."""
    eval_obj = obj.evaluated_get(depsgraph) if depsgraph is not None else obj
    try:
        mesh = eval_obj.to_mesh()
    except RuntimeError:
        return None
    if mesh is None:
        return None
    try:
        count = len(mesh.vertices)
        if count == 0:
            return None
        co = np.empty(count * 3, dtype=np.float32)
        mesh.vertices.foreach_get("co", co)
    finally:
        eval_obj.to_mesh_clear()
    return co.reshape(-1, 3).astype(np.float64)


def _get_local_hull(obj, depsgraph):
    data_name = getattr(obj.data, "name", "") if obj.data is not None else ""
    mods = tuple((m.name, m.type, getattr(m, "show_viewport", True))
                 for m in getattr(obj, "modifiers", []))
    key = (data_name, mods)
    cached = _HULL_CACHE.get(obj.name)
    if cached is not None and cached[0] == key:
        return cached[1]
    co = _local_vertices(obj, depsgraph)
    if co is None:
        return None
    hull = _convex_hull(co)
    _HULL_CACHE[obj.name] = (key, hull)
    return hull


# --------------------------------------------------------------------------
# World-space hull + candidate selection
# --------------------------------------------------------------------------
class WorldHull:
    def __init__(self, name, normals, offsets, is_box):
        self.name = name
        self.normals = normals
        self.offsets = offsets
        self.is_box = is_box

    def signed_distance(self, points):
        """(N,) approx. signed distance; < 0 inside the hull."""
        return (points @ self.normals.T - self.offsets).max(axis=1)


def _to_world(local, matrix):
    m = np.array(matrix, dtype=np.float64)
    lin, t = m[:3, :3], m[:3, 3]
    try:
        inv = np.linalg.inv(lin)
    except np.linalg.LinAlgError:
        return None
    pts = local.points @ lin.T + t
    nrm = local.normals @ inv            # (L^-T n) written as row vectors
    lens = np.linalg.norm(nrm, axis=1)
    keep = lens > 1e-12
    nrm = nrm[keep] / lens[keep, None]
    pts = pts[keep]
    return nrm, np.einsum("ij,ij->i", nrm, pts)


def _world_aabb(obj):
    m = np.array(obj.matrix_world, dtype=np.float64)
    corners = np.array([tuple(c) for c in obj.bound_box], dtype=np.float64)
    world = corners @ m[:3, :3].T + m[:3, 3]
    return world.min(axis=0), world.max(axis=0)


def _visible(obj, scene):
    try:
        return obj.visible_get(view_layer=scene.view_layers[0])
    except (TypeError, IndexError, RuntimeError):
        try:
            return obj.visible_get()
        except RuntimeError:
            return not obj.hide_get() if hasattr(obj, "hide_get") else True


class ObstacleSet:
    """All potential obstacles of a scene, with lazily built world hulls."""

    def __init__(self, scene, depsgraph, exclude_names):
        self.depsgraph = depsgraph
        self.entries = []     # (obj, aabb_min, aabb_max)
        self._world = {}
        for obj in scene.objects:
            if obj.type not in COLLIDER_TYPES or obj.name in exclude_names:
                continue
            if not _visible(obj, scene):
                continue
            try:
                lo, hi = _world_aabb(obj)
            except (TypeError, ValueError):
                continue
            self.entries.append((obj, lo, hi))

    def hull(self, obj):
        wh = self._world.get(obj.name)
        if wh is None and obj.name not in self._world:
            local = _get_local_hull(obj, self.depsgraph)
            res = _to_world(local, obj.matrix_world) if local is not None else None
            wh = WorldHull(obj.name, res[0], res[1], local.is_box) if res else None
            self._world[obj.name] = wh
        return wh

    def near(self, points, radius):
        """Objects whose world AABB is within ``radius`` of any point."""
        out = []
        for obj, lo, hi in self.entries:
            delta = np.maximum(np.maximum(lo - points, 0.0), points - hi)
            if (np.einsum("ij,ij->i", delta, delta) <= radius * radius).any():
                out.append(obj)
        return out


def find_collision(points, obstacles, search_radius, threshold):
    """First collision of the polyline ``points`` (N, 3) or None.

    Returns (object_name, sample_index, min_signed_distance).
    """
    n = len(points)
    worst = None
    for obj in obstacles.near(points, search_radius):
        hull = obstacles.hull(obj)
        if hull is None or len(hull.offsets) == 0:
            continue
        sd = hull.signed_distance(points)
        hit = sd < threshold
        if not hit.any():
            continue
        start, end = 0, n
        if hit[0]:                       # S_01 lives in this object: allowed run
            while start < n and hit[start]:
                start += 1
        if hit[n - 1]:                   # S_02 lives in this object: allowed run
            while end > start and hit[end - 1]:
                end -= 1
        idx = np.nonzero(hit[start:end])[0]
        if idx.size:
            first = start + int(idx[0])
            depth = float(sd[start:end][idx].min())
            if worst is None or first < worst[1]:
                worst = (obj.name, first, depth)
    return worst


def collision_sample_count(length, radius, segments):
    """Dense sampling so thin obstacles are not skipped between samples."""
    spacing = max(0.002, min(0.01, radius * 0.5))
    return int(min(4000, max(segments, math.ceil(length / spacing))))
