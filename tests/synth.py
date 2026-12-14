# -*- coding: utf-8 -*-
"""造一个最小的"基岩版世界库"用于测试：.ldb + MANIFEST + CURRENT + .log，可选网易加密。

不需要游戏，不需要真实存档；所有字节按 LevelDB / Bedrock 格式手工拼出来。
"""
import os, struct, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import worldview as WV
import wal_write as WW
import sst_write as SW

VERSION = 18100737


def _s(s):
    b = s.encode()
    return struct.pack('<H', len(b)) + b


def block_nbt(name):
    """palette 条目：{name, states:{}, version}"""
    return (b'\x0a' + _s('') +
            b'\x08' + _s('name') + _s(name) +
            b'\x0a' + _s('states') + b'\x00' +
            b'\x03' + _s('version') + struct.pack('<i', VERSION) +
            b'\x00')


def subchunk(sy, cells=None, fill='minecraft:air'):
    """cells: {(lx, y_in_sub, lz): name}，其余格子 = fill"""
    names = [fill]
    idx = [0] * 4096
    for (x, y, z), nm in (cells or {}).items():
        if nm not in names:
            names.append(nm)
        idx[(x << 8) | (z << 4) | y] = names.index(nm)
    if len(names) == 1:
        L = {'bits': 0, 'pers': 0, 'idx': None, 'ents': [], 'count': 1, 'pal_raw': block_nbt(fill)}
    else:
        bits = 1
        while (1 << bits) < len(names):
            bits += 1
        if bits == 7:
            bits = 8
        L = {'bits': bits, 'pers': 0, 'idx': idx,
             'ents': [(n, block_nbt(n)) for n in names], 'count': len(names)}
    return SW.rebuild_sub(9, sy, [L])


def block_entity(x, y, z, ident='Chest'):
    return (b'\x0a' + _s('') +
            b'\x08' + _s('id') + _s(ident) +
            b'\x03' + _s('x') + struct.pack('<i', x) +
            b'\x03' + _s('y') + struct.pack('<i', y) +
            b'\x03' + _s('z') + struct.pack('<i', z) +
            b'\x00')


def ikey(uk, seq, typ=1):
    return uk + struct.pack('<Q', (seq << 8) | typ)


def write_sst(path, entries, slack=0):
    """entries: [(user_key, seq, type, value)]，按 InternalKey 规则排序后写盘。
    slack：在 footer 前补零（真实存档的 .ldb 常有余量；旧版"等长原位改写"需要它）"""
    ents = sorted(entries, key=lambda e: (e[0], -e[1]))
    data = SW.build_sst([(ikey(uk, s, t), v if v is not None else b'') for uk, s, t, v in ents])
    data = data[:-48] + b'\x00' * slack + data[-48:]
    with open(path, 'wb') as f:
        f.write(data)
    return len(data), ikey(ents[0][0], ents[0][1], ents[0][2]), ikey(ents[-1][0], ents[-1][1], ents[-1][2])


def write_manifest(path, log_number, next_file, last_seq, files):
    """files: [(level, number, size, smallest_ikey, largest_ikey)]"""
    vb = WV.varint_bytes

    def sl(b):
        return vb(len(b)) + b
    rec = (vb(1) + sl(b'leveldb.BytewiseComparator') + vb(2) + vb(log_number) +
           vb(3) + vb(next_file) + vb(4) + vb(last_seq))
    for lv, num, size, sm, lg in files:
        rec += vb(7) + vb(lv) + vb(num) + vb(size) + sl(sm) + sl(lg)
    blob, _ = WW.frame_record(rec, 0)
    with open(path, 'wb') as f:
        f.write(blob)


def encrypt_file(path):
    d = open(path, 'rb').read()
    body = bytearray(d)
    for i in range(len(body)):
        body[i] ^= WV.KEY[i & 7]
    with open(path, 'wb') as f:
        f.write(WV.MAGICS[0] + bytes(body))


def build_world(dbdir, ldb_files, log_number, encrypt=False, stale_files=(), slack=0):
    """ldb_files: {number: (level, [(uk, seq, type, value)])}
    stale_files: 目录里存在但 MANIFEST 没登记的 .ldb（模拟压缩后没删干净的旧文件）"""
    os.makedirs(dbdir, exist_ok=True)
    meta, last = [], 0
    for num, (lv, ents) in sorted(ldb_files.items()):
        size, sm, lg = write_sst(os.path.join(dbdir, '%06d.ldb' % num), ents, slack)
        meta.append((lv, num, size, sm, lg))
        last = max([last] + [e[1] for e in ents])
    for num, ents in stale_files:
        write_sst(os.path.join(dbdir, '%06d.ldb' % num), ents)
    open(os.path.join(dbdir, '%06d.log' % log_number), 'wb').close()
    nxt = max(list(ldb_files) + [log_number] + [n for n, _ in stale_files]) + 1
    write_manifest(os.path.join(dbdir, 'MANIFEST-000002'), log_number, nxt + 1, last, meta)
    with open(os.path.join(dbdir, 'CURRENT'), 'w') as f:
        f.write('MANIFEST-000002\n')
    open(os.path.join(dbdir, 'LOCK'), 'w').close()
    if encrypt:
        for f in os.listdir(dbdir):
            if f.endswith('.ldb') or f.startswith('MANIFEST') or f == 'CURRENT':
                encrypt_file(os.path.join(dbdir, f))
    return dbdir
