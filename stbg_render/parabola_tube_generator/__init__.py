"""Parabola Tube Generator.

Builds a tube along an upward-opening parabola between two empties named
S_01 and S_02, lying in their horizontal projecting plane (the vertical plane
through both empties), with exact arc length, regular UVs and optional
collision avoidance.

Packaging: ``bl_info`` lets Blender 3.6 - 4.1 install this as a legacy add-on.
``blender_manifest.toml`` lets Blender 4.2+ install the same zip as an
Extension (bl_info is then ignored).
"""

bl_info = {
    "name": "Parabola Tube Generator",
    "author": "Parabola Tube Generator contributors",
    "version": (1, 3, 0),
    "blender": (3, 6, 0),
    "location": "3D Viewport > Sidebar (N) > Parabola",
    "description": "Shower hose (physical) or parabola tube between empties S_01 and S_02 with "
                   "exact arc length, clean UVs and collision avoidance",
    "category": "Add Mesh",
    "doc_url": "",
    "tracker_url": "",
}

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
