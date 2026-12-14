# -*- coding: utf-8 -*-
"""结构备份库：把指定范围内的方块 + 方块实体原样存成一个文件

目录: structures/<世界id>/<结构id>.json
内容:
  meta   世界、来源坐标、类别、保存时间
  dims   [宽, 高, 深]（x, y, z）
  pal    调色板（方块名或 "name|states原始字节hex"）
  data   zlib 压缩后的方块索引（宽*高*深 个字节，base64）
  bes    方块实体（原始 NBT 字节，base64），坐标已在 NBT 内部
"""
import os, sys, json, zlib, base64, time, struct, hashlib

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import mapdata as MD

AIR = MD.AIR
LIB = os.path.join(os.path.dirname(BASE), 'structures')


def lib_dir(world_id):
    d = os.path.join(LIB, world_id)
    os.makedirs(d, exist_ok=True)
    return d


def _raw_key(name, sub):
    """sub 是该 palette 项的原始字节（含名字+状态），用它区分同名不同状态"""
    return name + '|' + sub.hex()


def save(dbdir, world_id, bb, y0, y1, kind='', label=''):
    """bb=[x0,z0,x1,z1]；返回 (结构id, 统计)"""
    x0, z0, x1, z1 = bb
    w, d, h = x1 - x0 + 1, z1 - z0 + 1, y1 - y0 + 1
    if w <= 0 or d <= 0 or h <= 0:
        raise ValueError('范围无效')

    idx = MD.subs(dbdir)
    pal = ['.']
    pidx = {'.': 0}
    data = bytearray()

    for y in range(y0, y1 + 1):
        for z in range(z0, z1 + 1):
            for x in range(x0, x1 + 1):
                key = (x, y, z)
                nm = MD.block_at(idx, key)
                if nm is None or nm in AIR:
                    data.append(0)
                    continue
                name, sub = nm
                k = _raw_key(name, sub)
                i = pidx.get(k)
                if i is None:
                    i = len(pal)
                    pidx[k] = i
                    pal.append({'n': name, 's': sub.hex()})
                data.append(i)

    # 方块实体：同 chunk 一条 0x31，值是多个 NBT 拼接
    bes = []
    for cx in range(x0 >> 4, (x1 >> 4) + 1):
        for cz in range(z0 >> 4, (z1 >> 4) + 1):
            for raw, (bx, by, bz) in MD.block_entities(dbdir, cx, cz):
                if x0 <= bx <= x1 and y0 <= by <= y1 and z0 <= bz <= z1:
                    bes.append(base64.b64encode(raw).decode())

    comp = base64.b64encode(zlib.compress(bytes(data), 6)).decode()
    sid = hashlib.md5(('%s|%d|%d|%d|%d|%d|%d|%r' % (world_id, x0, z0, x1, z1, y0, y1, time.time())).encode()).hexdigest()[:10]
    obj = {
        'id': sid,
        'meta': {'world': world_id, 'kind': kind, 'label': label,
                 'x0': x0, 'z0': z0, 'x1': x1, 'z1': z1, 'y0': y0, 'y1': y1,
                 'saved': time.strftime('%Y-%m-%d %H:%M:%S')},
        'dims': [w, h, d],
        'pal': pal,
        'data': comp,
        'bes': bes,
    }
    fp = os.path.join(lib_dir(world_id), sid + '.json')
    json.dump(obj, open(fp, 'w', encoding='utf-8'), ensure_ascii=False)
    used = sum(1 for b in data if b)
    return sid, {'cells': len(data), 'used': used, 'palette': len(pal) - 1,
                 'bes': len(bes), 'file': fp, 'bytes': os.path.getsize(fp)}


def listing(world_id):
    d = lib_dir(world_id)
    out = []
    for f in sorted(os.listdir(d)):
        if not f.endswith('.json'):
            continue
        try:
            o = json.load(open(os.path.join(d, f), encoding='utf-8'))
            m = o['meta']
            out.append({'id': o['id'], 'kind': m['kind'], 'label': m['label'],
                        'box': [m['x0'], m['z0'], m['x1'], m['z1'], m['y0'], m['y1']],
                        'dims': o['dims'], 'bes': len(o['bes']), 'saved': m['saved']})
        except Exception:
            continue
    return out


if __name__ == '__main__':
    print('库目录', LIB)
