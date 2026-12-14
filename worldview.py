# -*- coding: utf-8 -*-
"""WorldView：整个项目唯一的"读库入口"。

回答一个问题："这个键现在的值是什么？"——和游戏里的 LevelDB 给出同一个答案。

规则（与 LevelDB 一致）：
  1. 只读 MANIFEST 里登记为"存活"的 .ldb；目录里残留的过期 .ldb 不算
  2. 只回放 MANIFEST 认可的 .log（编号 >= log_number，或 == prev_log_number）
  3. 同一个 user key 有多个版本时，seq 最大的那个生效
  4. 最新版本是删除标记（tombstone）时，这个键视为不存在
  5. 网易加密文件（4 字节魔数 + XOR）和明文文件都能直接读

MANIFEST 读不出来时退回"目录里所有 .ldb / .log"，并在 warnings 里记一笔。

用法：
    from worldview import WorldView, subchunk_key
    view = WorldView(db_dir, key_filter=lambda uk: is_subchunk_key(uk))
    v = view.get(subchunk_key(cx, cz, sy))
"""
import os, struct, zlib

KEY = b'88329851'
MAGICS = (b'\x80\x1d\x30\x01', b'\x90\x1d\x30\x01')
BS = 32768                      # LevelDB log 块大小
SST_MAGIC = bytes.fromhex('57fb808b247547db')

TYPE_DELETE, TYPE_VALUE = 0, 1

# 区块键的 tag（Bedrock chunk key 第 9 / 13 字节）
TAG_SUBCHUNK = 0x2f
TAG_BLOCK_ENTITY = 0x31
CHUNK_TAGS = set(range(0x2b, 0x42)) | {0x76}


# ---------------------------------------------------------------- 基础工具
def decrypt_bytes(d):
    """网易加密 → 明文；本来就是明文则原样返回。返回 (明文, 是否加密)"""
    if len(d) >= 4 and d[:4] in MAGICS:
        body = bytearray(d[4:])
        for i in range(len(body)):
            body[i] ^= KEY[i & 7]
        return bytes(body), True
    return d, False


def read_plain(path):
    with open(path, 'rb') as f:
        return decrypt_bytes(f.read())[0]


def varint(b, p):
    r = s = 0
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


try:                                    # 有 C 实现就用（pip install crc32c），否则纯 Python
    from crc32c import crc32c as _crc32c_fast
except Exception:
    _crc32c_fast = None

_CRC_TABLE = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0x82F63B78 if _c & 1 else _c >> 1
    _CRC_TABLE.append(_c)


def crc32c(data):
    if _crc32c_fast:
        return _crc32c_fast(data)
    c = 0xFFFFFFFF
    t = _CRC_TABLE
    for b in data:
        c = t[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


def mask_crc(c):
    return (((c >> 15) | ((c << 17) & 0xFFFFFFFF)) + 0xa282ead8) & 0xFFFFFFFF


# ---------------------------------------------------------------- 键
def subchunk_key(cx, cz, sy, dim=0):
    head = struct.pack('<ii', cx, cz) + (struct.pack('<i', dim) if dim else b'')
    return head + bytes([TAG_SUBCHUNK, sy & 0xff])


def block_entity_key(cx, cz, dim=0):
    head = struct.pack('<ii', cx, cz) + (struct.pack('<i', dim) if dim else b'')
    return head + bytes([TAG_BLOCK_ENTITY])


def parse_chunk_key(uk):
    """区块键 → (cx, cz, dim, tag, sy 或 None)；不是区块键返回 None。
    长度 9/10 = 主世界，13/14 = 带维度。只认已知 tag，防止把字符串键误当区块键。"""
    n = len(uk)
    if n in (9, 10):
        dim, t = 0, 8
    elif n in (13, 14):
        dim, t = struct.unpack('<i', uk[8:12])[0], 12
    else:
        return None
    tag = uk[t]
    if tag not in CHUNK_TAGS:
        return None
    if (n - t) == 2 and tag != TAG_SUBCHUNK:
        return None
    cx, cz = struct.unpack('<ii', uk[:8])
    sy = struct.unpack('<b', uk[t + 1:t + 2])[0] if tag == TAG_SUBCHUNK and n - t == 2 else None
    if tag == TAG_SUBCHUNK and sy is None:
        return None
    return cx, cz, dim, tag, sy


def is_subchunk_key(uk, dim=0):
    p = parse_chunk_key(uk)
    return p is not None and p[3] == TAG_SUBCHUNK and p[2] == dim


# ---------------------------------------------------------------- log 格式（WAL 和 MANIFEST 共用）
def iter_log_records(data, stats=None):
    """按 LevelDB log 格式切记录，校验 CRC。坏记录跳过（LevelDB 默认也是丢弃坏记录）。"""
    pending = None
    for bs in range(0, len(data), BS):
        blk = data[bs:bs + BS]
        p = 0
        while p + 7 <= len(blk):
            crc, ln, typ = struct.unpack('<IHB', blk[p:p + 7])
            if typ == 0 and ln == 0:
                break                       # 块尾补零
            body = blk[p + 7:p + 7 + ln]
            if len(body) != ln or mask_crc(crc32c(bytes([typ]) + body)) != crc:
                if stats is not None:
                    stats['bad'] = stats.get('bad', 0) + 1
                pending = None
                break                       # 本块剩余部分不可信
            if typ == 1:
                pending = None
                yield body
            elif typ == 2:
                pending = body
            elif typ == 3:
                if pending is not None:
                    pending += body
            elif typ == 4:
                if pending is not None:
                    yield pending + body
                pending = None
            p += 7 + ln


def iter_batch(rec):
    """WriteBatch → [(seq, type, user_key, value)]"""
    if len(rec) < 12:
        return []
    seq, cnt = struct.unpack('<QI', rec[:12])
    p, out = 12, []
    for i in range(cnt):
        t = rec[p]; p += 1
        kl, p = varint(rec, p)
        k = rec[p:p + kl]; p += kl
        v = None
        if t == TYPE_VALUE:
            vl, p = varint(rec, p)
            v = rec[p:p + vl]; p += vl
        elif t != TYPE_DELETE:
            raise ValueError('未知 batch 记录类型 %d' % t)
        out.append((seq + i, t, k, v))
    return out


# ---------------------------------------------------------------- SST
def _block(data, off, size):
    raw = data[off:off + size]
    t = data[off + size]
    if t == 0:
        return raw
    if t == 1:
        import snappy_lite
        return snappy_lite.decompress(raw)
    if t == 2:
        return zlib.decompress(raw)
    if t == 4:
        return zlib.decompress(raw, -15)
    raise ValueError('未知压缩类型 %d' % t)


def _iter_block(data):
    n = len(data)
    if n < 4:
        return
    nrs = struct.unpack('<I', data[-4:])[0]
    end = n - 4 - 4 * nrs
    if end < 0:
        raise ValueError('块尾 restart 数组非法')
    p, prev = 0, b''
    while p < end:
        shared, p = varint(data, p)
        non, p = varint(data, p)
        vl, p = varint(data, p)
        key = prev[:shared] + data[p:p + non]; p += non
        val = data[p:p + vl]; p += vl
        prev = key
        yield key, val


def iter_sst(data):
    """明文 SST 字节 → [(internal_key, value)]"""
    if len(data) < 48 or data[-8:] != SST_MAGIC:
        raise ValueError('SST footer magic 不对')
    ft = data[-48:]
    p = 0
    _, p = varint(ft, p); _, p = varint(ft, p)
    io_, p = varint(ft, p); isz, p = varint(ft, p)
    for _, handle in _iter_block(_block(data, io_, isz)):
        off, q = varint(handle, 0)
        sz, q = varint(handle, q)
        for k, v in _iter_block(_block(data, off, sz)):
            yield k, v


# ---------------------------------------------------------------- MANIFEST
def parse_manifest(data):
    """返回 dict(log_number, prev_log_number, last_sequence, next_file, files={number: level})"""
    st = {'log_number': 0, 'prev_log_number': 0, 'last_sequence': 0,
          'next_file': 0, 'files': {}}

    def slice_(b, p):
        n, p = varint(b, p)
        return b[p:p + n], p + n

    for rec in iter_log_records(data):
        p = 0
        while p < len(rec):
            tag, p = varint(rec, p)
            if tag == 1:                    # comparator
                _, p = slice_(rec, p)
            elif tag == 2:
                st['log_number'], p = varint(rec, p)
            elif tag == 3:
                st['next_file'], p = varint(rec, p)
            elif tag == 4:
                st['last_sequence'], p = varint(rec, p)
            elif tag == 5:                  # compact pointer
                _, p = varint(rec, p); _, p = slice_(rec, p)
            elif tag == 6:                  # deleted file
                _, p = varint(rec, p)
                num, p = varint(rec, p)
                st['files'].pop(num, None)
            elif tag == 7:                  # new file
                lv, p = varint(rec, p)
                num, p = varint(rec, p)
                _, p = varint(rec, p)       # file size
                _, p = slice_(rec, p); _, p = slice_(rec, p)
                st['files'][num] = lv
            elif tag == 9:
                st['prev_log_number'], p = varint(rec, p)
            else:
                raise ValueError('MANIFEST 里有未知 tag %d' % tag)
    return st


def _num(fn):
    try:
        return int(fn.split('.')[0])
    except ValueError:
        return None


# ---------------------------------------------------------------- WorldView
class WorldView(object):
    def __init__(self, dbdir, key_filter=None):
        self.dbdir = dbdir
        self.warnings = []
        self.bad_log_records = 0
        self.max_seq = 0            # 全库最大 seq（不受 key_filter 影响）
        self._best = {}             # user_key -> (seq, type, value)
        self._filter = key_filter
        self.manifest = None
        self.ldb_files, self.log_files = self._live_files()
        for fn in self.ldb_files:
            data = read_plain(os.path.join(dbdir, fn))
            for ik, v in iter_sst(data):
                tagword = int.from_bytes(ik[-8:], 'little')
                self._offer(ik[:-8], tagword >> 8, tagword & 0xff, v)
        for fn in self.log_files:
            data = read_plain(os.path.join(dbdir, fn))
            st = {}
            for rec in iter_log_records(data, st):
                for seq, t, uk, v in iter_batch(rec):
                    self._offer(uk, seq, t, v)
            self.bad_log_records += st.get('bad', 0)
        if self.manifest:
            self.max_seq = max(self.max_seq, self.manifest['last_sequence'])
        if self.bad_log_records:
            self.warnings.append('WAL 里有 %d 条 CRC 不符的记录被丢弃' % self.bad_log_records)

    # -- 选文件
    def _live_files(self):
        names = os.listdir(self.dbdir)
        ldb_all = sorted(f for f in names if f.endswith('.ldb') or f.endswith('.sst'))
        log_all = sorted(f for f in names if f.endswith('.log') and _num(f) is not None)
        try:
            cur = read_plain(os.path.join(self.dbdir, 'CURRENT')).decode('ascii').strip()
            self.manifest = parse_manifest(read_plain(os.path.join(self.dbdir, cur)))
        except Exception as e:
            self.manifest = None
            self.warnings.append('MANIFEST 读取失败（%s），退回读取目录里全部文件' % e)
            return ldb_all, log_all
        live = self.manifest['files']
        ldb = [f for f in ldb_all if _num(f) in live]
        stale = [f for f in ldb_all if _num(f) not in live]
        missing = set(live) - set(_num(f) for f in ldb_all)
        if stale:
            self.warnings.append('忽略 %d 个未登记的过期 .ldb：%s' % (len(stale), ', '.join(stale[:5])))
        if missing:
            self.warnings.append('MANIFEST 登记了但目录里缺少 %d 个文件：%s'
                                 % (len(missing), sorted(missing)[:5]))
        ln, pln = self.manifest['log_number'], self.manifest['prev_log_number']
        logs = [f for f in log_all if _num(f) >= ln or (pln and _num(f) == pln)]
        return ldb, logs

    def _offer(self, uk, seq, typ, v):
        if seq > self.max_seq:
            self.max_seq = seq
        if self._filter is not None and not self._filter(uk):
            return
        o = self._best.get(uk)
        if o is None or seq > o[0]:
            self._best[uk] = (seq, typ, v)

    # -- 查询
    def get(self, uk):
        o = self._best.get(uk)
        if o is None or o[1] == TYPE_DELETE:
            return None
        return o[2]

    def seq_of(self, uk):
        o = self._best.get(uk)
        return o[0] if o else None

    def items(self):
        """所有存活键（已去掉删除标记），值是最新版本"""
        for uk, (seq, t, v) in self._best.items():
            if t == TYPE_VALUE:
                yield uk, v

    def keys(self):
        return [uk for uk, _ in self.items()]

    @property
    def current_log(self):
        """游戏下次打开时会回放、并继续往里写的那个 .log（编号最大的存活 log）"""
        if not self.log_files:
            return None
        return os.path.join(self.dbdir, max(self.log_files, key=_num))

    # -- 便捷方法
    def subchunks(self, dim=0, sy_set=None):
        """{(cx, cz): {sy: value}}"""
        out = {}
        for uk, v in self.items():
            p = parse_chunk_key(uk)
            if p is None or p[3] != TAG_SUBCHUNK or p[2] != dim:
                continue
            if sy_set is not None and p[4] not in sy_set:
                continue
            out.setdefault((p[0], p[1]), {})[p[4]] = v
        return out


def signature(dbdir):
    """库内容签名：.ldb / .log / MANIFEST / CURRENT 任一变化都会变（用于缓存失效）"""
    sig = []
    for f in sorted(os.listdir(dbdir)):
        if f.endswith(('.ldb', '.sst', '.log')) or f.startswith('MANIFEST') or f == 'CURRENT':
            st = os.stat(os.path.join(dbdir, f))
            sig.append('%s:%d:%d' % (f, st.st_size, st.st_mtime_ns))
    return '|'.join(sig)


if __name__ == '__main__':
    import sys
    v = WorldView(sys.argv[1])
    print('存活 .ldb %d 个，回放 .log %s' % (len(v.ldb_files), v.log_files))
    print('最大 seq %d，当前 log %s' % (v.max_seq, v.current_log))
    n = sum(1 for _ in v.items())
    print('存活键 %d 个' % n)
    for w in v.warnings:
        print('警告：' + w)
