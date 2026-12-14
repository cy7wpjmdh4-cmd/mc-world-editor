# -*- coding: utf-8 -*-
"""主世界区域 -> 其他维度 搬运（结构方块与方块实体一并搬）

偏移取 16 的整数倍，所以子区块可以整块搬（只换 key）。

和旧版的区别（见 FIXES.md 问题 2、问题 8）：
  * 依赖的 man_fix.py 不在仓库里，旧版根本跑不起来；现在不再需要它
  * 读源数据经 WorldView：每个键只取最新版本、含 WAL（旧版把同一键的所有历史版本都搬过去，
    新 seq 按文件号顺序分配，最终生效的可能是旧版本；WAL 里的新建造则完全漏掉）
  * 写入改为一个 WAL batch（旧版新建 .ldb 并追加 MANIFEST，违背 README 的安全原则）
  * 范围、偏移、目标维度改为命令行参数（旧版写死在文件顶部）
  * 单一方块子区块也按范围裁剪；位宽不会出现非法的 7

用法: python move_dm5.py <现库目录> --box X0,Y0,Z0,X1,Y1,Z1 --offset DX,DY,DZ [--dim 5] [--apply]
"""
import sys, os, struct

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import chunk_parse as cp
import sst_write as SW
sys.path.insert(0, os.path.dirname(BASE))
import worldview as WV
import wal_write as WW



def shift_xyz(raw, dx, dy, dz):
    """NBT 顶层 x/y/z（TAG_Int）加偏移，其余字节原样"""
    b = bytearray(raw)
    if not b or b[0] != 0x0a:
        return bytes(b)
    nlen = b[1] | (b[2] << 8)
    p0 = 3 + nlen

    def walk(p, depth):
        while p < len(b):
            tag = b[p]
            if tag == 0:
                return p + 1
            nl = b[p + 1] | (b[p + 2] << 8)
            name = bytes(b[p + 3:p + 3 + nl]).decode('utf-8', 'replace')
            vp = p + 3 + nl
            if tag == 3 and depth == 1 and name in ('x', 'y', 'z'):
                val = struct.unpack('<i', b[vp:vp + 4])[0]
                d = {'x': dx, 'y': dy, 'z': dz}[name]
                b[vp:vp + 4] = struct.pack('<i', val + d)
                p = vp + 4
            elif tag == 1:
                p = vp + 1
            elif tag == 2:
                p = vp + 2
            elif tag in (3, 5):
                p = vp + 4
            elif tag in (4, 6):
                p = vp + 8
            elif tag == 8:
                ln = b[vp] | (b[vp + 1] << 8)
                p = vp + 2 + ln
            elif tag == 7:
                p = vp + 4 + struct.unpack('<i', b[vp:vp + 4])[0]
            elif tag == 11:
                p = vp + 4 + struct.unpack('<i', b[vp:vp + 4])[0] * 4
            elif tag == 12:
                p = vp + 4 + struct.unpack('<i', b[vp:vp + 4])[0] * 8
            elif tag == 9:
                et = b[vp]
                ln = struct.unpack('<i', b[vp + 1:vp + 5])[0]
                q = vp + 5
                for _ in range(ln):
                    if et == 10:
                        q = walk(q, depth + 1)
                    elif et == 1:
                        q += 1
                    elif et == 2:
                        q += 2
                    elif et in (3, 5):
                        q += 4
                    elif et in (4, 6):
                        q += 8
                    elif et == 8:
                        q += 2 + (b[q] | (b[q + 1] << 8))
                    elif et == 7:
                        q += 4 + struct.unpack('<i', b[q:q + 4])[0]
                    elif et == 11:
                        q += 4 + struct.unpack('<i', b[q:q + 4])[0] * 4
                    elif et == 12:
                        q += 4 + struct.unpack('<i', b[q:q + 4])[0] * 8
                    else:
                        return len(b)
                p = q
            elif tag == 10:
                p = walk(vp, depth + 1)
            else:
                return len(b)
        return p

    walk(p0, 1)
    return bytes(b)




def _pal_entry(name):
    """构造一个最小的调色板条目（只有 name，无 states）"""
    nb = name.encode('utf-8')
    return (b'\x0a\x00\x00' + b'\x08' + struct.pack('<H', 4) + b'name' +
            struct.pack('<H', len(nb)) + nb + b'\x00')


def mask_sub(v, cx, cz, box):
    """把子区块里落在 box=(X0,Y0,Z0,X1,Y1,Z1) 之外的格子改成空气"""
    X0, Y0, Z0, X1, Y1, Z1 = box
    ver, sy, layers = SW.split_sub(v)
    L = layers[0]
    if L['bits'] == 0:
        # 旧版：单一方块子区块直接整块返回，范围外的部分也被搬走
        ln = L['pal_raw'][1] | (L['pal_raw'][2] << 8)
        nm = L['pal_raw'][3:3 + ln].decode('utf-8', 'replace')
        ents = [(nm, L['pal_raw'])]
        idx = [0] * 4096
    else:
        ents = list(L['ents'])
        idx = list(L['idx'])
    names = [e[0] for e in ents]
    if 'minecraft:air' not in names:
        ents.append(('minecraft:air', _pal_entry('minecraft:air')))
        names.append('minecraft:air')
    air = names.index('minecraft:air')
    changed = False
    for yo in range(16):
        wy = sy * 16 + yo
        for z in range(16):
            wz = cz * 16 + z
            for x in range(16):
                wx = cx * 16 + x
                if X0 <= wx <= X1 and Y0 <= wy <= Y1 and Z0 <= wz <= Z1:
                    continue
                i = (x << 8) | (z << 4) | yo
                if idx[i] != air:
                    idx[i] = air
                    changed = True
    if not changed:
        return v
    if all(i == air for i in idx):
        return None                       # 整块都在范围外
    bits = max(L['bits'], 1)
    while (1 << bits) < len(ents):
        bits += 1
    if bits == 7:
        bits = 8                          # 基岩版合法位宽：1,2,3,4,5,6,8,16
    L2 = {'bits': bits, 'pers': L['pers'], 'idx': idx, 'ents': ents, 'count': len(ents)}
    return SW.rebuild_sub(ver, sy, [L2] + layers[1:])


def parse_list(v):
    """一个 0x31 值里可能有多个 NBT，逐个切出来"""
    out = []
    pos = 0
    while pos + 3 <= len(v):
        if v[pos] != 0x0a:
            break
        nl = v[pos + 1] | (v[pos + 2] << 8)
        p = pos + 3 + nl
        try:
            d, end = cp.nbt_compound(v, p)
        except Exception:
            break
        if end <= pos:
            break
        out.append((v[pos:end], d))
        pos = end
    return out


def plan(db, box, off, dim_target):
    """返回要写入的 [(key, value)]"""
    X0, Y0, Z0, X1, Y1, Z1 = box
    DX, DY, DZ = off

    def in_xz(cx, cz):
        return not (cx * 16 + 15 < X0 or cx * 16 > X1 or cz * 16 + 15 < Z0 or cz * 16 > Z1)

    def keep(uk):
        p = WV.parse_chunk_key(uk)
        return p is not None and p[2] == 0 and in_xz(p[0], p[1])

    view = WV.WorldView(db, key_filter=keep)       # 每个键只有最新版本，含 WAL
    for w in view.warnings:
        print('注意：' + w)

    def tkey(cx, cz, tail):
        ncx, ncz = (cx * 16 + DX) >> 4, (cz * 16 + DZ) >> 4
        return struct.pack('<iii', ncx, ncz, dim_target) + tail

    ops, nsub, noth = [], 0, 0
    be_by_chunk = {}
    for uk, v in view.items():
        cx, cz, _, tag, sy = WV.parse_chunk_key(uk)
        if tag == WV.TAG_SUBCHUNK:
            if not (Y0 >> 4) <= sy <= (Y1 >> 4):
                continue
            nv = mask_sub(v, cx, cz, box)
            if nv is not None:
                ops.append((tkey(cx, cz, bytes([tag, sy & 0xff])), nv)); nsub += 1
        elif tag == WV.TAG_BLOCK_ENTITY:
            for raw, d in parse_list(v):
                x, y, z = d.get('x'), d.get('y'), d.get('z')
                if not all(isinstance(t, int) for t in (x, y, z)):
                    continue
                if not (X0 <= x <= X1 and Y0 <= y <= Y1 and Z0 <= z <= Z1):
                    continue
                nx, nz = x + DX, z + DZ
                be_by_chunk.setdefault((nx >> 4, nz >> 4), []).append(shift_xyz(raw, DX, DY, DZ))
        else:
            ops.append((tkey(cx, cz, bytes([tag])), v)); noth += 1   # 高度图/版本等整块搬
    for (ncx, ncz), raws in be_by_chunk.items():
        ops.append((struct.pack('<iii', ncx, ncz, dim_target) + bytes([WV.TAG_BLOCK_ENTITY]),
                    b''.join(raws)))
    print('子区块 %d | 其他区块键 %d | 方块实体 chunk %d' % (nsub, noth, len(be_by_chunk)), flush=True)
    return ops


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if not args or '--box' not in args or '--offset' not in args:
        raise SystemExit(__doc__)
    db = args[0]
    box = tuple(int(t) for t in args[args.index('--box') + 1].split(','))
    off = tuple(int(t) for t in args[args.index('--offset') + 1].split(','))
    dim_target = int(args[args.index('--dim') + 1]) if '--dim' in args else 5
    if len(box) != 6 or len(off) != 3:
        raise SystemExit('--box 要 6 个数，--offset 要 3 个数')
    if any(o % 16 for o in off):
        raise SystemExit('偏移必须是 16 的倍数')
    if off[1] != 0:
        raise SystemExit('暂不支持垂直偏移：子区块值内部记录了自己的 sy，换层需要重写数据')
    ops = plan(db, box, off, dim_target)
    if '--apply' not in args:
        print('未加 --apply，只演练：将写入 %d 个键' % len(ops))
        return 0
    WW.append_batch(db, ops)
    return 0


if __name__ == '__main__':
    sys.exit(main())
