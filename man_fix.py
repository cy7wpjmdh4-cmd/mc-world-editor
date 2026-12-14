# -*- coding: utf-8 -*-
"""修正 MANIFEST：重写 .ldb 后文件大小变了，但 MANIFEST 里 file_size 还是旧的，
LevelDB 按旧 size 定位 footer -> 报 "not an sstable (bad magic number)"。
做法：在 MANIFEST 末尾追加一条 VersionEdit（先 delete 再 add 同号文件，带真实 size）。
用法: python man_fix.py <db_plain_dir> [--dry]
"""
import os, sys, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sst_write import crc32c, mask_crc

BLOCK = 32768
LOG_FULL = 1

def varint(b, p):
    r = 0; s = 0
    while True:
        c = b[p]; p += 1
        r |= (c & 0x7f) << s
        if not c & 0x80:
            break
        s += 7
    return r, p

def put_varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b); break
    return bytes(out)

def put_bytes(b):
    return put_varint(len(b)) + b

def read_log(path):
    b = open(path, 'rb').read()
    out = []; buf = b''; p = 0
    while p + 7 <= len(b):
        crc, ln, typ = struct.unpack('<IHB', b[p:p + 7]); p += 7
        payload = b[p:p + ln]; p += ln
        if typ == 1:
            out.append(payload); buf = b''
        elif typ == 2:
            buf = payload
        elif typ == 3:
            buf += payload
        elif typ == 4:
            buf += payload; out.append(buf); buf = b''
    return out

def parse_edit(d):
    res = {'new': [], 'del': []}
    p = 0
    while p < len(d):
        tag, p = varint(d, p)
        if tag == 1:
            ln, p = varint(d, p); p += ln
        elif tag in (2, 3, 4, 9):
            _, p = varint(d, p)
        elif tag == 5:
            _, p = varint(d, p)
            ln, p = varint(d, p); p += ln
        elif tag == 6:
            lv, p = varint(d, p); num, p = varint(d, p); res['del'].append((lv, num))
        elif tag == 7:
            lv, p = varint(d, p); num, p = varint(d, p); fs, p = varint(d, p)
            ln, p = varint(d, p); sm = d[p:p + ln]; p += ln
            ln, p = varint(d, p); lg = d[p:p + ln]; p += ln
            res['new'].append((lv, num, fs, sm, lg))
        else:
            break
    return res

def write_record(f, payload):
    """在当前块剩余空间内写一条 FULL 记录；不够就先填 0 到下一块"""
    pos = f.tell()
    off = pos % BLOCK
    need = 7 + len(payload)
    if BLOCK - off < need:
        f.write(b'\x00' * (BLOCK - off))
    crc = mask_crc(crc32c(bytes([LOG_FULL]) + payload))
    f.write(struct.pack('<IHB', crc, len(payload), LOG_FULL))
    f.write(payload)

def main():
    db = sys.argv[1]
    dry = '--dry' in sys.argv
    cur = open(os.path.join(db, 'CURRENT')).read().strip()
    mf = os.path.join(db, cur)
    recs = read_log(mf)
    files = {}
    for r in recs:
        e = parse_edit(r)
        for lv, num, fs, sm, lg in e['new']:
            files[num] = (lv, fs, sm, lg)
        for lv, num in e['del']:
            files.pop(num, None)
    print('MANIFEST %s: %d 条记录, %d 个文件' % (cur, len(recs), len(files)))

    edits = []
    for num in sorted(files):
        lv, fs, sm, lg = files[num]
        p = os.path.join(db, '%06d.ldb' % num)
        if not os.path.exists(p):
            print('  %06d.ldb 缺失, 跳过' % num)
            continue
        real = os.path.getsize(p)
        if real == fs:
            continue
        edits.append((lv, num, fs, real, sm, lg))
        print('  %06d.ldb lv=%d %d -> %d' % (num, lv, fs, real))

    if not edits:
        print('没有需要修正的文件')
        return
    if dry:
        print('dry run, 未写入')
        return

    payload = bytearray()
    for lv, num, fs, real, sm, lg in edits:
        payload += put_varint(6) + put_varint(lv) + put_varint(num)
    for lv, num, fs, real, sm, lg in edits:
        payload += put_varint(7) + put_varint(lv) + put_varint(num) + put_varint(real)
        payload += put_bytes(sm) + put_bytes(lg)

    before = os.path.getsize(mf)
    with open(mf, 'r+b') as f:
        f.seek(0, 2)
        write_record(f, bytes(payload))
    after = os.path.getsize(mf)
    print('追加 VersionEdit: %d 个文件, MANIFEST %d -> %d 字节' % (len(edits), before, after))

if __name__ == '__main__':
    main()
