# -*- coding: utf-8 -*-
"""全图结构识别（白圈外）—— v2：房子用"屋顶覆盖 + 屋顶下空洞 + 地板"三条判据

判据：
  树/自然   树叶·原木·草 占比 > 60%
  红石结构  红石元件 >= 25
  像素画    短边 <= 2 且 高 >= 8
  房子      y_top 与 y_top-1 覆盖 >= 50%  →  有屋顶
            y_top-2 中心区空气 >= 50%    →  屋顶下有房间
            y_min 附近覆盖 >= 40%        →  有地板
  立体雕塑  彩色方块占比 >= 50%，短边 > 2
  其他      都不满足（含过大区域，不做细判）
"""
import sys, os, json
from collections import Counter

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import mapdata as MD

GROUND = -61
MIN_COLS = 6
BIG_AREA = 6000        # 超过这个列数不做细判，直接算"其他"

REDSTONE = {
    'redstone_wire', 'repeater', 'comparator', 'observer', 'piston', 'sticky_piston',
    'dispenser', 'dropper', 'hopper', 'redstone_torch', 'unlit_redstone_torch',
    'redstone_block', 'redstone_lamp', 'lit_redstone_lamp', 'lever', 'button',
    'wooden_button', 'stone_button', 'pressure_plate', 'wooden_pressure_plate',
    'stone_pressure_plate', 'light_weighted_pressure_plate', 'heavy_weighted_pressure_plate',
    'tripwire', 'tripwire_hook', 'target', 'noteblock', 'note_block', 'daylight_detector',
    'daylight_detector_inverted', 'copper_bulb', 'crafter', 'sculk_sensor',
    'calibrated_sculk_sensor',
}
COLORED_KW = ('wool', 'concrete', 'terracotta', 'glazed', 'stained_glass', 'hardened_clay',
              'concrete_powder', 'carpet')
NATURE = ('leaves', 'log', 'sapling', 'grass', 'fern', 'flower', 'vine', 'bamboo',
          'water', 'lily', 'kelp', 'seagrass', 'mushroom')
ROADISH = ('concrete', 'asphalt', 'smooth_stone', 'polished', 'quartz', 'stone_brick')
AIR = ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air')


def short(n):
    return n.replace('minecraft:', '')


def main():
    if len(sys.argv) < 2:
        print('用法: python detect.py <明文库目录> [输出.json]')
        return
    db = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else 'structs.json'

    idx = MD.subs(db)
    print('chunk 数', len(idx), flush=True)

    inside = set()
    for r in MD.loops_of(db, 'C', with_cells=True):
        inside |= r['cells']
    print('白圈内部格', len(inside), flush=True)

    # 每列最高方块
    top = {}
    for (cx, cz), sy_map in idx.items():
        gs = {sy: MD._grid(v) for sy, v in sy_map.items()}
        for x in range(16):
            for z in range(16):
                i = (x << 8) | (z << 4)
                for sy in sorted(gs, reverse=True):
                    g = gs[sy]
                    hit = None
                    for yo in range(15, -1, -1):
                        nm = g[i | yo]
                        if nm not in AIR:
                            hit = (sy * 16 + yo, nm)
                            break
                    if hit:
                        top[(cx * 16 + x, cz * 16 + z)] = hit
                        break
    print('有方块列', len(top), flush=True)

    cols = {c: v for c, v in top.items() if v[0] >= GROUND + 4 and c not in inside}
    print('高出 >=4 格的列', len(cols), flush=True)

    # 连通域
    seen = set(); regions = []
    for c in cols:
        if c in seen:
            continue
        stack = [c]; seen.add(c); cells = []
        while stack:
            p = stack.pop(); cells.append(p)
            x, z = p
            for q in ((x + 1, z), (x - 1, z), (x, z + 1), (x, z - 1)):
                if q in cols and q not in seen:
                    seen.add(q); stack.append(q)
        if len(cells) < MIN_COLS:
            continue
        xs = [p[0] for p in cells]; zs = [p[1] for p in cells]; ys = [cols[p][0] for p in cells]
        regions.append({
            'bbox': [min(xs), min(zs), max(xs), max(zs)],
            'n': len(cells), 'y_top': max(ys), 'y_min': min(ys),
            'w': max(xs) - min(xs) + 1, 'd': max(zs) - min(zs) + 1,
            'names': Counter(short(cols[p][1]) for p in cells)._asdict() if False else dict(Counter(short(cols[p][1]) for p in cells).most_common(10)),
        })
    print('连通域', len(regions), flush=True)

    # ---- 分层占用查询（只为 house 判据用，按需读） ----
    def layer_occ(bb, y):
        """返回该层在 bbox 内被占的列集合"""
        sy = y // 16
        yo = y - sy * 16
        out = set()
        for cx in range(bb[0] >> 4, (bb[2] >> 4) + 1):
            for cz in range(bb[1] >> 4, (bb[3] >> 4) + 1):
                v = (idx.get((cx, cz)) or {}).get(sy)
                if not v:
                    continue
                g = MD._grid(v)
                for x in range(max(bb[0], cx * 16), min(bb[2], cx * 16 + 15) + 1):
                    for z in range(max(bb[1], cz * 16), min(bb[3], cz * 16 + 15) + 1):
                        nm = g[((x & 15) << 8) | ((z & 15) << 4) | yo]
                        if nm not in AIR:
                            out.add((x, z))
        return out

    def house_metrics(r):
        bb = r['bbox']
        area = r['w'] * r['d']
        o1 = layer_occ(bb, r['y_top']); o2 = layer_occ(bb, r['y_top'] - 1)
        roof = len(o1 | o2) / area
        # 中心区（各边缩 1，至少 3x3）
        cx0 = min(bb[0] + 1, bb[2] - 1); cx1 = max(bb[0] + 1, bb[2] - 1)
        cz0 = min(bb[1] + 1, bb[3] - 1); cz1 = max(bb[1] + 1, bb[3] - 1)
        oc = layer_occ([cx0, cz0, cx1, cz1], r['y_top'] - 2)
        c_area = max(1, (cx1 - cx0 + 1) * (cz1 - cz0 + 1))
        hollow = 1 - len(oc) / c_area
        of = layer_occ(bb, max(GROUND, r['y_min']))
        floor = len(of) / area
        return round(roof, 2), round(hollow, 2), round(floor, 2)

    for r in regions:
        n = r['names']; tot = sum(n.values())
        red = sum(v for k, v in n.items() if k in REDSTONE)
        colored = sum(v for k, v in n.items() if any(kw in k for kw in COLORED_KW))
        nature = sum(v for k, v in n.items() if any(kw in k for kw in NATURE))
        road = sum(v for k, v in n.items() if any(kw in k for kw in ROADISH))
        ss = min(r['w'], r['d']); ls = max(r['w'], r['d'])
        r['redstone'] = red
        r['colored_ratio'] = round(colored / tot, 2)

        if nature / tot > 0.6:
            kind = '树/自然'
        elif red >= 25:
            kind = '红石结构'
        elif ss <= 2 and r['y_top'] - GROUND >= 8:
            kind = '像素画'
        elif r['n'] > BIG_AREA:
            kind = '其他'
            r['note'] = '区域过大，未细判'
        else:
            roof, hollow, floor = house_metrics(r)
            r['roof'], r['hollow'], r['floor'] = roof, hollow, floor
            if roof >= 0.5 and hollow >= 0.5 and floor >= 0.4:
                kind = '房子'
            elif colored / tot >= 0.5 and ss > 2:
                kind = '立体雕塑'
            elif road / tot >= 0.6 and r['y_top'] - GROUND <= 3:
                kind = '马路'
            else:
                kind = '其他'
        r['kind'] = kind
        r['height'] = r['y_top'] - GROUND
        r.pop('n', None)

    regions.sort(key=lambda r: -((r['bbox'][2] - r['bbox'][0] + 1) * (r['bbox'][3] - r['bbox'][1] + 1)))
    json.dump(regions, open(out, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    c = Counter(r['kind'] for r in regions)
    print('写出', out, len(regions), '个', flush=True)
    for k, v in c.most_common():
        print('  %-6s %d' % (k, v), flush=True)
    print('--- 判为房子的（前 10）---', flush=True)
    for r in [x for x in regions if x['kind'] == '房子'][:10]:
        print('  %s %dx%d 高%d 屋顶%.2f 空洞%.2f 地板%.2f %s'
              % (r['bbox'], r['w'], r['d'], r['height'], r['roof'], r['hollow'], r['floor'],
                 list(r['names'])[:3]), flush=True)


if __name__ == '__main__':
    main()
