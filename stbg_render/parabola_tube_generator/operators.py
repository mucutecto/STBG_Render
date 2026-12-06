"""Operators: Generate / Update, Apply (make static), length presets, self-test."""

import traceback

import bpy
from bpy.props import FloatProperty
from bpy.types import Operator

from . import compat, core, handlers


def _report_result(op, result):
    for level, text in result.messages:
        op.report({level}, text)


class PTG_OT_generate(Operator):
    bl_idname = "parabola_tube.generate"
    bl_label = "Generate / Update"
    bl_description = "Build or rebuild the parabola tube between S_01 and S_02"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            result = core.generate_from_scene(context.scene,
                                              getattr(context, "collection", None))
        except Exception as exc:
            traceback.print_exc()
            self.report({'ERROR'}, "Unexpected error: %s" % exc)
            return {'CANCELLED'}
        handlers.mark_generated(context.scene)
        _report_result(self, result)
        return {'FINISHED'} if result.ok else {'CANCELLED'}


class PTG_OT_apply_static(Operator):
    bl_idname = "parabola_tube.apply_static"
    bl_label = "Apply (make static)"
    bl_description = ("Freeze the current tube as a normal mesh object; it will no "
                      "longer be updated")
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        result = core.apply_static(context.scene)
        _report_result(self, result)
        return {'FINISHED'} if result.ok else {'CANCELLED'}


class PTG_OT_set_length(Operator):
    bl_idname = "parabola_tube.set_length"
    bl_label = "Set Length"
    bl_description = "Set the curve length to a preset value"
    bl_options = {'REGISTER', 'UNDO'}

    value: FloatProperty(name="Value", default=1.5, min=0.01, unit='LENGTH')

    def execute(self, context):
        context.scene.parabola_tube.length = self.value
        return {'FINISHED'}


class PTG_OT_self_test(Operator):
    bl_idname = "parabola_tube.self_test"
    bl_label = "Run Self-Test"
    bl_description = ("Generate 1 m / 1.5 m / 2 m test tubes in a 'Parabola_SelfTest' "
                      "scene and print the measured errors to the system console")
    bl_options = {'REGISTER'}

    def execute(self, context):
        from . import selftest
        try:
            passed, _lines = selftest.run()
        except Exception as exc:
            traceback.print_exc()
            self.report({'ERROR'}, "Self-test crashed: %s" % exc)
            return {'CANCELLED'}
        if passed:
            self.report({'INFO'}, "Self-test PASSED (details in the system console).")
        else:
            self.report({'ERROR'}, "Self-test FAILED (details in the system console).")
        return {'FINISHED'}


classes = (PTG_OT_generate, PTG_OT_apply_static, PTG_OT_set_length, PTG_OT_self_test)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
