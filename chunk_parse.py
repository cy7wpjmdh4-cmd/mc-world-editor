# -*- coding: utf-8 -*-
"""解析基岩版 subchunk v8/v9: 4096 索引(位压缩, XZY, Y最快) + palette(小端NBT)
用法: python chunk_parse.py [单块测试]"""
import os, struct, zlib, sys
from collections import Counter

DB = os.environ.get("MC_DB") or os.path.join(__import__("tempfile").gettempdir(), "mcdb")

def varint(b, p):
    r = 0; s = 0
    while True:
        c = b[p]; p += 1
        r |= (c & 0x7f) << s
        if not (c & 0x80): break
        s += 7
    return r, p

# ---------- 最小 NBT (小端, 字符串长度用 varint) ----------
def nbt_string(b, p):
    # 磁盘上的基岩 NBT 用 uint16 LE 长度(不是网络用的 varint)
    ln = b[p] | (b[p+1] << 8)
    p += 2
    return b[p:p+ln].decode("utf-8", "replace"), p + ln

def nbt_payload(b, p, t):
    if t == 1: return b[p], p + 1
    if t == 2: return struct.unpack("<h", b[p:p+2])[0], p + 2
    if t == 3: return struct.unpack("<i", b[p:p+4])[0], p + 4
    if t == 4: return struct.unpack("<q", b[p:p+8])[0], p + 8
    if t == 5: return struct.unpack("<f", b[p:p+4])[0], p + 4
    if t == 6: return struct.unpack("<d", b[p:p+8])[0], p + 8
    if t == 7:
        ln = struct.unpack("<i", b[p:p+4])[0]; return b[p+4:p+4+ln], p + 4 + ln
    if t == 8:
        s, p = nbt_string(b, p); return s, p
    if t == 9:
        it = b[p]; ln = struct.unpack("<i", b[p+1:p+5])[0]; p += 5
        arr = []
        for _ in range(ln):
            v, p = nbt_payload(b, p, it); arr.append(v)
        return arr, p
    if t == 10:
        d, p = nbt_compound(b, p); return d, p
    if t == 11:
        ln = struct.unpack("<i", b[p:p+4])[0]; return list(struct.unpack("<%di" % ln, b[p+4:p+4+4*ln])), p + 4 + 4*ln
    if t == 12:
        ln = struct.unpack("<i", b[p:p+4])[0]; return list(struct.unpack("<%dq" % ln, b[p+4:p+4+8*ln])), p + 4 + 8*ln
    raise ValueError("nbt type %d" % t)

def nbt_compound(b, p):
    out = {}
    while True:
        t = b[p]; p += 1
        if t == 0:
            return out, p
        name, p = nbt_string(b, p)
        val, p = nbt_payload(b, p, t)
        out[name] = val

# ---------- subchunk ----------
def parse_subchunk(v):
    """返回 [ (palette[dict], indices list) ... ] 每层一个"""
    if len(v) < 3: return []
    ver = v[0]; layers = v[1]; y = v[2]
    p = 3
    result = []
    for _ in range(layers):
        hdr = v[p]; p += 1
        bits = hdr >> 1
        persistent = (hdr & 1) == 1
        if bits == 0:
            # 单一方块: palette 只有一个条目, 直接跟 NBT, 没有 count 字段
            t = v[p]; p += 1
            nm, p = nbt_string(v, p)
            d, p = nbt_compound(v, p)
            indices = [0] * 4096
            result.append(([d], indices, bits))
            continue
        per_word = 32 // bits
        nwords = (4096 + per_word - 1) // per_word
        indices = []
        mask = (1 << bits) - 1
        for w in range(nwords):
            word = struct.unpack("<I", v[p:p+4])[0]; p += 4
            for k in range(per_word):
                if len(indices) >= 4096: break
                indices.append((word >> (k * bits)) & mask)
        pcount = struct.unpack("<i", v[p:p+4])[0]; p += 4
        palette = []
        for _ in range(pcount):
            t = v[p]; p += 1
            nm, p = nbt_string(v, p)
            d, p = nbt_compound(v, p)
            palette.append(d)
        result.append((palette, indices, bits))
    return result

# ---------- 读 db ----------
def read_block(f, off, size):
    f.seek(off); raw = f.read(size); t = f.read(1)[0]
    if t == 0: return raw
    if t == 1:
        import snappy_lite
        return snappy_lite.decompress(raw)
    if t == 2: return zlib.decompress(raw)
    if t == 4: return zlib.decompress(raw, -15)
    raise RuntimeError("type %d" % t)

def iter_block(data):
    n = len(data)
    count = struct.unpack("<I", data[n-4:])[0] if n >= 4 else 0
    if count * 4 + 4 > n:          # 尾部不是合法的 restart 数组
        count = 0
    end = n - 4 - count * 4
    if count == 0 or end <= 0 or end > n: end = n
    p = 0; prev = b""
    while p < end:
        try:
            shared, p = varint(data, p)
            non, p = varint(data, p)
            vlen, p = varint(data, p)
            if p + non + vlen > n: break
            key = prev[:shared] + data[p:p+non]; p += non
            val = data[p:p+vlen]; p += vlen
            prev = key
            yield key, val
        except Exception:
            break

def sst_kv(path):
    out = []
    with open(path, "rb") as f:
        f.seek(0, 2); fsize = f.tell()
        f.seek(fsize - 48); footer = f.read(48)
        p = 0
        mo, p = varint(footer, p); ms, p = varint(footer, p)
        io, p = varint(footer, p); isz, p = varint(footer, p)
        index = read_block(f, io, isz)
        for _, handle in iter_block(index):
            q = 0
            ho, q = varint(handle, q); hs, q = varint(handle, q)
            try: blk = read_block(f, ho, hs)
            except Exception: continue
            for k, val in iter_block(blk):
                out.append((k, val))
    return out

# ---------- main: 单块测试 ----------
if __name__ == "__main__":
    files = sorted([x for x in os.listdir(DB) if x.endswith(".ldb")], reverse=True)
    for fn in files:
        try:
            kv = sst_kv(os.path.join(DB, fn))
        except Exception:
            continue
        for k, v in kv:
            if len(k) >= 13 and k[12] == 0x2f and len(v) > 50:
                print("file %s  value %d bytes" % (fn, len(v)))
                subs = parse_subchunk(v)
                for si, (pf, idx, bits) in enumerate(subs):
                    print("  层%d: bits=%d palette=%d 种, 索引范围 %d..%d" % (
                        si, bits, len(pf), min(idx), max(idx)))
                    cnt = Counter(idx)
                    for i, c in cnt.most_common(6):
                        nm = pf[i].get("name", "?") if i < len(pf) else "越界"
                        print("     %-34s %5d 格  %s" % (nm, c, pf[i].get("states", "") if i < len(pf) else ""))
                sys.exit(0)
