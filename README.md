# 凯旋门养成助手

Windows 上运行的《闪耀！优俊少女》简中服局内助手，目前覆盖「逐星之旅 凯旋门计划」。你在游戏中选角色、继承、六张协助卡并开局；助手从育成主界面接手，读取本局编成和数值。成品赛事只影响五维目标、训练权重、事件与技能取舍，局内仍参加剧本规定的赛事。

## 开始或继续

1. 启动雷电 9，在游戏里手动进入凯旋门育成主界面。双击 `start.cmd`。首次启动需要带 Tk 的 Python 3.11/3.12，启动脚本会创建虚拟环境并安装依赖。
2. 在「成品赛事与技能」选择中山大奖赛、凯旋门奖、天王奖（春）等预设。其他赛事可以按名字搜索 BWIKI；查不到或活动有不同赛况时，点「自定义或调整条件」，输入赛场、米数、草地/泥地、方向、季节、天气和场地状态。未指定的条件不会用于启用对应技能。
3. 在「局内养成」选择目标跑法和失败率上限。默认用「ADB 后台」；只有一个在线雷电实例时可以直接连接，多个实例时请先点「查找设备」并选中要用的那个。如果找不到 ADB，可点「选择 adb.exe」并选雷电安装目录中的同名文件，或设置环境变量 `LARC_ADB`。
4. 「核对本局」先显示实际角色、六张协助卡、当前回合五维和训练目标，不消耗回合。需要检查取舍时点「预览回合」；要推进可用「执行一回合」或「连续养成」。暂停后点「续跑」。都可以用按钮或 **F8** 停止。

续跑会核对赛事完整条件、目标跑法、设备、局内编成和回合。停在已识别的中间页面时，也会核对保存的截图。若界面已由你手动改变且无法核实，可回育成主界面重新读取。新开的游戏用「连续养成」创建新记录；本局已结算时不要续跑。默认记录位置是 `verification/sessions/`，每次暂停或完成后可读取对应目录的 `career-decisions.json`。

ADB 通过 Android 截图、触屏点击和滑动操作，不占用 Windows 鼠标，不要求雷电处于前台。它不读取客户端进程内存，也不需要 root。雷电需保持运行，且不应在同一实例里同时手动点击。标定不一致会暂停；「窗口前台」是明确选择后的备用模式，会用 Windows 鼠标。本机雷电 9 实测在助手窗口处于前台时，ADB 成功关闭了游戏菜单，Windows 前台和光标均未变化；后台模式已通过有人工监督的实机结算，尚未验证整局无人值守。单帧 ADB 截图实测通常约 0.6 秒，总耗时还取决于动画、OCR 和训练选项数量。已核实的转场帧会传给下一步复用，避免同一画面立即截两次；涉及训练提交时仍复读。

## 姬塔日志、选技与训练数据接口

在「局内养成」选择 ADB 设备和跑法，再到「成品赛事与技能 → 姬塔日志与选技」。可以只读查看姬塔最近一次训练记录，按当前赛事和跑法预览技能优先级，并在电脑上导出带新增配置的存档副本。助手不会上传存档、启动姬塔或替你开局。日志可能落后于游戏，不会用于自动点击。

命令行的 `--training-map` 可从本机共享内存读取五项训练候选。需要另一个程序按约定提供数据，姬塔 APK 不能直接用作该提供端。项目没有接入游戏进程内存。详见[接口、验证范围和限制](docs/jita.md)。

## 先备赛，再低输出运行

- **第一阶段：调研并保存方案。** 用 [`$larc-competition-plan`](.agents/skills/larc-competition-plan/SKILL.md) 对照攻略、实机资产和吗哩吗哩工具箱的借卡／借种马列表。把最终角色顺序、五张自有卡和一张借卡、两位亲本、搜索条件、平替和开局门槛写入 `verification/<赛事>/plan.md`，附已校验的 `data/profiles/*.local.json` 路径与版本。调研不消费资源、不改编成、不开新局。
- **第二阶段：用现成方案开跑或续跑。** 明确下达「按已保存的方案开始／继续养成」，用 [`$larc-race-prep`](.agents/skills/larc-race-prep/SKILL.md) 直接读取该计划和配置。只复核当前界面、借位、编成、适性和消耗，不重新看攻略或全量盘点。新局用新目录，同一局用原目录和版本续跑。停止后把实际页面和下一步写回计划；已出评分但尚未确认因子时标记为待结算。

只有缺少已验证方案或赛事／构筑有实质变化时，才根据完整角色服装名、跑法、吗哩吗哩工具箱和 BWIKI 资料新建或更新配置。方案包含赛况、五维规划值、技能适用条件、已核实选项的事件和来源；队伍仍以你在游戏里选择的实际编成为准。像 `activate_count_start>=3` 这样的已支持表达式会换成程序的约束，未知表达式只留作人工参考。不存在任意表达式执行。

```powershell
.venv/Scripts/python.exe -m arc_assistant.live --check-profile data/profiles/kyoto-3200-kitasan-front.json
.venv/Scripts/python.exe -m arc_assistant.live --profile data/profiles/kyoto-3200-kitasan-front.json --inspect
.venv/Scripts/python.exe -m arc_assistant.live --profile data/profiles/kyoto-3200-kitasan-front.json --quiet --seconds 3600 --output verification/spring-new
```

工具箱用来查事件资料，不是运行时的点击接口。若工具箱需要登录，可对照公开卡片资料和游戏内「选项效果」核实。已标定的两项、三项事件按选项原文匹配。方案可以用 `options` 指定已核实的选项，或用 `outcomes` 记录每个选项的准确原文及完整可评分效果；使用 `outcomes` 时，实机选项必须和资料逐项一致。`cards` 限定卡组，`source` 记录出处。没有专项规则时才尝试读取游戏内效果。

也可在界面的「已备赛方案」里选示例或导入本地 JSON。续跑沿用同一个方案文件及版本并加 `--resume`；角色、跑法或方案不一致时暂停。若结算前只补充同一方案的事件或技能，可在命令行同时传入 `--resume --refresh-profile`；赛事、跑法、五维目标、训练权重和进化规则必须相同，版本变更会记入原日志。常驻程序专注于截图、识别和执行，运行时不连 Wiki、不调用 AI。`--quiet` 只打印升回合、暂停和结算，详细记录仍保存在 `decisions.jsonl`，查进度时读一份 `progress.json` 即可。 `--review-skills` 在自动购技后、提交育成结束之前停在游戏的结束确认页，便于核对实际已学的核心技能；确认后可去掉该参数并使用 `--resume`。现在默认不保留完整截图；续跑用小尺寸画面指纹，调试才加 `--screenshots`。项目 `verification/` 下的资料只留本机。

### 重复开局：复用配方而不是重跑检索

每个战马可保存 [开局配方示例](data/prep-recipes/preset.example.json) 对应的本地 JSON，将双亲、六卡和训练 profile 锁到同一配方。首次按 [备赛工作流](docs/prep-workflow.md) 核对借亲／借卡并保存界面参考；之后 `python -m arc_assistant.prep <配方> --prepare` 只跑已核实的开局路线，**停在最终确认，不扣 TP**。进局后用 `python -m arc_assistant.live --recipe <配方> --supervise ...`，复核当前编成并监督慢转场。`python -m arc_assistant.trace <decisions.jsonl>` 仅输出耗时和暂停计数。 需要压缩单局耗时时，先用 `python -m arc_assistant.bench` 只读比较截图格式，再按 [测速说明](docs/prep-workflow.md#4050-分钟目标先读数再选择抓帧方式) 选择 `--fast-scan` 与截图方式，不能以局部测速代替整局验收。

## 策略与数据

- 训练读取五项效果、失败率以及当前体力、群星赛和适应点等。评分会根据成品缺口和剩余回合调整，同一项超过成品目标的收益降权。海外适性为接下来的两场关键赛预留必需点数。
- 平时保留技能点，已知适配技能的启发可作为事件收益。结算前扫描技能栏，用实机折后价在预算内做整组选购。先过滤与跑法、距离、赛道或条件不匹配的技能；同一技能系列避免重复购买。提交前校验价格、剩余点数和确认框中的名字。技能目录见 `data/skills.json`；方案可以在 `evolutions` 中注明 `base`、`name`、`source`。结算时只会进化本局已学且匹配方案的技能，并重新核对已选状态和最终确认名单；未知候选、未完整显示的确认列表和未标定事件仍暂停。里见光钻两份春天王奖方案已配置「无我之境」和「长夜终有破晓时！」。
- 成品属性目标是估算，不等于保证获胜。本地 `verification/` 下的 `career-decisions.json` 可包含逐回合行动、训练候选、技能开销和最终结算，不应提交到仓库。可用这些候选回放比较新旧排序；换了实际行动后的后续收益和随机事件不能从同一份日志推算出来。

命令行可先验证读取与目标匹配：

```powershell
.venv\Scripts\python.exe -m arc_assistant --demo --race 天王奖春
.venv\Scripts\python.exe -m arc_assistant.live --inspect --race 天王奖春 --style late
.venv\Scripts\python.exe -m arc_assistant.live --race 中山大奖赛 --until-turn 35
.venv\Scripts\python.exe -m arc_assistant.live --resume --race 中山大奖赛
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

命令行默认记录在 `verification/next-live/`。自定义目标可用 `--race-json`，字段参考 `data/races.json`，其中 `surface` 为 `turf` 或 `dirt`。窗口模式需显式传 `--backend window`。两种入口共用读数、决策、购技和续跑核验。

## 标定与数据来源

`data/layout.json` 保存简中雷电 9 竖屏标定。默认 Android 画面使用整帧并按标定尺寸缩放，前台窗口模式可另设画面边界。遇到不能识别的页面，先「识别画面」或保存截图，再用「界面标定」为相应页面录制两处稳定锚点、按钮及读数范围；不要用角色或动画画面当唯一锚点。项目内 `data/layout.rules.example.json` 提供流程、事件和技能格式示例。

赛事预设及来源见 `data/races.json`。在线查询使用 BWIKI 简中比赛模块，赛场、距离、草地/泥地和方向可自动带入；活动的临时天气、路况未给出时请按比赛公告设置。技能折后价格与可买清单来自本局实际界面，不使用 Wiki 的标价替代。
