# -*- coding: utf-8 -*-
"""把指定区块的【全部键】从旧备份整块覆盖到现库（WAL 追加）

用法: python restore_chunk_full.py --src <旧明文库> --db <现库目录> --chunks 7,-3 15,6 ...
"""
import os, sys, struct

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, 'modules'))
sys.path.insert(0, os.path.join(HERE, 'panel'))

import chunk_parse as cp
import fb_inject as FB


def main():
    src = dbdir = None
    chunks = []
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == '--src':
            src = args[i + 1]
        elif a == '--db':
            dbdir = args[i + 1]
        elif a == '--chunks':
            chunks = [(int(p.split(',')[0]), int(p.split(',')[1])) for p in args[i + 1:]]
    if not src or not dbdir or not chunks:
        raise SystemExit(__doc__)
    want = set(chunks)

    plan = []
    for fn in os.listdir(src):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(src, fn)):
            uk = k[:-8]
            if len(uk) < 9:
                continue
            cx, cz = struct.unpack('<ii', uk[:8])
            if (cx, cz) in want:
                plan.append((uk, v))
    print('来自昨天的备份：%d 个键（%d 个区块）' % (len(plan), len(want)))
    by_tag = {}
    for uk, v in plan:
        by_tag[uk[8]] = by_tag.get(uk[8], 0) + 1
    print('按标签: ' + ', '.join('0x%02x×%d' % (t, n) for t, n in sorted(by_tag.items())))

    logs = sorted(f for f in os.listdir(dbdir) if f.endswith('.log'))
    if not logs:
        raise SystemExit('库里没有 .log')
    logpath = os.path.join(dbdir, logs[-1])
    seq = FB.global_max_seq(dbdir) + 1
    print('WAL %s 起始 seq=%d' % (logs[-1], seq))
    for uk, v in plan:
        FB.append_wal(logpath, uk, v, seq)
        seq += 1
    print('已追加 %d 条' % len(plan))


if __name__ == '__main__':
    main()
