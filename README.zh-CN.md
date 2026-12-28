# rex-collab

[English](README.md) · 简体中文

让当前对话在 [Rex](https://www.superlogical.com/rex/docs/automate/agent-skill) 里组队，协调 Antigravity CLI（AGY）、Claude Code（CC）、OMP 和 Codex CLI。你也可以从 Codex Desktop 发起协作。**谁发起，谁主控。已有成员优先复用，缺谁补谁。**

![AGY 在右侧补齐 Claude Code 和 Codex CLI，分别只读评审，再由 AGY 核对两份结果。](assets/review-zh.gif)

*这段 Rex 实录来自一个演示仓库，已脱敏并剪辑为 30 秒。Claude Code 和 Codex CLI 独立发现了相同的两处回归，AGY 复跑测试后确认了这两个问题。*

假设你在 Rex 里只开了一个 AGY，正在看一个准备合并到 `main` 的分支。可以这样发起评审。

> 用 rex-collab，先在当前窗口右侧补齐 Claude Code 和 Codex CLI，派发后再看代码。让两人独立只读评审当前分支相对 main 的改动，各自在原窗格回报。你同步验证，用 wait-team.py 等齐报告，核对分歧后按严重程度列出问题和文件行号。

`rex-collab` 是非官方 Skill。它复用官方 `rex` 的终端操作，在此基础上约定分工、回报和验收。普通终端操作继续用 `rex`。无需额外的 MCP 服务或消息中转进程。

## 安装

1. 启动 Rex，确保主控能运行 `rex` 和 Python 3。组队脚本只用 Python 标准库，通过本机 Unix socket 连接 Rex Server，不支持在远端服务器上启动成员。
2. 在本机安装并登录要用的 CLI。启动成员时，主控需要能在 PATH 中找到对应的 `agy`、`claude`、`omp` 或 `codex`。
3. 用 `rex skill status` 检查官方 Skill。尚未配置时，按 [Rex 官方指南](https://www.superlogical.com/rex/docs/automate/agent-skill) 运行 `rex skill setup`，核对要安装的 Skill 和 hooks。客户端未列出官方 Skill 时，可用 `rex __internal skill` 读取本机指南。

用 Node.js 自带的 npx 安装到当前用户。只使用部分客户端时，保留相应的 `-a` 参数值。先检查同名安装，已由其他工具管理时跳过此步。

```sh
npx skills add tinytub/rex-collab -g -a codex claude-code antigravity-cli -y
```

新开对话，先试一句“用 rex-collab 看看 Rex 里有哪些团队，只看状态，不发消息”。若找不到 Rex，先在主控的运行环境里检查 `command -v rex` 和 `rex --autostart=false ls`。

## 常用说法

在 Codex Desktop 或 CLI 里可以用 `$rex-collab`，在提供斜杠命令的客户端里可以用 `/rex-collab`。也可以直接说“用 rex-collab”，再描述任务。

| 场景 | 可以直接说 |
| --- | --- |
| 只组队 | 用 rex-collab 在当前 Session 补齐 Claude Code 和 Codex CLI，已有的复用。只组队，先待命。 |
| 增量补员 | 用 rex-collab 保留现有成员，新开一个 verify 标签页，补一个叫 tester 的 Codex CLI，先别派任务。 |
| 跨 Session 联系 | 用 rex-collab 问 api-review 会话的 reviewer，旧客户端省略这个字段会怎样？让它只读核对，带上代码位置回复我。 |
| 单仓修复 | 用 rex-collab 让 CC 修复刚才复现的失败用例，改完再让 Codex 独立评审。你复跑测试，不提交。 |
| 多仓协作 | 用 rex-collab 先让 AGY 核对 API 和 SDK 的契约。列出不兼容项，等我确认后再分仓实现。 |

**从 Codex Desktop 发起**时，给出实际仓库目录，尤其是没有打开项目的对话。把下面的目录换成本机路径。

> $rex-collab 在 ~/src/demo 里找现有评审团队，缺人就补，没有就新建 demo-review。让 AGY 和 CC 独立检查当前分支相对 main 的数据库迁移风险。只读，把两份结果收回来，标出你复核过的结论。

Desktop 在 Rex 外没有可接收回信的终端。执行者把带任务号的结果留在原窗格，Desktop 在本轮主动读回。对话结束后不会持续监听。Rex 内的主控有可核实的 Block ID，空闲时可以直接接收回报。

## 组队模式

默认 `auto`，点名 CLI、已有会话或需要可见终端的任务走 Rex。适合独立完成的任务可交给宿主提供且已获授权的原生 Subagent。说“只用 Rex”切到 `rex-only`，说“混合组队”切到 `hybrid`，两边都要有执行者。

> 混合组队，让 Rex 里的 AGY 查 limit 校验，原生 Subagent 查响应结构。你按接口契约统一验收。

主控用[一份清单](references/roster.md)核对写入范围、分工和回执。原生成员由宿主启动，不占 Rex 窗格。AGY 接管只覆盖符合条件的 Rex 任务。接管后旧票失效，新票需重新核验。长报告在末行重复状态标记，方便主控在首行滚出屏幕后定位回报。

## 评审进度与增量复核

说“分别独立评审”时，每人检查同一完整范围。说“全面检查”时，主控可按风险分工。“复查修复”只检查原问题和受影响的调用方。每个交付物和测试都有明确负责人。

同一 Run 内继续已验收工作时，给原成员派发新票，用 `continues` 指向上一张已验收票。每张票只允许一次续派，原窗格和会话身份必须一致。同一 CLI 会话有未结清票时，其他窗格也不能派发。详见[派发协议](references/roster.md#run-lifecycle)。

长评审可先回报 `[ID PROGRESS] 1 证据和剩余范围`，后续递增序号。下方收集报告的命令加 `--follow --timeout 900` 可用自适应轮询持续输出 JSON 事件。连续 180 秒未看到新进度时，`stalled` 提醒主控检查，观察继续。静默不触发接管，只有核实后的最终报告才能验收。

同仓评审在 Git 根目录使用 `roster.py plan --native --snapshot`。验收时检查 HEAD、暂存、未暂存和未忽略的未跟踪文件。发生变化后用新票复核受影响代码。指纹仅比较两个时点，无法冻结工作区。详见[评审协议](references/roster.md)。

## OMP 与交付验收

点名 OMP 或使用 `--member dev worker omp "$repo"`，沿用原有模型和压缩配置。角色偏好可选 `omp`，AGY 自动候补保持不变。自动观察依赖 OMP 向 Rex 提供前台状态。用简短结论和独立末行回执，缺少结束计时行或回执时人工读回。

涉及兼容性时可在派发前指定[交付验收项](references/roster.md)，逐项比对成员答案与主控独立证据。例如测试通过但发布顺序错误时，验收仍会被拦截。

持续观察模式在可见记录中发现三次相同读取、测试或压缩，且中间未看到编辑或进度时，提示 `repeated_work`。它不会中断成员。折叠输出、终端主题和滚屏可能影响识别，需结合实际产物判断。

## 按需规划与角色偏好

谁发起谁主控。明确要求设计或开发中有未决架构、契约和复杂依赖时，先安排只读规划，可并行取证。主控核实计划后分轮实施，再独立验收。简单修复、评审、排障或已有有效方案时默认省略规划。

例如，在 `~/.config/rex-collab/config.toml` 中添加以下可选设置（Python 3.11+），优先让 AGY 设计方案和执行计划，Claude Code 实现，Codex 评审。

```toml
[preferences]
planner = ["agy", "codex", "claude-code"]
implementer = ["claude-code", "codex"]
reviewer = ["codex", "claude-code"]
```

本轮指令和合适的已有分工优先。[清单助手](references/roster.md)为每个配置了偏好的 Rex 职责按顺序选择允许且已安装的 CLI。点名成员不可用时不会自行替换。原生委派和被动接管仍各自遵循授权规则。手工使用 `--member` 时沿用指定的 CLI。

## 任务看板

**人工核验结清**。侧栏和完整看板用 ↑↓ 选中原窗格仍在的未结票，按 M 查看身份和原始回报。↑↓ 或 PgUp/PgDn 滚动，N、Esc 或 30 秒无操作取消。Y 确认后重新核对原票、进程、代次、会话及回报，仅将该票记为 `resolved`。默认列表立即隐藏，按 H 再按空格可查依据。此操作不验收、不更改 Run、不归档、不回收。

仅支持已绑定的本地 Codex 和 Claude Code，进程须为 done 或 idle。最后一轮用户输入必须与登记的派发摘要一致，最终回复须有本票 DONE、BLOCKED 或 FAILED 正文和单独的同名末行标记。DONE 也接受紧邻末行的独立 `[result] 结论 [/]`。缺少原始会话记录、存在其他在途票或身份发生变化时停止。结清记录保存轮次标识、终态、时间和回复摘要，不复制回复正文。

在 Skill 目录运行 `python3 -B scripts/board.py` 查看本机各项目未结的 Rex 票。加 `--history` 包含已结票，`--json` 输出结构化快照，`--watch` 打开交互看板。原生子任务和未登记的接管票不在统计范围内。

要启用浮层，在 Rex 的 `init.lua` 加入以下内容，路径按实际安装位置填写。运行 `rex config check` 通过后执行 `rex config reload`。

**升级提示**　只传 `root` 时仍会注册所有 Action，默认不绑定快捷键。要保留原来的快捷键，请用下面的示例替换旧配置。每一项都可以单独修改或省略。

```lua
local root = os.getenv("HOME") .. "/.agents/skills/rex-collab"
dofile(root .. "/integrations/board.lua")(root, {
  board = "ctrl+a>b",
  sidebar = "ctrl+a>t",
  sidebar_focus = "ctrl+a>f",
})
```

按 Ctrl+A 再按 B 开关浮层。上下键跨组选择分支，左右键收起或展开，空格看详情，PgUp/PgDn 翻页，Tab 在当前发起目录与全部项目间切换，H 显示历史，R 刷新，Q 退出。Enter 重新核对未结票的原进程后跳转。跨会话跳转需要已连接的客户端允许 Remote Control。

按 Ctrl+A 再按 F 聚焦右侧栏，未打开时会尝试打开。再按同一组合键回到当前窗口中发起切换的窗格，侧栏保持打开。重载配置会清空返回位置。

Rex 新建的 Codex 会话在首次派单时尝试命名为 `[Rex] 协作组或项目 · 任务摘要`。协作组标题和任务范围请用不含敏感信息的短句。跳过复用的窗格和历史会话。首票先保存核实过的会话 ID，再尝试命名，保留已有标题。索引延迟时，在恢复任务、收到回报和验收前补查，不重发任务。会话 ID 冲突时需人工核实。

按 Ctrl+A 再按 T 开关当前 Window 的右侧栏。每秒读一次登记变化，不逐个探测 Agent。Enter 跳转后保留侧栏，Esc 关闭详情或返回原窗格，Q 关闭侧栏。目标宽 40 列，工作区至少留 80 列。实测不足 118 列跳过，尚未测量的标签页先按 20% 分配。

侧栏用 ◉ 标记当前工作窗格，高亮行是 Enter 的跳转目标。移动、折叠或打开详情后，刷新时保留选中票，直到它离开当前列表。手工新增分屏后可按 R 刷新布局，同窗多个工作窗格按事件更新焦点，断线后每 5 秒检查一次。

同一本地 Rex 服务的多个侧栏共享事件订阅和全局窗格检查。持锁侧栏发布私有快照，退出后由其他侧栏接管，最后一个侧栏退出时停止订阅。快照失效时直接查询。静止画面跳过重绘。完整浮层单独订阅。每 30 秒补查，断线回到 5 秒轮询。按 Space 可查看新建 Codex 任务已确认的原始线程 ID。已绑定任务的当前线程不符或无法确认时，禁止跳转和自动回收。关闭窗格或回收 Session 后，消失的成员默认隐藏，组内保留原任务总数。整组窗格都消失时隐藏该组。执行中窗格消失会短暂提示中断。按 H 切换历史，按空格查看原回报，已关闭窗格不能用 Enter 跳转。核对失败时保留当前列表并标记状态未知。看板不会改写任务状态。

每组按自己的任务票统计进度。未结成员都交回报告时显示「待验收」，缺少摘要时显示「已回报，待验收」。旧的待验收组和结清组自动折叠为一行，上下键移入时展开。含当前位置或选中票的组保持展开。

对指定 Session 执行 `rex do -s "$sid" rex_collab_sidebar_enable --json` 批量启用现有窗口，手工新增窗口后可重复执行。各窗口独立保留选中项。回收团队前用 `rex_collab_sidebar_disable` 收起已核实的侧栏。`create-team.py` 加 `--sidebar` 为成员窗口启用侧栏。同一 Session 有已核实的侧栏时，团队扩容新增的窗口自动继承。

树形视图按一次协作展示目标、成员、最近进度与最终结论。验收约两秒后自动收起步骤，手动展开的分支保持展开。窗格仍存在的已完成协作组保留五分钟，之后可按 H 查看历史。旧票按项目和团队分组。文本与 JSON 快照仍沿用原有的逐票过滤规则。

在浮层或侧栏按 H 进入历史，选中窗格已关闭、任务已结清且有会话标识的记录，按 O 核验并打开原对话。R 仍用于刷新。恢复不重发任务、不改原票。缺少可靠标识时仅可查看。运行 `python3 -B scripts/binding_preview.py` 输出只读补标预览。

已归档的 Codex 对话需核对票号和 UUID，再按 Y 确认取消归档并恢复。按 N 或 30 秒不操作会取消。存在子线程时请在 Codex 中手动处理。若取消归档成功但打开失败，对话保持未归档，先核实 Rex 的恢复结果再重试。

看板支持识别末尾带 `--no-daemon` 的 Codex 恢复记录。macOS 上自动归档会为共享 daemon 释放 Writer 等待最多 75 秒，同批成员共用等待时间。其他占用直接跳过。看板提示跳转未确认时，已恢复的窗格仍然保留。

Codex 桌面端占用对话时，先在桌面端释放，再按 O。已有恢复窗格时，只有原对话的重试提示通过核验才会在原窗格重试。Rex 不删除写锁。同一 Codex Home 下的同一对话跨 Rex 服务串行恢复。其他服务有未决恢复时，回到原服务按 O 核实，勿重复开窗。

树形摘要只展示验收依据首行，空格查看详情。临时 Session 只剩当前安装的看板浮层时，回收结果为 `pending`。按 Q 退出看板后，按[恢复流程](references/lifecycle.md)核对并关闭空 Session。

浮层每 0.5 秒检查登记文件变化，按事件查询存活成员的进程状态，在线每 30 秒补查，断线每 10 秒轮询，最多 4 路并发。现场 `done` 仍可能需要核对回执，`reported` 表示待验收，`accepted` 表示已验收，`resolved` 仅表示结清。看板常规刷新不抓取终端正文，不发送输入。新版看板会为新派发的 Codex 和 Claude Code 票核对本机原生会话日志，身份、最新派发摘要和终态回报一致才登记。没有看板时，下次 resume、项目列表或 Run 复核和结束时补查。主控只留显式标记的进度摘要。任务范围、路径与摘要可能包含项目私有信息。详见[协作记录协议](references/roster.md#run-lifecycle)。

## 什么时候分屏，什么时候开标签页

| Rex 对象 | 适用场景 |
| --- | --- |
| Pane（分屏） | 同阶段并排看结果。终端 Pane 对应一个 Block，消息按 Block ID 定位。 |
| Window（标签页） | 同一团队切换开发、验证或长日志。已有窗口拥挤时，新成员也可以放到独立标签页。 |
| Session（会话） | 管理一组相关窗口。在 Rex 内默认补齐当前会话，要独立团队时明确说“新建 Session”。 |

默认每页最多安排三个 Pane，这是布局建议。已有窗格不会自动重排。明确说“在当前窗口右侧分屏”或“新开 verify 标签页”即可指定布局。

## 可选：单独验证组队脚本

日常使用只需提示词。`SKILL.md` 指导主控选择成员、派发和验收，`scripts/create-team.py` 的 `--member` 模式只创建或复用成员，**不会发送任务**。

在仓库根目录或安装后的 Skill 目录离线预览新团队。示例用当前目录作为演示工作目录，要求能找到 `claude` 和 `codex`。输出 JSON 中应有一个 `dev` 窗口和两个分屏。预览不会连接 Rex 或启动 CLI。

```sh
python3 scripts/create-team.py demo-team --preview \
  --member dev implement claude "$PWD" \
  --member dev review codex "$PWD"
```

要实际补员，在 **Rex 内的项目终端**运行下面的命令。每个 `--member` 依次指定窗口、会话内唯一的角色名、CLI 和工作目录。

```sh
python3 "$HOME/.agents/skills/rex-collab/scripts/create-team.py" --session current \
  --member @here implement claude "$PWD" \
  --member verify tester codex "$PWD"
```

- `current` 会核对当前 Block 的身份。`@here` 指向它所在的窗口，`verify` 不存在时会新建标签页。
- 从外部补员时，把 `current` 换成已核实的完整 Block ID。仅提供完整 Session ID 时，所有窗口都要写名字，不能用 `@here`。
- 查看返回的 `added` 和 `reused`。同名角色的 CLI 或目录不匹配时先检查原成员。多个窗口逐个生效，中途失败先读回布局，再补缺项。

## 缩短独立评审的等待时间

当前 Rex 会话只有 AGY 时，可以直接说「在右侧启动 CC 和 Codex，分别只读评审相对 main 的完整 diff，在各自窗格用中文简报，你并行跑测试」。主控可在项目目录执行下面的命令。

```sh
python3 "$skill_dir/scripts/create-team.py" --session current --review-base main --review-language zh
```

**执行后立即开始评审。** 一次分屏请求同时启动两个交互式 CLI，任务号各自独立，基线固定到同一个提交。Rex 可能保留命令参数，启动提示词固定，不包含用户原文。按角色匹配 `review.tasks` 和 `blocks`，核对目录和报告，跳过 `--ready` 和 `send`。启动异常先检查窗格，避免重复派发。已有成员或自定义任务使用 `--member`。

明确基线和验证命令后，主控把相同材料分别交给两人，先就绪的成员先开始。对只读任务，主控利用评审时间独立验证。涉及写入时，仍等实现完成后再验收。

使用 `--member` 时可在组队命令末尾加 `--wait-ready 15`。补员前若发现同目录已有其他窗格运行所需 CLI，脚本会停下来供你核实。建队后最多再等 15 秒，按 `session_label` 核对会话名，用 Block ID 查 `ready.blocks`。即使等待超时也保留已创建的成员 ID。`setup_ms` 和 `ready.wait_ms` 分别记录组队和等待用时。

用 [wait-team.py](scripts/wait-team.py) 跟进未就绪成员或收集报告。已有任务号的成员跳过第一条命令。

```sh
python3 scripts/wait-team.py --session "$sid" --ready "$a" "$b" --timeout 15
python3 scripts/wait-team.py --session "$sid" --report "$a" "$task_a" --report "$b" "$task_b" --timeout 90
```

- `check_input` 提醒主控核对进程、目录和空输入框。每位成员使用返回的全新 `task`，约定以 `[任务号 DONE] 结论` 或 `[任务号 BLOCKED] 原因` 开头回报。
- 脚本只读 Rex，不发送任务，不打印终端内容。`observed_ms` 从本次等待开始计算。`report` 是候选回报，主控仍要读回原文。缺少 hooks 或终端格式不同可能需要人工核对。
- 退出码 0 表示发现可检查的输入框或收齐候选回报，1 表示需要检查，124 表示超时。保留已回报者的状态，只跟进待处理成员。

## 任务派发与断点恢复

普通 Rex 任务通过 [task.py](scripts/task.py) 派发。原票至多提交一次。发送结果不明时保留记录，禁止自动重发。ACK 或有效进度确认接收，最终回报经主控验收后才能回收。任务摘要、基线、写入范围和最近的交接备注保存在本机私有目录。

主控中断后，从原发起目录运行 `python3 -B scripts/task.py list`，再用 `python3 -B scripts/task.py resume 票号` 核对现场。恢复不发送输入。详见[任务协议](references/roster.md#任务持久化与恢复)。原生任务和故障转移使用各自原有通道。

## 临时成员回收

默认 `manual`，用户明确要求才退出。要让主控在任务验收后回收本次新建的临时成员，在用户级 `~/.config/rex-collab/config.toml` 添加以下配置（Python 3.11+）。

```toml
[lifecycle]
cleanup = "on-completion"
```

`on-stage` 还允许阶段验收后释放不再需要的成员。只搭建待命时加 `--keep`。已有成员不会纳入本次回收。主控负责调用收尾脚本，单独运行建队或等待脚本不会触发退出。

Codex Thread 自动归档默认关闭。在建队前将 `[lifecycle]` 下的 `archive_codex_threads` 设为 `true`，回收时仍需开启。确认退出后，只归档已核实归属、无 Writer 占用、未置顶且没有子线程的新对话。归档结果单独查看 `releases.jsonl` 中的 `codex_archive` 事件。

主控异常退出后，下次组队会提示同一发起目录的遗留登记。用 `python3 -B scripts/release-team.py list` 查看，再按[回收和恢复协议](references/lifecycle.md)核实。没有定时清理，不因空闲或超时强杀。状态和进程元数据保存在 `~/.local/state/rex-collab/`，不会记录对话内容。

回收记录追加到 `~/.local/state/rex-collab/releases.jsonl`。登记移除后仍可[按 Block、团队或票号追查](references/lifecycle.md#追查回收记录)。只有 `closed` 表示已确认退出。

## 使用边界

- 发送成功只说明输入已提交。主控要核对任务号、执行者的实际回复和测试证据。遇到登录、信任或权限提示，由用户处理。
- 多个终端可能共用同一份工作区。并行写入前划分文件范围，有重叠时串行执行或使用独立 Git worktree。只读要求是给 Agent 的指令，不提供文件系统隔离。
- 仅向已核实的目标发送必要上下文，避免传递凭据。启动和使用多个 CLI 可能消耗各自的额度。
- 已验证的环境为 macOS 与 Rex 1.0.2-preview.3。其他版本的命令和参数以本机帮助及 [Rex CLI 文档](https://www.superlogical.com/rex/docs/automate/cli) 为准。

## 测试与许可

在仓库根目录运行单元测试。测试使用 Python 3.11+ 的标准库，模拟 Rex 响应，不启动 Agent。

```sh
python3 -m unittest discover -s tests
```

本项目采用 [MIT 许可证](LICENSE)。Rex 和各客户端需单独安装。

## AGY 配额耗尽时被动接管

在用户级 `~/.config/rex-collab/config.toml` 配置一次，以后直接说“用 rex-collab 组队评审这个 PR”。需要 Python 3.11+。未配置时自动接管默认关闭。

```toml
[failover]
enabled = true
mode = "passive"
roles = ["lead", "worker"]
standby_priority = ["codex", "claude-code"]
scope = "read-only"
```

AGY 主控的双评审命令自动绑定当前请求。其他同仓只读任务由 Skill 传入 `--read-only lead` 或 `--read-only worker` 及最小交接摘要。单次跳过用 `--no-failover`，只组队待命时不启动监控。

[独立监控](scripts/failover.py) 默认运行至多 600 秒，预留 Codex CLI 或 Claude Code 专用候补。仅被动观察本机 Rex 状态与明确的配额错误，不查余额，不安装全局 Hook。接管一次，写入暂停。通过 `failover.events` 查状态，再到候补窗格核实回执。登记前失败、状态缺失或错误格式不匹配可能无法接管。详见[接管流程](references/failover.md)。
