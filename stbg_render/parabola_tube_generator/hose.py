"""Physical shower-hose model: a heavy elastic rod (discrete "heavy elastica").

The parabola only describes the general look of a hanging hose. A real
shower hose is a flexible rod with bending stiffness B and weight w per metre.
Its rest shape minimises

    E = B/2 * integral(kappa^2 ds)  +  w * integral(z ds)

for a FIXED length, with both ends clamped VERTICALLY by the straight end
fittings (the 5 cm stubs: down out of S_01, up into S_02). This gives:

* a gradual, self-adapting transition from the straight fittings into the
  curve (curvature grows smoothly, no elbow),
* a naturally round bottom whose bend radius is set by the stiffness
  (no pinching, even for long hoses between close empties),
* exactly the requested length, uniform segments, planar by construction.

Only the ratio B / w matters. It is exposed as the "bending length"
ell = (B / w)^(1/3) in metres (the Stiffness setting): small = limp, hangs like
a chain; large = stiff, wide round bottom.

Discretisation: N segments of equal length ds with tangent angles theta_j in
the projecting plane (x along u, z up). The stationary point of the
Lagrangian (energy + 2 endpoint constraints) is found with Newton's method on
the KKT system; the starting guess is a parabola of the same length.
"""

import math

import numpy as np

try:
    from . import parabola_math as pm
except ImportError:            # standalone tests outside Blender
    import parabola_math as pm

DEFAULT_STIFFNESS = 0.2       # bending length (m), typical shower hose
NEWTON_MAX_ITER = 200


class HosePath:
    """Centerline: stub down -> elastic rod (N equal segments) -> stub up."""

    is_hose = True

    def __init__(self, plane, stub, thetas, ds, stiffness, multipliers=(0.0, 0.0)):
        self.plane = plane
        self.h = float(stub)
        self.thetas = np.asarray(thetas, dtype=np.float64)
        self.N = len(self.thetas)
        self.ds = float(ds)
        self.stiffness = float(stiffness)
        self.multipliers = multipliers
        self.L_rod = self.N * self.ds
        z0 = plane.z1 - self.h
        steps = np.column_stack((np.cos(self.thetas), np.sin(self.thetas))) * self.ds
        self.nodes = np.vstack(([0.0, z0], [0.0, z0] + np.cumsum(steps, axis=0)))
        # compatibility with TubePath (pieces: stub, bend, curve, bend, stub)
        self.lengths = [self.h, 0.0, self.L_rod, 0.0, self.h]
        self.cum = [0.0]
        for length in self.lengths:
            self.cum.append(self.cum[-1] + length)
        self.R = 0.0
        self.alpha = self.beta = 0.0
        self.x1, self.x2 = 0.0, plane.d
        self.max_inverse_error = 0.0

    # -- basic properties ------------------------------------------------------
    @property
    def has_stubs(self):
        return self.h > 0.0

    @property
    def total_length(self):
        return 2.0 * self.h + self.L_rod

    @property
    def arc_length(self):
        return self.total_length

    @property
    def a(self):
        return float("nan")

    @property
    def phis(self):
        """Segment angles including the clamped fittings at both ends."""
        return np.concatenate(([-0.5 * math.pi], self.thetas, [0.5 * math.pi]))

    @property
    def turning(self):
        """Turning angle at each rod node 0..N (node 0 = end of stub 1)."""
        return np.diff(self.phis)

    def length_numeric(self, panels=None):
        """Independent length: stubs + polyline through the solved nodes."""
        seg = np.linalg.norm(np.diff(self.nodes, axis=0), axis=1).sum()
        return 2.0 * self.h + float(seg)

    # -- evaluation ------------------------------------------------------------
    def _node_tangent(self, k):
        phis = self.phis
        a, b = phis[k], phis[k + 1]
        tx, tz = math.cos(a) + math.cos(b), math.sin(a) + math.sin(b)
        n = math.hypot(tx, tz)
        if n < 1e-12:                 # 180 deg reversal (never for a hanging hose)
            return math.cos(b), math.sin(b)
        return tx / n, tz / n

    def eval(self, s):
        p = self.plane
        s = min(max(s, 0.0), self.total_length)
        if s <= self.h:
            return 0.0, p.z1 - s, 0.0, -1.0
        if s >= self.h + self.L_rod:
            t = s - self.h - self.L_rod
            return p.d, p.z2 - self.h + t, 0.0, 1.0
        loc = (s - self.h) / self.ds
        j = min(int(loc), self.N - 1)
        f = loc - j
        x0, z0 = self.nodes[j]
        th = self.thetas[j]
        return (x0 + f * self.ds * math.cos(th), z0 + f * self.ds * math.sin(th),
                math.cos(th), math.sin(th))

    def plane_samples(self, segments):
        """(s, x, z, tx, tz) samples. Rod nodes are used exactly; if more
        segments than N are requested (dense collision checks) each rod
        segment is subdivided linearly. Stubs use about the same spacing."""
        p = self.plane
        sub = max(1, int(math.ceil(max(1, int(segments)) / self.N)))
        out = []
        if self.h > 0.0:
            n = max(1, int(math.ceil(self.h / self.ds - 1e-9)))
            for i in range(n):
                s = self.h * i / n
                out.append((s, 0.0, p.z1 - s, 0.0, -1.0))
        for j in range(self.N):
            x0, z0 = self.nodes[j]
            tx, tz = self._node_tangent(j)
            out.append((self.h + j * self.ds, x0, z0, tx, tz))
            th = self.thetas[j]
            for k in range(1, sub):
                f = k / sub
                out.append((self.h + (j + f) * self.ds,
                            x0 + f * self.ds * math.cos(th),
                            z0 + f * self.ds * math.sin(th),
                            math.cos(th), math.sin(th)))
        xN, zN = self.nodes[-1]
        tx, tz = self._node_tangent(self.N)
        out.append((self.h + self.L_rod, xN, zN, tx, tz))
        if self.h > 0.0:
            n = max(1, int(math.ceil(self.h / self.ds - 1e-9)))
            for i in range(1, n + 1):
                t = self.h * i / n
                out.append((self.h + self.L_rod + t, p.d, p.z2 - self.h + t, 0.0, 1.0))
        return out

    # -- shape information -------------------------------------------------------
    @property
    def lowest_point(self):
        k = int(np.argmin(self.nodes[:, 1]))
        return float(self.nodes[k, 0]), float(self.nodes[k, 1])

    @property
    def vertex_x(self):
        return self.lowest_point[0]

    def curvatures(self):
        return np.abs(self.turning) / self.ds

    def max_curvature(self):
        return float(self.curvatures().max())

    def bottom_curvature(self):
        k = int(np.argmin(self.nodes[:, 1]))
        return float(self.curvatures()[k])

    def junction_errors(self):
        """Positions are continuous by construction; the clamped fitting enters
        the rod through the bending energy, so there is no kink to report."""
        return 0.0, 0.0

    def clamp_kink_ratio(self):
        """Curvature jump at the fittings: turning at the first (last) rod node
        divided by the turning at the next node. ~1 means the curvature grows
        continuously out of the fitting (no elbow); a large value would be a
        visible kink. A taut hose may bend most near the fittings, but always
        gradually."""
        t = np.abs(self.turning)
        if len(t) < 3:
            return 0.0
        r1 = t[0] / t[1] if t[1] > 1e-15 else 0.0
        r2 = t[-1] / t[-2] if t[-2] > 1e-15 else 0.0
        return float(max(r1, r2))

    def min_self_distance(self, min_arc):
        """Smallest distance between rod nodes more than ``min_arc`` apart
        along the hose (detects the two legs of a narrow U touching)."""
        pts = self.nodes
        n = len(pts)
        gap = int(math.ceil(min_arc / self.ds))
        if n <= gap + 1:
            return float("inf")
        diff = pts[:, None, :] - pts[None, :, :]
        dist = np.sqrt((diff ** 2).sum(axis=2))
        idx = np.arange(n)
        mask = np.abs(idx[:, None] - idx[None, :]) > gap
        return float(dist[mask].min()) if mask.any() else float("inf")


# --------------------------------------------------------------------------
# Solver
# --------------------------------------------------------------------------
def _initial_thetas(plane, stub, L_rod, N):
    """Angles of a parabola of the same length between the stub ends."""
    p1 = (plane.p1[0], plane.p1[1], plane.z1 - stub)
    p2 = (plane.p2[0], plane.p2[1], plane.z2 - stub)
    sub = pm.ProjectingPlane(p1, p2)
    par, _ = pm.solve_for_arc_length(sub, L_rod)
    xs = [0.0]
    x = 0.0
    for i in range(1, N):
        x = par.x_at_length(L_rod * i / N, x)
        xs.append(x)
    xs.append(sub.d)
    zs = [par.z(v) for v in xs]
    return np.array([math.atan2(zs[i + 1] - zs[i], xs[i + 1] - xs[i]) for i in range(N)])


def _solve_thetas(theta0, ds, dx, dz, ell3):
    """Newton on the KKT system of the discrete heavy elastica."""
    N = len(theta0)
    th = theta0.copy()
    k = ell3 / ds
    c = (N - np.arange(N) - 0.5) * ds * ds          # gravity weights
    t_in, t_out = -0.5 * math.pi, 0.5 * math.pi

    def residual(th, mu):
        phi = np.concatenate(([t_in], th, [t_out]))
        s, co = np.sin(th), np.cos(th)
        g = (k * (2.0 * th - phi[:-2] - phi[2:]) + c * co
             - mu[0] * ds * s + mu[1] * ds * co)
        cons = np.array([ds * co.sum() - dx, ds * s.sum() - dz])
        return g, cons

    # Initial multipliers: least squares for the stationarity equations.
    s, co = np.sin(th), np.cos(th)
    phi = np.concatenate(([t_in], th, [t_out]))
    g0 = k * (2.0 * th - phi[:-2] - phi[2:]) + c * co
    A = np.column_stack((-ds * s, ds * co))
    mu = np.linalg.lstsq(A, -g0, rcond=None)[0]

    scale = k + float(c.max()) + 1e-12
    g, cons = residual(th, mu)
    merit = float(g @ g) / scale ** 2 + float(cons @ cons)
    off = np.full(N - 1, -k)
    for _ in range(NEWTON_MAX_ITER):
        if np.abs(g).max() < 1e-12 * scale and np.abs(cons).max() < 1e-13:
            break
        s, co = np.sin(th), np.cos(th)
        H = (np.diag(2.0 * k - c * s - mu[0] * ds * co - mu[1] * ds * s)
             + np.diag(off, 1) + np.diag(off, -1))
        J = np.vstack((-ds * s, ds * co))
        K = np.zeros((N + 2, N + 2))
        K[:N, :N] = H
        K[:N, N:] = J.T
        K[N:, :N] = J
        try:
            step = np.linalg.solve(K, -np.concatenate((g, cons)))
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(K, -np.concatenate((g, cons)), rcond=None)[0]
        alpha = 1.0
        while True:
            th_new = th + alpha * step[:N]
            mu_new = mu + alpha * step[N:]
            g_new, c_new = residual(th_new, mu_new)
            m_new = float(g_new @ g_new) / scale ** 2 + float(c_new @ c_new)
            if m_new < merit or alpha < 1e-6:
                break
            alpha *= 0.5
        th, mu, g, cons, merit = th_new, mu_new, g_new, c_new, m_new
    converged = np.abs(g).max() < 1e-9 * scale and np.abs(cons).max() < 1e-10

    # Stability: reduced Hessian must be positive definite (a real minimum).
    s, co = np.sin(th), np.cos(th)
    H = (np.diag(2.0 * k - c * s - mu[0] * ds * co - mu[1] * ds * s)
         + np.diag(off, 1) + np.diag(off, -1))
    J = np.vstack((-ds * s, ds * co))
    q, _r = np.linalg.qr(J.T, mode="complete")
    Z = q[:, 2:]
    min_eig = float(np.linalg.eigvalsh(Z.T @ H @ Z).min())
    return th, mu, converged, min_eig > -1e-9 * scale


def _solve_length(plane, stub, L_total, stiffness, segments):
    L_rod = L_total - 2.0 * stub
    chord = plane.chord_length              # stub ends are both shifted by -h
    if L_rod <= chord + pm.MIN_EXCESS_LENGTH:
        raise pm.ParabolaError(
            "Requested length %.4f m is too short: with %.3f m straight end "
            "fittings it must be greater than %.4f m (straight distance %.4f m)."
            % (L_total, stub, chord + 2.0 * stub, chord))
    N = max(4, int(segments))
    ds = L_rod / N
    theta0 = _initial_thetas(plane, stub, L_rod, N)
    th, mu, converged, stable = _solve_thetas(
        theta0, ds, plane.d, plane.z2 - plane.z1, max(stiffness, 1e-6) ** 3)
    if not converged:
        raise pm.ParabolaError(
            "The hose shape did not converge for %.4f m. Try a slightly "
            "different length or stiffness." % L_total)
    path = HosePath(plane, stub, th, ds, stiffness, tuple(mu))
    end_err = math.hypot(path.nodes[-1, 0] - plane.d,
                         path.nodes[-1, 1] - (plane.z2 - stub))
    if end_err > 1e-9:
        raise pm.ParabolaError("Internal check failed: hose end misses S_02 by "
                               "%.3g mm." % (end_err * 1000.0))
    return path, stable


def solve_hose(plane, mode, value, stub=0.05, stiffness=DEFAULT_STIFFNESS, segments=64):
    """Solve the hose shape. Returns (HosePath, warnings)."""
    warnings = []
    value = float(value)
    if mode == 'SAG_DEPTH':
        target = min(plane.z1, plane.z2) - value
        if value <= stub + pm.MIN_EXCESS_LENGTH:
            raise pm.ParabolaError(
                "Sag depth %.4f m is too small: it must be greater than the "
                "%.3f m end fittings." % (value, stub))
        l_lo = plane.chord_length + 2.0 * stub + 1e-4

        def f(L):
            return _solve_length(plane, stub, L, stiffness, segments)[0].lowest_point[1] - target

        l_hi = max(l_lo * 1.5, l_lo + 2.0 * value)
        n = 0
        while f(l_hi) > 0.0:
            l_hi *= 1.5
            n += 1
            if n > 40:
                raise pm.ParabolaError("Sag depth %.4f m is unreachable." % value)
        if f(l_lo) < 0.0:
            raise pm.ParabolaError(
                "Sag depth %.4f m is too small for these empties and fittings." % value)
        L = pm.brentq(f, l_lo, l_hi, xtol=1e-12, ftol=1e-10)
        path, stable = _solve_length(plane, stub, L, stiffness, segments)
    else:
        path, stable = _solve_length(plane, stub, value, stiffness, segments)
    if not stable:
        warnings.append("The hose shape is not a stable rest position (it could "
                        "snap into another shape). Change length or stiffness.")
    return path, warnings
