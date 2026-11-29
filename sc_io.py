"""Binary readers/writers for Supreme Commander .scm / .sca and a small
blueprint (.bp, Lua table) parser.

This module is pure Python (no bpy / mathutils) so it can be tested outside
Blender.
"""

import os
import re
import struct
from collections import namedtuple

# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------
# rest_inv : 16 floats, row-major, inverse of the bone's model-space rest
#            transform (D3D / row-vector convention)
# position / rotation : bone transform relative to its parent (rotation is w,x,y,z)
SCMBone = namedtuple('SCMBone', 'name rest_inv position rotation parent_index')
# position, normal, tangent, binormal : 3 floats each; uv0, uv1 : 2 floats;
# bone_index : 4 ints (only the first is used by the game)
SCMVertex = namedtuple('SCMVertex', 'position normal tangent binormal uv0 uv1 bone_index')
SCMModel = namedtuple('SCMModel', 'bones vertices faces info')

# frames : list of (time_seconds, flags, [(pos(3), rot_wxyz(4)), ...per bone])
SCAAnim = namedtuple('SCAAnim', 'duration bone_names bone_links frames')

_SCM_HEADER = struct.Struct('<4s11I')
_SCM_BONE = struct.Struct('<16f3f4f4i')
_SCM_VERT = struct.Struct('<3f3f3f3f2f2f4B')
_SCA_HEADER = struct.Struct('<4sIIfIIIII')
_SCA_FRAME_HEADER = struct.Struct('<fI')
_SCA_BONE = struct.Struct('<7f')


class SCFormatError(Exception):
    pass


def _cstring(data, offset):
    end = data.find(b'\0', offset)
    if end < 0:
        end = len(data)
    return data[offset:end].decode('ascii', errors='replace')


# ---------------------------------------------------------------------------
# Padding (sections are aligned to 32 bytes and tagged, like the original
# exporter did)
# ---------------------------------------------------------------------------
def _pad_size(pos):
    val = 32 - (pos % 32)
    return val + 32 if val < 4 else val


def _pad_file(f, tag):
    n = _pad_size(f.tell()) - 4
    f.write(b'X' * n + tag)
    return f.tell()


# ---------------------------------------------------------------------------
# SCM
# ---------------------------------------------------------------------------
def read_scm(filepath):
    with open(filepath, 'rb') as fh:
        data = fh.read()

    if len(data) < _SCM_HEADER.size:
        raise SCFormatError('File too small to be an SCM')

    (tag, version, bone_off, _bone_count, vert_off, _extra_off, vert_count,
     idx_off, idx_count, info_off, info_size, total_bones) = _SCM_HEADER.unpack_from(data, 0)

    if tag != b'MODL':
        raise SCFormatError('Not a valid SCM file (bad marker)')
    if version != 5:
        raise SCFormatError('Unsupported SCM version %d (expected 5)' % version)

    bones = []
    for i in range(total_bones):
        f = _SCM_BONE.unpack_from(data, bone_off + i * _SCM_BONE.size)
        bones.append(SCMBone(
            name=_cstring(data, f[23]),
            rest_inv=tuple(f[0:16]),
            position=tuple(f[16:19]),
            rotation=tuple(f[19:23]),
            parent_index=f[24],
        ))

    verts = []
    for i in range(vert_count):
        f = _SCM_VERT.unpack_from(data, vert_off + i * _SCM_VERT.size)
        verts.append(SCMVertex(f[0:3], f[3:6], f[6:9], f[9:12], f[12:14], f[14:16], f[16:20]))

    faces = list(struct.unpack_from('<%dH' % idx_count, data, idx_off)) if idx_count else []

    info = []
    if info_size:
        raw = data[info_off:info_off + info_size]
        info = [s.decode('ascii', errors='replace') for s in raw.split(b'\0') if s]

    return SCMModel(bones, verts, faces, info)


def write_scm(filepath, model):
    """model: SCMModel. Bones must be ordered so that parents come first."""
    bones, verts, faces, info = model
    with open(filepath, 'wb') as f:
        f.write(b'\0' * _SCM_HEADER.size)  # placeholder header

        _pad_file(f, b'NAME')
        name_offsets = []
        for b in bones:
            name_offsets.append(f.tell())
            f.write(b.name.encode('ascii', errors='replace') + b'\0')

        bone_off = _pad_file(f, b'SKEL')
        for b, name_off in zip(bones, name_offsets):
            f.write(_SCM_BONE.pack(*b.rest_inv, *b.position, *b.rotation,
                                   name_off, b.parent_index, 0, 0))

        vert_off = _pad_file(f, b'VRTX')
        for v in verts:
            f.write(_SCM_VERT.pack(*v.position, *v.normal, *v.tangent, *v.binormal,
                                   *v.uv0, *v.uv1, *v.bone_index))

        idx_off = _pad_file(f, b'TRIS')
        if faces:
            f.write(struct.pack('<%dH' % len(faces), *faces))

        info_off = 0
        info_size = 0
        if info:
            info_off = _pad_file(f, b'INFO')
            for s in info:
                f.write(s.encode('ascii', errors='replace') + b'\0')
            info_size = f.tell() - info_off

        f.seek(0)
        f.write(_SCM_HEADER.pack(b'MODL', 5, bone_off, len(bones), vert_off, 0,
                                 len(verts), idx_off, len(faces), info_off,
                                 info_size, len(bones)))


# ---------------------------------------------------------------------------
# SCA
# ---------------------------------------------------------------------------
def read_sca(filepath):
    with open(filepath, 'rb') as fh:
        data = fh.read()

    if len(data) < _SCA_HEADER.size:
        raise SCFormatError('File too small to be an SCA')

    (tag, version, num_frames, duration, num_bones, names_off, links_off,
     data_off, frame_size) = _SCA_HEADER.unpack_from(data, 0)

    if tag != b'ANIM':
        raise SCFormatError('Not a valid SCA file (bad marker)')
    if version != 5:
        raise SCFormatError('Unsupported SCA version %d (expected 5)' % version)

    names = []
    pos = names_off
    for _ in range(num_bones):
        end = data.find(b'\0', pos)
        if end < 0:
            raise SCFormatError('Truncated bone name table')
        names.append(data[pos:end].decode('ascii', errors='replace').strip())
        pos = end + 1

    links = list(struct.unpack_from('<%di' % num_bones, data, links_off)) if num_bones else []

    min_stride = _SCA_FRAME_HEADER.size + _SCA_BONE.size * num_bones
    stride = frame_size if frame_size >= min_stride else min_stride

    # The first 28 bytes at data_off are a root pos/rot block that is not part
    # of the per-frame data; frames follow it.
    pos = data_off + _SCA_BONE.size
    frames = []
    for _ in range(num_frames):
        if pos + min_stride > len(data):
            break
        t, flags = _SCA_FRAME_HEADER.unpack_from(data, pos)
        bpos = pos + _SCA_FRAME_HEADER.size
        bone_data = []
        for _b in range(num_bones):
            v = _SCA_BONE.unpack_from(data, bpos)
            bone_data.append((v[0:3], v[3:7]))
            bpos += _SCA_BONE.size
        frames.append((t, flags, bone_data))
        pos += stride

    return SCAAnim(duration, names, links, frames)


def write_sca(filepath, anim):
    names, links, frames, duration = anim.bone_names, anim.bone_links, anim.frames, anim.duration
    num_bones = len(names)
    with open(filepath, 'wb') as f:
        f.write(b'\0' * _SCA_HEADER.size)

        names_off = _pad_file(f, b'NAME')
        for n in names:
            f.write(n.encode('ascii', errors='replace') + b'\0')

        links_off = _pad_file(f, b'LINK')
        if num_bones:
            f.write(struct.pack('<%di' % num_bones, *links))

        data_off = _pad_file(f, b'DATA')
        f.write(_SCA_BONE.pack(0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0))  # root block (identity)
        for t, flags, bone_data in frames:
            f.write(_SCA_FRAME_HEADER.pack(t, flags))
            for pos, rot in bone_data:
                f.write(_SCA_BONE.pack(*pos, *rot))

        f.seek(0)
        f.write(_SCA_HEADER.pack(b'ANIM', 5, len(frames), duration, num_bones,
                                 names_off, links_off, data_off,
                                 _SCA_FRAME_HEADER.size + _SCA_BONE.size * num_bones))


# ---------------------------------------------------------------------------
# Blueprint (.bp) parser - Lua table constructors
# ---------------------------------------------------------------------------
_IDENT = re.compile(r'[A-Za-z_][A-Za-z_0-9]*')
_NUM = re.compile(r'[-+]?(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)')


def _strip_comments(text):
    out = []
    i, n, quote = 0, len(text), None
    while i < n:
        c = text[i]
        if quote:
            out.append(c)
            if c == '\\' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in '"\'':
            quote = c
            out.append(c)
            i += 1
        elif text.startswith('--[[', i):
            j = text.find(']]', i + 4)
            i = n if j < 0 else j + 2
            out.append(' ')
        elif text.startswith('--', i) or c == '#':
            j = text.find('\n', i)
            i = n if j < 0 else j
        else:
            out.append(c)
            i += 1
    return ''.join(out)


class _LuaParser:
    def __init__(self, text):
        self.t = text
        self.i = 0

    def ws(self):
        t, n = self.t, len(self.t)
        while self.i < n and t[self.i].isspace():
            self.i += 1

    def table(self):
        t, n = self.t, len(self.t)
        self.i += 1  # '{'
        result, auto = {}, 0
        while True:
            self.ws()
            if self.i >= n:
                return result
            c = t[self.i]
            if c == '}':
                self.i += 1
                return result
            if c in ',;':
                self.i += 1
                continue
            key = None
            if c == '[' and not t.startswith('[[', self.i):
                self.i += 1
                key = self.value()
                self.ws()
                if self.i < n and t[self.i] == ']':
                    self.i += 1
                self.ws()
                if self.i < n and t[self.i] == '=':
                    self.i += 1
            else:
                m = _IDENT.match(t, self.i)
                if m:
                    p = m.end()
                    while p < n and t[p].isspace():
                        p += 1
                    if p < n and t[p] == '=' and t[p + 1:p + 2] != '=':
                        key = m.group()
                        self.i = p + 1
            val = self.value()
            if key is None:
                auto += 1
                key = auto
            result[key] = val

    def value(self):
        t, n = self.t, len(self.t)
        self.ws()
        if self.i >= n:
            return None
        c = t[self.i]
        if c == '{':
            return self.table()
        if c in '"\'':
            return self.string(c)
        m = _NUM.match(t, self.i)
        if m:
            self.i = m.end()
            s = m.group()
            try:
                return int(s, 0) if re.fullmatch(r'[-+]?(0[xX][0-9a-fA-F]+|\d+)', s) else float(s)
            except ValueError:
                return None
        m = _IDENT.match(t, self.i)
        if m and m.group() in ('true', 'false', 'nil'):
            self.i = m.end()
            return {'true': True, 'false': False, 'nil': None}[m.group()]
        return self.skip_expression()

    def string(self, q):
        t, n = self.t, len(self.t)
        self.i += 1
        buf = []
        while self.i < n:
            c = t[self.i]
            if c == '\\' and self.i + 1 < n:
                buf.append(t[self.i + 1])
                self.i += 2
                continue
            if c == q:
                self.i += 1
                break
            buf.append(c)
            self.i += 1
        return ''.join(buf)

    def skip_expression(self):
        t, n = self.t, len(self.t)
        depth = 0
        while self.i < n:
            c = t[self.i]
            if c in '({[':
                depth += 1
            elif c in ')]':
                depth -= 1
            elif c == '}':
                if depth <= 0:
                    break
                depth -= 1
            elif c in ',;' and depth <= 0:
                break
            elif c in '"\'':
                self.string(c)
                continue
            self.i += 1
        return None


def read_bp(filepath):
    """Parse a Lua-style blueprint into nested dicts (positional entries use
    integer keys starting at 1). Returns None if the file is missing/unusable."""
    if not os.path.isfile(filepath):
        return None
    try:
        with open(filepath, 'rb') as fh:
            text = fh.read().decode('utf-8', errors='replace')
        text = _strip_comments(text)
        start = text.find('{')
        if start < 0:
            return None
        parser = _LuaParser(text)
        parser.i = start
        return parser.table()
    except Exception as exc:  # a broken blueprint must never break the import
        print('SupCom: could not parse blueprint %s: %s' % (filepath, exc))
        return None


def bp_get(table, key, default=None):
    """Case-insensitive dict lookup for blueprint tables."""
    if not isinstance(table, dict):
        return default
    if key in table:
        return table[key]
    if isinstance(key, str):
        low = key.lower()
        for k, v in table.items():
            if isinstance(k, str) and k.lower() == low:
                return v
    return default


def find_file_ci(directory, name):
    """Find `name` (basename only) inside `directory`, ignoring case."""
    if not name:
        return None
    base = os.path.basename(str(name).replace('\\', '/'))
    direct = os.path.join(directory, base)
    if os.path.isfile(direct):
        return direct
    try:
        low = base.lower()
        for entry in os.listdir(directory):
            if entry.lower() == low:
                return os.path.join(directory, entry)
    except OSError:
        pass
    return None
