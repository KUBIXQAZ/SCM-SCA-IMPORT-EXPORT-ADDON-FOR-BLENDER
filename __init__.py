bl_info = {
    'name': 'Supreme Commander Tools (SCM / SCA)',
    'author': 'Combined from Solstice245/scstudio and the Supcom Importer/Exporter (dan, Brent, Oygron)',
    'version': (2, 0, 0),
    'blender': (5, 0, 0),
    'location': 'File > Import / Export, Properties > Armature Data > Supreme Commander',
    'description': 'Import and export Supreme Commander models (.scm) and animations (.sca)',
    'category': 'Import-Export',
}

if 'bpy' in locals():
    import importlib
    for _m in ('sc_io', 'sc_math', 'sc_mat', 'sc_import', 'sc_export'):
        if _m in locals():
            importlib.reload(locals()[_m])

import os
import bpy
from bpy.props import (BoolProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty,
                       PointerProperty, StringProperty)
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import sc_io, sc_math, sc_mat, sc_import, sc_export


# ---------------------------------------------------------------------------
# Animation list
# ---------------------------------------------------------------------------
class SCAnimation(bpy.types.PropertyGroup):
    name: StringProperty(name='Name')
    action: PointerProperty(type=bpy.types.Action)
    frame_start: IntProperty(name='Start Frame', default=0)
    frame_end: IntProperty(name='End Frame', default=30)


def _anim_index_update(self, context):
    ob = self
    idx = ob.sc_animations_index
    if idx < 0 or idx >= len(ob.sc_animations):
        if ob.animation_data:
            sc_import.assign_action(ob, None)
        for pb in ob.pose.bones:
            pb.location = (0.0, 0.0, 0.0)
            pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        return
    anim = ob.sc_animations[idx]
    if anim.action is None:
        return
    sc_import.assign_action(ob, anim.action)
    scene = context.scene
    scene.frame_start = anim.frame_start
    scene.frame_end = max(anim.frame_end, anim.frame_start)
    scene.frame_current = anim.frame_start


class SC_UL_animations(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index):
        layout.prop(item, 'name', text='', emboss=False, icon='ACTION')


# ---------------------------------------------------------------------------
# Operators
# ---------------------------------------------------------------------------
class SC_OT_import_scm(bpy.types.Operator, ImportHelper):
    """Import a Supreme Commander model (.scm)"""
    bl_idname = 'sc.import_scm'
    bl_label = 'Import SCM'
    bl_options = {'UNDO'}

    filename_ext = '.scm'
    filter_glob: StringProperty(default='*.scm', options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN'})

    generate_materials: BoolProperty(
        name='Generate Materials', default=True,
        description='Create materials from the textures next to the model (reads <unit>_unit.bp when present)')
    weld_vertices: BoolProperty(
        name='Weld Vertices', default=True,
        description='Merge SupCom\'s duplicated vertices (same position and same bone) so the mesh is editable')
    bone_length: FloatProperty(name='Bone Length', default=0.1, min=0.001, soft_max=2.0,
                               description='Display length of the imported bones')

    def execute(self, context):
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        paths = [os.path.join(self.directory, f.name) for f in self.files] or [self.filepath]
        done = 0
        for path in paths:
            try:
                sc_import.scm(context, path, self.generate_materials, self.bone_length, self.weld_vertices)
                done += 1
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self.report({'ERROR'}, '%s: %s' % (os.path.basename(path), exc))
        return {'FINISHED'} if done else {'CANCELLED'}


class SC_OT_import_sca(bpy.types.Operator, ImportHelper):
    """Import Supreme Commander animations (.sca) onto the active armature"""
    bl_idname = 'sc.import_sca'
    bl_label = 'Import SCA'
    bl_options = {'UNDO'}

    filename_ext = '.sca'
    filter_glob: StringProperty(default='*.sca', options={'HIDDEN'})
    files: CollectionProperty(type=bpy.types.OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH', options={'HIDDEN'})

    set_fps: BoolProperty(name='Set Scene to 30 FPS', default=True,
                          description='SupCom animations are timed for 30 frames per second')
    root_mode: EnumProperty(
        name='Root Bone', default='AUTO',
        items=(('AUTO', 'Auto-detect', 'Detect whether the animation was made for a root bone at the model origin'),
               ('NORMAL', 'Normal', 'Root and children follow the model\'s own bone positions'),
               ('ORIGIN', 'Origin-relative', 'Root is a model-space delta; its children are relative to the origin')),
        description='How the root bone of the animation relates to the model')

    @classmethod
    def poll(cls, context):
        return sc_import.find_target_armature(context) is not None

    def execute(self, context):
        arm_ob = sc_import.find_target_armature(context)
        if arm_ob is None:
            self.report({'ERROR'}, 'Select the armature the animation belongs to')
            return {'CANCELLED'}
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        paths = [os.path.join(self.directory, f.name) for f in self.files] or [self.filepath]
        done = 0
        for path in paths:
            try:
                _action, skipped = sc_import.import_sca(context, arm_ob, path, self.set_fps, self.root_mode)
                done += 1
                if skipped:
                    self.report({'WARNING'}, '%s: %d bone(s) not found in the armature (%s)' % (
                        os.path.basename(path), len(skipped), ', '.join(skipped[:5])))
            except Exception as exc:
                import traceback
                traceback.print_exc()
                self.report({'ERROR'}, '%s: %s' % (os.path.basename(path), exc))
        return {'FINISHED'} if done else {'CANCELLED'}


class SC_OT_export_scm(bpy.types.Operator, ExportHelper):
    """Export the active armature and its child meshes as a Supreme Commander model (.scm)"""
    bl_idname = 'sc.export_scm'
    bl_label = 'Export SCM'

    filename_ext = '.scm'
    filter_glob: StringProperty(default='*.scm', options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return sc_export.find_armature(context) is not None

    def invoke(self, context, event):
        arm_ob = sc_export.find_armature(context)
        if arm_ob is not None and not self.filepath:
            self.filepath = arm_ob.name + '.scm'
        return super().invoke(context, event)

    def execute(self, context):
        arm_ob = sc_export.find_armature(context)
        if arm_ob is None:
            self.report({'ERROR'}, 'Select an armature')
            return {'CANCELLED'}
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            bones, verts, tris = sc_export.export_scm(context, arm_ob, self.filepath, self.report)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, 'Exported %d bones, %d vertices, %d triangles' % (bones, verts, tris))
        return {'FINISHED'}


class SC_OT_export_sca(bpy.types.Operator, ExportHelper):
    """Export the armature's active action as a Supreme Commander animation (.sca)"""
    bl_idname = 'sc.export_sca'
    bl_label = 'Export SCA'

    filename_ext = '.sca'
    filter_glob: StringProperty(default='*.sca', options={'HIDDEN'})
    use_scene_range: BoolProperty(name='Use Scene Frame Range', default=False,
                                  description='Export the scene range instead of the range of the action')
    origin_relative_root: BoolProperty(
        name='Origin-relative Root', default=False,
        description='Write the root as a model-space delta with children relative to the origin '
                    '(use for animations imported with that mode)')

    @classmethod
    def poll(cls, context):
        ob = sc_export.find_armature(context)
        return ob is not None and ob.animation_data is not None and ob.animation_data.action is not None

    def invoke(self, context, event):
        ob = sc_export.find_armature(context)
        if ob is not None and ob.animation_data and ob.animation_data.action and not self.filepath:
            self.filepath = ob.animation_data.action.name + '.sca'
        return super().invoke(context, event)

    def execute(self, context):
        arm_ob = sc_export.find_armature(context)
        action = arm_ob.animation_data.action if arm_ob and arm_ob.animation_data else None
        if action is None:
            self.report({'ERROR'}, 'The armature has no active action')
            return {'CANCELLED'}
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        try:
            bones, frames = sc_export.export_sca(context, arm_ob, action, self.filepath, self.use_scene_range,
                                              self.origin_relative_root)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, 'Exported %d bones, %d frames' % (bones, frames))
        return {'FINISHED'}


class SC_OT_anim_remove(bpy.types.Operator):
    """Remove the active animation from the list"""
    bl_idname = 'sc.anim_remove'
    bl_label = 'Remove Animation'
    bl_options = {'UNDO'}

    @classmethod
    def poll(cls, context):
        ob = context.object
        return ob is not None and 0 <= ob.sc_animations_index < len(ob.sc_animations)

    def execute(self, context):
        ob = context.object
        idx = ob.sc_animations_index
        action = ob.sc_animations[idx].action
        ob.sc_animations_index = -1
        ob.sc_animations.remove(idx)
        if action is not None:
            action.use_fake_user = False
        return {'FINISHED'}


class SC_OT_real_scale(bpy.types.Operator):
    """Scale the armature (and its meshes) by the blueprint's UniformScale"""
    bl_idname = 'sc.real_scale'
    bl_label = 'Scale to Real Size'
    bl_options = {'UNDO'}

    reset: BoolProperty(default=False, options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == 'ARMATURE'

    def execute(self, context):
        ob = context.object
        factor = 1.0 if self.reset else ob.sc_uniform_scale
        if factor <= 0.0:
            self.report({'ERROR'}, 'Set a valid UniformScale first')
            return {'CANCELLED'}
        # Scaling the object (not the data) keeps exports unchanged: the exporter
        # works in armature space, so this scale cancels out.
        ob.scale = (factor, factor, factor)
        return {'FINISHED'}


class SC_OT_anim_rest(bpy.types.Operator):
    """Show the rest pose (deselect the active animation)"""
    bl_idname = 'sc.anim_rest'
    bl_label = 'Rest Pose'

    def execute(self, context):
        context.object.sc_animations_index = -1
        return {'FINISHED'}


class SC_PT_animations(bpy.types.Panel):
    bl_label = 'Supreme Commander'
    bl_idname = 'DATA_PT_supcom'
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = 'data'

    @classmethod
    def poll(cls, context):
        return context.object is not None and context.object.type == 'ARMATURE'

    def draw(self, context):
        ob = context.object
        layout = self.layout

        box = layout.box()
        box.prop(ob, 'sc_uniform_scale', text='UniformScale')
        row = box.row(align=True)
        row.operator('sc.real_scale', icon='FULLSCREEN_ENTER')
        row.operator('sc.real_scale', text='Reset', icon='LOOP_BACK').reset = True

        layout.operator('sc.import_sca', icon='IMPORT')

        row = layout.row()
        row.template_list('SC_UL_animations', '', ob, 'sc_animations', ob, 'sc_animations_index', rows=4)
        col = row.column(align=True)
        col.operator('sc.anim_remove', icon='REMOVE', text='')
        col.operator('sc.anim_rest', icon='ARMATURE_DATA', text='')

        if 0 <= ob.sc_animations_index < len(ob.sc_animations):
            anim = ob.sc_animations[ob.sc_animations_index]
            row = layout.row(align=True)
            row.prop(anim, 'frame_start', text='Range')
            row.prop(anim, 'frame_end', text='')

        layout.separator()
        layout.operator('sc.export_sca', icon='EXPORT')
        layout.operator('sc.export_scm', icon='EXPORT')


# ---------------------------------------------------------------------------
def _menu_import(self, context):
    self.layout.operator(SC_OT_import_scm.bl_idname, text='Supreme Commander Model (.scm)')
    self.layout.operator(SC_OT_import_sca.bl_idname, text='Supreme Commander Animation (.sca)')


def _menu_export(self, context):
    self.layout.operator(SC_OT_export_scm.bl_idname, text='Supreme Commander Model (.scm)')
    self.layout.operator(SC_OT_export_sca.bl_idname, text='Supreme Commander Animation (.sca)')


classes = (
    SCAnimation,
    SC_UL_animations,
    SC_OT_import_scm,
    SC_OT_import_sca,
    SC_OT_export_scm,
    SC_OT_export_sca,
    SC_OT_anim_remove,
    SC_OT_real_scale,
    SC_OT_anim_rest,
    SC_PT_animations,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.sc_animations = CollectionProperty(type=SCAnimation)
    bpy.types.Object.sc_animations_index = IntProperty(default=-1, update=_anim_index_update)
    bpy.types.Object.sc_uniform_scale = FloatProperty(
        name='UniformScale', default=1.0, min=0.0001, soft_max=10.0, precision=4,
        description='Display.UniformScale from the unit blueprint (read on import when a _unit.bp is next to the model)')
    bpy.types.TOPBAR_MT_file_import.append(_menu_import)
    bpy.types.TOPBAR_MT_file_export.append(_menu_export)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
    bpy.types.TOPBAR_MT_file_export.remove(_menu_export)
    del bpy.types.Object.sc_uniform_scale
    del bpy.types.Object.sc_animations_index
    del bpy.types.Object.sc_animations
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == '__main__':
    register()
