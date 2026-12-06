"""Plane, parabola and solver math for the Parabola Tube Generator.

This module is deliberately pure Python (no ``bpy`` / ``mathutils`` imports)
so it can be unit-tested outside Blender and always runs in double precision.

Conventions
-----------
* World units are metres (Blender units with unit scale 1.0).
* The curve lives in the *horizontal projecting plane* through S_01 and S_02:
  the vertical plane that contains both points.

    origin  = S_01
    u       = normalize((S_02 - S_01) projected on XY)   (horizontal direction)
    w       = world Z = (0, 0, 1)                      (vertical direction)
    n       = u x w                                    (plane normal, horizontal)

* Inside the plane we use 2D coordinates (x, z): x along ``u`` measured from the
  XY projection of S_01, z is the absolute world height.

    z(x) = a*x^2 + b*x + c,   a > 0 (opens upward, U shape)
    passes through (0, z1) and (d, z2)

  which gives  c = z1,  b = m - a*d  with  m = (z2 - z1) / d.
"""

import math

# --------------------------------------------------------------------------
# Tolerances (metres)
# --------------------------------------------------------------------------
PLANE_TOL = 1e-6          # 0.001 mm  - max centerline distance from the plane
ENDPOINT_TOL = 1e-5       # 0.01 mm   - max endpoint error
LENGTH_TOL = 1e-4         # 0.1 mm    - max arc-length error
SOLVER_TOL = 1e-10        # internal solver target (far below LENGTH_TOL)
MIN_HORIZONTAL = 1e-6     # below this the empties are considered vertically aligned
MIN_EXCESS_LENGTH = 1e-7  # requested length must exceed the chord by at least this


class ParabolaError(ValueError):
    """Raised for any input that cannot produce a valid parabola."""


# --------------------------------------------------------------------------
# Tiny vector helpers on 3-tuples (keeps this module dependency free)
# --------------------------------------------------------------------------
def v_sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def v_add(a, b):
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def v_scale(a, s):
    return (a[0] * s, a[1] * s, a[2] * s)


def v_dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def v_cross(a, b):
    return (a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def v_len(a):
    return math.sqrt(v_dot(a, a))


def v_normalize(a):
    length = v_len(a)
    if length == 0.0:
        raise ParabolaError("Cannot normalize a zero-length vector.")
    return v_scale(a, 1.0 / length)


# --------------------------------------------------------------------------
# Numerical integration (independent check of the closed-form arc length)
# --------------------------------------------------------------------------
_GL5_NODES = (
    (0.0, 0.5688888888888889),
    (-0.5384693101056831, 0.4786286704993665),
    (0.5384693101056831, 0.4786286704993665),
    (-0.9061798459386640, 0.2369268850561891),
    (0.9061798459386640, 0.2369268850561891),
)


def integrate_gauss_legendre(func, x0, x1, panels=64):
    """Composite 5-point Gauss-Legendre quadrature of ``func`` on [x0, x1]."""
    if x1 == x0:
        return 0.0
    h = (x1 - x0) / panels
    total = 0.0
    for i in range(panels):
        mid = x0 + (i + 0.5) * h
        half = 0.5 * h
        for node, weight in _GL5_NODES:
            total += weight * func(mid + half * node)
    return total * 0.5 * h


# --------------------------------------------------------------------------
# Projecting plane
# --------------------------------------------------------------------------
class ProjectingPlane:
    """Horizontal projecting plane (vertical plane) through two 3D points."""

    def __init__(self, p1, p2):
        p1 = tuple(float(c) for c in p1)
        p2 = tuple(float(c) for c in p2)
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        d = math.hypot(dx, dy)
        if d < MIN_HORIZONTAL:
            raise ParabolaError(
                "S_01 and S_02 have the same XY position (vertically aligned): "
                "the projecting plane is not uniquely defined, so no parabola "
                "can be built. Move one empty sideways.")
        self.p1 = p1
        self.p2 = p2
        self.origin = p1
        self.u = (dx / d, dy / d, 0.0)
        self.w = (0.0, 0.0, 1.0)
        self.n = v_cross(self.u, self.w)      # = (uy, -ux, 0): horizontal
        self.d = d                            # horizontal distance
        self.z1 = p1[2]
        self.z2 = p2[2]

    @property
    def chord_length(self):
        """Straight-line 3D distance S_01 -> S_02 (minimum valid arc length)."""
        return math.hypot(self.d, self.z2 - self.z1)

    def to_world(self, x, z):
        """Plane coordinates (x, z) -> world point  S_01_xy + x*u + z*Z."""
        return (self.p1[0] + x * self.u[0],
                self.p1[1] + x * self.u[1],
                z)

    def direction_to_world(self, dx, dz):
        """Plane direction (dx, dz) -> world direction."""
        return (dx * self.u[0], dx * self.u[1], dz)

    def signed_distance(self, point):
        """dot(P - S_01, n): 0 for points lying in the plane."""
        return v_dot(v_sub(point, self.origin), self.n)


# --------------------------------------------------------------------------
# Parabola in plane coordinates
# --------------------------------------------------------------------------
def _primitive(t):
    """Antiderivative of sqrt(1 + t^2)."""
    return 0.5 * (t * math.sqrt(1.0 + t * t) + math.asinh(t))


class Parabola:
    """z(x) = a x^2 + b x + c through (0, z1) and (d, z2)."""

    def __init__(self, d, z1, z2, a):
        if d <= 0.0:
            raise ParabolaError("Horizontal distance must be positive.")
        self.d = float(d)
        self.z1 = float(z1)
        self.z2 = float(z2)
        self.a = float(a)
        self.m = (self.z2 - self.z1) / self.d
        self.b = self.m - self.a * self.d
        self.c = self.z1

    # -- evaluation ---------------------------------------------------------
    def z(self, x):
        # Written as chord + sag term so both endpoints are hit exactly.
        return self.z1 + self.m * x - self.a * x * (self.d - x)

    def dz(self, x):
        return 2.0 * self.a * x + self.b

    def speed(self, x):
        """ds/dx = sqrt(1 + z'(x)^2)."""
        t = self.dz(x)
        return math.sqrt(1.0 + t * t)

    # -- arc length ---------------------------------------------------------
    def arc_length_to(self, x):
        """Arc length from x = 0 to x (closed form, with a straight fallback)."""
        if x <= 0.0:
            return 0.0
        a = self.a
        if a * self.d < 1e-7:
            # Nearly straight: the closed form loses precision (division by a).
            return integrate_gauss_legendre(self.speed, 0.0, x, panels=8)
        return (_primitive(self.b + 2.0 * a * x) - _primitive(self.b)) / (2.0 * a)

    @property
    def arc_length(self):
        return self.arc_length_to(self.d)

    def arc_length_numeric(self, panels=400):
        """Independent high-precision numeric arc length (for verification)."""
        return integrate_gauss_legendre(self.speed, 0.0, self.d, panels=panels)

    def x_at_length(self, s, x_guess=None):
        """Inverse arc length: x such that arc_length_to(x) == s.

        Safeguarded Newton iteration (ds/dx >= 1 so Newton is well behaved),
        falling back to bisection whenever a step leaves the bracket.
        """
        total = self.arc_length
        if s <= 0.0:
            return 0.0
        if s >= total:
            return self.d
        lo, hi = 0.0, self.d
        x = x_guess if x_guess is not None else self.d * s / total
        x = min(max(x, lo), hi)
        for _ in range(100):
            f = self.arc_length_to(x) - s
            if abs(f) < 1e-13:
                break
            if f > 0.0:
                hi = x
            else:
                lo = x
            x_new = x - f / self.speed(x)
            if not (lo < x_new < hi):
                x_new = 0.5 * (lo + hi)
            if abs(x_new - x) < 1e-15:
                x = x_new
                break
            x = x_new
        return x

    # -- shape information --------------------------------------------------
    @property
    def vertex_x(self):
        return -self.b / (2.0 * self.a) if self.a > 0.0 else float("nan")

    @property
    def lowest_point(self):
        """(x, z) of the lowest point of the segment [0, d]."""
        xv = self.vertex_x
        if 0.0 <= xv <= self.d:
            return xv, self.z(xv)
        return (0.0, self.z1) if self.z1 <= self.z2 else (self.d, self.z2)

    def max_curvature(self):
        """Maximum curvature on [0, d] (largest at the point nearest the vertex)."""
        return self.curvature_max_on(0.0, self.d)

    # -- common curve interface used by TubePath ------------------------------
    def curvature(self, x):
        t = self.dz(x)
        return 2.0 * self.a / (1.0 + t * t) ** 1.5

    def curvature_max_on(self, x0, x1):
        return self.curvature(min(max(self.vertex_x, x0), x1))

    def set_range(self, x0, x1):
        self._r0, self._r1 = x0, x1
        self._s_r0 = self.arc_length_to(x0)

    def range_length(self):
        return self.arc_length_to(self._r1) - self._s_r0

    def range_arc_to(self, x):
        return self.arc_length_to(x) - self._s_r0

    def x_at_arc(self, loc, hint):
        return self.x_at_length(self._s_r0 + loc, hint)


# --------------------------------------------------------------------------
# Shaped curve: parabola with adjustable bottom roundness
# --------------------------------------------------------------------------
HYPERBOLA_C = 0.15      # sharpness of the V term, relative to the scale
MAX_V_WEIGHT = 0.75     # roundness -1 => 75 % V term (keeps the curve solvable)


class Shape:
    """Symmetric convex profile f(u), f(0) = 0, minimum at u = 0.

    roundness  0  : f = u^2                         (pure parabola)
    roundness > 0 : (1-r) u^2 + r u^4 / s^2          flatter, rounder U bottom
    roundness < 0 : (1-w) u^2 + w s (sqrt(u^2+c^2) - c),  w = 0.75 |r|
                    tighter, V-like bottom
    ``s`` is a length scale (half the horizontal span) so the shape does not
    depend on the units or on the size of the curve.
    """

    def __init__(self, roundness=0.0, scale=1.0):
        r = max(-1.0, min(1.0, float(roundness)))
        self.roundness = r
        self.s = max(float(scale), 1e-9)
        self.wq = r if r > 0.0 else 0.0
        self.wh = MAX_V_WEIGHT * (-r) if r < 0.0 else 0.0
        self.wp = 1.0 - self.wq - self.wh
        self.c = HYPERBOLA_C * self.s
        self.is_parabola = (r == 0.0)

    def f(self, u):
        v = self.wp * u * u
        if self.wq:
            v += self.wq * u ** 4 / (self.s * self.s)
        if self.wh:
            v += self.wh * self.s * (math.sqrt(u * u + self.c * self.c) - self.c)
        return v

    def fp(self, u):
        v = 2.0 * self.wp * u
        if self.wq:
            v += 4.0 * self.wq * u ** 3 / (self.s * self.s)
        if self.wh:
            v += self.wh * self.s * u / math.sqrt(u * u + self.c * self.c)
        return v

    def fpp(self, u):
        v = 2.0 * self.wp
        if self.wq:
            v += 12.0 * self.wq * u * u / (self.s * self.s)
        if self.wh:
            v += self.wh * self.s * self.c * self.c / (u * u + self.c * self.c) ** 1.5
        return v

    def inv_fp(self, y):
        """u such that f'(u) = y (f' is odd and strictly increasing)."""
        if self.is_parabola:
            return y / 2.0
        sign = 1.0 if y >= 0.0 else -1.0
        y = abs(y)
        if y == 0.0:
            return 0.0
        # Newton converges monotonically (no overshoot) when started on the
        # right side of the root: from ABOVE for the quartic mix (f' convex
        # for u > 0) and from BELOW for the V mix (f' concave for u > 0).
        if self.wq:
            u = (y * self.s * self.s / (4.0 * self.wq)) ** (1.0 / 3.0)
            if self.wp > 0.0:
                u = min(u, y / (2.0 * self.wp))
        else:
            u = max(0.0, (y - self.wh * self.s) / (2.0 * self.wp))
        for _ in range(100):
            step = (self.fp(u) - y) / self.fpp(u)
            u -= step
            if abs(step) <= 1e-15 * max(abs(u), 1e-300):
                break
        return sign * u


class ShapedCurve:
    """z(x) = zv + a * f(x - xv): same interface as Parabola for TubePath.

    Arc length has no closed form, so it uses Gauss-Legendre quadrature with a
    cumulative table over the active range for fast, precise inversion.
    """

    TABLE_N = 256

    def __init__(self, d, a, xv, zv, shape):
        self.d = float(d)
        self.a = float(a)
        self.xv = float(xv)
        self.zv = float(zv)
        self.shape = shape
        self._xs = None
        self._ss = None

    def z(self, x):
        return self.zv + self.a * self.shape.f(x - self.xv)

    def dz(self, x):
        return self.a * self.shape.fp(x - self.xv)

    def speed(self, x):
        t = self.dz(x)
        return math.sqrt(1.0 + t * t)

    def curvature(self, x):
        t = self.dz(x)
        return self.a * self.shape.fpp(x - self.xv) / (1.0 + t * t) ** 1.5

    def curvature_max_on(self, x0, x1, n=400):
        best = 0.0
        for i in range(n + 1):
            best = max(best, self.curvature(x0 + (x1 - x0) * i / n))
        if x0 <= self.xv <= x1:
            best = max(best, self.curvature(self.xv))
        return best

    @property
    def vertex_x(self):
        return self.xv

    @property
    def lowest_point(self):
        if 0.0 <= self.xv <= self.d:
            return self.xv, self.zv
        return (0.0, self.z(0.0)) if self.z(0.0) <= self.z(self.d) else (self.d, self.z(self.d))

    def arc_length_between(self, x0, x1, panels=128):
        return integrate_gauss_legendre(self.speed, x0, x1, panels)

    def arc_length_to(self, x):
        return self.arc_length_between(0.0, x)

    @property
    def arc_length(self):
        return self.arc_length_between(0.0, self.d)

    def arc_length_numeric(self, panels=800):
        return self.arc_length_between(0.0, self.d, panels)

    def set_range(self, x0, x1):
        n = self.TABLE_N
        xs = [x0 + (x1 - x0) * i / n for i in range(n + 1)]
        ss = [0.0]
        for i in range(n):
            ss.append(ss[-1] + integrate_gauss_legendre(self.speed, xs[i], xs[i + 1], 2))
        self._xs, self._ss = xs, ss

    def range_length(self):
        return self._ss[-1]

    def _cell(self, x):
        xs = self._xs
        h = (xs[-1] - xs[0]) / self.TABLE_N
        if h <= 0.0:
            return 0
        return min(max(int((x - xs[0]) / h), 0), self.TABLE_N - 1)

    def range_arc_to(self, x):
        i = self._cell(x)
        return self._ss[i] + integrate_gauss_legendre(self.speed, self._xs[i], x, 2)

    def x_at_arc(self, loc, hint=None):
        ss, xs = self._ss, self._xs
        if loc <= 0.0:
            return xs[0]
        if loc >= ss[-1]:
            return xs[-1]
        lo, hi = 0, self.TABLE_N
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if ss[mid] <= loc:
                lo = mid
            else:
                hi = mid
        x0, x1 = xs[lo], xs[lo + 1]
        t = (loc - ss[lo]) / (ss[lo + 1] - ss[lo])
        x = x0 + t * (x1 - x0)
        for _ in range(20):
            g = ss[lo] + integrate_gauss_legendre(self.speed, x0, x, 2) - loc
            step = g / self.speed(x)
            x = min(max(x - step, x0), x1)
            if abs(g) < 1e-14:
                break
        return x


# --------------------------------------------------------------------------
# Solvers
# --------------------------------------------------------------------------
def solve_for_arc_length(plane, length):
    """Find a > 0 such that the arc length equals ``length``.

    The arc length is convex in ``a`` with its minimum (the chord) at a = 0,
    so it is strictly increasing for a > 0 and bisection is guaranteed to
    converge. Returns (Parabola, warnings).
    """
    chord = plane.chord_length
    length = float(length)
    if length <= chord + MIN_EXCESS_LENGTH:
        raise ParabolaError(
            "Requested arc length %.4f m is not longer than the straight "
            "distance S_01-S_02 (%.4f m). Use a length greater than %.4f m."
            % (length, chord, chord))

    d, z1, z2 = plane.d, plane.z1, plane.z2

    def length_of(a):
        return Parabola(d, z1, z2, a).arc_length

    lo = 0.0
    hi = 1.0 / d
    while length_of(hi) < length:
        hi *= 2.0
        if hi > 1e15:
            raise ParabolaError("Arc length %.4f m is unreachable." % length)

    a = hi
    for _ in range(300):
        a = 0.5 * (lo + hi)
        err = length_of(a) - length
        if abs(err) < SOLVER_TOL:
            break
        if err < 0.0:
            lo = a
        else:
            hi = a
        if hi - lo <= 1e-16 * hi:
            break

    parabola = Parabola(d, z1, z2, a)
    final_err = abs(parabola.arc_length - length)
    if final_err > LENGTH_TOL:
        raise ParabolaError(
            "Arc-length solver did not converge (error %.3g mm)." % (final_err * 1000.0))
    return parabola, []


def solve_for_sag(plane, sag):
    """Find a > 0 so the vertex is ``sag`` metres below the lower empty.

    With zv = min(z1, z2) - sag, p = sqrt(z1 - zv), q = sqrt(z2 - zv):
        a  = ((p + q) / d)^2,   xv = p * d / (p + q)   (always inside [0, d])
    Returns (Parabola, warnings).
    """
    sag = float(sag)
    if sag < 0.0:
        raise ParabolaError("Sag depth must be positive.")
    d, z1, z2 = plane.d, plane.z1, plane.z2
    zv = min(z1, z2) - sag
    p = math.sqrt(max(z1 - zv, 0.0))
    q = math.sqrt(max(z2 - zv, 0.0))
    if p + q < 1e-9:
        raise ParabolaError(
            "Sag depth is zero and both empties are at the same height: the "
            "curve would be a straight line. Use a positive sag depth.")
    warnings = []
    a = ((p + q) / d) ** 2
    parabola = Parabola(d, z1, z2, a)
    xv = parabola.vertex_x
    if xv <= 1e-9 or xv >= d - 1e-9:
        # Vertex on (or numerically just outside) an endpoint: clamp & warn.
        warnings.append(
            "Vertex clamped to the lower empty (x = %.4f m): the curve is "
            "horizontal there instead of dipping below it." % min(max(xv, 0.0), d))
    return parabola, warnings


def solve(plane, mode, value):
    """Dispatch on length mode: 'ARC_LENGTH' or 'SAG_DEPTH'."""
    if mode == 'SAG_DEPTH':
        return solve_for_sag(plane, value)
    return solve_for_arc_length(plane, value)


# --------------------------------------------------------------------------
# Root finding (Brent's method; SciPy is not available in every Blender build)
# --------------------------------------------------------------------------
def brentq(f, a, b, xtol=1e-15, ftol=0.0, maxiter=200):
    """Root of ``f`` in [a, b] (f(a) and f(b) must have opposite signs)."""
    fa, fb = f(a), f(b)
    if fa == 0.0:
        return a
    if fb == 0.0:
        return b
    if (fa > 0.0) == (fb > 0.0):
        raise ParabolaError("Internal solver error: root not bracketed.")
    c, fc = a, fa
    d = e = b - a
    for _ in range(maxiter):
        if (fb > 0.0) == (fc > 0.0):
            c, fc = a, fa
            d = e = b - a
        if abs(fc) < abs(fb):
            a, b, c = b, c, b
            fa, fb, fc = fb, fc, fb
        tol = 2.0 * 2.2e-16 * abs(b) + 0.5 * xtol
        m = 0.5 * (c - b)
        if abs(m) <= tol or fb == 0.0 or abs(fb) <= ftol:
            return b
        if abs(e) >= tol and abs(fa) > abs(fb):
            s = fb / fa
            if a == c:
                p, q = 2.0 * m * s, 1.0 - s
            else:
                q, r = fa / fc, fb / fc
                p = s * (2.0 * m * q * (q - r) - (b - a) * (r - 1.0))
                q = (q - 1.0) * (r - 1.0) * (s - 1.0)
            if p > 0.0:
                q = -q
            p = abs(p)
            if 2.0 * p < min(3.0 * m * q - abs(tol * q), abs(e * q)):
                e, d = d, p / q
            else:
                d = e = m
        else:
            d = e = m
        a, fa = b, fb
        b += d if abs(d) > tol else (tol if m > 0 else -tol)
        fb = f(b)
    return b


# --------------------------------------------------------------------------
# Full tube path: vertical stub -> bend -> parabola -> bend -> vertical stub
# --------------------------------------------------------------------------
# Plane coordinates (x, z). With stub length h and bend radius R:
#   stub 1 : (0, z1) straight DOWN to (0, z1 - h)
#   bend 1 : circle centre (R, z1 - h); after turning by alpha the point is
#            (R - R cos(alpha), z1 - h - R sin(alpha)), direction (sin, -cos)
#   parabola z = a (x - xv)^2 + zv, tangent to both bends (slope -cot(alpha)
#            at x1, +cot(beta) at x2): no kinks anywhere (C1 continuous)
#   bend 2 : mirror of bend 1, centre (d - R, z2 - h), turning by beta
#   stub 2 : (d, z2 - h) straight UP to (d, z2)
# A parabola can never be vertical, so the bends are what let the vertical
# stubs blend smoothly into the parabola.

PIECE_STUB1, PIECE_BEND1, PIECE_PARABOLA, PIECE_BEND2, PIECE_STUB2 = range(5)


class TubePath:
    """Arc-length parametrised centerline in plane coordinates."""

    def __init__(self, plane, parabola, stub=0.0, bend=0.0, alpha=0.0, beta=0.0):
        self.plane = plane
        self.parabola = parabola
        self.h = float(stub)
        self.R = float(bend)
        self.alpha = float(alpha)
        self.beta = float(beta)
        R = self.R
        self.x1 = R * (1.0 - math.cos(self.alpha))
        self.x2 = plane.d - R * (1.0 - math.cos(self.beta))
        parabola.set_range(self.x1, self.x2)
        par_len = parabola.range_length()
        self.lengths = [self.h, R * self.alpha, par_len, R * self.beta, self.h]
        self.cum = [0.0]
        for length in self.lengths:
            self.cum.append(self.cum[-1] + length)
        self._x_hint = self.x1
        self.max_inverse_error = 0.0

    @property
    def has_stubs(self):
        return self.h > 0.0

    @property
    def total_length(self):
        return self.cum[-1]

    @property
    def arc_length(self):
        return self.total_length

    @property
    def a(self):
        return self.parabola.a

    def length_numeric(self, panels=800):
        """Independent total length: lines + arcs exactly, parabola by quadrature."""
        par = integrate_gauss_legendre(self.parabola.speed, self.x1, self.x2, panels)
        return 2.0 * self.h + self.R * (self.alpha + self.beta) + par

    def eval_piece(self, piece, loc):
        """(x, z, tx, tz) at arc length ``loc`` inside ``piece``."""
        p = self.plane
        h, R = self.h, self.R
        if piece == PIECE_STUB1:
            return 0.0, p.z1 - loc, 0.0, -1.0
        if piece == PIECE_BEND1:
            t = loc / R
            return (R - R * math.cos(t), p.z1 - h - R * math.sin(t),
                    math.sin(t), -math.cos(t))
        if piece == PIECE_PARABOLA:
            par = self.parabola
            x = par.x_at_arc(loc, self._x_hint)
            x = min(max(x, self.x1), self.x2)
            self.max_inverse_error = max(self.max_inverse_error,
                                         abs(par.range_arc_to(x) - loc))
            self._x_hint = x
            slope = par.dz(x)
            k = 1.0 / math.sqrt(1.0 + slope * slope)
            return x, par.z(x), k, slope * k
        if piece == PIECE_BEND2:
            u = self.beta - loc / R
            return (p.d - R + R * math.cos(u), p.z2 - h - R * math.sin(u),
                    math.sin(u), math.cos(u))
        return p.d, p.z2 - h + loc, 0.0, 1.0

    def eval(self, s):
        """(x, z, tx, tz) at total arc length s."""
        s = min(max(s, 0.0), self.total_length)
        nonzero = [i for i in range(5) if self.lengths[i] > 0.0]
        piece = nonzero[-1]
        for i in nonzero:
            if s <= self.cum[i + 1]:
                piece = i
                break
        return self.eval_piece(piece, s - self.cum[piece])

    @property
    def lowest_point(self):
        """(x, z) of the lowest point of the whole centerline."""
        par = self.parabola
        xv = par.vertex_x
        candidates = [(self.x1, par.z(self.x1)), (self.x2, par.z(self.x2))]
        if self.x1 <= xv <= self.x2:
            candidates.append((xv, par.z(xv)))
        if self.R > 0.0:
            if self.alpha >= 0.5 * math.pi:
                candidates.append((self.R, self.plane.z1 - self.h - self.R))
            if self.beta >= 0.5 * math.pi:
                candidates.append((self.plane.d - self.R, self.plane.z2 - self.h - self.R))
        return min(candidates, key=lambda c: c[1])

    @property
    def vertex_x(self):
        return self.parabola.vertex_x

    def bottom_curvature(self):
        return self.parabola.curvature(min(max(self.vertex_x, self.x1), self.x2))

    def max_curvature(self):
        k = self.parabola.curvature_max_on(self.x1, self.x2)
        if self.has_stubs:
            k = max(k, 1.0 / self.R)
        return k

    def junction_errors(self):
        """(max position gap, max tangent angle jump) between bends and parabola."""
        if not self.has_stubs:
            return 0.0, 0.0
        par = self.parabola
        p = self.plane
        h, R = self.h, self.R
        a1 = (R - R * math.cos(self.alpha), p.z1 - h - R * math.sin(self.alpha))
        a2 = (p.d - R + R * math.cos(self.beta), p.z2 - h - R * math.sin(self.beta))
        gap = max(math.hypot(a1[0] - self.x1, a1[1] - par.z(self.x1)),
                  math.hypot(a2[0] - self.x2, a2[1] - par.z(self.x2)))
        ang1 = abs(math.atan2(-math.cos(self.alpha), math.sin(self.alpha))
                   - math.atan(par.dz(self.x1)))
        ang2 = abs(math.atan2(math.cos(self.beta), math.sin(self.beta))
                   - math.atan(par.dz(self.x2)))
        return gap, max(ang1, ang2)


def path_from_parabola(plane, parabola):
    """Plain parabola from S_01 to S_02 (no stubs)."""
    return TubePath(plane, parabola, 0.0, 0.0, 0.0, 0.0)


def minimum_length(plane, stub=0.0, bend=0.0):
    """Shortest valid total length (limit a -> 0: stubs + bends + common tangent)."""
    if stub <= 0.0:
        return plane.chord_length
    return (2.0 * stub + math.pi * bend
            + math.hypot(plane.d - 2.0 * bend, plane.z2 - plane.z1))


def minimum_sag(stub=0.0, bend=0.0):
    return stub + bend if stub > 0.0 else 0.0


def _check_stub_inputs(plane, stub, bend):
    if bend <= 0.0:
        raise ParabolaError("Bend radius must be greater than zero when vertical "
                            "stubs are used.")
    if plane.d <= 2.0 * bend + 1e-6:
        raise ParabolaError(
            "Horizontal distance between the empties (%.4f m) must be larger than "
            "2 x bend radius (%.4f m). Reduce the bend radius or move the empties."
            % (plane.d, 2.0 * bend))


def _cot(t):
    return math.cos(t) / math.sin(t)


def _make_curve(d, a, xv, zv, shape):
    """Parabola (closed-form arc length) for roundness 0, else ShapedCurve."""
    if shape is None or shape.is_parabola:
        return Parabola(d, a * xv * xv + zv, a * (d - xv) ** 2 + zv, a)
    return ShapedCurve(d, a, xv, zv, shape)


def _stub_path_for_a(plane, stub, bend, a, shape=None):
    """Path whose curve z = zv + a f(x - xv) is tangent to both bends.

    The curve tangent to bend 1 after turning alpha (slope -cot(alpha)) has
        u1 = f'^-1(-cot(alpha) / a),  xv = R (1 - cos alpha) - u1,
        zv = z1 - h - R sin(alpha) - a f(u1)
    (for the pure parabola u1 = -cot/2a, so xv = x1 + cot/2a and
    zv = ... - cot^2/4a) and the mirrored relations with beta for bend 2.
    alpha is found so that both bends give the same vertex (nested 1-D Brent).
    """
    d, R = plane.d, bend
    zc1, zc2 = plane.z1 - stub, plane.z2 - stub
    shape = shape or Shape(0.0, 0.5 * d)
    inv_a = 1.0 / a

    def beta_of(xv):
        e = 1e-14
        return brentq(lambda b: d - R * (1.0 - math.cos(b))
                      - shape.inv_fp(_cot(b) * inv_a) - xv,
                      e, math.pi - e, xtol=1e-15)

    def vertex_from_alpha(alpha):
        u1 = shape.inv_fp(-_cot(alpha) * inv_a)
        xv = R * (1.0 - math.cos(alpha)) - u1
        zv = zc1 - R * math.sin(alpha) - a * shape.f(u1)
        return xv, zv

    def residual(alpha):
        xv, zv1 = vertex_from_alpha(alpha)
        b = beta_of(xv)
        u2 = shape.inv_fp(_cot(b) * inv_a)
        zv2 = zc2 - R * math.sin(b) - a * shape.f(u2)
        return zv1 - zv2

    eps = 1e-3
    while residual(eps) > 0.0 or residual(math.pi - eps) < 0.0:
        eps *= 0.1
        if eps < 1e-12:
            raise ParabolaError("Could not fit the parabola between the bends; "
                                "try a smaller bend radius.")
    alpha = brentq(residual, eps, math.pi - eps, xtol=1e-15)
    xv, zv = vertex_from_alpha(alpha)
    beta = beta_of(xv)
    return TubePath(plane, _make_curve(d, a, xv, zv, shape), stub, bend, alpha, beta)


def _free_path_for_a(plane, a, shape):
    """No stubs, shaped curve through both empties with parameter ``a``.

    f(d - xv) - f(-xv) = (z2 - z1) / a is decreasing in xv -> unique xv.
    """
    d = plane.d
    rhs = (plane.z2 - plane.z1) / a

    def g(xv):
        return shape.f(d - xv) - shape.f(-xv) - rhs

    lo, hi = -d, 2.0 * d
    n = 0
    while g(lo) < 0.0 or g(hi) > 0.0:
        lo -= (hi - lo)
        hi += (hi - lo)
        n += 1
        if n > 200:
            raise ParabolaError("Could not fit the curve between the empties.")
    xv = brentq(g, lo, hi, xtol=1e-15)
    zv = plane.z1 - a * shape.f(-xv)
    return TubePath(plane, _make_curve(d, a, xv, zv, shape), 0.0, 0.0, 0.0, 0.0)


def _solve_a(f, d):
    """Find a > 0 with f(a) = 0 for f increasing in a."""
    hi = 1.0 / d
    n = 0
    while f(hi) < 0.0:
        hi *= 2.0
        n += 1
        if n > 80:
            raise ParabolaError("Requested value is unreachable.")
    lo = hi
    n = 0
    while f(lo) > 0.0:
        lo *= 0.5
        n += 1
        if n > 80:
            raise ParabolaError("Requested value is too close to the minimum.")
    return brentq(f, lo, hi, xtol=1e-15, ftol=SOLVER_TOL)


def _validate_stub_path(path):
    if not (0.0 < path.alpha < math.pi and 0.0 < path.beta < math.pi):
        raise ParabolaError("Invalid bend angles; reduce the bend radius.")
    if path.x2 - path.x1 <= 1e-6:
        raise ParabolaError("The bends overlap: the curve is too short for this "
                            "bend radius. Use a longer curve or a smaller radius.")
    par = path.parabola
    for x in (path.x1, path.x2):
        k_par = par.curvature(x)
        if k_par > (1.0 / path.R) * (1.0 + 1e-9):
            raise ParabolaError(
                "Bend radius %.4f m is larger than the curve allows here "
                "(max %.4f m): reduce the bend radius." % (path.R, 1.0 / k_par))


def solve_path(plane, mode, value, stub=0.0, bend=0.0, roundness=0.0):
    """Solve the full centerline. Returns (TubePath, warnings).

    In arc-length mode ``value`` is the TOTAL tube length S_01 -> S_02
    (stubs and bends included). In sag mode it is the depth of the lowest
    point below the lower empty. ``roundness`` (-1..1) shapes the bottom:
    0 = pure parabola, > 0 flatter U, < 0 tighter V.
    """
    value = float(value)
    shape = Shape(roundness, 0.5 * plane.d)
    if stub <= 0.0 and shape.is_parabola:
        parabola, warnings = solve(plane, mode, value)
        return path_from_parabola(plane, parabola), warnings

    if stub <= 0.0:
        def build(a):
            return _free_path_for_a(plane, a, shape)
    else:
        _check_stub_inputs(plane, stub, bend)

        def build(a):
            return _stub_path_for_a(plane, stub, bend, a, shape)

    if mode == 'SAG_DEPTH':
        min_sag = minimum_sag(stub, bend)
        if value <= min_sag + MIN_EXCESS_LENGTH:
            raise ParabolaError(
                "Sag depth %.4f m is too small: with %.3f m vertical stubs and a "
                "%.3f m bend radius it must be greater than %.4f m."
                % (value, stub, bend, min_sag))
        target = min(plane.z1, plane.z2) - value

        def f(a):
            return target - build(a).lowest_point[1]
    else:
        l_min = minimum_length(plane, stub, bend)
        if value <= l_min + MIN_EXCESS_LENGTH:
            raise ParabolaError(
                "Requested length %.4f m is too short: it must be greater than "
                "%.4f m (straight distance %.4f m; vertical stubs %.3f m, bend "
                "radius %.3f m)." % (value, l_min, plane.chord_length, stub, bend))

        def f(a):
            return build(a).total_length - value

    try:
        a = _solve_a(f, plane.d)
        path = build(a)
    except (ParabolaError, ValueError, ZeroDivisionError, OverflowError):
        path = None
    ok = path is not None and (
        mode == 'SAG_DEPTH' or abs(path.total_length - value) <= LENGTH_TOL)
    if not ok:
        hint = ("" if shape.is_parabola else
                " With bottom roundness %.2f the value is too close to the "
                "minimum: use a slightly larger value or roundness 0." % shape.roundness)
        raise ParabolaError("The curve could not be solved precisely for %.4f m.%s"
                            % (value, hint))
    if path.has_stubs:
        _validate_stub_path(path)
    return path, []


# --------------------------------------------------------------------------
# Centerline sampling and verification
# --------------------------------------------------------------------------
MIN_BEND_SEGMENTS = 8


class CenterlineSample:
    __slots__ = ("s", "point", "tangent")

    def __init__(self, s, point, tangent):
        self.s = s              # arc length from S_01
        self.point = point      # world position (3-tuple, double precision)
        self.tangent = tangent  # unit world tangent (3-tuple)


def piece_segment_counts(path, segments):
    """Segments per piece. The PARABOLA always gets exactly ``segments``
    (default 64) evenly spaced by arc length, so its vertex stays smooth.
    Stubs and bends get extra segments with about the same spacing."""
    segments = max(1, int(segments))
    spacing = path.lengths[PIECE_PARABOLA] / segments
    counts = []
    for piece, length in enumerate(path.lengths):
        if length <= 0.0:
            counts.append(0)
        elif piece == PIECE_PARABOLA:
            counts.append(segments)
        elif piece in (PIECE_BEND1, PIECE_BEND2):
            counts.append(max(MIN_BEND_SEGMENTS, int(math.ceil(length / spacing - 1e-9))))
        else:
            counts.append(max(1, int(math.ceil(length / spacing - 1e-9))))
    return counts


def curve_samples(path, segments):
    """(s, x, z, tx, tz) plane samples of a TubePath, evenly spaced by arc
    length inside each piece (the curve piece gets exactly ``segments``)."""
    counts = piece_segment_counts(path, segments)
    path._x_hint = path.x1
    out = []
    first = True
    for piece, n in enumerate(counts):
        if n == 0:
            continue
        length = path.lengths[piece]
        for i in range(0 if first else 1, n + 1):
            loc = length * i / n
            x, z, tx, tz = path.eval_piece(piece, loc)
            out.append((path.cum[piece] + loc, x, z, tx, tz))
        first = False
    return out


def sample_centerline(plane, path, segments):
    """World-space samples from S_01 to S_02 for any path model."""
    if hasattr(path, "plane_samples"):
        raw = path.plane_samples(segments)
    else:
        raw = curve_samples(path, segments)
    samples = [CenterlineSample(s, plane.to_world(x, z),
                                v_normalize(plane.direction_to_world(tx, tz)))
               for s, x, z, tx, tz in raw]
    # Endpoints: use the empties' exact coordinates (removes any rounding).
    samples[0].point = plane.p1
    samples[-1].point = plane.p2
    samples[-1].s = path.total_length
    return samples


def verify_centerline(plane, path, samples):
    """Measure plane distance / endpoint error / smoothness; raise if bad.

    Returns a dict of metrics (metres / radians).
    """
    max_plane = max(abs(plane.signed_distance(s.point)) for s in samples)
    x0, z0, _, _ = path.eval(0.0)
    x9, z9, _, _ = path.eval(path.total_length)
    end1 = v_len(v_sub(plane.to_world(x0, z0), plane.p1))
    end2 = v_len(v_sub(plane.to_world(x9, z9), plane.p2))
    gap, kink = path.junction_errors()

    metrics = {
        "max_plane_distance": max_plane,
        "endpoint_error_start": end1,
        "endpoint_error_end": end2,
        "max_segment_deviation": path.max_inverse_error,
        "junction_gap": gap,
        "junction_angle": kink,
    }
    # Hard assertions: never hand invalid geometry to the mesh builder.
    if max_plane > PLANE_TOL:
        raise ParabolaError(
            "Internal check failed: centerline leaves the projecting plane by "
            "%.6f mm (> 0.001 mm)." % (max_plane * 1000.0))
    if max(end1, end2) > ENDPOINT_TOL:
        raise ParabolaError(
            "Internal check failed: endpoint error %.6f mm (> 0.01 mm)."
            % (max(end1, end2) * 1000.0))
    if gap > 1e-7 or kink > 1e-6:
        raise ParabolaError(
            "Internal check failed: bend/parabola junction not smooth "
            "(gap %.3g mm, angle %.3g deg)." % (gap * 1000.0, math.degrees(kink)))
    if not getattr(path, "is_hose", False) and path.parabola.a <= 0.0:
        raise ParabolaError("Internal check failed: parabola does not open upward.")
    return metrics
