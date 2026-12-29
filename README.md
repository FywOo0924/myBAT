# BA Analyzer

《Broken Arrow》本地深度战术复盘工具。当前处于 **v0.1a 数据主干阶段**：优先建立可验证、可回溯的回放数据管线，而不是重复实现游戏内 3D 回放。

详细规划见 [`docs/ARCHITECTURE_AND_ROADMAP.md`](docs/ARCHITECTURE_AND_ROADMAP.md)，当前进度见 [`docs/IMPLEMENTATION_STATUS.md`](docs/IMPLEMENTATION_STATUS.md)。

## 一键启动

```bash
./start.sh
```

脚本会依次检查 Python 3.10+ 和 Web 依赖、补齐样本回放/静态资源/语义数据库、启动 `http://127.0.0.1:8000` 并尝试打开浏览器。依赖只安装到项目 `.deps/`，不会修改系统 Python；已有缓存和语义数据不会重复导入。

常用选项：

```bash
./start.sh --no-browser          # 只启动服务
./start.sh --port 8080           # 更换端口
./start.sh --skip-setup          # 跳过回放/资源检查
./start.sh --replay path/to.replay.zip
```

如果服务已在运行，脚本会直接复用并打开页面。按 `Ctrl+C` 停止由脚本启动的服务。

## 当前可用能力

- 安全读取本地 `.replay.zip`，不解压到磁盘，支持 CRC 校验和路径安全检查。
- 解析 `manifest / metadata / players / replay_model`，合并玩家、单位生命周期和击杀关系。
- 解码 `session.bin` 外层记录与通用消息头，包括 `0xD6` 特例、未知 protobuf 字段和严格边界检查。
- 解码生成、位置、移除和占点语义事件，保存实体与压缩轨迹。
- 通过实际 `0x00 0x98 / 0x14` 阶段事件校准开战零点，不写死 60 秒。
- 将比赛、10 名玩家、单位生命周期和击杀关系幂等写入 SQLite（WAL）。
- 生成首版单位存活分箱和可配置的“零输出白给”启发式标记。
- 按公开 `fightId` 从固定官方 CDN 下载，校验容器与比赛 ID 后原子落盘。

- 缓存地图、高程和单位/专精字典，提供只读 FastAPI 与本地 HTML/Canvas 战报。
- 在 2D 地图上联动单位位置、近 20 秒阵亡、目标区归属及战损/占点时间轴。

> 开火、HP、补给变化和目标锁定等语义组件仍在后续任务中；兵种存活曲线图也尚未接入。当前 Web 页面是 v0.1a 最小战报，不是完整战术分析产品。

## 环境与运行

核心管线仅使用 Python 标准库，要求 **Python 3.10+**，无需先安装 NumPy/FastAPI。

```bash
# 查看真实样本的 JSON 战报统计
python3 -m ba_analyzer inspect samples/fight_10348003.replay.zip

# 同时解码 session.bin 并校准时间轴
python3 -m ba_analyzer inspect samples/fight_10348003.replay.zip --stream

# 导入 SQLite；重复导入同一 fightId 不会产生重复数据
python3 -m ba_analyzer import samples/fight_10348003.replay.zip \
  --db data/ba_analyzer.db --stream

# 下载公开回放；若文件已存在则只校验，不访问网络
python3 -m ba_analyzer download 10348003 --output-dir samples

# 机器可读输出
python3 -m ba_analyzer inspect samples/fight_10348003.replay.zip --stream --json

# 缓存样本地图、高程与静态单位表
python3 -m ba_analyzer assets NuclearLenin --heights

# 导入地图所需的语义轨迹（约 15 秒）
python3 -m ba_analyzer import samples/fight_10348003.replay.zip \
  --db data/ba_analyzer.db --semantic

# 启动本地战报（需先安装 web extra）
python3 -m ba_analyzer serve --db data/ba_analyzer.db
# 浏览器打开 http://127.0.0.1:8000

# 全部测试（核心测试框架为 unittest，也兼容 pytest）
python3 -m unittest discover -v
```

也可以安装为命令：

```bash
python3 -m pip install -e .
ba-analyzer inspect samples/fight_10348003.replay.zip --stream
```

Web、 terrain/LOS 和聚类依赖被放在可选 extras 中，不是当前核心管线的强制依赖：

```bash
python3 -m pip install -e '.[web,analytics,dev]'
```

当前开发机没有系统 `pip/venv`，因此测试用 Web 依赖隔离在 `.deps/`（已加入 `.gitignore`）。在这台机器上直接运行：

```bash
PYTHONPATH=.deps python3 -m ba_analyzer serve --db data/ba_analyzer.db
PYTHONPATH=.deps python3 -m unittest discover -v
```

第三方协议参考、静态数据与素材来源见 `THIRD_PARTY_NOTICES.md`。

## 真实样本基线

`samples/fight_10348003.replay.zip`：

- 客户端：`1.5.0.2`
- 地图：`NuclearLenin`
- 玩家：10；单位实例：582；击杀关系：329
- 二进制记录：117,053
- 语义实体：1,522；原始位置样本：266,417；压缩入库：191,228；占点事件：34
- 流时间：0–1,880,932 ms
- 观测到的开战零点：59,999 ms
- 校准后流时长：1,820.933 s；赛后时长：1,820.872 s；差值约 61 ms

这些基线由真实样本测试保护。静态单位名称、地图高程和 2D 底图已接入样本；其他地图可用 `assets <scene>` 按需缓存。

## 设计约束

1. 原始回放是事实源，SQLite 存规范化结果，诊断必须能回溯到事件。
2. 明确区分事实统计、规则推断与模型估算。
3. 核心解析/分析层不依赖 Web UI，未来可直接复用 FastAPI JSON 接口。
4. “零输出白给”阈值是可配置启发式，不是官方评价。
5. 当前视野/防空结论不得由物理通视直接推断为游戏内实际点亮。
