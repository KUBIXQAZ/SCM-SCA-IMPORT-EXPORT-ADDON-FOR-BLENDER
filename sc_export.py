"""SCM / SCA exporters."""

import math
import os

import bpy
from mathutils import Matrix, Vector

from . import sc_math
from .sc_io import (SCMBone, SCMVertex, SCMModel, SCAAnim, write_scm, write_sca)
from .sc_import import assign_action


class ExportError(Exception):
    pass


def find_armature(context):
    ob = context.active_object
    if ob is not None:
        if ob.type == 'ARMATURE':
            return ob
        if ob.parent is not None and ob.parent.type == 'ARMATURE':
            return ob.parent
    for ob in context.selected_objects:
        if ob.type == 'ARMATURE':
            return ob
    return None


def ordered_bones(arm):
    """Bones in depth-first order (parents always before children). SupCom
    requires exactly one root."""
    roots = [b for b in arm.bones if b.parent is None]
    if len(roots) != 1:
        raise ExportError('The armature must have exactly one root bone (found %d)' % len(roots))
    result = []

    def walk(b):
        result.append(b)
        for child in b.children:
            walk(child)

    walk(roots[0])
    return result


def _rest_relatives(bones):
    return [sc_math.rest_relative(b.matrix_local, b.parent.matrix_local if b.parent else None)
            for b in bones]


# ---------------------------------------------------------------------------
# SCM
# ---------------------------------------------------------------------------
def _read_uvs(layer, count):
    flat = [0.0] * (count * 2)
    uv = getattr(layer, 'uv', None)
    if uv is not None:
        try:
            uv.foreach_get('vector', flat)
            return flat
        except Exception:
            pass
    layer.data.foreach_get('uv', flat)
    return flat


def _build_bones(bones):
    index = {b.name: i for i, b in enumerate(bones)}
    rels = _rest_relatives(bones)
    sc_bones = []
    for i, b in enumerate(bones):
        world_col = sc_math.RX90_INV @ b.matrix_local
        loc, rot, _scale = (rels[i] if b.parent else world_col).decompose()
        sc_bones.append(SCMBone(
            name=b.name,
            rest_inv=sc_math.scm_rest_inv_rows(world_col),
            position=tuple(loc),
            rotation=tuple(rot.normalized()),
            parent_index=index[b.parent.name] if b.parent else -1,
        ))
    return sc_bones, index


def _mesh_objects(arm_ob):
    return [o for o in arm_ob.children_recursive if o.type == 'MESH']


def export_scm(context, arm_ob, filepath, report=None):
    arm = arm_ob.data
    bones = ordered_bones(arm)
    sc_bones, bone_index = _build_bones(bones)

    mesh_objs = _mesh_objects(arm_ob)
    if not mesh_objs:
        raise ExportError('No mesh objects are parented to the armature')

    vertices, faces = [], []
    key_to_index = {}
    acc_t, acc_b = [], []          # tangent/binormal accumulators per output vertex
    unweighted = 0

    # Export in the rest pose, whatever pose/animation is currently shown
    old_pose_position = arm.pose_position
    arm.pose_position = 'REST'
    context.view_layer.update()
    try:
        depsgraph = context.evaluated_depsgraph_get()
        to_sc = sc_math.RX90_INV @ arm_ob.matrix_world.inverted_safe()

        for mob in mesh_objs:
            eval_ob = mob.evaluated_get(depsgraph)
            me = eval_ob.to_mesh()
            try:
                if not me.uv_layers:
                    raise ExportError("Mesh '%s' has no UV map" % mob.name)
                me.calc_loop_triangles()

                xform = to_sc @ mob.matrix_world
                lin = xform.to_3x3()
                normal_mat = lin.inverted_safe().transposed()
                flip = lin.determinant() < 0.0

                n_loops = len(me.loops)
                uv0 = _read_uvs(me.uv_layers[0], n_loops)
                uv1 = _read_uvs(me.uv_layers[1], n_loops) if len(me.uv_layers) > 1 else uv0
                corner_normals = [Vector(n.vector) for n in me.corner_normals]

                group_to_bone = {}
                for gi, vg in enumerate(mob.vertex_groups):
                    if vg.name in bone_index:
                        group_to_bone[gi] = bone_index[vg.name]

                fallback_bone = None
                if mob.parent_type == 'BONE' and mob.parent_bone in bone_index:
                    fallback_bone = bone_index[mob.parent_bone]

                v_pos, v_bone = [], []
                for v in me.vertices:
                    v_pos.append(xform @ v.co)
                    best, best_w = None, 0.0
                    for g in v.groups:
                        bi = group_to_bone.get(g.group)
                        if bi is not None and g.weight > best_w:
                            best, best_w = bi, g.weight
                    if best is None:
                        best = fallback_bone if fallback_bone is not None else 0
                        if fallback_bone is None:
                            unweighted += 1
                    v_bone.append(best)

                for tri in me.loop_triangles:
                    loops = tuple(tri.loops)
                    if flip:
                        loops = (loops[0], loops[2], loops[1])

                    corner = []
                    for l in loops:
                        vi = me.loops[l].vertex_index
                        n = (normal_mat @ corner_normals[l])
                        n = n.normalized() if n.length > 1e-8 else Vector((0.0, 0.0, 1.0))
                        corner.append((vi, l, n))

                    # tangent / binormal of this triangle (SupCom space, V flipped)
                    c1, c2, c3 = (v_pos[c[0]] for c in corner)
                    u = [uv0[c[1] * 2] for c in corner]
                    v = [1.0 - uv0[c[1] * 2 + 1] for c in corner]
                    d = (v[1] - v[0]) * (u[2] - u[0]) - (u[1] - u[0]) * (v[2] - v[0])
                    t = b = None
                    if abs(d) > 1e-12:
                        t = ((c2 - c1) * (v[2] - v[0]) - (c3 - c1) * (v[1] - v[0])) / d
                        b = ((c2 - c1) * (u[2] - u[0]) - (c3 - c1) * (u[1] - u[0])) / -d

                    for vi, l, n in corner:
                        pos = v_pos[vi]
                        key = (round(pos.x, 5), round(pos.y, 5), round(pos.z, 5),
                               round(n.x, 4), round(n.y, 4), round(n.z, 4),
                               round(uv0[l * 2], 5), round(uv0[l * 2 + 1], 5),
                               round(uv1[l * 2], 5), round(uv1[l * 2 + 1], 5),
                               v_bone[vi])
                        idx = key_to_index.get(key)
                        if idx is None:
                            idx = len(vertices)
                            key_to_index[key] = idx
                            vertices.append((tuple(pos), tuple(n),
                                             (uv0[l * 2], 1.0 - uv0[l * 2 + 1]),
                                             (uv1[l * 2], 1.0 - uv1[l * 2 + 1]),
                                             v_bone[vi]))
                            acc_t.append(Vector((0.0, 0.0, 0.0)))
                            acc_b.append(Vector((0.0, 0.0, 0.0)))
                        if t is not None:
                            acc_t[idx] += t
                            acc_b[idx] += b
                        faces.append(idx)
            finally:
                eval_ob.to_mesh_clear()
    finally:
        arm.pose_position = old_pose_position
        context.view_layer.update()

    if len(vertices) > 65535:
        raise ExportError('Too many vertices for SCM (%d, limit is 65535). '
                          'Reduce the mesh or split it.' % len(vertices))

    sc_vertices = []
    for (pos, n, uv_a, uv_b, bone), t, b in zip(vertices, acc_t, acc_b):
        nv = Vector(n)
        if t.length > 1e-12:
            t = t.normalized()
        else:   # degenerate UVs: any vector perpendicular to the normal
            axis = Vector((1, 0, 0)) if abs(nv.x) < 0.9 else Vector((0, 1, 0))
            t = (axis - nv * axis.dot(nv)).normalized()
        if b.length > 1e-12:
            b = b.normalized()
        else:
            b = nv.cross(t).normalized()
        sc_vertices.append(SCMVertex(pos, n, tuple(t), tuple(b), uv_a, uv_b, (bone, 0, 0, 0)))

    model = SCMModel(sc_bones, sc_vertices, faces, ['Exported with SupCom Tools for Blender'])
    write_scm(filepath, model)

    if unweighted and report:
        report({'WARNING'}, '%d vertices had no bone weight and were bound to the root bone' % unweighted)
    return len(sc_bones), len(sc_vertices), len(faces) // 3


# ---------------------------------------------------------------------------
# SCA
# ---------------------------------------------------------------------------
def export_sca(context, arm_ob, action, filepath, use_scene_range=False, origin_relative_root=False):
    scene = context.scene
    arm = arm_ob.data
    bones = ordered_bones(arm)
    names = [b.name for b in bones]
    index = {b.name: i for i, b in enumerate(bones)}
    links = [index[b.parent.name] if b.parent else -1 for b in bones]
    rest_rels = _rest_relatives(bones)
    is_root = [b.parent is None for b in bones]

    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    if fps <= 0:
        fps = 30.0

    if use_scene_range:
        start, end = scene.frame_start, scene.frame_end
    else:
        start, end = (int(round(x)) for x in action.frame_range)
    if end < start:
        end = start

    ad = arm_ob.animation_data or arm_ob.animation_data_create()
    old_action = ad.action
    old_slot = getattr(ad, 'action_slot', None)
    old_frame = scene.frame_current
    assign_action(arm_ob, action)

    frames = []
    prev = [None] * len(bones)
    try:
        for f in range(start, end + 1):
            scene.frame_set(f)
            frame_bones = []
            for i, b in enumerate(bones):
                pb = arm_ob.pose.bones[b.name]
                if origin_relative_root and is_root[i]:
                    local = sc_math.origin_root_basis_inverse(b.matrix_local, pb.matrix_basis)
                elif origin_relative_root and b.parent.parent is None:
                    local = sc_math.origin_child_basis_inverse(b.matrix_local, pb.matrix_basis)
                else:
                    local = sc_math.basis_to_sc_local(rest_rels[i], is_root[i], pb.matrix_basis)
                loc, rot, _scale = local.decompose()
                rot = sc_math.continuous(rot.normalized(), prev[i])
                prev[i] = rot
                frame_bones.append((tuple(loc), tuple(rot)))
            frames.append(((f - start) / fps, 0, frame_bones))
    finally:
        ad.action = old_action
        if old_slot is not None and hasattr(ad, 'action_slot'):
            try:
                ad.action_slot = old_slot
            except Exception:
                pass
        scene.frame_set(old_frame)

    write_sca(filepath, SCAAnim((end - start) / fps, names, links, frames))
    return len(names), len(frames)
