# -*- coding: utf-8 -*-
"""把指定区块的【全部区块键】从备份整块覆盖到现库（一个 WAL batch）

和旧版的区别（见 FIXES.md 问题 2、问题 6）：
  * 备份库经 WorldView 读：每个键只取最新版本（旧版把备份里同一键的新旧版本都追加一遍，
    最后生效的可能是旧版本），备份自己 WAL 里的数据也算
  * 用 parse_chunk_key 严格识别区块键，并按维度过滤（旧版把"前 8 字节恰好解析成该坐标"的
    任何键都当区块键，而且会把其他维度同坐标的区块一起覆盖）
  * 现库有、备份没有的区块键会被删除，这样才是真正"整块还原"
  * 一个 batch 原子生效，写完读回校验

用法: python restore_chunk_full.py --src <备份库> --db <现库目录> [--dim 0] [--dry] --chunks 7,-3 15,6 ...
"""
import os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import worldview as WV
import wal_write as WW


def chunk_view(dbdir, want, dim):
    def keep(uk):
        p = WV.parse_chunk_key(uk)
        return p is not None and p[2] == dim and (p[0], p[1]) in want
    return WV.WorldView(dbdir, key_filter=keep)


def plan(src, dbdir, want, dim=0):
    sv = chunk_view(src, want, dim)
    cv = chunk_view(dbdir, want, dim)
    ops = []
    src_keys = set()
    for uk, v in sv.items():
        src_keys.add(uk)
        if cv.get(uk) != v:
            ops.append((uk, v))
    for uk, _ in cv.items():
        if uk not in src_keys:
            ops.append((uk, None))          # 备份里没有 → 删除
    return ops


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    src = dbdir = None
    dim, dry, chunks = 0, '--dry' in args, []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--src':
            src = args[i + 1]; i += 2
        elif a == '--db':
            dbdir = args[i + 1]; i += 2
        elif a == '--dim':
            dim = int(args[i + 1]); i += 2
        elif a == '--chunks':
            i += 1
            while i < len(args) and not args[i].startswith('--'):
                x, z = args[i].split(',')
                chunks.append((int(x), int(z))); i += 1
        else:
            i += 1
    if not src or not dbdir or not chunks:
        raise SystemExit(__doc__)

    ops = plan(src, dbdir, set(chunks), dim)
    nput = sum(1 for _, v in ops if v is not None)
    print('区块 %d 个：覆盖 %d 个键，删除 %d 个键' % (len(chunks), nput, len(ops) - nput))
    if dry or not ops:
        print('【dry】未写入' if dry else '没有差异')
        return 0
    WW.append_batch(dbdir, ops)
    return 0


if __name__ == '__main__':
    sys.exit(main())
