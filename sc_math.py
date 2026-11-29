"""Coordinate / pose math shared by the importer and exporter.

Conventions
-----------
* SupCom is Y-up and stores matrices row-major (D3D, row vectors).
* Blender is Z-up and uses column vectors.
* RX90 rotates SupCom model space into Blender space: (x, y, z) -> (x, -z, y).

Animation
---------
For SupCom, a bone's model-space transform is   W_i = W_parent @ L_i
where L_i is the (position, rotation) stored in the .sca frame (column form).

Blender builds a pose as   P_i = P_parent @ R_i @ B_i
with R_i = parent.matrix_local^-1 @ bone.matrix_local (rest, relative to the
parent; armature space for the root) and B_i = pose_bone.matrix_basis.

If the armature's rest matrices are RX90 @ W_rest, then P_i == RX90 @ W_i holds
for every bone exactly when

    non-root:  B_i = R_i^-1 @ L_i
    root:      B_i = R_i^-1 @ RX90 @ L_i

The extra RX90 only appears on the root because the parent chain already
carries it for every other bone.
"""

import math
from mathutils import Matrix, Quaternion

RX90 = Matrix.Rotation(math.pi / 2.0, 4, 'X')
RX90_INV = RX90.inverted_safe()


def scm_rest_world(rest_inv_16):
    """SupCom model-space rest transform of a bone, column convention."""
    rows = (rest_inv_16[0:4], rest_inv_16[4:8], rest_inv_16[8:12], rest_inv_16[12:16])
    return Matrix(rows).inverted_safe().transposed()


def scm_rest_inv_rows(world_col):
    """Inverse of scm_rest_world(): the 16 floats to store in an SCM bone."""
    m = world_col.inverted_safe().transposed()
    return tuple(m[r][c] for r in range(4) for c in range(4))


def local_matrix(position, rotation_wxyz):
    q = Quaternion(rotation_wxyz)
    if q.magnitude < 1e-12:
        q = Quaternion((1.0, 0.0, 0.0, 0.0))
    q.normalize()
    return Matrix.Translation(position) @ q.to_matrix().to_4x4()


def rest_relative(matrix_local, parent_matrix_local=None):
    """Rest matrix of a bone relative to its parent (armature space for roots)."""
    if parent_matrix_local is None:
        return Matrix(matrix_local)
    return parent_matrix_local.inverted_safe() @ matrix_local


def sc_local_to_basis(rest_rel, is_root, local):
    """SupCom parent-relative transform -> Blender pose_bone.matrix_basis."""
    pre = RX90 @ local if is_root else local
    return rest_rel.inverted_safe() @ pre


def basis_to_sc_local(rest_rel, is_root, basis):
    """Blender pose_bone.matrix_basis -> SupCom parent-relative transform."""
    m = rest_rel @ basis
    return RX90_INV @ m if is_root else m


def continuous(q, previous):
    """Return q with the sign chosen to stay in the same hemisphere as previous."""
    if previous is not None and q.dot(previous) < 0.0:
        q = q.copy()
        q.negate()
    return q


# ---------------------------------------------------------------------------
# Origin-relative root
# ---------------------------------------------------------------------------
# Some animations (e.g. URL0106) were authored while the root bone sat at the
# model origin, and the root bone of the .scm was moved afterwards. In those
# files the root's SCA transform is a model-space delta (identity = rest pose)
# and the root's children are stored relative to the model origin, not to the
# root's rest position. With D = RX90 @ L_root @ RX90^-1 (the delta in Blender
# space) this means:
#
#     root:           pose = D @ m_root
#     root children:  pose = D @ RX90 @ L_child
#
# For a root that rests at the origin these formulas are identical to the
# normal ones above.

def origin_root_basis(m_root, local_root):
    delta = RX90 @ local_root @ RX90_INV
    return m_root.inverted_safe() @ delta @ m_root


def origin_root_basis_inverse(m_root, basis):
    delta = m_root @ basis @ m_root.inverted_safe()
    return RX90_INV @ delta @ RX90


def origin_child_basis(m_child, local_child):
    return m_child.inverted_safe() @ RX90 @ local_child


def origin_child_basis_inverse(m_child, basis):
    return RX90_INV @ m_child @ basis


def looks_origin_relative(root_rest_pos, children):
    """children: list of (sca_position_frame0, scm_rest_local_pos, scm_rest_world_pos).

    True when the root is not at the origin and the root's children are stored
    closer to their model-space (world) rest positions than to their
    parent-relative rest positions."""
    if math.sqrt(sum(c * c for c in root_rest_pos)) < 0.5 or not children:
        return False
    to_local = to_world = 0.0
    for sca_pos, local_pos, world_pos in children:
        to_local += math.dist(sca_pos, local_pos)
        to_world += math.dist(sca_pos, world_pos)
    return to_world < to_local
