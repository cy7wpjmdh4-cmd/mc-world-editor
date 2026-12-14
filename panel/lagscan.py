# -*- coding: utf-8 -*-
"""卡顿寻找：全图遍历容器，找"装满"的和"内含额外数据(+data)"的

方块实体：箱子(不含末影箱)/木桶/铜箱/发射器/投掷器/潜影盒/陶罐
实体：箱船 / 箱子矿车
结果按库签名缓存。
"""
import sys, os
from collections import Counter

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.dirname(BASE))
import mapdata as MD

CONT = {
    'Chest': ('箱子', 27), 'Barrel': ('木桶', 27), 'ShulkerBox': ('潜影盒', 27),
    'Dispenser': ('发射器', 9), 'Dropper': ('投掷器', 9),
    'DecoratedPot': ('陶罐', 1), 'CopperChest': ('铜箱', 27),
}
ENT_CONT = {'chest_boat': ('箱船', 27), 'chest_minecart': ('箱子矿车', 27)}
# 这些是普通物品自带的常规字段，不算"额外数据"
BENIGN_TOP = {'Name', 'Count', 'Slot', 'Damage', 'id', 'WasPickedUp',
              'Block', 'CanPlaceOn', 'CanDestroy', 'BlockEntityTag'}
BENIGN_TAG = {'Damage', 'RepairCost'}
_CACHE = {}


def items_of(d):
    it = d.get('Items')
    if it is None:
        it = d.get('ChestItems')      # 箱子矿车/箱船内部物品字段
    if isinstance(it, list):
        return [x for x in it if isinstance(x, dict)]
    if isinstance(it, dict):
        return [it]
    return []


def extra_fields(item):
    """真正的额外数据：附魔/改名/容器嵌套/旗帜图案/损坏等"""
    out = []
    for k in item.keys():
        if k in BENIGN_TOP:
            continue
        out.append(k)
    tg = item.get('tag')
    if isinstance(tg, dict):
        for k, v in tg.items():
            if k in BENIGN_TAG:
                if k == 'Damage' and isinstance(v, int) and v > 0:
                    out.append('tag.Damage')
                continue
            if isinstance(v, (list, dict)) and len(v) == 0:
                continue
            out.append('tag.' + k)
    if isinstance(item.get('Damage'), int) and item.get('Damage', 0) > 0:
        out.append('Damage>0')
    return out


def is_nested(item):
    """物品本身是"装东西的容器"（潜影盒/箱子物品带内容）"""
    tg = item.get('tag')
    if not isinstance(tg, dict):
        return False
    for k in ('Items', 'BlockEntityTag'):
        v = tg.get(k)
        if isinstance(v, list) and v:
            return True
        if isinstance(v, dict):
            inner = v.get('Items')
            if isinstance(inner, list) and inner:
                return True
    return False


def _row(pos, kind, cap, d, dim=0):
    items = items_of(d)
    used = sum(1 for i in items if (i.get('Count') or 0) > 0)
    total = sum(int(i.get('Count') or 0) for i in items)
    data_items = [i for i in items if extra_fields(i)]
    nested = sum(1 for i in data_items if is_nested(i))
    return {
        'pos': list(pos), 'dim': dim, 'type': kind, 'cap': cap, 'used': used, 'total': total,
        'full': used >= cap, 'data': len(data_items), 'nested': nested,
        'samples': [str(i.get('Name', '')).replace('minecraft:', '') for i in data_items[:4]],
    }


DISK = os.path.join(os.environ.get('LOCALAPPDATA', os.path.expanduser('~')), 'Temp', 'mcpanel')
CONTAINER_WORDS = [b'Chest', b'Barrel', b'ShulkerBox', b'Dispenser', b'Dropper',
                   b'DecoratedPot', b'CopperChest', b'chest_boat', b'chest_minecart']


def _disk_path(dbdir):
    import hashlib
    h = hashlib.md5((dbdir + '|' + MD._sig(dbdir)).encode('utf-8', 'ignore')).hexdigest()[:12]
    return os.path.join(DISK, 'lag_%s.json' % h)


def scan(dbdir, use_cache=True):
    key = (dbdir, MD._sig(dbdir))
    if use_cache and key in _CACHE:
        return _CACHE[key]
    if use_cache:
        try:
            import json as _j
            fp = _disk_path(dbdir)
            if os.path.exists(fp):
                d = _j.load(open(fp, encoding='utf-8'))
                _CACHE.clear(); _CACHE[key] = d
                return d
        except Exception:
            pass

    rows = []
    for (dim, cx, cz), lst in MD.be_index(dbdir, only=CONTAINER_WORDS).items():
        for raw, pos, d in lst:
            tid = str(d.get('id') or '').replace('minecraft:', '')
            if tid not in CONT:
                continue
            kind, cap = CONT[tid]
            rows.append(_row(pos, kind, cap, d, dim))

    for pos, ident, d, dim in MD.entity_index(dbdir, only=[b'chest_boat', b'chest_minecart']):
        tid = str(ident or '').replace('minecraft:', '')
        if tid not in ENT_CONT:
            continue
        kind, cap = ENT_CONT[tid]
        if abs(pos[0]) >= 29999999 or abs(pos[2]) >= 29999999:
            continue          # 未加载实体的哨兵坐标，跳过
        rows.append(_row(pos, kind, cap, d, dim))

    rows.sort(key=lambda r: (-r['nested'], -r['data'], -r['used']))
    kinds = Counter(r['type'] for r in rows)
    res = {
        'rows': rows,
        'total': len(rows),
        'full': sum(1 for r in rows if r['full']),
        'withdata': sum(1 for r in rows if r['data']),
        'nested': sum(1 for r in rows if r.get('nested')),
        'kinds': dict(kinds),
    }
    _CACHE.clear()
    _CACHE[key] = res
    try:
        import json as _j
        os.makedirs(DISK, exist_ok=True)
        _j.dump(res, open(_disk_path(dbdir), 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass
    return res


if __name__ == '__main__':
    db = sys.argv[1]
    r = scan(db)
    print('容器', r['total'], '满', r['full'], '带+data', r['withdata'])
    print('种类', r['kinds'])
    for x in r['rows'][:12]:
        print('  %-5s %s used=%d/%d data=%d %s' % (x['type'], x['pos'], x['used'], x['cap'], x['data'], x['samples']))
