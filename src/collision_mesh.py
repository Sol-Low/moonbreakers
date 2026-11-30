"""collision_mesh.py — load Uber .papa collision meshes and ray-cast them (s60, 2026-09-10).

The Moon Breakers client never reports projectile collisions to the server, so gs_stub
simulates torpedo flight itself. Until now the carrier hull was an axis-aligned box (the
turret envelope); this module replaces it with the game's own collision geometry so torpedo
impacts, unarmed-vs-armed decisions and turret line-of-sight use the real hull.

.papa layout (version 0.1, as shipped with Moon Breakers; same family as Planetary
Annihilation's format):
    0x00 'apaP'                     0x04 u16 minor, u16 major (0, 1)
    0x08 u16 counts: strings, textures, vertexBuffers, indexBuffers, materials, meshes,
                     models, (unused)
    0x18 i64 offsets: strings, textures(-1), vertexBuffers, indexBuffers, materials,
                      meshes, models
VertexBuffer header (24 B): i32 format, i32 numVertices, i64 dataSize, i64 dataOffset.
    format 6 = Position3 Normal3 Tangent3 Binormal3 TexCoord2 (56 B stride); position is
    always the first 12 bytes of a vertex, so only the stride matters here.
IndexBuffer header (24 B): i32 format (0 = u16, 1 = u32), i32 numIndices, i64 size, i64 off.
Mesh (16 B): i16 vbIndex, i16 ibIndex, i16 numMaterialGroups, i16 pad, i64 groupsOffset;
    MaterialGroup (16 B): i16 nameIdx, i16 materialIdx, i32 firstIndex, i32 numPrimitives,
    u8 primitiveType (2 = triangles), pad.
Model transforms in the collision files are identity (checked), so vertices are used raw
and the caller supplies the world scale/position.
"""
import math
import struct

import numpy as np


def load_papa_mesh(path):
    """Return (V, F): V = float64 (N,3) model-space positions, F = int64 (M,3) triangles."""
    with open(path, "rb") as f:
        d = f.read()
    if d[:4] != b"apaP":
        raise ValueError(f"{path}: not a papa file")
    counts = struct.unpack_from("<8H", d, 0x08)
    offs = struct.unpack_from("<7q", d, 0x18)
    n_vb, n_ib, n_mesh = counts[2], counts[3], counts[5]
    off_vb, off_ib, off_mesh = offs[2], offs[3], offs[5]
    vbs = [struct.unpack_from("<iiqq", d, off_vb + 24 * k) for k in range(n_vb)]
    ibs = [struct.unpack_from("<iiqq", d, off_ib + 24 * k) for k in range(n_ib)]
    verts_all, tris_all, base = [], [], 0
    for m in range(n_mesh):
        vbi, ibi, ngroups, _pad, goff = struct.unpack_from("<hhhhq", d, off_mesh + 16 * m)
        fmt, nv, dsz, doff = vbs[vbi]
        stride = dsz // nv
        raw = np.frombuffer(d, dtype=np.uint8, count=dsz, offset=doff).reshape(nv, stride)
        V = raw[:, :12].copy().view("<f4").reshape(nv, 3).astype(np.float64)
        ifmt, ni, isz, ioff = ibs[ibi]
        idx = np.frombuffer(d, dtype="<u2" if ifmt == 0 else "<u4", count=ni, offset=ioff)
        for g in range(ngroups):
            _n, _mat, first, nprim, ptype = struct.unpack_from("<hhiiB", d, goff + 16 * g)
            if ptype != 2:
                continue
            F = idx[first:first + nprim * 3].astype(np.int64).reshape(nprim, 3) + base
            tris_all.append(F)
        verts_all.append(V)
        base += nv
    V = np.concatenate(verts_all) if verts_all else np.zeros((0, 3))
    F = np.concatenate(tris_all) if tris_all else np.zeros((0, 3), dtype=np.int64)
    return V, F


class CollisionMesh:
    """A triangle mesh placed in the world: world = Rz(yaw) * model * scale + position (yaw 0 unless
    the carrier is turned, carrier_frame.py). All queries are vectorised numpy over
    every triangle (8k triangles ≈ 0.5 ms per ray), which is plenty for torpedo flights and
    per-turret line-of-sight at a few Hz."""

    def __init__(self, V, F, scale=1.0, position=(0.0, 0.0, 0.0), yaw_deg=0.0):
        self.scale = float(scale)
        self.position = np.asarray(position, dtype=np.float64)
        W = V * self.scale
        if yaw_deg:                                  # carrier turned about +Z (carrier_frame.Frame)
            r = np.radians(yaw_deg)
            c, s = np.cos(r), np.sin(r)
            W = np.column_stack((W[:, 0] * c - W[:, 1] * s, W[:, 0] * s + W[:, 1] * c, W[:, 2]))
        W = W + self.position
        self.v0 = W[F[:, 0]]
        self.e1 = W[F[:, 1]] - self.v0
        self.e2 = W[F[:, 2]] - self.v0
        self.n_tris = len(F)
        self.bounds = (W.min(axis=0), W.max(axis=0))

    @classmethod
    def from_papa(cls, path, scale=1.0, position=(0.0, 0.0, 0.0), yaw_deg=0.0):
        V, F = load_papa_mesh(path)
        return cls(V, F, scale, position, yaw_deg)

    def raycast(self, origin, direction, max_t=float("inf")):
        """Distance along the NORMALISED direction to the nearest triangle hit in front of
        the origin, or None (Möller–Trumbore, both faces)."""
        o = np.asarray(origin, dtype=np.float64)
        d = np.asarray(direction, dtype=np.float64)
        dl = np.linalg.norm(d)
        if dl < 1e-12:
            return None
        d = d / dl
        p = np.cross(d, self.e2)
        det = np.einsum("ij,ij->i", self.e1, p)
        ok = np.abs(det) > 1e-9
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        tv = o - self.v0
        u = np.einsum("ij,ij->i", tv, p) * inv
        q = np.cross(tv, self.e1)
        v = np.einsum("j,ij->i", d, q) * inv
        t = np.einsum("ij,ij->i", self.e2, q) * inv
        hit = ok & (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0) & (t > 1e-6) & (t <= max_t)
        if not hit.any():
            return None
        return float(t[hit].min())

    def segment_blocked(self, a, b, skip_near=0.0):
        """True if the straight segment a->b crosses the mesh (line-of-sight test). skip_near
        ignores hits closer than that to `a` (a turret sits ON the hull)."""
        a = np.asarray(a, dtype=np.float64)
        b = np.asarray(b, dtype=np.float64)
        d = b - a
        L = np.linalg.norm(d)
        if L < 1e-6:
            return False
        t = self.raycast(a + d / L * skip_near, d, max_t=L - skip_near)
        return t is not None

    def point_inside(self, p):
        """Parity test along +X (odd number of crossings = inside the solid)."""
        p = np.asarray(p, dtype=np.float64)
        d = np.array([1.0, 0.0, 0.0])
        pv = np.cross(d, self.e2)
        det = np.einsum("ij,ij->i", self.e1, pv)
        ok = np.abs(det) > 1e-9
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        tv = p - self.v0
        u = np.einsum("ij,ij->i", tv, pv) * inv
        q = np.cross(tv, self.e1)
        v = np.einsum("j,ij->i", d, q) * inv
        t = np.einsum("ij,ij->i", self.e2, q) * inv
        hit = ok & (u >= 0.0) & (v >= 0.0) & (u + v <= 1.0) & (t > 1e-6)
        return int(hit.sum()) % 2 == 1

    def surface_distance(self, p):
        """Unsigned distance from p to the nearest triangle (exact point-triangle)."""
        p = np.asarray(p, dtype=np.float64)
        # Ericson, Real-Time Collision Detection 5.1.5 (vectorised)
        a, b, c = self.v0, self.v0 + self.e1, self.v0 + self.e2
        ab, ac, ap = b - a, c - a, p - a
        d1 = np.einsum("ij,ij->i", ab, ap)
        d2 = np.einsum("ij,ij->i", ac, ap)
        bp = p - b
        d3 = np.einsum("ij,ij->i", ab, bp)
        d4 = np.einsum("ij,ij->i", ac, bp)
        cp = p - c
        d5 = np.einsum("ij,ij->i", ab, cp)
        d6 = np.einsum("ij,ij->i", ac, cp)
        vc = d1 * d4 - d3 * d2
        vb = d5 * d2 - d1 * d6
        va = d3 * d6 - d5 * d4
        denom = va + vb + vc
        denom = np.where(np.abs(denom) < 1e-12, 1e-12, denom)
        vv = np.clip(vb / denom, 0.0, 1.0)
        ww = np.clip(vc / denom, 0.0, 1.0)
        # interior projection
        q = a + ab * vv[:, None] + ac * ww[:, None]
        # edge/vertex regions
        s_ab = np.clip(np.where(d1 - d3 != 0, d1 / np.where(d1 - d3 != 0, d1 - d3, 1.0), 0.0), 0.0, 1.0)
        s_ac = np.clip(np.where(d2 - d6 != 0, d2 / np.where(d2 - d6 != 0, d2 - d6, 1.0), 0.0), 0.0, 1.0)
        bc = c - b
        s_bc = np.clip(np.where((d4 - d3) + (d5 - d6) != 0,
                                (d4 - d3) / np.where((d4 - d3) + (d5 - d6) != 0, (d4 - d3) + (d5 - d6), 1.0),
                                0.0), 0.0, 1.0)
        cands = np.stack([q, a + ab * s_ab[:, None], a + ac * s_ac[:, None], b + bc * s_bc[:, None],
                          a, b, c], axis=1)
        dist = np.linalg.norm(cands - p, axis=2)
        inside = (va >= 0) & (vb >= 0) & (vc >= 0)
        dist[~inside, 0] = np.inf              # interior candidate only valid when inside
        return float(dist.min())


if __name__ == "__main__":
    import sys, time
    path = sys.argv[1]
    V, F = load_papa_mesh(path)
    print(f"{path}: {len(V)} verts, {len(F)} tris, bounds {V.min(0)} .. {V.max(0)}")
    m = CollisionMesh(V, F, scale=float(sys.argv[2]) if len(sys.argv) > 2 else 1.0)
    t0 = time.perf_counter()
    for _ in range(50):
        m.raycast((-5000.0, 0.0, 0.0), (1.0, 0.0, 0.0))
    print(f"raycast: {(time.perf_counter()-t0)/50*1000:.2f} ms")
