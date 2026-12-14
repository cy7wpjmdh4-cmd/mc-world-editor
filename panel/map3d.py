# -*- coding: utf-8 -*-
"""3D 地图数据层：每列顶部高度 + 方块 id，以及贴图图集"""
import sys, os, struct, zlib, base64
from array import array

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import mapdata as MD

SKIP = {'minecraft:air', 'minecraft:cave_air', 'minecraft:void_air',
        'minecraft:structure_void', 'minecraft:light_block',
        'minecraft:barrier', 'minecraft:deny', 'minecraft:border_block'}


def area(db, x0, z0, w, h, ylo=-64, yhi=320):
    """返回 (heights int16[w*h], ids uint8[w*h], palette list)"""
    idx = MD.subs(db)
    hgt = array('h', [ylo - 1]) * (w * h)
    ids = bytearray(w * h)
    pal = []
    pmap = {}
    cx0, cx1 = x0 >> 4, (x0 + w - 1) >> 4
    cz0, cz1 = z0 >> 4, (z0 + h - 1) >> 4
    for cz in range(cz0, cz1 + 1):
        for cx in range(cx0, cx1 + 1):
            subs = idx.get((cx, cz)) or {}
            if not subs:
                continue
            done = set()
            for sy in range(yhi >> 4, (ylo >> 4) - 1, -1):
                v = subs.get(sy)
                if not v:
                    continue
                g = MD._grid(v)
                base_y = sy << 4
                for lz in range(16):
                    z = (cz << 4) + lz
                    if z < z0 or z >= z0 + h:
                        continue
                    row = (z - z0) * w
                    for lx in range(16):
                        x = (cx << 4) + lx
                        if x < x0 or x >= x0 + w:
                            continue
                        ci = x - x0
                        if (lx, lz) in done:
                            continue
                        nm = g[(lx << 8) | (lz << 4) | 15]
                        yy = 15
                        while yy >= 0 and g[(lx << 8) | (lz << 4) | yy] in SKIP:
                            yy -= 1
                        if yy < 0:
                            continue
                        nm = g[(lx << 8) | (lz << 4) | yy]
                        p = pmap.get(nm)
                        if p is None:
                            p = len(pal)
                            if p > 255:
                                p = 0
                            else:
                                pal.append(nm)
                                pmap[nm] = p
                        hgt[row + ci] = base_y + yy
                        ids[row + ci] = p
                        done.add((lx, lz))
                    if len(done) >= 256:
                        break
    return hgt, ids, pal


def _png(w, h, rgba):
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw += rgba[y * w * 4:(y + 1) * w * 4]
    def chunk(tag, data):
        crc = zlib.crc32(tag + data) % 0x100000000
        c = struct.pack('>I', len(data)) + tag + data
        return c + struct.pack('>I', crc)
    ihdr = struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) +
            chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


def atlas(pal, cols=16, tile=16):
    import textures as T
    import colors as CL

    def fallback(name):
        c = CL.rgb(name)
        if not c:
            return (200, 60, 200)
        if max(c) <= 1.01:
            return (int(c[0] * 255), int(c[1] * 255), int(c[2] * 255))
        return (int(c[0]), int(c[1]), int(c[2]))
    n = len(pal)
    rows = max(1, (n * 2 + cols - 1) // cols)
    W, H = cols * tile, rows * tile
    buf = bytearray(W * H * 4)
    tiles = {}
    for i, name in enumerate(pal):
        top, side = T.faces(name)
        for k, (img, t) in enumerate(((top, 'top'), (side, 'side'))):
            slot = i * 2 + k
            tx = (slot % cols) * tile
            ty = (slot // cols) * tile
            tiles.setdefault(name, {})[t] = [tx / W, ty / H, tile / W, tile / H]
            if not img:
                for yy in range(tile):
                    for xx in range(tile):
                        o = ((ty + yy) * W + tx + xx) * 4
                        buf[o] = 255; buf[o+1] = 0; buf[o+2] = 255; buf[o+3] = 255
                continue
            for yy in range(tile):
                src = img[yy * 16:(yy + 1) * 16]
                for xx in range(tile):
                    px = src[xx]
                    o = ((ty + yy) * W + tx + xx) * 4
                    if px is None:
                        buf[o] = 0; buf[o+1] = 0; buf[o+2] = 0; buf[o+3] = 0
                    else:
                        buf[o] = px[0]; buf[o+1] = px[1]; buf[o+2] = px[2]; buf[o+3] = 255
    return _png(W, H, buf), tiles


def vol(db, cx, cz, y0=0, ny=64):
    """返回 (ids uint8[16*16*ny], palette) —— 索引 = (y-y0)*256 + z*16 + x"""
    idx = MD.subs(db)
    subs = idx.get((cx, cz)) or {}
    ids = bytearray(16 * 16 * ny)
    pal = ['minecraft:air']
    pmap = {'minecraft:air': 0}
    sy0 = y0 >> 4
    sy1 = (y0 + ny - 1) >> 4
    for sy in range(sy0, sy1 + 1):
        v = subs.get(sy)
        if not v:
            continue
        g = MD._grid(v)
        base = (sy << 4) - y0
        for ly in range(16):
            yy = base + ly
            if yy < 0 or yy >= ny:
                continue
            off = yy * 256
            for lz in range(16):
                row = off + lz * 16
                go = (lz << 4) | ly
                for lx in range(16):
                    nm = g[(lx << 8) | go]
                    if nm in SKIP and nm != 'minecraft:air':
                        continue
                    p = pmap.get(nm)
                    if p is None:
                        p = len(pal)
                        if p > 255:
                            continue
                        pal.append(nm)
                        pmap[nm] = p
                    ids[row + lx] = p
    return bytes(ids), pal
