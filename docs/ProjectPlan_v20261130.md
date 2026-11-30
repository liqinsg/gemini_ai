
# 📑 Project Plan — STRENGTH28 Consistency Filter + Theme Diversification

**Date:** 2026-11-30 | **Scope:** v3 runner only | **Status:** Ready for TRAE review

---

## 一、背景与现状

### 现有系统架构

```
scheduled_runner_v3.py
├── 候选池：JPY/USD/CHF 3组共9对固定标的
├── 入场门：dominance_ratio ≥1.3 → MA共识≥1.8 → MACD对齐 → ATR≥6.0pips → R:R(已关)
├── STRENGTH28：28对K线趋势方向矩阵，当前仅输出展示+简单排序乘子(0.5–1.5)，不参与筛选
├── MC Prob Index：28对概率数据 → 仅缩仓，不挡单
└── 补仓规则：v3.1 — 无仓正常开；同方向有仓+新信号有效→+1MIN_LOT；单次增量≤首仓50%；反向跳过
```

### 问题观察

| 现象                                                                                        | 根因                                                             |
| ------------------------------------------------------------------------------------------- | ---------------------------------------------------------------- |
| GBPJPY通过 dominance，但 GBPCHF 反向大涨 → GBP 并非真弱，只是对 JPY 弱 → **假信号** | 只看单个对的强弱差，不看该货币在全交叉对上的**方向一致性** |
| USD走强 → EURUSD/GBPUSD/AUDUSD全出信号 → 3单≈同方向3倍杠杆，不是分散                     | 多个对共享同一驱动货币 → 形成**主题簇**，无数量限制       |
| EURGBP被误归到某组 → 强强对决被单边主题排挤                                                | 缺少"中性对"识别 — 两边都不是全局最强/最弱时独立评估            |

---

## 二、核心设计原则

- ✅ **门不变**：dominance≥1.3、MA、MACD、ATR — 全部硬门槛不动
- ✅ **池不变**：9对候选生成逻辑不动；STRENGTH28 只做**二次筛选+重排**，不新增标的
- ✅ **不硬凑**：每组最多2个，不够就1个；宁缺毋滥
- ✅ **安全回退**：STRENGTH28 数据缺失 → 全部原样放行，不阻塞、不报错

---

## 三、5项任务明细

### Task 1 — 货币方向一致性

**文件：** `utils/strength_matrix_28.py`

- 对8个主货币，统计其在全部7个交叉对上的K线趋势方向
- `ccy_consistency = max(up_count, down_count) / total_pairs` → 0.5~1.0
- 输出日志：`[CCY-TREND] GBP: UP=3 DOWN=4 → consistency=0.50 (mixed)`

### Task 2 — 一致性增强排序

**文件：** `scheduled_runner_v3.py` + `config_bot.py`

- 新打分公式：

```
adjusted_score =
    0.50 × dominance_ratio      # 主导：现有门槛不变
  + 0.30 × pair_consistency     # Task1产出：base×quote一致性乘积
  + 0.20 × dir_purity           # 趋势差/全局最大差：是不是最优组合
```

- 同分破序：`pair_consistency` → `dir_purity` → `dominance_ratio`
- 配置开关：

```
PAIR_SELECTION_ENABLED = True
WEIGHT_DOMINANCE=0.50 / WEIGHT_CONSISTENCY=0.30 / WEIGHT_PURITY=0.20
```

### Task 3 — 主题聚类与限额

**文件：** `scheduled_runner_v3.py`

- 识别：全局最强货币 `#1`、全局最弱货币 `#8`
- 主题定义：所有以`#1`为强侧的对 = 一个强主题；所有以`#8`为弱侧的对 = 一个弱主题
- 中性对判定：两边都不是`#1/#8` → **独立评估、不占限额名额**（如 EURGBP）
- 限额：`MAX_PER_THEME=2` → 每组按 adjusted_score 降序，只留前2；不足2取实际数量，不填充
- 日志示例：

```
[THEME] USD-Strong (4 candidates) → KEEP TOP 2
  ✓ EURUSD  SHORT — adj=0.81 consistency=0.85 → SELECTED #1
  ✓ AUDUSD  SHORT — adj=0.76 consistency=0.79 → SELECTED #2
  ✗ GBPUSD  SHORT — adj=0.58 consistency=0.48 → THEME LIMIT 2 reached
[NEUTRAL] EURGBP — no dominant currency → evaluated individually
  ✓ EURGBP  SHORT — adj=0.67 → PROCEED (no theme cap)
Final candidates: 5 from original 7
```

### Task 4 — 补仓规则 v3.1

**文件：** `custom_strategy_v3.py` + `config_bot.py`

- ✅ 无同方向仓 → 正常开仓（Dynamic Lot sizing）
- ✅ 有同方向仓+新信号有效 → +1 MIN_LOT，不加倍
- ✅ 单次增量上限：首仓 × 0.5
- ✅ 不突破：MAX_POSITIONS、CROSS_MAX_NET_PER_CCY=2
- ✅ 反向持仓 → 跳过，不锁仓不对冲
- 配置：`POSITION_INCREMENT_ENABLED=True / POSITION_INCREMENT_MIN=1 / POSITION_INCREMENT_MAX_PCT=0.5`

### Task 5 — R:R 闸门放开（仅记录不拦截）

**文件：** `custom_strategy_v3.py` + `config_bot.py`

- `ENABLE_MIN_RR_GATE = False`（默认关闭）
- R:R 仍计算、仍记录到日志/审计 payload，仅不拦截入场
- 可随时切回：设为 `True` 恢复硬门槛

---

## 四、数据流总览

```
STRENGTH28 K线趋势矩阵
    │
    ├── Task1 → ccy_consistency(8个货币)
    │
    ├── Task2 → adjusted_score = 0.5×dom + 0.3×cons + 0.2×purity
    │
    └── Task3 → 主题识别(#1强/#8弱) → 分组排序 → 每组TOP2
        │
        ▼
9对候选池 → dominance≥1.3 → 二次筛选重排 → MA/MACD/ATR门 → Task4补仓规则 → 入场
```

---

## 五、验收标准（TRAE 对照核查清单）

### ✅ 功能验收

- [ ] GBP 方向混乱时 → GBPJPY 排名自然下沉，不被优先选中
- [ ] AUD 方向一致 → AUDJPY 排名靠前，优先入选
- [ ] USD 簇4个候选 → 只保留前2，后2明确日志标注 `THEME LIMIT 2 reached`
- [ ] EURGBP 两边非 #1/#8 → 日志标注 `NEUTRAL`，独立评估不占名额
- [ ] STRENGTH28 数据缺失 → 全部放行，日志提示回退模式
- [ ] 同方向已有仓+新信号有效 → +1 unit，不加倍、不超上限
- [ ] R:R 显示 `gate OFF — recorded only`，不再拦截入场

### ✅ 回归保护

- [ ] dominance≥1.3 门槛未降低
- [ ] MA/MACD/ATR 入场门逻辑不变
- [ ] MAX_POSITIONS=4、CROSS_MAX_NET_PER_CCY=2 风控上限不变
- [ ] 原有测试套件全部通过：`pytest -q → 27 passed`

### ✅ 日志清晰可审计

- [ ] 每个货币输出一致性得分：`[CCY-TREND] XXX: UP=x DOWN=y → consistency=z`
- [ ] 每个主题输出入选/淘汰明细
- [ ] 最终候选数明确标注：`Final entry candidates: N from original M`

---

## 六、提交建议（可直接复制给 TRAE）

> **请通读上述完整计划，对照当前源码 + 最近一轮 live 日志（2026-11-30 07:44 UTC）审核：**
> 1）逻辑是否有冲突或遗漏？2）文件修改范围是否最小化？3）安全回退是否完备？4）验收标准是否可测可验证？
> 审核完成后按 Task 顺序实现，每完成一个 Task 跑一次完整 pytest + dry-run 输出对比日志。

---

直接发 TRAE 就行！这份它能逐条对照代码核对、提问题、估风险、然后按 Task 顺序实现 —— 结构清晰、范围明确、验收可测 👌
