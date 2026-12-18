# AGY 被动故障转移

## 一次授权

Python 3.11+。只认用户设置 `~/.config/rex-collab/config.toml`。项目内同名文件无效。仅在用户授权时配置，关闭改为 `enabled = false`，只影响后续任务。一次只绑定同一台机器、同一 Rex Session、同一目录下的一轮 AGY 只读工作。

```toml
[failover]
enabled = true
mode = "passive"
roles = ["lead", "worker"]
standby_priority = ["codex", "claude-code"]
scope = "read-only"
```

- 当前 AGY 作为主控执行 `--review-base` 时，脚本对可见的当前请求行取摘要，生成内部任务号。只在原进程仍在工作、请求行可验证时绑定。无需向自己投递。其他已有角色按下面的通用路径处理。
- 通用组队由调用者理解任务并提供不含凭据、原始对话、身份或本机路径的只读摘要。当前 AGY 主控用 `--session current`、`--read-only lead` 并只列出其他成员。外部主控用 `--member` 指定一个 AGY 和对应角色。即使复用成员，也通过组队入口绑定新一轮。只有普通 `--member` 时仅搭建，不监控。用户限定成员数或不允许新开候补时跳过自动接管。

```sh
# External coordinator. The caller verifies AGY before dispatching the tagged task.
python3 "$skill_dir/scripts/create-team.py" demo-review \
  --member review reviewer agy . --read-only worker --wait-ready 15 <<'BRIEF'
Read-only review of the current diff against main. Check the API contract in README.md.
No edits or tests. Report both regressions with evidence in this pane.
BRIEF
```

- 监控独立运行，默认 600 秒，包含等待交接和回报的时间。首次请求到绑定之前、监控进程被宿主清理、请求行不可见或实际错误不匹配时不能保证接管。相同的可见请求行无法单靠摘要区分。不要在监控期间向源窗格插入新任务。
- 候补使用 `agy-standby-codex` 或 `agy-standby-claude` 专用窗口，其他窗格不参与。启动菜单或非空输入会使候补被跳过，保留原窗格供用户处理。首次信任或登录要交给用户。绑定后候补变化则停，不改投。不要把专用标签用于普通任务。
- 在本机读取返回的 `failover.events` 路径，记录只有状态、票号和简短原因。未见 `armed` 不派发给 AGY。已投递的双评审不重复发送。未见 `active` 不宣称已观察到工作。等待中若源出现错误，先查事件和候补，避免重复工作。候补在自己的窗格回报。

## 单次显式授权的手动流程

1. 适用于本地 macOS / POSIX Rex，同一 Session、同一仓库。操作者先核对源窗格是可信的 AGY、本轮授权角色及候补。只在用户授权的范围启动成员。用普通 `--member` 准备一个专用、空闲的 Codex CLI 或 Claude Code。候补不能是正在接收其他任务的成员。个人菜单、登录、授权、草稿先由用户处理。
2. 用新任务号（1–64 个 ASCII 字母、数字、下划线或连字符）。例如 Desktop 发给 AGY 的消息从 `[R72] ` 开始，约定 AGY 失去本轮控制权后不自动恢复执行。AGY 是主控时，用户也可直接以此格式开始请求，让 AGY 在有配额时绑定该轮。登记之前的失败无法补救。禁止为了登记向当前执行中的 AGY 发送额外输入。
3. 准备可信的只读交接摘要，含原需求、版本基线、约束、验收条件、已做和未做的工作、可核实的文件或其他成员的完整 ID。禁止放入密钥、原始对话或未核实的窗格内容。摘要从标准输入传入，最多 4096 字符。接管后由候补在授权范围内核实最新进度，不盲目重复动作。
4. 从项目目录用独立进程运行监控，不能依赖 AGY 再次调用模型。可使用宿主保留的后台进程或独立终端。下例中的 ID 均为 Rex 返回的完整 ID，`skill_dir` 为 Skill 绝对路径。对主控替换用 `lead`，对执行者替换用 `worker`。

```sh
python3 "$skill_dir/scripts/failover.py" watch --role lead --task R72 \
  --session "$sid" --source "$agy_block" --standby "$standby_block" \
  --timeout 600 <<'BRIEF'
Review the current diff against main. No edits. No work completed yet.
Check the documented contract and the existing test evidence. Give a merge decision.
BRIEF
```

5. 看到 `armed` 后按常规安全流程向 AGY 派发带同一任务号的请求。若已经从带号请求内启动监控，绝不二次派发。`active` 表示观察到对应工作轮次。预留候补期间勿改动输入框、切换目录或改变布局。任务已结束、已取消或超时就停止本轮监控，不做常驻服务。

## 被动信号和结果

- 默认仅用 Rex。程序状态必须是当前进程的 `error`，且当前任务的错误消息或末行 `Error: Model quota exhausted` 等与支持的明确错误格式匹配。仅文本匹配、普通 `done`、429、无输出、权限提示、服务中断均不触发。实际 CLI 若只显示非标准错误或未发布状态，需人工核实。
- 可选 [AGY Stop Hook](https://antigravity.google/docs/hooks/?tab=cli) 的命令为 `python3 /absolute/path/to/rex-collab/scripts/failover.py stop-hook`。仅在用户同意后按客户端配置，保留已有 hooks。无须修改 Rex。要求 Hook 继承正确的 `REX_BLOCK`，`lastUserInput` 匹配任务号，`terminationReason` 为 `ERROR`，`fullyIdle` 为真且错误明确指向配额。只记录一个标志，不保存事件正文。即使有此信号也要等 Rex 确认原轮次结束。监控在结束后留一秒等待信号，晚到不重试。
- 两个进程应使用同一私有本地状态目录，默认在系统临时目录下的 `rex-collab-<uid>`。若宿主临时目录不同，两条命令都在子命令前加 `--state-dir /absolute/state-dir`（当前用户独占，权限 0700）。同一来源和任务号在目录内只能登记一次，锁限制同一窗格参与并发接管。状态目录不可跨不可信用户或项目共享。不会上传或查询额度。
- 自动组队只认可组队脚本成功返回的 `armed` 或 `active`。监控启动时复核来源进程、候补身份和空闲画面，收到父进程确认才能投递。启动超时会取消监控，日志中的中间状态不能作为授权。若返回 `inspect`，仍保留已有评审的 Block 和任务号，按原号核对。
- `no_handoff` 表示未切换，原任务完成与否另行核实。`submitted` 表示已提交，不能证明成功。`reported` 后按新票号核对原窗格、角色和证据，执行者结果由主控收取。收到 `inspect`、`timeout` 或进程中断时先检查源与候补，尤其是提交结果不明、卡住或回执被截断时。不得自动重发或回切。状态目录不保存原文，交接后在候补会话内可见摘要。

只委派一次只读工作，不能撤销原 CLI 的权限或阻止其恢复。源尚有后台工作、涉及写入或其他外部副作用时不自动接续写操作。针对同一用户能控制的终端和本地文件，状态校验不能替代信任边界。
