# 修复说明（分支 `fix/wal-consistency`）

行号指原始提交 `b04db9a` 里的位置。每个问题都有对应的回归测试：

```bash
python -m unittest tests.test_fixes -v                       # 新代码：14 个通过，4 个旧版对照跳过
OLD_REPO=<旧版代码目录> python -m unittest tests.test_fixes -v   # 18 个全跑：额外在同一测试世界上跑旧代码，复现旧 bug
```

测试世界是 `tests/synth.py` 按 LevelDB / Bedrock 格式手工拼出来的（.ldb + MANIFEST + CURRENT + .log，可选网易加密），不需要游戏，也不需要真实存档。

在测试世界上跑旧代码，得到的结果是：

| 场景 | 旧代码结果 |
|---|---|
| 白圈还原 | `wal_removed: 1`，圈外只存在于 WAL 里的数据被清掉 |
| 填 deny，玩家的最新建造只在 WAL 里 | 圈内填好了，但 WAL 里的金块被覆盖没了 |
| 填 deny，同一子区块在两个 .ldb 里各有一版 | 生成 2 条改动；listdir 倒序时金块丢失 |
| 往加密 log 追加 | 产生 2 条 CRC 坏记录，新值读不到 |

---

## 问题 1：白圈还原删掉所有 WAL，把别处的数据一起抹掉

**现象**：做过白圈还原后，之前用 WAL 方式填好的 deny、玩家最近的建造"自己消失了"。

**原因**：`.log` 存的是**全世界**还没压缩进 `.ldb` 的改动，不只是这一个圈的。旧版先原位改写 `.ldb`，再把 `.log` 全部删掉（注释里写的是"防回放覆盖"）。可是填 deny、整块还原写的都是 WAL，所以这些改动会被一起删掉。另外，旧版判断"现在是什么样"时只读 `.ldb`，算出来的底稿本身也可能是旧的。

还有一个附带问题：旧版"等长原位改写"在数据块重新压缩后变大时，会直接报"文件放不下"失败。

**位置**
- `panel/ringfix.py:230` 原位改写 `.ldb`，`:241` `os.remove(...)` 删除所有 `.log`
- `panel/server.py:706-755` `ring_job`：解密 → 改写 → 加密 → 删掉整个 `db` 再拷回（`:742`）

**修法**：从现库和备份库中读出这个圈涉及的区块（读法见问题 3），算出差异，作为**一个** WriteBatch 追加进当前 `.log`。不改 `.ldb`，不改 MANIFEST，不删任何文件。

```python
# panel/ringfix.py
def apply(cur, src, cells, log=None):
    ops, nsub, nbe = plan(cur, src, cells)        # [(key, value 或 None)]
    if not ops:
        return {'subs': 0, 'bes': 0, 'seq': None}
    seq = WW.append_batch(cur, ops, log=log)      # 一个 batch，写完自动读回校验
    return {'subs': nsub, 'bes': nbe, 'seq': seq}

def plan(cur, src, cells):
    chunks = set((x // 16, z // 16) for (x, z) in cells)
    cv_view = _ring_view(cur, chunks)             # 现库：最新版本，含 WAL
    sv_view = _ring_view(src, chunks)             # 备份：同上，加密/明文都行
    ...
    if cv is None:                                # 现库没有这个子区块、备份里有：
        cv = <全空气子区块>                         # 旧版直接 continue，漏还原
    ...
    ops.append((bk, b''.join(seen) if seen else None))   # 方块实体清空时删除这个键
```

`server.ring_job` 相应改成五步：检查环境 → 定位白圈 → `backup_db()` 整库备份 → `RF.apply` → 读回比对。

**测试**：`TestRingRestore.test_restore_keeps_other_wal_data`（新代码），`test_OLD_restore_deletes_wal`（复现旧 bug）。

---

## 问题 2：填 deny 用旧版本覆盖新版本

**现象**：填完 deny 后，圈附近玩家刚放的方块不见了，而且不是每次都发生。

**原因**：有两个原因叠在一起。
1. **只读 `.ldb`，不看 WAL。** 游戏关闭时，最近的改动经常还在 `.log` 里，没被压缩进 `.ldb`。旧版用 `.ldb` 里的旧版本做底稿算出新值，又用更大的 seq 写回去，玩家留在 WAL 里的改动就被覆盖了。这种情况是**必然**会发生的。
2. **不按 seq 去重。** 同一个键在 LevelDB 里可以同时存在于好几个 `.ldb` 中（不同层级各有一份新旧版本）。旧版遍历所有文件，每找到一个版本就生成一条改动，于是同一个子区块会被追加好几次，最后生效的那次取决于 `os.listdir` 的顺序。

`restore_chunk_full.py` 和 `panel/move_dm5.py` 也有同样的毛病。

**位置**
- `deny_fill_wal2.py:28-50` `scan()`：遍历所有 `.ldb`，所有版本的格子都合并进集合
- `deny_fill_wal2.py:154-170`：每个版本各算一个 `nv`，全部加进 `changes`
- `restore_chunk_full.py:33-41`、`panel/move_dm5.py` `main()`：同样不去重、不读 WAL

**修法**：通过 `WorldView` 读库，每个键只会拿到唯一的最新值。

```python
# deny_fill_wal2.py
view = load_view(dbdir, y_wall, y_fill)          # 只加载需要的子区块；含 WAL、按 seq 取最新
W, D = scan(view, y_wall, y_fill)
...
ops = []
for (cx, cz), cl in sorted(by_chunk.items()):
    uk = WV.subchunk_key(cx, cz, sy)
    v = view.get(uk)                              # 唯一的、最新的版本
    if v is None:
        absent.append((cx, cz)); continue
    nv = R.fill_layer(v, deny_entry, cl)
    if nv != v:
        ops.append((uk, nv))
WW.append_batch(dbdir, ops)                       # 一个 batch
_save_state(sp, done, new_records)                # 写入并校验成功后才记账
```

**测试**：`TestDenyFill.test_fill_keeps_newest_wal_data`、`test_fill_uses_latest_of_duplicate_ldb_versions`；旧 bug 复现：`test_OLD_fill_overwrites_wal_data`、`test_OLD_fill_duplicate_versions`。

---

## 问题 3：读库没有统一入口，每个功能看到的世界不一样

**现象**：3D 预览、全景图、容器扫描、填 deny 对同一个位置给出的结果不一致；填完 deny 后，面板上一直显示"没填"。

**原因**：五六个地方各自实现了一遍"读出某个键现在的值"，规则各不相同：

| 原始位置 | 合并 WAL | 按 seq 取最新 | 删除标记 | 过期 .ldb |
|---|---|---|---|---|
| `mapdata.subs()` `:89` | ✗ | ✓ | ✗ | 会读 |
| `mapdata.be_index()` `:418` / `entity_index()` | ✓ | ✓ | 部分 | 会读 |
| `deny_fill_wal2.scan()` | ✗ | ✗ | ✗ | 会读 |
| `server.scan_marks()` / `audit_deny()` | ✗ | ✗ | ✗ | 会读 |

此外还有两个具体 bug：
- `mapdata._sig()` `:80` 只根据 `.ldb` 计算缓存签名。WAL 写入后签名不变，面板就一直使用旧缓存。
- `mapdata.block_entities()` `:488` 用 `(cx, cz)` 去查一个以 `(dim, cx, cz)` 为键的字典，结果永远是空列表。

**修法**：新增 `worldview.py`，作为唯一的读库入口，规则与 LevelDB 本身一致：

```python
view = WorldView(dbdir, key_filter=WV.is_subchunk_key)   # 加密/明文都能直接读
v    = view.get(WV.subchunk_key(cx, cz, sy))              # None = 不存在或已删除
```

1. 读 `CURRENT` → MANIFEST，只读 MANIFEST 里登记为存活的 `.ldb`。目录里残留的过期文件不读，并给出警告。
2. 只回放 MANIFEST 认可的 `.log`（编号 >= `log_number`，或者等于 `prev_log_number`）。
3. 同一个 user key 取 seq 最大的版本。如果这个版本是删除标记，就视为键不存在。
4. 解析 WAL 时校验 CRC，坏记录丢弃并计数。
5. `max_seq` 统计全库（不受 `key_filter` 影响），并且与 MANIFEST 的 `last_sequence` 取最大值。
6. MANIFEST 解析失败时，退回读目录里的全部文件，并在 `warnings` 里说明。

`mapdata.subs / be_index / entity_index`、`migrate.sub_index / be_index`、`server.audit_deny` 全部改为通过它读取。`_sig()` 改为 `WV.signature()`，`.ldb`、`.log`、`MANIFEST`、`CURRENT` 任何一个变化都会让缓存失效。

**测试**：`TestWorldView` 全部 5 个。

---

## 问题 4：WAL 追加不统一、不原子，加密 log 偏移算错

**原因与位置**
- **选哪个 log 的规则不统一**：`fb_inject.py:154` 按修改时间选，`deny_fill_wal2.py:179` 和 `restore_chunk_full.py:49` 按文件名选。如果选中的 log 不在游戏回放的范围内，写进去的内容就会被丢弃。
- **一个键一个 batch**：`deny_fill_wal2.py:187` 在循环里逐条调用 `append_wal`。中途出错就会留下"改了一半"的世界。
- **加密 log 的块偏移算错**：`fb_inject.py:72` 写的是 `pos = size % BS`。LevelDB 的 32KB 分块是相对**正文**计算的，网易加密文件前面多了 4 字节魔数，应该是 `(size - 4) % BS`。XOR 的相位（`:101`）算对了，块偏移却没跟着减去这 4 字节。测试里旧代码追加后产生了 2 条坏记录。目前不确定网易版的 `.log` 是否加密（`server.is_enc` 认为不加密），所以这个 bug 只在 log 加密时才会触发。
- 写完没有 `fsync`，也没有确认"读回来的生效值就是刚写的值"。

**修法**：新增 `wal_write.py`，作为唯一的写库入口。

```python
def append_batch(dbdir, ops, view=None, log=print):
    keys = [k for k, _ in ops]
    if len(set(keys)) != len(keys):
        raise WalWriteError('同一个 batch 里有重复键，说明上游没去重')
    view = view or WV.WorldView(dbdir, key_filter=lambda uk: uk in set(keys))
    logpath = view.current_log                     # 按 MANIFEST：编号最大的存活 log
    seq = view.max_seq + 1
    payload = encode_batch(seq, ops)               # 所有改动一个 WriteBatch
    size = os.path.getsize(logpath)
    enc = open(logpath, 'rb').read(4) in WV.MAGICS
    body_len = size - 4 if enc else size           # ← 块偏移相对正文
    blob, _ = frame_record(payload, body_len % BS) # 与 LevelDB log::Writer 相同的切片规则
    if enc:
        blob = _xor(blob, body_len)
    with open(logpath, 'ab') as f:
        f.write(blob); f.flush(); os.fsync(f.fileno())
    verify(dbdir, ops, seq)                        # 重新读库：每个键生效的 seq 和值都必须对得上
    return seq
```

**测试**：`TestWalWrite` 全部 3 个，其中包括在块边界前 8 字节、明文和加密两种 log 上追加。

---

## 问题 5：填 deny 的状态记录全局共用，数据受损时看不出来

**原因与位置**
- `deny_fill_wal2.py:25` 中 `STATE = .../deny_filled.json` 是所有世界共用的。两个世界里如果有坐标相同的白圈，第二个世界会被误判为"已填"而跳过。
- `:126` 只要记录里有，就直接跳过。如果 deny 后来被问题 1 抹掉了，它会永远不再补，而且没有任何提示。
- `server.py:404` 的明文副本有 45 秒冷却，`:477` 又把这份副本交给填充脚本，所以连续操作时读到的可能是旧副本。

**修法**
```python
def state_path(world_id):
    return os.path.join(STATE_DIR, 'deny_filled_%s.json' % world_id)
...
if key in done and not a['all']:
    damaged.append((key, len(inner), len(missing)))   # 记录说填过，现在却缺格子
...
print('警告：%s 记录为已填，但现在缺 %d/%d 格；加 --all 可重新补齐' % ...)
```
填充脚本现在直接读现库（`WorldView` 能处理加密），不再使用明文副本。状态文件只在写入并校验成功后才更新，并且用"先写临时文件再 `os.replace`"的方式保存。

**测试**：`test_second_run_skips_and_reports_damage`。

---

## 问题 6：整块还原会误伤其他维度，也不删多余的键

**位置**：`restore_chunk_full.py:37-40`。只要键长度 >= 9，就把前 8 字节当作坐标来解析，所以：
- 其他维度同坐标的区块也会被一起"还原"；
- 现库有、备份里没有的键（比如后来放的箱子对应的方块实体）会保留下来，还原得不完整。

**修法**
```python
def plan(src, dbdir, want, dim=0):
    sv = chunk_view(src, want, dim)      # parse_chunk_key 严格识别区块键 + 按维度过滤
    cv = chunk_view(dbdir, want, dim)
    ops, src_keys = [], set()
    for uk, v in sv.items():
        src_keys.add(uk)
        if cv.get(uk) != v:
            ops.append((uk, v))
    for uk, _ in cv.items():
        if uk not in src_keys:
            ops.append((uk, None))       # 备份里没有 → 删除
    return ops
```
限制：新版存档里的实体存放在 `actorprefix…` 和 `digp…` 键下，不属于区块键，整块还原不会处理它们。

**测试**：`TestRestoreChunk`。

---

## 问题 7：仓库里缺文件，克隆下来部分功能跑不起来

| 缺的文件 | 引用位置 | 影响 |
|---|---|---|
| `structlib.py` | `server.py:966, 977` | 结构保存、结构库 |
| `man_fix.py` | `panel/move_dm5.py:14` | 成片迁移（已改为不再依赖它，见问题 8） |
| `panel/colors_raw.json` | `panel/colors.py:10` | 全景图、3D 预览、缩略图：`colors.py` 一导入就失败 |
| `panel/terrain_texture.json` | `panel/textures.py:47` | 3D 预览的贴图 |

**修法**：这几个文件只能由你从本机补交到仓库，代码层面没法替代。我在 `server.py` 里加了 `_selfcheck()`：启动时逐个检查并打印缺了什么、会影响哪个功能，免得要等点到对应按钮报 500 才发现。

---

## 问题 8：成片迁移（`panel/move_dm5.py`）

**原因与位置**
- `:14` 依赖不在仓库里的 `man_fix.py`，根本跑不起来。
- `:16-19` 范围、偏移、目标维度都写死在文件顶部。
- 读源数据时不去重、不读 WAL（同问题 2）。
- `:255` 新建 `.ldb`，`:271` 追加 MANIFEST，违背了 README 里自己定的安全原则。
- `:111` 单一方块的子区块（bits=0）直接整块返回，范围外的部分也被搬走了。
- `:136` 位宽只做 `+= 1`，可能出现非法的 7（基岩版只允许 1、2、3、4、5、6、8、16）。

**修法**：改为命令行参数 `--box X0,Y0,Z0,X1,Y1,Z1 --offset DX,0,DZ --dim 5`。通过 `WorldView` 读取最新数据，结果作为一个 WAL batch 写入。bits=0 的子区块先展开再裁剪；位宽为 7 时改用 8。垂直偏移暂不支持，因为子区块的值内部记录了自己的 sy，换层需要重写数据。

**测试**：`TestMove` 的 2 个测试。

---

## 问题 9：写死的路径和世界名

| 原始位置 | 修法 |
|---|---|
| `server.py:464` `A:/mc_backups` | 改为环境变量 `MC_BACKUP_DIR`，默认 `~/mc_backups`；统一用 `backup_db()`。在 Windows 上，robocopy 返回码 >= 8 才算失败（旧版只把 0-3 当成功） |
| `server.py` 多处 `['feiyu']` / `['moyu']` | 统一改为 `DEFAULT_ID = WORLDS[0]['id']` |
| `server.py:49` `WORLDS[0]` | 列表为空时，带说明退出，提示该设置哪些环境变量 |
| `panel/app.js:5` `'feiyu'` | 默认为空；`/api/worlds` 返回后，如果记住的世界不在列表里，就退回第一个 |
| `panel/map3d.js:6` `'moyu'` | 优先用 URL 的 `?world=`，其次用面板里选过的世界；`app.js` 打开 3D 页时带上 `world` 参数 |

---

## 问题 10：旧代码路径

`server.run_deny_old`、`scan_marks`、`sub_map`、`check_sst`、`encrypt_dir` 现在已经没有任何调用方，已删除，需要时可以从 git 历史找回。`sst_rewrite2.rewrite_file` 和 `sst_write.rewrite` 也不再被调用，留着只是为了不影响你手头的其他脚本，可以考虑删掉。

---

## 问题 11：Sandboxie（需要你在本机确认）

`sst_rewrite2.py` 的注释说明游戏跑在 Sandboxie 里。沙盒会把游戏的写入重定向到沙盒目录，这时你的工具改的"真实目录"可能根本不是游戏在读的那一份。新增的只读诊断脚本：

```bash
python sandbox_check.py --real <真实世界目录> --box <沙盒里同一个世界的目录>
```

它会列出只在一边存在的文件、内容不同的文件，以及两边各自的最大 seq（更大的那份更新）。如果沙盒那份更新，就把 `MC_WORLDS_REAL` 指向沙盒里的 `minecraftWorlds`。**不要为了"统一"去清空沙盒**，那里可能有真实目录里没有的最新进度。

---

## 尚未验证的部分

- 所有测试都跑在合成世界上，还没有在真实游戏里打开验证。第一次使用时，建议先在一个**复制出来的世界**上依次做：填 deny → 进游戏 → 退出 → 再跑一次（应该提示全部跳过），并确认游戏压缩之后数据还在。
- MANIFEST 解析按标准 LevelDB 的 VersionEdit 格式实现。如果 Mojang 或网易的版本有额外字段，`WorldView` 会在 `warnings` 里报告"MANIFEST 读取失败"，并退回读取全部文件，不会静默出错。
- 读写都是纯 Python 实现。大世界上会比较慢（和旧版相同量级）；装上 `pip install crc32c` 可以加快 CRC 计算。
