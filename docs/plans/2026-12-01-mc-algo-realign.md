# MC 数据集 × 当前算法 · 对齐设计（拨乱反正）

> Status: **DESIGN ONLY（先评审，后改码）**
> Date: 2026-12-01
> Branch: `feature/mc-algo-realign`（从 `v2c` 切出；与另一台服务器上运行的线**完全隔离**）
> Author: user + agent
> Scope: 消费者侧（本仓库 gemini_ai）。生产者（`fx_monte_carlo`）**不在本轮改动范围**。

---

## 0. 一句话结论

当前算法把 MC 数据集用「乱」了：**同一个 `regime` 既被当成方向证据、又被当成手数上限、又被当成分档倍率**；
而 MC 真正携带方向信息的字段（`p_up / p_down`）与只当「上下文天花板」的 `regime` 没有被清晰解耦。
本轮「拨乱反正」= 回归既有设计原则 **DIRECTION / POSITION / REGIME 三维解耦**（见
[fib_mc_resonance_design_v1.2.md](file:///home/ubuntu/projects/gemini_ai/docs/fib_mc_resonance_design_v1.2.md) §2.1），
把每一维牢牢绑定到它唯一该用的那段数据上，并把历史遗留的重复/竞争代码路径退役。

---

## 1. 背景与目标

用户对 30/11 当天 MC dataset 的解析中发现：**12 个 STRONG MOMENTUM 里只有极少数过阈，且方向几乎一边倒**，
直觉「现在算法似乎有点乱了」。目标：

1. 说清 MC 数据集**到底携带什么信息**（哪些字段是方向信号、哪些只是上下文）。
2. 说清当前消费者**实际用了哪些字段、用在哪里**（定位「乱」）。
3. 给出**最小、可评审**的对齐方案，让算法只依赖「有信息量的字段」，剔除「无信息量却被赋权」的字段。
4. 冻结一条纪律：**本分支只做设计与后续受控改造，不动线上服务器**。

---

## 2. 证据：30/11 D 数据集实测

对 `mc_D_all_pairs_20261130_0000.json`（27 对 / 5000 sims / forecast=5）跑审计子程序
（`fx_monte_carlo/audit_report.py`，见 §7）得到的事实：

| 维度 | 实测 | 含义 |
|---|---|---|
| regime 分布 | STRONG 12 / NEUTRAL 14 / CONSOLIDATION 1 | regime 高度分化，看起来「有很多强趋势」 |
| belief 过阈 (τ=0.55) | **仅 1 个**（NZDJPY=0.553） | 强趋势里 11/12 都是 NO_EDGE |
| STRONG 按方向 | 10 空 / 2 多 | 方向高度集中（JPY/NZD/AUD 主题） |
| NO_EDGE 归因 | edge_below_tau=25, narrow_range=1, degenerate=0 | 几乎全部是「edge 不够」，非数据退化 |
| 每货币净头寸(STRONG) | AUD -4 / EUR -4 / NZD -4 / CAD +3 / JPY +3 / USD +3 / GBP +3 | 「12 个强对」其实是 ~3 个货币主题 |

**关键推断（与生产者实现一致）**：
- `prob_mc_segment.derive_belief` 的**似然恒为均匀 1/3**，故 `posterior ≡ prior`；
  → **`belief` 不携带任何 regime 方向证据**，`belief.edge.value` 在 STRONG 里普遍落在 0.46–0.55，
  它度量的是「先验波动的强度」，**不是**方向确信度。
- 真正区分多空的，只有 **`p_up / p_down`**（NZDJPY 32.8/67.2 等）。
- `regime.spread` 干净分离（STRONG ≥ 0.204 ≫ NEUTRAL ≤ 0.184 ≫ CONSOLIDATION 0.038），
  说明 **regime 是可用的「趋势上下文」，但它本身不含方向**。

> 结论：**方向 = `p_up`/`p_down`；手数天花板 = `regime`；两者不应互相冒充。**

---

## 3. 现状盘点：消费者侧的「乱」在哪

### 3.1 实际被消费的 MC 字段（生产路径）

| 字段 | 消费点 | 用途 |
|---|---|---|
| `regime` | [_regime_tier_units](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L3014-L3027)、[_apply_mc_gate](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2801)、全域最大持仓、topup 触发、netcap 提额 | 上下文 / 天花板 |
| `p_up` / `p_down` | [_check_mc_direction_conflict](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L2745)、prob-zone L0、topup 方向对齐 | 方向 / 确信度 |
| `range_90` | [prob_zone_sizing._width_pct](file:///home/ubuntu/projects/gemini_ai/utils/prob_zone_sizing.py#L295-L307) | 风险封顶（区间宽度） |
| `prob_bands.degenerate` / `distribution.degenerate` | [interface.get_pair_advisory](file:///home/ubuntu/projects/gemini_ai/interface.py#L163-L221) | 健康闸门 |
| `belief.verdict` | [prob_zone_sizing.compute_prob_plan](file:///home/ubuntu/projects/gemini_ai/utils/prob_zone_sizing.py#L613-L630) | soft 惩罚 ×0.5 |
| `belief.expires_utc` | [interface.is_pair_advisory_fresh](file:///home/ubuntu/projects/gemini_ai/interface.py#L107-L126) | 硬 TTL |

### 3.2 新 schema 1.2.0 里「生产从未消费」的字段

`ann_drift_pct`、`distribution.quantiles`、`fib_segmentation` / `fib.*`、`belief.edge`、
`metadata.annotation.threshold_tau`、`regime.spread` —— **全部未被任何交易决策读取**。
即：数据集的「新维度」进了文件，但没进算法。

### 3.3 明确的「乱」点（证据驱动）

1. **两套并存的数据加载路径**
   - [interface.get_latest_fib_mc_data](file:///home/ubuntu/projects/gemini_ai/interface.py#L38-L64)：直读
     `FX_MC_RESULTS_DIR`（默认 `~/projects/fx_monte_carlo/mc_results`），返回 `results` 字典。
   - [get_mc_data.get_mc_data](file:///home/ubuntu/projects/gemini_ai/get_mc_data.py)：本地缓存 + GitHub 远程回源，返回 `pairs` 列表。
   - `prob_zone_sizing` 优先 `interface`、失败再 `get_mc_data`；而 **regime 相关逻辑只走 `get_mc_data`**。
     → 同一次运行里，**仓位轴**与**regime 轴**读的是两套不同来源/格式的数据。

2. **`regime` 被多重赋权**：手数档 [_regime_tier_units](file:///home/ubuntu/projects/gemini_ai/scheduled_runner_v3.py#L3014-L3027)
   × prob-zone 的 `_regime_mult`（[L270-L282](file:///home/ubuntu/projects/gemini_ai/utils/prob_zone_sizing.py#L270-L282)）**两处**都在按 regime 缩仓，
   存在「同一上下文被惩罚两次」的风险。

3. **`belief.verdict` 被当成方向相关的降权项**，但实测 `posterior ≡ prior`，
   `verdict==NO_EDGE` 与「方向不确定」无关；且它与 `_regime_mult`（CONSOLIDATION/NEUTRAL 已降一次）语义重叠。
   `config.py` 里 [VERDICT_MODE="soft"](file:///home/ubuntu/projects/gemini_ai/config.py#L388) 默认开启。

4. **未接线/已失效的常量与工具**：
   - [MC_BULL_THRESHOLD / MC_BEAR_THRESHOLD](file:///home/ubuntu/projects/gemini_ai/config.py#L547-L548)（0.55/0.45）**已定义但无生产引用**。
   - 重复 runner：`scheduled_runner.py`、`scheduled_runner_v1441.py`（与 v3 结构相似/更早）。
   - 旁路 MC 工具：`mc_analyzer_v2.py`、`mc_zone_analyzer.py`、`utils/mc_loader.py`、`utils/mc_loader_local.py`（自述「绝不接入执行」）。
   - **本地 `fx_monte_carlo.py` 副本**：与 fx_monte_carlo 项目功能重叠，属生产者代码的散落拷贝。
   - [utils/regime_detector.py](file:///home/ubuntu/projects/gemini_ai/utils/regime_detector.py)：另一套 **ADX** regime（TRENDING/RANGING/BREAKOUT_WATCH），与 MC regime 语义并行但未统一，容易与 `_clean_mc_regime` 混用。

---

## 4. 核心结论：三维解耦（唯一真值表）

对齐后，每个 MC 字段只允许承担**一个**语义：

| 维度 | 唯一真值源 | 允许用途 | 禁止用途 |
|---|---|---|---|
| **DIRECTION** | `p_up` / `p_down` | 方向裁决、确信度 `S=|p_up−p_down|/100`、方向冲突、topup 方向对齐 | 不得由 `regime`/`belief` 推断方向 |
| **POSITION** | `regime`（天花板）+ `range_90`（风险封顶）+ `p_up/p_down`（确信度） | 手数 = min(regime 档, conv(S), risk_cap(W))，**shrink-only** | 不得提额、不得与信号方向耦合 |
| **REGIME** | `regime` | 上下文门控：全域最大持仓、组门控、topup 触发、netcap 提额、SL 档位 | 不得当方向证据；不得重复缩仓两次 |

补充冻结条款：
- **`belief` 降为「可观测/健康闸门」**：只用其 `expires_utc`（TTL）与结构完整性；
  `verdict` / `edge` **不再作为方向或仓位惩罚项**（因为 `posterior ≡ prior`）。
- **`threshold_tau`（0.55）** 仅用于审计/展示，不参与执行门控。
- **`ann_drift_pct`、`distribution.quantiles`、`fib`**：本轮**保持不消费**（避免为用而用）；若后续要用，必须单独立项并给出信息量证据。

---

## 5. 拨乱反正方案（改码清单 · 待评审后执行）

> 以下均为**设计条目**，本分支暂不落地。每条标注优先级与影响面。

### P0 — 统一数据入口（消除 §3.3-1）
- **目标**：一次 run 内，**仓位轴与 regime 轴读同一份 payload 的同一快照**。
- **做法**：以 [interface.get_latest_fib_mc_data](file:///home/ubuntu/projects/gemini_ai/interface.py#L38-L64) 为**唯一权威加载器**；
  `get_mc_data` 仅保留为「本地确实没有当天快照时的远程回源」，且回源结果必须先归一化成 `results` 字典再进入一切消费点。
- **验收**：新增断言——同一次 run 内，`_MC_CACHE` 与 `_PROB_INDEX` 的 `generated_utc` 一致。

### P1 — 拆掉 regime 的「双重缩仓」（消除 §3.3-2）
- **现状**：手数先在 `_regime_tier_units` 按 regime 定基数，又在 `compute_prob_plan` 里被 `_regime_mult` 再缩一次。
- **做法**：二选一并文档化——
  - 方案 A（推荐）：`_regime_tier_units` **只输出档位上限**，`_regime_mult` 不再按 regime 缩仓（`REGIME_MIN_MULT=1.0`）；缩仓只保留 conv(S) 与 risk_cap(W)。
  - 方案 B：保留 `_regime_mult`，`_regime_tier_units` 退回「统一基数」不再分档。
- **验收**：给定固定 `p_up/p_down/range_90`，CONSOLIDATION 的最终手数**只被缩一次**（shadow 日志可证）。

### P1 — 把 `belief.verdict` 从仓位惩罚里摘除（消除 §3.3-3）
- **做法**：`config.PROB_ZONE_SIZING["VERDICT_MODE"]` 默认从 `"soft"` 改为 `"off"`；
  保留代码路径以兼容，但在文档中标注「verdict 无方向信息量，不应惩罚」。
- **验收**：`compute_prob_plan` 对同向同宽记录，`soft`/`off` 的 `size_scale` 差异仅由 §2 证据支持的轴解释。

### P2 — 常量与工具退役（消除 §3.3-4）
- 删除或接线 [MC_BULL_THRESHOLD/MC_BEAR_THRESHOLD](file:///home/ubuntu/projects/gemini_ai/config.py#L546-L549)（当前为死常量）。
- 重复/旁路文件移入 `archives/`（`scheduled_runner.py`、`scheduled_runner_v1441.py`、`utils/mc_loader.py`、`utils/mc_loader_local.py`、`mc_analyzer_v2.py`、`mc_zone_analyzer.py`、本地 `fx_monte_carlo.py`），生产目录只留 v3 链路。
- `utils/regime_detector.py`（ADX）**明确标注为 technicals 层、与 MC regime 无关**，禁止在 MC 分支混用。
- **验收**：`grep` 证明生产链路（v3 + interface + prob_zone_sizing + get_mc_data）之外无 MC 读入口。

### P2 — 可观测性落盘（可选，复用审计子程序）
- 将 fx_monte_carlo 的每日审计（§7）产物作为消费侧的**只读对照**，在 run 起手记录一次，
  便于事后核对「算法看到的方向/天花板」是否与数据集一致。

---

## 6. 明确「不做」的事（Non-goals）

- **不改生产者**：`fx_monte_carlo` 的 simulation/segmentation/belief 生成逻辑冻结不变。
- **不改线上行为**：本分支**不合并、不部署**到另一台服务器；仅作设计沙盘与受控实验。
- **不为用而用**：`ann_drift_pct` / `quantiles` / `fib` 在拿到信息量证据前**保持不消费**。
- **不引入新阈值**：τ、1.2% 窄区间门、0.52/0.58 冲突阈值等保持现状，除非本轮评审另有裁定。

---

## 7. 关联交付物与本轮已完成

- **每日审计子程序（已完成）**：`fx_monte_carlo/audit_report.py`
  - 由 `fx_monte_carlo.main()` 在保存统一 JSON 后**顺手调用**（try/except，绝不阻断 MC run）；
  - 产出 `mc_results/audit/audit_<TF>_<stamp>.{md,json}`（regime 分布 / belief 过阈与 NO_EDGE 归因 / STRONG 按方向拆分 / 每货币净头寸 / 过期）。
  - 本设计 §2 的证据即由它产出；**不触碰 consumer（本仓库）**。

---

## 8. 评审决策点（请 owner 裁定）

1. §5 P1 regime 缩仓：选**方案 A**（推荐，单一缩仓点）还是 **方案 B**？
2. `belief.verdict` 是否同意默认摘除（`VERDICT_MODE="off"`）？还是保留 soft 作软惩罚？
3. §5 P2 的退役清单是否一次性执行？是否有文件需保留（如确有离线分析依赖）？
4. 是否需要为「方向/天花板一致性」加一条 **run 起手自检**（比对审计产物 vs 消费视角）？

---

## 9. 与既有文档的关系

- 增量于 [fib_mc_resonance_design_v1.2.md](file:///home/ubuntu/projects/gemini_ai/docs/fib_mc_resonance_design_v1.2.md)（§2.1 三维解耦）与
  [V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md](file:///home/ubuntu/projects/gemini_ai/docs/V3_D_W_MC_POSITION_AND_EXIT_DESIGN_2026-11-20.md)（动态 consume MC 目标）。
- 承接 [REVIEW_2026-11-30_STRENGTH28_CONSISTENCY_FILTER.md](file:///home/ubuntu/projects/gemini_ai/docs/REVIEW_2026-11-30_STRENGTH28_CONSISTENCY_FILTER.md)（补仓一次到位 / 每组单周期选单上限）之后的**下一层：数据源与算法的语义对齐**。
- pipeline 级的修复记录见 [plans/2026-11-30-volatility-gate-mc-pipeline-fixes.md](file:///home/ubuntu/projects/gemini_ai/docs/plans/2026-11-30-volatility-gate-mc-pipeline-fixes.md)。
