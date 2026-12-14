# -*- coding: utf-8 -*-
"""成片迁移用的地图数据：一次建索引，之后按需取窗口；标记层单独算并缓存。

对外：
  subs(dbdir)                  {(cx,cz): {sy: 最新 subchunk 值}}   带缓存
  tile(dbdir, x0,z0,x1,z1,scale)  仅算窗口地表（每窗口缓存）
  marker_layer(dbdir, y_mark)  标记层坐标（全局，缓存，较慢 ~15s）
  loops_of(dbdir, color, y_mark)   闭环候选
  suggest_center(dbdir)        白圈最大片区重心
"""
import os, sys, struct
from collections import defaultdict, deque

AIR = ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air')
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(BASE))
import chunk_parse as cp
import sst_write as sw
import sst_rewrite2 as R
import worldview as WV

COLORS = {
    'g': '#7c9b58', 'm': '#8d8d78', 'd': '#86674a', 'k': '#8a8e93', 's': '#c4b98c',
    'w': '#47789c', 'l': '#bd6038', 't': '#5a8447', 'o': '#a37f4d',
    'C': '#e3e3dc', 'G': '#588a38', 'L': '#8bc23b', 'R': '#9d3939', 'B': '#39569d',
    'K': '#292930', 'Y': '#c2bb46', 'O': '#ad6c2c', 'A': '#398690', 'P': '#764690',
    'E': '#c18ba0', 'N': '#585c60', 'n': '#a1a4a7', 'r': '#664630', 'M': '#9a4690',
    'z': '#8a8172', 'D': '#a83838', 'q': '#d8d4ca', 'p': '#946694', 'c': '#856647',
    'i': '#b6d0d7', 'v': '#d9e1e4', 'b': '#906a64', '?': '#50545a', '.': '#262c32',
}

def code_of(nm):
    if nm in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'):
        return '.'
    if nm == 'minecraft:deny':
        return 'D'
    b = nm[10:] if nm.startswith('minecraft:') else nm
    if 'green_concrete' in b: return 'G'
    if 'lime_concrete' in b: return 'L'
    if 'white_concrete' in b: return 'C'
    if 'red_concrete' in b: return 'R'
    if 'blue_concrete' in b: return 'B'
    if 'black_concrete' in b: return 'K'
    if 'yellow_concrete' in b: return 'Y'
    if 'orange_concrete' in b: return 'O'
    if 'cyan_concrete' in b: return 'A'
    if 'purple_concrete' in b: return 'P'
    if 'pink_concrete' in b: return 'E'
    if 'gray_concrete' in b or 'grey_concrete' in b: return 'N'
    if 'brown_concrete' in b: return 'r'
    if 'magenta_concrete' in b: return 'M'
    if 'concrete' in b: return 'z'
    for key, cc in (
        ('grass_block', 'g'), ('mycelium', 'm'), ('podzol', 'g'), ('dirt', 'd'),
        ('grass_path', 'd'), ('farmland', 'd'), ('grass', 'g'), ('fern', 'g'),
        ('moss_block', 'g'), ('sand', 's'), ('gravel', 's'), ('sandstone', 's'),
        ('stone', 'k'), ('andesite', 'k'), ('granite', 'k'), ('diorite', 'k'),
        ('blackstone', 'k'), ('deepslate', 'k'), ('cobblestone', 'k'), ('tuff', 'k'),
        ('water', 'w'), ('lava', 'l'), ('ice', 'v'), ('snow', 'v'),
        ('leaves', 't'), ('log', 't'), ('wood', 't'), ('sapling', 't'), ('azalea', 't'),
        ('planks', 'o'), ('stairs', 'o'), ('slab', 'o'), ('fence', 'o'),
        ('quartz', 'q'), ('purpur', 'p'), ('brick', 'b'), ('glass', 'i'),
        ('iron_bars', 'c'), ('gold', 'c'), ('copper', 'c'), ('iron', 'c'),
        ('wool', 'z'), ('terracotta', 'z'), ('carpet', 'z'), ('chest', 'z'),
        ('frame', 'z'), ('rail', 'z'), ('redstone', 'z'), ('light_block', 'z'),
        ('border_block', 'D'), ('structure', 'z'), ('bed', 'z'), ('banner', 'z'),
    ):
        if key in b:
            return cc
    return '?'

def _grid(v):
    ver, sy, layers = sw.split_sub(v)
    L = layers[0]
    if L['bits'] == 0:
        nm, _ = R.pal_single(L['pal_raw'])
        return [nm] * 4096
    names = [e[0] for e in L['ents']]
    return [names[i] for i in L['idx']]

def _sig(dbdir):
    """库签名：.ldb / .log / MANIFEST 任一变化都会让缓存失效。
    （旧版只看 .ldb：WAL 写入后签名不变，面板会一直显示改之前的旧数据）"""
    return WV.signature(dbdir)

_IDX = {}
def subs(dbdir):
    """{(cx,cz): {sy: 最新 subchunk 值}}（主世界）。
    经 WorldView 读取：合并 WAL、按 seq 取最新、删除标记生效、忽略过期 .ldb。"""
    key = (dbdir, _sig(dbdir))
    if key in _IDX:
        return _IDX[key]
    view = WV.WorldView(dbdir, key_filter=WV.is_subchunk_key)
    idx = defaultdict(dict)
    for c, sy_map in view.subchunks(dim=0).items():
        idx[c] = sy_map
    _IDX.clear()
    _IDX[key] = idx
    return idx

# ---------- 单列堆叠（诊断用：看某列从顶到底是什么） ----------
def column(dbdir, x, z, y_max=0):
    idx = subs(dbdir)
    sy_map = idx.get((x >> 4, z >> 4)) or {}
    out = []
    for sy in sorted(sy_map, reverse=True):
        g = _grid(sy_map[sy])
        for yo in range(15, -1, -1):
            y = sy * 16 + yo
            if y > y_max or y < -64:
                continue
            nm = g[((x & 15) << 8) | ((z & 15) << 4) | yo]
            if nm not in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'):
                out.append([y, nm])
    return out[:24]

# ---------- 窗口地表（按窗口缓存） ----------
_TILE = {}
def tile(dbdir, x0, z0, x1, z1, scale=2, y_view=None, y_max=320):
    """返回 (rows, palette, heights)
    rows     每行 bytes（调色板索引）
    palette  方块名列表，palette[0] = '.'（空）
    heights  每行的高度数组（int，-999=空）
    """
    idx = subs(dbdir)
    key = ('t6', dbdir, x0, z0, x1, z1, scale, y_view, y_max, _sig(dbdir))
    if key in _TILE:
        return _TILE[key]
    need = set()
    for x in range(x0, x1 + 1, scale):
        for z in range(z0, z1 + 1, scale):
            need.add((x >> 4, z >> 4))
    grids = {}
    for c in need:
        grids[c] = {sy: _grid(v) for sy, v in (idx.get(c) or {}).items()}

    pal = ['.']
    pidx = {'.': 0}
    rows = []
    heights = []
    z = z0
    while z <= z1:
        row = bytearray()
        hrow = []
        x = x0
        while x <= x1:
            gs = grids.get((x >> 4, z >> 4))
            nm = '.'
            hh = -999
            if gs:
                if y_view is not None:
                    sy = y_view // 16
                    g = gs.get(sy)
                    if g is not None:
                        v = g[((x & 15) << 8) | ((z & 15) << 4) | (y_view - sy * 16)]
                        if v not in AIR:
                            nm = v
                            hh = y_view
                else:
                    i = ((x & 15) << 8) | ((z & 15) << 4)
                    for sy in sorted(gs, reverse=True):
                        if sy * 16 > y_max:
                            continue
                        g = gs[sy]
                        hit = None
                        for yo in range(15, -1, -1):
                            if sy * 16 + yo > y_max:
                                continue
                            v = g[i | yo]
                            if v not in AIR:
                                hit = (sy * 16 + yo, v)
                                break
                        if hit:
                            hh, nm = hit
                            break
            k = pidx.get(nm)
            if k is None:
                if len(pal) < 250:
                    k = len(pal); pidx[nm] = k; pal.append(nm)
                else:
                    k = 0
            row.append(k)
            hrow.append(hh)
            x += scale
        rows.append(bytes(row))
        heights.append(hrow)
        z += scale
    _TILE.clear()
    _TILE[key] = (rows, pal, heights)
    return rows, pal, heights

# ---------- 标记层（全局，缓存） ----------
_MARK = {}
def marker_layer(dbdir, y_mark=-61):
    key = ('m', dbdir, y_mark, _sig(dbdir))
    if key in _MARK:
        return _MARK[key]
    idx = subs(dbdir)
    marks = defaultdict(set)
    sy = y_mark // 16
    for c, sy_map in idx.items():
        v = sy_map.get(sy)
        if v is None:
            continue
        g = _grid(v)
        yo = y_mark - sy * 16
        yo2 = yo - 1
        for x in range(16):
            for z in range(16):
                i = (x << 8) | (z << 4)
                cc = code_of(g[i | yo])
                if cc in ('G', 'C', 'L', 'D'):
                    marks[cc].add((c[0] * 16 + x, c[1] * 16 + z))
                if 0 <= yo2 < 16 and g[i | yo2] == 'minecraft:deny':
                    marks['d'].add((c[0] * 16 + x, c[1] * 16 + z))
    _MARK.clear()
    _MARK[key] = marks
    return marks

def loops_of(dbdir, color_code, y_mark=-61, with_cells=False):
    marks = marker_layer(dbdir, y_mark)
    wall = set(marks.get(color_code, ())) & set(marks.get('d', ()))
    if not wall:
        return []
    xs = [p[0] for p in wall]; zs = [p[1] for p in wall]
    minx, maxx, minz, maxz = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
    w, h = maxx - minx + 1, maxz - minz + 1
    g = bytearray(w * h)
    for x, z in wall:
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
    seen = bytearray(w * h); out = []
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
                cx = [p[0] for p in cell]; cz = [p[1] for p in cell]
                item = {'area': len(cell),
                        'bbox': [min(cx), min(cz), max(cx), max(cz)]}
                if with_cells:
                    item['cells'] = cell
                out.append(item)
    out.sort(key=lambda r: -r['area'])
    return out

def suggest_center(dbdir, y_mark=-61):
    ls = loops_of(dbdir, 'C', y_mark)
    if ls:
        x0, z0, x1, z1 = ls[0]['bbox']
        return [(x0 + x1) // 2, (z0 + z1) // 2]
    return [0, 0]


# ---------- 单格查询（保存结构用，保留原始状态字节） ----------
_SUB_PARSE = {}


def block_at(idx, key):
    """返回 (方块名, 原始状态字节) 或 None"""
    x, y, z = key
    c = (x >> 4, z >> 4)
    sy = y // 16
    v = (idx.get(c) or {}).get(sy)
    if v is None:
        return None
    k = id(v)
    sub = _SUB_PARSE.get(k)
    if sub is None:
        try:
            import sst_write as SW
            sub = SW.split_sub(v)
        except Exception:
            return None
        if len(_SUB_PARSE) > 3000:
            _SUB_PARSE.clear()
        _SUB_PARSE[k] = sub
    ver, sy2, layers = sub
    if not layers:
        return None
    L = layers[0]
    i = ((x & 15) << 8) | ((z & 15) << 4) | (y - sy * 16)
    if L['bits'] == 0:
        raw = L['pal_raw']
        try:
            import chunk_parse as cp
            dct, _ = cp.nbt_compound(raw, 1)
            return dct.get('name', ''), raw
        except Exception:
            return None
    pidx = L['idx'][i] if L['idx'] else 0
    if pidx >= len(L['ents']):
        return None
    nm, raw = L['ents'][pidx]
    return nm, raw


_BE = {}


def _parse_nbt_list(v):
    """把一个值里的多个 NBT 记录逐一解析，返回 [(原始字节, dict)]"""
    import chunk_parse as cp
    out = []
    pos = 0
    n = len(v)
    while pos + 3 <= n:
        if v[pos] != 0x0a:
            break
        st = pos
        nl = v[pos + 1] | (v[pos + 2] << 8)
        p = pos + 3 + nl
        try:
            d, end = cp.nbt_compound(v, p)
        except Exception:
            break
        if end <= st:
            break
        out.append((v[st:end], d))
        pos = end
    return out




def _be_key(uk):
    p = WV.parse_chunk_key(uk)
    if p is None or p[3] != WV.TAG_BLOCK_ENTITY:
        return None
    return p[2], p[0], p[1]


def be_index(dbdir, only=None):
    """{(dim, cx, cz): [(原始NBT, (x,y,z), dict)]}
    经 WorldView：.ldb 与 WAL 统一按 seq 取最新，删除标记生效。"""
    key = (dbdir, _sig(dbdir), tuple(only) if only else None)
    if key in _BE:
        return _BE[key]
    view = WV.WorldView(dbdir, key_filter=lambda uk: _be_key(uk) is not None)
    out = defaultdict(list)
    for uk, v in view.items():
        if only and not any(w in v for w in only):
            continue
        items = []
        for raw, d in _parse_nbt_list(v):
            x = d.get('x'); y = d.get('y'); z = d.get('z')
            if isinstance(x, int) and isinstance(y, int) and isinstance(z, int):
                items.append((raw, (x, y, z), d))
        if items:
            out[_be_key(uk)] = items
    _BE.clear()
    _BE[key] = out
    return out


def block_entities(dbdir, cx, cz, dim=0):
    # be_index 的键是 (dim, cx, cz)；旧版用 (cx, cz) 去查，永远返回空列表
    return be_index(dbdir).get((dim, cx, cz), [])


_ENT = {}


def entity_index(dbdir, only=None):
    """[(pos, identifier, dict, dim)]  经 WorldView，按 actorprefix 键取最新、删除生效"""
    key = (dbdir, _sig(dbdir), tuple(only) if only else None)
    if key in _ENT:
        return _ENT[key]
    view = WV.WorldView(dbdir, key_filter=lambda uk: uk.startswith(b'actorprefix'))
    res = []
    for uk, v in view.items():
        if only and not any(w in v for w in only):
            continue
        try:
            items = _parse_nbt_list(v)
        except Exception:
            continue
        for raw, d in items:
            ident = d.get('identifier') or ''
            p3 = d.get('Pos')
            if isinstance(p3, list) and len(p3) == 3:
                pos = [int(round(p3[0])), int(round(p3[1])), int(round(p3[2]))]
            else:
                pos = [d.get('x', 0), d.get('y', 0), d.get('z', 0)]
            res.append((pos, ident, d, int(d.get('DimensionId', 0) or 0)))
    _ENT.clear()
    _ENT[key] = res
    return res
