# 可复用备赛配方与实机监管

备赛单仍写决定、证据和结果；另存一份机器可读的 `.local.json`，为该战马固定角色服装、双亲、六卡、适性、相性、租借上限以及 `profile_identity`。每个不同战法或换亲方案单独保存，无需复制整个 Skill。[示例](../data/prep-recipes/preset.example.json)仅展示字段，不是可实机使用的配卡推荐。`profile` 和 `references` 路径以配方文件为基准。所有真实配方、候选 ID、截图和 Trace 放在 `verification/` 等忽略目录。

## 首次挑选与记录

- 先拿已有实机编成和已关注的借用对象做匹配；只有原对象换代表、缺席或不达标时才重新搜索。工具箱「优俊中心／找种马」按**确切原皮或服装、本体目标红因子、本体关键固有**筛选。记录本体红星和同类三代红星，不能用成品的短 S 代替因子；也不能把祖辈持有关键固有当作本体持有。
- 先过硬门槛，再在合格对象里优先本体红 3、同类三代红尽量高、本体固有 3，随后优先适用于本局目标的蓝 3、白因子与相性。蓝 3 不能弥补关键固有或红因子缺失。栏目 `preferred_blue` 是同星的排序，不是保底条件。实机开局适性与实际相性仍须核对。
- 「找协助卡」按精确卡名、版本、类型与等级筛选，优先能提供不可替代核心技的牌。确认 Lv50/实际满破（若配方要求）和当前展示卡，再确定借用。借亲和借卡各至多一个，不替换同角色卡、不动比赛编队。
- 从候选页把结构化条目保存为本地 JSON 数组：亲本条目与示例 `parents` 的形状相同，支援卡条目与 `deck` 相同；可在本地条目另附训练员 ID。命令仅输出符合门槛的 1 起始条目序号。网站挂牌不是实机可租；在游戏「菜单 → 好友 → 搜索 ID」核对当前代表和卡。只有玩家已授权借用时，才关注核对过且尚未关注的目标；关注成功不是租借成功。回到实机列表确认候选与价格，列表缺席时只做有界刷新。

```powershell
python -m arc_assistant.prep <配方.local.json> --check
python -m arc_assistant.prep <配方.local.json> --filters
python -m arc_assistant.prep <配方.local.json> --rank-parents <借亲候选.local.json>
python -m arc_assistant.prep <配方.local.json> --rank-supports <借卡候选.local.json>
```

## 复用已核实的开局编成

第一次按备赛单手选并核对；将可信状态的 649×1153 ADB 参考画面放入配方的本地 `references` 目录。固定入口、两亲六卡和按钮区域均以这套**已人工核实的**参考做比对；不能拿另一局的截图替代所填角色、亲谱或卡组，也不能把参考图当今天的证据。自己确认以下截图只包含相应页面：

- `lobby.png`：无遮挡的游戏主页；`scenario.png`：选中普通凯旋门剧本的选择页；`trainee.png`：确切服装已选中；可选 `trainee-option.png`：角色选择网格中该服装的头像小裁图（649×1153 坐标尺度，不含高亮边框）。
- `parents.png`：已看过双方亲谱和相性／适性的双亲预览。界面记住的组合不匹配时，停下按配方手选，再从匹配页面重跑；不根据外观重选未知亲本。亲本评分和因子用于人工重定位，预览上的画像和祖辈不是唯一身份标识。
- `deck.png`：五张正确自有卡、好友槽为空；`ready.png`：同五卡＋正确的唯一借卡；`borrow.png`：借卡选择列表；`loan.png`：期望借卡的**整张列表小卡**裁图，包含等级，不含训练员名字（649×1153 坐标下宽 30–102、高 65–142 px）。找不到唯一匹配项或刷新一次仍找不到，保留现场，不自动换卡。
- `quote.png`：实际验证过的普通养成最终确认，双倍未开。TP 和借费是动态读数，不使用参考图的旧金额。

```powershell
python -m arc_assistant.prep <配方.local.json> --prepare
# 已在最终确认页时，只读审核，不点任何按钮：
python -m arc_assistant.prep <配方.local.json> --audit-quote
# 用过去的已授权截图离线复验，不连接游戏：
python -m arc_assistant.prep <配方.local.json> --audit-image <最终确认截图.png>
```

`--prepare` 只推进匹配的已有编成，最多到最终确认；不扣 TP、不自动关注、不提交新局、不在未知页试点。出现无关养成、待结算、配置改变或多人账号时，不用旧预设强行推进。重复开局仍须有人看最终两亲和六卡，尤其租借来源/同头像不同亲谱，以及普通 30 TP 和费用，确认后才允许点开始。

## 进入局内后监管

```powershell
python -m arc_assistant.live --recipe <配方.local.json> --supervise --quiet --seconds 10800 --until-turn 56 --review-skills --output verification/<新局>
# 检查适性，回到同局主页后继续；仍用同路径，加 --resume，去掉 --until-turn 56。
```

启动/续跑仍核对真实角色、服装和有序六卡；原方案版本、设备、回合和断点规则不放宽。`--supervise` 在提交回合与已标定的一次性赛后页面后增加只读等待，识别到了立即继续（不是固定延时），不会因页面没消失而再次提交。F8 仍有效；未知事件、不能复核的结果或到达门槛仍会暂停。日志只写本地，不能把「结算中」当作成品已保存。按备赛单把两位直亲固有、核心金技和进化加入局末验收；先核对已学，缺项只补查一次。

```powershell
python -m arc_assistant.trace verification/<局>/<会话>/decisions.jsonl
```

只输出计数和耗时中位数。`scan_le_60s`、`commit_to_home_le_180s` 为剔除极长间隔的观测样本；后一个跨度同时包含游戏转场、事件与读数，`supervised_observations` 则是单段只读等待，不能拿它当整回合耗时。对本批 Trace 的分析先修复「提交后退出又重读六卡」的重复路径；不声称能给游戏动画本身加速。
