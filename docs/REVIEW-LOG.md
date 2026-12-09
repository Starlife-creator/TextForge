# 审查与优化追踪表（REVIEW-LOG）

本文是**唯一的追踪表**：候选缺陷 → 复核结论 → 方案 → 实施批次 → 验证结果。
新增候选请直接加行，不要在别处另建清单（避免产生下一个"被遗忘的归档"）。

- 当前轮次：R9（PR #1 合并后的自查），基线提交 `b325bf3`
- 找法：5 路只读并行审计（IO/Windows、并发、密钥链路、测试可达性、前端+外壳）+ 本地复现实验与量纲测量
- 纪律：**代理/文档的结论一律不直接采信**；每条给五选一定档；实测过的才标「实测」

## 0. 本轮流程（自己设计，逐步执行）

| 阶段 | 产出 | 出口判据 |
|---|---|---|
| A 定流程 | 本节 + 本文件成为唯一追踪表 | README 指向本文，不会成孤儿文档 |
| B 复核定档 | §1 表：五选一 + 「该抓它的门禁抓得住吗」 | 每条要么有复现证据，要么写明未复现 |
| C 出方案 | §2：批次、DoD、反向断言、改动清单、§3 明确不做 | 每条改动自带「缺陷装回必红」的用例设计 |
| D 对抗自审 | §1/§2 的修正记录（含我驳回的代理结论） | 每条修正有代码行号或实测支撑 |
| E 分批实施 | 一改动一提交，分支 `fix/review-r9-gates` | 每批后六条闸门绿 + 行尾核对 |
| F 收口 | §4「还有什么没查」+ 记忆归档 | 未复现项标注重测条件，不写成已修 |

回滚方式：一改动一提交，任何一批断言失败 ⇒ `git revert` 该提交（不使用 stash）；
基线绿以 `pytest tests -q` / `ruff check .` / `mypy --config-file mypy.ini .` /
`regression_test.py` / `test_event_stream.py` / `test_e2e_pipeline.py` 六条为准。

## 1. 复核定档表

| ID | 结论 | 证据 | 该抓它的门禁，现在抓得住吗 |
|---|---|---|---|
| R1 闸门处「停止」被当成「确认」 | **仍存在 · 高** | 机制链：[control.py:53-59](../backend/routes/control.py) 把 5 个闸门事件全 set → [state.py:127](../backend/routes/state.py) `while not event.is_set()` 因此不查 `stop_requested` 直接返回 → phase2 之后没有停止检查，[pipeline_runner.py:455-457](../backend/routes/pipeline_runner.py) 的 `check_pause` **只在暂停态才拦** → 整个 phase3（几十次模型调用）跑完才在 :61 抛。实验：事件已置位 + `stop_requested=True` 时 `wait_gate` 实测正常返回 | **抓不住**。`tests/test_gate_timeout.py` 只测超时路径；e2e 的停止场景不在闸门处按停止 |
| R2 `versions.restore` 中途失败删掉唯一副本 | **仍存在 · 高** | [versions.py:126-134](../backend/core/versions.py)：第二次 `shutil.move` 抛错后 `finally` 删掉装着现成品的 `backup_dir`。实测注入一次 PermissionError ⇒ `03_final 还在吗: False`；仅当恢复前那次 `snapshot()` 侥幸成功才可回生，而它在失败时只 warning 返回 None（:51-53） | **抓不住**。版本恢复用例只走成功路径 |
| R3 验收门把 `regen_count` 清零 | **仍存在 · 中高** | [refactor.py:47](../backend/core/refactor.py) 的 `ACCEPT_ABSORB_KEYS` 无 `regen_count`，而 [control.py:231-233](../backend/routes/control.py) 写的是磁盘。实测：磁盘 `{'5': 4}` → absorb+写回后 `None`；`REGEN_MAX_PER_CHAPTER = 3` ⇒ 每过一次门保险丝复位 | **抓不住**。`tests/test_regen_qc.py` 只断言被吸收的那 3 个键 |
| R4 单章重写用 LLM 调用前的旧快照整份盖盘 | **仍存在 · 高** | [refactor.py:300](../backend/core/refactor.py) 无锁读 → `await call_with_retry(...)`（几十秒）→ :345-346 带锁写回**同一个对象**。期间流水线/另一章/验收端点写的任何键都被抹掉。R12 是它的同族 | 抓不住。regen 用例是单发调用，没有并发 |
| R5a 复合键名不脱敏 | **仍存在 · 中** | 实测 `_is_sensitive_key`：`client_secret`/`refresh_token`/`api_secret`/`my_token`/`auth_token` 全 False；`_mask_text` 对 `?key=sk-…`、裸 `key=`、单独出现的 `sk-…`、`https://user:pw@host` 全不遮 | 抓不住。现有用例只覆盖 `api_key`/`token`/`access_token` 拼写 |
| R5b `error_logs`/`last_error` 明文落盘且读侧不遮 | **仍存在 · 中高** | [status.py:131](../backend/routes/status.py) 原样返回；[history.py:92-94](../backend/routes/history.py) 只截断不遮。实测：`401 api_key=sk-live-ABCDEFGHIJ` 进 runs.json 后读侧原样出来，而**同一个字符串**在诊断包里是 `401 api_key=***`（口径不对称） | 抓不住，且 `test_pipeline_recovery.py` 断的是"原样透传"（方向相反） |
| R5c root logger 上的兜底脱敏无效 | **仍存在 · 中高** | [logging_setup.py:22](../backend/utils/logging_setup.py)。实测第三方 logger 的 warning 经 root handler 输出时**明文**——CPython `callHandlers` 只跑各 handler 自己的 filter，不跑祖先 logger 的 filter | 抓不住。#12 的回归只测 `textforge` logger 自己 |
| R5d 历史残留磁盘文件没人扫 | **⏸ 需拍板** | `scrub_models` 只覆盖 progress.json 的 `models`；`runs.json.bak`、轮转 `backend.log.1-5`、`progress.json.bak` 无入口 | 不适用（属"要不要做"，见 §3） |
| R6 占用退避把事件循环睡住 | **仍存在 · 中** | [atomic.py:15-26](../backend/utils/atomic.py) 用 `time.sleep`，而这些写盘就在循环线程上同步执行并持 `progress_lock`。实测注入两次 PermissionError ⇒ 单次写 62.7 ms、同循环 10 ms 心跳最大漂移 52.8 ms；五次全失败上限 ≈620 ms | 半抓住：`test_atomic_winerror5` 断"不抛错"，不断"不卡循环" |
| R7 大书稿下轮询与落盘的成本 | **仍存在 · 中（架构项）** | 实测 27.6 MB：命中缓存的 `deepcopy` 18.8 ms（不复制下限 0.04 ms）、`_summaries_preview` 重扫 313 个文件 49 ms（缓存已命中仍要 stat 313 次）；并发 6 路尾部 119 ms。30.8 MB 全量落盘 96–122 ms，其中 indent 只值 0.4 ms。注释「deepcopy 成本约 1ms」已不真 | 没有这类门禁（无性能守卫用例） |
| R8 左右对照面板永远空白 | **仍存在 · 中** | [App.vue:1443](../src/App.vue) 不带 `name` 请求 → 列表分支只回 `{name,size}`（[status.py:316](../backend/routes/status.py)），而 :2252 渲染 `.text`。全仓 grep 只有一次调用、从不带 `name` ⇒ 我们前三轮加固的 `_read_comparison`（白名单+符号链接）没有任何 GUI 入口 | 后端分支有单测；**前端零组件测试**，所以缺陷无声 |
| R9 外壳与后端数据目录不同源 + 端口 latch 到死端口 | **仍存在 · 中** | [backend.rs:63-79/189](../src-tauri/src/backend.rs) 有 exe-dir/data 分支且 `let _ = create_dir_all` 忽略失败；Python 在同情况下**退回 %APPDATA%**（[appdir.py:44-53](../backend/utils/appdir.py)）→ 两侧算出不同路径，`backend.rs:63-66` 的注释断言是假的。`get_backend_port`(:240-254) 不看 pid/存活，`reap_orphan_backend`(:141-143) 在 pid 已死时直接 return 不删陈旧文件；前端 [backend.ts:31-32](../src/api/backend.ts) 拿到第一个 Ready 就冻结端口 | 抓不住：路径解析依赖 `current_exe`，不可测；Rust 单测只在 Windows 腿跑（且此前被 npm 红吃掉，现已恢复） |
| R10 前端对新字段/503/闸门超时无反应 | **仍存在 · 中** | [App.vue:852-1024](../src/App.vue) 的 switch 无 `gate_timeout` 分支、无 `default`；grep `gate_timeout`/`active_gate`/`waiting_seconds`/`gate_timed_out`/`chapter_detection`/`progress_error`/`503` 在 src 全部 0 命中 ⇒ progress 读不了时接口照样回 200，界面继续显示旧进度 | 抓不住（前端零测试） |
| R11 `_push_preview` 抹掉重拆期间的确认 | **仍存在 · 中（未复现）** | [pipeline_runner.py:374-380](../backend/routes/pipeline_runner.py)：`while True` 每轮开头 `split_confirm.clear()`；重拆（一次 LLM 调用）期间用户点的确认会被抹掉 → 卡到 24 h 门超时。与 ADR-005 的「先 clear 再推送」不变式相互纠缠，改动需谨慎 | 抓不住。闸门驱动只测正常确认路径 |
| R12 control 读盘失败退回旧快照 | **并入 R4** | [control.py:228-230](../backend/routes/control.py) `updated = progress` 后整份写回，同族缺陷，同一次修 | 同 R4 |
| R13 `_ESTIMATE_CACHE` 无锁却经 to_thread 使用 | **仍存在 · 低中（未复现异常）** | 实测两点：`estimate.py` 全文 0 处锁；`routes/start.py` 确实以 `asyncio.to_thread` 调估算。GIL 下多数单步原子，异常未复现 ⇒ 定为「与同仓 `_SUMMARY_CACHE`/`_progress_cache` 口径不一致」的治理项 | 抓不住 |
| X1 缓存按大小写/分隔符两种拼写占两份并喂旧数据 | **误报** | 实测反驳：Windows 的 `Path` 哈希走 casefold，两种拼写命中同一条目（缓存条目数 = 1，`_cache_bytes` = 35 = 一份） | 不适用 |
| X2 `test_atomic_winerror5` 是空守卫 | **误报** | 我用等价变异（`delays = ()`）两轮均在 Windows 上 0.15 s 内变红；它只是 POSIX 腿碰不到该竞争，属平台限定 | 它在 Windows 腿有效 |
| X3 `regression_test.py` 的 home 回退分支任何腿都跑不到 | **误报** | 我在这台 Windows 上抽掉 `APPDATA` 就跑到了：现状 exit 0；去掉 `pop` ⇒ FAIL；退回 `Path(_REAL_APPDATA)` ⇒ `Path(None)` TypeError | 该用例有判别力 |
| X4 「把 deepcopy 挪出锁」是优化 | **测量后判定不做** | 并发 3 路：现状中位 44.2 ms，锁外复制 60.5 ms（GIL 已串行化纯 Python 复制，**更差**）；并发 6 才略好。真正的收益在"不复制"，而下限 0.04 ms 说明要改的是契约不是锁位置 | 已用数字关闭，重测条件见 §3 |

## 1.5 D 阶段对抗审查的处置记录（每条都自己复验过）

| 审查意见 | 我的复验 | 处置 |
|---|---|---|
| 【成立】在 `wait_gate` 出口直接抛 `CancelledError` 会**跳过 `absorb_gate_result`**，而 `run_pipeline` 的 `finally`（[pipeline_runner.py:139-146](../backend/routes/pipeline_runner.py)）总要把内存 progress 整份写回 ⇒ 用户刚拿到 HTTP 200 的确认被静默回退，正是 `absorb_gate_result` docstring 禁止的那个坑 | 读码确认链：端点「先写盘再 set」→ 返回 → absorb → 才轮到下一个停止检查。今天不丢，改早了必丢 | **B1.1 改为「先 absorb 再抛」**，DoD 增加「磁盘必须保留刚做的选择」 |
| 【成立】停止复查若放在 `finally`，会把 `GateTimeoutError` 变成 `CancelledError`（超时分支[:131](../backend/routes/state.py)先置 `stop_requested` 再抛） | 实测：`timeout=0.05` 的 `wait_gate` 抛 `GateTimeoutError`，且此时 `stop_requested=True`；既有 `test_gate_timeout.py:73/:130` 断超时、`:97` 断外部停止 | **B1.1 钉死位置**：只放在 `while` 循环之后，`finally` 只留 `gate_exit` |
| 【成立】`shutil.move` 在目标目录已存在时**不抛错，而是把源目录嵌进去** | 实测：返回 `<dst>/tmpdir`，src 消失，dst 顶层 `['old.txt','tmpdir']` | **B1.3 的成功判据改为「返回值/目录内容等于新内容」**，禁止用 `backup_dir.exists()` 当证据 |
| 【成立】`snapshot()` 失败只 warning 返回 None ⇒ `backup_dir` 成了唯一副本；且 `finally` 的 `rmtree(tmp)`（[:121-122](../backend/core/versions.py)）没带 `ignore_errors`，一个删不掉的 `._restore_tmp` 会让以后每次恢复都进不去 | 读码确认 + `_prune`(:60-74) 会把 `_versions/` 下**所有**目录纳入「保留 N 个」⇒ 不能把救急副本停进 `_versions/` | **B1.3 补三层**：`cur_name is None` 时永不删 backup；回滚本身 try/except 并报出存活绝对路径；临时名带时间戳且清理 `ignore_errors` |
| 【部分成立→已修正】「诊断包 `redact(summary)` 会把 `prompt_tokens` 遮成 `***`」 | 全仓 grep `redact` 只有 6 处调用（history×3、`_cfg_brief`、`models`、status 的 config_drift），**没有任何路径把 `usage` 交给 redact** | 结论不成立，但**陷阱是真的**：`redact()` 是「键命中即 `***`」（[redact.py:46](../backend/utils/redact.py)）⇒ 泛词加宽必须走「键名泛词 + 值形状」联合判定，且不改变 `_is_sensitive_key(k)` 的**单参契约**（[_fingerprint 在 pipeline_runner.py:238 就是单参调用](../backend/routes/pipeline_runner.py)） |
| 【成立】反向用例里的 `token_count` 键在本仓不存在，是我编的 | grep 无此键 | 反向夹具改用真实键：`prompt_tokens`(int)、`completion_tokens`(int)、`tokens`(dict) |
| 【成立】「紧凑 + 保留 fsync」不能靠现有 `pretty=False`（它把 fsync 一起去掉，[atomic.py:49-55](../backend/utils/atomic.py)） | 读码确认 | **B2.3 明确：先解耦 `sync` 参数，再谈序列化口径** |
| 【成立】root 上根本没有 handler（logging_setup.py 只 `addFilter`），而 [main.py:60-63](../backend/main.py) 是「先 import app（setup_logging 已跑完）→ 再 `Config/Server` 触发 dictConfig」⇒ 导入期挂不到 uvicorn 的 handler | 读码确认顺序 | **B1.5 挂点改到 FastAPI lifespan 启动段** |
| 【采纳】e2e 的单一闸门驱动只确认、从不在闸门处按停止（`/api/stop` 只在 done 之后出现一次）⇒ 这条改动没有任何端到端覆盖 | 读码确认 | 批 3 顺带给 e2e 加一个「停在验收门」的场景：断 `stopped` 事件 + `current_phase` 仍为 `phase3_accept` + 刷新后 `_build_resume` 仍能弹回来（这正是今天的用户可见损失：过了门才停 ⇒ 恢复对话框再也回不来） |

## 2. 方案（批次 / DoD / 反向断言）

> 每条都要求：**新用例在改动前必红、改动后必绿**；单文件改动 ≤ 原字节 ×150%；CRLF 文件保持 CRLF。

### 批 1 —— 安全语义，一行到十几行（先做）

| # | 改动 | DoD | 反向断言 |
|---|---|---|---|
| B1.1 ✅ de3d07e | `wait_gate` 增加 `absorb_keys: tuple = ()`：**在 `while` 之后**（不在 `finally`）复查 `stop_requested`；若已置位则先 `await absorb_gate_result(progress, progress_path, list(absorb_keys))` 再抛 `CancelledError`。6 个调用点各自把原来写在下一行的 keys 传进参数（split 门无 absorb，传空）。`finally` 仍只做 `gate_exit` | ①「事件已 set + stop」⇒ 抛 CancelledError 且**磁盘上刚做的选择仍在**；②超时路径仍抛 `GateTimeoutError`（`test_gate_timeout.py:73/:130` 不得变红）；③外部停止路径 `:97` 仍绿 | 三面包围：把出口复查删掉 ⇒ 断言①红；把复查挪进 `finally` ⇒ 断言②红；把 absorb 挪到抛错之后 ⇒ 断言①的"磁盘仍保留"红 |
| B1.2 ✅ 77aafd6 | `ACCEPT_ABSORB_KEYS` 增加 `regen_count` | 磁盘 `regen_count` 在验收门之后仍在；原 3 键行为不变 | 去掉该键 ⇒ 用例红（复刻 R3 实测：`{'5': 4}` → `None`） |
| B1.3 ✅ 6766ec0 + c3346e6 | `versions.restore` 三层改：①成功判据 = `shutil.move` 返回值且 `03_final` 内容等于 tmp（**不能用 exists 当证据**）；②只有替换成功才删 `backup_dir`，`cur_name is None`（快照失败）时**永不删**、把它停下并在返回值/异常里报出绝对路径；③回滚本身 try/except，失败时抛「成品停在 <path>」；临时名改 `._restore_tmp_<ts>` / `._restore_old_<ts>`，预清理带 `ignore_errors`；救急副本**不停进 `_versions/`**（`_prune` 会把它当旧版本删掉），而是把 `._restore_old*` 前缀加进 `routes/output.py` 的 `ARTIFACTS`，让「清空输出目录」能收口 | 注入「第二次 move 抛 PermissionError」⇒ `03_final` 内容 == 改动前；注入「`03_final` 被别的写者重建」⇒ 断言内容是新版而不是嵌套目录；快照失败路径 ⇒ 救急副本仍在且路径被报出 | 还原现有 `finally` ⇒ 第一条红；把判据改回 `exists()` ⇒ 嵌套那条红 |
| B1.4 ✅ 8479996 | `history.upsert` 写 `last_error` 前 `_mask_text`；`/api/status` 的 `error_logs` 走 `redact()`（读侧兜底覆盖历史残留） | 明文 `api_key=sk-live-…` 进 runs.json / status 响应后为 `***`；既有断言（`test_pipeline_recovery.py:165`「最后一条错」、`regression_test.py:792`「炸了」、`:618`「boom-injected」）全部**不受影响**——我已实测这些文本不含凭据形状 | 去掉任一处 redact ⇒ 用例红（写侧 + 读侧两面都钉）；顺带写明：读侧遮罩后若再 upsert 会把遮好的值写回，属可接受自愈 |
| B1.5 ✅ aac41a8 | 把 `SensitiveFilter` 挂到**handler** 上：挂点从 `setup_logging()` 移到 FastAPI **lifespan 启动段**（`main.py:60-63` 是「先 import app、后 `Config/Server` 触发 dictConfig」，导入期挂不到 uvicorn 的 handler），对 `uvicorn.error`/`uvicorn.access`/`httpx` 的每个 handler 各挂一份；root logger 那份保留 | `logging.getLogger("uvicorn.error").warning("api_key=sk-live…")` 经捕获 handler 后为 `***`；`textforge` 自身日志不双份 | 只在 import 期挂 ⇒ 新用例红（正是现状） |
| B1.6 ✅ 33614ab | `_ESTIMATE_CACHE` 加 `threading.Lock`（取/放/淘汰同锁），并把 `move_to_end` 对「已被别的线程淘汰的键」做成 try/except KeyError | 并发预估不再可能抛 KeyError（真实失败模式：缓存满 16 时两线程互踩 `move_to_end`）。**实施修正**：读写整段进锁后 KeyError 分支不可能发生，不加 try/except（加了反而是给不存在的场景兜底）；并且**找到了确定性反向断言**——命中路径那次 `deepcopy` 必须观察到锁被持有，把锁换成 no-op 替身 ⇒ 用例红 | 同上：不再依赖概率压测（原计划「无回退即红」作废，压测降级为辅助用例并如实标注） |
| B1.7 ✅ 5f5fb9f | （实施中发现的新行）`test_atomic_winerror5.py` 原判据「读写各 50 次、双方零异常」在本机 20 跑红 3 ⇒ 拆成注入式确定判据 + 真实节拍并发用例 | 写侧退避语义用注入 `PermissionError` 验证（非 `PermissionError` 必须原样上抛）；并发只钉「写侧零异常 + 永不读到半截 + 终态是最后一次写」。改后 25 跑 0 红 | 把 `_replace_with_retry` 退回裸 `os.replace` ⇒ 2 条注入用例红（已实测，还原字节一致） |

> **批 1 收口（2026-10-29）**：B1.1–B1.7 全部落地。实施中的三处偏离原方案，都已回写进行：
> ① B1.3 的救急副本回收没有做成 `ARTIFACTS` 里的固定名（恢复目录名带时间戳，固定名匹配不上），
> 改为 `ARTIFACT_PREFIXES` + **只认目录**，并在 `/api/output/inspect` 的 `artifacts` 里列出，
> 让界面看得见；② B1.4 除 `history.upsert` 与 `/api/status` 外，还补了**源头** `log_error`
> （`str(error)` 进 progress.json 前脱敏）与 `/api/output/inspect` 两条读面，
> `utils/diagnostics.py` 实测已有整份 `redact(summary)` 兜底，只补了钉住它的用例；
> ③ B1.6 不加 try/except KeyError（读写整段进锁后该分支不可能发生），并找到确定性反向断言。
> 六条闸门 + e2e 全绿：`252 passed, 1 skipped`、ruff/mypy 干净、regression 与 event-stream
> `=== 全部通过 ===`、e2e `=== 全部通过 ===`（exit 0）。回退变异 10 条全部咬住（M1–M8 + 原子门 2 条）。
> 验证范围（批 1）：全量已跑（252 passed + 1 skipped / 耗时未记）；文件级范围未记（历史补记）

### 批 2 —— 合并写与脱敏判定（需要两面断言，设计先行）

| # | 改动 | DoD | 反向断言 |
|---|---|---|---|
| B2.1 ✅ 07f5aa7 | 新增 `merge_progress_write(progress_path, changes)`：写盘前重读磁盘、只并入本次真正改动的键；`regen_single_chapter` 与 `control.py` 的 regen 计数改走它（R4/R12 一并收口） | 两个 regen 并发（stub 掉 LLM 调用）后两章的 QC 结论都在；写盘失败时不再回写旧快照 | 退回「读一次 + 整份写」⇒ 并发用例红 |
| B2.2 ✅ 5c2fde9 | 脱敏判定拆成两层：**精确键名**（`apikey/token/password/authorization/secret/accesstoken/secretkey`）无条件遮；**泛词子串**（新增 `token`/`secret`/`credential`）只在「值是字符串、`strip()` 后长度 ≥16、无空白、匹配 `[A-Za-z0-9_:.\-]+` 或以 `sk-/ghp-/AIza/xox` 开头」时遮。`_is_sensitive_key(k)` **保持单参语义**（`_fingerprint` 就是单参调用，改签名会让它退化成不哈希 ⇒ 明文进指纹）；值形状判定放在 `redact()` 的键分支里 | 正向：`refresh_token`/`client_secret`/`?key=sk-live-…` 被遮；**带尾随换行的全局 api_key 仍被遮**（精确键无条件，App.vue:1113 未 trim 这条真实路径我查过）。反向不得误伤（用**本仓真实存在的键**）：`usage.prompt_tokens=1200`、`completion_tokens`、estimate 的 `tokens` dict、散文 `"每章 token 数量上限 1200"`、`"禁止出现 secret identity 设定"` 原样 | 只放宽键名不管值形状 ⇒ int/dict 反向用例红；把 `_is_sensitive_key` 改成双参 ⇒ `_fingerprint` 用例红（复刻 `test_config_drift_fingerprint.py`） |
| B2.3 ✅ cd7ce2d | **先解耦**：`atomic_write_json(path, data, *, pretty=True, sync=True)`，`pretty` 只管缩进、`sync` 只管 fsync（现状是 `pretty=False` 把 fsync 一起去掉）；随后 progress 写盘走 `pretty=False, sync=True` | 30 MB 上单次写耗时下降 ≥15%（实测 indent 本身只值 0.4 ms，收益来自更小字符串与写盘量），且 fsync 仍在 ⇒ 掉电语义不变。已确认 `progress.json` 无任何人类可读依赖（文档把它当机器状态，测试一律 `json.loads`，ADR-004 只断「心跳不落盘」） | 把 `sync` 默认改成 False ⇒ 新增的 fsync 断言红 |

### 批 3 —— 前端可达性（必须先补最小 vitest，否则同类缺陷还会无声存活）

| # | 改动 | DoD |
|---|---|---|
| B3.1 ✅ 478cff3 | 对照面板：选中项后带 `name` 再取正文（两次请求），列表项类型改 `{name,size}` | vitest：mock fetch 断言两次调用且 `text` 渲染出内容；删掉第二次调用 ⇒ 红 |
| B3.2 ✅ 478cff3 + 562f6b1 | switch 补 `gate_timeout`/`split_ai_start` 分支 + `default`；`fetchStatus` 消费 `progress_error`；`checkRes` 对 503 给「文件被占用，稍后自动重试」并做一次退避重试 | vitest：闸门超时事件渲染出横幅；503 走重试路径；删 case ⇒ 红 |

### 批 4 —— 外壳（`R9`，含可测性重构）

B4.1 ✅ 0bde150 | Rust 侧 `create_dir_all` 失败 ⇒ **不注入** `TEXTFORGE_DATA_DIR`，并把 exe-dir 分支改为「仅当可创建」；B4.2 `get_backend_port` 复用同文件已有的 `probe_port` 做存活探测，`reap_orphan_backend` 在 pid 已死时删除陈旧 `port.json`；B4.3 把路径解析抽成不依赖 `current_exe` 的纯函数以便 `cargo test`（三端腿都能跑）。

> **批 2 / 批 3 / 批 4 收口（2026-10-29）**：
> ① **B2.1** 的实现把 `merge_progress_write(path, mutate)` 做成「重读磁盘 → 把磁盘副本交给
> mutate → 写回」，而不是方案里写的「传 changes 字典」——QC 结论必须对着**刚读到的** batch_qc
> 逐章合并，传字典会把「只属于本章」的粒度丢掉。反向断言改为两条：确定性交错用例（负向对照钉住
> 旧错法）+ 接线守卫（`inspect.getsource` 钉住两条路径确实走 merge，且 R12 的 `updated = progress`
> 不许回来）。
> ② **B2.3** 的收益**取决于键密度**，不是普适百分比：本机 4 万章 + 5000 批的键密集 payload
> （11.7 MB）单次写 259.7 → 189.5 ms（**−27.0%**，字节 −32.7%）；而长锚点为主的 4 MB payload
> 只降 6.2%。真实 progress.json 以章/批次记录为主，落在 27% 这一侧。fsync 与排版解耦后，
> `sync=False` 必须显式传（把 sync 默认改 False / pretty=False 分支不 fsync / 入口退回 pretty,
> 三条变异各自都红）。
> ③ **批 3 没有组件测试环境**（devDependencies 里没有 @vue/test-utils、也没有 happy-dom/jsdom，
> 加依赖要先过决策）。因此 R8/R10 的判据分两层：`fetchComparisonList` / `fetchComparisonText` /
> `postWithBusyRetry` 用 mock fetch 做**行为**单测（33 条用例，其中 16 条本轮新增），
> 「App.vue 是否真的接上」用 `?raw` 源码守卫钉住（删 case、去掉第二次请求、退回裸 apiFetch
> 三种变异各自都红）。这是**已知弱化**，不是组件渲染断言。
> ④ **批 4** 在 Windows 本机跑通 `cargo check`（2.6 s 增量）+ `cargo test`（18 passed，新增 8 条）,
> 两条变异（便携目录建不了也照样选它 / 死端口照样 Ready）各自咬住。
> 验证范围（批 2）：全量未记（历史批；收口块只记了分项数字，未记全量项数与耗时）
> 验证范围（批 3）：全量未记（历史批；收口块只记了 33 条用例，未记全量项数与耗时）
> 验证范围（批 4）：全量未记（历史批；收口块只记了 cargo test 18 项，未记全量项数与耗时）
> **Linux/macOS 腿的 `cfg(not(windows))` 分支本机没编译过**，靠 CI 三条腿覆盖。
> 验证范围（§4 八条复评，2026-11-15）：`cd backend && python -m pytest tests -q`、`ruff check .`、`mypy --config-file mypy.ini .`，加 `regression_test.py` / `test_event_stream.py` / `test_e2e_pipeline.py` 三条脚本，实跑全绿（exit 0）；**项数与耗时以当场输出为准，此处不抄数字**——某次运行的通过数写进历史文档必然漂，且 REVIEW-LOG 不进门禁扫描，漂了没人发现。
>
> **§4「还有什么没查」八条复评（2026-11-15，来源：R2 任务卡 reczz28ZvK6brgKB）**：§4-6 的重测条件**已真实出现**，本轮已补（见下）；§4-3 与 §4-8 的表述与当前事实不符，**原文按 R1 不覆写**，判定留痕于此；其余 §4-1/2/4/5/7 仍成立但不紧急，回来条件见各条原文与本轮周报。
>
> §4-3 判定：**「macOS `.dmg` 的 5 条手工验收」是不存在的前提**。`build-check.yml` 4 个 job（static/e2e 在 windows、backend-check 是 pytest 矩阵含 macos 但不编译 Rust、rust-nonwindows 在 ubuntu）、`release.yml` 3 个 job 全 windows；`src-tauri/tauri.portable.json` 为 `{"bundle":{"active":false}}`，ADR-006 已定「bundle.active=false，发布手工组装的便携 zip」；全仓 grep「手工验收」仅 REVIEW-LOG 该行自身，无那 5 条清单。故不是「没人跑」而是「没有东西可跑」。
>
> §4-8 判定：**macos 半句不实**。`cfg(not(windows))` 的 `libc::kill`（`src-tauri/src/backend.rs` 的 `:161-162`、`:212-214`，依赖 `Cargo.toml` 的 `[target.'cfg(not(windows))'.dependencies] libc = "0.2"`）**已被 ubuntu 腿的 `cargo check` 真编译过**；但 `backend-check` 的 macos 腿只跑 pytest/ruff/mypy，**macOS 从未编译过 Rust**。风险不在「从未编译」，而在 `rust-nonwindows` 是唯一非 Windows 编译腿且没有任何测试盯着它（正是 a52dcd9 治的 silent-skip 形状）。按上轮裁决**不加读 workflow 的静态断言**；回来条件 = `rust-nonwindows` 被删 / 改 runner / 加 `if`，或要做 macOS 分发。
>
> §4-6 已补：`utils/redact.py` 新增 `_URL_CREDENTIAL_PATTERN`——`scheme://user:pw@` → `scheme://***:***@`，要求带 scheme 前缀且同时含 `:` 与 `@`，user/pass 段不含 `/`、空白、`@`，故邮箱、裸 `@`、端口不误咬；`init_progress` 的 `api_config.api_url` 落盘前过 `_mask_text`；`_config_drift` 改用 `_strip_url_credentials` 两侧归一后比较、差异文案也过 `_mask_text`（否则掩码会把「同一地址」误报成「API 地址已变更」）。用例 `backend/tests/test_redact_url_credentials.py` 16 条；变异验证：删掉 `_URL_CREDENTIAL_PATTERN.sub` 那行 ⇒ 7 failed / exit 1，装回 ⇒ 16 passed / exit 0。

### 批 5 —— 零牺牲双引擎状态库（`.tfproj.db`）+ 边跑边审三栏工作台 + AST 架构契约

| # | 改动 | DoD | 反向断言 |
|---|---|---|---|
| B5.1 ✅ 9026a3a | 新增 `backend/core/project_db.py`（`ProjectDB` SQLite WAL 行级引擎，含 `project_meta` / `chapters` / `batches` / `gate_events` / `error_logs` 五表），透明挂载进 `utils/progress_io.py`、`routes/output.py`（登记 `.tfproj.db` / `-wal` / `-shm`）、`core/versions.py` 与 `routes/pipeline_runner.py`（收尾/回滚/清理前执行 `PRAGMA wal_checkpoint(TRUNCATE)` 并释放句柄） | ① `save_progress_dict` / `merge_progress_write` 双写同步，旧目录仅含 `progress.json` 时首次打开自动回灌；② `list_chapters_summary` / `get_chapter_record` / `update_chapter_review` / `record_batch_ready` 单次调用亚毫秒级（零 30 MB deepcopy）；③ `output_clear` 零 `WinError 32` 清理 `.tfproj.db*` 且保留用户文件 | 移除 `checkpoint_project_db` 调用 ⇒ `test_arch_contracts.py` 生命周期 AST 断言与 Windows 句柄清理断言变红 |
| B5.2 ✅ 9026a3a | 新增 `backend/core/text_diff.py`（分句/分段 `compute_chapter_diff`）、`backend/routes/chapters.py`（`GET /api/chapters`、`GET /api/chapters/{chapter_num}/diff`、`POST /api/chapters/{chapter_num}/review`）及 `pipeline_runner.py` 实时 `batch_stream_ready` SSE 推送；`progress_io.absorb_concurrent_review_fields` 在 Phase 3 并发写盘前并回审阅态与单章质检覆盖；同时补齐 `wait_split_confirm`（含 R11）、`wait_fix_review`、`phase3_qc` 三处 ADR-005 顺序 | ① Phase 3 单批完成即推送 `batch_stream_ready` 并标 `ready_for_review`；② 后台跑后续批次期间人工精修前序章节，重跑 `quality.py` 单章质检且不被后续 `_save_progress` 覆盖；③ 路径穿越与无 Token 请求拦截生效 | 去掉 `absorb_concurrent_review_fields` ⇒ 并发精修用例红；把任意闸门 `clear()` 移到 `current_phase` 赋值之后 ⇒ `test_arch_contracts.py` 红 |
| B5.3 ✅ 9026a3a | 新增 `src/api/chapters.ts`、`src/components/ChapterReviewWorkbench.vue`（左栏四维筛选章节树 + 中栏句级对照 Diff / 双栏并排 / 内联精修编辑 + 右栏质检诊断卡片/通过/重写联动）并接入 `src/App.vue`；新增 `backend/tests/test_arch_contracts.py`、`backend/tests/test_project_db_and_streaming_review.py`、`src/chapters.test.ts` | 前端 `vue-tsc` / `eslint` / `prettier` / `vitest`（40 项）与后端六条基线闸门全绿 | 路由内直接同步调用阻塞 I/O 或删掉 `batch_stream_ready` 接线 ⇒ AST 守卫与 `src/chapters.test.ts` 变红 |

> **批 5 收口（2026-11-18）**：双引擎架构保留了 `progress.json` 的纯文本可检视性与 100% 旧测试/旧目录兼容，同时消除章节级查询与边跑边审对大 JSON 的重复解析与深拷贝开销；全部 5 个人工闸门现均由 AST 契约强制保证 `clear()` 早于阶段落盘。
> 验证范围（批 5）：全量已跑（326 项 / 耗时 8.10s）

### 批 6 —— 全书设定一致性与缝合巡检检索 + 键盘流审校工作台 + O(1) 状态审校汇总

| # | 改动 | DoD | 反向断言 |
|---|---|---|---|
| B6.1 ✅ 36ab81b | `backend/routes/chapters.py` 新增 `GET /api/chapters/audit`（经 `asyncio.to_thread` 卸载并纳入 `test_arch_contracts.py` 阻塞调用守卫）：跨章核查 `forbidden_canon` 禁设泄露、`name_map` 未替换旧称、极端篇幅压缩/膨胀（`<60%` / `>145%`）、`stitch_anchors` 高改动率与 `stitch_failures` 边界跳过，并支持可选 `?q=` 关键词全文检索返回匹配章号、次数与上下文摘要 | ① 检出禁设、旧名、压缩、膨胀与缝合异常并返回分类计数；② `?q=` 大小写无关检索命中并返回片段预览；③ 路由阻塞调用受 AST 门禁约束 | 移除 `asyncio.to_thread` 卸载 ⇒ `test_arch_contracts.py` 红；删任一巡检分类 ⇒ `test_chapters_audit_detects_forbidden_old_name_length_and_stitch_anomalies` 红 |
| B6.2 ✅ 36ab81b | `src/api/chapters.ts` 与 `src/components/ChapterReviewWorkbench.vue` 新增全书正文检索与「🔍 设定与篇幅巡检」面板、`audit` 异常筛选页签、左栏/右栏命中摘要卡片，以及纯函数化键盘流快捷键（`J`/`K` 或 `Alt+↑↓` 切章、`1`/`2`/`3` 切换视图、`A` 通过/撤回、精修框内 `Ctrl+S`/`Cmd+S` 保存并重跑质检）与顶栏快捷键图例 | ① `vitest` 42 项（含检索鉴权编码、五维交集筛选、键盘流映射与输入框防误触守卫）全绿；② `vue-tsc`、`eslint`、`prettier` 零报错 | 放开输入框内单键拦截 ⇒ `resolveWorkbenchShortcut` 反向防误触断言红；删巡检或快捷键接线 ⇒ `src/chapters.test.ts` 源码守卫红 |
| B6.3 ✅ 36ab81b | `backend/core/project_db.py` 新增单条 SQL 聚合 `get_review_summary()`，`backend/routes/status.py` 在 `.tfproj.db` 存在时以 `<1ms` 向后兼容附带 `review_summary`，`src/App.vue` 顶部运行进度栏实时展示「已审校 X/Y 章」并与工作台审定事件联动 | ① 空目录不越权创建 `.tfproj.db`；② 有进度目录经 `/api/status` 返回精确 `total/ready/approved/edited` 汇总且随审阅实时更新 | 去掉 `status.py` 的 `review_summary` 聚合返回或 `App.vue` 接线 ⇒ 前后端集成用例同红 |

> **批 6 收口（2026-11-18）**：补齐 60–300 章长篇书稿审校的跨章设定/改名/篇幅/缝合一致性巡检与全文秒级检索，工作台支持免鼠标全键盘流审校，且 `/api/status` 直接从 SQLite WAL 索引毫秒级捎带审校进度，前后端十道门禁全部一次通过。
> 验证范围（批 6）：全量已跑（328 项 / 耗时 9.13s）

### 批 7 —— 现代东方书卷与铅字工坊视觉体系焕新 + 宣纸/墨砚双主题令牌 + 衬线手稿审校体验

| # | 改动 | DoD | 反向断言 |
|---|---|---|---|
| B7.1 ✅ 18d8343 | 重构 `src/styles/shared.css`、新增 `src/theme.ts` 并挂载 `src/main.ts`：建立昼境「宣纸昼光」（`--tf-bg: #f6f3ec`、青黛 `#264653`、朱砂印 `#b5493a`、青玉 `#2b6e53`）与夜境「墨砚夜读」（`[data-theme="dark"], html.dark`、`--tf-bg: #131417`、低眩光批注色）双套 CSS 自定义属性令牌体系，配置衬线手稿字体栈 `--tf-font-serif`、等宽数字 `tabular-nums`、毛玻璃弹窗动效与 `<kbd>` 键帽原语；`localStorage['tf-theme']` 持久化并向后兼容旧版 `textforge_prefs_v1.darkMode` | ① 首帧挂载前同步写入 `data-theme` 与 `.dark` 且零内联脚本（严守 Tauri CSP）；② `tf-theme` 显式读写与旧版配置回退经单测验证 | 移除 `shared.css` 令牌或主题同步逻辑 ⇒ `src/theme.test.ts` 变红 |
| B7.2 ✅ 18d8343 | 焕新 `src/App.vue` 工坊顶栏与配置/进度双栏：顶栏新增朱砂「文炼」印记、五阶书卷工序胶囊步进条（`拆书 · 诊断 · 蓝图 · 重构缝合 · 成书`，由纯函数 `computePipelineSteps` 驱动）、青玉审校进度徽章及「`☀ 宣纸` / `☾ 墨砚`」主题切换；补齐此前遗漏的 `HistoryModal` 与 `VersionsModal` 显式组件导入；配置区升级分区导览、快捷预设胶囊与铅字票据式「预估本次」卡片 | ① `vue-tsc`、`eslint`、`prettier` 零告警；② 既有 SSE/503/对照接线守卫与新增 7 子组件导入守卫全绿 | 漏导入任一弹窗组件或退回旧版 `#2d3748` 硬编码 ⇒ `src/theme.test.ts` 源码守卫红 |
| B7.3 ✅ 18d8343 | 焕新 `src/components/ChapterReviewWorkbench.vue` 与全部 6 个子组件（`GateModal.vue`、`HistoryModal.vue`、`VersionsModal.vue`、`QualityModal.vue`、`RunStats.vue`、`SettingsModal.vue`）：中栏升级为 15.5px / 1.88 行高衬线手稿纸张与青玉/赭红柔和句级批注，右栏新增篇幅健康比例条与 `<kbd>` 键帽速查卡，全量消除 `#fff`/`#f9fafb` 硬编码补丁 | ① `vitest` 6 文件 48 项全绿（0.25s）；② 后端零 `.py` 改动，`mypy` 53 文件零报错，`pytest` 契约与单测通过 | 移除 `--tf-font-serif` 或批注令牌 ⇒ `src/theme.test.ts` 与 `src/chapters.test.ts` 变红 |

> **批 7 收口（2026-11-18）**：完成全站「现代东方书卷与铅字工坊」视觉升级与宣纸/墨砚双主题无缝贯通，同时修复 `App.vue` 漏导入 `HistoryModal`/`VersionsModal` 的隐性问题；前端四道门禁（`vue-tsc`、`eslint`、`prettier`、`vitest` 48 项 0.25s）全绿，后端零 `.py` 改动（`mypy` 53 文件全绿，本机受限沙箱下除 2 处系统 `_wmi`/`_ssl` DLL 限制外的 `pytest` 313 项 3.97s 全绿，合计实跑 361 项）。
> 验证范围（批 7）：全量已跑（361 项 / 耗时 4.22s）

## 2.9 批 8：2026-12-08 外部审计全面修复（分支 fix/audit-full-remediation）

| 条目 | 内容 | 验证 | 回归钉 |
|---|---|---|---|
| H1 输入门禁+逐文件物化 | 单文件 100MB/总量 200MB 上限（可配），phase0 多文件逐个读→写→释放 | `tests/test_input_size_gate.py` | 改小上限后构造超限输入应被拒 |
| H2 运行时哈希锁 | requirements.txt 全量哈希重生（368 条） | 全新 venv 实测安装+全量测试 | 锁文件与 .in 不一致时 CI 安装失败 |
| H3 canon 并发+DB 对账 | 波次末单点合并 canon；progress 哈希对账 + db_sync_warning 上报 | `tests/test_wave_canon_and_db_reconcile.py` | 并发批内再现 load/save canon 即视为回归 |
| M1/M2 探测口径+脱敏 | proxy/ssl_verify 透传、URL 校验、日志/回显 URL 剥凭据 | `tests/test_system_probe_hardening.py` | 带凭据 URL 出现在日志即回归 |
| M5/M6/M7 字段边界 | 温度/长度/条数上限 + history 报错口径 + 前端不再落盘 proxy | `tests/test_config_hardening.py`（M6） | 超限字段被接受即回归 |
| P0-1 EPUB 前端开关 | 优化项新增 EPUB 勾选并透传 export_epub | vue-tsc/vitest 全绿 | body 缺 export_epub 即回归 |
| P1-1 canon 自动抽取 | 每波一次抽取：新人物/状态/新伏笔/回收，注入排序带陈旧度 | `tests/test_canon_extract.py` | 抽取失败必须返回 None 不崩流水线 |
| P1-3 成本账本 | 按批 token 记账 + /api/status cost_ledger + 前端账本表 | `tests/test_cost_ledger_and_statement.py` | 分项之和须与总量对平 |
| P1-4 AI 参与声明 | finalize 生成声明 txt + EPUB 首章 | 同上 | 声明缺失即回归 |
| P2-1 去 AI 味润色 | polish_level off/light/standard + 校验回滚 | `tests/test_polish.py` | 校验不过必须整章回滚 |
| M4/L4 工具链 | dev 依赖升级+哈希锁、CI dev 扫描转阻断、mypy 严格段扩 3 模块、engines.node | 三门实测（新工具链） | B904 存量 30 处仍豁免，独立治理 |
| L1 静默异常补日志 | 点名 3 处 + 同类 3 处补 debug/warning | pytest 全绿 | — |
| L2/L3/L5 | run_id 校验统一、版本复制拒符号链接、文档漂移 3 处 | `tests/test_versions_symlink_and_run_id.py` | — |

> **批 8 收口（2026-12-08）**：后端 pytest 360 passed/1 skipped（基线 329）、ruff 全过、mypy 0 errors、regression/event-stream/e2e（147 项）全过；前端 vitest 48、vue-tsc 0、生产构建成功。**未落地**：① 巨型文件拆分（App.vue 3827 行、refactor.py 1231 行）——机械大重构需独立批次并配 UI 回归，本轮只完成 _check_run_id 去重；② ruff B904 存量 30 处（raise_internal_error 模式需逐处判定 from 语义）；③ canon 人物关系网/地点物品自动维护（模块自述的后续项，需图结构设计）。

## 2.10 批 9：2026-12-08 第二轮审计（R2）全面修复（分支 fix/audit-r2-remediation）

| 条目 | 内容 | 验证 | 回归钉 |
|---|---|---|---|
| R2-01 canon 注入预算 | 伏笔 45% 预留+双向借用、已退场人物降级、已回收伏笔默认不注入、换行计入预算 | 模拟复测：35 人/25 伏笔场景伏笔注入 0→可达（总长 ≤1200）；60 章场景未回收伏笔 0/30→11/30 | `tests/test_canon.py` 注入率断言 |
| R2-02 伏笔按 ID 回收 | 抽取按 id 回收+partial 部分回收态；子串匹配降为兜底、多命中不自动推进；新伏笔登记相似度去重 | `tests/test_canon_extract.py` | 描述子串多命中时自动推进即回归 |
| R2-03 canon 合并语义 | identity 可更新、status 改 status_history 追加、别名统一索引、未命中更新进 pending_updates、截断打 warning | 同上 | status 被整串覆盖即回归 |
| R2-04 成本账本补账 | canon 抽取/AI 拆章 usage 回传（stage 记账）、账本 stages 明细、差额 discrepancy 标记、无 usage 时 estimated 估算 | 合成复测：10 章口径低估 17.9%→0.0%（首轮实测基线 12.7%）；`tests/test_cost_ledger_and_statement.py` | canon/split_ai 调用不入账即回归 |
| R2-07 波内逐批落盘 | 结果循环内每批成功立即 _save_progress | `tests/test_wave_persist_r2.py`（无修复时失败） | 波内后批失败时已完成批不在盘即回归 |
| R2-08 BAD 硬门 | 空章/缺章落盘前拦截，不标 phase3_done、抛可恢复错误 | `tests/test_bad_chapter_gate_r2.py` | 空章进 completed_files 即回归 |
| R2-09 sidecar 双开 | 旧实例存活（TCP 探测）时新实例写 boot 日志退出，不抢 port.json | `tests/test_sidecar_single_instance_r2.py` | 用 os.kill(pid,0) 探测即回归（Windows 误杀） |
| R2-10 阶段名归一 | phase3→phase3-1 等映射、落盘断言、phase3 入口防线 | `tests/test_progress_migration.py` | 未知阶段名被落盘即回归 |
| R2-11 canon 瘦身 | 出场改首/最近/次数计数、已回收超 10 条归档 canon_archive.json、next_fid 防 ID 碰撞、抽取档案段 3000 字封顶 | `tests/test_canon.py` | 归档后新伏笔 ID 与已归档碰撞即回归 |
| R2-12 发布链锁定 | actions 全 pin commit SHA、PyInstaller 走哈希锁、顶层权限降 read、pip-audit 固定版本、.gitignore 补密钥规则、package-lock 版本对齐 | YAML 解析+check-ignore 实测 | 浮动 tag/浮动 pip install 回潮即回归 |
| R2-13 成品元数据 | EPUB 透传作者+dcterms:modified、DOCX 核心属性写全、AI 声明进合并终稿（txt 末页/docx 首页） | `tests/test_metadata_r2.py` | dc:creator 恒空即回归 |
| R2-14 诊断包隐私 | 路径掩码用户名、错误日志截断 500 字+URL 只留 host；K3 token 口径注释修正 | `tests/test_diagnostics.py` | 用户名出现在诊断包即回归 |
| R2-15 e2e 假红 | 完成口径统一 wait_done、status 改轮询 | e2e 147/147 连续三轮全绿 | 单次采样断言回潮即回归 |
| R2-05/06/16/17 前端 | status 轮询等值守卫+空闲退避、长列表分段渲染、日志 300 行窗、diff 端点轻量响应（实测 −37.5%）、apiFetch 30s 超时、异步组件分割（主包 190.85→147.40 kB） | vitest 48、vue-tsc 0、生产构建 | 主 chunk 回到单文件即回归 |
| §3.1 关系网最小形态 | persons.relations 独立通道+history、assets 地点/物品台账 | `tests/test_canon_extract.py` | 关系再挤进 status 即回归 |
| §3.2 拆分第一步 | refactor.py 1362→992 行：提示词簇→refactor_prompts.py、连续性函数→refactor_context.py（再导出兼容） | pytest/mypy/ruff 全绿 | — |
| 死代码 | 约 50 行无调用代码删除（逐个 grep 核验） | 全量测试全绿 | — |

> **批 9 收口（2026-12-08）**：后端 pytest 389 passed/1 skipped（批 8 基线 360）、ruff 全过、mypy 0 errors（58 文件）、regression/event-stream/e2e（147 项）全过；前端 vitest 48、vue-tsc 0、生产构建成功（主 JS 147.40 kB）。**未落地**：① 巨型文件拆分剩余步骤——Workbench 样式三分与子组件抽取、App.vue composables 化（usePrefs 先行）、regen 簇外移，属机械大重构后续批次；② ruff B904 存量 30 处——按 R2 §3.3 保持独立治理，不机械改写（raise_internal_error 模式需逐处判定 from 语义）；③ 前端弹窗 focus trap/焦点恢复（F-12）与 CSP connect-src 收紧（随机端口下无法枚举，维持 localhost 通配并记录在案）。

## 2.11 批 10：2026-12-09 第三轮审计（R3）全面修复（分支 fix/audit-r3-remediation）

五路分项审计共 75 项新发现（P1 canon/账本 15、P2 流水线/导出 19、P3 接口/安全 19、P4 前端 11、P5 测试/工具链 11；高 9 / 中 33 / 低 33），逐项报告见仓外 `~/workspace/repo-audits/textforge-audit-r3.md`（R3 编号与 P 编号映射）。

| 条目 | 内容 | 验证 | 回归钉 |
|---|---|---|---|
| R3-P1 canon/账本（15 项） | pending_updates 落盘消费、regen 消耗入账、预算互借救饿死、归档阈值与提示词截断修正等 | `tests/test_canon_r3.py`、`test_cost_ledger_r3.py`、`test_regen_usage_r3.py`、`test_api_usage_r3.py` | pending 再次无人消费即回归 |
| R3-P2 流水线/导出（19 项） | 无空行长章虚拟化、版本满 10 恢复、polish 温度接线、EPUB/缝合/终稿边界、提示词哈希注册表 | `tests/test_splitter_r3.py` 等 9 个 r3 测试文件 | 提示词文本变更未重登记哈希即回归 |
| R3-P3 接口/安全（19 项） | finally 落盘 run 守卫、restore 白名单、DB 损坏自愈、路径键规范化、SSE 脱敏与订阅上限、端口文件独占认领、输入封顶 | `tests/test_*_r3.py` 共 12 个文件 | DB 损坏再抛 DatabaseError 即回归 |
| R3-P4 前端（11 项） | 非 diff 模式切章拉全文（防跨章污染）、SSE 重放闸门守卫、快捷键排除按钮焦点、fetchStatus 代次、三处慢响应代次守卫、重启去假报、异步组件兜底、日志截断明示、prefs 夹值、sse 单测 | vitest 52、vue-tsc 0、生产构建 | 轻量响应再降级全文即回归 |
| R3-P5 测试/工具链（11 项） | chapter_ai/context_probe 迁 pytest（0%→86%/62%）、control/finalize 补用例（15%→32%/18%→53%）、canon 预算挤压用例、mypy 全局 check_untyped_defs+删自家包 ignore 后门（修 25 错误）、版本口径统一 3.12、.gitignore 补私钥规则、AGENTS.md 口径修正 | mypy 0 错误、pytest 全量 | check_untyped_defs 关回去即回归 |

> **批 10 收口（2026-12-09）**：后端 pytest 499 passed/1 skipped（批 9 基线 389）、ruff 全过、mypy 0 errors（58 文件，全局 check_untyped_defs 已开）、regression/event-stream 全过、e2e 以净化 no_proxy 环境本机 Linux 重跑定性（结果见仓外报告）；前端 vitest 52、vue-tsc 0、生产构建成功。**未落地**：① P3-02 run_id 全面强制必填（需 e2e 同步改造）；② P3-14 整表重写改增量（已落 (mtime,size) 字数缓存）；③ P5-02 phase3/pipeline 本体假 LLM 夹具；④ P5-08 依赖重锁（含 mypy 2.x 大版本）留独立批次；⑤ workflow 改动（覆盖率门槛/三平台脚本/分支触发）提取至仓外 `tf-r3-build-check.yml.txt`；⑥ 遗留：regen 簇外移（与 refactor 内部深耦合）、Workbench 样式拆分、App.vue composables 化、B904 存量 30 处、CSP 收紧、组件挂载测试（缺 @vue/test-utils）。

## 2.12 批 11：2026-12-09 R3 分支 CI 收绿（分支 fix/audit-r3-remediation）

PR #4 首次 CI（run 48267345523）四条腿红：static 的 `format:check`、rust-nonwindows 的 `cargo audit`（8 个漏洞）、backend 的 Windows/macOS `pip install -r requirements-dev.txt`（`--require-hashes` 下缺平台依赖）。本批只修这三处，不动业务代码。

| 条目 | 内容 | 验证 | 回归钉 |
|---|---|---|---|
| R3-CI-1 排版 | `src/App.vue`、`src/api/sse.test.ts`、`src/components/SettingsModal.vue` 按 Prettier 重排（只改排版，不改行为） | `npm run format:check` 全绿、`npm run lint` exit 0、vitest 52 项通过 | 三文件再出现格式差异即 CI 红 |
| R3-CI-2 dev 锁平台依赖 | 补 `pefile==2023.2.7`（win32）、`pywin32-ctypes==0.2.3`（win32）、`macholib==1.16.4`（darwin）、`colorama==0.4.6`（win32），带 `sys_platform` 标记与 sha256 | 本机 `pip install --dry-run -r requirements-dev.txt` exit 0；PyPI 查这 4 个包漏洞数均为 0 | 去掉任一条 ⇒ Windows/macOS runner 的安装步骤红 |
| R3-CI-3 Cargo.lock 漏洞 | cookie 0.18.2→0.18.3、quinn-proto 0.11.18→0.11.19、quinn-udp 0.5.15→0.5.16、serde_json 1.0.151→1.0.157、url 2.5.8→2.5.9、form_urlencoded 1.2.2→1.2.3（url 2.5.9 的新下限）；锁内 textforge 0.13.1→0.13.2 与 Cargo.toml 对齐 | 6 个 checksum 逐条对照 crates.io 索引一致；OSV 核 8 条 RUSTSEC 的 fixed 版本均 ≤ 新版本；`cargo check` / `cargo test` 离线 exit 0、18 项通过、锁文件未被 cargo 改写 | 任一条退回旧版本 ⇒ `cargo audit` 红 |
| R3-CI-4 Windows mypy | `os.startfile` 的 `# type: ignore[attr-defined]` 补 `unused-ignore`（R3 打开 `warn_unused_ignores` 后，win32 平台上该忽略变多余，windows-latest 的 mypy 步红） | mypy 1.19.1 / 1.13.0 在 win32/linux/darwin 三平台各 58 文件 0 错误；ruff 全过 | 去掉 `unused-ignore` ⇒ Windows mypy 步红 |
| R3-CI-5 DB 自愈 | `_open_conn` 失败即关闭连接：原先损坏文件句柄未关，隔离改名在 Windows 撞 WinError 32，自愈必失败（Linux 可改名已打开文件，只在 Windows 复现）；`test_current_output_directory_allowed` 补桩 `os.startfile` | 本机 Windows `pytest tests -q` 491 passed / 9 skipped、regression 与 event-stream 全过 | 关掉失败分支的 `conn.close()` ⇒ 损坏 DB 用例在 Windows 红 |

> **批 11 收口（2026-12-09）**：五个提交 ✅ c199036 / ✅ 6a9c412 / ✅ 0ef7a86 / ✅ a5bcf78 / ✅ 0db07e2 各只动一处。**未落地**：19 条 `cargo audit` 警告级条目（3 unsound / 10 unmaintained / 6 yanked）未处理——`cargo audit` 今日不因其失败，其中 glib ≥0.20 要 tauri 2.13 全栈升级，留独立批次；本机受限沙箱下的 9 项 skip（POSIX fsync、符号链接、权限、CI 专属）与 2 项最初红（已由 R3-CI-5 修掉）见上表；P5-08 依赖重锁（含 mypy 2.x）仍按批 10 收口留独立批次。

## 2.13 批 12：2026-12-09 依赖全量刷新（分支 fix/dep-refresh）

批 10 收口留下的 ④ P5-08 依赖重锁（含 mypy 2.x）与批 11 留下的 19 条 `cargo audit` 警告级条目，本批一并处理：能升的升到最新兼容版，升不了的写明原因与重测条件。

| 条目 | 内容 | 验证 | 回归钉 |
|---|---|---|---|
| R3-P5-08a Cargo 依赖 | `cargo update` 一次升到最新兼容版：tauri 2.11.5→2.13.0、wry 0.55.1→0.58.2、tao 0.35.3→0.38.0、gtk 0.18.2→0.19.0、glib 0.18.5→0.22.11、webkit2gtk 2.0.2→3.1.0、tokio 1.53.1→1.54.1、rustix 1.1.5→1.1.6、serde 1.0.229→1.0.230、pin-project-lite 0.2.17→0.2.19、yoke(-derive) 0.8.3→0.8.4、urlpattern 0.3.0→0.6.0；proc-macro-error 与 unic-* 整条移除。直接依赖跟进：reqwest 0.12→0.13（外壳只对 127.0.0.1 发 plain HTTP，不开任何 TLS feature，锁里不再有 rustls/ring/quinn）、windows-sys 0.59→0.101。锁内包数 522→464 | `cargo check` 0 warning、`cargo test` 18 项通过、锁文件未被 cargo 改写；本机 `cargo audit` 警告级条目 19→4、yanked 0 | 任一条退回旧版本 ⇒ `cargo audit` 重新出现漏洞或 yanked 警告 |
| R3-P5-08b 后端哈希锁 | 两份锁改用 `uv pip compile --universal --generate-hashes` 生成，一次解析覆盖 Windows/macOS/Linux；升级 mypy 1.19.1→2.4.1、ruff 0.14.10→0.17.6、pytest-asyncio 1.3.0→1.5.0、pytest-cov 7.0.0→7.1.0、pyinstaller 6.12.0→6.22.3、fastapi 0.141.1→0.166.0、uvicorn 0.53.0→0.56.0、httpx 0.28.1→0.29.0、pydantic 2.13.5→2.14.4、chardet 7.6.0→7.7.0 | 全新 venv 按哈希校验安装后：ruff 全过、mypy 三平台 0 错误、pytest 491 passed/9 skipped、regression 与 event-stream 全过、e2e 147 项全过、PyInstaller onedir 打包的 sidecar 实跑 `/api/health` 200；OSV 查 45 个钉死版本 0 漏洞；fastapi 0.166 自带遥测默认不启用（enabled=False） | 去掉 `--universal` ⇒ Windows/macOS 的 `--require-hashes` 安装红 |
| R3-P5-08c mypy 2.x 适配 | `routes/chapters.py` 的 `search_res` 显式标注 `dict[str, Any]`（mypy 2.x 把三目两个分支并成 `Any | object`） | mypy 2.4.1 与 1.19.1 在 win32/linux/darwin 均 0 错误 | 去掉标注 ⇒ mypy 2.x 报 operator / arg-type |
| 文档 | README 的锁生成命令由 pip-compile 改为 uv，并写明 `--universal` 的必要性 | — | — |

> **批 12 收口（2026-12-09）**：四个提交 ✅ fa079cd / ✅ c1f9e24 / ✅ 716ef34 / ✅ 8384716。`cargo audit` 警告级条目 19→4（8 个漏洞已在批 11 清零）。**未落地**：剩下 4 条 unmaintained 均无修复版本——`chrono 0.4.45`（serde_with 的可选依赖，任何 target 都不编译，只存在于锁里）、`zbus_names 4.3.5` / `zvariant 5.15.1` / `zvariant_derive 5.15.1`（tauri-plugin-single-instance → zbus 5，仅 Linux；zbus 6 已弃用这三者，但插件要求 `^5.9`）。**重测条件**：tauri-plugin-single-instance 放宽到 zbus 6、或 serde_with 去掉 chrono 可选依赖时立即复测。本机 MSVC 在 `/Z7` 下对 ring 的 `curve25519.c` 报 D8050，用升级前的锁在同一 worktree 同样复现，属本机环境而非本次升级引入。

## 3. 本轮明确不做

- **状态拆分 / 单写者队列**（R6+R7 的正解）：需要改 `progress_lock` 的所有权模型，属架构项，需拍板后单开一轮；本轮只落 B2.3 这种不动模型的半步。**重测条件**：若 `progress.json` 实际尺寸分布中位数 > 30 MB，或 `/api/status` p99 > 200 ms，必须启动。
- **"deepcopy 移出锁"**：X4 实测更差，禁止做。
- **历史残留文件清扫**（R5d）：会删用户 `logs/backend.log.*`、`runs.json.bak`，属数据处置，需产品拍板；若做，必须先给出「将删除哪些文件、可否撤销」的界面确认。
- **对照列表返回正文**：退回载荷膨胀问题，与既有按需加载设计冲突（改前端，见 B3.1）。

## 4. 还有什么没查（收口时接着查）

1. 五路审计只覆盖了后端 IO/并发/密钥/测试/外壳契约；**流水线算法层**（`stitch` 面积、`budget` 预算、`quality` 阈值来源）未审。
2. `dist/backend/_internal` 里 vendored 的 fastapi/h11 源码含 TODO/FIXME，属第三方代码，本轮未判定版本是否落后上游。
3. release.yml 只出 Windows：macOS `.dmg` 的 5 条手工验收长期无人代跑。
4. 前端只有 4 个 vitest 文件（`src/*.test.ts`），界面态（弹窗、闸门、进度条）无任何自动断言——本轮 B3 是最小补齐，不是补齐完毕。
5. e2e 走本地 HTTP mock LLM，**TLS 路径与真实模型错误文本**（正是 R5b 的来源）从未被真实覆盖。
6. R5a 只做到「泛词键名 + 值形状」这一层：`https://user:pw@host` 这类 URL 内嵌口令**仍不遮**。
   本轮砍掉的理由是它需要一组独立的反向用例（`key=value` 形态太宽，容易误咬正文里的 URL），
   且本仓没有任何路径把带口令的 URL 写进日志/注册表。**重测条件**：一旦出现「把带凭据的 URL
   存进 config/models 表」的真实入口，立刻补。
7. 界面**渲染**层仍无断言（批 3 是行为单测 + 源码守卫）。要真钉住「闸门超时弹横幅」这种效果，
   需要引入 `@vue/test-utils` + `happy-dom`——属新增 devDependency，需先拍板。
8. 批 4 只在本机（Windows）编译过；`cfg(not(windows))` 分支的 libc::kill 等代码靠 CI 的
   ubuntu/macos 腿首次真编译，本地无法验证。
