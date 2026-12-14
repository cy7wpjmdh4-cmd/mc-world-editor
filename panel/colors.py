# -*- coding: utf-8 -*-
"""方块名 -> 真实颜色：用游戏材质平均色（colors_raw.json）

Bedrock 老命名（concrete_white / wool_colored_red / planks_oak / leaves_oak_opaque），
这里做名字映射；查不到时按"去掉后缀/换木种/同名族"降级，最后才用兜底色。
"""
import json, os

BASE = os.path.dirname(os.path.abspath(__file__))
RAW = json.load(open(os.path.join(BASE, 'colors_raw.json'), encoding='utf-8'))

C16 = ['white', 'orange', 'magenta', 'light_blue', 'yellow', 'lime', 'pink', 'gray',
       'light_gray', 'cyan', 'purple', 'blue', 'brown', 'green', 'red', 'black']
WOOD_ALIAS = {'oak': 'oak', 'spruce': 'spruce', 'birch': 'birch', 'jungle': 'jungle',
              'acacia': 'acacia', 'dark_oak': 'big_oak', 'cherry': 'cherry', 'mangrove': 'mangrove',
              'crimson': 'crimson', 'warped': 'warped', 'bamboo': 'bamboo',
              'pale_oak': 'pale_oak'}
SUFFIX = ('_stairs', '_slab', '_wall', '_fence_gate', '_fence', '_door', '_trapdoor',
          '_button', '_pressure_plate', '_hanging_sign', '_sign', '_carpet', '_pane',
          '_bars', '_pillar', '_wall_sign')
GRASS_TINT = (145, 189, 89)      # 平原草地色
LEAF_TINT = (96, 161, 60)
WATER_TINT = (63, 118, 228)

# 材质包里没有的常见新方块，给个接近的真实观感值
HAND = {
    'deepslate': [77, 77, 80], 'cobbled_deepslate': [74, 73, 76],
    'polished_deepslate': [70, 70, 73], 'deepslate_bricks': [70, 70, 73],
    'deepslate_tiles': [60, 60, 63], 'tuff': [108, 109, 102],
    'calcite': [223, 224, 220], 'dripstone_block': [134, 107, 92],
    'mud': [60, 57, 60], 'mud_bricks': [137, 103, 79], 'packed_mud': [142, 106, 79],
    'copper_block': [192, 107, 79], 'exposed_copper': [161, 125, 103],
    'weathered_copper': [108, 153, 110], 'oxidized_copper': [82, 162, 132],
    'cut_copper': [191, 106, 80], 'copper_grate': [190, 110, 85],
    'amethyst_block': [133, 97, 191], 'smooth_basalt': [72, 72, 78],
    'moss_block': [89, 109, 45], 'azalea_leaves': [92, 124, 52],
    'flowering_azalea_leaves': [112, 124, 68], 'mangrove_roots': [74, 60, 45],
    'sculk': [12, 28, 32], 'muddy_mangrove_roots': [70, 60, 48],
    'chiseled_bookshelf': [146, 116, 76], 'bamboo_block': [193, 173, 80],
}
CACHE = {}


def _avg(tex):
    return RAW.get(tex)


def _tint(rgb, tint, k=0.85):
    return [int(rgb[i] * (tint[i] / 255.0) * k + rgb[i] * (1 - k)) for i in range(3)]


def _is_gray(c):
    return max(c) - min(c) < 14


def _cands(n):
    """按可能性列出候选贴图名"""
    out = [n]
    # 颜色前缀 -> 贴图是"材质_颜色"
    for c in C16:
        if n.startswith(c + '_'):
            mat = n[len(c) + 1:]
            out += ['%s_%s' % (mat, c), '%s_colored_%s' % (mat, c),
                    '%s_stained_%s' % (mat, c), '%s_stained_hardened_%s' % (mat, c),
                    'hardened_clay_stained_%s' % c if mat in ('terracotta', 'hardened_clay') else '',
                    'glazed_terracotta_%s' % c if 'glazed' in mat else '']
    # 木种放前面
    for w, wb in WOOD_ALIAS.items():
        if n.startswith(w + '_'):
            tail = n[len(w) + 1:]
            if tail in ('planks', 'wood', 'log', 'stripped_log', 'stripped_wood'):
                out += ['planks_' + wb, 'log_' + wb, 'log_' + wb + '_top']
            if tail == 'leaves':
                out += ['leaves_' + wb + '_opaque', 'leaves_' + wb]
            if tail in ('trapdoor', 'door', 'fence', 'fence_gate', 'stairs', 'slab'):
                out += ['planks_' + wb]
    # 去后缀再试
    for suf in SUFFIX:
        if n.endswith(suf):
            out.append(n[:-len(suf)])
            out.append(n[:-len(suf)] + '_planks')
    # 常见别名
    alias = {
        'grass_block': 'grass_top', 'grass': 'grass_top', 'short_grass': 'grass_top',
        'tall_grass': 'double_plant_grass_carried', 'stone_bricks': 'stonebrick',
        'cobblestone': 'cobblestone', 'oak_leaves': 'leaves_oak_opaque',
        'snow_block': 'snow', 'water': 'water_still', 'flowing_water': 'water_flow',
        'lava': 'lava_still', 'flowing_lava': 'lava_flow',
        'netherrack': 'netherrack', 'quartz_block': 'quartz_block_side',
        'smooth_quartz': 'quartz_block_bottom', 'bricks': 'brick',
        'redstone_wire': 'redstone_dust_cross', 'tripwire': 'tripwire',
    }
    if n in alias:
        out.insert(0, alias[n])
    return [x for x in out if x and x in RAW]


def rgb(name):
    """返回 [r,g,b]"""
    if name in CACHE:
        return CACHE[name]
    n = name.replace('minecraft:', '')
    col = None
    for cand in _cands(n):
        c = _avg(cand)
        if not c:
            continue
        if _is_gray(c) and ('grass' in n or 'fern' in n):
            c = _tint(c, GRASS_TINT)
        elif _is_gray(c) and 'leaves' in n:
            c = _tint(c, LEAF_TINT)
        elif 'water' in n:
            c = _tint(c, WATER_TINT, 0.7)
        col = c
        break
    if col is None:
        base = n
        for suf in SUFFIX:
            if base.endswith(suf):
                base = base[:-len(suf)]
                break
        if base in HAND:
            col = HAND[base]
        elif base in RAW:
            col = RAW[base]
        else:
            # 关键词兜底：共享词根最多的贴图
            toks = set(base.split('_')) - {'block', 'stone', 'planks', 'wood'}
            best = None; score = 0
            for k, v in RAW.items():
                s = len(toks & set(k.split('_')))
                if s > score:
                    score = s; best = v
            col = best if score else [110, 112, 108]
    CACHE[name] = col
    return col


def hex_of(name):
    c = rgb(name)
    return '#%02x%02x%02x' % tuple(max(0, min(255, int(x))) for x in c)


if __name__ == '__main__':
    for t in ['minecraft:white_concrete', 'minecraft:red_wool', 'minecraft:grass_block',
              'minecraft:oak_planks', 'minecraft:deepslate', 'minecraft:oak_stairs',
              'minecraft:water', 'minecraft:glass', 'minecraft:polished_andesite_stairs',
              'minecraft:sea_lantern', 'minecraft:white_concrete_powder']:
        print(t, rgb(t), hex_of(t))
