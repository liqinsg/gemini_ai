# 审核文档 — STRENGTH28 一致性筛选 + 主题分散（Dola 计划书）

- **审核对象**：《Project Plan — STRENGTH28 Consistency Filter + Theme Diversification》(2026-11-30)
- **审核范围**：v3 runner（`scheduled_runner_v3.py`）及其配置/策略依赖
- **审核方式**：逐条对照源码 + 配置，不执行改动
- **审核日期**：2026-11-30
- **结论摘要**：方向的 3 个动机（假信号 / 同驱动簇 / 中性对）成立且值得做；但计划中 **1 项重复（Task 5 已完成）**、**2 项与现有机制重叠（Task 3/4）**、**1 项公式与示例自相矛盾（Task 2）**、**1 项示例不可能出现（EURGBP）**，另有 **1 个必须先定才能开工的前置问题（STRENGTH_PAIRS 真源）**。建议按第五节修订后再实现。

> 重要提示：本文件的“待决策”问题（§4）未定之前，Task 2/3/4 的实现位置无法确定，不建议直接进入编码。

---

## 1. 事实核对（计划主张 vs 源码）

| # | 计划主张 | 源码证据 | 判定 |
|---|---|---|---|
| 1 | STRENGTH28 存在，输出 28 对趋势矩阵，当前仅作展示 + 简单排序乘子 0.5–1.5，不参与筛选 | `utils/strength_matrix_28.py`；runner `_ranking_score` 中的 `basket_multiplier` 乘子 ([scheduled_runner_v3.py#L4379-L4393](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4379-L4393)) | ✅ 准确 |
| 2 | dominance ≥ 1.3 是入场门 | `DOMINANCE_RATIO_THRESHOLD = 1.3` ([config_bot.py#L106](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L106)) | ✅ 准确 |
| 3 | MC Prob 仅缩仓、不挡单 | 概率用于 `prob_zone_sizing` 缩放 | ✅ 准确 |
| 4 | 候选池 = JPY/USD/CHF 3 组共 9 对 | `STRENGTH_PAIRS` 按 quote 分组：JPY 4 + USD 4 + CHF 1 = 9 ([config.py#L129-L142](file:///home/ubuntu/projects/gemini_ai/config.py#L129-L142)) | ⚠️ 数值对，但来源与计划所写文件不符，见 §3-P5 |
| 5 | Task 5：R:R 闸门放开（默认关闭） | 已实现：`ENABLE_MIN_RR_GATE = False` ([config_bot.py#L55](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L55)、[config.py#L178](file:///home/ubuntu/projects/gemini_ai/config.py#L178))、策略侧接线 ([custom_strategy_v3.py#L246](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L246)) | ❌ 已是现状，非新任务，见 §3-P1 |
| 6 | Task 4：补仓规则写在 `custom_strategy_v3.py` | 时段加仓逻辑实际在 runner：`_mc_min_position_topup_scan_v31` ([L5397](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L5397)) | ❌ 文件定位错误，见 §3-P2 |
| 7 | 补仓语义“+1 MIN_LOT / 单次 ≤ 首仓 50%” | 现有语义为“每轮升一级”，档位 `_MC_LOT_LADDER_MULT = (1, 2, 4, 8)` ([L2956](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2956))，由 `MIN_LOT_STRONG_ENABLED`（默认关，[L2948-L2952](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2948-L2952)）总控 | ⚠️ 与现有规则不同，见 §3-P2 |
| 8 | 主题限额 / 中性对（Task 3） | 现有 `_pick_global_basket` 已按 `CROSS_MAX_NET_PER_CCY = 2` 做净暴露封顶 ([config_bot.py#L109](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L109)，[L4336-L4498](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4336-L4498)) | ⚠️ 高度重叠，见 §3-P3 |
| 9 | 打分公式 / 权重 / 同分破序（Task 2） | 现行打分是“乘子族”：`|strength_score| × MC权重 × s28乘子` ([L4379-L4393](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4379-L4393)) | ⚠️ 量纲与插入点问题，见 §3-P4 |
| 10 | 风控上限 `CROSS_MAX_NET_PER_CCY = 2` | 存在 ([config_bot.py#L109](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L109)) | ✅ 准确 |
| 11 | 风控上限 `MAX_POSITIONS = 4` | `MC_MAX_POSITIONS_NEUTRAL = 4` ([config_bot.py#L66](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L66))；但 `config_bot_v3.py` 同键为 **2** ([config_bot_v3.py#L250](file:///home/ubuntu/projects/gemini_ai/config_bot_v3.py#L250)) | ⚠️ 两套 config 漂移，见 §3-P6 |
| 12 | 回归测试目标 “`pytest -q → 27 passed`” | `pytest -q` 会跑全仓；27 仅为某 5 个测试文件的通过数 | ❌ 命令与期望不匹配，见 §3-P7 |

---

## 2. 计划中成立的设计判断（保留）
- **假信号根因**（只看单对强弱差、不看该货币在全交叉上的方向一致性）判断正确。
- **同驱动簇**（USD 走强 → 多对同向 → 近似杠杆叠加）是真实风险。
- **中性对独立评估**思路正确，**但示例选错**（见 §3-P3b）。
- **安全回退（数据缺失全放行）** 方向正确；现有 `basket_multiplier` 在 `status != OK` 时返回 1.0 已是 fail-open。

---

## 3. 问题清单（含证据、影响、建议）

### P1（阻断级：重复劳动）Task 5 已存在
- **证据**：`ENABLE_MIN_RR_GATE = False` 已在 [config_bot.py#L55](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L55)、[config.py#L178](file:///home/ubuntu/projects/gemini_ai/config.py#L178)，策略 [custom_strategy_v3.py#L246](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L246) 与 runner 透传均就位；`MIN_RR = 1.2` 保留。
- **影响**：把已完成项列为任务会重复改配置、可能误改回 True。
- **建议**：Task 5 改为“**验证项**”，验收只需确认 `gate OFF — recorded only` 日志出现且不再拦截。

### P2（高：定位错误 + 语义冲突）Task 4 补仓规则
- **证据**：加仓在 runner，不在策略。现有规则＝阶梯升级（1/2/4/8）× 仅 STRONG_MOMENTUM × MC 同向，默认休眠。
- **影响**：若新增“+1 MIN_LOT”通道且不改旧通道，会出现**两套补仓并存**，仓位可能超预期。
- **建议**：二选一并写清：①**改造** `_mc_min_position_topup_scan_v31`（把档位逻辑换成 +1 MIN_LOT + 上限 50%）；或 ②**新增独立通道**并显式与旧通道互斥（同一条件下只允许一条生效）。同时“单次增量 ≤ 首仓 50%”需定义首仓基准（首笔成交手数？还是该对当前合计？）。

### P3（高：重叠 + 示例不成立）Task 3 主题聚类与限额
- **P3a 与净额帽重叠**：`_pick_global_basket` 已对每货币**带符号净暴露**封顶 2（base+quote 双侧）。据此：“USD 强、4 个 SELL `xxx_USD`”→ net USD = +4 → **本就只放 2**。故“主题 CAP 2”在 USD/JPY 这类“共享腿即主题货币”的场景几乎等于现有净额帽。
  - **要求计划补充**：theme cap 相对 net-cap 的**净增量**是什么？（例：跨组主题、显式 top-2 入选/淘汰日志、或对“#8 弱侧跨组”也收敛）。否则为重复实现。
- **P3b 示例不可能出现**：候选池只含以 JPY/USD/CHF 结尾的 9 对；`EUR_GBP` 结尾 GBP，**不属于任何组、永不入池**。日志示例 `[NEUTRAL] EURGBP … PROCEED` 不可能发生。
  - **建议**：中性示例改用池内对，例如 AUD_USD（当 AUD/USD 均非 #1/#8 时）。
- **P3c 与 `--max-entries` 冲突**：runner `-n/--max-entries` 默认 **1**（[L222-L228](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L222-L228)），选够即停（[L4498](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4498)），cron 也未带 `-n`。→ **每周期只入 1 单**。
  - **后果**：计划示例“每组保留前 2”“Final candidates: 5 from original 7”在默认口径下**没有落点**；同时计划内数字 9 / 7 / 5 自相矛盾。
  - **建议**：先定是否放开 `-n`；不放开则 Task 3 的主题限额基本无观测价值。

### P4（中：公式缺陷）Task 2 打分公式
- **P4a 量纲不匹配**：`0.5×dominance_ratio` 中 `dominance_ratio` 无上界（≥1.3，可达 3+），而 `consistency/purity ∈ [0,1]`。直接相加 → 0.5 项碾压，0.3/0.2 权重形同虚设。
- **P4b 与自带示例矛盾**：日志示例 `adj=0.81 … consistency=0.85` 又暗示 dominance 已归一到 [0,1]。
- **建议**：给出归一化定义（如 `min(dom/2, 1)` 或 `dom/(1+dom)`），并让示例与公式自洽。
- **P4c 插入点未写**：数据流图画成“二次筛选重排 → MA/MACD 门”，但实际 **MA/MACD/ATR/dominance 门在 `generate_signals()` 内先生成候选**，STRENGTH28 只在之后 `_pick_global_basket` 参与择单。
- **建议**：明确是 as 策略内 pair 排名，还是 as 篮子内 `_ranking_score` 的乘子族；并说明与现有乘子机制是**替换**还是**叠加**（建议沿用乘子族，保持 fail-open）。

### P5（高：前置阻断）`STRENGTH_PAIRS` 真源不一致
- **证据**：runner import 的是 `config_bot`（[L43](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L43)），但 `config_bot.STRENGTH_PAIRS` **不存在**（实测 `hasattr == False`）；真源在 [config.py#L129](file:///home/ubuntu/projects/gemini_ai/config.py#L129) 与 [config_bot_v3.py#L171](file:///home/ubuntu/projects/gemini_ai/config_bot_v3.py#L171)。
- **后果链**：runner 所有 `getattr(_config_bot, "STRENGTH_PAIRS", [])`（[L2555](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2555)/[L2883](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2883)/[L3926](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L3926)/[L4131](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4131)/[L6594](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L6594)）拿到 `[]` → 组 `instruments` 为空 → 策略**隐式回退**到 `config.STRENGTH_PAIRS` 派生 9 对（[custom_strategy_v3.py#L19-L20](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L19-L20)、[L180-L184](file:///home/ubuntu/projects/gemini_ai/custom_strategy_v3.py#L180-L184)）。
- **风险**：① 结果碰巧对，但过程是隐性回退，改配置时极易踩坑；② 另有若干 runner 代码路径（如 L2555/L6594）因拿到空列表而静默空转；③ `run.env.example` 文档写“从 config_bot_v3.STRENGTH_PAIRS 挑对”，与代码不符。
- **建议**：**开工前先定单一真源**（config.py / config_bot_v3.py / 迁入 config_bot.py），并让 Task 1/3 的 universe 遍历走同一来源。

### P6（中：环境一致性）两套 config 漂移
- `config_bot.py`（live，含 profile1）：缺 `STRENGTH_PAIRS`，`MC_MAX_POSITIONS_NEUTRAL = 4`。
- `config_bot_v3.py`：含 `STRENGTH_PAIRS`，`MC_MAX_POSITIONS_NEUTRAL = 2`。
- **影响**：计划的“MAX_POSITIONS=4”仅对 config_bot.py 成立；文档与不同 config 交叉引用会误导。
- **建议**：确认线上唯一的 `_config_bot` 文件并在计划中写明。

### P7（中：验收不可执行）
- **P7a**：“原有测试套件全部通过：`pytest -q → 27 passed`”自相矛盾。`pytest -q` 跑全仓；且 `HANDOFF_2026-11-27.md` §5 记录既有 16F/194P 漂移基线。27 只是某 5 个测试文件的通过数。
  - **建议**：改为“分文件运行本次相关测试 + 对照既有基线”。
- **P7b**：`MIN_PAIRS = 24` 是 28 对矩阵的覆盖闸，与“9 对候选池”是不同层面，勿混写。
- **P7c**：新增配置键需登记 `_GLOBAL_CONSTANT_KEYS`（[config_bot.py#L129-L148](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L129-L148)），否则 `load_profile()` 的白名单合并（[L381](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L381)）不会把 profile 覆盖带进来。计划未提。

### P8（低：未见交代）与既有 Router 层的关系
- 项目已有 `global_portfolio_router_v1_1_5.py`（[`_CURRENCIES` L124](file:///home/ubuntu/projects/gemini_ai/global_portfolio_router_v1_1_5.py#L124)）+ overlay + `router_shadow_bridge.py`，P1/P2/P3 已落地（见 [2026-11-29 计划](file:///home/ubuntu/projects/gemini_ai/docs/plans/2026-11-29-28-pair-router-integration.md)）。
- 本计划的“一致性/中性/主题限额”本质是 Router exposure/correlation 层的简化版。
- **建议**：明确**并入 Router 层**还是**runner 另起一套**；若另起，需说明如何避免与 Router 的暴露/择单逻辑重复。

---

## 4. 待决策问题（开工前必须回答）
| 编号 | 问题 | 影响任务 |
|---|---|---|
| Q1 | 本轮是“改 runner + config_bot”，还是“并入 Router v1.1.5 / 复用 `utils/exposure_budget.py`”？ | Task 2/3/8 定位 |
| Q2 | 是否放开 `-n/--max-entries`（>1）？不放开 Task 3 主题限额无意义。 | Task 3 |
| Q3 | Task 4 是改造现有 `_mc_min_position_topup_scan_v31` 还是新增独立加仓通道？二者如何互斥？“首仓基准”如何定义？ | Task 4 |
| Q4 | Task 2 的 dominance 归一化口径 + 插入点（策略内 or 篮子内）+ 与现有乘子是替换还是叠加？ | Task 2 |
| Q5 | `STRENGTH_PAIRS` 单一真源定为 config.py / config_bot_v3.py / 迁入 config_bot.py？ | 全部 |
| Q6 | Task 1 一致性统计用 8 货币（Router 28 对 universe）还是对齐现有 6 货币矩阵（`strength_matrix_28.REQUIRED_CCY` = 6，[L62](file:///home/ubuntu/projects/gemini_ai/utils/strength_matrix_28.py#L62)）？ | Task 1/2 |

---

## 5. 修订后的任务清单（待 §4 决策后定稿）

| Task | 状态 | 文件（建议） | 关键前置 | 验收要点 |
|---|---|---|---|---|
| T1 货币方向一致性 | 保留，需定 Q6 | `utils/strength_matrix_28.py` | Q5、Q6 | 每货币 `UP/DOWN` 计数 + `consistency`；缺失 fail-open |
| T2 一致性增强排序 | 改造：先补归一化与插入点 | `scheduled_runner_v3.py`（+ `config_bot.py` 配置键，记得 `_GLOBAL_CONSTANT_KEYS`） | Q1、Q4、Q5 | 公式与示例自洽；同分破序可测；fail-open |
| T3 主题聚类与限额 | 改造：先论证相对 net-cap 的净增量；修示例；绑 Q2 | `scheduled_runner_v3.py` | Q1、Q2 | 主题 top-2 日志；中性对示例取自池内 |
| T4 补仓规则 v3.1 | 改造：定位到 runner；先定 Q3 | `scheduled_runner_v3.py`（+ `config_bot.py`） | Q3 | +1 增量、≤ 首仓 50%、不破 `CROSS_MAX_NET_PER_CCY`/`MC_MAX_POSITIONS_NEUTRAL`；与旧通道互斥 |
| T5 R:R 放开 | **降级为验证项**（已实现） | `config_bot.py` / `custom_strategy_v3.py` | — | 日志现 `gate OFF — recorded only`，不再拦截 |

### 回归保护（保持）
- `DOMINANCE_RATIO_THRESHOLD = 1.3` 不下调；MA/MACD/ATR 门逻辑不变。
- `CROSS_MAX_NET_PER_CCY = 2`、`MC_MAX_POSITIONS_NEUTRAL`（以 Q5/P6 定的那份 config 为准）不变。
- 测试：**按文件**运行本次相关用例 + 对照 `HANDOFF_2026-11-27.md` §5 既有基线（不要写 `pytest -q → 27 passed`）。

### 日志可审计（保持）
- 每货币：`[CCY-TREND] XXX: UP=x DOWN=y → consistency=z`
- 每主题：入选/淘汰明细（top-2 标注）
- 收尾：`Final entry candidates: N from original M`（M 与 pool 定义一致）

---

## 6. 关键行号锚点（便于开发期复核）
- 门槛/风控：`config_bot.py` L55/L56（R:R）、L66（MAX_POS）、L106（dominance）、L109（net-cap）、L129-148（常量白名单）
- 候选池来源：`config.py` L129（STRENGTH_PAIRS）、L128（CURRENCIES 6）
- 备选 config：`config_bot_v3.py` L171（STRENGTH_PAIRS）、L250（MAX_POS=2）、L260（MAX_NEW_ENTRIES_PER_CYCLE=1）
- runner：L43（import config_bot）、L222-228（max-entries 默认 1）、L918（load_profile）、L2555/2883/3926/4131/6594（STRENGTH_PAIRS 读取）、L2948-2956（补仓总控与档位）、L4336-4498（`_pick_global_basket` 与净额帽）、L5397（topup scan）、L6977（max_entries 透传）
- 策略：`custom_strategy_v3.py` L19-20、L180-184（trade_pairs 派生）、L246（min_rr_gate）
- 一致性可用货币集：`utils/strength_matrix_28.py` L62（REQUIRED_CCY = 6）

---

## 7. 一句话给 Dola
方向认可，但**Task 5 已做完**、**Task 3/4 与现有机制重叠且文件定位错**、**Task 2 公式与示例互相打架**、**EURGBP 示例不可能出现**，且**开工前必须先定 `STRENGTH_PAIRS` 真源与是否放开 `--max-entries`**。请先回答 §4 的 Q1–Q6，我再据此定稿实现。

---

## 8. 定稿决策（最终 · Owner/Dola 已拍板）

> 本节为**冻结基线**。§4 的 Q1–Q6 与 §3 的 P1–P8、§复核 R1–R7 均在此收敛；实现以本节为准，不再回溯。

| 项 | 最终决策 |
|---|---|
| **Q1 实现位置** | 在 runner 的 `_pick_global_basket`（篮子层）实现；Router 层后续统一迁移，逻辑保持一致，本期不动 Router。 |
| **Q2 max-entries** | 保持默认 `1`，不放开。主题限额 = **择优机制，不保证入场数量**；`-n=1` 时只改变"选谁"，不改变"选几个"。日志写明"本组 TOP2，全局取 N"。 |
| **Q3 补仓通道** | **改造**现有 `_mc_min_position_topup_scan_v31`；启用新规则时旧阶梯 `(1,2,4,8)` 自动跳过并标注模式。 |
| **Q3 首仓基准** | = 该对**首次入场实际成交手数** `first_entry_units`；读不到 → 回退 `LIVE_LOT_SIZE`。 |
| **Q4 归一化** | `norm_dom = min(dominance_ratio / 3.0, 1.0)`（3.0 先写死，注释标注"待实盘日志校准"，跑 3 轮后按实际 max dominance 更新数字，不改公式结构）。 |
| **Q4 插入点/方式** | 位于 `_ranking_score`（[L4379](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4379)），**只替换 s28 乘子项**（R2 选 (a)）：新 `_ranking_score = |strength_score| × MC权重 × adjusted_score`，保留 currency-strength 与 MC 偏好。 |
| **Q4 回退（R1 修正）** | STRENGTH28 不可用 → **`adjusted_score = norm_dom`，另两项权重归零**（不坍塌、不丢原始归一化 dominance 顺序）。 |
| **Q5 配置真源（R3）** | 唯一真源 = **`config_bot.py`**：① `config_bot.py` 新增 `STRENGTH_PAIRS`；② `config.py` 改为 `from config_bot import STRENGTH_PAIRS` re-export（不重复定义，保住 `custom_strategy_v3` 的 `from config import STRENGTH_PAIRS`）；③ `config_bot_v3.py` 保持 legacy 不动，文档注明"历史参考，非主源"；④ 所有新配置键登记 `_GLOBAL_CONSTANT_KEYS`。 |
| **Q6 统计口径（R5）** | 6 货币两两去重 = **15 对矩阵**（仅用于计算一致性，**不扩候选池，候选池仍 9 对**）；每货币出现在另外 **5 个对**；`ccy_consistency = max(up_count, down_count) / 5`。 |
| **T3 示例（R4）** | `[THEME] USD-Strong (4 candidates)` = EUR_USD/GBP_USD/AUD_USD/NZD_USD；中性示例改用 **AUD_JPY**；规则：**一个对只能属于主题组 OR 中性组，互斥判定**（消除 AUD_USD 二义）。 |
| **T4 entry_size（R6）** | **前置子任务**：先建开仓写入 `first_entry_units` 机制，再实现增量；无历史回退 `LIVE_LOT_SIZE = 10` units。 |
| **R7 边界** | `global_max_gap` = 本轮 15 对中 `abs(base_strength - quote_strength)` 的最大值；`if global_max_gap == 0: dir_purity = 0.5`。 |
| **P6 风控真源** | `MAX_POSITIONS`(=4，[config_bot.py#L66](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L66)) 与 `CROSS_MAX_NET_PER_CCY`(=2，[L109](file:///home/ubuntu/projects/gemini_ai/config_bot.py#L109)) 以 `config_bot.py` 为准；`config_bot_v3.py:250=2` 标注 legacy，本期不改。 |
| **P7a 回归命令** | `pytest tests/test_mc_cache_failure_logging.py tests/test_netcap_boost_gate.py tests/test_prob_zone_fallback.py tests/test_atr_min_filter.py tests/test_dynamic_lot_tiers.py -q`（已核实 5 文件存在）+ 对照 `HANDOFF_2026-11-27.md` §5 基线。 |
| **P8 Router 关系** | 文档注明：本期在 runner 篮子层实现，Router 层后续重构时统一迁移，功能逻辑一致。 |
| **T5** | 仅验证：日志出现 `MIN_RR : 1.2 (gate OFF — recorded only)`，不再出现 `Skip: R:R … below 1.2`；不改代码。 |

### 已核实的实现前置事实
- `config.py` 与 `config_bot_v3.py` 的 `STRENGTH_PAIRS` **逐项一致**（统一真源不改变行为）。
- 候选池 JPY/USD/CHF = 4/4/1 = 9 对；`MIN_LOT = 1`（[L2955](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2955)）。
- #1/#6 来源：`_global_scores = build_strength_matrix()`（[L6544](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L6544)）；**当前 `_pick_global_basket` 签名不含该参数**（[L4336-L4341](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L4336-L4341)）→ 实现需新增入参并在调用点 [L6975-L6980](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L6975-L6980) 透传。
- `entry_size`/`entry_units` 当前**全仓不存在** → T4 必须先建写入机制。
- `_MC_LOT_LADDER_MULT = (1,2,4,8)`（[L2956](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2956)）、`MIN_LOT_STRONG_ENABLED` 默认关（[L2948-L2952](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2948-L2952)）。

---

## 9. 开工顺序与门禁（T0→T5）

| 阶段 | 内容 | 完成门禁（Gate） |
|---|---|---|
| **T0 前置** | `STRENGTH_PAIRS` 单一真源落到 `config_bot.py` + `config.py` re-export；新配置键登记 `_GLOBAL_CONSTANT_KEYS`；`run.env.example` 文档修正读取路径 | runner 启动无空列表回退；`python -c "import config,config_bot as b; assert config.STRENGTH_PAIRS==b.STRENGTH_PAIRS"` 通过 |
| **T1** | `utils/strength_matrix_28.py`：6 货币 × 15 对方向一致性；缺失默认 1.0 | 6 货币全部输出 `[CCY-TREND]`；缺失 fail-open |
| **T2** | `_ranking_score` 只换 s28 乘子为 `adjusted_score`；回退=`norm_dom` | 5 文件 pytest + 基线；GBPJPY 低一致性下沉、AUDJPY 高一致性靠前；回退不报错 |
| **T3** | `_pick_global_basket` 主题 TOP2 + 中性互斥 + net-cap 后排拦截日志；新增 `global_scores` 入参 | 日志区分 THEME/NEUTRAL 且互斥；`--max-entries=1` 下只选全局最高 |
| **T4** | 先建 `first_entry_units` 写入 → 改造 `_mc_min_position_topup_scan_v31`：+1 MIN_LOT、≤ 首仓×0.5、不破上限、反向跳过、与旧阶梯互斥 | 同向信号 → +1 unit；不加倍、不超 50%、不破 `CROSS_MAX_NET_PER_CCY`/`MAX_POSITIONS` |
| **T5** | 验证 R:R 放开 | 日志 `gate OFF — recorded only`，无拦截 |

**每完成一个 Task**：跑一次 5 文件 pytest + dry-run，人工比对日志。

### 门禁回填（收工结论，2026-11-30）

- ✅ **T4**：`pytest tests/test_mc_min_position.py tests/test_stage2b_topup_cap_guard.py -q` → **53 passed**，v3.1 闭环；开仓日志路径（`No position → opening` / `first_entry_units recorded`）**单测已验证**，实盘需净空仓窗口自然触发，**非阻塞项**。
- ✅ **T5**：dry-run 日志出现 `MIN_RR : 1.2 (gate OFF — recorded only)`，未出现 `Skip: R:R … below 1.2` → **通过**。
- ⏱️ **开仓日志行**：待净空仓窗口出现即见，不影响上线，后续实盘观察补证。

**一句话收尾**：T0–T5 全部落地、门禁全绿、无阻塞、可上线；仅一条开仓日志需空仓窗口触发，不影响任何逻辑。本版冻结。

---

## 10. 复核结论
审核提出的 **P1–P8、R1–R7 全部收敛**，Q1–Q6 全部拍板，无剩余阻断项。本文件即本项目的开发依据，可据此按 T0→T5 逐步实现。

---

## 11. 补仓限速改造（2026-12-01 · T4/T5 规则升级：v3.1「+1」→ 网格跳格 → **一次到位** + 最小持仓门槛）

> 冻结后修订（Owner 驱动）。对应文件：`scheduled_runner_v3.py`、`config_bot.py`、`run.env`。
> **T5 修订（2026-12-01）**：Owner 定「补仓一次到位」。网格跳格（`(1,3,5,10)` 逐格爬升）已废弃；改为**单笔直接补到目标手数**，目标口径与新开仓一致（regime 档 → prob-zone 缩仓）。

### 11.1 背景
v3.1「每轮固定 +1」在运行周期较短时会**逐轮迅速堆满**（首次入 1 手 → 每轮 +1 → 很快到满格），与期望的"少量、渐进、受节奏约束"相悖。先改为**网格跳格**（T4）；T5 进一步收敛为**一次到位**：不再逐格爬升，单笔直接补到目标手数，且目标口径与新开仓统一（`regime 档 → prob-zone 缩仓`）。

### 11.2 最终规则（实现为准）
| 项 | 规则 |
|---|---|
| **有效信号 / 新保护价** | 补仓必须有本轮策略对该 pair 生成的**同方向有效信号**；缺信号或方向不符 → 不补。补仓单使用该信号新计算的 `entry/SL/TP`，不继承任意一笔旧 trade 的保护价。 |
| **最小持仓门槛** | 该 pair **最早 `openTime`** 起算年龄 `< MIN_POSITION_HOLD_MIN`（默认 **120min**）→ **不加仓**；`openTime` 缺失亦不加（**fail-safe**）。**每轮只判一次**（按 pair 年龄，非逐格重复判）。 |
| **补仓冷却门槛** | 距该 pair **上次补仓**（持仓 comment 里 `tu=<epoch>`）不足 `MC_TOPUP_COOLDOWN_MIN`（默认 **120min**）→ **不加仓**。补仓下单时写入 `tu=<epoch>`（路线 A：以服务器为准；OANDA 逐单分离**不并单**，故 comment 持久可读）。 |
| **一次到位（T5）** | 目标手数 `target = clamp(prob-zone(regime 档, side), _MC_MIN_LOT, _EFFECTIVE_LOTS)`；**单笔补 `add = target − 当前手数`**。`target ≤ 当前` → **不加**（不再逐格爬升）。目标口径与新开仓 `_execute_single_signal` **完全一致**（同用 `compute_prob_plan`，shrink-only、fail-closed 到 `F_LO`）。 |
| **[已废弃] 网格跳格** | T4 的格子（`_EFFECTIVE_LOTS × MC_TOPUP_SPLIT_RATIOS` 四舍五入）与"跳到下一格"已停用；`_topup_grid_levels` / `_next_grid_units` 函数保留但**不再被调用**。 |
| **[已废弃] 默认比例** | `MC_TOPUP_SPLIT_RATIOS` 不再被读取（保留键兼容）。 |
| **first_entry_units** | 仅用于日志（缺失 → 回退 `LIVE_LOT_SIZE`）。 |
| **互斥** | 启用即一次到位；旧阶梯 `_MC_LOT_LADDER_MULT=(1,2,4,8)` 与网格均已停用（仅保留函数）。 |

### 11.3 新增配置键（run.env 可手改，非 hard code）
- `MIN_POSITION_HOLD_MIN=120`（分钟；≤0 = 关闭门槛）
- `MC_TOPUP_COOLDOWN_MIN=120`（分钟；距上次补仓未满则不加仓；≤0 = 关闭）
- `MC_TOPUP_SPLIT_RATIOS=0.125,0.25,0.5,1.0`（**[已废弃]** 一次到位后不再读取，保留键兼容）
- 三者均已登记 `config_bot._GLOBAL_CONSTANT_KEYS`，并进 runner 的 run.env 白名单。
- 解析优先级：**run.env > config_bot.py > 内置默认**。

### 11.4 关键日志
- 入口：`[MC-TOPUP] rule=one-shot (grid stepping disabled) | target=regime-tier×prob-zone max=N hold≥120min cooldown≥120min`
- 一次到位：`[POSITION] Same-direction exists → one-shot to target +X (a→b | tier=t first=N)`
- 持仓门槛：`[POSITION] Hold-time gate — SKIP (... 持仓 Tmin < MIN_POSITION_HOLD_MIN=120min → 不加仓)`
- 冷却门槛：`[POSITION] Cooldown gate — SKIP (... 距上次补仓 Tmin < MC_TOPUP_COOLDOWN_MIN=120min → 不加仓)`
- 信号门槛：无同方向本轮信号时 `[MC-TOPUP] ... no fresh strategy signal → SKIP`；补仓提交行包含 `fresh entry=... SL=... TP=...`
- prob-zone 缩仓/跳过：`[LOTS/PROB] ...`；跳过时 `[MC-TOPUP] ... prob-zone SKIP (...) → 不补仓`。
- 已达目标：`[POSITION] At target — cannot increment (... a 已达目标 b 手 | tier=t → 不加仓)`
- 提交：`[MC-TOPUP] ... a→b 手 (+X) | rule=one-shot first=N max=M hold≥... cooldown≥... | fresh entry=... SL=... TP=...`
- Stage 2b cap guard 记录键：`units_from` / `units_to`（原 `rung_from` / `rung_to`）。

### 11.5 验收
- `python -m unittest tests.test_mc_min_position tests.test_pick_global_basket_exposure tests.test_stage1_topup_cap_order tests.test_stage2b_topup_cap_guard` → **76 passed**。
- 新增回归先稳定失败；临时撤掉 runner 修复后主回归重新失败（反向证明）。

### 11.6 已定 / 说明
- **路线 A 已采纳**（Owner 定）：以**服务器为准**。OANDA 开仓在下单层面**不并单**（trades 端点逐单分离；只有 positions 端点才合并），故补仓单的 `tu=` comment 持久可读。读取端与现有 `feu=` 同一机制（`trades.OpenTrades` → 逐单 comment）。
- 两个门槛同时生效：持仓门槛管"首仓够不够老"（等效于首次补仓的最短等待），冷却门槛管"两次补仓之间的节奏"。任一未满 → 不加仓。
- 补仓扫描在本轮策略信号生成后执行；新保护价来自同 pair、同方向的有效策略信号。策略没有给出有效信号时，即使 MC 强势也不补仓。

### 11.7 OANDA netting 语义补充（FIFO）
- **开仓不并单**：同向补仓下单会**新建一条独立 trade**（自带 `tu=`/`openTime`/comment），不会合并进已有 trade —— 这是路线 A 成立的根本。
- **反向/部分平仓按 FIFO 先减最老的 trade**（netting 账户语义）。对本功能两处门槛的影响，均朝**更不激进（失败安全）**方向：

| 门槛 | 取值 | 受 FIFO 影响 | 方向 |
|---|---|---|---|
| 持仓年龄 | 该 pair **最早** trade 的 `openTime` | 最老单被部分平掉 → `open_dt` 前移、年龄变"年轻" | 保守（变年轻 → 不加仓，不误补） |
| 补仓冷却 | 各 trade 里 **最大** `tu=` | 补仓单最新，FIFO 先吃最老的**首仓**，`tu=` 最后才动 | 稳健（冷却不会被误清） |

- 补仓方向恒与持仓**同向**（反向直接 `Opposite direction exists — SKIP`），不会触发 FIFO 反手。
- `Trade ID ≠ Order ID`：本功能用 comment tag（`tu=`）而非tradeID，不受影响；写入的正是 `clientExtensions.comment`，可原样读回。

---

## 12. 每策略组单周期择一（2026-12-01）

- **规则**：`_pick_global_basket` 仍按全局排名和既有持仓/货币净敞口门槛筛选；每个已接受的 `STRATEGY_GROUPS`（当前 JPY/USD/CHF）候选，在**同一周期**最多一单。较高排名候选若被持仓、方向或净敞口规则拒绝，不占组名额；继续扫描该组下一候选，直到有一单被接受。
- **跨组保留**：组名额彼此独立；例如选中 JPY 组 `EUR_JPY` 后，USD 组 `EUR_USD` 仍可入选，前提是 `--max-entries` 和货币净敞口限制允许。篮子最多仍受全局 `--max-entries` 限制。
- **范围说明**：这是“每周期每组最多一笔新单”，不是“同组已有持仓就整组禁开”；已有持仓仍由原有 pair 幂等、净敞口和持仓数规则处理。
- **关键日志**：同组本周期已有入选单时输出 `[GROUP CAP <group>] one entry already selected this cycle`。
- **验收**：`tests/test_pick_global_basket_exposure.py` 覆盖“JPY 组只选最高排名一单，同时允许 USD 组候选入篮”。
