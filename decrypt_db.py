# -*- coding: utf-8 -*-
"""复制 db 到临时目录并解密(只读源目录)
用法: python decrypt_db.py <源db> <输出目录>
"""
import sys, os, shutil, time

KEY = b"88329851"
MAGICS = (b"\x80\x1d\x30\x01", b"\x90\x1d\x30\x01")

def decrypt(buf):
    if len(buf) < 4 or buf[:4] not in MAGICS:
        return None
    body = bytearray(buf[4:])
    k = KEY
    for i in range(len(body)):
        body[i] ^= k[i & 7]
    return bytes(body)

src, dst = sys.argv[1], sys.argv[2]

def _snap():
    out = {}
    for f in os.listdir(src):
        sp = os.path.join(src, f)
        try:
            if os.path.isfile(sp):
                out[f] = os.path.getsize(sp)
        except OSError:
            continue          # 压缩中刚被删掉的文件
    return out

def _copy_once(files):
    if os.path.exists(dst):
        shutil.rmtree(dst)
    os.makedirs(dst, exist_ok=True)
    n_enc = n_plain = 0
    for f in sorted(files):
        sp = os.path.join(src, f)
        try:
            d = open(sp, "rb").read()
        except OSError:
            continue
        out = decrypt(d)
        if out is not None:
            open(os.path.join(dst, f), "wb").write(out)
            n_enc += 1
        else:
            try:
                shutil.copy2(sp, os.path.join(dst, f))
                n_plain += 1
            except OSError:
                continue
    return n_enc, n_plain

# 游戏在写库时文件会持续新增/变动，反复拷到"源文件集合稳定且数量对上"为止
best = None
for attempt in range(3):
    a = _snap()
    time.sleep(0.8)
    b = _snap()
    if set(a) != set(b):
        continue                      # 还在变，重来
    n_enc, n_plain = _copy_once(b)
    got = len([f for f in os.listdir(dst)]) if os.path.isdir(dst) else 0
    if got == len(b):
        best = (n_enc, n_plain, len(b))
        break
    time.sleep(0.6)

if best is None:
    # 最后兜底：再拷一次，并如实报告差异
    b = _snap()
    n_enc, n_plain = _copy_once(b)
    got = len(os.listdir(dst)) if os.path.isdir(dst) else 0
    print("警告：源文件仍在变化（源 %d / 副本 %d），本次结果可能不完整" % (len(b), got))
else:
    print("解密 %d 个文件, 原样复制 %d 个（源共 %d 个）-> %s" % (best[0], best[1], best[2], dst))
