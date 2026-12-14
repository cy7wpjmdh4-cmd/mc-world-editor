# -*- coding: utf-8 -*-
"""解析网易版 world db 的 WAL，抽出玩家脚本数据(scriptData)与快速建造权限字段"""
import os, sys, json

BS = 32768
KEY = b"88329851"
MAGICS = (b"\x80\x1d\x30\x01", b"\x90\x1d\x30\x01")


def varint(b, p):
    r = 0; s = 0
    while True:
        c = b[p]; p += 1
        r |= (c & 0x7f) << s
        if not c & 0x80:
            return r, p
        s += 7


def varint_bytes(n):
    out = bytearray()
    while True:
        c = n & 0x7f
        n >>= 7
        if n:
            out.append(c | 0x80)
        else:
            out.append(c)
            return bytes(out)


def iter_records(data):
    pending = b""
    for bs in range(0, len(data), BS):
        blk, p = data[bs:bs + BS], 0
        while p + 7 <= len(blk):
            ln = int.from_bytes(blk[p + 4:p + 6], "little")
            typ = blk[p + 6]
            if ln == 0 and typ == 0:
                break
            body = blk[p + 7:p + 7 + ln]
            if typ == 1:
                pending = b""; yield body
            elif typ == 2:
                pending = body
            elif typ == 3:
                pending += body
            elif typ == 4:
                pending += body; yield pending; pending = b""
            p += 7 + ln


def iter_batch(body):
    if len(body) < 12:
        return
    seq = int.from_bytes(body[0:8], "little")
    cnt = int.from_bytes(body[8:12], "little")
    if cnt > 100000:
        return
    p, out = 12, []
    try:
        for i in range(cnt):
            t = body[p]; p += 1
            kl, p = varint(body, p)
            k = body[p:p + kl]; p += kl
            v = b""
            if t == 1:
                vl, p = varint(body, p)
                v = body[p:p + vl]; p += vl
            out.append((k, seq + i, v, t))
    except IndexError:
        return
    for o in out:
        yield o


def dec_file(path):
    d = open(path, "rb").read()
    if d[:4] in MAGICS:
        body = bytearray(d[4:])
        for i in range(len(body)):
            body[i] ^= KEY[i & 7]
        return bytes(body)
    return d


def dec_val(b, p):
    t = b[p]; p += 1
    if t <= 0x7f:                      # 小整数
        return t, p
    if t == 0xc0:
        return None, p
    if t == 0xc1:
        return 0, p
    if t == 0xc2:
        return False, p
    if t == 0xc3:
        return True, p
    if t in (0xc4, 0xc8):              # 字符串: 1 字节长度
        n = b[p]; p += 1
        return b[p:p + n].decode("utf-8", "replace"), p + n
    if 0x80 <= t <= 0xbf:              # 容器: 低 5 位是条目数
        n = t & 0x1f
        out = {}
        for _ in range(n):
            kt = b[p]; p += 1
            if kt not in (0xc4, 0xc8):
                raise ValueError("key 不是字符串 @%d" % p)
            kl = b[p]; p += 1
            k = b[p:p + kl].decode("utf-8", "replace"); p += kl
            v, p = dec_val(b, p)
            out[k] = v
        return out, p
    raise ValueError("未知类型 0x%02x @%d" % (t, p))


def find_script(b):
    """在 NBT 里定位 scriptData 的紧凑串，返回 dict 或 None"""
    i = b.find(b"scriptData")
    if i < 0:
        return None
    p = i + len("scriptData")
    n = int.from_bytes(b[p:p + 4], "little")
    p += 4
    try:
        d, _ = dec_val(b[p:p + n], 0)
        return d
    except Exception as e:
        return {"_err": str(e)}


def main():
    src = sys.argv[1]
    rows = {}
    files = [f for f in os.listdir(src) if f.endswith(".log")]
    for fn in sorted(files):
        data = dec_file(os.path.join(src, fn))
        for body in iter_records(data):
            for k, seq, v, t in iter_batch(body):
                if not k.startswith(b"player_uid_"):
                    continue
                uid = k[len(b"player_uid_"):].decode()
                sd = find_script(v)
                if not sd or "7stars_fastbuilder" not in sd:
                    continue
                fb = sd["7stars_fastbuilder"]
                prev = rows.get(uid)
                if prev and prev.get("_seq", -1) > seq:
                    continue
                rows[uid] = {"_seq": seq, "_file": fn, "_keys": list(sd.keys()), **fb}
    print(json.dumps(rows, ensure_ascii=False, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
