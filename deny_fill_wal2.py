# -*- coding: utf-8 -*-
"""填 deny（WAL 增量 + 只填没填过的白圈）

1. 扫 y=-61 白混凝土 → 按连通块切成一个个白圈
2. 每个白圈单独算闭环内部，数内部已有多少 deny（y_fill）
3. 已填满 / 已记录的圈 → 跳过，并写进 panel/state/deny_filled.json
4. 没填过的圈 → 只补缺的格子，按子区块走 WAL 追加（.ldb 一字节不动）

用法:
  python deny_fill_wal2.py --plain <明文库> --db <现库目录> [--wall -61] [--fill -64] [--dry] [--all]
"""
import os, sys, struct, json, time
from collections import defaultdict, deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'modules'))
sys.path.insert(0, os.path.join(HERE, 'panel'))

import chunk_parse as cp
import fb_inject as FB
import sst_rewrite2 as R
import mapdata as MD

STATE = os.path.join(HERE, 'panel', 'state', 'deny_filled.json')


def scan(plain, y_wall, y_fill):
    """返回 白混凝土格子 W、已有 deny 格子 D"""
    W, D = set(), set()
    sy_need = {y_wall >> 4, y_fill >> 4}
    for fn in os.listdir(plain):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(plain, fn)):
            uk = k[:-8]
            if len(uk) != 10 or uk[8] != 0x2f:
                continue
            sy = struct.unpack('<b', uk[9:10])[0]
            if sy not in sy_need:
                continue
            g = MD._grid(v)
            if not g:
                continue
            cx, cz = struct.unpack('<ii', uk[:8])
            base = sy * 16
            for i, nm in enumerate(g):
                if nm == 'minecraft:air':
                    continue
                y = base + (i % 16)
                if y != y_wall and y != y_fill:
                    continue
                x = cx * 16 + (i >> 8)
                z = cz * 16 + ((i >> 4) % 16)
                if y == y_wall and nm == 'minecraft:white_concrete':
                    W.add((x, z))
                elif y == y_fill and nm == 'minecraft:deny':
                    D.add((x, z))
    return W, D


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


def main():
    plain = dbdir = None
    y_wall, y_fill = -61, -64
    dry = '--dry' in sys.argv
    force = '--all' in sys.argv
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--plain':
            plain = args[i + 1]; i += 2
        elif a == '--db':
            dbdir = args[i + 1]; i += 2
        elif a == '--wall':
            y_wall = int(args[i + 1]); i += 2
        elif a == '--fill':
            y_fill = int(args[i + 1]); i += 2
        else:
            i += 1
    if not plain or not dbdir:
        raise SystemExit(__doc__)

    done = {}
    if os.path.exists(STATE):
        try:
            done = json.load(open(STATE, encoding='utf-8'))
        except Exception:
            done = {}

    W, D = scan(plain, y_wall, y_fill)
    comps = sorted(circles(W), key=len, reverse=True)
    print('白混凝土 %d 格 → %d 个白圈；y=%d 现有 deny %d 格'
          % (len(W), len(comps), y_fill, len(D)))

    deny_entry = R.find_deny_entry(plain)
    if not deny_entry:
        raise SystemExit('找不到 deny 的 palette 条目')

    todo_cells = set()
    skipped = []
    for comp in comps:
        xs = [p[0] for p in comp]; zs = [p[1] for p in comp]
        key = 'x%d_%d_z%d_%d' % (min(xs), max(xs), min(zs), max(zs))
        inner = R.compute_cells(set(comp))
        if not inner:
            continue
        filled = len(inner & D)
        if key in done and not force:
            skipped.append((key, len(inner), filled, '已记录'))
            continue
        if filled >= len(inner):
            done[key] = {'at': time.strftime('%Y-%m-%d %H:%M'),
                         'cells': len(inner), 'note': '本来就是满的'}
            skipped.append((key, len(inner), filled, '本来就满'))
            continue
        todo_cells |= (inner - D)
        done.setdefault(key, {'at': time.strftime('%Y-%m-%d %H:%M'),
                              'cells': len(inner), 'pending': len(inner - D)})

    print('跳过白圈 %d 个（已记录/本来就满），待填 %d 格'
          % (len(skipped), len(todo_cells)))
    for key, total, filled, why in skipped[:6]:
        print('   %-26s 内部 %6d 已有 %6d  %s' % (key, total, filled, why))

    if not todo_cells:
        print('没有要填的格子')
        if not dry:
            json.dump(done, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        return

    by_chunk = defaultdict(list)
    for x, z in todo_cells:
        by_chunk[(x >> 4, z >> 4)].append((x, z))

    changes = []
    for fn in os.listdir(plain):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(plain, fn)):
            uk = k[:-8]
            if len(uk) != 10 or uk[8] != 0x2f:
                continue
            sy = struct.unpack('<b', uk[9:10])[0]
            if sy != (y_fill >> 4):
                continue
            cx, cz = struct.unpack('<ii', uk[:8])
            cl = by_chunk.get((cx, cz))
            if not cl:
                continue
            nv = R.fill_layer(v, deny_entry, cl)
            if nv != v:
                changes.append((cx, cz, sy, len(cl), nv))

    print('涉及子区块 %d 个，覆盖 %d 格' % (len(changes), len(todo_cells)))
    for cx, cz, sy, n, _ in changes[:8]:
        print('   (%4d,%4d) sy=%d  %d 格' % (cx, cz, sy, n))
    if dry:
        print('【dry】未写入')
        return

    logs = sorted(f for f in os.listdir(dbdir) if f.endswith('.log'))
    if not logs:
        raise SystemExit('库里没有 .log')
    logpath = os.path.join(dbdir, logs[-1])
    seq = FB.global_max_seq(dbdir) + 1
    print('WAL %s 起始 seq=%d' % (logs[-1], seq))
    for cx, cz, sy, n, nv in changes:
        uk = struct.pack('<ii', cx, cz) + b'\x2f' + struct.pack('<b', sy)
        FB.append_wal(logpath, uk, nv, seq)
        seq += 1
    print('已追加 %d 条' % len(changes))
    json.dump(done, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('记录已更新: %s（共 %d 个白圈）' % (STATE, len(done)))


if __name__ == '__main__':
    main()
