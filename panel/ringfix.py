# -*- coding: utf-8 -*-
"""白圈还原：按坐标定位白圈 → 与指定备份对比 → 把差异作为一个 WAL batch 追加

旧版做法是"原位改写 .ldb + 删除全部 .log"。删 .log 会把全世界还没压缩进 .ldb 的改动
（包括之前 WAL 方式填的 deny、玩家最近的建造）一起丢掉。见 FIXES.md 问题 1。
"""
import sys, os, struct

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE); sys.path.insert(0, os.path.dirname(BASE))
import chunk_parse as cp
import mapdata as MD
import sst_write as SW
import worldview as WV
import wal_write as WW

Y0, Y1 = -64, 127


def locate(db, px, pz):
    lg = MD.loops_of(db, 'C', y_mark=-61, with_cells=True)
    for L in lg:
        if (px, pz) in L['cells']:
            return L
    return None


def _cells_of_sub(v):
    ver, sy, layers = SW.split_sub(v)
    return ver, sy, layers


def stats(db, cells):
    idx = MD.subs(db)
    cache = {}
    tot = 0; ymax = -999; ymin = 999
    by_chunk = {}
    for (x, z) in cells:
        by_chunk.setdefault((x // 16, z // 16), []).append((x, z))
    for (cx, cz), cl in by_chunk.items():
        cols = idx.get((cx, cz)) or {}
        for sy, v in cols.items():
            g = cache.get((cx, cz, sy))
            if g is None:
                g = MD._grid(v); cache[(cx, cz, sy)] = g
            for (x, z) in cl:
                for yy in range(16):
                    y = sy * 16 + yy
                    if y < Y0 or y > Y1:
                        continue
                    if g[(x % 16) * 256 + (z % 16) * 16 + yy] != 'minecraft:air':
                        tot += 1
                        if y > ymax: ymax = y
                        if y < ymin: ymin = y
    from collections import Counter
    c = Counter()
    for (dim, cx, cz), lst in MD.be_index(db).items():
        if dim != 0:
            continue
        for raw, pos, d in lst:
            if (pos[0], pos[2]) in cells:
                c[d.get('id', '?')] += 1
    cells_set = cells
    return {'blocks': tot, 'ymax': ymax, 'ymin': ymin,
            'bes': sum(c.values()), 'kinds': dict(c.most_common(6))}


def _set_cells(v, vals):
    ver, sy, layers = SW.split_sub(v)
    L0 = layers[0]
    if L0['bits'] == 0:
        ent_pairs = [('', L0['pal_raw'])]
        idx = [0] * 4096
        raws = [L0['pal_raw']] * 4096
    else:
        ent_pairs = list(L0['ents'])
        idx = list(L0['idx'])
        raws = [ent_pairs[k][1] if k < len(ent_pairs) else ent_pairs[0][1] for k in idx]
    hit = 0
    for (x, y, z), pair in vals.items():
        i = ((x % 16) << 8) | ((z % 16) << 4) | (y % 16)
        raws[i] = pair[1]
        hit += 1
    if not hit:
        return v, 0
    pal = []; pos = {}; nidx = []
    for raw in raws:
        k = pos.get(raw)
        if k is None:
            k = len(pal); pos[raw] = k; pal.append(raw)
        nidx.append(k)
    n = len(pal)
    bits = 1
    while (1 << bits) < n:
        bits += 1
    if bits == 7:
        bits = 8
    namemap = {}
    for nm, raw in ent_pairs:
        namemap.setdefault(raw, nm)
    for (x, y, z), pair in vals.items():
        namemap.setdefault(pair[1], pair[0])
    if n == 1:
        L2 = {'bits': 0, 'pers': L0['pers'], 'idx': None, 'ents': [],
              'count': 1, 'pal_raw': pal[0]}
    else:
        L2 = {'bits': bits, 'pers': L0['pers'], 'idx': nidx,
              'ents': [(namemap.get(r, ''), r) for r in pal], 'count': n}
    return SW.rebuild_sub(ver, sy, [L2] + layers[1:]), hit


def _ring_view(dbdir, chunks):
    """只加载白圈涉及区块的子区块和方块实体键（主世界）"""
    def keep(uk):
        p = WV.parse_chunk_key(uk)
        return (p is not None and p[2] == 0 and (p[0], p[1]) in chunks
                and p[3] in (WV.TAG_SUBCHUNK, WV.TAG_BLOCK_ENTITY))
    return WV.WorldView(dbdir, key_filter=keep)


def _find_air(*views):
    for view in views:
        for uk, v in view.items():
            p = WV.parse_chunk_key(uk)
            if p is None or p[3] != WV.TAG_SUBCHUNK:
                continue
            try:
                _, _, layers = SW.split_sub(v)
            except Exception:
                continue
            for L in layers:
                if L['bits'] == 0 and R2_single_name(L['pal_raw']) == 'minecraft:air':
                    return ('minecraft:air', L['pal_raw'])
                for nm, raw in L['ents']:
                    if nm == 'minecraft:air':
                        return (nm, raw)
    return None


def R2_single_name(raw):
    ln = raw[1] | (raw[2] << 8)
    return raw[3:3 + ln].decode('utf-8', 'replace')


def plan(cur, src, cells):
    """算出要写的键值 [(key, value)]：圈内方块和方块实体换成备份里的样子"""
    chunks = set((x // 16, z // 16) for (x, z) in cells)
    cv_view = _ring_view(cur, chunks)
    sv_view = _ring_view(src, chunks)
    air_pair = _find_air(sv_view, cv_view)
    if air_pair is None:
        raise RuntimeError('找不到 air 调色板条目')
    ops = []
    nsub = nbe = 0
    for (cx, cz) in sorted(chunks):
        for sy in range(Y0 >> 4, (Y1 >> 4) + 1):
            uk = WV.subchunk_key(cx, cz, sy)
            cv = cv_view.get(uk)
            sv = sv_view.get(uk)
            if cv is None and sv is None:
                continue
            if sv:
                sver, _, slayers = SW.split_sub(sv)
                sents = slayers[0]['ents'] if slayers else []
                sidx = slayers[0]['idx'] if slayers else None
                spal = slayers[0].get('pal_raw') if slayers else None
            else:
                sents, sidx, spal = [], None, None
            if cv is None:
                # 现库里这个子区块不存在、备份里有：从全空气子区块开始填（旧版直接跳过，漏还原）
                cv = SW.rebuild_sub(sver, sy, [{'bits': 0, 'pers': slayers[0]['pers'],
                                                'idx': None, 'ents': [], 'count': 1,
                                                'pal_raw': air_pair[1]}])
            vals = {}
            for x, z in cells:
                if x // 16 != cx or z // 16 != cz:
                    continue
                for y in range(sy * 16, sy * 16 + 16):
                    if not (Y0 <= y <= Y1):
                        continue
                    if not sv:
                        vals[(x, y, z)] = air_pair
                    elif sidx is None:
                        vals[(x, y, z)] = (R2_single_name(spal), spal) if spal else air_pair
                    else:
                        i = ((x % 16) << 8) | ((z % 16) << 4) | (y % 16)
                        k = sidx[i]
                        vals[(x, y, z)] = sents[k] if k < len(sents) else air_pair
            if not vals:
                continue
            nv, hit = _set_cells(cv, vals)
            if hit and nv != cv_view.get(uk):
                ops.append((uk, nv)); nsub += 1

        bk = WV.block_entity_key(cx, cz)
        crecs = MD._parse_nbt_list(cv_view.get(bk) or b'')
        srecs = MD._parse_nbt_list(sv_view.get(bk) or b'')
        def pos_in(d):
            return isinstance(d.get('x'), int) and (d['x'], d.get('z')) in cells
        keep = [r for r, d in crecs if not pos_in(d)]
        add = [r for r, d in srecs if pos_in(d)]
        if len(keep) == len(crecs) and not add:
            continue
        seen = []
        for r in keep + add:
            if r not in seen:
                seen.append(r)
        ops.append((bk, b''.join(seen) if seen else None)); nbe += 1   # 空了就删键
    return ops, nsub, nbe


def apply(cur, src, cells, log=None):
    """把 cur 里 cells 范围内的方块/方块实体换成 src 的。
    cur = 现库 db 目录（加密也行），src = 备份库目录（明文或加密都行）。
    只追加一个 WAL batch：不改 .ldb、不改 MANIFEST、不删任何 .log。"""
    log = log or (lambda s: None)
    ops, nsub, nbe = plan(cur, src, cells)
    log('待改子区块 %d, 方块实体 chunk %d' % (nsub, nbe))
    if not ops:
        return {'subs': 0, 'bes': 0, 'seq': None}
    seq = WW.append_batch(cur, ops, log=log)
    return {'subs': nsub, 'bes': nbe, 'seq': seq}
