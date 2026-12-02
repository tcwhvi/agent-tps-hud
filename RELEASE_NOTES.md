## 下载即用 / Download and run

Windows 10/11。下载 `agent-tps-hud.exe` 双击运行，不需要安装 Python。
如果 SmartScreen 提示"已保护你的电脑"，点 "More info → Run anyway" —— 个人项目没有代码签名证书，源码在仓库里，也欢迎自己 `pythonw tps_overlay.py` 核对。

Win10/11 only. Download `agent-tps-hud.exe` and double-click — no Python needed. The binary is unsigned (individual projects can't get a code-signing certificate), so SmartScreen warns once. The source is in this repo.

## v0.6.1 修复：Codex 工作时实时显示 TPS 并保持闪烁

之前 Codex 一轮没结束时，悬浮窗只统计已完成的轮次，所以长任务会一直显示“暂无完成的轮次”；同时“是否还在生成”看的是 rollout 文件 mtime，而 Windows 上 Codex 持续追加时 mtime 可能滞后，导致行不闪、也不刷新。

现在：

- 生成中按当前轮已完成的模型请求累计实时 TPS（`partial tokens / partial model time`），已完成的轮次仍按原口径进入曲线和统计；
- 活动判断改用 rollout 里最新事件的时间戳，mtime 只做兜底；
- 文件缓存同时看 mtime 和大小，Codex 追加内容但 mtime 不变时也会重新解析。

回归用例：mtime 回拨 400 秒、事件时间仍新鲜时，断言 `generating=True`、实时 TPS 50；事件时间也过期后断言停止闪烁。全量 40 个测试通过。

## v0.6.0 新增：Codex / Antigravity 的 TPS 与统计

悬浮窗从 4 行变成 6 行（190 × 182），新增：

- **C · Codex**（粉色）：读 `~/.codex/sessions/**/rollout-*.jsonl` 的 `token_usage_record`。`output_tokens` 本身已包含 `reasoning_output_tokens`，不再重复相加；单次模型请求耗时 = 本次记录时间 − 上一次工具结果（或本轮 `task_started`）时间，工具执行时间不计入。轮次是否结束看 `task_complete`；标题与父子线程取自 `~/.codex/state_*.sqlite`（`threads` / `thread_spawn_edges`），请求按 `response_id` 去重、fork 复制的历史不重复计数，子代理线程按“一个任务”合并。可选安装 `zstandard` 后，连压缩的 `rollout-*.jsonl.zst` 归档一起统计。
- **A · Antigravity**（青色）：读 `~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript_full.jsonl`，只统计 `PLANNER_RESPONSE`（`status=DONE`），同一 `step_index` 以最后一条记录为准——流式重写和旧轨迹不会重复计数，`CHECKPOINT` 也不当作模型请求。output / input / cache token 均为真值；毫秒级耗时取 `conversations/<id>.db` 里 `gen_metadata` 的首字 + 流式时长（包含 TTFT、不含工具执行），取不到时退回步骤时间戳。标题与 agent 父子关系取自 `conversation_summaries.db`，`image-generator` 等子会话合并进主任务并在弹窗显示 `+N`。
- **显示开关**：右上角 `⚙` 可以选择显示哪些 Agent。隐藏的行会从悬浮窗移除（窗口自动缩短）、停止轮询，并从统计弹窗的列表和汇总里排除；选择持久化在 `~/.agent-tps-hud.json`，默认六家全显示。
- 统计弹窗、整体 TPS、IN / CACHE、7 天 / 30 天、任务合并与曲线逻辑全部沿用现有口径。

口径参考了开源项目 **CC Switch** 的会话日志统计：Codex 按请求去重、Antigravity 按原生库拆分。对齐后，本机 Antigravity 的请求数 / token 与 CC Switch 完全一致（207 requests / 422,738 output tokens / 5,463.1s → 77.4 TPS）；主任务含 3 个 agent 会话，156 calls / 350,435 tok / 4,520.1s → 77.5 TPS；Codex 会话 39,274 tok / 1,175.7s / 73 calls → 33.4 TPS。

新增 8 个 Codex / Antigravity 用例：Codex output 不重复加 reasoning、工具时间不计入分母、`task_complete` 闭合轮次、子线程合并、fork 历史按 `response_id` 去重；Antigravity 原生毫秒耗时、同一 step 最新记录 + CHECKPOINT 排除、agent 会话合并、运行中 120 秒新鲜度。另加 2 个显示开关持久化用例，全量 39 个测试通过。

## v0.5.1 修复：WorkBuddy 跑长工具时既不闪也不出现在任务列表

WorkBuddy 在一次长工具调用里，transcript 可以 7 分钟不写一行、`sessions.last_activity_at` 也停在 8 分钟前，只有 `workspace/sessions/<id>/` 还在持续写入。旧的活动时钟只看前两者，于是这个正在干活的会话被判成空闲（不闪），又因为它一轮都还没收尾（`tokens>0 and model_ms>0` 不成立），弹窗里连任务名都不出现。

现在：活动时钟取 `max(transcript, 子代理文件, workspace 会话目录)`；弹窗行改为按 token 数判定，未收尾的轮次也计入 token（TPS 在没有已完成轮次时显示 `—`）。

回归用例：造一个 transcript 和 DB 时间戳都过期、只有 workspace 目录新鲜的会话，断言 `generating=True` 且任务名出现在列表里；把 workspace 时钟去掉后该用例转红。

## v0.5.0 口径变更：一行 = 一个任务（含子代理）

之前每一行只跟一个会话，子代理完全不算：ZCode 的弹窗被 117 行子代理会话淹掉，你真正的任务只占 1 行；Qoder / WorkBuddy 则直接把子代理的产出漏掉（实测一个任务主会话 3.5MB、其 29 个子代理 9.9MB）。

现在四家统一：**顶层会话 + 它派生的全部子代理 = 一个任务**，TPS、token、曲线轮次都按任务合并；弹窗一个任务一行，行上用 `+N` 标出挂了几个子代理。

关于"并发会不会把数抬高"：不会。分母是各次模型请求耗时之和，不是墙上时间，所以合并值是耗时加权平均速度。实测一个任务：仅主会话 3 轮 / 15,188 tok / 24.6 TPS → 合并后 11 轮 / 286,669 tok / 38.6 TPS；另一个任务合并后 74.4 TPS、`+117`、4.03M token（等于原来 118 行之和，没有重复计数）。

顺带：ZCode 的"生成中"现在看整个任务族（主会话或任一子代理还在写就算），Qoder 的 10 分钟兜底统一成 120 秒。

## v0.4.6 新增：主会话只派活时，按子代理合并出数（已被 v0.5.0 扩展为始终合并）

主会话如果全程在编排子代理、自己一轮都还没收尾，之前那一行只会闪 `—`（因为 TPS 只按已完成轮次统计，而它没有）。现在这种情况把它名下的子代理当一个任务合并：Σ 子代理输出 token / Σ 子代理模型耗时，曲线按每个已收尾的子代理轮取点。主会话一旦收了自己的轮，就只算它自己的，子代理重新排除在外，不会污染它自己的读数。

实测：一个只派活的主会话（自己 0 轮、10 个子代理）合并后 63.7 TPS、58 轮 / 624 次调用、曲线满 24 点。

## v0.4.5 修复：界面上又出现"生成中"三个字

v0.4.4 让主会话在只编排子代理、自己一轮没收尾时正确进入"生成中"，但那条路径没有可用数字，于是走进了一个遗留的文字分支，界面上重新显示出"生成中"。现在这条分支删掉：没有数字就显示 `—` 并让它闪烁，任何情况下都不再出现文字。

## v0.4.4 修复：子代理在跑时主会话不闪 / 跟错会话

- **跟错会话**：ZCode 那一行原来取 `turn_usage` 里最新的 session。轮次表只在轮次结束时才写入，而子代理收尾极频繁，结果这一行跟的是某个 `sess_subagent_*`，不是你正在看的主会话。现在按"主会话 + 其全部子代理"的合并活动挑最新的顶层会话（`parent_id is null`）。
- **主代理派活等待时不闪**：主会话在等子代理时可能几分钟不写一行，v0.4.2 的 120 秒新鲜度只看它自己，于是判成已停。现在生成中 = 该会话及其子代理在 120 秒内还有写入，且这一轮还没收尾（不再依赖"有没有未完成的 assistant 消息"）。
- **首轮在跑时参数错位**：ZCode "暂无完成的轮次"那条返回值少传一个位置参数，`generating` 被塞进了 `active`，导致主会话第一轮在跑时永远不闪。改成关键字参数并带上 `session_key`。
- 已知：主会话如果只在编排子代理、自己一轮都没收尾，这一行的数字仍是 `—`（TPS 目前只按已完成轮次统计）。

## v0.4.3 修复：WorkBuddy 生成中不闪烁、ZCode 长工具链闪烁中断

- **WorkBuddy 正在输出却不闪烁**：两条闪烁信号此前同时失效。运行中的会话在 `sessions` 表里的状态是 `working`，代码只认 `active`，数据库信号永远为假；流式期间 jsonl 还会写入不带 usage 的中间 assistant 消息（工具调用前的输出），任何 assistant 行都会把轮次标记成已完成，文件侧的"进行中"信号也随之失效。现在按 `working` 判定（兼容 `active`），并且只有带 usage 的最终消息才闭合轮次；首条回复尚未产生 usage 时也会闪。
- **ZCode 长工具链闪烁中途熄灭**：生成中判定此前从"最近 5 条消息"里找未完成的 assistant 消息，而工具结果也是消息行——实测一轮里出现过 assistant 之后连续 7 条工具结果，第 5 次工具调用后打开中的 assistant 消息就被挤出窗口。现在先按角色筛出 assistant 再取最新。
- **没有 `part` 表的旧库不再整行报"读取失败"**：part 新鲜度查询失败时自动降级为只看消息时间。

新增 5 个用例：连续工具结果挤不掉窗口、无 part 表降级、中间 assistant 消息不闭合轮次、最终消息闭合轮次、`working` 状态在首条回复前就闪烁。

## v0.4.2 修复：生成中状态两头都不对

- **ZCode 正在输出却不闪烁**：轮次表 `turn_usage` 只在轮次结束时才写入，状态永远只有 `completed/cancelled/error`，所以旧判定 `status not in (…)` 恒为假 —— 这一行的闪烁其实从来没工作过。现在改看 `message` 表：最新的 assistant 消息没有 `time.completed` 就是在生成中。
- **MiMo 已退出却一直在闪**：旧判定是"最后一轮 `finish != stop`"，客户端中途退出就永远停在"生成中"。现在加新鲜度上限：消息和它的 `part` 都超过 120 秒没动就停止闪烁（120 秒沿用 WorkBuddy 已有的窗口）。
- 长回答不会被误停：assistant 消息行的 `time_updated` 在创建后就不动了，所以时钟取"消息与 part 的最新时间"，实测单次模型请求跑 117 秒也不会被误判成已停。

新增 9 个用例覆盖这套判定（含"只看消息时间就会漏掉长回答"这一条）。

## v0.4.1 修复：贴边隐藏后第一次悬停没反应

`wm geometry` 移动请求会被 Tk 静默丢弃（窗口长时间没位移后的第一次请求最容易发生），旧代码发完请求就把状态改成"已展开"，于是程序以为动了、窗口其实没动，也不会再发第二次。现在记下目标位置，在 80ms 心跳里核对窗口真实坐标，没到位就重发，到位后停止。同时修了隐藏态左键只展开不弹统计窗，并把悬停心跳的 `after` 重排移进 `finally`。

## v0.4.0 曲线跨会话

曲线不再被新会话清空：会话切换时保留上一个会话的点，滚动窗口仍是最近 24 轮，新会话第一个点前画一条细竖线作分隔。

## 口径 / Metric

```text
TPS = Σ(输出 token，含思考) / Σ(模型请求耗时，含 TTFT)
```

不含本地工具执行时间；一轮内的多次模型请求全部计入；用户插话立即结束上一轮。

只读本机会话数据，没有任何网络请求，不上传 prompt 或回复内容。
