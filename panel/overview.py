# -*- coding: utf-8 -*-
"""全景图：所有白圈范围 + 外扩 pad，1 格 1 像素，输出 PNG 字节"""
import zlib, struct
import mapdata as MD
import colors as CL
import mapcolors as MC
import textures as TX


def extent(dbdir, y_mark=-61, pad=20):
    ls = MD.loops_of(dbdir, 'C', y_mark)
    if not ls:
        return None
    x0 = min(r['bbox'][0] for r in ls) - pad
    z0 = min(r['bbox'][1] for r in ls) - pad
    x1 = max(r['bbox'][2] for r in ls) + pad
    z1 = max(r['bbox'][3] for r in ls) + pad
    return [int(x0), int(z0), int(x1), int(z1)]


BG = (23, 27, 31)


def png(rows, pal, heights=None, ppb=2):
    """每格 ppb x ppb 像素，颜色取方块顶面贴图（真实材质）+ 高度明暗"""
    h = len(rows)
    w = len(rows[0]) if h else 0
    W, H = w * ppb, h * ppb
    buf = bytearray(W * H * 3)
    tex_cache = {}
    for j in range(h):
        line = rows[j]
        hrow = heights[j] if heights else None
        hprev = heights[j - 1] if (heights and j > 0) else None
        for i in range(w):
            c = line[i]
            name = pal[c]
            shade = MC.SHADES[MC.shade_index(hrow[i] if hrow else 0, hprev[i] if hprev else 0)] if (hrow and hprev) else 1.0
            if c == 0 or name == '.':
                col = BG
                tex = None
            else:
                if name not in tex_cache:
                    tex_cache[name] = TX.faces(name)[0]
                tex = tex_cache[name]
                if tex is None:
                    col = MC.cell_rgb(name, hrow[i] if hrow else 0, hprev[i] if hprev else 0)
                    tex = None
            for dy in range(ppb):
                ty = int((dy + 0.5) / ppb * 16)
                rowbase = ((j * ppb + dy) * W + i * ppb) * 3
                for dx in range(ppb):
                    if tex is not None:
                        tx = int((dx + 0.5) / ppb * 16)
                        p = tex[(ty << 4) | tx]
                        r, g, b = int(p[0] * shade), int(p[1] * shade), int(p[2] * shade)
                    else:
                        r, g, b = int(col[0] * shade), int(col[1] * shade), int(col[2] * shade)
                    o = rowbase + dx * 3
                    buf[o] = max(0, min(255, r)); buf[o + 1] = max(0, min(255, g)); buf[o + 2] = max(0, min(255, b))
    return _encode(W, H, buf)


def _encode(W, H, buf):
    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)
        raw += buf[y * stride:(y + 1) * stride]

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

    return (bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
            + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + chunk(b'IEND', b''))


def png(rows, pal, heights=None, ppb=2):
    """每格 ppb x ppb 像素，颜色取方块顶面贴图（真实材质）+ 高度明暗"""
    h = len(rows)
    w = len(rows[0]) if h else 0
    W, H = w * ppb, h * ppb
    buf = bytearray(W * H * 3)
    tex_cache = {}
    for j in range(h):
        line = rows[j]
        hrow = heights[j] if heights else None
        hprev = heights[j - 1] if (heights and j > 0) else None
        for i in range(w):
            c = line[i]
            name = pal[c]
            shade = MC.SHADES[MC.shade_index(hrow[i] if hrow else 0, hprev[i] if hprev else 0)] if (hrow and hprev) else 1.0
            if c == 0 or name == '.':
                col = BG
                tex = None
            else:
                if name not in tex_cache:
                    tex_cache[name] = TX.faces(name)[0]
                tex = tex_cache[name]
                if tex is None:
                    col = MC.cell_rgb(name, hrow[i] if hrow else 0, hprev[i] if hprev else 0)
                    tex = None
            for dy in range(ppb):
                ty = int((dy + 0.5) / ppb * 16)
                rowbase = ((j * ppb + dy) * W + i * ppb) * 3
                for dx in range(ppb):
                    if tex is not None:
                        tx = int((dx + 0.5) / ppb * 16)
                        p = tex[(ty << 4) | tx]
                        r, g, b = int(p[0] * shade), int(p[1] * shade), int(p[2] * shade)
                    else:
                        r, g, b = int(col[0] * shade), int(col[1] * shade), int(col[2] * shade)
                    o = rowbase + dx * 3
                    buf[o] = max(0, min(255, r)); buf[o + 1] = max(0, min(255, g)); buf[o + 2] = max(0, min(255, b))
    return _encode(W, H, buf)


def _encode(W, H, buf):
    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)
        raw += buf[y * stride:(y + 1) * stride]

    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)

    return (bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
            + chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + chunk(b'IEND', b''))


def extent(dbdir, y_mark=-61, pad=20):
    ls = MD.loops_of(dbdir, 'C', y_mark)
    if not ls:
        return None
    x0 = min(r['bbox'][0] for r in ls) - pad
    z0 = min(r['bbox'][1] for r in ls) - pad
    x1 = max(r['bbox'][2] for r in ls) + pad
    z1 = max(r['bbox'][3] for r in ls) + pad
    return [int(x0), int(z0), int(x1), int(z1)]


BG = (23, 27, 31)


def build(dbdir, pad=20, y_view=None, y_max=-20, ppb=2):
    """返回 (窗口, PNG 字节, 行数, 列数)"""
    win = extent(dbdir, pad=pad)
    if not win:
        return None, None, 0, 0
    x0, z0, x1, z1 = win
    rows, pal, hts = MD.tile(dbdir, x0, z0, x1, z1, 1, y_view, y_max)
    if len(pal) <= 1:           # 全空 = 库没读到，不能当结果用
        return win, None, len(rows), len(rows[0])
    return win, png(rows, pal, hts, ppb), len(rows), len(rows[0])
