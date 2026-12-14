# -*- coding: utf-8 -*-
"""最小改动重写 SST：保留原块边界、原 index key、原 meta(bloom filter)，
只重建"含目标 chunk"的那些块，其余块字节原样复制。

用法: python sst_rewrite2.py <db_plain_dir> <y61_62.pkl>
"""
import os, sys, struct, pickle, zlib, shutil
from collections import deque, defaultdict
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chunk_parse as cp
from sst_write import make_block, split_sub, rebuild_sub, varint

MAGIC = 0xdb4775248b80fb57

# ---------- 1. 区域（与 sst_write.rewrite 同一套判据）----------
def compute_cells(W):
    xs = [p[0] for p in W]; zs = [p[1] for p in W]
    minx, maxx, minz, maxz = min(xs) - 2, max(xs) + 2, min(zs) - 2, max(zs) + 2
    w, h = maxx - minx + 1, maxz - minz + 1
    g = bytearray(w * h)
    for x, z in W:
        g[(x - minx) + (z - minz) * w] = 1
    outside = bytearray(w * h); q = deque()
    def seed(i, j):
        k = i + j * w
        if not g[k] and not outside[k]:
            outside[k] = 1; q.append((i, j))
    for i in range(w):
        seed(i, 0); seed(i, h - 1)
    for j in range(h):
        seed(0, j); seed(w - 1, j)
    while q:
        i, j = q.popleft()
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ni, nj = i + di, j + dj
            if 0 <= ni < w and 0 <= nj < h:
                k = ni + nj * w
                if not g[k] and not outside[k]:
                    outside[k] = 1; q.append((ni, nj))
    seen = bytearray(w * h); cells = set()
    for j in range(h):
        for i in range(w):
            k = i + j * w
            if not g[k] and not outside[k] and not seen[k]:
                q = deque([(i, j)]); seen[k] = 1
                while q:
                    a, b = q.popleft(); cells.add((a + minx, b + minz))
                    for da, db in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        na, nb = a + da, b + db
                        if 0 <= na < w and 0 <= nb < h:
                            kk = na + nb * w
                            if not g[kk] and not outside[kk] and not seen[kk]:
                                seen[kk] = 1; q.append((na, nb))
    return cells

# ---------- 2. 解压 ----------
def decompress(raw, typ):
    if typ == 0: return raw
    if typ == 1:
        import snappy_lite
        return snappy_lite.decompress(raw)
    if typ == 2: return zlib.decompress(raw)
    if typ == 4: return zlib.decompress(raw, -15)
    raise RuntimeError('type %d' % typ)

# ---------- 3. 找 deny 的 palette 原始条目 ----------
def find_deny_entry(dbdir):
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'): continue
        for k, v in cp.sst_kv(os.path.join(dbdir, fn)):
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) == 10 and uk[8] == 0x2f and struct.unpack('<b', uk[9:10])[0] == -4:
                try:
                    ver, sy, layers = split_sub(v)
                except Exception:
                    continue
                for L in layers:
                    for nm, raw in L['ents']:
                        if nm == 'minecraft:deny':
                            return raw
    return None

# ---------- 4. 单文件重写 ----------
def pal_single(raw):
    """解析 bits=0 层的 pal_raw: [tag][len lo][len hi][name][payload]"""
    ln = raw[1] | (raw[2] << 8)
    return raw[3:3 + ln].decode('utf-8'), raw


def fill_layer(v, deny_entry, cells):
    """把 y=-64 上 cells 指定的格子设为 deny。
    保持原 palette 顺序、原 bits（这是验证过能跑的路子）；
    只有 palette 真的满了，才丢掉改动后不再被引用的条目（游戏自己也这么做：64->63）；
    位宽只允许 0..6 / 8 / 16，绝不出 7。"""
    ver, sy, layers = split_sub(v)
    L = layers[0]
    if L['bits'] == 0:
        name, raw = pal_single(L['pal_raw'])
        names = [name]; raws = [raw]; idx = [0] * 4096
    else:
        names = [e[0] for e in L['ents']]
        raws = [e[1] for e in L['ents']]
        idx = list(L['idx'])
    di = names.index('minecraft:deny') if 'minecraft:deny' in names else None

    hit = 0
    for x, z in cells:
        i = ((x & 15) << 8) | ((z & 15) << 4)
        if di is None or idx[i] != di:
            hit += 1
    if not hit:
        return v
    if di is None:
        names.append('minecraft:deny'); raws.append(deny_entry)
        di = len(names) - 1
    for x, z in cells:
        idx[((x & 15) << 8) | ((z & 15) << 4)] = di

    bits = L['bits'] or 1
    if len(names) > (1 << bits):
        used = set(idx)
        keep = [k for k in range(len(names)) if k in used]
        remap = {old: new for new, old in enumerate(keep)}
        idx = [remap[i] for i in idx]
        names = [names[k] for k in keep]
        raws = [raws[k] for k in keep]
    while len(names) > (1 << bits):
        bits += 1
    if bits == 7:
        bits = 8

    if len(names) == 1:
        L2 = {'bits': 0, 'pers': L['pers'], 'idx': None, 'ents': [], 'count': 1,
              'pal_raw': raws[0]}
    else:
        L2 = {'bits': bits, 'pers': L['pers'], 'idx': idx,
              'ents': list(zip(names, raws)), 'count': len(names)}
    return rebuild_sub(ver, sy, [L2] + layers[1:])


def rewrite_file(path, by_chunk, deny_entry):
    data = open(path, 'rb').read()
    footer = data[-48:]
    p = 0
    mo, p = cp.varint(footer, p); ms, p = cp.varint(footer, p)
    io_, p = cp.varint(footer, p); isz, p = cp.varint(footer, p)
    idx_raw = decompress(data[io_:io_ + isz], data[io_ + isz])

    out = bytearray(); new_index = []
    n_blk = 0; n_cell = 0
    for ikey, handle in cp.iter_block(idx_raw):
        q = 0
        off, q = cp.varint(handle, q); sz, q = cp.varint(handle, q)
        raw = decompress(data[off:off + sz], data[off + sz])
        ents = list(cp.iter_block(raw))

        new_ents = []; hits = 0
        for k, v in ents:
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) == 10 and uk[8] == 0x2f and struct.unpack('<b', uk[9:10])[0] == -4:
                cx = struct.unpack('<i', uk[0:4])[0]; cz = struct.unpack('<i', uk[4:8])[0]
                cells = by_chunk.get((cx, cz))
                if cells:
                    v = fill_layer(v, deny_entry, cells)
                    hits += len(cells)
            new_ents.append((k, v))

        if hits:
            blk = make_block(new_ents)
            n_blk += 1; n_cell += hits
        else:
            blk = data[off:off + sz + 5]          # 原字节，一字不动
        new_index.append((ikey, len(out), len(blk) - 5))
        out += blk

    idx_blk = make_block([(k, varint(o) + varint(s)) for k, o, s in new_index])
    idx_off = len(out); idx_size = len(idx_blk) - 5
    out += idx_blk

    meta_off = len(out)
    out += data[mo:mo + ms + 5]                    # bloom filter 原样

    # 把文件补齐到原始大小（Sandboxie 给游戏的 stat 是原始层大小）。
    # padding 放在 meta 之后、footer 之前：所有 block/meta 的相对位置与原始完全一致。
    pad = len(data) - len(out) - 48
    if pad > 0:
        out += b'\x00' * pad
    elif pad < 0:
        # 变长会与 MANIFEST 记录的文件大小不符，游戏压缩时可能整表判坏丢键。
        # 这里直接拒绝写盘（改由调用方改用 WAL 增量写）。
        raise RuntimeError('%s 重写后比原文件大 %d 字节，已拒绝写盘' % (os.path.basename(path), -pad))
    footer2 = varint(meta_off) + varint(ms) + varint(idx_off) + varint(idx_size)
    footer2 = footer2 + b'\x00' * (40 - len(footer2)) + struct.pack('<Q', MAGIC)
    out += footer2

    if n_cell:
        open(path, 'wb').write(bytes(out))
    return n_blk, n_cell, len(data), len(out)

def main():
    dbdir, pkl = sys.argv[1], sys.argv[2]
    W = pickle.load(open(pkl, 'rb'))[("minecraft:white_concrete", -61)]
    cells = compute_cells(W)
    by_chunk = defaultdict(list)
    for x, z in cells:
        by_chunk[(x >> 4, z >> 4)].append((x, z))
    print('区域 %d 格, %d 个 chunk' % (len(cells), len(by_chunk)))

    deny_entry = find_deny_entry(dbdir)
    print('deny palette 条目 %s 字节' % (len(deny_entry) if deny_entry else None))

    tb = tc = 0
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'): continue
        path = os.path.join(dbdir, fn)
        nb, nc, old, new = rewrite_file(path, by_chunk, deny_entry)
        if nc:
            print('  %s: %d 块, %d 格, %d -> %d 字节' % (fn, nb, nc, old, new))
            tb += nb; tc += nc
    print('合计重写 %d 块, 改 %d 格' % (tb, tc))

if __name__ == '__main__':
    main()
