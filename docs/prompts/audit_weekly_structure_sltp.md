# 周线结构 SL/TP 生效审计 Prompt

你是负责审计本仓库外汇策略的资深 Python 工程师。请检查周线结构止损（SL）和周线结构止盈（TP）是否从策略计算路径真正生效，并用可复现的单元测试验证结论。

## 审计目标

确认周线结构 SL/TP 满足以下运行契约：

1. 普通周线结构路径中，BUY 的 SL 以近 N 周低点为锚，SELL 的 SL 以近 N 周高点为锚。
2. SL 在结构锚点外留 buffer；W-ATR 只用于 buffer 和最小止损距离 floor。结构锚点保持不变且 floor 不触发时，ATR 变化不得让 SL 漂移。
3. 普通周线结构路径的 TP 使用顺势方向的下一周线结构，并按 `FRONT_RUN_PIPS` 内缩。
4. 周线结构 SL/TP 计算成功后，后续通用 6R 尾仓代码、日线逻辑或其他分支不得覆盖周线 TP/SL。
5. 周线突破路径与区间结构路径按配置正确分流。突破路径的 SL/TP 来源、W-ATR或周期 ATR依配置工作；不得把失效的身后结构当作顺势 TP。
6. 无效方向、无效/非正 ATR、锚点位于入场价错误一侧、TP 位于错误一侧、R:R 不达门槛时，信号按设计跳过，不生成无效订单。
7. 最终信号字典中的 `stop_loss` / `take_profit` 与计算计划一致；runner 构建订单时把这两个价格传到执行层，没有被重算或丢弃。
8. `ENABLE_ATR_MIN_FILTER` 的日线低波动过滤与 SL/TP 锚定逻辑分开验证，不能误判为 ATR 主导 SL。

## 检查范围

先追踪真实调用链，不要只读纯计算 helper：

- `custom_strategy_v3.py`：周线极值与周线 S/R 取数、W-ATR取数、结构/突破分流、RR门槛、最终 signal dict。
- `utils/find_support_resistence.py`：周线极值与周线 S/R 的数据来源、窗口、空数据和 fallback 行为。
- `utils/strategy_helpers.py`：ATR granularity 是否能传入 W，默认 D 是否仍供低波动过滤使用。
- `scheduled_runner_v3.py` 及实际执行层：信号 SL/TP 是否进入最终 OANDA order payload。
- 对应配置：`W_ANCHOR_LOOKBACK_WEEKS`、`W_ATR_PERIOD`、`ATR_BUFFER_FRAC`、`MIN_SL_BUFFER_PIPS`、`FLOOR_ATR_MULT`、`FRONT_RUN_PIPS`、`MIN_RR`、`W_ENFORCE_MIN_RR`、突破分支设置。
- 现有测试：`tests/test_weekly_structure_sltp.py` 及任何 runner / execution SLTP 测试。

## 验证方法

1. 用代码追踪说明从行情输入到订单 payload 的数据流，列出关键函数和文件行号。
2. 对每个方向（BUY/SELL）各走一组固定输入，手算并断言 anchor、buffer、floor、SL、TP、RR。
3. 做 ATR 扰动测试：在结构距离主导且 floor 不触发时改变 W-ATR，断言 SL 与 TP 不变；另测 floor 触发时 SL 按 floor 变化。
4. 测试普通结构路径和突破路径，确认互不串线，并验证 6R 通用 tail-target 不会覆盖普通周线 TP。
5. 对缺失行情、无效 ATR、锚点错误侧、TP 错误侧和低 RR 做拒绝测试。
6. 如需验证 runner 到订单构造的接线，用 monkeypatch/mock 捕获执行函数参数；不得调用真实 broker、发送真实订单或改动线上环境。
7. 运行最小相关测试集：

   ```bash
   python -m pytest tests/test_weekly_structure_sltp.py -q
   ```

   如触及 runner/执行接线，再追加相关 runner 单测。不要为审计运行会发送真实订单的 smoke test。

## 判断标准

- **PASS**：代码调用链和单测共同证明周线 SL/TP 成为最终信号/订单字段，覆盖普通与突破分支，且关键失败输入安全跳过。
- **PARTIAL**：纯算法通过，但从信号生成到 runner/订单 payload 的接线缺少证明。
- **FAIL**：周线计算未执行、字段被后续逻辑覆盖、错误 timeframe/锚点/TP 被使用，或无效结果仍进入订单。
- 若已有单测只是测 helper，请明确指出它不能证明端到端生效。

## 输出格式

```markdown
# 周线结构 SL/TP 生效审计

## 结论
PASS / PARTIAL / FAIL — 一句话说明范围。

## 调用链证据
| 阶段 | 文件:行号 | 观察到的行为 | 结果 |

## 测试结果
- 命令与通过/失败摘要
- 覆盖到的行为
- 尚未覆盖的接线

## 发现
按严重程度列出问题；每项包含证据、影响和最小修复建议。

## 风险与边界
说明 mock 单测无法证明的事项，例如 broker 接受价格、成交后保护单存在、线上配置一致。

## 最终判定
说明“代码路径生效”是否已证实，以及是否需要受控的沙盘/影子验证。
```

## 约束

- 本任务是代码审计和单元测试；不得合并、部署、连接实盘或发送真实订单。
- 不要把日志中打印了 W-SL/W-TP 当作生效证据，必须检查最终 signal/order 字段。
- 报告事实与推断时分开写；行号以审计时当前工作树为准。
- 如发现 bug，先补能复现 bug 的单测，再做最小修复，并重跑相关单测。
