# -*- coding: utf-8 -*-
"""回归测试：每个测试对应 FIXES.md 里的一个问题。

    python -m unittest tests.test_fixes -v

设置环境变量 OLD_REPO=<旧版代码目录> 时，还会在同一份测试世界上跑旧代码，
把旧版的错误行为也复现出来（用于对比，不影响新代码的测试结论）。
"""
import os, sys, shutil, struct, subprocess, tempfile, unittest, json

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, os.path.join(ROOT, 'panel'), HERE]
import synth as S
import worldview as WV
import wal_write as WW
import mapdata as MD
import ringfix as RF
import restore_chunk_full as RCF
import deny_fill_wal2 as DF
import move_dm5 as MV

OLD = os.environ.get('OLD_REPO')

WHITE, DENY, STONE, GOLD = ('minecraft:white_concrete', 'minecraft:deny',
                            'minecraft:stone', 'minecraft:gold_block')


def ring_cells(extra=None):
    """区块 (0,0) 的 sy=-4：y=-64 石头地板，y=-62 deny + y=-61 白混凝土 围成 2..7 的方框"""
    c = {}
    for x in range(16):
        for z in range(16):
            c[(x, 0, z)] = STONE
    for x in range(2, 8):
        for z in range(2, 8):
            if x in (2, 7) or z in (2, 7):
                c[(x, 3, z)] = WHITE
                c[(x, 2, z)] = DENY
    c.update(extra or {})
    return c


INTERIOR = {(x, z) for x in range(3, 7) for z in range(3, 7)}
K = WV.subchunk_key(0, 0, -4)


def grid(v):
    return MD._grid(v)


def at(v, x, y_in_sub, z):
    return grid(v)[(x << 8) | (z << 4) | y_in_sub]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='mcw_')
        DF.STATE_DIR = os.path.join(self.tmp, 'state')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def world(self, name, ldb, log_number=9, encrypt=False, stale=(), slack=0):
        return S.build_world(os.path.join(self.tmp, name, 'db'), ldb, log_number, encrypt, stale, slack)


# ---------------------------------------------------------------- 问题 3：读库口径
class TestWorldView(Base):
    def test_latest_version_wins_and_stale_file_ignored(self):
        old = S.subchunk(-4, ring_cells())
        new = S.subchunk(-4, ring_cells({(10, 5, 10): GOLD}))
        db = self.world('w', {5: (1, [(K, 10, 1, old)]), 7: (0, [(K, 50, 1, new)])},
                        stale=[(3, [(K, 99, 1, old)])])     # 过期文件里的 seq 再大也不算
        v = WV.WorldView(db)
        self.assertEqual(v.get(K), new)
        self.assertEqual(v.seq_of(K), 50)
        self.assertTrue(any('过期' in w for w in v.warnings))

    def test_encrypted_world_reads_the_same(self):
        new = S.subchunk(-4, ring_cells())
        plain = self.world('p', {5: (0, [(K, 5, 1, new)])})
        enc = self.world('e', {5: (0, [(K, 5, 1, new)])}, encrypt=True)
        self.assertEqual(WV.WorldView(plain).get(K), WV.WorldView(enc).get(K))

    def test_tombstone_in_wal_deletes_key(self):
        db = self.world('w', {5: (0, [(K, 5, 1, S.subchunk(-4))])})
        WW.append_batch(db, [(K, None)], log=lambda m: None)
        self.assertIsNone(WV.WorldView(db).get(K))
        self.assertNotIn((0, 0), MD.subs(db))

    def test_chunk_key_parser_rejects_string_keys(self):
        for s in (b'Overworld', b'scoreboard', b'~local_player', b'BiomeData', b'mobevents'):
            self.assertIsNone(WV.parse_chunk_key(s), s)
        self.assertEqual(WV.parse_chunk_key(WV.subchunk_key(-3, 7, -4))[:5], (-3, 7, 0, 0x2f, -4))
        self.assertEqual(WV.parse_chunk_key(WV.subchunk_key(1, 2, 3, dim=1))[2], 1)

    def test_mapdata_cache_sees_wal_writes(self):
        db = self.world('w', {5: (0, [(K, 5, 1, S.subchunk(-4, ring_cells()))])})
        before = MD.subs(db)[(0, 0)][-4]
        newv = S.subchunk(-4, ring_cells({(1, 1, 1): GOLD}))
        WW.append_batch(db, [(K, newv)], log=lambda m: None)
        self.assertNotEqual(before, MD.subs(db)[(0, 0)][-4])     # 旧版 _sig 只看 .ldb，这里会拿到旧缓存
        self.assertEqual(MD.subs(db)[(0, 0)][-4], newv)


# ---------------------------------------------------------------- 问题 4：WAL 追加
class TestWalWrite(Base):
    def _fill_log(self, db, body_len, encrypt):
        log = WV.WorldView(db).current_log
        raw = bytearray()
        # 用一条大记录把正文撑到指定长度附近（刚好跨块边界前 8 字节）
        payload_len = body_len - 7
        payload = WW.encode_batch(1000, [(b'pad', b'x' * (payload_len - 12 - 1 - 1 - 3 - 3))])
        blob, off = WW.frame_record(payload, 0)
        raw += blob
        data = bytes(raw)
        if encrypt:
            data = WV.MAGICS[0] + bytes(c ^ WV.KEY[i & 7] for i, c in enumerate(data))
        open(log, 'wb').write(data)
        return log

    def test_batch_is_atomic_and_verified(self):
        db = self.world('w', {5: (0, [(K, 5, 1, S.subchunk(-4))])})
        ops = [(WV.subchunk_key(i, 0, -4), S.subchunk(-4, {(0, 0, 0): GOLD})) for i in range(50)]
        seq = WW.append_batch(db, ops, log=lambda m: None)
        v = WV.WorldView(db)
        self.assertEqual(v.bad_log_records, 0)
        self.assertEqual([v.seq_of(k) for k, _ in ops], list(range(seq, seq + 50)))

    def test_encrypted_log_block_offset(self):
        """加密 log：块偏移必须按正文（去掉 4 字节魔数）计算"""
        for encrypt in (False, True):
            db = self.world('w%d' % encrypt, {5: (0, [(K, 5, 1, S.subchunk(-4))])})
            self._fill_log(db, WV.BS - 8, encrypt)
            big = S.subchunk(-4, {(x, 0, z): GOLD for x in range(16) for z in range(16)})
            WW.append_batch(db, [(K, big)], log=lambda m: None)
            v = WV.WorldView(db)
            self.assertEqual(v.bad_log_records, 0)
            self.assertEqual(v.get(K), big)

    @unittest.skipUnless(OLD, '设置 OLD_REPO 才跑旧版对照')
    def test_OLD_encrypted_log_offset_corrupts(self):
        db = self.world('w', {5: (0, [(K, 5, 1, S.subchunk(-4))])})
        log = self._fill_log(db, WV.BS - 8, True)
        big = S.subchunk(-4, {(x, 0, z): GOLD for x in range(16) for z in range(16)})
        code = ('import sys; sys.path.insert(0, %r); import fb_inject as FB; '
                'FB.append_wal(%r, %r, %r, 2000)' % (OLD, log, K, big))
        subprocess.run([sys.executable, '-c', code], check=True)
        v = WV.WorldView(db)
        print('\n  [旧版] 加密 log 追加后：坏记录 %d 条，读到的值是否为新值：%s'
              % (v.bad_log_records, v.get(K) == big))
        self.assertNotEqual(v.get(K), big)


# ---------------------------------------------------------------- 问题 2：填 deny 用了旧版本
class TestDenyFill(Base):
    def _world_with_wal_newest(self):
        """.ldb 里是旧版本；玩家后来放的金块只在 WAL 里（游戏关了但还没压缩，非常常见）"""
        old = S.subchunk(-4, ring_cells())
        db = self.world('w', {5: (1, [(K, 10, 1, old)])})
        newest = S.subchunk(-4, ring_cells({(10, 5, 10): GOLD}))
        WW.append_batch(db, [(K, newest)], log=lambda m: None)
        return db

    def _check_filled_and_gold(self, db):
        v = WV.WorldView(db).get(K)
        filled = all(at(v, x, 0, z) == DENY for x, z in INTERIOR)
        gold = at(v, 10, 5, 10) == GOLD
        return filled, gold

    def test_fill_keeps_newest_wal_data(self):
        db = self._world_with_wal_newest()
        DF.main(['--db', db, '--world', 't'])
        self.assertEqual(self._check_filled_and_gold(db), (True, True))

    def test_fill_uses_latest_of_duplicate_ldb_versions(self):
        old = S.subchunk(-4, ring_cells())
        new = S.subchunk(-4, ring_cells({(10, 5, 10): GOLD}))
        db = self.world('w', {5: (1, [(K, 10, 1, old)]), 7: (0, [(K, 50, 1, new)])})
        DF.main(['--db', db, '--world', 't'])
        self.assertEqual(self._check_filled_and_gold(db), (True, True))

    def test_second_run_skips_and_reports_damage(self):
        db = self._world_with_wal_newest()
        DF.main(['--db', db, '--world', 't'])
        st = json.load(open(DF.state_path('t'), encoding='utf-8'))
        self.assertEqual(len(st), 1)
        # 模拟"填好的 deny 被别的操作抹掉"：写回没填的版本
        WW.append_batch(db, [(K, S.subchunk(-4, ring_cells()))], log=lambda m: None)
        DF.main(['--db', db, '--world', 't'])           # 默认不补，只报警
        self.assertEqual(self._check_filled_and_gold(db)[0], False)
        DF.main(['--db', db, '--world', 't', '--all'])  # --all 补齐
        self.assertEqual(self._check_filled_and_gold(db)[0], True)

    @unittest.skipUnless(OLD, '设置 OLD_REPO 才跑旧版对照')
    def test_OLD_fill_overwrites_wal_data(self):
        db = self._world_with_wal_newest()
        shutil.rmtree(os.path.join(OLD, 'panel', 'state'), ignore_errors=True)
        out = subprocess.run([sys.executable, os.path.join(OLD, 'deny_fill_wal2.py'),
                              '--plain', db, '--db', db], cwd=OLD, capture_output=True,
                             text=True, encoding='utf-8')
        filled, gold = self._check_filled_and_gold(db)
        print('\n  [旧版] 填 deny 后：内部已填=%s，WAL 里的金块还在=%s' % (filled, gold))
        self.assertFalse(gold)

    @unittest.skipUnless(OLD, '设置 OLD_REPO 才跑旧版对照')
    def test_OLD_fill_duplicate_versions(self):
        """同一子区块在两个 .ldb 里各有一版：旧版生成 2 条改动，谁最后生效取决于 listdir 顺序"""
        old = S.subchunk(-4, ring_cells())
        new = S.subchunk(-4, ring_cells({(10, 5, 10): GOLD}))
        res = {}
        for rev in (False, True):
            db = self.world('w%d' % rev, {5: (1, [(K, 10, 1, old)]), 7: (0, [(K, 50, 1, new)])})
            shutil.rmtree(os.path.join(OLD, 'panel', 'state'), ignore_errors=True)
            code = ('import os, sys, runpy; _l = os.listdir; '
                    'os.listdir = lambda p=".": sorted(_l(p), reverse=%r); '
                    'sys.argv = ["x", "--plain", %r, "--db", %r]; '
                    'runpy.run_path(%r, run_name="__main__")'
                    % (rev, db, db, os.path.join(OLD, 'deny_fill_wal2.py')))
            out = subprocess.run([sys.executable, '-c', code], cwd=OLD, capture_output=True,
                                 text=True, encoding='utf-8')
            line = [l for l in out.stdout.splitlines() if l.startswith('涉及子区块')]
            res[rev] = (line[0] if line else out.stderr[-200:], self._check_filled_and_gold(db))
        for rev, (line, (filled, gold)) in res.items():
            print('\n  [旧版] listdir %s：%s → 已填=%s 金块还在=%s'
                  % ('倒序' if rev else '正序', line, filled, gold))
        self.assertIn(False, [fg[1] for _, (_, fg) in res.items()])


# ---------------------------------------------------------------- 问题 1：白圈还原删 WAL
class TestRingRestore(Base):
    def _worlds(self):
        K2 = WV.subchunk_key(5, 5, -4)
        backup_v = S.subchunk(-4, ring_cells({(4, 6, 4): GOLD}))     # 备份里圈内有金块
        cur_v = S.subchunk(-4, ring_cells({(4, 6, 4): STONE}))       # 现在被改成了石头
        src = self.world('backup', {5: (0, [(K, 5, 1, backup_v), (K2, 5, 1, S.subchunk(-4))])}, slack=8192)
        cur = self.world('cur', {5: (0, [(K, 5, 1, cur_v), (K2, 5, 1, S.subchunk(-4))])}, slack=8192)
        # 别处的改动只在 WAL 里（例如之前 WAL 方式填的 deny、玩家最近的建造）
        far = S.subchunk(-4, {(0, 0, 0): DENY})
        WW.append_batch(cur, [(K2, far)], log=lambda m: None)
        return cur, src, K2, far

    def test_restore_keeps_other_wal_data(self):
        cur, src, K2, far = self._worlds()
        L = RF.locate(cur, 4, 4)
        self.assertEqual(L['cells'], INTERIOR)
        st = RF.apply(cur, src, L['cells'])
        v = WV.WorldView(cur)
        self.assertEqual(at(v.get(K), 4, 6, 4), GOLD)       # 圈内还原了
        self.assertEqual(v.get(K2), far)                     # 圈外 WAL 里的数据还在
        self.assertTrue(any(f.endswith('.log') for f in os.listdir(cur)))
        self.assertEqual(st['subs'], 1)

    @unittest.skipUnless(OLD, '设置 OLD_REPO 才跑旧版对照')
    def test_OLD_restore_deletes_wal(self):
        cur, src, K2, far = self._worlds()
        cells = sorted(RF.locate(cur, 4, 4)['cells'])
        code = ('import sys; sys.path[:0] = [%r, %r]; import ringfix as RF; '
                'print(RF.apply(%r, %r, set(map(tuple, %r))))'
                % (OLD, os.path.join(OLD, 'panel'), cur, src, cells))
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        v = WV.WorldView(cur)
        print("\n  [旧版] 白圈还原后：%s；圈外 WAL 里的数据还在=%s"
              % (out.stdout.strip() or out.stderr[-200:], v.get(K2) == far))
        self.assertNotEqual(v.get(K2), far)


# ---------------------------------------------------------------- 问题 6：整块还原
class TestRestoreChunk(Base):
    def test_restore_deletes_extra_keys_and_respects_dim(self):
        be_key = WV.block_entity_key(0, 0)
        nether = WV.subchunk_key(0, 0, -4, dim=1)
        src = self.world('src', {5: (0, [(K, 5, 1, S.subchunk(-4, ring_cells()))])})
        cur = self.world('cur', {5: (0, [(K, 5, 1, S.subchunk(-4)),
                                          (be_key, 5, 1, S.block_entity(1, -60, 1)),
                                          (nether, 5, 1, S.subchunk(-4, {(0, 0, 0): GOLD}))])})
        RCF.main(['--src', src, '--db', cur, '--chunks', '0,0'])
        v = WV.WorldView(cur)
        self.assertEqual(v.get(K), WV.WorldView(src).get(K))
        self.assertIsNone(v.get(be_key))                 # 备份里没有的方块实体被删掉
        self.assertIsNotNone(v.get(nether))              # 其他维度同坐标不受影响


# ---------------------------------------------------------------- 问题 8：成片迁移
class TestMove(Base):
    def test_single_block_subchunk_is_masked(self):
        solid = S.subchunk(-4, fill=STONE)                        # bits=0，整块石头
        out = MV.mask_sub(solid, 0, 0, (0, -64, 0, 7, -49, 15))   # 只要 x 0..7
        g = grid(out)
        self.assertEqual(g[(3 << 8) | (3 << 4)], STONE)
        self.assertEqual(g[(12 << 8) | (3 << 4)], 'minecraft:air')  # 旧版这里还是石头

    def test_move_writes_latest_version_to_target_dim(self):
        old = S.subchunk(-4, ring_cells())
        new = S.subchunk(-4, ring_cells({(10, 5, 10): GOLD}))
        db = self.world('w', {5: (1, [(K, 10, 1, old)]), 7: (0, [(K, 50, 1, new)])})
        MV.main([db, '--box', '0,-64,0,15,-49,15', '--offset', '640,0,0', '--dim', '5', '--apply'])
        tgt = WV.WorldView(db).get(WV.subchunk_key(40, 0, -4, dim=5))
        self.assertEqual(at(tgt, 10, 5, 10), GOLD)


if __name__ == '__main__':
    unittest.main(verbosity=2)
