# -*- coding: utf-8 -*-
"""MC 存档改档面板 —— 后端
功能 1：填 deny 一条龙（解密 -> 扫标记 -> 算闭环 -> 重写 SST -> 四道校验 -> 加密 -> 部署 -> 读回）
关键约束：部署前必须确认 Minecraft 进程已退出、db 的 LOCK 未被占用，且这一步在拷贝前再复查一次。

启动： python panel/server.py        (默认 http://127.0.0.1:8787)
"""
import os, sys, json, base64, time, shutil, struct, threading, subprocess, zlib
from collections import Counter, defaultdict
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
sys.path.insert(0, ROOT)
import chunk_parse as cp
import sst_write as sw
import sst_rewrite2 as R
import map3d as M3

PORT = 8787
_APPDATA = os.environ.get('APPDATA') or os.path.expanduser('~')
_BOX = os.environ.get('MC_WORLDS_BOX') or os.path.join(_APPDATA, 'MinecraftPC_Netease_PB', 'minecraftWorlds')
_REAL = os.environ.get('MC_WORLDS_REAL') or os.path.join(_APPDATA, 'MinecraftPC_Netease_PB', 'minecraftWorlds')
# 世界列表：优先 panel/worlds.local.json（本地用，不入库），其次 MC_WORLDS_JSON，最后自动发现
WORLDS = []
_local_worlds = os.path.join(BASE, 'worlds.local.json')
if os.path.exists(_local_worlds):
    try:
        WORLDS = json.load(open(_local_worlds, encoding='utf-8'))
    except Exception:
        WORLDS = []
# 自动发现"目录下有 db 的世界"
def _discover_worlds():
    out = []
    if os.path.isdir(_REAL):
        for name in sorted(os.listdir(_REAL)):
            p = os.path.join(_REAL, name)
            if os.path.isdir(os.path.join(p, 'db')):
                out.append({'id': name, 'label': name, 'path': p})
    return out
if os.environ.get('MC_WORLDS_JSON'):
    try:
        WORLDS = json.loads(os.environ['MC_WORLDS_JSON'])
    except Exception:
        pass
elif not WORLDS:
    WORLDS = _discover_worlds()
DEFAULT_WORLD = WORLDS[0]['path']

def world_of(wid):
    for w in WORLDS:
        if w['id'] == wid:
            return w['path']
    return DEFAULT_WORLD
TMP = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.join(os.path.expanduser('~'), 'AppData', 'Local'), 'Temp', 'mcpanel')

KEY = b'88329851'
MAGICS = (b'\x80\x1d\x30\x01', b'\x90\x1d\x30\x01')

# ---------------- 网易库加解密 ----------------
def xor_body(buf):
    body = bytearray(buf)
    for i in range(len(body)):
        body[i] ^= KEY[i & 7]
    return bytes(body)

def is_enc(fn):
    return fn.endswith('.ldb') or fn.startswith('MANIFEST-') or fn == 'CURRENT'

def decrypt_dir(src, dst, log):
    if os.path.exists(dst):
        shutil.rmtree(dst)
    os.makedirs(dst)
    ne = np = 0
    for f in os.listdir(src):
        sp = os.path.join(src, f)
        if not os.path.isfile(sp):
            continue
        d = open(sp, 'rb').read()
        if len(d) >= 4 and d[:4] in MAGICS:
            open(os.path.join(dst, f), 'wb').write(xor_body(d[4:]))
            ne += 1
        else:
            shutil.copy2(sp, os.path.join(dst, f))
            np += 1
    log('解密 %d 个 / 明文复制 %d 个' % (ne, np))

def encrypt_dir(src, dst, log):
    if os.path.exists(dst):
        shutil.rmtree(dst)
    os.makedirs(dst)
    ne = np = 0
    for f in os.listdir(src):
        sp = os.path.join(src, f)
        if not os.path.isfile(sp):
            continue
        d = open(sp, 'rb').read()
        if is_enc(f):
            open(os.path.join(dst, f), 'wb').write(MAGICS[0] + xor_body(d))
            ne += 1
        else:
            shutil.copy2(sp, os.path.join(dst, f))
            np += 1
    log('加密 %d 个 / 明文复制 %d 个' % (ne, np))

# ---------------- 进程 / 文件占用识别 ----------------

LAG_STATE = os.path.join(BASE, 'state')
_LAGIGN = {}


def _lagign_path(wid):
    return os.path.join(LAG_STATE, 'lag_ignored_%s.json' % wid)


def lag_ignored(wid):
    if wid in _LAGIGN:
        return _LAGIGN[wid]
    out = set()
    try:
        fp = _lagign_path(wid)
        if os.path.exists(fp):
            out = set(json.load(open(fp, encoding='utf-8')))
    except Exception:
        out = set()
    _LAGIGN[wid] = out
    return out


def lag_set_ignored(wid, key, on):
    st = lag_ignored(wid)
    if on:
        st.add(key)
    else:
        st.discard(key)
    try:
        os.makedirs(LAG_STATE, exist_ok=True)
        json.dump(sorted(st), open(_lagign_path(wid), 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass
    return st



_M3C = {}
_M3ATL = {}


def m3d_chunk(world, cx, cz):
    key = (world, cx, cz)
    hit = _M3C.get(key)
    if hit:
        return hit
    db = plain_db(world)
    hgt, ids, pal = M3.area(db, cx * 16, cz * 16, 16, 16)
    out = {'cx': cx, 'cz': cz,
           'h': base64.b64encode(hgt.tobytes()).decode(),
           'ids': base64.b64encode(bytes(ids)).decode(),
           'names': pal}
    if len(_M3C) > 4000:
        _M3C.clear()
    _M3C[key] = out
    return out


_M3V = {}


def m3d_db(world, refresh=False):
    """3D 视图专用固定快照：建一次就复用，避免游戏写库时拷贝失败"""
    import hashlib
    w = world_of(world)
    snap = os.path.join(TMP, 'm3d_' + hashlib.md5(w.encode('utf-8')).hexdigest()[:8])
    if refresh:
        shutil.rmtree(snap, ignore_errors=True)
    if os.path.isdir(snap) and any(f.endswith('.ldb') for f in os.listdir(snap)):
        return snap
    os.makedirs(snap, exist_ok=True)
    decrypt_dir(os.path.join(w, 'db'), snap, lambda m: None)
    return snap


def m3d_vol(world, cx, cz, y0, ny):
    key = (world, cx, cz, y0, ny)
    hit = _M3V.get(key)
    if hit:
        return hit
    db = m3d_db(world)
    ids, pal = M3.vol(db, cx, cz, y0, ny)
    out = {'cx': cx, 'cz': cz, 'y0': y0, 'ny': ny,
           'ids': base64.b64encode(ids).decode(), 'names': pal}
    if len(_M3V) > 2000:
        _M3V.clear()
    _M3V[key] = out
    return out


def m3d_atlas(names):
    key = '|'.join(sorted(names))
    hit = _M3ATL.get(key)
    if hit:
        return hit
    png, tiles = M3.atlas(list(names))
    out = {'png': base64.b64encode(png).decode(), 'tiles': tiles}
    if len(_M3ATL) > 40:
        _M3ATL.clear()
    _M3ATL[key] = out
    return out

def mc_procs():
    """返回正在运行的 Minecraft 相关进程 [(pid, name)]"""
    out = subprocess.run(['tasklist', '/FO', 'CSV', '/NH'],
                         capture_output=True, text=True, encoding='gbk', errors='replace').stdout
    hits = []
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) < 2:
            continue
        name, pid = parts[0].strip('"'), parts[1]
        low = name.lower()
        if 'minecraft' in low or 'bedrock' in low:
            hits.append({'pid': pid, 'name': name})
    return hits

def lock_free(dbdir):
    """LevelDB 的 LOCK 文件被游戏独占；能锁上说明没被占用"""
    p = os.path.join(dbdir, 'LOCK')
    if not os.path.exists(p):
        return True, '无 LOCK 文件'
    try:
        import msvcrt
        f = open(p, 'r+b')
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 2)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 2)
            return True, '未占用'
        finally:
            f.close()
    except Exception as e:
        return False, '被占用 (%s)' % type(e).__name__

def newest_mtime(dbdir):
    if not os.path.isdir(dbdir):
        return None
    ts = 0
    for f in os.listdir(dbdir):
        ts = max(ts, os.path.getmtime(os.path.join(dbdir, f)))
    return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))

# ---------------- 数据读取 ----------------
def layer_grid(v):
    """subchunk 值 -> (names[4096], idx[4096])"""
    ver, sy, layers = sw.split_sub(v)
    L = layers[0]
    if L['bits'] == 0:
        name, _ = R.pal_single(L['pal_raw'])
        return [name] * 4096
    names = [e[0] for e in L['ents']]
    return [names[i] for i in L['idx']]

def sub_map(dbdir, yidx=-4):
    """chunk -> (seq, value)，只取该 y 的 subchunk，同 chunk 取最新 seq"""
    best = {}
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(dbdir, fn)):
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) != 10 or uk[8] != 0x2f:
                continue
            if int.from_bytes(uk[9:10], 'little', signed=True) != yidx:
                continue
            c = (int.from_bytes(uk[0:4], 'little', signed=True),
                 int.from_bytes(uk[4:8], 'little', signed=True))
            seq = int.from_bytes(k[-8:-1], 'little')
            if c not in best or seq > best[c][0]:
                best[c] = (seq, v)
    return best

def scan_marks(dbdir, y_wall, y_edge, log):
    """扫出白混凝土墙(y_wall) 和它下面的 deny(y_edge)，返回 {(name,y): set((x,z))}"""
    found = defaultdict(set)
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(dbdir, fn)):
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) != 10 or uk[8] != 0x2f:
                continue
            sy = int.from_bytes(uk[9:10], 'little', signed=True)
            if sy * 16 > y_wall or sy * 16 + 15 < y_edge:
                continue
            c = (int.from_bytes(uk[0:4], 'little', signed=True),
                 int.from_bytes(uk[4:8], 'little', signed=True))
            try:
                g = layer_grid(v)
            except Exception:
                continue
            for y in (y_wall, y_edge):
                yo = y - sy * 16
                if yo < 0 or yo > 15:
                    continue
                for x in range(16):
                    for z in range(16):
                        nm = g[(x << 8) | (z << 4) | yo]
                        if nm in ('minecraft:white_concrete', 'minecraft:deny'):
                            found[(nm, y)].add((c[0] * 16 + x, c[1] * 16 + z))
    for (nm, y), s in sorted(found.items()):
        log('扫到 %-24s y=%d  %6d 格' % (nm, y, len(s)))
    return found

# ---------------- 校验 ----------------
def check_sst(path):
    """crc / 块内有序 / index 分隔键 / 相邻块不交叉（用 LevelDB InternalKey 比较规则）"""
    def pkey(k):
        return k[:-8], int.from_bytes(k[-8:], 'little')

    def cmp_ik(a, b):
        ua, sa = pkey(a); ub, sb = pkey(b)
        if ua != ub:
            return -1 if ua < ub else 1
        return 0 if sa == sb else (-1 if sa > sb else 1)

    data = open(path, 'rb').read()
    if len(data) < 48 or data[-8:] != bytes.fromhex('57fb808b247547db'):
        return ['footer magic 错']
    p = 0
    mo, p = cp.varint(data[-48:], p); ms, p = cp.varint(data[-48:], p)
    io_, p = cp.varint(data[-48:], p); isz, p = cp.varint(data[-48:], p)
    prob = []
    try:
        idx = list(cp.iter_block(R.decompress(data[io_:io_ + isz], data[io_ + isz])))
    except Exception as e:
        return ['index 解析失败 %s' % e]
    prev = None
    for n, (ikey, handle) in enumerate(idx):
        q = 0
        off, q = cp.varint(handle, q); sz, q = cp.varint(handle, q)
        if off + sz + 5 > len(data):
            prob.append('index[%d] 越界' % n); continue
        t = data[off + sz]
        if sw.mask_crc(sw.crc32c(data[off:off + sz] + bytes([t]))) != \
           struct.unpack('<I', data[off + sz + 1:off + sz + 5])[0]:
            prob.append('index[%d] crc 不符' % n)
        try:
            ents = list(cp.iter_block(R.decompress(data[off:off + sz], t)))
        except Exception:
            prob.append('index[%d] 块解析失败' % n); continue
        if not ents:
            prob.append('index[%d] 空块' % n); continue
        keys = [k for k, _ in ents]
        for i in range(1, len(keys)):
            if cmp_ik(keys[i - 1], keys[i]) >= 0:
                prob.append('index[%d] 块内逆序' % n); break
        if cmp_ik(ikey, keys[-1]) < 0:
            prob.append('index[%d] 分隔键小于块内最后 key' % n)
        if prev is not None and cmp_ik(keys[0], prev) <= 0:
            prob.append('index[%d] 与前一范围交叉' % n)
        prev = keys[-1]
    return prob

def audit_deny(dbdir):
    """按 y 层统计 deny 总格数"""
    per = Counter()
    for fn in sorted(os.listdir(dbdir)):
        if not fn.endswith('.ldb'):
            continue
        for k, v in cp.sst_kv(os.path.join(dbdir, fn)):
            uk = k[:-8] if len(k) >= 8 else k
            if len(uk) != 10 or uk[8] != 0x2f:
                continue
            try:
                g = layer_grid(v)
            except Exception:
                continue
            if 'minecraft:deny' not in g:
                continue
            base = int.from_bytes(uk[9:10], 'little', signed=True) * 16
            for i, nm in enumerate(g):
                if nm == 'minecraft:deny':
                    per[base + (i & 15)] += 1
    return per

# ---------------- 明文库缓存（迁移功能用） ----------------
_PLAIN = {}   # {world_path: {'sig':..,'dir':..}}
_PLOCK = threading.Lock()

def plain_db(world, refresh=False):
    """把世界库解密到临时目录（.ldb 不变则复用），返回明文目录。
    注意：只看 .ldb，不含 .log —— 游戏运行时 .log 一直在写，否则每次请求都会重新解密。"""
    db = os.path.join(world, 'db')
    sig = []
    for f in sorted(os.listdir(db)):
        if f.endswith('.ldb') or f.endswith('.log'):
            st = os.stat(os.path.join(db, f))
            sig.append('%s:%d:%d' % (f, st.st_size, int(st.st_mtime)))
    sig = '|'.join(sig)
    slot = _PLAIN.setdefault(world, {'sig': None,
                                     'dir': os.path.join(TMP, 'plain_' + __import__('hashlib').md5(world.encode('utf-8')).hexdigest()[:8])})
    with _PLOCK:
        now = time.time()
        need = refresh or slot['sig'] != sig
        cooling = (now - slot.get('at', 0)) < 45
        if need and not (cooling and not refresh):
            decrypt_dir(db, slot['dir'], lambda m: None)
            slot['sig'] = sig
            slot['at'] = now
    return slot['dir']

_OVC = {}
_BUILD = threading.Lock()
_CENTER = {}
def _center_cache(db, MD):
    """视野中心：白圈最大片区重心，按库签名缓存"""
    key = MD._sig(db)
    if key not in _CENTER:
        _CENTER.clear()
        _CENTER[key] = MD.suggest_center(db)
    return _CENTER[key]

# ---------------- 任务状态 ----------------
JOB = {'running': False, 'step': '', 'pct': 0, 'log': [], 'result': None, 'cancel': False}
LOCK = threading.Lock()

def jlog(msg):
    line = '[%s] %s' % (time.strftime('%H:%M:%S'), msg)
    with LOCK:
        JOB['log'].append(line)
        if len(JOB['log']) > 400:
            del JOB['log'][:200]
    print(line, flush=True)

def jstep(name, pct):
    with LOCK:
        JOB['step'] = name
        JOB['pct'] = pct
    jlog('— ' + name)

# ---------------- 一条龙 ----------------
def run_deny(world, y_wall, y_edge, y_fill, dry):
    """填 deny（WAL 增量版）：只补没填过的白圈，.ldb 一字节不动。
    具体逻辑在 deny_fill_wal2.py，这里只做环境检查、备份、调用与读回。"""
    db = os.path.join(world, 'db')
    res = {'ok': False, 'chunks': 0, 'cells': 0, 'notes': []}
    if not os.path.isdir(db):
        raise RuntimeError('找不到 db 目录：%s' % db)

    jstep('1/5 环境检查', 5)
    procs = mc_procs()
    free, why = lock_free(db)
    if procs or not free:
        if dry:
            jlog('试运行只读，游戏在跑也行（%s）' % (why or '进程还在'))
        else:
            raise RuntimeError('Minecraft 还在运行，先退出游戏再填')
    else:
        jlog('进程未运行，LOCK %s' % why)

    jstep('2/5 备份当前库', 15)
    if dry:
        jlog('试运行，跳过备份')
    else:
        bak = os.path.join('A:/mc_backups', time.strftime('%Y%m%d_%H%M') + '_deny')
        r = subprocess.run(['robocopy', db, bak, '/MIR', '/NFL', '/NDL',
                            '/NJH', '/NJS', '/R:2', '/W:2'], capture_output=True)
        if r.returncode not in (0, 1, 2, 3):
            raise RuntimeError('备份失败（robocopy %d）' % r.returncode)
        jlog('已备份 -> %s' % bak)

    jstep('3/5 解密读库', 30)
    plain = plain_db(world)
    jlog('明文库 %s' % plain)

    jstep('4/5 扫白圈 / 只补缺口 / 写 WAL', 45)
    cmd = [sys.executable, os.path.join(ROOT, 'deny_fill_wal2.py'),
           '--plain', plain, '--db', db]
    if dry:
        cmd.append('--dry')
    proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        jlog(line)
        if line.startswith('涉及子区块'):
            try:
                res['chunks'] = int(line.split('涉及子区块')[1].split('个')[0])
                res['cells'] = int(line.split('覆盖')[1].split('格')[0])
            except Exception:
                pass
        if line.startswith('跳过白圈'):
            try:
                res['skipped'] = int(line.split('跳过白圈')[1].split('个')[0])
            except Exception:
                pass
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError('deny_fill_wal2 退出码 %d' % proc.returncode)

    jstep('5/5 读回统计', 85)
    try:
        per = audit_deny(plain)
        res['y_fill_deny'] = per.get(y_fill, 0)
        res['y_edge_deny'] = per.get(y_edge, 0)
        jlog('审计：y=%d 共 %d 格 deny（y=%d 边界 %d 格）'
             % (y_fill, res['y_fill_deny'], y_edge, res['y_edge_deny']))
    except Exception as e:
        jlog('审计跳过：%s' % e)
    res['y_wall'] = y_wall
    res['ok'] = True
    res['notes'].append('WAL 增量写入，未修改任何 .ldb')
    if dry:
        res['notes'].append('dry-run：只计算，没有写入')
    jstep('完成', 100)
    return res


def run_deny_old(world, y_wall, y_edge, y_fill, dry):
    db = os.path.join(world, 'db')
    work = os.path.join(TMP, 'work')
    out = os.path.join(TMP, 'out')
    bak = os.path.join(TMP, 'backup')
    res = {'ok': False, 'chunks': 0, 'cells': 0, 'notes': []}

    jstep('1/8 环境检查', 4)
    procs = mc_procs()
    free, why = lock_free(db)
    if procs or not free:
        if dry:
            jlog('注意：游戏进程/占用仍在（%s），试运行只读，不影响世界'
                 % ('进程 %d 个' % len(procs) if procs else why))
        else:
            raise RuntimeError('Minecraft 还在运行：%s'
                               % ', '.join('%s(%s)' % (p['name'], p['pid']) for p in procs)
                               if procs else 'db 的 LOCK 被占用（游戏可能没退干净）：%s' % why)
    else:
        jlog('进程未运行，LOCK %s' % why)
    if not os.path.isdir(db):
        raise RuntimeError('找不到 db 目录：%s' % db)

    jstep('2/8 解密世界库', 12)
    decrypt_dir(db, work, jlog)

    jstep('3/8 扫描白混凝土墙 / deny 边界', 22)
    marks = scan_marks(work, y_wall, y_edge, jlog)
    W = marks.get(('minecraft:white_concrete', y_wall), set())
    E = marks.get(('minecraft:deny', y_edge), set())
    if not W:
        raise RuntimeError('没扫到 y=%d 的白混凝土，检查层数设置' % y_wall)
    jlog('墙 %d 格，边界 deny %d 格' % (len(W), len(E)))

    jstep('4/8 计算闭环内部格', 32)
    cells = R.compute_cells(W)
    by_chunk = defaultdict(list)
    for x, z in cells:
        by_chunk[(x >> 4, z >> 4)].append((x, z))
    jlog('闭环内部 %d 格 / %d 个 chunk' % (len(cells), len(by_chunk)))
    if not cells:
        raise RuntimeError('闭环计算结果为空')

    jstep('5/8 重写 SST（逐文件）', 42)
    deny_entry = R.find_deny_entry(work)
    if not deny_entry:
        raise RuntimeError('库里找不到 deny 方块，无法作为 palette 条目')
    total_blk = total_cell = 0
    sizes_bad = []
    origin = {f: os.path.getsize(os.path.join(work, f)) for f in os.listdir(work)}
    for fn in sorted(os.listdir(work)):
        if not fn.endswith('.ldb'):
            continue
        nb, nc, old, new = R.rewrite_file(os.path.join(work, fn), by_chunk, deny_entry)
        if nc:
            total_blk += nb; total_cell += nc
            if old != new:
                sizes_bad.append(fn)
            jlog('  %s: %d 块 %d 格  %d -> %d' % (fn, nb, nc, old, new))
    jlog('合计重写 %d 块，改 %d 格' % (total_blk, total_cell))
    res['chunks'] = len(by_chunk); res['cells'] = len(cells)

    jstep('6/8 四道校验', 60)
    bad = []
    for fn in sorted(os.listdir(work)):
        if not fn.endswith('.ldb'):
            continue
        if os.path.getsize(os.path.join(work, fn)) != origin[fn]:
            bad.append('%s 长度变了' % fn)
        prob = check_sst(os.path.join(work, fn))
        if prob:
            bad.append('%s 结构 %d 处问题（%s）' % (fn, len(prob), prob[0]))
    keybad = 0
    for fn in sorted(os.listdir(work)):
        if not fn.endswith('.ldb'):
            continue
        a = {k for k, _ in cp.sst_kv(os.path.join(work, fn))}
        if len(a) == 0:
            keybad += 1
    jlog('结构/长度问题 %d 个，空表 %d 个' % (len(bad), keybad))
    if bad:
        raise RuntimeError('校验未通过：' + '；'.join(bad[:4]))

    per = audit_deny(work)
    jlog('审计：y=%d 共 %d 格 deny' % (y_fill, per.get(y_fill, 0)))
    res['y_fill_deny'] = per.get(y_fill, 0)
    res['y_edge_deny'] = per.get(y_edge, 0)

    # 清 WAL（残留日志会被游戏回放）
    for f in list(os.listdir(work)):
        if f.endswith('.log'):
            os.remove(os.path.join(work, f))
            jlog('删除 WAL %s' % f)

    if dry:
        jstep('7/8 试运行结束（未部署）', 100)
        res['ok'] = True
        res['notes'].append('dry-run：已生成并校验，但没有写入世界')
        return res

    jstep('7/8 加密 + 部署前复查进程', 78)
    encrypt_dir(work, out, jlog)
    procs = mc_procs()
    free, why = lock_free(db)
    if procs or not free:
        raise RuntimeError('部署前复查失败：%s %s'
                           % ('进程仍在' if procs else '', why))
    jlog('复查通过：进程未运行、LOCK %s' % why)

    if os.path.exists(bak):
        shutil.rmtree(bak)
    shutil.copytree(db, bak)
    jlog('已备份当前库 -> %s' % bak)

    n = 0
    for f in os.listdir(db):
        os.remove(os.path.join(db, f)); n += 1
    for f in os.listdir(out):
        shutil.copy2(os.path.join(out, f), os.path.join(db, f))
    jlog('删 %d 个旧文件，拷入 %d 个' % (n, len(os.listdir(out))))
    if {f: os.path.getsize(os.path.join(out, f)) for f in os.listdir(out)} != \
       {f: os.path.getsize(os.path.join(db, f)) for f in os.listdir(db)}:
        raise RuntimeError('部署后文件集与大小不一致')

    jstep('8/8 读回核对', 92)
    chk = os.path.join(TMP, 'check')
    decrypt_dir(db, chk, jlog)
    got = sub_map(chk, yidx=int(y_fill // 16))
    okc = 0
    for c, cl in by_chunk.items():
        if c not in got:
            continue
        g = layer_grid(got[c][1])
        if all(g[((x & 15) << 8) | ((z & 15) << 4)] == 'minecraft:deny' for x, z in cl):
            okc += 1
    jlog('读回：目标 chunk %d，y=%d 全部 deny %d' % (len(by_chunk), y_fill, okc))
    if okc != len(by_chunk):
        raise RuntimeError('读回核对不通过：%d/%d' % (okc, len(by_chunk)))

    res['ok'] = True
    res['notes'].append('部署完成。第一次进世界可能先显示旧状态，退出重进一次即为最终结果。')
    res['notes'].append('回退点：%s' % bak)
    return res



# ---------------- 白圈还原 ----------------
import ringfix as RF


def ring_sources():
    out = []
    for base in (os.path.join(TMP, 'mcpanel'), os.path.join(BASE, '..', 'world_test')):
        if not os.path.isdir(base):
            continue
        for d in sorted(os.listdir(base)):
            fp = os.path.join(base, d)
            if os.path.isdir(fp) and any(f.endswith('.ldb') for f in os.listdir(fp)):
                out.append({'name': d, 'path': os.path.abspath(fp),
                            'mtime': newest_mtime(fp)})
    return out


_RINGC = {}


def ring_preview(world, x, z):
    db = plain_db(world)
    import mapdata as _MD
    key = (db, _MD._sig(db), x, z)
    if key in _RINGC:
        return _RINGC[key]
    r = _ring_preview_slow(db, x, z)
    _RINGC.clear()
    _RINGC[key] = r
    return r


def _ring_preview_slow(db, x, z):
    L = RF.locate(db, x, z)
    if L is None:
        return {'ok': False, 'error': '这个坐标不在任何白圈内部'}
    st = RF.stats(db, L['cells'])
    return {'ok': True, 'bbox': L['bbox'], 'cells': len(L['cells']), 'cur': st}


def ring_job(world, x, z, src):
    work = os.path.join(TMP, 'ring_work')
    out = os.path.join(TMP, 'ring_out')
    srcp = os.path.join(TMP, 'ring_src_plain')
    db = os.path.join(world, 'db')
    jstep('1/7 环境检查', 5)
    procs = mc_procs()
    free, why = lock_free(db)
    if procs or not free:
        raise RuntimeError('游戏还在运行或库被占用，请完全退出游戏')
    jlog('进程未运行，LOCK %s' % why)
    jstep('2/7 解密当前库', 15)
    decrypt_dir(db, work, jlog)
    jstep('3/7 定位白圈', 25)
    L = RF.locate(work, x, z)
    if L is None:
        raise RuntimeError('坐标 (%d,%d) 不在任何白圈内部' % (x, z))
    cells = L['cells']
    jlog('白圈 bbox %s 内部 %d 格' % (L['bbox'], len(cells)))
    jstep('4/7 解密备份库', 35)
    decrypt_dir(src, srcp, jlog)
    jstep('5/7 原位覆盖', 50)
    st = RF.apply(work, srcp, cells, jlog)
    jlog('覆盖结果 %s' % st)
    jstep('6/7 加密 + 部署前复查', 70)
    encrypt_dir(work, out, jlog)
    procs = mc_procs()
    free, why = lock_free(db)
    if procs or not free:
        raise RuntimeError('部署前复查失败')
    bak = os.path.join(TMP, 'mcpanel', 'backup_ring_' + time.strftime('%Y%m%d_%H%M'))
    if os.path.exists(bak):
        shutil.rmtree(bak)
    shutil.copytree(db, bak)
    jlog('已备份 -> %s' % bak)
    for f in os.listdir(db):
        os.remove(os.path.join(db, f))
    for f in os.listdir(out):
        shutil.copy2(os.path.join(out, f), os.path.join(db, f))
    jlog('部署完成：%d 个文件' % len(os.listdir(db)))
    jstep('7/7 读回核对', 90)
    chk = os.path.join(TMP, 'ring_check')
    decrypt_dir(db, chk, jlog)
    L2 = RF.locate(chk, x, z)
    st2 = RF.stats(chk, L2['cells'])
    st3 = RF.stats(srcp, L2['cells'])
    jlog('读回：方块 %d（备份 %d）方块实体 %d（备份 %d）'
         % (st2['blocks'], st3['blocks'], st2['bes'], st3['bes']))
    ok = st2['blocks'] == st3['blocks'] and st2['bes'] == st3['bes']
    return {'ok': ok, 'cur': st2, 'src': st3, 'backup': bak}


def _ring_worker(world, x, z, src):
    try:
        r = ring_job(world, x, z, src)
        with LOCK:
            JOB['result'] = r
    except Exception as e:
        jlog('失败：%s' % e)
        with LOCK:
            JOB['result'] = {'ok': False, 'error': str(e)}
    finally:
        with LOCK:
            JOB['running'] = False
            JOB['pct'] = 100
            JOB['step'] = '结束'


def job_worker(world, y_wall, y_edge, y_fill, dry):
    try:
        r = run_deny(world, y_wall, y_edge, y_fill, dry)
        with LOCK:
            JOB['result'] = r
    except Exception as e:
        jlog('失败：%s' % e)
        with LOCK:
            JOB['result'] = {'ok': False, 'error': str(e)}
    finally:
        with LOCK:
            JOB['running'] = False
            JOB['pct'] = 100
            JOB['step'] = '结束'

# ---------------- HTTP ----------------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.startswith('/api/map3d/chunk'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['moyu'])[0])
            try:
                cx = int(q.get('cx', ['0'])[0]); cz = int(q.get('cz', ['0'])[0])
                self._json(m3d_chunk(world, cx, cz))
            except Exception as e:
                self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/map3d/vol'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['moyu'])[0])
            try:
                cx = int(q.get('cx', ['0'])[0]); cz = int(q.get('cz', ['0'])[0])
                y0 = int(q.get('y0', ['0'])[0]); ny = int(q.get('ny', ['64'])[0])
                ny = max(16, min(128, ny))
                self._json(m3d_vol(world, cx, cz, y0, ny))
            except Exception as e:
                self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/map3d/atlas'):
            q = parse_qs(urlparse(self.path).query)
            names = [n for n in q.get('names', [''])[0].split(',') if n]
            try:
                self._json(m3d_atlas(names))
            except Exception as e:
                self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/ring/sources'):
            self._json({'sources': ring_sources()}); return
        if self.path.startswith('/api/ring/preview'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['feiyu'])[0])
            try:
                x = int(q.get('x', ['0'])[0]); z = int(q.get('z', ['0'])[0])
                self._json(ring_preview(world, x, z))
            except Exception as e:
                self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/ring/run'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['feiyu'])[0])
            try:
                x = int(q.get('x', ['0'])[0]); z = int(q.get('z', ['0'])[0])
                src = q.get('src', [''])[0]
                if not os.path.isdir(src):
                    self._json({'ok': False, 'error': '备份路径不存在'}); return
                with LOCK:
                    if JOB['running']:
                        self._json({'ok': False, 'error': '已有任务在跑'}); return
                    JOB.update({'running': True, 'pct': 0, 'step': '启动', 'log': [], 'result': None})
                threading.Thread(target=lambda: _ring_worker(world, x, z, src), daemon=True).start()
                self._json({'ok': True, 'started': True})
            except Exception as e:
                self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path in ('/', '/index.html'):
            p = os.path.join(BASE, 'index.html')
            b = open(p, 'rb').read()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        _sp = self.path.split('?', 1)[0]
        if _sp in ('/app.js', '/style.css', '/map3d.js', '/map3d.html'):
            fn = _sp.lstrip('/')
            fp = os.path.join(BASE, fn)
            if not os.path.exists(fp):
                self._json({'error': 'not found'}, 404); return
            b = open(fp, 'rb').read()
            self.send_response(200)
            if fn.endswith('.js'):
                ctype = 'application/javascript; charset=utf-8'
            elif fn.endswith('.html'):
                ctype = 'text/html; charset=utf-8'
            else:
                ctype = 'text/css; charset=utf-8'
            self.send_header('Content-Type', ctype)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if self.path.startswith('/api/worlds'):
            self._json({'worlds': WORLDS}); return
        if self.path.startswith('/api/state'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['feiyu'])[0])
            db = os.path.join(world, 'db')
            free, why = lock_free(db)
            with LOCK:
                snap = {'running': JOB['running'], 'step': JOB['step'], 'pct': JOB['pct'],
                        'log': list(JOB['log']), 'result': JOB['result']}
            self._json({'procs': mc_procs(), 'lock_free': free, 'lock_note': why,
                        'world': world, 'db_exists': os.path.isdir(db),
                        'db_files': len(os.listdir(db)) if os.path.isdir(db) else 0,
                        'db_mtime': newest_mtime(db), 'job': snap})
            return
        if self.path.startswith('/api/mig/tile'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['feiyu'])[0])
            try:
                scale = max(1, min(16, int(q.get('scale', ['2'])[0])))
                yv = q.get('y', [''])[0].strip()
                y_view = int(yv) if yv not in ('', 'top', 'none') else None
                y_max = int(q.get('ymax', ['320'])[0])
                db = plain_db(world, q.get('refresh', ['0'])[0] == '1')
                import mapdata as MD
                if 'x0' in q and 'z0' in q and 'x1' in q and 'z1' in q:
                    x0 = int(q['x0'][0]); z0 = int(q['z0'][0])
                    x1 = int(q['x1'][0]); z1 = int(q['z1'][0])
                else:
                    c = _center_cache(db, MD)
                    span = {1: 320, 2: 480, 4: 640, 8: 800}.get(scale, 480)
                    half = span // 2
                    half_h = int(round(half * 560 / 900))
                    x0, z0 = c[0] - half, c[1] - half_h
                    x1, z1 = c[0] + half, c[1] + half_h
                rows = MD.tile(db, x0, z0, x1, z1, scale, y_view, y_max)
                self._json({'window': [x0, z0, x1, z1], 'scale': scale, 'y_view': y_view,
                            'rows': rows, 'colors': MD.COLORS, 'y_max': y_max})
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/lag/ignore'):
            q = parse_qs(urlparse(self.path).query)
            wid = q.get('world', ['feiyu'])[0]
            key = q.get('key', [''])[0]
            on = q.get('on', ['1'])[0] == '1'
            if not key:
                self._json({'ok': False, 'error': 'no key'}, 400); return
            st = lag_set_ignored(wid, key, on)
            self._json({'ok': True, 'ignored': sorted(st)})
            return
        if self.path.startswith('/api/lag/scan'):
            q = parse_qs(urlparse(self.path).query)
            try:
                wid = q.get('world', ['feiyu'])[0]
                world = world_of(wid)
                force = q.get('refresh', ['0'])[0] == '1'
                db = plain_db(world, refresh=force)      # 点"扫描容器"时强制重新拷库
                import lagscan as LS
                with _BUILD, _PLOCK:
                    res = LS.scan(db, use_cache=not force)
                res['ignored'] = sorted(lag_ignored(wid))
                self._json(res)
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/struct/save'):
            q = parse_qs(urlparse(self.path).query)
            try:
                wid = q.get('world', ['feiyu'])[0]
                x0 = int(q['x0'][0]); z0 = int(q['z0'][0])
                x1 = int(q['x1'][0]); z1 = int(q['z1'][0])
                y0 = int(q['y0'][0]); y1 = int(q['y1'][0])
                kind = q.get('kind', [''])[0]
                label = q.get('label', [''])[0]
                world = world_of(wid)
                db = plain_db(world)
                import structlib as LB
                with _BUILD, _PLOCK:
                    sid, st = LB.save(db, wid, [x0, z0, x1, z1], y0, y1, kind, label)
                self._json({'ok': True, 'id': sid, 'stats': st})
            except Exception as e:
                self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/struct/lib'):
            q = parse_qs(urlparse(self.path).query)
            wid = q.get('world', ['feiyu'])[0]
            try:
                import structlib as LB
                self._json({'items': LB.listing(wid)})
            except Exception as e:
                self._json({'items': [], 'error': str(e)}, 500)
            return
        if self.path.startswith('/api/struct3d'):
            q = parse_qs(urlparse(self.path).query)
            try:
                wid = q.get('world', ['feiyu'])[0]
                i = int(q.get('i', ['0'])[0])
                yaw = int(q.get('yaw', ['0'])[0]) % 360
                thumb = q.get('thumb', ['0'])[0] == '1'
                fp = os.path.join(BASE, 'structs_%s.json' % wid)
                items = json.load(open(fp, encoding='utf-8'))
                it = items[i]
                if all(k in q for k in ('x0', 'z0', 'x1', 'z1', 'y0', 'y1')):
                    bb = [int(q['x0'][0]), int(q['z0'][0]), int(q['x1'][0]), int(q['z1'][0])]
                    y0, y1 = int(q['y0'][0]), int(q['y1'][0])
                else:
                    bb = it['bbox']
                    y0 = max(-64, it['y_min'] - 8)
                    y1 = it['y_top']
                if bb[2] < bb[0] or bb[3] < bb[1] or y1 < y0:
                    self._json({'error': '范围无效'}, 400); return
                area = (bb[2] - bb[0] + 1) * (bb[3] - bb[1] + 1)
                if thumb and area > 2200:
                    self._json({'error': 'too big'}, 400); return
                if not thumb and (area > 3400 or (y1 - y0 + 1) > 90):
                    self._json({'error': '区域过大（%d×%d 格 / 高 %d），跳过 3D 预览' % (bb[2]-bb[0]+1, bb[3]-bb[1]+1, y1-y0+1)}, 400); return
                world = world_of(wid)
                db = plain_db(world)
                cache = os.path.join(TMP, 's3d_%s_%d_%d_%d_%d_%d_%d_%d_%d%s.png' %
                                     (wid, i, yaw, bb[0], bb[1], bb[2], bb[3], y0, y1,
                                      '_t' if thumb else ''))
                if os.path.exists(cache):
                    body = open(cache, 'rb').read()
                else:
                    import render3d as R3
                    import mapdata as MD
                    with _BUILD, _PLOCK:
                        body = R3.build(db, bb, y0, y1, yaw, 220 if thumb else 760)
                    if body is None:
                        self._json({'error': '结构是空的'}, 404); return
                    open(cache, 'wb').write(body)
                self.send_response(200)
                self.send_header('Content-Type', 'image/png')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/mig/structs'):
            q = parse_qs(urlparse(self.path).query)
            wid = q.get('world', ['feiyu'])[0]
            fp = os.path.join(BASE, 'structs_%s.json' % wid)
            if not os.path.exists(fp):
                self._json({'error': '还没有识别结果，先跑 detect.py', 'items': []}, 200); return
            try:
                self._json({'items': json.load(open(fp, encoding='utf-8'))})
            except Exception as e:
                self._json({'error': str(e), 'items': []}, 500)
            return
        if self.path.startswith('/api/mig/marks'):
            q = parse_qs(urlparse(self.path).query)
            world = world_of(q.get('world', ['feiyu'])[0])
            try:
                db = plain_db(world, q.get('refresh', ['0'])[0] == '1')
                import mapdata as MD
                self._json({'center': MD.suggest_center(db),
                            'candidates': MD.loops_of(db, 'G')[:60],
                            'reference': MD.loops_of(db, 'C')[:60],
                            'marks': {k: len(v) for k, v in MD.marker_layer(db).items()}})
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/mig/png'):
            q = parse_qs(urlparse(self.path).query)
            try:
                world = world_of(q.get('world', ['feiyu'])[0])
                db = plain_db(world)
                import overview as OV
                import mapdata as MD
                x0 = int(q['x0'][0]); z0 = int(q['z0'][0]); x1 = int(q['x1'][0]); z1 = int(q['z1'][0])
                # 尺寸上限，防止一次请求太大
                x1 = min(x1, x0 + 1400); z1 = min(z1, z0 + 1000)
                yv = q.get('y', ['top'])[0].strip()
                y_view = None if yv in ('', 'top', 'none') else int(yv)
                y_max = int(q.get('ymax', ['320'])[0])
                ppb = max(1, min(8, int(q.get('ppb', ['2'])[0])))
                key = ('png', world, x0, z0, x1, z1, y_view, y_max, ppb)
                if key in _OVC:
                    body = _OVC[key]
                else:
                    with _PLOCK:
                        rows, pal, hts = MD.tile(db, x0, z0, x1, z1, 1, y_view, y_max)
                    body = OV.png(rows, pal, hts, ppb)
                    _OVC[key] = body
                    if len(_OVC) > 40:
                        _OVC.pop(next(iter(_OVC)))
                self.send_response(200)
                self.send_header('Content-Type', 'image/png')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Window', '%d,%d,%d,%d' % (x0, z0, x1, z1))
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/mig/overview'):
            q = parse_qs(urlparse(self.path).query)
            try:
                world = world_of(q.get('world', ['feiyu'])[0])
                db = plain_db(world, q.get('refresh', ['0'])[0] == '1')
                import overview as OV
                yv = q.get('y', ['top'])[0].strip()
                y_view = None if yv in ('', 'top', 'none') else int(yv)
                y_max = int(q.get('ymax', ['320'])[0])
                pad = max(0, min(800, int(q.get('pad', ['100'])[0])))
                key = ('ov', world, pad, y_view, y_max)
                fpn = os.path.join(TMP, 'ov_%s_%s_%s_%s.png' % (
                    os.path.basename(world.replace('\\', '/').rstrip('/')).replace('=', ''),
                    pad, 'none' if y_view is None else y_view, y_max))
                if key in _OVC:
                    win, body = _OVC[key]
                    if body is not None and not os.path.exists(fpn):
                        try:
                            open(fpn, 'wb').write(body)
                            json.dump({'win': win}, open(fpn + '.json', 'w'))
                        except Exception:
                            pass
                elif os.path.exists(fpn):
                    body = open(fpn, 'rb').read()
                    win = json.loads(open(fpn + '.json', encoding='utf-8').read())['win']
                    _OVC[key] = (win, body)
                else:
                    win, body, h, w = OV.build(db, pad, y_view, y_max)
                    if body is not None:
                        _OVC.clear(); _OVC[key] = (win, body)
                        try:
                            open(fpn, 'wb').write(body)
                            json.dump({'win': win}, open(fpn + '.json', 'w'))
                        except Exception:
                            pass
                if body is None:
                    self._json({'error': '没有找到白圈'}, 404); return
                self.send_response(200)
                self.send_header('Content-Type', 'image/png')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Window', '%d,%d,%d,%d' % (win[0], win[1], win[2], win[3]))
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        if self.path.startswith('/api/mig/col'):
            q = parse_qs(urlparse(self.path).query)
            try:
                x = int(q['x'][0]); z = int(q['z'][0])
                db = plain_db(world_of(q.get('world', ['feiyu'])[0]))
                import mapdata as MD
                self._json({'x': x, 'z': z, 'stack': MD.column(db, x, z, int(q.get('y_top', ['0'])[0]))})
            except Exception as e:
                self._json({'error': '%s: %s' % (type(e).__name__, e)}, 500)
            return
        self._json({'error': 'not found'}, 404)

    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0))
        if self.path.split('?')[0] == '/api/map3d/atlas':
            n = int(self.headers.get('Content-Length') or 0)
            try:
                body = json.loads(self.rfile.read(n) or b'{}')
            except Exception:
                body = {}
            names = body.get('names') or []
            self._json(m3d_atlas(names))
            return

        if self.path.startswith('/api/map3d/shot'):
            n = int(self.headers.get('Content-Length') or 0)
            body = self.rfile.read(n).decode('utf-8', 'replace')
            if body.startswith('data:image/png;base64,'):
                body = body.split(',', 1)[1]
            out = os.path.join(os.environ.get('LOCALAPPDATA', '.'), 'Temp', 'map3d_shot.png')
            open(out, 'wb').write(base64.b64decode(body))
            self._json({'ok': True, 'path': out, 'bytes': os.path.getsize(out)})
            return
        body = json.loads(self.rfile.read(n) or b'{}')
        if self.path == '/api/run':
            with LOCK:
                if JOB['running']:
                    self._json({'error': '已有任务在跑'}, 409); return
                JOB.update({'running': True, 'step': '启动', 'pct': 0, 'log': [], 'result': None})
            world = world_of(body.get('world') or 'feiyu')
            t = threading.Thread(target=job_worker, daemon=True,
                                 args=(world, int(body.get('y_wall', -61)),
                                       int(body.get('y_edge', -62)),
                                       int(body.get('y_fill', -64)),
                                       bool(body.get('dry', False))))
            t.start()
            self._json({'started': True})
            return
        self._json({'error': 'not found'}, 404)

def _warm():
    """启动时后台预热：解密 + 建索引 + 标记层，打开面板就不用等"""
    try:
        db = plain_db(DEFAULT_WORLD)
        import mapdata as MD
        MD.subs(db)
        c = MD.suggest_center(db)
        import overview as OV
        fpn = os.path.join(TMP, 'ov_%s_100_none_320.png' % os.path.basename(
            DEFAULT_WORLD.replace(chr(92), '/').rstrip('/')).replace('=', ''))
        if os.path.exists(fpn):
            print('[warm] 全景图已有磁盘缓存，跳过', flush=True)
            return
        win, body, h, w = OV.build(db, 100, None, 320)
        if body is not None:
            key = ('ov', DEFAULT_WORLD, 100, None, 320)
            _OVC.clear(); _OVC[key] = (win, body)
        print('[warm] 索引与标记层就绪', flush=True)
    except Exception as e:
        print('[warm] 失败 %s' % e, flush=True)

if __name__ == '__main__':
    os.makedirs(TMP, exist_ok=True)
    print('面板已启动： http://127.0.0.1:%d' % PORT, flush=True)
    threading.Thread(target=_warm, daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1', PORT), H).serve_forever()
