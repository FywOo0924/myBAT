# v0.1b 交接记录（历史）

当前验收口径见 [实现状态](IMPLEMENTATION_STATUS.md)。以下保留 v0.1b 中途交接时的记录。

> 生成时间：2026-12-29（UTC+08:00）  
> 用途：主 Agent 中断/换人/换模型时快速恢复现场。完成交接后可删除本文件。  
> 当前阶段：v0.1b 未收尾；`2.2` 单元被 OpenCode Go 用量限制中断。

---

## 一、当前可运行基线

- 工作目录：`/home/bjhm/桌面/myCpp/BA`
- Python：`3.10.12`，核心解析器零第三方依赖。
- Web 依赖：本机无系统 `pip/venv`，隔离在 `.deps/`（已 gitignore）。
- 测试命令：
  ```bash
  PYTHONPATH=.deps python3 -m unittest discover -v
  ```
- **当前全量：116 项，2 项失败**，失败均在未完成的 `tests/test_routing.py`。
- 启动命令：
  ```bash
  ./start.sh --no-browser          # 或 ./start.sh
  ```
- 样本：`samples/fight_10348003.replay.zip`（1.5.0.2，NuclearLenin，10 人，582 单位）。
- 数据库：`data/ba_analyzer.db`，schema **v6**，`integrity_check = ok`。
- 第三方参考与素材：`THIRD_PARTY_NOTICES.md`、`licenses/`。

### 已入库的真实样本基线

| 内容 | 数量 |
| --- | ---: |
| 玩家 / 单位 / 击杀关系 | 10 / 582 / 329 |
| 二进制记录 | 117,053 |
| 语义实体 | 1,522 |
| 原始位置样本 / 压缩入库 | 266,417 / 191,228 |
| 占点事件 | 34 |
| 开火事件 | 8,380 |
| 有效 HP 伤害事件 | 6,139 |
| 状态样本（HP/压制/补给） | 59,021 |
| 开局 GhostRoot 指令 | 82（关联单位 79） |
| 交战切片 / 事件引用 | 482 / 14,656 |
| 单位 ROI 结果 / 直接归因 | 582 / 5,094 |

---

## 二、已完成且已验证

- [x] **2.1 开局谱与流派打标**：`ba_analyzer/analytics/opening.py`，真实 GhostRoot 单位/改装字段，回放同配置成本优先。
- [x] **2.3 制空门票账单**：同文件 `AirTax`；只表达击杀/损失交换，运输机存活不等于乘员或护送成功。
- [x] **3.1 自动交战切片**：`ba_analyzer/analytics/engagements.py`（DeepSeek 实现）+ `combat.py`（主 Agent 集成）。时间/空间网格 + 最大时长 45s，阈值可配置。
- [x] **3.2 估算经济 ROI**：`ba_analyzer/analytics/roi.py`；回放出生 HP 优先、受害者价值封顶、击杀单列不重复计入。
- [x] **语义扩展**：开火、HP/压制/补给状态、GhostRoot 改装 ID；解码跳过计数。
- [x] **SQLite v6**：`analysis_runs`、`opening_summaries`、`opening_purchases`、`engagements`、`engagement_events`、`roi_estimates`；版本只升不降。
- [x] **API/Web 面板**：开局谱/制空、交战账单、ROI 表；交战行可点击跳转时间轴。
- [x] **start.sh**：缺失 tactics 分析时自动用 `--tactics` 回填；已验证可启动并返回 482 场交战。
- [x] **GLM 纯算法独立审查已完成**：确认 8,380 开火、6,139 伤害、82/79 开局关联、482 交战、5,094 归因、补给团队守恒与 ROI 无击杀重复计入。
- [x] `tests/test_engagements.py`（15 项）、`tests/test_v01b_real.py`、`tests/test_web.py` 等。

---

## 三、未完成事项

### 1. `2.2` 路网寻路单元（优先）

**状态：DeepSeek subAgent 被 OpenCode Go 5 小时用量限制中断，未交付最终报告。**

已存在文件：

- `ba_analyzer/terrain/routing.py`（约 26 KB，已实现 BNG2 解码/A* 等主体）
- `tests/test_routing.py`（约 21 KB，21 项测试）

当前失败项（必须修复）：

1. `CoordinateTests.test_scene_nav_roundtrip`
   - `nav_to_scene` 返回 `-380.7999999999993`，断言期望 `-380.8`。
   - 倾向测试用 `assertAlmostEqual`，但需确认浮点转换语义。
2. `RouterTests.test_nearest_node_buckets_radius_and_ties`
   - 期望最近节点 `0`，实际返回 `None`。
   - 需检查空间桶半径/边界/并列选择逻辑。

恢复命令：

```bash
python3 -m unittest tests.test_routing -v
```

> 注意：用量限制不等于工作失败；先检查现有文件、修复失败测试，再决定是否重新召唤同类 subAgent。

### 2. `2.2` 主流程集成（未开始）

已有：

- `ba_analyzer/analytics/mobility.py`：首次进点/首次占点、轨迹距离、停车、末段速度、直线下界和疑似失误标签。
- `ba_analyzer/terrain/navigation_assets.py`：沙盒 `navigation.bin` 与 `map.json` 缓存。
- 已缓存：`assets/maps/navigation/nuclear-lenin/navigation.bin`。
- `python3 -m ba_analyzer assets NuclearLenin` 会缓存导航图。

待做：

- [ ] 将 `routing.Router` 适配为 `mobility.RouteEstimator`，把真实 `nav_eta_s`、`nav_method`、`delay_vs_nav_s` 算出来。
- [ ] 明确坐标系：BAX 场景坐标 `(x, z)` ↔ sandbox 导航坐标 `(x, y)`，转换式为 `nav_y = map_height + scene_z`（需用真实样例复核）。
- [ ] 把 `MobilityAnalysis` 持久化到 SQLite（建议 schema v7；新增/扩展 `mobility_entries`、`objective_timing` 或写入 `analysis_runs` 诊断）。
- [ ] 增加 CLI `--tactics` 的机动输出摘要；确保 `import_tactics` 幂等。
- [ ] 增加 FastAPI 端点（如 `/api/matches/{fight_id}/mobility`）并接入 Web 面板。
- [ ] 更新 `start.sh`：启动前检查 mobility/路网数据，旧库自动回填。
- [ ] 补真实样本基线测试和合成多边形/停车/换点测试。
- [ ] 更新 `docs/DEVELOPMENT_LOG.md`（记录 2.2 中断与风险）。

### 3. GLM 独立测试（最终验收）

- 之前 GLM 只审查纯算法层；以下尚未独立验收：
  - 修复后的 `routing.py` / `mobility.py`；
  - SQLite v6 集成与 `import_tactics`；
  - API/Web 面板与 `start.sh` 自动回填。
- 召唤 GLM-5.3 Max 时使用只读审查、项目零改动；复现脚本放 `/tmp`。

### 4. 文档收尾

- [ ] `docs/ARCHITECTURE_AND_ROADMAP.md`：勾选 `2.1/2.3/3.1/3.2`；`2.2` 保持未勾选直至集成验收。
- [ ] `docs/IMPLEMENTATION_STATUS.md`：更新完成项、测试数量、剩余边界。
- [ ] `README.md`：补充 v0.1b 分析命令、Web 面板说明、`--tactics`。
- [ ] `docs/DEVELOPMENT_LOG.md`：追加 2.2 阶段记录和已知风险。

### 5. v0.1a 遗留（可排在 v0.1b 后）

- [ ] 兵种存活生命周期曲线图（Web 目前只有零输出白给清单）。
- [ ] 其他 Phase 1 未完成项不在 v0.1b 范围：后续开局抢点理论路网完成后补齐 `2.2` 验收。

---

## 四、关键文件索引

| 路径 | 作用 |
| --- | --- |
| `ba_analyzer/parser/semantic.py` | 语义解码：生成/位置/移除/占点/开火/状态/GhostRoot |
| `ba_analyzer/parser/catalog.py` | 静态单位/专精/弹药/HP 上限/部署价 |
| `ba_analyzer/analytics/engagements.py` | 时空聚类交战切片 |
| `ba_analyzer/analytics/opening.py` | 开局谱与制空账单 |
| `ba_analyzer/analytics/combat.py` | 真实事件转切片、目标区、补给分配 |
| `ba_analyzer/analytics/roi.py` | 估算经济 ROI |
| `ba_analyzer/analytics/mobility.py` | 2.2 真实机动指标（待接路由） |
| `ba_analyzer/terrain/maps.py` | BAX 地图底图/高程缓存 |
| `ba_analyzer/terrain/navigation_assets.py` | sandbox 导航图缓存 |
| `ba_analyzer/terrain/routing.py` | **未完成** BNG2 解码与寻路 |
| `ba_analyzer/storage/schema.sql` | SQLite schema v6 |
| `ba_analyzer/storage/repository.py` | 导入/查询/迁移 |
| `ba_analyzer/pipeline.py` | inspect/import 主干 |
| `ba_analyzer/web/api.py` + `static/` | FastAPI + Canvas 战报页面 |
| `start.sh` | 一键启动/自动回填 |
| `samples/fight_10348003.replay.zip` | 真实测试样本 |
| `data/ba_analyzer.db` | 已导入样本数据库 |

---

## 五、恢复后的建议顺序

1. 修复 `routing.py` 两个失败测试，确认 `tests.test_routing` 全绿。
2. 用 `navigation.bin` 对真实样本跑通 `Router.estimate()`，确认坐标和耗时尚可。
3. 接入 `analyze_mobility` → 持久化 → CLI/API/Web → `start.sh`。
4. 跑全量测试，修正文档。
5. 召唤 GLM-5.3 Max 做独立验收；根据发现修复并补回归测试。
6. 收尾 `docs/DEVELOPMENT_LOG.md`，删除本临时清单（或转为正式状态文档）。

---

## 六、约束与坑

- 最多 3 个 Agent；本轮已使用主 Agent、DeepSeek（两次单元）、GLM（一次审查），后续不要并发超过 3 个。
- 不要修改系统 Python；Web 依赖放 `.deps/`。
- 不要把 `GhostRoot` 坐标当真实出生点（已修复为一对一同配置时间关联）。
- 不要把静态 HP 表当唯一真值（回放出生 HP 优先）。
- 不要把 `committed_value` / `lost_value` 直接全 match 求和当总兵力损失（按切片口径）。
- 交战切片 `min_events=2` 丢弃的 192 个碎片已在诊断中，不要静默丢掉证据。
- 不要把补给 kg 直接换算成出兵点数；当前 `supply_points_per_kg=0`，补给覆盖约 41%（54,226.7 / 132,235.4 kg）。
- 不要把 `AirTax` 解释成完整护送成功；运输机存活不等于乘员存活。
- `start.sh` 在缺少 tactics 数据时会自动导入，耗时约 20–30 秒，属于预期行为。
- 项目工作树里已有用户其他目录的 git 变更，不要 `git reset` 或清理无关文件。
