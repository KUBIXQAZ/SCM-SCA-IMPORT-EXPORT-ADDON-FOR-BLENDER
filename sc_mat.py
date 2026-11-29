"""Material generation (albedo + spec/team colour) for imported SupCom meshes."""

import os
import bpy
from bpy_extras import image_utils

from .sc_io import bp_get, find_file_ci


def _load_image(dirname, name):
    found = find_file_ci(dirname, name)
    path = found or os.path.join(dirname, os.path.basename(str(name)))
    img = image_utils.load_image(path, place_holder=found is None, check_existing=True)
    if img is not None:
        try:
            img.alpha_mode = 'CHANNEL_PACKED'
        except Exception:
            pass
    return img


def _image_node(tree, img, location):
    node = tree.nodes.new('ShaderNodeTexImage')
    node.image = img
    node.interpolation = 'Closest'
    node.location = location
    return node


def _mix_node(tree, team_color):
    node = tree.nodes.new('ShaderNodeMix')
    node.data_type = 'RGBA'
    node.blend_type = 'MIX'
    node.inputs[7].default_value = team_color   # B (colour)
    return node


def _finish(tree, mix_node):
    shader = tree.nodes.new('ShaderNodeBsdfDiffuse')
    shader.location = (250.0, 0.0)
    tree.links.new(mix_node.outputs[2], shader.inputs['Color'])   # Result (colour)

    output = tree.nodes.new('ShaderNodeOutputMaterial')
    output.location = (500.0, 0.0)
    tree.links.new(shader.outputs['BSDF'], output.inputs['Surface'])


def _unit_nodes(tree, dirname, albedo, specteam, team_color):
    albedo_node = _image_node(tree, _load_image(dirname, albedo), (-350.0, -150.0))
    spec_node = _image_node(tree, _load_image(dirname, specteam), (-350.0, 150.0))
    mix = _mix_node(tree, team_color)
    tree.links.new(albedo_node.outputs['Color'], mix.inputs[6])   # A (colour)
    tree.links.new(spec_node.outputs['Alpha'], mix.inputs[0])     # Factor
    _finish(tree, mix)


def _seraphim_nodes(tree, dirname, albedo, team_color):
    albedo_node = _image_node(tree, _load_image(dirname, albedo), (-350.0, 0.0))
    mix = _mix_node(tree, team_color)
    tree.links.new(albedo_node.outputs['Color'], mix.inputs[6])
    tree.links.new(albedo_node.outputs['Alpha'], mix.inputs[0])
    _finish(tree, mix)


def generate_bl_material(dirname, sc_id, mesh, bp=None, lod=0):
    tex_id = sc_id.rsplit('_', 1)[0] if '_' in sc_id else sc_id
    shader = 'Unit'
    albedo = tex_id + '_albedo.dds'
    specteam = tex_id + '_specteam.dds'

    if bp:
        lods = bp_get(bp_get(bp_get(bp, 'Display'), 'Mesh'), 'LODs')
        entry = bp_get(lods, lod + 1)  # Lua arrays are 1-based
        if isinstance(entry, dict):
            shader = bp_get(entry, 'ShaderName', shader) or shader
            albedo = bp_get(entry, 'AlbedoName', albedo) or albedo
            specteam = (bp_get(entry, 'SpecularName')
                        or bp_get(entry, 'SpecTeamName')
                        or specteam)

    material = bpy.data.materials.new(mesh.name)
    try:
        material.use_nodes = True   # deprecated in 5.x but still required to get a node tree
    except Exception:
        pass
    tree = material.node_tree
    if tree is None:
        return material
    tree.links.clear()
    tree.nodes.clear()

    team_color = {
        'Insect': (1, 0, 0, 1),
        'Aeon': (0, 1, 0, 1),
        'Seraphim': (1, 1, 0, 1),
    }.get(shader, (0, 0, 1, 1))

    if shader == 'Seraphim':
        _seraphim_nodes(tree, dirname, albedo, team_color)
    else:
        _unit_nodes(tree, dirname, albedo, specteam, team_color)

    mesh.materials.clear()
    mesh.materials.append(material)
    return material
