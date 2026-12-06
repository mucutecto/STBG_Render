"""Tube mesh + UV construction with bmesh.

Frame (no twisting, because the centerline is planar):
    T = tangent of the curve
    B = plane normal n          (constant, binormal)
    N = n x T                   (points "up", away from the U's inside)
Ring vertex j at angle theta_j = 2*pi*j/sides:
    C + r * (cos(theta) * N + sin(theta) * n)
theta = 0 is +N, i.e. the TOP of the tube: the UV seam runs along the top.

UV layout (1 UV unit = 1 metre unless normalised):
    U = r * theta          (0 .. 2*pi*r around the circumference)
    V = arc length         (0 at S_01 .. L at S_02)
Caps get their own planar islands to the right of the tube island.
"""

import math

import bmesh
from mathutils import Vector

from . import compat
from .parabola_math import v_cross, v_normalize

UV_NAME = "UVMap"


def _ring_vectors(sample, plane_n):
    """Return (N, n) for one centerline sample."""
    t = sample.tangent
    n = plane_n
    big_n = v_normalize(v_cross(n, t))
    return Vector(big_n), Vector(n)


def build_tube_bmesh(samples, plane, radius, sides, caps=False,
                     normalize_uv=False, origin=None):
    """Create and return a new BMesh for the tube.

    ``samples``  list of parabola_math.CenterlineSample (world space)
    ``origin``   world point that becomes the object origin (default S_01);
                 vertex coordinates are written relative to it.
    """
    sides = max(3, int(sides))
    rings = len(samples)
    origin = Vector(origin if origin is not None else plane.p1)
    total_len = samples[-1].s if samples[-1].s > 0.0 else 1.0
    circumference = 2.0 * math.pi * radius

    angles = [2.0 * math.pi * j / sides for j in range(sides)]
    cos_sin = [(math.cos(a), math.sin(a)) for a in angles]

    bm = bmesh.new()
    uv_layer = bm.loops.layers.uv.new(UV_NAME)

    # ---- vertices ---------------------------------------------------------
    ring_verts = []
    for smp in samples:
        big_n, n = _ring_vectors(smp, plane.n)
        center = Vector(smp.point) - origin
        verts = []
        for c, s in cos_sin:
            verts.append(bm.verts.new(center + radius * (c * big_n + s * n)))
        ring_verts.append(verts)
    bm.verts.index_update()

    # ---- UV helpers -------------------------------------------------------
    def side_uv(i, j):
        u = radius * (2.0 * math.pi * j / sides)       # j may be == sides (seam)
        v = samples[i].s
        if normalize_uv:
            return (u / circumference if circumference > 0 else 0.0, v / total_len)
        return (u, v)

    # ---- side faces -------------------------------------------------------
    for i in range(rings - 1):
        r0 = ring_verts[i]
        r1 = ring_verts[i + 1]
        for j in range(sides):
            jn = (j + 1) % sides
            face = bm.faces.new((r0[j], r0[jn], r1[jn], r1[j]))
            face.smooth = True
            face.material_index = 0
            uvs = (side_uv(i, j), side_uv(i, j + 1),
                   side_uv(i + 1, j + 1), side_uv(i + 1, j))
            for loop, uv in zip(face.loops, uvs):
                loop[uv_layer].uv = uv

    bm.edges.ensure_lookup_table()

    # UV seam: longitudinal edges at j == 0 (top of the tube, +N)
    for i in range(rings - 1):
        edge = bm.edges.get((ring_verts[i][0], ring_verts[i + 1][0]))
        if edge is not None:
            edge.seam = True

    # ---- caps (optional) --------------------------------------------------
    if caps:
        gap = 0.25 * radius
        centers_uv = (
            (circumference + gap + radius, radius),            # start cap
            (circumference + 2.0 * gap + 3.0 * radius, radius),  # end cap
        )
        for cap_index, (ring, reverse) in enumerate(
                ((ring_verts[0], True), (ring_verts[-1], False))):
            order = list(reversed(range(sides))) if reverse else list(range(sides))
            face = bm.faces.new([ring[j] for j in order])
            face.smooth = False
            face.material_index = 0
            cu, cv = centers_uv[cap_index]
            for loop, j in zip(face.loops, order):
                c, s = cos_sin[j]
                # mirror the start cap so both islands are seen from outside
                du = radius * (-c if reverse else c)
                dv = radius * s
                u, v = cu + du, cv + dv
                if normalize_uv and circumference > 0:
                    # same uniform scale as the tube's U, so the islands keep
                    # their proportions and sit just right of the 0-1 tile
                    u /= circumference
                    v /= circumference
                loop[uv_layer].uv = (u, v)
            # rim edges: sharp (flat cap vs smooth side) + seam (own UV island)
            for j in range(sides):
                edge = bm.edges.get((ring[j], ring[(j + 1) % sides]))
                if edge is not None:
                    edge.smooth = False
                    edge.seam = True

    bm.normal_update()
    return bm


def write_bmesh_to_mesh(bm, mesh):
    """Replace ``mesh`` geometry with ``bm`` (keeps materials) and free bm."""
    try:
        if hasattr(mesh, "clear_geometry"):
            mesh.clear_geometry()
        bm.to_mesh(mesh)
    finally:
        bm.free()
    if UV_NAME in mesh.uv_layers:
        uv = mesh.uv_layers[UV_NAME]
        mesh.uv_layers.active = uv
        if hasattr(uv, "active_render"):
            uv.active_render = True
    compat.apply_smooth_shading(mesh)
    mesh.update()


def build_plane_helper_bmesh(plane, parabola, margin=None, nx=10, nz=6):
    """Grid lying in the projecting plane, covering the curve (for display)."""
    d = plane.d
    x_low, z_low = parabola.lowest_point
    z_min = min(z_low, plane.z1, plane.z2)
    z_max = max(plane.z1, plane.z2)
    if margin is None:
        margin = max(0.1, 0.15 * max(d, z_max - z_min))
    x0, x1 = -margin, d + margin
    z0, z1 = z_min - margin, z_max + margin
    origin = Vector(plane.p1)

    bm = bmesh.new()
    grid = []
    for iz in range(nz + 1):
        row = []
        z = z0 + (z1 - z0) * iz / nz
        for ix in range(nx + 1):
            x = x0 + (x1 - x0) * ix / nx
            row.append(bm.verts.new(Vector(plane.to_world(x, z)) - origin))
        grid.append(row)
    for iz in range(nz):
        for ix in range(nx):
            bm.faces.new((grid[iz][ix], grid[iz][ix + 1],
                          grid[iz + 1][ix + 1], grid[iz + 1][ix]))
    return bm
