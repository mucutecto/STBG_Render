"""Scene settings (bpy.types.Scene.parabola_tube)."""

import bpy
from bpy.props import StringProperty, BoolProperty, EnumProperty, FloatProperty, IntProperty
from bpy.types import PropertyGroup

from . import core, handlers


def _scene_of(self, context):
    scene = getattr(self, "id_data", None)
    if isinstance(scene, bpy.types.Scene):
        return scene
    return getattr(context, "scene", None)


def _on_change(self, context):
    """Any setting changed: rebuild if live update is on."""
    scene = _scene_of(self, context)
    if scene is not None and self.live_update:
        handlers.schedule(scene.name)


def _on_live(self, context):
    scene = _scene_of(self, context)
    if scene is not None and self.live_update:
        handlers.schedule(scene.name, force=True)


def _on_plane(self, context):
    scene = _scene_of(self, context)
    if scene is None:
        return
    if self.live_update:
        handlers.schedule(scene.name, force=True)
    elif not self.show_plane:
        core.remove_object(bpy.data.objects.get(core.PLANE_NAME))
    elif bpy.data.objects.get(core.TUBE_NAME) is not None:
        core.generate_from_scene(scene)


class PTG_Settings(PropertyGroup):
    curve_model: EnumProperty(
        name="Curve model",
        items=(
            ('HOSE', "Shower hose",
             "Physical model: flexible hose with stiffness and weight, clamped "
             "vertically by the straight end fittings (natural shape, round bottom)"),
            ('PARABOLA', "Parabola",
             "Geometric model: parabola with optional bends and bottom roundness"),
        ),
        default='HOSE',
        update=_on_change,
    )
    stiffness: FloatProperty(
        name="Stiffness",
        description=("Bending length of the hose (B/w)^(1/3). Small = limp, hangs "
                     "like a chain with tighter bends; large = stiff, wide round "
                     "bottom and long gradual transitions. Typical shower hose 0.15-0.25 m"),
        default=0.2, min=0.02, soft_max=1.0, step=1, precision=3,
        unit='LENGTH', update=_on_change,
    )
    length_mode: EnumProperty(
        name="Length mode",
        items=(
            ('ARC_LENGTH', "Arc length",
             "Total length measured along the curve"),
            ('SAG_DEPTH', "Sag depth",
             "How far the lowest point drops below the lower empty"),
        ),
        default='ARC_LENGTH',
        update=_on_change,
    )
    length: FloatProperty(
        name="Curve length",
        description="Arc length of the curve, or sag depth in Sag depth mode (metres)",
        default=1.5, min=0.01, soft_max=50.0, step=1, precision=4,
        unit='LENGTH', update=_on_change,
    )
    stub_length: FloatProperty(
        name="Straight fitting",
        description=("Straight vertical segment leaving each empty before the "
                     "curve starts (the rigid hose nut / ferrule)"),
        default=0.05, min=0.0, soft_max=1.0, step=0.1, precision=4,
        unit='LENGTH', update=_on_change,
    )
    bend_radius: FloatProperty(
        name="Bend radius",
        description=("Radius of the smooth bend joining each vertical stub to the "
                     "parabola (keep it larger than the tube radius)"),
        default=0.05, min=0.001, soft_max=1.0, step=0.1, precision=4,
        unit='LENGTH', update=_on_change,
    )
    roundness: FloatProperty(
        name="Bottom roundness",
        description=("Shape of the bottom of the curve. 0 = pure parabola; "
                     "positive = flatter, rounder U bottom (1 = flat); "
                     "negative = tighter, V-like bottom. The total length is kept"),
        default=0.0, min=-1.0, max=1.0, step=5, precision=2,
        subtype='FACTOR', update=_on_change,
    )
    diameter: FloatProperty(
        name="Tube diameter", default=0.05, min=0.0001, soft_max=1.0,
        step=0.1, precision=4, unit='LENGTH', update=_on_change,
    )
    segments: IntProperty(
        name="Segments",
        description=("Segments of the PARABOLA, evenly spaced by arc length "
                     "(stubs and bends get extra segments with similar spacing)"),
        default=64, min=2, max=4096, update=_on_change,
    )
    sides: IntProperty(
        name="Sides", description="Vertices around the tube",
        default=16, min=3, max=256, update=_on_change,
    )
    caps: BoolProperty(name="End caps", default=False, update=_on_change)
    normalize_uv: BoolProperty(
        name="Normalize UVs to 0-1",
        description="Off: 1 UV unit = 1 metre (tiling textures keep real size)",
        default=False, update=_on_change,
    )
    use_default_material: BoolProperty(
        name="Material", description="Assign a material to the tube",
        default=True, update=_on_change,
    )
    material_name: StringProperty(
        name="Hose Material",
        description="Material of the scene given to the tube (the Steinberg base "
                    "material). If it is not in the scene, 'Parabola_Default' is used",
        default="Steinberg_Flat", update=_on_change,
    )
    use_checker: BoolProperty(
        name="Checker texture", description="Connect a checker to verify the UVs",
        default=False, update=_on_change,
    )
    checker_scale: FloatProperty(
        name="Checker scale", description="Checker squares per UV unit",
        default=20.0, min=0.01, soft_max=200.0, update=_on_change,
    )
    live_update: BoolProperty(
        name="Live update",
        description="Regenerate automatically when S_01, S_02 or a setting changes",
        default=False, update=_on_live,
    )
    show_plane: BoolProperty(
        name="Show plane",
        description="Show a wireframe helper of the horizontal projecting plane",
        default=False, update=_on_plane,
    )
    avoid_collisions: BoolProperty(
        name="Avoid collisions",
        description=("Check the convex hulls of nearby objects; on collision, "
                     "search the nearest longer value up to the max extension"),
        default=True, update=_on_change,
    )
    collision_radius: FloatProperty(
        name="Search radius",
        description="Only objects within this distance of the curve are checked",
        default=1.0, min=0.0, soft_max=10.0, unit='LENGTH', update=_on_change,
    )
    collision_clearance: FloatProperty(
        name="Clearance", description="Extra gap kept between tube surface and obstacles",
        default=0.0, min=0.0, soft_max=0.5, precision=4, unit='LENGTH', update=_on_change,
    )
    max_extension: FloatProperty(
        name="Max extension",
        description="Maximum increase of the length (or sag) allowed to avoid a collision",
        default=15.0, min=0.0, max=100.0, subtype='PERCENTAGE', update=_on_change,
    )


classes = (PTG_Settings,)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.parabola_tube = bpy.props.PointerProperty(type=PTG_Settings)


def unregister():
    if hasattr(bpy.types.Scene, "parabola_tube"):
        del bpy.types.Scene.parabola_tube
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
