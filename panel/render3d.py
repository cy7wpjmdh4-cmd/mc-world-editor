# -*- coding: utf-8 -*-
"""结构 3D 预览：把 bbox 内的方块体素化，等轴测投影 + 三面着色，输出 PNG

不依赖 PIL：自己往 RGB 缓冲里填平行四边形（画家算法，远->近）。
"""
import sys, os, json, zlib, struct

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import mapdata as MD
import colors as CL
import textures as TX

AIR = MD.AIR
SHADE_TOP, SHADE_LEFT, SHADE_RIGHT = 1.0, 0.80, 0.62
_FACES = {}


def load_voxels(dbdir, bb, y0, y1):
    idx = MD.subs(dbdir)
    vox = {}
    for cx in range(bb[0] >> 4, (bb[2] >> 4) + 1):
        for cz in range(bb[1] >> 4, (bb[3] >> 4) + 1):
            sy_map = idx.get((cx, cz)) or {}
            for sy in range(y0 // 16, (y1 // 16) + 1):
                v = sy_map.get(sy)
                if not v:
                    continue
                g = MD._grid(v)
                xs = range(max(bb[0], cx * 16), min(bb[2], cx * 16 + 15) + 1)
                zs = range(max(bb[1], cz * 16), min(bb[3], cz * 16 + 15) + 1)
                ys = range(max(y0, sy * 16), min(y1, sy * 16 + 15) + 1)
                for x in xs:
                    for z in zs:
                        base = ((x & 15) << 8) | ((z & 15) << 4)
                        for y in ys:
                            nm = g[base | (y - sy * 16)]
                            if nm not in AIR:
                                vox[(x, y, z)] = nm
    return vox


def render(vox, bb, y0, y1, yaw=0, max_w=760):
    """等轴测：sx=(x-z)*a, sy=(x+z)*b-(y-y0)*c"""
    w = bb[2] - bb[0] + 1
    d = bb[3] - bb[1] + 1
    h = y1 - y0 + 1
    a = 1.0
    b = 0.5
    c = 1.0
    span_x = (w + d) * a
    span_y = (w + d) * b + h * c
    s = min((max_w - 40) / max(1.0, span_x), (max_w * 0.72) / max(1.0, span_y))
    s = max(1.0, min(14.0, s))
    a *= s; b *= s; c *= s

    def proj(x, y, z):
        px = (x - z) * a
        py = (x + z) * b - (y - y0) * c
        return px, py

    # 先算范围
    pts = []
    for (x, y, z) in ((bb[0], y0, bb[1]), (bb[2] + 1, y0, bb[1]),
                      (bb[0], y0, bb[3] + 1), (bb[2] + 1, y0, bb[3] + 1),
                      (bb[0], y1 + 1, bb[1]), (bb[2] + 1, y1 + 1, bb[3] + 1)):
        pts.append(proj(x, y, z))
    minx = min(p[0] for p in pts); maxx = max(p[0] for p in pts)
    miny = min(p[1] for p in pts); maxy = max(p[1] for p in pts)
    W = int(maxx - minx) + 24
    H = int(maxy - miny) + 24
    offx = -minx + 12
    offy = -miny + 12

    buf = bytearray(b'\x17\x1b\x1f' * (W * H))
    zbuf = [-1e9] * (W * H)

    def fill_quad(p1, p2, p3, p4, color, depth):
        """标准凸四边形扫描线填充：每行求与四条边的交点，取最小/最大 x"""
        pts = (p1, p2, p3, p4)
        ys = [p[1] for p in pts]
        ylo = max(0, int(min(ys)))
        yhi = min(H - 1, int(max(ys)))
        r, g, b2 = color
        for yy in range(ylo, yhi + 1):
            sy = yy + 0.5
            xs = []
            for i in range(4):
                ax, ay = pts[i]
                bx, by = pts[(i + 1) % 4]
                if (ay <= sy < by) or (by <= sy < ay):
                    t = (sy - ay) / (by - ay)
                    xs.append(ax + (bx - ax) * t)
            if len(xs) < 2:
                continue
            a0 = max(0, int(min(xs) + 0.5))
            a1 = min(W - 1, int(max(xs) - 0.5))
            if a1 < a0:
                continue
            base = yy * W
            for xx in range(a0, a1 + 1):
                k = base + xx
                if depth > zbuf[k]:
                    zbuf[k] = depth
                    o = k * 3
                    buf[o] = r; buf[o + 1] = g; buf[o + 2] = b2

    def fill_tex(P0, P1, P2, P3, tex, shade, depth):
        """平行四边形贴图填充：屏幕像素反算 (u,v)，采样 16x16 贴图"""
        p0x, p0y = P0
        ux, uy = P1[0] - p0x, P1[1] - p0y      # u 方向（宽）
        vx, vy = P3[0] - p0x, P3[1] - p0y      # v 方向（高）
        det = ux * vy - uy * vx
        if abs(det) < 1e-6:
            return
        xs = (P0[0], P1[0], P2[0], P3[0]); ys = (P0[1], P1[1], P2[1], P3[1])
        xa = max(0, int(min(xs))); xb = min(W - 1, int(max(xs)) + 1)
        ya = max(0, int(min(ys))); yb = min(H - 1, int(max(ys)) + 1)
        for yy in range(ya, yb + 1):
            base = yy * W
            py = yy + 0.5 - p0y
            for xx in range(xa, xb + 1):
                px = xx + 0.5 - p0x
                u = (px * vy - py * vx) / det
                v = (ux * py - uy * px) / det
                if u < 0 or u >= 1 or v < 0 or v >= 1:
                    continue
                k = base + xx
                if depth <= zbuf[k]:
                    continue
                tx = int(u * 16); ty = int(v * 16)
                c = tex[(ty << 4) | tx]
                zbuf[k] = depth
                o = k * 3
                buf[o] = int(c[0] * shade); buf[o + 1] = int(c[1] * shade); buf[o + 2] = int(c[2] * shade)

    # 画家算法：先远后近（x+z 小的在后面），同层先低后高
    order = sorted(vox.keys(), key=lambda p: (p[0] + p[2], p[1]))
    for (x, y, z) in order:
        nm = vox[(x, y, z)]
        col = CL.rgb(nm)
        up = (x, y + 1, z) in vox
        px_ = (x + 1, y, z) in vox
        pz_ = (x, y, z + 1) in vox
        dep = (x + z) * 1000 + y * 4

        cx0, cy0 = proj(x, y, z)
        cx1, cy1 = proj(x + 1, y, z)
        cx2, cy2 = proj(x + 1, y, z + 1)
        cx3, cy3 = proj(x, y, z + 1)
        tx0, ty0 = proj(x, y + 1, z)
        tx1, ty1 = proj(x + 1, y + 1, z)
        tx2, ty2 = proj(x + 1, y + 1, z + 1)
        tx3, ty3 = proj(x, y + 1, z + 1)

        t_top, t_side = TX.faces(nm) if nm not in _FACES else _FACES[nm]
        _FACES[nm] = (t_top, t_side)
        if not up:      # 顶面
            P0 = (tx3 + offx, ty3 + offy); P1 = (tx2 + offx, ty2 + offy)
            P2 = (tx1 + offx, ty1 + offy); P3 = (tx0 + offx, ty0 + offy)
            if t_top:
                fill_tex(P0, P1, P2, P3, t_top, SHADE_TOP, dep + 3)
            else:
                fill_quad(P0, P1, P2, P3, (int(col[0] * SHADE_TOP), int(col[1] * SHADE_TOP), int(col[2] * SHADE_TOP)), dep + 3)
        if not pz_:     # +z 面（右）
            P0 = (cx3 + offx, cy3 + offy); P1 = (cx2 + offx, cy2 + offy)
            P2 = (tx2 + offx, ty2 + offy); P3 = (tx3 + offx, ty3 + offy)
            if t_side:
                fill_tex(P0, P1, P2, P3, t_side, SHADE_RIGHT, dep + 2)
            else:
                fill_quad(P0, P1, P2, P3, (int(col[0] * SHADE_RIGHT), int(col[1] * SHADE_RIGHT), int(col[2] * SHADE_RIGHT)), dep + 2)
        if not px_:     # +x 面（左）
            P0 = (cx1 + offx, cy1 + offy); P1 = (cx2 + offx, cy2 + offy)
            P2 = (tx2 + offx, ty2 + offy); P3 = (tx1 + offx, ty1 + offy)
            if t_side:
                fill_tex(P0, P1, P2, P3, t_side, SHADE_LEFT, dep + 1)
            else:
                fill_quad(P0, P1, P2, P3, (int(col[0] * SHADE_LEFT), int(col[1] * SHADE_LEFT), int(col[2] * SHADE_LEFT)), dep + 1)

    return W, H, buf


def png(W, H, buf):
    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)
        raw += buf[y * stride:(y + 1) * stride]

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + chunk(b'IEND', b''))


def rotate_vox(vox, bb, yaw):
    """按 90 度倍数旋转体素，返回 (新体素, 新 bbox)"""
    if yaw % 360 == 0:
        return vox, bb
    x0, z0, x1, z1 = bb
    w = x1 - x0 + 1
    d = z1 - z0 + 1
    out = {}
    for (x, y, z), nm in vox.items():
        lx, lz = x - x0, z - z0
        if yaw == 90:
            nx, nz = lz, w - 1 - lx
            nb = [x0, z0, x0 + d - 1, z0 + w - 1]
        elif yaw == 180:
            nx, nz = w - 1 - lx, d - 1 - lz
            nb = bb
        else:  # 270
            nx, nz = d - 1 - lz, lx
            nb = [x0, z0, x0 + d - 1, z0 + w - 1]
        out[(x0 + nx, y, z0 + nz)] = nm
    return out, nb


def build(dbdir, bb, y0, y1, yaw=0, max_w=760):
    vox = load_voxels(dbdir, bb, y0, y1)
    if not vox:
        return None
    vox, bb2 = rotate_vox(vox, bb, yaw)
    W, H, buf = render(vox, bb2, y0, y1, yaw, max_w)
    return png(W, H, buf)


if __name__ == '__main__':
    db = sys.argv[1]
    bb = [int(v) for v in sys.argv[2:6]]
    y0, y1 = int(sys.argv[6]), int(sys.argv[7])
    out = sys.argv[8] if len(sys.argv) > 8 else 'demo3d.png'
    data = build(db, bb, y0, y1)
    open(out, 'wb').write(data)
    print('写出', out, len(data), '字节')
