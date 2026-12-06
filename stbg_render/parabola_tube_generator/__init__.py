"""Schlauch tab: Parabola Tube Generator.

Builds a tube along an upward-opening parabola (or a physical shower-hose
curve) between two empties named S_01 and S_02, lying in the vertical plane
through both empties, with exact arc length, regular UVs and optional
collision avoidance. The maths lives in parabola_math.py / hose.py and is
checked by selftest.py (Diagnostics > Run Self-Test).
"""

# Support "Reload Scripts" (F3 > Reload Scripts) during development.
if "bpy" in locals():
    import importlib
    for _mod in (compat, parabola_math, hose, geometry, material, collision, core,  # noqa: F821
                 handlers, properties, operators, ui, selftest):              # noqa: F821
        importlib.reload(_mod)

import bpy  # noqa: E402

from . import (  # noqa: E402
    collision, compat, core, geometry, handlers, hose, material, operators,
    parabola_math, properties, selftest, ui,
)

_modules = (properties, operators, ui, handlers)


def register():
    for mod in _modules:
        mod.register()
    msg = "registered on Blender %s" % compat.VERSION_STRING
    warn = compat.version_warning()
    if warn:
        msg += " - WARNING: " + warn
    compat.log(msg)


def unregister():
    for mod in reversed(_modules):
        try:
            mod.unregister()
        except (RuntimeError, ValueError) as exc:   # keep unregistering the rest
            compat.log("unregister %s: %s" % (mod.__name__, exc))
