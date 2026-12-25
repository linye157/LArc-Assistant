# LArc Assistant v2

面向 Windows + 雷电模拟器 9 的《闪耀！优俊少女》（简中服）**极速桌面助手与备赛单工作台**。

> 旧版代码（v1）已完整保留在 `legacy/v1` 分支；`main` 为彻底重构后的 v2 架构。

## 核心设计：告别臃肿截图 OCR 与反作弊风险

- **零 `adb screencap`、零落盘 PNG、热路径零 OCR**：直接读取雷电 9 `RenderWindow` 显存帧缓冲（Win32 `PrintWindow` 遮挡后台可用 ~8–12 ms/帧，`BitBlt` 可见 ~1–5 ms/帧），配合后台 Win32 触控消息（<1 ms，不抢占电脑鼠标）与常驻 ADB 管道兜底。
- **不读取游戏进程内存、不触碰 `libtersafe2.so` 反作弊**：100% 合规零封号风险，同时通过纯 NumPy/OpenCV 向量化原语（HSV 适性徽章分级 0.2 ms、进度条像素读取 0.1 ms、dHash 画面指纹 1 ms）将脚本自身开销压到物理极限。
- **防死循环有限状态机（`larc.engine.fsm`）**：每个页面节点强制设置访问次数上限与感知哈希停滞熔断，从框架层根治限时传奇赛 / 限时大赛因活动已完成或版块变化导致的死循环。
- **距离适性优先选人**：日常传奇赛与日常赛事严格按 **距离适性（S > A）> 场地适性 > 评价** 选人，杜绝短距离误选 F 适性角色；日常传奇目标支持全页扫描后选未解锁碎片缺口最小的角色（或优先菱曙）。
- **备赛单、个人账号 Box 与可视化选技一体化**：私有数据统一收口到 `.gitignore` 忽略目录 `local/`，支持一键无损导入旧版 `data/profiles/*.local.json`，在现代 Web 控制台里按赛事/跑法过滤技能、一键分组（核心必买 / 金白兜底 / 余点备选 / 明确禁用），同时保留隔离的可选姬塔配置导出桥接。

## 目录结构

```text
larc/
├── engine/         # 极速抓帧 (PrintWindow/BitBlt/ADB Raw)、后台触控、零 OCR 检测原语、防死循环 FSM
├── core/           # Pydantic 领域模型（账号库/备赛单/技能策略）、静态知识库、local/ 存储、纯决策算法
├── tasks/          # 日常与防死循环活动队列、距离适性优先选人、极速凯旋门执行器
├── integrations/   # 隔离的可选姬塔配置导出桥接（不操控姬塔 UI）
└── server/         # FastAPI + WebSocket 服务端与零构建现代 WebUI (static/)
data/               # 公共脱敏静态知识库与标定模板
local/              # 全部个人私有数据（账号 Box、备赛单、运行日志，整目录 gitignore）
tests/              # 单元测试、防死循环 FSM 测试、策略测试与 FastAPI 接口测试
```

## 快速启动

1. 双击 [start.cmd](start.cmd) 或运行：

```powershell
.venv\Scripts\python.exe -m larc serve
```

浏览器将自动打开 `http://127.0.0.1:8765`，启动时自动将旧版 `data/profiles/*.local.json` 无损导入 `local/plans/`。

2. 命令行实测雷电 9 抓帧速度（只读，不点击游戏）：

```powershell
.venv\Scripts\python.exe -m larc bench --backend printwindow --rounds 20
.venv\Scripts\python.exe -m larc bench --backend bitblt --rounds 20
```

3. 运行完整自动化测试：

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```
