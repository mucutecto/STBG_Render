# Parabola Tube Generator

A Blender add-on that builds a **shower hose** hanging between two empties named **`S_01`** and **`S_02`**. By default the shape comes from a physical model of a flexible hose. A geometric parabola model is also available. You can give the hose an exact total length or a sag depth. The UVs are regular, and the hose can avoid nearby objects.

---

## Installation

The release zip is `dist/parabola_tube_generator-<version>.zip`. Don't unzip it. It installs both ways:

| Blender | How to install |
|---|---|
| **3.6 LTS – 4.1** (legacy add-on) | *Edit > Preferences > Add-ons > Install…* → pick the zip → enable **Parabola Tube Generator**. |
| **4.2 and newer** (Extension) | Drag and drop the zip onto the Blender window, **or** *Edit > Preferences > Get Extensions > ▾ (top right) > Install from Disk…* → pick the zip. |

In 4.2 and newer you can also use *Install legacy Add-on* if you prefer, since the zip carries a classic `bl_info`.

After you enable it, open the **3D Viewport**, press **N**, and go to the **Parabola** tab.

To rebuild the zip from source, run `python build.py`.

### Versions tested

| Version | Status |
|---|---|
| 5.2.5 LTS (Windows 11) | v1.3.0 full self-test run headless: **all checks pass**. The extension manifest was validated with `blender --command extension validate`. |
| 3.6 LTS – 5.1 | Not run yet. Handled through the API review and feature detection in `compat.py`. |

The panel shows the Blender version it detected. On a version older than 3.6, or newer than the newest version checked, the panel and the console show a compatibility warning.

---

## Inputs: `S_01` and `S_02`

- Create two **Empty** objects, named exactly **`S_01`** (start) and **`S_02`** (end).
- The add-on uses their **world-space** positions (`matrix_world.translation`), so **parented empties work**.
- If either empty is missing, or isn't an Empty, the panel shows an error and nothing is built.
- If both empties have the **same XY position** (one is directly above the other), the plane of the curve isn't defined, so you get an error.
- The panel shows the **straight-line distance** between the empties. In arc-length mode, the length must be **greater** than this distance.

## Plane of the curve (horizontal projecting plane)

The curve lies entirely in the **horizontal projecting plane** through `S_01` and `S_02`. This is the vertical plane (perpendicular to world XY) that contains both empties:

```
origin  = S_01
u       = normalize((S_02 - S_01) projected onto XY)    horizontal direction
w       = world Z                                        vertical direction
n       = u × w                                          plane normal (horizontal)
```

- In **Top** orthographic view, the whole tube collapses onto the straight segment between the two empties.
- Every centerline point satisfies `dot(P − S_01, n) = 0` within **0.001 mm**. The code checks this before it builds any geometry, and the self-test measures it again.
- **Show plane** adds a wireframe helper object, `Parabola_ProjectingPlane`. It can't be selected and isn't rendered.

## Curve model

Choose the model in the panel with **Curve model**:

| Model | What it is | Use it when |
|---|---|---|
| **Shower hose** (default) | A physical model: a flexible hose with bending stiffness and weight, clamped **vertically** by the straight end fittings. | You want a realistic hose. The transitions out of the fittings are gradual and the bottom is naturally round, even for long hoses between close empties. |
| **Parabola** | A geometric model: a parabola, with optional vertical stubs, circular bends and bottom roundness. | You need a strict parabola. |

### Shower hose (physical model)

A parabola only *describes* the look of a hanging hose. A real hose is a flexible rod. At rest it minimises

```
E = B/2 · ∫ κ² ds  +  w · ∫ z ds        (bending + gravity)
```

with an exact length, its end positions fixed, and its ends clamped vertically: down out of `S_01`, and up into `S_02`. This is a discrete **heavy elastica**. The hose is split into `Segments` equal segments (default **64**). The add-on solves for the segment angles with Newton's method on the constrained (KKT) system, starting from a parabola of the same length. It checks the result for convergence, end-point closure (better than 1e-9 m) and stability (a real minimum, not an unstable equilibrium).

- **Stiffness** (default **0.2 m**) is the hose's *bending length* `(B/w)^(1/3)`.
  - **Small:** the hose is limp, hangs more like a chain, and bends tighter.
  - **Large:** the hose is stiff, with a wide round bottom and long, gentle transitions.
  - **Typical shower hose:** 0.15–0.25 m.
  - **Close empties with a long hose:** the hose forms a natural teardrop loop instead of pinching into a V.
- **Straight fitting** (default **0.05 m**) is the rigid nut/ferrule at each end. It is perfectly vertical, and the hose's curvature grows **continuously** out of it, so there is no elbow.
- **Length:** the total is exact, since all segments have the same length.
- **Solve time:** about 2 ms.
- **Warnings:** the panel shows the bottom bend radius and the tightest bend radius. You get a warning if the tightest bend is smaller than the tube radius, or if the two sides of the loop touch. To fix either, increase **Stiffness**.
- **Minimum length:** straight distance + 2 × fitting.
- **Minimum sag:** the fitting length.

## The parabola model

In plane coordinates (x along `u`, z = world height), the curve is:

```
z(x) = a·x² + b·x + c,   a > 0,   z(0) = z(S_01),   z(d) = z(S_02)
P(x) = S_01_xy + x·u + z(x)·Z
```

Here `d` is the horizontal distance between the empties. The endpoints match `S_01` and `S_02` exactly (error < 0.01 mm).

### Vertical stubs and bends

By default, the tube doesn't start the parabola right at the empties. It goes like this:

```
S_01 ─ vertical stub (5 cm, straight down) ─ bend (radius R) ─ PARABOLA ─ bend ─ vertical stub (5 cm, straight up) ─ S_02
```

A parabola can never be vertical, so a bend is needed to join each vertical stub to it smoothly. Each bend is a circular arc of radius **R** (default 5 cm). The arc is tangent to the stub and to the parabola, so the whole centerline has **no kinks**. The self-test checks that the tangent jump at every junction is 0.

- **Vertical stub** (default 0.05 m). Set it to 0 to start the parabola directly at the empties, as in version 1.0.
- **Bend radius** (default 0.05 m). Keep it larger than the tube radius.

The solver finds the parabola `a` so that the parabola stays tangent to both bends. This uses nested 1-D Brent solves and takes about 5 ms per solve.

### Bottom roundness

The **Bottom roundness** slider (−1 to +1, default 0) changes the shape of the bottom of the curve **without changing the length**. The solver re-fits the depth so the total length stays exact. The curve stays tangent to the bends and inside the projecting plane.

The curve becomes `z = zv + a·f(x − xv)`, with a symmetric convex profile `f` (`s` = half the horizontal span):

| Roundness | Profile f(u) | Bottom |
|---|---|---|
| 0 | `u²` | Pure parabola. Uses the exact closed-form solver. |
| > 0 | `(1−r)·u² + r·u⁴/s²` | Flatter, rounder **U**. At +1 the bottom curvature is 0. |
| < 0 | `(1−w)·u² + w·s·(√(u²+c²) − c)`, `w = 0.75·\|r\|`, `c = 0.15·s` | Tighter, more **V**-like. |

For any value other than 0, the arc length is computed with Gauss-Legendre quadrature and a cumulative table. It is still accurate to better than 1e-7 mm. The panel shows the resulting **bottom bend radius**.

If you'd rather keep the **depth** fixed and let the length change, use roundness together with **Sag depth** mode.

### Length modes

| Mode | What the value means | How it is solved |
|---|---|---|
| **Arc length** (default) | **Total** tube length from `S_01` to `S_02`, stubs and bends included. | Closed-form arc lengths for each piece. The total length grows strictly with `a` and is solved to better than 1e-6 mm (the requirement is 0.1 mm). |
| **Sag depth** | How far the lowest point hangs below the **lower** empty. | With no stubs, closed form `a = ((√(z1−zv) + √(z2−zv)) / d)²`. With stubs, it is solved numerically. |

### Minimum length rule

| | Arc-length mode: minimum length | Sag mode: minimum sag |
|---|---|---|
| No stubs | Straight-line distance `\|S_02 − S_01\|` | 0 |
| With stubs `h` and bends `R` | `2h + π·R + √((d − 2R)² + (z2 − z1)²)` | `h + R` |

The value must be **strictly greater** than the minimum. If it isn't, you get an error showing the minimum, and no geometry is created. The panel shows the current minimum live. The horizontal distance between the empties must also be greater than 2·R. The preset buttons **1 m / 1.5 m / 2 m** set the value directly.

## Collision avoidance

This is on by default. Before the tube is built, the add-on does the following:

1. It collects visible mesh-like objects (mesh, curve, surface, metaball, text) whose bounding box is within the **Search radius** of the curve (default **1 m**).
2. It approximates each one by the **convex hull** of its evaluated mesh, with modifiers applied. Hulls are cached and only rebuilt when the object's geometry changes. Moving an object only re-transforms the cached hull.
3. It checks the centerline densely (about every 1 cm). A point collides when it is closer to a hull than *tube radius + Clearance*.
4. **The empties usually sit inside the parts the tube connects.** If `S_01` or `S_02` is inside or touching an object, the stretch of curve that leaves that object from the empty doesn't count. Only contacts *outside* the empties count as collisions.
5. When it finds a collision, it reports it. Then it looks for the **nearest longer value** (arc length or sag), up to **Max extension** (default **+15 %**), that is collision free. It scans the range and refines the result to 0.5 mm. The panel shows the adjusted value. Your own setting isn't changed.
6. If no value up to +15 % is collision free, you get an **error** and no geometry is created.

A longer curve hangs deeper. This clears obstacles **above** the curve (between the curve and the straight line), but can't clear obstacles **below** it. The convex hull is a conservative approximation: concave shapes count as filled in.

## The tube

- **The curve always gets exactly `Segments` segments** (default **64**), evenly spaced by arc length. In the hose model these are the hose's own equal segments. In the parabola model, the stubs and bends get *extra* segments with about the same spacing (each bend at least 8). The end fittings get a few extra segments in both models.
- V is the true distance along the curve, so the UVs aren't stretched.
- The rings use a fixed frame: tangent `T`, binormal `n` (the plane normal), and `N = n × T`. The tube never twists, and it is symmetric about the plane.
- **Sides** defaults to 16 around the tube. Radius = diameter / 2.
- The sides are shaded smooth. **End caps** are optional and flat, with sharp rims.
- The object is named `Parabola_S01_S02`, with its origin at `S_01`. Updating rewrites the mesh of that same object; no new object is created.
- If the tube radius is larger than the tightest bend of the curve, you get a warning that the tube will intersect itself.

### UV map (`UVMap`)

- **V** = distance along the curve (0 at `S_01`, total length at `S_02`).
- **U** = position around the tube (0 to 2π·r). There is one straight seam along the top (+N), where it is easy to hide.
- By default, 1 UV unit = 1 metre, so tiling textures keep their real size. **Normalize UVs to 0–1** puts the tube in the 0–1 square instead.
- Caps get their own planar islands, placed to the right of the tube's island.

### Default material

`Parabola_Default` uses a Principled BSDF. It is created once and reused after that. Socket names are looked up with fallbacks: "Specular" in versions before 4.0, "Specular IOR Level" from 4.0 on. **Checker texture** connects a Checker node through the `UVMap` so you can check for stretching.

## Live update

When **Live update** is on, the tube rebuilds automatically whenever `S_01` or `S_02` moves or a setting changes. With collision avoidance on, it also rebuilds when a nearby object moves or is edited. Rebuilds run from a timer, at most every 60 ms, with a final rebuild at the end of a drag. They never run inside the depsgraph handler, so dragging an empty stays smooth.

Live rebuilds aren't separate undo steps. **Generate / Update** is undoable. The handler is removed when the add-on is disabled.

## Apply (make static)

**Apply (make static)** renames the tube to `Parabola_S01_S02_static`, turns live update off, and removes the helper plane. The next **Generate** creates a new tube, and the frozen one is never touched again.

## Self-test

You can run the self-test from *Parabola tab > Diagnostics > Run Self-Test*, from the Python console with `bpy.ops.parabola_tube.self_test()`, or headless:

```
blender -b --python-expr "import bpy; bpy.ops.parabola_tube.self_test()"
```

It builds tubes of **1 m, 1.5 m and 2 m** between test empties at different heights and orientations, including a parented, rotated case. The tubes go in a separate scene called `Parabola_SelfTest`. For each tube, it prints:

- the **measured arc length vs the requested value**, measured independently with 5-point Gauss-Legendre integration
- the **endpoint error**, measured on the generated mesh
- the **maximum distance of the centerline from the projecting plane**, both in double precision and as read back from the mesh
- how far the stubs deviate from **vertical**
- the **tangent jump at the bends** (it must be 0)

It also tests the following:

- the same lengths and orientations with **both models**. For the hose it also checks the following:
  - the curve has exactly 64 segments
  - the curvature changes smoothly out of the fittings: the turn at the fitting divided by the turn at the next segment must be ≤ 1.5, and ≈ 1 means no elbow
  - the tightest bend is wider than the tube radius
- two shower-hose scenarios, 0.75 m and 0.17 m apart. Neither may produce a warning, a pinched bottom or touching sides.
- the parabola model without stubs
- bottom roundness from −1 to +0.9: the length stays exact, there are no kinks, and the bottom radius grows with roundness
- sag mode
- rejection of a length that is too short
- rejection of vertically aligned empties
- empties inside "flange" boxes
- an obstacle that is avoided by lengthening the curve
- an obstacle that can't be avoided within +15 %

## Code layout

| Module | Contents |
|---|---|
| `parabola_math.py` | The projecting plane, the parabola and shaped-curve models, the arc-length and sag solvers, arc-length sampling, and the checks. Pure Python, no `bpy`. |
| `hose.py` | The physical shower-hose model: a discrete heavy elastica and its Newton/KKT solver (numpy). |
| `geometry.py` | The bmesh tube, the UVs and seam, the caps, and the plane helper. |
| `collision.py` | Convex hulls, the cache, and point-vs-hull tests (numpy). |
| `material.py` | `Parabola_Default` and the checker. |
| `core.py` | Validation, solving with collision search, object handling, and status. |
| `handlers.py` | The depsgraph handler and the throttled live-update timer. |
| `compat.py` | Version detection and helpers specific to each Blender version. |
| `properties.py`, `operators.py`, `ui.py` | Settings, operators, and the sidebar panel. |
| `selftest.py` | The self-test. |
