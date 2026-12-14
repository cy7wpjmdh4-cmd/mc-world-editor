# -*- coding: utf-8 -*-
"""主世界区域 -> dm5 搬运（生成新库，不覆盖；结构方块与方块实体一并搬）

偏移取 16 的整数倍，所以子区块可以整块搬（只换 key）。
用法: python move_dm5.py <明文库目录> [--apply]
"""
import sys, os, struct

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import chunk_parse as cp
import sst_write as SW
from man_fix import read_log, parse_edit, put_varint, put_bytes, write_record

X0, Y0, Z0 = -31, -64, 877
X1, Y1, Z1 = 319, 60, 1256
DX, DY, DZ = 640, 0, 0          # 目标 = 源 + (640, 0, 0)
DIM_TARGET = 5
MAX_FILE_BYTES = 3 * 1024 * 1024


def shift_xyz(raw, dx, dy, dz):
    """NBT 顶层 x/y/z（TAG_Int）加偏移，其余字节原样"""
    b = bytearray(raw)
    if not b or b[0] != 0x0a:
        return bytes(b)
    nlen = b[1] | (b[2] << 8)
    p0 = 3 + nlen

    def walk(p, depth):
        while p < len(b):
            tag = b[p]
            if tag == 0:
                return p + 1
            nl = b[p + 1] | (b[p + 2] << 8)
            name = bytes(b[p + 3:p + 3 + nl]).decode('utf-8', 'replace')
            vp = p + 3 + nl
            if tag == 3 and depth == 1 and name in ('x', 'y', 'z'):
                val = struct.unpack('<i', b[vp:vp + 4])[0]
                d = {'x': dx, 'y': dy, 'z': dz}[name]
                b[vp:vp + 4] = struct.pack('<i', val + d)
                p = vp + 4
            elif tag == 1:
                p = vp + 1
            elif tag == 2:
                p = vp + 2
            elif tag in (3, 5):
                p = vp + 4
            elif tag in (4, 6):
                p = vp + 8
            elif tag == 8:
                ln = b[vp] | (b[vp + 1] << 8)
                p = vp + 2 + ln
            elif tag == 7:
                p = vp + 4 + struct.unpack('<i', b[vp:vp + 4])[0]
            elif tag == 11:
                p = vp + 4 + struct.unpack('<i', b[vp:vp + 4])[0] * 4
            elif tag == 12:
                p = vp + 4 + struct.unpack('<i', b[vp:vp + 4])[0] * 8
            elif tag == 9:
                et = b[vp]
                ln = struct.unpack('<i', b[vp + 1:vp + 5])[0]
                q = vp + 5
                for _ in range(ln):
                    if et == 10:
                        q = walk(q, depth + 1)
                    elif et == 1:
                        q += 1
                    elif et == 2:
                        q += 2
                    elif et in (3, 5):
                        q += 4
                    elif et in (4, 6):
                        q += 8
                    elif et == 8:
                        q += 2 + (b[q] | (b[q + 1] << 8))
                    elif et == 7:
                        q += 4 + struct.unpack('<i', b[q:q + 4])[0]
                    elif et == 11:
                        q += 4 + struct.unpack('<i', b[q:q + 4])[0] * 4
                    elif et == 12:
                        q += 4 + struct.unpack('<i', b[q:q + 4])[0] * 8
                    else:
                        return len(b)
                p = q
            elif tag == 10:
                p = walk(vp, depth + 1)
            else:
                return len(b)
        return p

    walk(p0, 1)
    return bytes(b)




def _pal_entry(name):
    """构造一个最小的调色板条目（只有 name，无 states）"""
    nb = name.encode('utf-8')
    return (b'\x0a\x00\x00' + b'\x08' + struct.pack('<H', 4) + b'name' +
            struct.pack('<H', len(nb)) + nb + b'\x00')


def mask_sub(v, cx, cz, sy):
    """把子区块里落在 [X0..X1, Y0..Y1, Z0..Z1] 之外的格子改成空气"""
    ver, sy2, layers = SW.split_sub(v)
    L = layers[0]
    if L['bits'] == 0:
        return v                      # 单一方块，不做处理
    ents = list(L['ents'])
    names = [e[0] for e in ents]
    if 'minecraft:air' not in names:
        ents.append(('minecraft:air', _pal_entry('minecraft:air')))
        names.append('minecraft:air')
    air = names.index('minecraft:air')
    idx = list(L['idx'])
    need_rebuild = False
    for yo in range(16):
        wy = sy * 16 + yo
        for z in range(16):
            wz = cz * 16 + z
            for x in range(16):
                wx = cx * 16 + x
                if X0 <= wx <= X1 and Y0 <= wy <= Y1 and Z0 <= wz <= Z1:
                    continue
                i = (x << 8) | (z << 4) | yo
                if idx[i] != air:
                    idx[i] = air
                    need_rebuild = True
    if not need_rebuild:
        return v
    # 位宽必须能装下新的调色板大小（只增 1 个 air 条目，一般够用）
    while (1 << L['bits']) < len(ents):
        L['bits'] += 1
    L['idx'] = idx
    L['ents'] = ents
    L['count'] = len(ents)
    return SW.rebuild_sub(ver, sy2, layers)


def parse_list(v):
    """一个 0x31 值里可能有多个 NBT，逐个切出来"""
    out = []
    pos = 0
    while pos + 3 <= len(v):
        if v[pos] != 0x0a:
            break
        nl = v[pos + 1] | (v[pos + 2] << 8)
        p = pos + 3 + nl
        try:
            d, end = cp.nbt_compound(v, p)
        except Exception:
            break
        if end <= pos:
            break
        out.append((v[pos:end], d))
        pos = end
    return out


def main():
    db = sys.argv[1]
    apply_mode = '--apply' in sys.argv
    dx_ok = DX % 16 == 0 and DZ % 16 == 0
    assert dx_ok, '偏移必须是 16 的倍数'

    cur = open(os.path.join(db, 'CURRENT')).read().strip()
    mf = os.path.join(db, cur)
    files, next_file, last_seq = {}, 0, 0
    for r in read_log(mf):
        e = parse_edit(r)
        for lv, num, fs, sm, lg in e['new']:
            files[num] = (lv, fs, sm, lg)
            next_file = max(next_file, num)
        for lv, num in e['del']:
            files.pop(num, None)

    subs = []
    others = []          # 同 chunk 的其他键（高度图/光照等），整块搬
    be_by_chunk = {}
    for num in sorted(files):
        path = os.path.join(db, '%06d.ldb' % num)
        for k, v in cp.sst_kv(path):
            uk = k[:-8]
            last_seq = max(last_seq, int.from_bytes(k[-8:-1], 'little'))
            if len(uk) == 9 and uk[8] != 0x31:
                cx = struct.unpack('<i', uk[0:4])[0]
                cz = struct.unpack('<i', uk[4:8])[0]
                if cx * 16 + 15 < X0 or cx * 16 > X1 or cz * 16 + 15 < Z0 or cz * 16 > Z1:
                    continue
                others.append((cx, cz, uk[8], v))
            if len(uk) == 10 and uk[8] == 0x2f:
                cx = struct.unpack('<i', uk[0:4])[0]
                cz = struct.unpack('<i', uk[4:8])[0]
                sy = uk[9] if uk[9] < 128 else uk[9] - 256
                if cx * 16 + 15 < X0 or cx * 16 > X1 or cz * 16 + 15 < Z0 or cz * 16 > Z1:
                    continue
                subs.append((cx, cz, sy, mask_sub(v, cx, cz, sy)))
            elif len(uk) == 9 and uk[8] == 0x31:
                cx = struct.unpack('<i', uk[0:4])[0]
                cz = struct.unpack('<i', uk[4:8])[0]
                if cx * 16 + 15 < X0 or cx * 16 > X1 or cz * 16 + 15 < Z0 or cz * 16 > Z1:
                    continue
                for raw, d in parse_list(v):
                    x, y, z = d.get('x'), d.get('y'), d.get('z')
                    if not all(isinstance(t, int) for t in (x, y, z)):
                        continue
                    if not (X0 <= x <= X1 and Y0 <= y <= Y1 and Z0 <= z <= Z1):
                        continue
                    nr = shift_xyz(raw, DX, DY, DZ)
                    nx, ny, nz = x + DX, y + DY, z + DZ
                    be_by_chunk.setdefault((nx >> 4, nz >> 4), []).append(nr)
    print('源子区块 %d | 目标 chunk 含方块实体 %d' % (len(subs), len(be_by_chunk)), flush=True)

    entries = []
    seq = last_seq + 1
    ch_map = {((cx * 16 + DX) >> 4, (cz * 16 + DZ) >> 4, sy) for cx, cz, sy, _ in subs}
    for cx, cz, sy, v in subs:
        ncx, ncz = (cx * 16 + DX) >> 4, (cz * 16 + DZ) >> 4
        uk = struct.pack('<ii', ncx, ncz) + struct.pack('<i', DIM_TARGET) + b'\x2f' + bytes([sy & 0xff])
        entries.append((uk + struct.pack('<Q', (seq << 8) | 1), v))
        seq += 1
    for cx, cz, tag, v in others:
        ncx, ncz = (cx * 16 + DX) >> 4, (cz * 16 + DZ) >> 4
        uk = struct.pack('<ii', ncx, ncz) + struct.pack('<i', DIM_TARGET) + bytes([tag])
        entries.append((uk + struct.pack('<Q', (seq << 8) | 1), v))
        seq += 1
    for (ncx, ncz), raws in be_by_chunk.items():
        uk = struct.pack('<ii', ncx, ncz) + struct.pack('<i', DIM_TARGET) + b'\x31'
        entries.append((uk + struct.pack('<Q', (seq << 8) | 1), b''.join(raws)))
        seq += 1
    entries.sort(key=lambda kv: (kv[0][:-8], -int.from_bytes(kv[0][-8:-1], 'little')))
    print('待写入记录 %d（子区块 %d + 其他键 %d + 方块实体块 %d）' %
          (len(entries), len(subs), len(others), len(be_by_chunk)), flush=True)

    # 分文件写
    new_files = []
    batch, size = [], 0
    for kv in entries:
        batch.append(kv)
        size += len(kv[0]) + len(kv[1]) + 16
        if size >= MAX_FILE_BYTES:
            new_files.append(batch); batch, size = [], 0
    if batch:
        new_files.append(batch)

    out = []
    for bi, batch in enumerate(new_files):
        num = next_file + 1 + bi
        body = SW.build_sst(batch)
        p = os.path.join(db, '%06d.ldb' % num)
        if apply_mode:
            open(p, 'wb').write(body)
        out.append((num, batch[0][0], batch[-1][0], len(body)))
        print('  %06d.ldb  %d 条  %.1f MB' % (num, len(batch), len(body) / 1048576), flush=True)

    if not apply_mode:
        print('未加 --apply，只演练')
        return

    payload = bytearray()
    payload += put_varint(3) + put_varint(next_file + 1 + len(new_files))
    payload += put_varint(4) + put_varint(seq)
    for num, sm, lg, sz in out:
        payload += put_varint(7) + put_varint(0) + put_varint(num) + put_varint(sz)
        payload += put_bytes(sm) + put_bytes(lg)
    with open(mf, 'r+b') as f:
        f.seek(0, 2)
        write_record(f, bytes(payload))
    print('MANIFEST 追加完成：%d 个新文件, last_seq=%d' % (len(new_files), seq))


if __name__ == '__main__':
    main()
