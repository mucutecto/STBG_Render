"""Version-specific helpers (Blender 3.6 LTS -> 5.x and later).

API differences handled here (reviewed 3.6 -> 5.x):

* 4.0  Principled BSDF v2: "Specular" -> "Specular IOR Level",
       "Subsurface" -> "Subsurface Weight", "Emission" -> "Emission Color", ...
       => sockets are always looked up by name with fallbacks.
* 4.0  Mesh.calc_normals() removed  => never called (mesh.update() is enough).
* 4.1  Mesh.use_auto_smooth / auto_smooth_angle removed; sharp edges and
       smooth faces are plain attributes that are always honoured.
       => <4.1: enable legacy auto smooth (angle 180 deg) so marked sharp edges
          split normals; >=4.1: face smooth flags + sharp edges are enough.
* 4.2  Extensions platform (blender_manifest.toml). bl_info is ignored there
       but still required for the legacy add-on installer (3.6 - 4.1).
* 5.0  Material.use_nodes deprecated (materials always have a node tree).
       => only touched through hasattr / try-except.

Everything else uses feature detection (hasattr / getattr / try-except).
"""

import math

import bpy

VERSION = tuple(bpy.app.version)
VERSION_STRING = getattr(bpy.app, "version_string", ".".join(str(v) for v in VERSION))

MIN_SUPPORTED = (3, 6, 0)
TESTED_VERSIONS = "3.6 LTS, 4.2 LTS, 5.2"   # informative, shown in the README
NEWEST_KNOWN = (5, 2, 99)

LOG_PREFIX = "[Parabola Tube]"


def log(msg):
    print("%s %s" % (LOG_PREFIX, msg))


def version_warning():
    """Return a compatibility warning string, or None."""
    if VERSION < MIN_SUPPORTED:
        return ("Blender %s is older than 3.6 LTS and is not supported; "
                "some features may fail." % VERSION_STRING)
    if VERSION > NEWEST_KNOWN:
        return ("Blender %s is newer than the newest version this add-on was "
                "checked against; running with feature detection." % VERSION_STRING)
    return None


# --------------------------------------------------------------------------
# Shading
# --------------------------------------------------------------------------
def apply_smooth_shading(mesh):
    """Make smooth face flags + sharp edges (written by bmesh) take effect."""
    if VERSION < (4, 1, 0) and hasattr(mesh, "use_auto_smooth"):
        # Legacy: sharp edges only split normals when auto smooth is on.
        # 180 deg => only the explicitly marked sharp edges (cap rims) split.
        mesh.use_auto_smooth = True
        if hasattr(mesh, "auto_smooth_angle"):
            mesh.auto_smooth_angle = math.pi
    # 4.1+: "sharp_face"/"sharp_edge" attributes are always respected, so the
    # flags written by bmesh are enough (equivalent to Shade Smooth + sharp
    # rims, without adding a "Smooth by Angle" modifier the user must manage).


# --------------------------------------------------------------------------
# Nodes / materials
# --------------------------------------------------------------------------
def find_socket(sockets, *names):
    """First socket whose name (or identifier) matches one of ``names``."""
    for name in names:
        sock = sockets.get(name) if hasattr(sockets, "get") else None
        if sock is not None:
            return sock
    for sock in sockets:
        if sock.name in names or getattr(sock, "identifier", None) in names:
            return sock
    return None


def set_socket_default(node, value, *names):
    """Set default_value on the first matching input; skip silently if absent."""
    sock = find_socket(node.inputs, *names)
    if sock is None or not hasattr(sock, "default_value"):
        return False
    try:
        sock.default_value = value
        return True
    except (TypeError, ValueError, AttributeError):
        return False


def ensure_node_tree(material):
    """Return the material's node tree, enabling nodes on versions that need it."""
    tree = getattr(material, "node_tree", None)
    if tree is None or not getattr(material, "use_nodes", True):
        if hasattr(material, "use_nodes"):
            try:
                material.use_nodes = True   # deprecated in 5.0, still harmless
            except (AttributeError, TypeError):
                pass
        tree = getattr(material, "node_tree", None)
    return tree


# --------------------------------------------------------------------------
# Scene / object helpers
# --------------------------------------------------------------------------
def get_depsgraph(scene):
    """Evaluated depsgraph for ``scene`` (works for non-active scenes too)."""
    ctx = bpy.context
    try:
        if getattr(ctx, "scene", None) == scene and getattr(ctx, "view_layer", None):
            return ctx.evaluated_depsgraph_get()
    except (AttributeError, RuntimeError):
        pass
    try:
        view_layer = scene.view_layers[0]
        return view_layer.depsgraph
    except (AttributeError, IndexError, RuntimeError):
        return None


def update_view_layer(scene):
    """Force evaluation so matrix_world of parented objects is up to date."""
    try:
        for vl in scene.view_layers:
            vl.update()
    except (AttributeError, RuntimeError):
        pass


def object_in_edit_mode(obj):
    return obj is not None and getattr(obj, "mode", "OBJECT") == 'EDIT'


def tag_redraw_all():
    """Redraw 3D viewports (so the panel shows fresh status after timers)."""
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for window in wm.windows:
        screen = window.screen
        if screen is None:
            continue
        for area in screen.areas:
            if area.type == 'VIEW_3D':
                area.tag_redraw()
