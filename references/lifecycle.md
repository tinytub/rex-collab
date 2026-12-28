# 临时成员回收

只有主控可以决定回收。适用于 `create-team.py` 登记的 Rex Block。宿主原生成员按宿主的生命周期操作，不能向 Rex 投递它们的 ID。

## 创建和派发

- 只搭建待命或整队常驻时，建队命令加 `--keep`。需要单独保留的成员用下方 `keep`。保留动作撤销登记，不发送输入。
- 保存每次建队结果的 `lifecycle.team`、`cleanup` 和 `members`。只处理当前团队的 `owned`，并核对 `added`。主控、借来的成员、未登记的成员都保留。重新运行建队脚本复用同一 Block 会撤销旧团队的回收权限。原团队继续派发时直接沿用成员，避免重新建队。
- `--review-base` 和 `--wait-ready` 返回的票号已绑定时直接使用。普通任务通过[任务协议](roster.md#任务持久化与恢复)派发时自动绑定。仅未派发的旧流程使用 `bind`。只给已确认由本次团队独占的普通执行者换票，不得事后根据屏幕猜票或覆盖其他任务。绑定失败先核实，不得向已退出成员派发。
- 用户配置在 `~/.config/rex-collab/config.toml` 的 `[lifecycle]` 下。默认 `cleanup = "manual"`。自动回收必须同时满足建队时和当前策略。用户本轮要求保留优先。

## 何时退出

1. 主控先读回并保留必要证据，独立验收。已登记的任务（含启动评审）用 task.py resume 核查并 accept 后才能回收。混合清单用 `roster.py check` 核对 accepted，评审核对 drift。阶段只处理已验收且无后续职责的成员。实现者等修复和复核结束，规划员等关键设计疑问解决，评审员等分歧和增量复核结束。未验收、写入未核实、待返工、用户还要查看原窗格时保留。
2. `on-stage` 在阶段结束调用 stage。它和 `on-completion` 都在整个任务验收后、最终回复前调用 complete。按团队分别传入已验收的完整 Block ID 和最后一张票。默认 manual 只在用户明确要求退出时调用 manual。单独的 DONE、idle、超时、主控消失均不授权退出。
3. 对本次新建的候补，仅在整个任务结束时用 complete 的 `--block`。仅未接管、启动指纹不变且监控明确记录 no_handoff 才能退出。监控仍占锁时返回 deferred，由原 watcher 结束后核验。已接管、跳过、监控异常或无法确认的候补保留。不得用 manual 绕过监控。
4. 脚本仅在身份、进程、状态、票号和空输入框通过复查后向指定 Block 提交一次 `/exit`。只把 closed 计为本次回收。absent 表示原目标已不在登记位置，untracked 表示没有回收权限，deferred 表示尚未确认。逐个报告保留和待检查原因。禁止盲重发、代批、强杀或绕过脚本关闭 Window 和 Session。

## Codex Thread 自动归档

- 用户在 `[lifecycle]` 显式设置 `archive_codex_threads = true` 才启用，默认关闭。建队和回收两次都要授权，且 `CODEX_HOME` 必须一致。开关不改变退出策略。已有登记、借用、复用、保留、未派发和仅核实为 absent 的成员都不补归档。
- `complete`、`stage` 或 `manual` 确认成员 closed 后，脚本按最后一张已验收票核对当前代次，再用已验收首票的启动时间、工作目录、来源和完整消息摘要核实唯一 Thread。标题不参与授权。待恢复、已恢复、仍有未结任务或归属冲突时跳过。
- 持有对话操作锁时，只有 Writer 明确空闲、未置顶、未归档且没有派生或附属子线程才调用一次 `codex archive UUID`。已关闭的子线程也会阻止归档。索引缺字段或无法确认占用时保留。脚本不接管 Writer，不修改索引，不自动重试。
- macOS 上确认 Writer 属于当前 Codex Home 安装的共享 daemon 时，记录 `waiting / writer_daemon`。同批成员共用 75 秒等待时间，每 3 秒重新检查，空闲成员先处理。等待期间释放登记锁和对话锁，再次尝试时重新核对授权、占用、票据、恢复凭据及子线程。超时记 `skipped / writer_daemon_timeout`。桌面端、其他进程或无法确认的占用直接跳过。等待只发生在提交归档命令前。
- 在下方日志按 `action=codex_archive` 查看 `trigger`、`conversation_id`、`generation`、`result` 和 `reason`。`pending` 表示归档意图已登记，仍须通过最后的安全检查。只有命令成功且读回已归档才记 `archived`。`skipped`、`failed`、`uncertain` 和孤立的 `pending` 均不能计为归档成功。审计写入报错或结果不确定时人工核实，禁止重发退出或归档。归档结果不改变回收命令的返回值。

## 恢复已归档的 Codex Thread

- 在历史看板按 O 核验已结清的票。未归档对话沿用原流程。已归档对话必须有明确的 Conversation ID、代次和无冲突的绑定，仅有旧版 thread_id 不够。手动归档与自动归档都要求本次确认，自动归档开关和旧日志均不授予恢复权限。
- 核对票号和 UUID 后按 Y 确认取消归档并恢复，其他键或 30 秒超时均取消。直接运行 `python3 -B scripts/restore.py TICKET` 时在交互终端输入 y 确认，非交互调用返回 `confirmation_required`，不接受管道输入代替用户确认。
- Rex 的 Codex 恢复记录接受 `codex resume UUID` 和 `codex resume UUID --no-daemon`。路径必须匹配当前进程或为命令名。该尾参只用于识别原会话，恢复按当前环境启动，不复制任意启动参数。
- 等待确认时释放锁。确认后重新核对票据、服务、原窗格、已打开的会话、恢复凭证、归档时间、目录和 Writer。已有 pending 时不取消归档。存在派生或附属子线程时交给用户在 Codex 中处理，避免级联恢复。
- 同一操作锁内先写归档恢复意图，再调用一次 `codex unarchive UUID`。命令成功且读回未归档后才允许创建恢复窗格。恢复使用原对话，不重放提示词。若开窗失败，保留未归档状态，按原有 pending 流程检查，不自动回滚或重复开窗。
- 看板提示「会话已恢复，跳转未确认」时，恢复窗格已经通过核验。检查客户端连接和 Remote Control 权限，使用已打开的窗格，勿重复创建。
- 在 `releases.jsonl` 按 `action=codex_unarchive` 追查。`cancelled` 表示未确认，`skipped` 表示安全检查未通过，`pending` 表示已记录意图，`failed` 或 `uncertain` 需人工核实。仅 `unarchived` 表示取消归档成功，`resumed` 或 `resume_failed` 另记开窗核验结果。孤立的意图或审计错误都不能作为重试依据。

## 临时 Session

只有建队时新建的临时 Session 才会登记 `owns_session: true`。已有 Session、旧登记和 `--keep` 不授予权限。保留成员、复用成员或其他团队扩展该 Session 会撤销原团队的 Session 回收权限。

最后一个成员按原策略退出后，脚本检查该 Session 没有未结束任务，两次核对完整 ID、原名、空窗口列表、空 Block 列表（含分离的 Block）及相同的 revision 后才关闭。Rex 没有条件关闭接口，检查与关闭之间仍可能有其他客户端写入。需要继续使用时提前用 `keep` 保留成员。

如果只剩当前安装的看板浮层，脚本核对唯一窗口、浮层、Block 清单、前台 Python 进程和脚本路径，返回 `pending` 并保留 `session_pending` 登记。看板仍可查看。按 Q 退出看板后，按下方恢复流程用原团队和原 Block 执行 `recover`，经授权再用 `manual` 关闭空 Session。脚本不会自动退出看板或在后台轮询。其他窗口、分离的 Block 或同名但脚本不同的浮层仍按 `retained` 处理。

分别查看返回值中的 `block:…` 和 `session:…`。Session 的 `closed` 表示关闭后已确认消失，`absent` 表示已不在，`retained` 表示保留，`pending` 和 `inspect` 需要按下方恢复流程核实。没有 Session 结果时不要根据 Block 结果推断 Session 已关闭。

下列命令分别展示各动作，不能按顺序批量执行。变量取自对应团队的真实返回值。多个目标可重复传入选项，候补不存在时省略对应参数。

```sh
release="$skill_dir/scripts/release-team.py"
python3 -B "$release" bind "$team" --task "$block" "$next_ticket"
python3 -B "$release" keep "$team" --block "$block"
python3 -B "$release" stage "$team" --task "$block" "$ticket"
python3 -B "$release" complete "$team" --task "$block" "$ticket" --block "$standby"
python3 -B "$release" manual "$team" --task "$block" "$ticket"
```

## 追查回收记录

按完整 Block ID 查本机私有日志，登记移除后仍可查。也可以按 `team` 或 `task` 过滤。

```sh
jq -c --arg id "$block" 'select(.block == $id) | .time |= todateiso8601' ~/.local/state/rex-collab/releases.jsonl
```

每行记录 Unix 秒、团队、Session、Block、角色、登记票号（可为空）、建队策略、触发动作和结果。Session 事件的 `block` 为 `null`，角色和票号来自最后一条成员登记。旧流程绑定的任务和延后回收的候补同样记录。日志不保存终端、任务正文或路径。

- `action` 说明触发原因，包括 `complete`、`stage`、`manual`。只有 `result=closed` 表示本次退出请求后已确认目标消失。
- `exiting` 仅表示退出意图。若没有后续结果，用 `list` 和 `recover` 核实，禁止据此重发。意图写入失败时不发送退出命令，结果写入失败时保留登记。
- `absent` 表示核实时目标已不在原位，`keep` 的 `retained` 表示仅撤销登记。两者均不能计为已关闭。未登记、拒绝、等待和单纯复用不记为回收。日志仅供追查，不授予回收权限。

## 主控中断或异常退出

先用 task.py list 和 resume 恢复任务，再核对成员。私有登记在 `~/.local/state/rex-collab/members.json`，仅保存本地归属、路径、进程和任务元数据，不保存正文。下次组队的 `lifecycle.previous` 提示同一服务和发起目录内仍有登记的其他团队，可能仍在工作。跨目录恢复用 list。先按任务和完整 ID 选定目标。

```sh
python3 -B "$skill_dir/scripts/release-team.py" list
python3 -B "$skill_dir/scripts/release-team.py" recover "$old_team" --block "$old_block"
```

- recover 不发输入，只清除已核实不在原位置的记录。present 只说明登记的进程仍在。先确认原主控已停止、无人复用、没有并行写入和待处理任务，复核实际结果。经用户明确同意再用原团队和票号 manual。只创建却未派发且已核实空闲的成员可用 `manual "$old_team" --block "$old_block"`。
- 若 Block 已退出但 Session 仍为空，recover 会保留最后一条登记并标记 `session_pending`。确认无未结任务且用户授权后，仍用原团队和原 Block 执行 `manual "$old_team" --block "$old_block"`，脚本重新核验后只关闭空 Session。若看到 `session_exiting`，先 recover 核实上次结果，禁止直接重试。要保留空 Session 时用 keep 撤销登记。
- incomplete 表示创建后尚未完成登记，inspect 表示无法固定进程身份，exiting 表示可能已发送退出请求。这些状态仍在场时只能人工检查，绝不补发。用户决定保留时用 keep 撤销登记。若创建请求尚未收到 Rex 的 ID 就中断，需人工核对布局，不能按名称补登记。
- 没有后台定时扫描。除已授权且仍运行的候补 watcher，主控退出后不会自行投递。不要把上次任务的回收混入本次 complete。

## Codex 对话操作锁

- 同一本机用户共享 rex-collab 状态目录时，Codex 以解析符号链接后的 `CODEX_HOME` 和规范化会话 UUID 加锁。恢复保留原 endpoint 锁，再进入共享操作锁。Claude Code 和 AGY 沿用原锁。操作锁不占用任务登记锁，不代替 Codex Writer Lock。
- 新恢复记录按共享键存放，保留原 endpoint。旧版 `restore-pending-<hash>.json` 在原位置核实，沿用原幂等键。旧记录没有 Home 信息，同一 UUID 保守处理。其他服务存在未决恢复时，回到原服务核实，不复制、不删除、不重发。新旧记录冲突或损坏时保留现场。
- 归档调用方使用 `codex_lock.operation_lock(root, cid)`，不传 `restore_endpoint`。持锁后重新核实实际占用，在同一临界区完成操作和读回。仅恢复端可传原 endpoint 处理 pending。所有端都更新后才有跨服务互斥保障。
