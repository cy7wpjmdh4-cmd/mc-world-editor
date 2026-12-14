# MC World Editor（基岩版 / 网易版存档改档工具）

一个本地运行的网页工具，用来读、查、改 **Minecraft 基岩版（含网易版）世界存档** 的 LevelDB 数据库。
不需要进游戏，不需要装 mod，直接对存档文件操作。

> ⚠️ 改档有风险。任何写操作前请先整库备份，并且**确保游戏已完全退出**（工具会检查进程和 `db/LOCK`）。

## 功能

| 功能 | 说明 |
|---|---|
| **填 deny 一条龙** | 按 y=−61 白混凝土围出的白圈，自动算闭环内部，在 y=−64 铺 `deny`。按圈记录，填过的下次自动跳过，只补缺口 |
| **白圈还原** | 给圈内任意一点 → 定位整圈 → 用指定备份覆盖圈内方块与方块实体 |
| **3D 地图预览** | WebGL2 + 真实方块贴图，每块画全部可见面，默认从 y=−64 起 64 层，可拖拽旋转缩放 |
| **结构识别 / 3D 审批** | 扫描成片建筑，3D 预览后人工审批，另存备份库，再整体搬走 |
| **成片迁移** | 只搬方块 + 方块实体（含箱子内容、告示牌、结构方块），支持跨维度 |
| **卡顿寻找** | 全图扫容器（箱子/木桶/箱子矿车…），找"装满"和"套娃"的，可按维度/嵌套筛选 |
| **容器扫描** | 合并 WAL，新放的箱子也能立刻扫到 |

## 安全设计（重点）

这个工具做过的所有写操作，都遵循三条：

1. **所有写操作都是 WAL 增量追加**
   不新建 `.ldb`、不改 `MANIFEST`、**不删 `.log`**。改动打成一个 WriteBatch 追加进当前 `.log`（`wal_write.py`），
   游戏下次打开时原子回放。`.log` 里是全世界还没压缩的改动，删掉它等于丢数据。
2. **所有读操作都经过 `worldview.py`**
   按 MANIFEST 选存活文件、合并 WAL、同一键取 seq 最大的版本、删除标记生效——与游戏看到的完全一致。
   不要再自己遍历 `.ldb`。
3. **写库前后都要验**
   写前 `robocopy /MIR` 备份；写后解密读回、逐格比对。注意：真正的损坏往往在**游戏压缩时**才显形，所以写完要开一次游戏再复查。

## 快速开始

```bash
# 1. 确认游戏已退出
# 2. 启动面板（默认 8787 端口）
python panel/server.py

# 3. 浏览器打开
#    http://127.0.0.1:8787/
```

世界目录默认取 `%APPDATA%/MinecraftPC_Netease_PB/minecraftWorlds`，会自动列出其中带 `db` 的世界。
如果你的路径不同，用环境变量指定：

| 变量 | 作用 |
|---|---|
| `MC_WORLDS_REAL` | 世界根目录（含 `<世界名>/db`） |
| `MC_WORLDS_BOX` | 沙箱/备用世界根目录 |
| `MC_WORLDS_JSON` | 直接给 `[{"id","label","path"}]` 的 JSON |
| `MC_RESOURCE_PACK` | 贴图用的资源包 zip（读取 `textures/blocks/*.png`） |
| `MC_BACKUP_DIR` | 写操作前整库备份的位置（默认 `~/mc_backups`） |

如果游戏跑在 Sandboxie 里，先运行 `python sandbox_check.py --real <真实世界目录> --box <沙盒里的世界目录>`，
确认游戏实际读写的是哪一份 db，再决定 `MC_WORLDS_REAL` 指向哪里。

## 3D 预览

- 渲染：WebGL2，`drawArraysInstanced` 画四边形，每个方块按邻居裁剪，**六个面都按需生成**
- 贴图：从资源包读 16×16 原图，图集 + UV，缺贴图不会用平均色
- 数据：`/api/map3d/vol` 返回 16×16×N 的方块 id 数组，前端按 Y 切片渲染
- 视角：拖动旋转、滚轮缩放、Shift/右键平移；URL 支持 `?x=&z=&y=&dist=&pitch=&yaw=`

## 目录

```
panel/            面板后端 + 前端
  server.py       HTTP 服务与所有 API
  mapdata.py      .ldb/.log 读取、WAL 合并、索引
  map3d.py        3D 数据层（vol / atlas）
  textures.py     资源包贴图读取
  lagscan.py      容器扫描
  move_dm5.py     成片迁移
  index.html      面板界面
  app.js
  map3d.html      3D 预览页
  map3d.js
worldview.py      唯一的读库入口（MANIFEST / WAL / seq / 删除标记 / 网易加密）
wal_write.py      唯一的写库入口（单 batch 追加 + fsync + 读回校验）
sandbox_check.py  诊断：Sandboxie 下游戏实际用的是哪一份 db
tests/            合成测试世界 + 回归测试（python -m unittest tests.test_fixes -v）
FIXES.md          已修问题的原因、位置与修法
chunk_parse.py    LevelDB SST 解析
sst_write.py      SST 构造
sst_rewrite2.py   等长原位改写（含长度断言）
wal_read.py       WAL 解析
fb_perm.py        NBT 编解码
fb_inject.py      WAL 追加写
decrypt_db.py     网易版加密库 → 明文库
deny_fill_wal2.py 填 deny（WAL 版，按白圈跳过已填）
restore_chunk_full.py  按区块整块还原（WAL）
panel/move_dm5.py 成片搬到其他维度（WAL；--box / --offset 参数）
```

## 已知限制

- 只处理基岩版 LevelDB 格式；Java 版存档不适用
- 网易版的 `.ldb/.log` 有异或加密，工具里已处理；基岩国际版直接是明文
- 结构识别靠启发式（相连方块聚类），复杂建筑需要人工审批
- 3D 预览一次只画视野内的区块，远距离会逐块加载

## License

MIT
