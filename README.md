# BA Analyzer

《Broken Arrow》本地单局复盘工具。导入回放并选择玩家后，可从关键时刻进入地图、交战事件、开局轨迹和协同状态。当前版本为 v0.1 发布候选，涵盖 v0.1a 至 v0.1c。

## 启动和导入

- Windows 安装 Python 3.10+ 后双击 `start.bat`。运行时会发现并导入本机《Broken Arrow》回放目录中新写完的回放，也可把回放拖到批处理文件上。
- Linux／macOS 使用 `./start.sh`。可用 `--replay path/to.replay.zip` 在现有库中追加指定回放，或用 `--no-browser` 只启动服务。
- 在 `http://127.0.0.1:8000` 打开战报。页面支持批量选择或拖入 `.replay.zip`，逐个显示分析进度，并可按玩家、单位型号或常见中文简称筛选，在时间轴添加书签和备注，并导出游戏内复核所需的时间码。
- 空库首次启动使用随仓库提供的 5v5 样本。依赖安装在 `.deps/`，分析缓存在 SQLite。书签、点评和上次选择的玩家保存在当前浏览器中。

## 功能

- **回放与时间轴**读取本地 ZIP 或按公开比赛 ID 下载回放。以回放阶段事件校准开战零点，展示战损、占点与单位位置。支持 0.5×～32× 倍速播放。
- **地图交互与图例**支持 1×～8× 滚轮/按钮缩放、拖动平移和全图复位；单位按职责使用圆点、方形、三角形等图标，Alpha 使用冷色系、Bravo 使用暖色系，每队 5 名玩家各有一种独立颜色（共 10 色）；地图下方图例说明玩家色块、形状和标记，悬浮单位可查看型号与玩家。书签和重点时刻跳转会定位并放大地图。
- **开局与抢点**展示开局 GhostRoot 序列、实际单位关联、制空前两分钟交换和首次入区时间。路线面板可复核实际轨迹，路网估算使用单独机动的静态速度参数。
- **交战与经济**按事件分组，查看时间顺序、射击来源及伤害证据。单位表分别显示出兵投入、返还、补给、伤害估算和击毁价值。
- **生存与协同**按单位职责查看生命周期和短时零伤害阵亡。2.5D 地形与单位轨迹用于估算装甲伴随、防空与侦察风险窗口。
- **版本与证据**记录回放哈希、客户端、解析器、分析版本、资源指纹和诊断参数。无法确认的字段降级为缺失或估算。

## 命令行

```bash
python3 -m ba_analyzer assets NuclearLenin --heights
python3 -m ba_analyzer import samples/fight_10348003.replay.zip --tactics
python3 -m ba_analyzer inspect samples/fight_10348003.replay.zip --stream --json
python3 -m ba_analyzer download 10348003 --output-dir samples
python3 -m ba_analyzer prepare --replay a.replay.zip --replay b.replay.zip
python3 -m ba_analyzer serve --open-browser
python3 -m unittest discover -v
node --test tests/js/map_symbols.test.mjs tests/js/map_interactions.test.mjs
```

命令行基础解析只依赖 Python 标准库。Web 与完整地形估算可用 `python3 -m pip install -e '.[web,dev]'`。未缓存的地图可按场景运行 `assets <scene> --heights` 后重新执行 `import --tactics`。已导入的旧版本战报可以通过 `prepare` 逐局更新，前提是原回放仍可读取。

## 分析口径

回放事实、规则推断与模型估算在界面上有各自标签。防空和侦察按地形、射程与可用数据估算，弹药、点亮与锁定等不能确认的状态保留为未知。交战切片是可查看依据的自动分组。短时零伤害阵亡需结合占点、运输、侦察和掩护任务复核。无法直接归因的伤害按显式参数估算，补给以公斤记录，点数折算需要校准。退款缺少逐单位明细时，使用可核对的玩家返还总额按成本分摊。

- [路线图](docs/ARCHITECTURE_AND_ROADMAP.md)
- [实现状态](docs/IMPLEMENTATION_STATUS.md)
- [开发日志](docs/DEVELOPMENT_LOG.md)
- [第二、第三阶段待讨论提议](docs/DEFERRED_PHASE_2_3.md)
- [第三方数据与素材来源](THIRD_PARTY_NOTICES.md)
