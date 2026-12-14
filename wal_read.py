# -*- coding: utf-8 -*-
"""读 LevelDB WAL (.log), 输出 (user_key, seq, value)"""
import sys, collections

BS = 32768


def iter_records(data):
    pending = b''
    for bs in range(0, len(data), BS):
        blk = data[bs:bs + BS]
        p = 0
        while p + 7 <= len(blk):
            ln = int.from_bytes(blk[p + 4:p + 6], 'little')
            typ = blk[p + 6]
            if ln == 0 and typ == 0:
                break
            body = blk[p + 7:p + 7 + ln]
            if typ == 1:
                if pending:
                    pending = b''
                yield body
            elif typ == 2:
                pending = body
            elif typ == 3:
                pending += body
            elif typ == 4:
                pending += body
                yield pending
                pending = b''
            p += 7 + ln


def varint(b, p):
    r = 0; s = 0
    while True:
        c = b[p]; p += 1
        r |= (c & 0x7f) << s
        if not (c & 0x80):
            return r, p
        s += 7


def iter_batches(body):
    if len(body) < 12:
        return
    seq = int.from_bytes(body[0:8], 'little')
    cnt = int.from_bytes(body[8:12], 'little')
    if cnt > 100000:
        return
    p = 12
    out = []
    for i in range(cnt):
        if p >= len(body):
            break
        t = body[p]; p += 1
        kl, p = varint(body, p)
        k = body[p:p + kl]; p += kl
        v = b''
        if t == 1:
            vl, p = varint(body, p)
            v = body[p:p + vl]; p += vl
        out.append((k, seq + i, v, t))
    return out


def main(path):
    data = open(path, 'rb').read()
    print("文件 %s, %d 字节" % (path.split('/')[-1], len(data)))
    nrec = 0; nb = 0; nkv = 0; bad = 0
    tags = collections.Counter()
    lens = collections.Counter()
    seqs = []
    sample = []
    for body in iter_records(data):
        nrec += 1
        rows = iter_batches(body)
        if rows is None:
            bad += 1
            continue
        nb += 1
        for k, sq, v, t in rows:
            nkv += 1
            seqs.append(sq)
            lens[len(k)] += 1
            if len(k) >= 5:
                tags["tag=%02x" % k[-1]] += 1
            if len(sample) < 8:
                sample.append((k, sq, len(v), t))
    print("record %d, batch %d (坏 %d), kv %d" % (nrec, nb, bad, nkv))
    if seqs:
        print("seq 范围 %d .. %d" % (min(seqs), max(seqs)))
    print("key 长度分布:", dict(sorted(lens.items())[:12]))
    print("tag 分布:", tags.most_common(8))
    print("\n前几条:")
    for k, sq, vl, t in sample:
        print("  seq=%d type=%d vlen=%d key=%s" % (sq, t, vl, k[:24].hex()))


if __name__ == '__main__':
    main(sys.argv[1])
