# -*- coding: utf-8 -*-
"""填 deny（WAL 增量 + 只填没填过的白圈）

1. 扫 y=-61 白混凝土 → 按连通块切成一个个白圈
2. 每个白圈单独算闭环内部，数内部已有多少 deny（y_fill）
3. 已填满 / 已记录的圈 → 跳过，记录在 panel/state/deny_filled_<世界>.json
4. 没填过的圈 → 只补缺的格子，所有子区块打成一个 WAL batch 追加（.ldb 一字节不动）

和旧版的区别（见 FIXES.md 问题 2）：
  * 读库走 WorldView：同一个子区块只取 seq 最新的版本，WAL 里的新数据也算
    旧版遍历所有 .ldb 不看 seq，同一子区块的新旧版本各生成一条改动，最后谁生效看 listdir 顺序
  * 直接读现库（加密也行），不再依赖可能过期的明文副本
  * 状态文件按世界分开；"记录为已填但现在缺格子"的圈会报警，而不是悄悄跳过

用法:
  python deny_fill_wal2.py --db <现库目录> [--world <世界id>] [--wall -61] [--fill -64] [--dry] [--all]
  （--plain 参数仍然接受，但已不再使用）
"""
import os, sys, struct, json, time
from collections import defaultdict, deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'panel'))

import worldview as WV
import wal_write as WW
import sst_rewrite2 as R
import mapdata as MD

STATE_DIR = os.path.join(HERE, 'panel', 'state')


def state_path(world_id):
    return os.path.join(STATE_DIR, 'deny_filled_%s.json' % world_id)


def load_view(dbdir, y_wall, y_fill):
    sy_need = {y_wall >> 4, y_fill >> 4}

    def keep(uk):
        p = WV.parse_chunk_key(uk)
        return p is not None and p[3] == WV.TAG_SUBCHUNK and p[2] == 0 and p[4] in sy_need
    return WV.WorldView(dbdir, key_filter=keep)


def scan(view, y_wall, y_fill):
    """返回 白混凝土格子 W、已有 deny 格子 D（只看每个子区块的最新版本）"""
    W, D = set(), set()
    for (cx, cz), sy_map in view.subchunks(dim=0).items():
        for sy, v in sy_map.items():
            g = MD._grid(v)
            for y, target, out in ((y_wall, 'minecraft:white_concrete', W),
                                   (y_fill, 'minecraft:deny', D)):
                if y >> 4 != sy:
                    continue
                yo = y - sy * 16
                for lx in range(16):
                    for lz in range(16):
                        if g[(lx << 8) | (lz << 4) | yo] == target:
                            out.add((cx * 16 + lx, cz * 16 + lz))
    return W, D


def find_deny_entry(view, dbdir):
    """先在已加载的子区块里找 deny 的 palette 条目，找不到再全库找（旧版只看 sy=-4）"""
    def search(v):
        for _, sy_map in v.subchunks(dim=0).items():
            for val in sy_map.values():
                try:
                    _, _, layers = R.split_sub(val)
                except Exception:
                    continue
                for L in layers:
                    if L['bits'] == 0:
                        if R.pal_single(L['pal_raw'])[0] == 'minecraft:deny':
                            return L['pal_raw']
                    for nm, raw in L['ents']:
                        if nm == 'minecraft:deny':
                            return raw
        return None
    return search(view) or search(WV.WorldView(dbdir, key_filter=WV.is_subchunk_key))


def circles(W):
    """白混凝土格子按 4 邻接切成一个一个白圈"""
    seen, out = set(), []
    for p in W:
        if p in seen:
            continue
        q = deque([p]); seen.add(p); comp = []
        while q:
            x, z = q.popleft(); comp.append((x, z))
            for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                n = (x + dx, z + dz)
                if n in W and n not in seen:
                    seen.add(n); q.append(n)
        out.append(comp)
    return out


def parse_args(argv):
    a = {'db': None, 'world': None, 'wall': -61, 'fill': -64,
         'dry': '--dry' in argv, 'all': '--all' in argv}
    i = 0
    while i < len(argv):
        k = argv[i]
        if k in ('--db', '--world', '--plain') and i + 1 < len(argv):
            a[k[2:]] = argv[i + 1]; i += 2
        elif k in ('--wall', '--fill') and i + 1 < len(argv):
            a[k[2:]] = int(argv[i + 1]); i += 2
        else:
            i += 1
    if not a['db']:
        raise SystemExit(__doc__)
    if not a['world']:
        a['world'] = os.path.basename(os.path.dirname(os.path.abspath(a['db'])))
    return a


def main(argv=None):
    a = parse_args(sys.argv[1:] if argv is None else argv)
    dbdir, y_wall, y_fill = a['db'], a['wall'], a['fill']
    sp = state_path(a['world'])
    done = {}
    if os.path.exists(sp):
        try:
            done = json.load(open(sp, encoding='utf-8'))
        except Exception:
            done = {}

    view = load_view(dbdir, y_wall, y_fill)
    for w in view.warnings:
        print('注意：' + w)
    W, D = scan(view, y_wall, y_fill)
    comps = sorted(circles(W), key=len, reverse=True)
    print('白混凝土 %d 格 → %d 个白圈；y=%d 现有 deny %d 格'
          % (len(W), len(comps), y_fill, len(D)))

    todo_cells, skipped, damaged = set(), [], []
    new_records = {}
    for comp in comps:
        xs = [p[0] for p in comp]; zs = [p[1] for p in comp]
        key = 'x%d_%d_z%d_%d' % (min(xs), max(xs), min(zs), max(zs))
        inner = R.compute_cells(set(comp))
        if not inner:
            continue
        missing = inner - D
        if not missing:
            if key not in done:
                new_records[key] = {'at': time.strftime('%Y-%m-%d %H:%M'),
                                    'cells': len(inner), 'note': '本来就是满的'}
            skipped.append((key, len(inner), len(inner), '已满'))
            continue
        if key in done and not a['all']:
            # 记录说填过，现在却缺格子：多半是被别的操作覆盖了（例如旧版白圈还原删 WAL）
            damaged.append((key, len(inner), len(missing)))
            skipped.append((key, len(inner), len(inner) - len(missing), '已记录但缺格子'))
            continue
        todo_cells |= missing
        new_records[key] = {'at': time.strftime('%Y-%m-%d %H:%M'), 'cells': len(inner)}

    print('跳过白圈 %d 个，待填 %d 格' % (len(skipped), len(todo_cells)))
    for key, total, filled, why in skipped[:6]:
        print('   %-26s 内部 %6d 已有 %6d  %s' % (key, total, filled, why))
    for key, total, miss in damaged:
        print('警告：%s 记录为已填，但现在缺 %d/%d 格；加 --all 可重新补齐' % (key, miss, total))

    if not todo_cells:
        print('没有要填的格子')
        if not a['dry'] and new_records:
            _save_state(sp, done, new_records)
        return 0

    deny_entry = find_deny_entry(view, dbdir)
    if not deny_entry:
        raise SystemExit('库里找不到任何 deny 方块，无法取得它的 palette 条目')

    by_chunk = defaultdict(list)
    for x, z in todo_cells:
        by_chunk[(x >> 4, z >> 4)].append((x, z))

    sy = y_fill >> 4
    ops, absent = [], []
    for (cx, cz), cl in sorted(by_chunk.items()):
        uk = WV.subchunk_key(cx, cz, sy)
        v = view.get(uk)                    # 唯一的、最新的版本
        if v is None:
            absent.append((cx, cz))
            continue
        nv = R.fill_layer(v, deny_entry, cl)
        if nv != v:
            ops.append((uk, nv))
    if absent:
        print('注意：%d 个区块在 y=%d 没有子区块数据（未生成），跳过：%s'
              % (len(absent), y_fill, absent[:5]))

    print('涉及子区块 %d 个，覆盖 %d 格' % (len(ops), len(todo_cells)))
    if a['dry']:
        print('【dry】未写入')
        return 0
    if not ops:
        return 0
    WW.append_batch(dbdir, ops)             # 一个 batch，写完自动读回校验
    _save_state(sp, done, new_records)      # 写入并校验成功后才记账
    print('记录已更新: %s' % sp)
    return 0


def _save_state(sp, done, new_records):
    done.update(new_records)
    os.makedirs(os.path.dirname(sp), exist_ok=True)
    tmp = sp + '.tmp'
    json.dump(done, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    os.replace(tmp, sp)


if __name__ == '__main__':
    sys.exit(main())
