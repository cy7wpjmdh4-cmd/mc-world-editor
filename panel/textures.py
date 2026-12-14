# -*- coding: utf-8 -*-
"""真实方块贴图：从游戏资源包读 16x16 贴图，供 3D 贴图映射用"""
import os, zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
TEX_EXTRA = os.path.join(BASE, 'tex_extra')
GH = 'https://cdn.jsdelivr.net/gh/Mojang/bedrock-samples@main/resource_pack/textures/blocks/'
ZIP = os.environ.get('MC_RESOURCE_PACK') or ''
if not ZIP or not os.path.exists(ZIP):
    import glob
    for pat in (os.path.join(os.environ.get('APPDATA', ''), 'MinecraftPC_Netease_PB', 'storge', 'resource', '*.zip'),
                os.path.join(os.environ.get('APPDATA', ''), 'MinecraftPC_Netease_PB', 'resource_packs', '*.zip')):
        hit = sorted(glob.glob(pat), key=lambda p: -os.path.getsize(p))
        if hit:
            ZIP = hit[0]
            break
from build_colors import png_pixels
import colors as CL

_Z = None
_TEX = {}
_MISS = set()


def _zip():
    global _Z
    if _Z is None:
        _Z = zipfile.ZipFile(ZIP)
        _Z.name_by_base = {}
        for n in _Z.namelist():
            if '/blocks/' in n and n.lower().endswith('.png'):
                _Z.name_by_base[os.path.basename(n)[:-4]] = n
    return _Z


_TT = None


def tt_map():
    """官方 terrain_texture.json：方块 id -> 贴图文件名"""
    global _TT
    if _TT is not None:
        return _TT
    _TT = {}
    try:
        import json, re
        rawtxt = open(os.path.join(BASE, 'terrain_texture.json'), encoding='utf-8', errors='replace').read()
        rawtxt = re.sub(r'^\s*//.*$', '', rawtxt, flags=re.M)
        d = json.loads(rawtxt).get('texture_data') or {}
        for k, v in d.items():
            t = v.get('textures')
            if isinstance(t, list):
                t = t[0] if t else None
            if isinstance(t, dict):
                t = t.get('path')
            if not t:
                continue
            _TT[k] = str(t).split('/')[-1]
    except Exception:
        pass
    return _TT


def raw(tex_name, size=16):
    """返回 size x size 的 [(r,g,b)] 行优先列表；找不到返回 None"""
    key = (tex_name, size)
    if key in _TEX:
        return _TEX[key]
    if tex_name in _MISS:
        return None
    r = None
    local = os.path.join(TEX_EXTRA, tex_name + '.png')
    if os.path.exists(local):
        try:
            r = png_pixels(open(local, 'rb').read())
        except Exception:
            r = None
    if not r:
        z = _zip()
        path = z.name_by_base.get(tex_name)
        if not path:
            _MISS.add(tex_name)
            return None
        try:
            r = png_pixels(z.read(path))
        except Exception:
            _MISS.add(tex_name)
            return None
    if not r:
        _MISS.add(tex_name)
        return None
    w, h, ct, ch, rows, plte, trns = r
    px = []
    for y in range(h):
        line = rows[y]
        for x in range(w):
            o = x * ch
            if ct == 6:
                if line[o + 3] < 32:
                    px.append(None); continue
                px.append((line[o], line[o + 1], line[o + 2]))
            elif ct == 2:
                px.append((line[o], line[o + 1], line[o + 2]))
            elif ct == 0:
                v = line[o]; px.append((v, v, v))
            elif ct == 4:
                if line[o + 1] < 32:
                    px.append(None); continue
                v = line[o]; px.append((v, v, v))
            elif ct == 3:
                idx = line[o]
                if trns and idx < len(trns) and trns[idx] < 32:
                    px.append(None); continue
                px.append((plte[idx * 3], plte[idx * 3 + 1], plte[idx * 3 + 2]))
            else:
                px.append((128, 128, 128))
    # 最近邻缩放到 16x16（多数本来就是 16）
    if w != 16 or h != 16:
        out = []
        for y in range(16):
            for x in range(16):
                sx = min(w - 1, x * w // 16)
                sy = min(h - 1, y * h // 16)
                out.append(px[sy * w + sx])
        px = out
    # 透明像素保持 None（不用平均色）
    _TEX[key] = px
    return px


_SPECIAL_KEYS = ('grass_block','grass','oak_log','spruce_log','birch_log','jungle_log','acacia_log','dark_oak_log','quartz_block','sandstone','crafting_table','furnace','pumpkin','melon_block','tnt')


def faces(block):
    """方块 -> (顶面贴图, 侧面贴图)，走 colors 的候选解析"""
    n = block.replace('minecraft:', '')
    special = {
        'grass_block': ('grass_top', 'grass_side'),
        'grass': ('grass_top', 'grass_top'),
        'oak_log': ('log_oak_top', 'log_oak'),
        'spruce_log': ('log_spruce_top', 'log_spruce'),
        'birch_log': ('log_birch_top', 'log_birch'),
        'jungle_log': ('log_jungle_top', 'log_jungle'),
        'acacia_log': ('log_acacia_top', 'log_acacia'),
        'dark_oak_log': ('log_big_oak_top', 'log_big_oak'),
        'quartz_block': ('quartz_block_top', 'quartz_block_side'),
        'sandstone': ('sandstone_top', 'sandstone_normal'),
        'crafting_table': ('crafting_table_top', 'crafting_table_side'),
        'furnace': ('furnace_top', 'furnace_front_off'),
        'pumpkin': ('pumpkin_top', 'pumpkin_side'),
        'melon_block': ('melon_top', 'melon_side'),
        'tnt': ('tnt_top', 'tnt_side'),
    }
    if n in special:
        top, side = special[n]
        t_top = _tinted(raw(top) or raw(side), top)
        t_side = _tinted(raw(side) or raw(top), side)
        return t_top, t_side
    if n in EXTRA_SPECIAL:
        top, side = EXTRA_SPECIAL[n]
        t_top = _tinted(raw(top) or raw(side), top)
        t_side = _tinted(raw(side) or raw(top), side)
        if t_top or t_side:
            return t_top, t_side
    base = _strip_suffix(n)
    if base and base != n and base in _SPECIAL_KEYS:
        return faces('minecraft:' + base)
    tt = tt_map()
    for key in (n, base):
        if key and key in tt:
            t = raw(tt[key])
            if t:
                t = _tinted(t, tt[key])
                return t, t
    cands = CL._cands(n) or [n]
    for c in cands:
        t = raw(c)
        if t:
            t = _tinted(t, c)
            return t, t
    if base and base != n:
        return faces('minecraft:' + base)
    return None, None



_EXTRA_ADD = {
    'mycelium': ('mycelium_top', 'mycelium_side'),
    'purpur_stairs': ('purpur_block', 'purpur_block'),
    'purpur_slab': ('purpur_block', 'purpur_block'),
    'repeating_command_block': ('command_block', 'command_block'),
    'chain_command_block': ('command_block', 'command_block'),
    'brown_mushroom_block': ('mushroom_brown', 'mushroom_brown'),
    'red_mushroom_block': ('mushroom_red', 'mushroom_red'),
    'dispenser': ('dispenser_front_horizontal', 'dispenser_front_horizontal'),
    'twisting_vines': ('vine', 'vine'),
    'chiseled_quartz_block': ('quartz_block_chiseled', 'quartz_block_chiseled'),
    'quartz_pillar': ('quartz_block_lines', 'quartz_block_lines'),
    'normal_stone_stairs': ('stone', 'stone'),
    'normal_stone_slab': ('stone', 'stone'),
    'normal_stone_double_slab': ('stone', 'stone'),
}

GRASS = (0.57, 0.74, 0.35)
LEAF = (0.48, 0.70, 0.30)


def _gray(p):
    return max(p) - min(p) < 12


def _tinted(tex, tname):
    """草/树叶在材质包里是灰阶，按游戏生物群系色上色"""
    if not tex:
        return tex
    tn = tname or ''
    if 'grass' not in tn and 'leaves' not in tn and 'fern' not in tn:
        return tex
    solid = [p for p in tex if p]
    if not solid or not all(_gray(p) for p in solid[:20]):
        return tex
    k = GRASS if 'grass' in tn or 'fern' in tn else LEAF
    return [None if p is None else (int(p[0] * k[0]), int(p[1] * k[1]), int(p[2] * k[2])) for p in tex]


if __name__ == '__main__':
    top, side = faces('minecraft:grass_block')
    print('grass top', top[:3] if top else None)
    print('oak planks', faces('minecraft:oak_planks')[0][:2])

SUFFIX_STRIP = ('_double_slab', '_slab', '_stairs', '_button', '_pressure_plate',
                '_wall_banner', '_banner', '_wall_sign', '_sign', '_fence_gate',
                '_fence', '_door', '_trapdoor', '_carpet', '_pane', '_wall')

EXTRA_SPECIAL = {
    'podzol': ('dirt_podzol_top', 'dirt_podzol_side'),
    'mud': ('mud', 'mud'),
    'anvil': ('anvil_top_damaged_0', 'anvil_base'),
    'chipped_anvil': ('anvil_top_damaged_1', 'anvil_base'),
    'damaged_anvil': ('anvil_top_damaged_2', 'anvil_base'),
    'smithing_table': ('smithing_table_top', 'smithing_table_side'),
    'chest': ('chest_top', 'chest_side'),
    'trapped_chest': ('chest_top', 'chest_side'),
    'ender_chest': ('ender_chest_top', 'ender_chest_side'),
    'iron_door': ('door_iron_upper', 'door_iron_lower'),
    'command_block': ('command_block', 'command_block'),
    'repeating_command_block': ('command_block_repeating', 'command_block_repeating'),
    'chain_command_block': ('command_block_chain', 'command_block_chain'),
}


def _strip_suffix(n):
    for suf in SUFFIX_STRIP:
        if n.endswith(suf) and len(n) > len(suf):
            return n[:-len(suf)]
    return None


def ensure(tex_name, timeout=8):
    """缺贴图时从官方样例仓库抓一张，存到 tex_extra/"""
    os.makedirs(TEX_EXTRA, exist_ok=True)
    dst = os.path.join(TEX_EXTRA, tex_name + '.png')
    if os.path.exists(dst):
        return True
    try:
        import urllib.request
        req = urllib.request.Request(GH + tex_name + '.png', headers={'User-Agent': 'mc-panel'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
        if data[:8] == b'\x89PNG\r\n\x1a\n':
            open(dst, 'wb').write(data)
            _MISS.discard(tex_name)
            _TEX.pop((tex_name, 16), None)
            return True
    except Exception:
        return False
    return False


def faces_ensure(block):
    """faces() 的加强版：缺了就抓"""
    t, s2 = faces(block)
    if t:
        return t, s2
    n = block.replace('minecraft:', '')
    for cand in (n, n.replace('normal_stone', 'stone'), n.replace('smooth_stone', 'stone_smooth')):
        if ensure(cand):
            t2, s3 = faces(block)
            if t2:
                return t2, s3
    return None, None


EXTRA_SPECIAL.update(_EXTRA_ADD)
