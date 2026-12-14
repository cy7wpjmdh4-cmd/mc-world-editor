# -*- coding: utf-8 -*-
"""Minecraft 地图上色逻辑：64 色地图调色板 + 高度差明暗（4 档）

游戏地图（MapItem）的颜色来自方块的 MapColor，再按"与北侧相邻方块的高度差"取 4 档亮度：
  高于北邻  -> 最亮
  相同      -> 次亮
  低 1 格   -> 中间
  低更多    -> 最暗
这里把材质平均色量化到最近的 MapColor 基色，再套 4 档亮度，观感接近游戏内地图。
"""
import colors as CL

# Java MapColor 的 64 个基色（RGB）
BASE = [
    0x7FB238, 0xF7E9A3, 0xC7C7C7, 0xFF0000, 0xA0A0FF, 0xA7A7A7, 0x007C00, 0xFFFFFF,
    0xA4A8B8, 0x976D4D, 0x707070, 0x4040FF, 0x8F7748, 0xFFFCF5, 0xD87F33, 0xB24CD8,
    0x6699D8, 0xE5E533, 0x7FCC19, 0xF27FA5, 0x4C4C4C, 0x999999, 0x4C7F99, 0x7F3FB2,
    0x334CB2, 0x664C33, 0x667F33, 0x993333, 0x191919, 0xFAEE4D, 0x5CDBD5, 0x4A80FF,
    0x00D93A, 0x815631, 0x700200, 0xD1B1A1, 0x9F5224, 0x95576C, 0x706C8A, 0xBA8524,
    0x677535, 0xA04D4E, 0x392923, 0x876B62, 0x575C5C, 0x7A4958, 0x4C3E5C, 0x4C3223,
    0x4C522A, 0x8E3C2E, 0x251610, 0xBD3031, 0x943F61, 0x5C191D, 0x167E86, 0x3A8E8C,
    0x562C3E, 0x14B485, 0x646464, 0xD8AF93, 0x7FA796, 0x9C6B4F, 0x6B4A2F, 0x3B2A1A,
]
SHADES = (180 / 255.0, 220 / 255.0, 255 / 255.0, 135 / 255.0)
BASE_RGB = [((c >> 16) & 0xff, (c >> 8) & 0xff, c & 0xff) for c in BASE]

# 常用方块 -> 游戏内 MapColor（名字优先，比量化更准）
NAME_MAP = {
    'grass_block': 0, 'grass': 0, 'short_grass': 0, 'tall_grass': 0, 'fern': 0,
    'dirt': 9, 'coarse_dirt': 9, 'rooted_dirt': 9, 'podzol': 32, 'mycelium': 32,
    'sand': 1, 'sandstone': 1, 'red_sand': 14, 'red_sandstone': 14,
    'stone': 10, 'cobblestone': 10, 'andesite': 10, 'gravel': 10, 'tuff': 10,
    'smooth_stone': 10, 'stone_bricks': 10, 'bedrock': 10,
    'water': 11, 'flowing_water': 11, 'ice': 4, 'packed_ice': 4, 'blue_ice': 4,
    'snow': 7, 'snow_block': 7, 'powder_snow': 7,
    'oak_planks': 12, 'spruce_planks': 12, 'birch_planks': 12, 'jungle_planks': 12,
    'oak_log': 12, 'spruce_log': 12, 'birch_log': 12, 'dark_oak_log': 12,
    'oak_leaves': 6, 'spruce_leaves': 6, 'birch_leaves': 6, 'jungle_leaves': 6,
    'dark_oak_leaves': 6, 'acacia_leaves': 6, 'azalea_leaves': 6,
    'glass': 13, 'white_stained_glass': 13, 'quartz_block': 13, 'smooth_quartz': 13,
    'iron_block': 5, 'gold_block': 29, 'diamond_block': 30, 'emerald_block': 31,
    'lapis_block': 31, 'redstone_block': 3, 'coal_block': 28, 'netherite_block': 28,
    'white_wool': 2, 'orange_wool': 14, 'magenta_wool': 15, 'light_blue_wool': 16,
    'yellow_wool': 17, 'lime_wool': 18, 'pink_wool': 19, 'gray_wool': 20,
    'light_gray_wool': 21, 'cyan_wool': 22, 'purple_wool': 23, 'blue_wool': 24,
    'brown_wool': 25, 'green_wool': 26, 'red_wool': 27, 'black_wool': 28,
    'white_concrete': 2, 'orange_concrete': 14, 'magenta_concrete': 15,
    'light_blue_concrete': 16, 'yellow_concrete': 17, 'lime_concrete': 18,
    'pink_concrete': 19, 'gray_concrete': 20, 'light_gray_concrete': 21,
    'cyan_concrete': 22, 'purple_concrete': 23, 'blue_concrete': 24,
    'brown_concrete': 25, 'green_concrete': 26, 'red_concrete': 27, 'black_concrete': 28,
    'white_terracotta': 35, 'orange_terracotta': 36, 'magenta_terracotta': 37,
    'light_blue_terracotta': 38, 'yellow_terracotta': 39, 'lime_terracotta': 40,
    'pink_terracotta': 41, 'gray_terracotta': 42, 'light_gray_terracotta': 43,
    'cyan_terracotta': 44, 'purple_terracotta': 45, 'blue_terracotta': 46,
    'brown_terracotta': 47, 'green_terracotta': 48, 'red_terracotta': 49,
    'black_terracotta': 50, 'terracotta': 35,
    'deepslate': 58, 'cobbled_deepslate': 58, 'polished_deepslate': 58,
    'deepslate_bricks': 58, 'deepslate_tiles': 58,
    'moss_block': 26, 'netherrack': 33, 'soul_sand': 25, 'magma': 3,
}

_CACHE = {}


def quantize(rgb):
    """把任意颜色量化到最近的 MapColor 基色"""
    best = 0; bd = 1e18
    for i, (r, g, b) in enumerate(BASE_RGB):
        d = (r - rgb[0]) ** 2 + (g - rgb[1]) ** 2 + (b - rgb[2]) ** 2
        if d < bd:
            bd = d; best = i
    return BASE_RGB[best]


def base_of(name):
    if name in _CACHE:
        return _CACHE[name]
    n = name.replace('minecraft:', '')
    if n in NAME_MAP:
        c = BASE_RGB[NAME_MAP[n]]
    else:
        base = n
        for suf in ('_stairs', '_slab', '_wall', '_fence', '_door', '_trapdoor',
                    '_button', '_pressure_plate', '_carpet', '_pane', '_sign'):
            if base.endswith(suf):
                base = base[:-len(suf)]
                break
        if base in NAME_MAP:
            c = BASE_RGB[NAME_MAP[base]]
        else:
            c = quantize(CL.rgb(name))
    _CACHE[name] = c
    return c


def shade_index(h, h_north):
    """按与北邻的高度差选亮度档：越高越亮"""
    if h < -900 or h_north < -900:
        return 2
    d = h - h_north
    if d >= 0:
        return 2      # 255 正常/更高
    if d == -1:
        return 1      # 220
    if d == -2:
        return 0      # 180
    return 3          # 135 明显低洼，压暗


def cell_rgb(name, h, h_north):
    r, g, b = base_of(name)
    k = SHADES[shade_index(h, h_north)]
    return int(r * k), int(g * k), int(b * k)


if __name__ == '__main__':
    for n in ['minecraft:grass_block', 'minecraft:white_concrete', 'minecraft:red_wool',
              'minecraft:water', 'minecraft:oak_planks', 'minecraft:deepslate']:
        print(n, [hex(v) for v in base_of(n)])
