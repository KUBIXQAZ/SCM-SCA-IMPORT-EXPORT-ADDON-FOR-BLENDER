"""SCM / SCA importers."""

import math
import os
import re

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import sc_math
from .sc_io import read_scm, read_sca, read_bp, find_file_ci, bp_get
from .sc_mat import generate_bl_material

SC_FPS = 30


# ---------------------------------------------------------------------------
# Action helpers (Blender 4.4+/5.x layered actions, legacy fallback)
# ---------------------------------------------------------------------------
class ActionWriter:
    def __init__(self, ob, name):
        self.action = bpy.data.actions.new(name)
        self.legacy = not hasattr(self.action, 'slots')
        self.slot = None
        self.bag = None
        if not self.legacy:
            self.slot = self.action.slots.new(id_type='OBJECT', name=ob.name)
            layer = self.action.layers.new('Layer')
            strip = layer.strips.new(type='KEYFRAME')
            self.bag = strip.channelbag(self.slot, ensure=True)

    def fcurve(self, data_path, index, group):
        if self.legacy:
            return self.action.fcurves.new(data_path, index=index, action_group=group)
        return self.bag.fcurves.new(data_path, index=index, group_name=group)


def assign_action(ob, action, slot=None):
    ad = ob.animation_data or ob.animation_data_create()
    ad.action = action
    if action is not None and hasattr(ad, 'action_slot'):
        try:
            if slot is None and len(action.slots):
                slot = action.slots[0]
            if slot is not None:
                ad.action_slot = slot
        except Exception:
            pass


def _fill_fcurve(fc, flat_co):
    n = len(flat_co) // 2
    fc.keyframe_points.add(n)
    fc.keyframe_points.foreach_set('co', flat_co)
    try:
        fc.keyframe_points.foreach_set('interpolation', [1] * n)   # 1 == LINEAR
    except Exception:
        for kp in fc.keyframe_points:
            kp.interpolation = 'LINEAR'
    fc.update()


# ---------------------------------------------------------------------------
# SCA
# ---------------------------------------------------------------------------
def _detect_origin_relative(sca, bones, root_mode):
    if root_mode == 'NORMAL':
        return False
    if root_mode == 'ORIGIN':
        return True
    roots = [b for b in bones if b.parent is None]
    if len(roots) != 1 or not sca.frames:
        return False
    root = roots[0]
    root_world = sc_math.RX90_INV @ root.matrix_local      # SupCom model space
    children = []
    for child in root.children:
        for idx, sca_name in enumerate(sca.bone_names):
            if sca_name.strip().casefold() == child.name.strip().casefold():
                rel = sc_math.rest_relative(child.matrix_local, root.matrix_local)
                world = sc_math.RX90_INV @ child.matrix_local
                children.append((tuple(sca.frames[0][2][idx][0]),
                                 tuple(rel.to_translation()),
                                 tuple(world.to_translation())))
                break
    return sc_math.looks_origin_relative(tuple(root_world.to_translation()), children)


def _match_bone_name(sca_name, bones):
    if sca_name in bones:
        return sca_name
    key = sca_name.strip().casefold()
    for name in bones.keys():
        if name.strip().casefold() == key:
            return name
    return None


def find_target_armature(context):
    ob = context.active_object
    if ob is not None:
        if ob.type == 'ARMATURE':
            return ob
        if ob.parent is not None and ob.parent.type == 'ARMATURE':
            return ob.parent
    for ob in context.selected_objects:
        if ob.type == 'ARMATURE':
            return ob
    armatures = [o for o in context.scene.objects if o.type == 'ARMATURE']
    return armatures[0] if len(armatures) == 1 else None


def import_sca(context, arm_ob, filepath, set_fps=True, root_mode='AUTO'):
    """Creates an Action from an .sca file for `arm_ob`. Returns (action, skipped_bone_names)."""
    sca = read_sca(filepath)
    if not sca.frames:
        raise ValueError('The animation contains no frames')

    arm = arm_ob.data
    bones = arm.bones

    # Precompute everything that does not depend on the frame
    tracks = []     # (sca_bone_index, bone_name, rest_rel, kind, m_local)
    skipped = []
    origin_relative = _detect_origin_relative(sca, bones, root_mode)

    for idx, sca_name in enumerate(sca.bone_names):
        name = _match_bone_name(sca_name, bones)
        if name is None:
            skipped.append(sca_name)
            continue
        bone = bones[name]
        rest_rel = sc_math.rest_relative(
            bone.matrix_local, bone.parent.matrix_local if bone.parent else None)
        if bone.parent is None:
            kind = 'ROOT_O' if origin_relative else 'ROOT'
        elif origin_relative and bone.parent.parent is None:
            kind = 'CHILD_O'
        else:
            kind = 'NORMAL'
        tracks.append((idx, name, rest_rel, kind, bone.matrix_local.copy()))

    # Frame numbers (SupCom stores seconds)
    frame_numbers, frame_src = [], []
    last = None
    for fi, (t, _flags, _data) in enumerate(sca.frames):
        number = int(round(t * SC_FPS))
        if last is not None and number <= last:
            continue    # two keys on the same Blender frame
        frame_numbers.append(number)
        frame_src.append(fi)
        last = number

    name = os.path.splitext(os.path.basename(filepath))[0]
    writer = ActionWriter(arm_ob, name)

    for idx, bone_name, rest_rel, kind, m_local in tracks:
        loc_path = 'pose.bones["%s"].location' % bone_name
        rot_path = 'pose.bones["%s"].rotation_quaternion' % bone_name
        curves = [writer.fcurve(loc_path, i, bone_name) for i in range(3)]
        curves += [writer.fcurve(rot_path, i, bone_name) for i in range(4)]
        data = [[] for _ in range(7)]
        prev_q = None

        for number, fi in zip(frame_numbers, frame_src):
            pos, rot = sca.frames[fi][2][idx]
            local = sc_math.local_matrix(pos, rot)
            if kind == 'ROOT_O':
                basis = sc_math.origin_root_basis(m_local, local)
            elif kind == 'CHILD_O':
                basis = sc_math.origin_child_basis(m_local, local)
            else:
                basis = sc_math.sc_local_to_basis(rest_rel, kind == 'ROOT', local)
            loc, q, _scale = basis.decompose()
            q = sc_math.continuous(q, prev_q)
            prev_q = q
            values = (loc[0], loc[1], loc[2], q[0], q[1], q[2], q[3])
            for channel, v in zip(data, values):
                channel.extend((float(number), float(v)))

        for fc, flat in zip(curves, data):
            _fill_fcurve(fc, flat)

    # Make sure every bone uses quaternion rotation so the curves have an effect
    for pb in arm_ob.pose.bones:
        pb.rotation_mode = 'QUATERNION'

    action = writer.action
    action.use_fake_user = True

    first, last_frame = frame_numbers[0], frame_numbers[-1]
    props = arm_ob.sc_animations
    item = props.add()
    item.name = name
    item.action = action
    item.frame_start = first
    item.frame_end = last_frame

    if set_fps:
        context.scene.render.fps = SC_FPS
        context.scene.render.fps_base = 1.0

    arm_ob.sc_animations_index = len(props) - 1   # triggers assignment + frame range
    assign_action(arm_ob, action, writer.slot)
    return action, skipped


# ---------------------------------------------------------------------------
# SCM
# ---------------------------------------------------------------------------
def build_armature(context, model, name, bone_length):
    arm = bpy.data.armatures.new(name)
    ob = bpy.data.objects.new(name, arm)
    context.collection.objects.link(ob)

    for other in context.selected_objects:
        other.select_set(False)
    ob.select_set(True)
    context.view_layer.objects.active = ob

    bpy.ops.object.mode_set(mode='EDIT')
    try:
        edit_bones = []
        for sc_bone in model.bones:
            eb = arm.edit_bones.new(sc_bone.name)
            eb.head = (0.0, 0.0, 0.0)
            eb.tail = (0.0, bone_length, 0.0)
            edit_bones.append(eb)

        for sc_bone, eb in zip(model.bones, edit_bones):
            if 0 <= sc_bone.parent_index < len(edit_bones):
                eb.parent = edit_bones[sc_bone.parent_index]

        for sc_bone, eb in zip(model.bones, edit_bones):
            world = sc_math.RX90 @ sc_math.scm_rest_world(sc_bone.rest_inv)
            eb.matrix = world
            eb.length = bone_length

        bone_names = [eb.name for eb in edit_bones]
    finally:
        bpy.ops.object.mode_set(mode='OBJECT')

    arm.show_axes = True
    return ob, bone_names


def _set_uvs(layer, flat):
    uv = getattr(layer, 'uv', None)
    if uv is not None:
        try:
            uv.foreach_set('vector', flat)
            return
        except Exception:
            pass
    layer.data.foreach_set('uv', flat)


def build_mesh(model, bone_names, name, weld=True):
    verts, faces = model.vertices, model.faces

    # SupCom duplicates vertices per normal/UV. Weld by position + bone so the
    # mesh stays editable but separate body parts bound to different bones are
    # never merged together.
    remap = [0] * len(verts)
    coords, bone_of = [], []
    lookup = {}
    for i, v in enumerate(verts):
        x, y, z = v.position
        co = (x, -z, y)
        key = (round(co[0], 5), round(co[1], 5), round(co[2], 5), v.bone_index[0]) if weld else i
        new = lookup.get(key)
        if new is None:
            new = len(coords)
            lookup[key] = new
            coords.append(co)
            bone_of.append(v.bone_index[0])
        remap[i] = new

    tris, corners = [], []
    for t in range(0, len(faces) - 2, 3):
        a, b, c = faces[t], faces[t + 1], faces[t + 2]
        if max(a, b, c) >= len(verts):
            continue
        na, nb, nc = remap[a], remap[b], remap[c]
        if na == nb or nb == nc or na == nc:
            continue
        tris.append((na, nb, nc))
        corners.extend((a, b, c))

    me = bpy.data.meshes.new(name)
    me.from_pydata(coords, [], tris)
    me.update()

    uv0, uv1, normals = [], [], []
    for c in corners:
        v = verts[c]
        uv0.extend((v.uv0[0], 1.0 - v.uv0[1]))
        uv1.extend((v.uv1[0], 1.0 - v.uv1[1]))
        nx, ny, nz = v.normal
        n = Vector((nx, -nz, ny))
        normals.append(n.normalized() if n.length > 1e-8 else Vector((0.0, 0.0, 1.0)))

    if len(me.loops) == len(corners):
        _set_uvs(me.uv_layers.new(name='UVMap'), uv0)
        _set_uvs(me.uv_layers.new(name='UVMap2'), uv1)
        try:
            me.polygons.foreach_set('use_smooth', [True] * len(me.polygons))
            me.normals_split_custom_set(normals)
        except Exception as exc:
            print('SupCom: could not apply custom normals:', exc)

    me.update()
    return me, bone_of


def scm(context, filepath, generate_materials=True, bone_length=0.1, weld=True):
    """Imports an .scm. Returns the armature object."""
    dirname, filename = os.path.split(filepath)
    sc_id = os.path.splitext(filename)[0]
    model = read_scm(filepath)

    lod_match = re.search(r'_lod(\d+)$', sc_id, re.IGNORECASE)
    lod = int(lod_match.group(1)) if lod_match else 0
    prefix = sc_id[:lod_match.start()] if lod_match else sc_id

    bp = None
    bp_path = find_file_ci(dirname, prefix + '_unit.bp')
    if bp_path:
        bp = read_bp(bp_path)

    arm_ob, bone_names = build_armature(context, model, sc_id, bone_length)

    uniform_scale = bp_get(bp_get(bp, 'Display'), 'UniformScale')
    if isinstance(uniform_scale, (int, float)) and not isinstance(uniform_scale, bool) and uniform_scale > 0:
        arm_ob.sc_uniform_scale = float(uniform_scale)

    me, bone_of = build_mesh(model, bone_names, sc_id + '_mesh', weld)
    mesh_ob = bpy.data.objects.new(sc_id + '_mesh', me)
    context.collection.objects.link(mesh_ob)
    mesh_ob.parent = arm_ob

    groups = [mesh_ob.vertex_groups.new(name=n) for n in bone_names]
    per_bone = {}
    for vi, bi in enumerate(bone_of):
        if 0 <= bi < len(groups):
            per_bone.setdefault(bi, []).append(vi)
    for bi, indices in per_bone.items():
        groups[bi].add(indices, 1.0, 'REPLACE')

    mod = mesh_ob.modifiers.new('Armature', 'ARMATURE')
    mod.object = arm_ob

    if lod > 0:
        mesh_ob.display_type = 'WIRE'

    if generate_materials:
        try:
            generate_bl_material(dirname, sc_id, me, bp, lod)
        except Exception as exc:
            print('SupCom: material generation failed:', exc)

    for other in context.selected_objects:
        other.select_set(False)
    arm_ob.select_set(True)
    context.view_layer.objects.active = arm_ob
    return arm_ob
