# -*- coding: utf-8 -*-
"""成片迁移的数据层（只读部分 + 迁移执行）

标记规则（与白混凝土那套同构）：
    标记色混凝土 @ y_mark  +  其正下方 y_mark-1 是 deny
    闭环内部 = 该建筑的平面范围
    迁移后标记还原：混凝土 -> 草方块，deny -> 泥土

本文件只负责计算与迁移，不碰 HTTP。
"""
import os, sys, struct, zlib
from collections import defaultdict, deque, Counter

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(BASE))
import chunk_parse as cp
import sst_write as sw
import sst_rewrite2 as R

# ---------- subchunk 索引 ----------
def sub_index(dbdir):
    """chunk(x,z) -> {sub_y: (seq, value)}，同 sub_y 取最新 seq"""
    idx = defaultdict(dict)
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(dbdir, fn)):
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) != 10 or uk[8] != 0x2f:
                continue
            c = (struct.unpack('<i', uk[0:4])[0], struct.unpack('<i', uk[4:8])[0])
            sy = struct.unpack('<b', uk[9:10])[0]
            seq = int.from_bytes(k[-8:-1], 'little')
            old = idx[c].get(sy)
            if old is None or seq > old[0]:
                idx[c][sy] = (seq, v)
    return idx

def grid_of(v):
    """subchunk 值 -> (names[4096], idx[4096] 或 None)"""
    ver, sy, layers = sw.split_sub(v)
    L = layers[0]
    if L['bits'] == 0:
        nm, _ = R.pal_single(L['pal_raw'])
        return [nm] * 4096, None
    names = [e[0] for e in L['ents']]
    return [names[i] for i in L['idx']], list(L['idx'])

# ---------- 标记扫描：按闭环分组 ----------
def scan_loops(idx, y_mark, color, need_deny_below=True):
    """找出 color 在 y_mark 上构成的闭环，返回每个环的内部格集合"""
    wall = set()
    deny = set()
    for (cx, cz), subs in idx.items():
        for sy, (seq, v) in subs.items():
            if sy * 16 > y_mark or sy * 16 + 15 < y_mark:
                continue
            g, _ = grid_of(v)
            yo = y_mark - sy * 16
            yo2 = y_mark - 1 - sy * 16
            for x in range(16):
                for z in range(16):
                    nm = g[(x << 8) | (z << 4) | yo]
                    if nm == color:
                        wall.add((cx * 16 + x, cz * 16 + z))
                    if need_deny_below and 0 <= yo2 < 16:
                        if g[(x << 8) | (z << 4) | yo2] == 'minecraft:deny':
                            deny.add((cx * 16 + x, cz * 16 + z))
    if not wall:
        return [], wall, deny
    if need_deny_below:
        wall = wall & deny          # 只有脚下是 deny 的才算标记
        if not wall:
            return [], wall, deny
    xs = [p[0] for p in wall]; zs = [p[1] for p in wall]
    minx, maxx, minz, maxz = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
    w, h = maxx - minx + 1, maxz - minz + 1
    g = bytearray(w * h)
    for x, z in wall:
        if minx <= x <= maxx and minz <= z <= maxz:
            g[(x - minx) + (z - minz) * w] = 1
    outside = bytearray(w * h); q = deque()
    for i in range(w):
        for j in (0, h - 1):
            k = i + j * w
            if not g[k] and not outside[k]:
                outside[k] = 1; q.append((i, j))
    for j in range(h):
        for i in (0, w - 1):
            k = i + j * w
            if not g[k] and not outside[k]:
                outside[k] = 1; q.append((i, j))
    while q:
        i, j = q.popleft()
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ni, nj = i + di, j + dj
            if 0 <= ni < w and 0 <= nj < h:
                k = ni + nj * w
                if not g[k] and not outside[k]:
                    outside[k] = 1; q.append((ni, nj))
    seen = bytearray(w * h); loops = []
    for j in range(h):
        for i in range(w):
            k = i + j * w
            if g[k] or outside[k] or seen[k]:
                continue
            cell = set(); q = deque([(i, j)]); seen[k] = 1
            while q:
                a, b = q.popleft(); cell.add((a + minx, b + minz))
                for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    na, nb = a + da, b + db
                    if 0 <= na < w and 0 <= nb < h:
                        kk = na + nb * w
                        if not g[kk] and not outside[kk] and not seen[kk]:
                            seen[kk] = 1; q.append((na, nb))
            if len(cell) >= 4:
                loops.append(cell)
    return loops, wall, deny

def top_y(idx, x, z, y_from=200, y_to=-64):
    """某列的顶层非空气方块 (y, name)"""
    cx, cz = x >> 4, z >> 4
    subs = idx.get((cx, cz))
    if not subs:
        return None, 'minecraft:air'
    for sy in sorted(subs, reverse=True):
        if sy * 16 + 15 < y_to:
            continue
        g, _ = grid_of(subs[sy][1])
        for yo in range(15, -1, -1):
            y = sy * 16 + yo
            if y < y_to or y > y_from:
                continue
            nm = g[((x & 15) << 8) | ((z & 15) << 4) | yo]
            if nm not in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'):
                return y, nm
    return None, 'minecraft:air'

def column_codes(idx, x0, z0, x1, z1, scale=2, y_from=200, y_to=-64):
    """把平面区域压成地表色彩码（每 scale 格取一格）"""
    CAT = [
        ('grass_block', 'g'), ('mycelium', 'm'), ('podzol', 'g'), ('dirt', 'd'),
        ('sand', 's'), ('gravel', 's'), ('stone', 'k'), ('andesite', 'k'), ('granite', 'k'),
        ('diorite', 'k'), ('cobblestone', 'k'), ('deepslate', 'k'),
        ('water', 'w'), ('lava', 'l'), ('leaves', 't'), ('log', 't'), ('planks', 'o'),
        ('white_concrete', 'C'), ('green_concrete', 'G'), ('lime_concrete', 'L'),
        ('red_concrete', 'R'), ('blue_concrete', 'B'), ('black_concrete', 'K'),
        ('yellow_concrete', 'Y'), ('orange_concrete', 'O'), ('cyan_concrete', 'A'),
        ('purple_concrete', 'P'), ('pink_concrete', 'E'), ('gray_concrete', 'N'),
        ('light_gray_concrete', 'n'), ('brown_concrete', 'r'), ('magenta_concrete', 'M'),
        ('concrete', 'z'), ('wool', 'z'), ('terracotta', 'z'),
        ('deny', 'D'), ('glass', 'i'), ('snow', 'v'), ('ice', 'v'),
        ('brick', 'b'), ('quartz', 'q'), ('purpur', 'p'), ('copper', 'c'),
        ('iron', 'c'), ('gold', 'c'), ('chest', 'z'), ('frame', 'z'),
    ]
    def code(nm):
        if nm in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'):
            return '.'
        base = nm[10:] if nm.startswith('minecraft:') else nm
        for key, cc in CAT:
            if key in base:
                return cc
        return '?'
    rows = []
    z = z0
    while z <= z1:
        row = []
        x = x0
        while x <= x1:
            best = None
            for dz in range(scale):
                for dx in range(scale):
                    y, nm = top_y(idx, x + dx, z + dz, y_from, y_to)
                    if nm != 'minecraft:air' and (best is None or (y or -999) > best[0]):
                        best = (y or -999, nm)
            row.append(code(best[1]) if best else '.')
            x += scale
        rows.append(''.join(row))
        z += scale
    return rows

# ---------- 方块实体 ----------
def parse_be_list(v):
    """0x31 值 -> [(start, end, nbt dict)]；多个 NBT 首尾相接"""
    out = []
    p = 0
    while p < len(v):
        start = p
        try:
            d, p2 = cp.nbt_compound(v, p)
        except Exception:
            break
        if not isinstance(d, dict):
            break
        out.append((start, p2, d))
        p = p2
    return out

def scan_bes(idx_be, box):
    """返回落在 box 里的方块实体 [(key, (s,e,raw,dct))]"""
    x0, y0, z0, x1, y1, z1 = box
    hits = []
    for key, (cx, cz), lst in idx_be:
        for item in lst:
            d = item[2]
            try:
                bx, by, bz = int(d.get('x')), int(d.get('y')), int(d.get('z'))
            except Exception:
                continue
            if x0 <= bx <= x1 and y0 <= by <= y1 and z0 <= bz <= z1:
                hits.append((key, (cx, cz), item))
    return hits

def be_index(dbdir):
    """[(key, (cx,cz), [(s,e,dict)])]，key 为该 chunk 最新那条 0x31"""
    best = {}
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(dbdir, fn)):
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) != 9 or uk[8] != 0x31:
                continue
            c = (struct.unpack('<i', uk[0:4])[0], struct.unpack('<i', uk[4:8])[0])
            seq = int.from_bytes(k[-8:-1], 'little')
            if c not in best or seq > best[c][0]:
                best[c] = (seq, v)
    return [(k, c, parse_be_list(v)) for c, (seq, v) in best.items()]
