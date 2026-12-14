# -*- coding: utf-8 -*-
"""按 leveldb-mcpe 格式重写 SST: 块用 raw deflate(type=4) + crc32c, 不写 bloom filter
用法:
  python sst_write.py test <file.ldb>      # 往返测试(不改数据)
  python sst_write.py rewrite <dir>        # 批量: 改 y=-64 为 deny 并重写受影响的 .ldb
"""
import os, sys, zlib, struct
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chunk_parse as cp

MAGIC = 0xdb4775248b80fb57

_CRC_TABLE = []
for i in range(256):
    c = i
    for _ in range(8):
        c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
    _CRC_TABLE.append(c)

def crc32c(data):
    c = 0xFFFFFFFF
    for b in data:
        c = _CRC_TABLE[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF

def mask_crc(c):
    """LevelDB 存的是 masked crc32c, 不是原始值"""
    return (((c >> 15) | ((c << 17) & 0xFFFFFFFF)) + 0xa282ead8) & 0xFFFFFFFF

def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b); break
    return bytes(out)

def deflate(data):
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    return co.compress(data) + co.flush()

def encode_entry(key, value, shared=0):
    non = len(key) - shared
    return varint(shared) + varint(non) + varint(len(value)) + key[shared:] + value

def make_block(entries):
    """entries: [(key, value)] -> 压缩块 + type + crc, 含 restart array
    与 LevelDB 一致：restart 点 shared=0，其余条目复用与上一条 key 的共同前缀"""
    raw = bytearray()
    restarts = []
    last_key = b""
    for i, (k, v) in enumerate(entries):
        if i % 16 == 0:
            restarts.append(len(raw))
            shared = 0
        else:
            m = min(len(k), len(last_key))
            shared = 0
            while shared < m and k[shared] == last_key[shared]:
                shared += 1
        raw += encode_entry(k, v, shared)
        last_key = k
    for r in restarts:
        raw += struct.pack("<I", r)
    raw += struct.pack("<I", len(restarts))
    comp = deflate(bytes(raw))
    typ = 4
    crc = mask_crc(crc32c(comp + bytes([typ])))
    return comp + bytes([typ]) + struct.pack("<I", crc)

def build_sst(entries, block_size=4096):
    """entries 已按 key 排序; 返回完整 SST 字节"""
    out = bytearray()
    blocks = []          # (last_key, offset, size)
    cur = []; cur_size = 0
    for k, v in entries:
        cur.append((k, v))
        cur_size += len(k) + len(v) + 12
        if cur_size >= block_size:
            blk = make_block(cur)
            blocks.append((cur[-1][0], len(out), len(blk) - 5))  # size 不含 trailer
            out += blk
            cur = []; cur_size = 0
    if cur:
        blk = make_block(cur)
        blocks.append((cur[-1][0], len(out), len(blk) - 5))
        out += blk

    # index block
    idx_entries = [(k, varint(off) + varint(sz)) for k, off, sz in blocks]
    idx_blk = make_block(idx_entries)
    idx_off = len(out); idx_size = len(idx_blk) - 5
    out += idx_blk

    # 空 metaindex
    meta_blk = make_block([])
    meta_off = len(out); meta_size = len(meta_blk) - 5
    out += meta_blk

    # footer: 40 字节(两个 handle + padding) + 8 magic
    footer = varint(meta_off) + varint(meta_size) + varint(idx_off) + varint(idx_size)
    footer = footer + b"\x00" * (40 - len(footer))
    footer += struct.pack("<Q", MAGIC)
    out += footer
    return bytes(out)

def read_sst(path):
    return cp.sst_kv(path)

def test(path):
    ents = read_sst(path)
    data = build_sst(ents)
    tmp = path + ".new"
    open(tmp, "wb").write(data)
    back = read_sst(tmp)
    same = len(ents) == len(back) and all(a[0] == b[0] and a[1] == b[1] for a, b in zip(ents, back))
    print("%s: %d 条, 原 %d 字节 -> 新 %d 字节, 往返一致=%s" % (
        os.path.basename(path), len(ents), os.path.getsize(path), len(data), same))
    os.remove(tmp)
    return same

def split_sub(v):
    ver = v[0]; n = v[1]; sy = struct.unpack("<b", v[2:3])[0]
    p = 3; layers = []
    for _ in range(n):
        hdr = v[p]; p += 1
        bits = hdr >> 1; pers = hdr & 1
        if bits == 0:
            st = p; t = v[p]; p += 1
            ln = v[p] | (v[p+1] << 8); p += 2 + ln
            _, p = cp.nbt_compound(v, p)
            layers.append({"bits": 0, "pers": pers, "idx": None, "ents": [], "count": 1, "pal_raw": v[st:p]})
            continue
        per = 32 // bits; nw = (4096 + per - 1) // per
        mask = (1 << bits) - 1
        idx = []
        for w in range(nw):
            word = struct.unpack("<I", v[p:p+4])[0]; p += 4
            for k in range(per):
                if len(idx) < 4096:
                    idx.append((word >> (k * bits)) & mask)
        cnt = struct.unpack("<i", v[p:p+4])[0]; p += 4
        ents = []
        for _ in range(cnt):
            st = p; t = v[p]; p += 1
            ln = v[p] | (v[p+1] << 8); p += 2
            ns = p; p += ln
            dct, p = cp.nbt_compound(v, p)
            ents.append((dct.get("name", ""), v[st:p]))
        layers.append({"bits": bits, "pers": pers, "idx": idx, "ents": ents, "count": cnt})
    return ver, sy, layers

def rebuild_sub(ver, sy, layers):
    out = bytearray([ver, len(layers), sy & 0xFF])
    for L in layers:
        if L["bits"] == 0:
            out.append(L["pers"]); out += L["pal_raw"]; continue
        bits = L["bits"]
        out.append((bits << 1) | L["pers"])
        per = 32 // bits; nw = (4096 + per - 1) // per
        mask = (1 << bits) - 1
        for w in range(nw):
            word = 0
            for k in range(per):
                i = w * per + k
                if i < 4096:
                    word |= (L["idx"][i] & mask) << (k * bits)
            out += struct.pack("<I", word)
        out += struct.pack("<i", L["count"])
        out += b"".join(e[1] for e in L["ents"])
    return bytes(out)

def rewrite(dbdir="world_test/db_plain3"):
    import pickle
    from collections import defaultdict
    BASE = os.path.dirname(os.path.abspath(__file__))
    d = pickle.load(open(os.path.join(BASE, "y61_62.pkl"), "rb"))
    W = d[("minecraft:white_concrete", -61)]
    # 区域(白框闭环内部)
    xs = [p[0] for p in W]; zs = [p[1] for p in W]
    minx, maxx, minz, maxz = min(xs)-2, max(xs)+2, min(zs)-2, max(zs)+2
    w, h = maxx-minx+1, maxz-minz+1
    g = bytearray(w*h)
    for x, z in W:
        g[(x-minx)+(z-minz)*w] = 1
    from collections import deque
    outside = bytearray(w*h); q = deque()
    def seed(i, j):
        k = i+j*w
        if not g[k] and not outside[k]:
            outside[k] = 1; q.append((i, j))
    for i in range(w):
        seed(i, 0); seed(i, h-1)
    for j in range(h):
        seed(0, j); seed(w-1, j)
    while q:
        i, j = q.popleft()
        for di, dj in ((1,0),(-1,0),(0,1),(0,-1)):
            ni, nj = i+di, j+dj
            if 0 <= ni < w and 0 <= nj < h:
                k = ni+nj*w
                if not g[k] and not outside[k]:
                    outside[k] = 1; q.append((ni, nj))
    seen = bytearray(w*h); cells = set()
    for j in range(h):
        for i in range(w):
            k = i+j*w
            if not g[k] and not outside[k] and not seen[k]:
                q = deque([(i, j)]); seen[k] = 1
                while q:
                    a, b = q.popleft(); cells.add((a+minx, b+minz))
                    for da, db in ((1,0),(-1,0),(0,1),(0,-1)):
                        na, nb = a+da, b+db
                        if 0 <= na < w and 0 <= nb < h:
                            kk = na+nb*w
                            if not g[kk] and not outside[kk] and not seen[kk]:
                                seen[kk] = 1; q.append((na, nb))
    chunks = set((x >> 4, z >> 4) for x, z in cells)
    by_chunk = defaultdict(list)
    for x, z in cells:
        by_chunk[(x >> 4, z >> 4)].append((x, z))
    print("区域格 %d chunk %d" % (len(cells), len(chunks)))

    # deny 条目
    DENY_ENTRY = None
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith(".ldb"): continue
        for k, v in read_sst(os.path.join(dbdir, fn)):
            uk = k[:-8]
            if len(uk)==10 and uk[8]==0x2f and struct.unpack("<b",uk[9:10])[0]==-4:
                ver, sy, layers = split_sub(v)
                for L in layers:
                    for nm, raw in L["ents"]:
                        if nm == "minecraft:deny":
                            DENY_ENTRY = raw; break
                    if DENY_ENTRY: break
            if DENY_ENTRY: break
        if DENY_ENTRY: break
    print("deny 条目", len(DENY_ENTRY) if DENY_ENTRY else None)

    n_files = 0; n_cells = 0
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith(".ldb"): continue
        path = os.path.join(dbdir, fn)
        ents = read_sst(path)
        changed = 0
        new_ents = []
        for k, v in ents:
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk)==10 and uk[8]==0x2f and struct.unpack("<b",uk[9:10])[0]==-4:
                cx = struct.unpack("<i", uk[0:4])[0]; cz = struct.unpack("<i", uk[4:8])[0]
                if (cx, cz) in chunks:
                    ver, sy, layers = split_sub(v)
                    L = layers[0]
                    if L["bits"] != 0:
                        names = [e[0] for e in L["ents"]]
                        if "minecraft:deny" in names:
                            di = names.index("minecraft:deny")
                        else:
                            if L["count"] + 1 > (1 << L["bits"]):
                                L["bits"] += 1
                            L["ents"].append(("minecraft:deny", DENY_ENTRY))
                            L["count"] += 1
                            di = L["count"] - 1
                        n = 0
                        for x, z in by_chunk[(cx, cz)]:
                            i = ((x & 15) << 8) | ((z & 15) << 4)
                            if L["idx"][i] != di:
                                L["idx"][i] = di; n += 1
                        if n:
                            v = rebuild_sub(ver, sy, layers)
                            changed += n
            new_ents.append((k, v))
        if changed:
            data = build_sst(new_ents)
            open(path, "wb").write(data)
            n_files += 1; n_cells += changed
            print("  %s: 改 %d 格 -> %d 字节" % (fn, changed, len(data)))
    print("重写 %d 个 .ldb, 共改 %d 格" % (n_files, n_cells))

if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "test":
        test(sys.argv[2])
    elif mode == "rewrite":
        rewrite(sys.argv[2] if len(sys.argv) > 2 else "world_test/db_plain3")
