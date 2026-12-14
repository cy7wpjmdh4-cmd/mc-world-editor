# -*- coding: utf-8 -*-
"""白圈还原：按坐标定位白圈 → 与指定备份对比 → 原位覆盖（MANIFEST 不动 + 清 WAL）"""
import sys, os, struct

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE); sys.path.insert(0, os.path.dirname(BASE))
import chunk_parse as cp
import mapdata as MD
import sst_write as SW
import sst_rewrite2 as R2
from sst_write import make_block, varint

Y0, Y1 = -64, 127
MAGIC = 0xdb4775248b80fb57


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


def _rewrite_file(path, newvals):
    data = open(path, 'rb').read()
    footer = data[-48:]
    p = 0
    mo, p = cp.varint(footer, p); ms, p = cp.varint(footer, p)
    io_, p = cp.varint(footer, p); isz, p = cp.varint(footer, p)
    idx_raw = R2.decompress(data[io_:io_ + isz], data[io_ + isz])
    out = bytearray(); new_index = []; n_blk = 0
    for ikey, handle in cp.iter_block(idx_raw):
        q = 0
        off, q = cp.varint(handle, q); sz, q = cp.varint(handle, q)
        raw = R2.decompress(data[off:off + sz], data[off + sz])
        ents = list(cp.iter_block(raw))
        new_ents = []; hits = 0
        for k, v in ents:
            uk = k[:-8] if len(k) >= 8 else k
            if uk in newvals:
                new_ents.append((k, newvals[uk])); hits += 1
            else:
                new_ents.append((k, v))
        if hits:
            blk = make_block(new_ents); n_blk += 1
        else:
            blk = data[off:off + sz + 5]
        new_index.append((ikey, len(out), len(blk) - 5))
        out += blk
    idx_blk = make_block([(k, varint(o) + varint(s)) for k, o, s in new_index])
    idx_off = len(out); idx_size = len(idx_blk) - 5
    out += idx_blk
    meta_off = len(out)
    out += data[mo:mo + ms + 5]
    pad = len(data) - len(out) - 48
    if pad < 0:
        return None, n_blk
    if pad > 0:
        out += b'\x00' * pad
    footer2 = varint(meta_off) + varint(ms) + varint(idx_off) + varint(idx_size)
    footer2 = footer2 + b'\x00' * (40 - len(footer2)) + struct.pack('<Q', MAGIC)
    out += footer2
    if n_blk:
        open(path, 'wb').write(bytes(out))
    return True, n_blk


def apply(cur, src, cells, log=None):
    """原位覆盖：把 cur 里 cells 范围内的方块/方块实体换成 src 的"""
    log = log or (lambda s: None)
    cursubs = MD.subs(cur); srcsubs = MD.subs(src)
    curbe = MD.be_index(cur); srcbe = MD.be_index(src)
    air_pair = None
    for d in (srcsubs, cursubs):
        for ch, cols in d.items():
            for sy, v in cols.items():
                ver, sy2, layers = SW.split_sub(v)
                for L in layers:
                    for nm, raw in L['ents']:
                        if nm == 'minecraft:air':
                            air_pair = (nm, raw); break
                    if air_pair:
                        break
                if air_pair:
                    break
            if air_pair:
                break
        if air_pair:
            break
    if air_pair is None:
        raise RuntimeError('找不到 air 调色板条目')
    newvals = {}
    nsub = nbe = 0
    for (cx, cz) in sorted(set((x // 16, z // 16) for (x, z) in cells)):
        for sy in range(-4, 8):
            uk = struct.pack('<ii', cx, cz) + b'\x2f' + bytes([sy % 256])
            cv = (cursubs.get((cx, cz)) or {}).get(sy)
            if cv is None:
                continue
            sv = (srcsubs.get((cx, cz)) or {}).get(sy)
            if sv:
                sver, ssy, slayers = SW.split_sub(sv)
                sents = slayers[0]['ents'] if slayers else []
                sidx = slayers[0]['idx'] if slayers else None
            else:
                sents = []; sidx = None
            vals = {}
            for x, z in cells:
                if x // 16 != cx or z // 16 != cz:
                    continue
                for y in range(sy * 16, sy * 16 + 16):
                    if not (Y0 <= y <= Y1):
                        continue
                    if not sv:
                        vals[(x, y, z)] = air_pair
                    else:
                        i = ((x % 16) << 8) | ((z % 16) << 4) | (y % 16)
                        if sidx is None:
                            vals[(x, y, z)] = sents[0] if sents else air_pair
                        else:
                            k = sidx[i]
                            vals[(x, y, z)] = sents[k] if k < len(sents) else air_pair
            if not vals:
                continue
            nv, hit = _set_cells(cv, vals)
            if hit:
                newvals[uk] = nv; nsub += 1
        ukb = struct.pack('<ii', cx, cz) + b'\x31'
        crecs = curbe.get((0, cx, cz)) or []
        srecs = srcbe.get((0, cx, cz)) or []
        keep = [r for (r, p, d) in crecs if (p[0], p[2]) not in cells]
        add = [r for (r, p, d) in srecs if (p[0], p[2]) in cells]
        if len(keep) == len(crecs) and not add:
            continue
        seen = []
        for r in keep + add:
            if r not in seen:
                seen.append(r)
        newvals[ukb] = b''.join(seen); nbe += 1
    log('待改子区块 %d, 方块实体 chunk %d' % (nsub, nbe))
    tot = 0; bad = []
    for fn in sorted(os.listdir(cur)):
        if not fn.endswith('.ldb'):
            continue
        ok, nb = _rewrite_file(os.path.join(cur, fn), newvals)
        if ok is None:
            bad.append(fn)
        elif nb:
            tot += nb
    if bad:
        raise RuntimeError('文件放不下（会变大）：%s' % ', '.join(bad[:3]))
    log('改写数据块 %d，全部保持原长度，MANIFEST 未动' % tot)
    nlog = 0
    for f in list(os.listdir(cur)):
        if f.endswith('.log'):
            os.remove(os.path.join(cur, f)); nlog += 1
    log('删除 WAL %d 个（防回放覆盖）' % nlog)
    return {'subs': nsub, 'bes': nbe, 'blocks_written': tot, 'wal_removed': nlog}
