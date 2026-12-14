# -*- coding: utf-8 -*-
"""只读诊断：游戏跑在 Sandboxie 里时，它读写的到底是哪一份 db？

Sandboxie 会把沙盒里程序的写入重定向到沙盒目录（例如
C:\\Sandbox\\<用户>\\<沙盒名>\\user\\current\\AppData\\Roaming\\...）。
一旦某个文件在沙盒里有了副本，游戏之后只读那份副本，
你的工具改"真实目录"就等于没改；反过来新建的文件游戏也可能看不到。

这个脚本不写任何东西，只对比两份 db：
  * 哪些文件只在一边有
  * 同名文件大小 / 修改时间 / 内容是否一致
  * 两边各自的最大 seq（越大越新，游戏实际在用的通常是更新的那份）

用法: python sandbox_check.py --real <真实世界目录> --box <沙盒里同一个世界的目录>
"""
import os, sys, hashlib, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import worldview as WV


def files(db):
    out = {}
    if not os.path.isdir(db):
        return out
    for f in os.listdir(db):
        p = os.path.join(db, f)
        if os.path.isfile(p):
            st = os.stat(p)
            out[f] = (st.st_size, st.st_mtime, p)
    return out


def sha1(p):
    h = hashlib.sha1()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()[:12]


def fmt(t):
    return time.strftime('%m-%d %H:%M:%S', time.localtime(t))


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if '--real' not in args or '--box' not in args:
        raise SystemExit(__doc__)
    real = os.path.join(args[args.index('--real') + 1], 'db')
    box = os.path.join(args[args.index('--box') + 1], 'db')
    a, b = files(real), files(box)
    if not b:
        print('沙盒里没有这个世界的 db 副本 → 游戏读写的就是真实目录，可以排除沙盒因素。')
        return 0
    print('沙盒里存在 db 副本（%d 个文件）。游戏对这些文件的读写都发生在沙盒里。\n' % len(b))
    only_box = sorted(set(b) - set(a))
    only_real = sorted(set(a) - set(b))
    if only_box:
        print('只在沙盒里有（游戏新写的，真实目录看不到）：')
        for f in only_box:
            print('   %-22s %10d  %s' % (f, b[f][0], fmt(b[f][1])))
    if only_real:
        print('只在真实目录有（沙盒里的游戏看不到，或已被它删掉）：')
        for f in only_real:
            print('   %-22s %10d  %s' % (f, a[f][0], fmt(a[f][1])))
    diff = []
    for f in sorted(set(a) & set(b)):
        if a[f][0] != b[f][0] or sha1(a[f][2]) != sha1(b[f][2]):
            diff.append(f)
    if diff:
        print('两边内容不同：')
        for f in diff:
            print('   %-22s 真实 %10d %s | 沙盒 %10d %s'
                  % (f, a[f][0], fmt(a[f][1]), b[f][0], fmt(b[f][1])))
    for name, d in (('真实目录', real), ('沙盒', box)):
        try:
            v = WV.WorldView(d, key_filter=lambda uk: False)
            print('%s：最大 seq %d，当前 log %s' % (name, v.max_seq,
                  os.path.basename(v.current_log) if v.current_log else '无'))
            for w in v.warnings:
                print('   注意：' + w)
        except Exception as e:
            print('%s：读取失败 %s' % (name, e))
    print('\n结论：如果沙盒那份更新，游戏实际在用的是沙盒副本，工具应当改它'
          '（把 MC_WORLDS_REAL 指向沙盒里的 minecraftWorlds）。\n'
          '不要为了"统一"去清空沙盒：沙盒副本里可能有真实目录没有的最新进度。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
