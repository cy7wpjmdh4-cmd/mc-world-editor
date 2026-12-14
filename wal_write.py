# -*- coding: utf-8 -*-
"""往 LevelDB 当前 WAL 追加"一个"WriteBatch（全部改动原子生效），写完立刻读回校验。

和旧版 fb_inject.append_wal 的区别：
  * 所有改动打进同一个 batch：游戏回放时要么全生效，要么全不生效（旧版一键一条，中途失败会留下半截改动）
  * 目标 log、起始 seq 都由 WorldView 按 MANIFEST 决定（旧版各脚本选 log 的规则不一致）
  * 加密 log 的块偏移按"去掉 4 字节魔数后的正文"计算（旧版按整个文件算，差 4 字节）
  * 写完 fsync，再用 WorldView 重新读库，逐键核对"现在生效的值 == 刚写的值"

用法：
    from wal_write import append_batch
    first_seq = append_batch(db_dir, [(key, value), (key2, None)])   # value=None 表示删除
"""
import os, struct
import worldview as WV

BS = WV.BS
HEADER = 7
FULL, FIRST, MIDDLE, LAST = 1, 2, 3, 4


class WalWriteError(RuntimeError):
    pass


def encode_batch(seq, ops):
    out = bytearray(struct.pack('<QI', seq, len(ops)))
    for k, v in ops:
        if v is None:
            out += b'\x00' + WV.varint_bytes(len(k)) + k
        else:
            out += b'\x01' + WV.varint_bytes(len(k)) + k + WV.varint_bytes(len(v)) + v
    return bytes(out)


def frame_record(payload, block_offset):
    """把一条记录按 32KB 块切片（与 LevelDB log::Writer::AddRecord 相同），返回 (字节, 新块偏移)"""
    out = bytearray()
    left = payload
    begin = True
    while True:
        leftover = BS - block_offset
        if leftover < HEADER:
            out += b'\x00' * leftover       # 块尾放不下头部 → 补零，换下一块
            block_offset = 0
        avail = BS - block_offset - HEADER
        frag, left = left[:avail], left[avail:]
        end = not left
        t = FULL if begin and end else FIRST if begin else LAST if end else MIDDLE
        crc = WV.mask_crc(WV.crc32c(bytes([t]) + frag))
        out += struct.pack('<IHB', crc, len(frag), t) + frag
        block_offset += HEADER + len(frag)
        begin = False
        if end:
            return bytes(out), block_offset


def _xor(b, phase):
    k = WV.KEY
    return bytes(c ^ k[(i + phase) & 7] for i, c in enumerate(b))


def append_batch(dbdir, ops, view=None, log=print):
    """ops: [(user_key, value 或 None)]。返回本 batch 的起始 seq。"""
    if not ops:
        raise WalWriteError('没有要写的键')
    keys = [k for k, _ in ops]
    if len(set(keys)) != len(keys):
        raise WalWriteError('同一个 batch 里有重复键，说明上游没去重')
    if view is None:
        wanted = set(keys)
        view = WV.WorldView(dbdir, key_filter=lambda uk: uk in wanted)
    logpath = view.current_log
    if not logpath:
        raise WalWriteError('库里没有存活的 .log，不能走 WAL 追加')

    seq = view.max_seq + 1
    payload = encode_batch(seq, ops)

    with open(logpath, 'rb') as f:
        head = f.read(4)
    size = os.path.getsize(logpath)
    enc = head in WV.MAGICS
    body_len = size - 4 if enc else size          # 块偏移相对"正文"，不含魔数
    blob, _ = frame_record(payload, body_len % BS)
    if enc:
        blob = _xor(blob, body_len)
    with open(logpath, 'ab') as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    log('WAL %s：追加 1 个 batch，%d 个键，seq %d..%d，%d 字节'
        % (os.path.basename(logpath), len(ops), seq, seq + len(ops) - 1, len(blob)))

    verify(dbdir, ops, seq)
    return seq


def verify(dbdir, ops, first_seq):
    """重新读库：每个键现在生效的版本必须正好是刚写的那条"""
    want = {k: (first_seq + i, v) for i, (k, v) in enumerate(ops)}
    view = WV.WorldView(dbdir, key_filter=lambda uk: uk in want)
    bad = []
    for k, (seq, v) in want.items():
        if view.seq_of(k) != seq or view.get(k) != v:
            bad.append(k)
    if bad or view.bad_log_records:
        raise WalWriteError('读回校验失败：%d 个键不一致，坏记录 %d 条'
                            % (len(bad), view.bad_log_records))
    return True
