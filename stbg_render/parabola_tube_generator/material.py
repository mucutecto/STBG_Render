"""Default material "Parabola_Default" (Principled BSDF + optional checker)."""

import bpy

from . import compat
from .geometry import UV_NAME

MATERIAL_NAME = "Parabola_Default"
CHECKER_NODE = "Parabola_Checker"
UVMAP_NODE = "Parabola_UVMap"

BASE_COLOR = (0.8, 0.8, 0.8, 1.0)


def _find_node(tree, node_type):
    for node in tree.nodes:
        if node.type == node_type:
            return node
    return None


def _ensure_principled(tree, warnings):
    bsdf = _find_node(tree, 'BSDF_PRINCIPLED')
    if bsdf is not None:
        return bsdf
    try:
        bsdf = tree.nodes.new("ShaderNodeBsdfPrincipled")
    except RuntimeError:
        warnings.append("Could not create a Principled BSDF node.")
        return None
    bsdf.location = (0, 300)
    output = _find_node(tree, 'OUTPUT_MATERIAL')
    if output is None:
        output = tree.nodes.new("ShaderNodeOutputMaterial")
        output.location = (300, 300)
    out_bsdf = compat.find_socket(bsdf.outputs, "BSDF")
    in_surface = compat.find_socket(output.inputs, "Surface")
    if out_bsdf is not None and in_surface is not None:
        tree.links.new(out_bsdf, in_surface)
    return bsdf


def _set_defaults(bsdf):
    compat.set_socket_default(bsdf, BASE_COLOR, "Base Color", "Color")
    compat.set_socket_default(bsdf, 0.0, "Metallic")
    compat.set_socket_default(bsdf, 0.4, "Roughness")
    # 3.6/4.0: "Specular"; 4.0+ (Principled v2): "Specular IOR Level"
    compat.set_socket_default(bsdf, 0.5, "Specular IOR Level", "Specular")


def _remove_checker(tree, bsdf):
    for name in (CHECKER_NODE, UVMAP_NODE):
        node = tree.nodes.get(name)
        if node is not None:
            tree.nodes.remove(node)
    if bsdf is not None:
        base = compat.find_socket(bsdf.inputs, "Base Color", "Color")
        if base is not None:
            for link in list(base.links):
                tree.links.remove(link)


def _ensure_checker(tree, bsdf, scale, warnings):
    base = compat.find_socket(bsdf.inputs, "Base Color", "Color")
    if base is None:
        warnings.append("Principled BSDF has no Base Color input; checker skipped.")
        return
    checker = tree.nodes.get(CHECKER_NODE)
    if checker is None:
        checker = tree.nodes.new("ShaderNodeTexChecker")
        checker.name = checker.label = CHECKER_NODE
        checker.location = (bsdf.location.x - 300, bsdf.location.y)
    uvnode = tree.nodes.get(UVMAP_NODE)
    if uvnode is None:
        uvnode = tree.nodes.new("ShaderNodeUVMap")
        uvnode.name = uvnode.label = UVMAP_NODE
        uvnode.location = (checker.location.x - 220, checker.location.y)
    if hasattr(uvnode, "uv_map"):
        uvnode.uv_map = UV_NAME
    compat.set_socket_default(checker, scale, "Scale")
    compat.set_socket_default(checker, (0.9, 0.9, 0.9, 1.0), "Color1")
    compat.set_socket_default(checker, (0.1, 0.1, 0.1, 1.0), "Color2")

    uv_out = compat.find_socket(uvnode.outputs, "UV")
    vec_in = compat.find_socket(checker.inputs, "Vector")
    col_out = compat.find_socket(checker.outputs, "Color")
    if uv_out is not None and vec_in is not None:
        tree.links.new(uv_out, vec_in)
    if col_out is not None:
        tree.links.new(col_out, base)


def ensure_material(use_checker=False, checker_scale=20.0):
    """Create or reuse "Parabola_Default". Returns (material, warnings)."""
    warnings = []
    mat = bpy.data.materials.get(MATERIAL_NAME)
    created = mat is None
    if created:
        mat = bpy.data.materials.new(MATERIAL_NAME)
    tree = compat.ensure_node_tree(mat)
    if tree is None:
        warnings.append("Material node tree unavailable; using viewport color only.")
        return mat, warnings
    bsdf = _ensure_principled(tree, warnings)
    if bsdf is None:
        return mat, warnings
    if created:
        _set_defaults(bsdf)
        try:
            mat.diffuse_color = BASE_COLOR
        except (AttributeError, TypeError, ValueError):
            pass
    if use_checker:
        _ensure_checker(tree, bsdf, checker_scale, warnings)
    elif tree.nodes.get(CHECKER_NODE) is not None:
        _remove_checker(tree, bsdf)
        compat.set_socket_default(bsdf, BASE_COLOR, "Base Color", "Color")
    return mat, warnings


def find_scene_material(name):
    """The material 'name' of this file, else one whose name starts with it
    ('Steinberg_Flat.001'), else None."""
    name = (name or "").strip()
    if not name:
        return None
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = next((m for m in bpy.data.materials if m.name.startswith(name)), None)
    return mat


def assign_material(obj, mat):
    """Put ``mat`` in the first material slot of the object's mesh."""
    mats = obj.data.materials
    if len(mats) == 0:
        mats.append(mat)
    elif mats[0] != mat:
        mats[0] = mat
