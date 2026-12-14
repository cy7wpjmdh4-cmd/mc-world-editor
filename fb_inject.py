# -*- coding: utf-8 -*-
"""给指定玩家的 NBT 注入 7stars_fastbuilder 权限条目（WAL 追加，旧字节一个不动）

用法: python fb_inject.py <db目录> <uid> --backup <备份父目录> [--dry]
"""
import os, sys, shutil, struct, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fb_perm as F
from sst_write import crc32c, mask_crc

BS = 32768
MAX_FRAG = BS - 7


# ---------- 构造新值 ----------
def enc_str(s):
    b = s.encode()
    return b"\xc4" + bytes([len(b)]) + b


def build_entry():
    """键字符串 + 值(0x85 五字段容器)"""
    body = (
        enc_str("cross_load") + b"\xc2"
        + enc_str("cross_save") + b"\xc2"
        + enc_str("level") + b"\x01"
        + enc_str("name") + enc_str("ioip")
        + enc_str("hud_pos") + b"\xc0"
    )
    return enc_str("7stars_fastbuilder") + b"\x85" + body


def inject(value):
    i = value.find(b"scriptData")
    if i < 0:
        raise SystemExit("这个玩家 NBT 里没有 scriptData")
    p = i + len("scriptData")
    (ln,) = struct.unpack_from("<I", value, p)
    payload = value[p + 4:p + 4 + ln]
    d, used = F.dec_val(payload, 0)
    if used != len(payload):
        raise SystemExit("scriptData 解码长度不符: %d != %d" % (used, len(payload)))
    if not isinstance(d, dict):
        raise SystemExit("scriptData 不是字典")
    if "7stars_fastbuilder" in d:
        raise SystemExit("已经有 7stars_fastbuilder，不动")
    n = len(d)
    if not (0x80 <= payload[0] <= 0xbf) or (payload[0] & 0x1f) != n:
        raise SystemExit("头部计数对不上: 0x%02x vs %d" % (payload[0], n))
    new_payload = bytes([0x80 | (n + 1)]) + build_entry() + payload[1:]
    new_value = value[:p] + struct.pack("<I", len(new_payload)) + new_payload + value[p + 4 + ln:]
    q = new_value.find(b"scriptData") + len("scriptData")
    (ln2,) = struct.unpack_from("<I", new_value, q)
    d2, used2 = F.dec_val(new_value[q + 4:q + 4 + ln2], 0)
    assert "7stars_fastbuilder" in d2 and used2 == ln2
    return new_value, d2


# ---------- WAL 追加（按 32KB 块正确切片） ----------
def hdr(t, data):
    crc = mask_crc(crc32c(bytes([t]) + data))
    return struct.pack("<IHB", crc, len(data), t) + data


def xor_enc(b, phase):
    KEY = b"88329851"
    return bytes(c ^ KEY[(i + phase) % 8] for i, c in enumerate(b))


def append_wal(logpath, key, value, seq):
    size = os.path.getsize(logpath)
    pos = size % BS
    pre = b""
    if pos and BS - pos < 7:                 # 块尾塞不下头部 → 补零
        pre += b"\x00" * (BS - pos)
        pos = 0
    batch = struct.pack("<QI", seq, 1) + b"\x01" + F.varint_bytes(len(key)) + key \
        + F.varint_bytes(len(value)) + value
    out = b""
    rest = batch
    while rest:
        room = BS - pos - 7
        take = min(room, len(rest))
        chunk, rest = rest[:take], rest[take:]
        if not out and not rest:
            t = 1
        elif not out:
            t = 2
        elif rest:
            t = 3
        else:
            t = 4
        out += hdr(t, chunk)
        pos += 7 + take
        if pos == BS:
            pos = 0
    with open(logpath, "ab") as f:
        blob = pre + out
        head = open(logpath, "rb").read(4)
        if head in F.MAGICS:               # 网易加密：追加部分同样 XOR
            blob = xor_enc(blob, (size - 4) % 8)
        f.write(blob)
    return size + len(pre), len(pre) + len(out)


_PLAIN = {}


def plain_path(p):
    """网易加密的 .ldb 先解到临时文件，返回可给 chunk_parse 用的路径"""
    if p in _PLAIN:
        return _PLAIN[p]
    d = open(p, "rb").read()
    if d[:4] in F.MAGICS:
        body = bytearray(d[4:])
        KEY = b"88329851"
        for i in range(len(body)):
            body[i] ^= KEY[i & 7]
        import tempfile
        tmp = os.path.join(tempfile.gettempdir(), os.path.basename(p) + ".plain")
        open(tmp, "wb").write(bytes(body))
        _PLAIN[p] = tmp
        return tmp
    _PLAIN[p] = p
    return p


def global_max_seq(db):
    import chunk_parse as cp
    mx = 0
    for fn in os.listdir(db):
        p = os.path.join(db, fn)
        if fn.endswith(".log"):
            data = F.dec_file(p)
            for body in F.iter_records(data):
                for k, seq, v, t in F.iter_batch(body):
                    mx = max(mx, seq)
        elif fn.endswith(".ldb"):
            for k, v in cp.sst_kv(plain_path(p)):
                mx = max(mx, int.from_bytes(k[-8:-1], "little"))
    return mx


def main():
    db = sys.argv[1]
    uid = sys.argv[2]
    dry = "--dry" in sys.argv
    bdir = None
    for i, a in enumerate(sys.argv):
        if a == "--backup":
            bdir = sys.argv[i + 1]

    logs = sorted((f for f in os.listdir(db) if f.endswith(".log")),
                  key=lambda f: os.path.getmtime(os.path.join(db, f)))
    if not logs:
        raise SystemExit("db 里没有 .log，不能走 WAL 追加")
    logpath = os.path.join(db, logs[-1])
    key = ("player_uid_" + uid).encode()

    old = None
    data = F.dec_file(logpath)
    for body in F.iter_records(data):
        for k, seq, v, t in F.iter_batch(body):
            if k == key and t == 1:
                old = v
    where = logs[-1]
    if old is None:
        import chunk_parse as cp
        for fn in sorted(os.listdir(db)):
            if not fn.endswith(".ldb"):
                continue
            for k, v in cp.sst_kv(plain_path(os.path.join(db, fn))):
                if k[:-8] == key:
                    old = v; where = fn
    if old is None:
        raise SystemExit("找不到 %s" % key.decode())

    print("命中 %s  来源=%s  值 %d 字节" % (key.decode(), where, len(old)))
    new, parsed = inject(old)
    print("注入后 %d 字节 (+%d)" % (len(new), len(new) - len(old)))
    print("7stars_fastbuilder =", parsed["7stars_fastbuilder"])
    if dry:
        print("[dry] 不写盘")
        return
    if not bdir:
        raise SystemExit("必须给 --backup 目录")

    bpath = os.path.join(bdir, "db_backup_" + time.strftime("%m%d_%H%M%S"))
    shutil.copytree(db, bpath)
    print("备份 ->", bpath)

    seq = global_max_seq(db) + 1
    at, n = append_wal(logpath, key, new, seq)
    print("追加 %s: 偏移 %d, %d 字节, seq=%d" % (logs[-1], at, n, seq))

    # 回读
    data2 = F.dec_file(logpath)
    got = None
    for body in F.iter_records(data2):
        for k, s2, v, t in F.iter_batch(body):
            if k == key and s2 == seq:
                got = v
    assert got == new, "回读不一致"
    print("回读一致 ✓  %d -> %d 字节" % (len(data), len(data2)))


if __name__ == "__main__":
    main()
