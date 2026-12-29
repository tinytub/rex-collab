# 原生 Subagent 和 Rex 共用的任务清单

由主控维护，一轮只安排可并行的任务。以下命令给主控使用，用户只需描述目标。只组队待命时列出成员和可用通道，不编造工作。单一 Rex 组队可以直接复用现有组队结果。

## 选人和分工

- 主控根据明确要求、已有上下文、可用工具和成员上限选人。默认 `auto`。用户要求指定 CLI、继续已有会话、独立终端或跨模型核对时固定 `via: rex`。短小、可独立交付、需要继承宿主上下文的子任务适合 `native`。不要为凑齐两种渠道拆分简单任务。
- 原生工具实际可用且宿主允许本轮委派时才加 `--native`。用户说“只用 Rex”时用 `rex-only`。明确要求混合时用 `hybrid`，双方都必须有执行者，主控和候补不计数。缺少能力时交代具体限制，不私自换人。
- 在工作目录调用 `scripts/roster.py plan`，从标准输入传 JSON。明确的 `via` 不改动。未指定的角色优先补足一个 Rex 成员，其余有原生权限时走原生，否则走 Rex。若明确选用纯原生，逐项指定 `native`。脚本仅处理清单，不会创建成员、发消息或执行任务。

```sh
python3 -B "$skill_dir/scripts/roster.py" plan --native <<'JSON'
{
  "lead": {"role":"coordinator","writes":[]},
  "members":[
    {"role":"limits","via":"rex","scope":"Review limit validation","check":"Cite boundary cases","writes":[]},
    {"role":"response","scope":"Review response shape","check":"Cite the empty result","writes":[]}
  ]
}
JSON
```

每行一个角色、一个任务。写入用实际文件或目录的路径列表，含主控、生成文件和共享配置，读任务填空数组。多仓用绝对路径。拒绝重名、重号、相同或父子路径交叉，包含软链接。另行检查硬链接、大小写别名、共享索引、端口和读写依赖。冲突时分离 worktree 或分轮串行，先完成依赖再开下一轮。路径检查不提供沙箱隔离。

## 按需规划与角色偏好

主控理解自然语言，按阶段提交一轮可并行的分工，用户无需填写参数。角色名 `role` 保持唯一，职责 `duty` 可重复，取 `planner`、`implementer` 或 `reviewer`，独立取证可不填。已核实的复用成员和用户点名的 CLI 填 `agent`，这会固定 Rex 通道。原生任务用 `via: native`。

- 开发任务可传 `planning`。其中 `complex` 表示存在未决设计或复杂依赖，`ready` 表示现有计划仍有效，`requested` 表示明确要求本轮规划。均为布尔值，缺省为假。明确要求或复杂且无有效计划时，主控或成员必须有 `duty: planner`，否则本轮省掉规划员。纯评审和排障省略 `planning`。规划轮禁止写入或同时实施。脚本检查分工，不会自动新增角色、替主控判断计划质量或启动下一轮。
- 用户偏好读取自 `~/.config/rex-collab/config.toml`，Python 3.11+。只在新选 Rex 成员时使用，按顺序选 PATH 中第一个允许的 CLI。支持 `agy`、`codex`、`omp`、`claude-code`（命令名 `claude`）。本轮禁止的 Rex CLI 写入顶层 `exclude`，按原值逐项传给组队命令，例如 `--exclude agy --exclude codex`。有排除项时，复用成员必须填已核实的 `agent`。候补全被排除时组队会在创建前停止，按用户要求核对是否允许本轮不启用接管。若点名成员或整条偏好列表均不可用，报告缺口。不得借候补、默认值或原生任务绕过限制。需要独立评审时避开原实现者。可执行文件存在不代表已登录或有配额。
- 无对应配置时保留原选人流程，主控核对排除项后补全 CLI。按计划结果调用 `create-team.py --member WINDOW ROLE AGENT DIR`，原生行不传。接管配置和角色排序互不授权，`check` 不重读当前偏好。

例如已有用户偏好且需要规划一项迁移时，主控可用以下清单。收齐只读结果后核实计划，再以 `"planning":{"ready":true}` 和新的任务号单独安排实施。

```sh
python3 -B "$skill_dir/scripts/roster.py" plan --native <<'JSON'
{
  "planning":{"complex":true},
  "lead":{"role":"coordinator","writes":[]},
  "members":[
    {"role":"design","via":"rex","duty":"planner","scope":"Plan the migration","check":"List dependencies, rollback and acceptance tests","writes":[]},
    {"role":"schema","via":"native","scope":"Inspect schema consumers","check":"Cite read and write paths","writes":[]}
  ]
}
JSON
```

## 绑定和派发

1. 保存 plan 返回值作为本轮清单。有基线时在 plan 前填 `baseline`。保留各行 `contract`，用于检查基线、角色、职责、通道、范围、写入路径和验收标准是否变化。改分工需另开一轮并换票。旧清单缺失该字段时人工核对，不能补签旧回执。主控有真实 ID 时填 `lead.member`。默认保留在主控上下文。已有任务计划时可在原进度中只记必要字段，只读任务不在项目写计划文件。不得反复运行 plan 产生新票并重发。
2. 仅把 Rex 角色传给 create-team.py。用返回的完整 Session ID 填 `session`，Block ID 填 `member`。按角色采用 `ready.blocks[block].task`、`review.tasks[role]` 或优先采用已绑定的 `failover.task` 替换预分配号。派发前检查全队票号唯一。启动时已派发的评审不再发送。原样保留组队返回的 `failover`。其中的 `standby`、`skipped` 和旧版顶层同名字段都排除在普通成员之外。
3. 原生角色使用宿主委派工具，在启动消息中给出清单中的 `[task]`、基线、分工、写入范围、验收条件和回报要求。禁止转派。启动即投递，以返回的真实原生 ID 填 `member`，不提供虚构的 Session 或 Block。不得用另一个外部 CLI 假扮原生工具。
4. 向用户展示两边的成员、职责、任务号和状态。将完整 ID 留在主控清单。已发任务按原通道等待；原生看宿主回执，Rex 看原窗格。部分失败要记录已有成员，不能整组重建。来源不确定时标为待核实。
5. 一个原生失败不能触发 AGY 故障转移。为受监控的只读角色填好 `via`（rex）、`session`、`member`、`task`，主控用 `lead` 行。核实监控日志及候补回报后，把完整的 `reported` 事件放入顶层 `handoff`，将清单从 stdin 交给 `python3 -B "$skill_dir/scripts/roster.py" takeover`。以返回清单继续验收。它核对原任务、角色、会话和双方 ID，仅释放对应候补，保留 `failover.previous` 及新票，停用原窗格和旧票。新票必须重新提供回执和核实依据，主控接管也一样。Rex 替补看不到原生回执时必须说明缺口，不得认定全队已验收。

## Run lifecycle

多成员协作由主控在同一发起目录选一个未使用的 run_id（1–64 位字母、数字、下划线或短横线）。它关联整个用户委托，跨轮复用，team 仍表示成员归属。以下命令在仓库根使用。

```sh
python3 -B scripts/task.py run review-01 planning --title 'Review the query plan'
python3 -B scripts/task.py run review-01 working
# Include "run_id": "review-01" in each task.py send assignment.
# For --review-base tickets already submitted at startup, attach their real IDs instead.
python3 -B scripts/task.py run review-01 review --attach "$ticket_a" --attach "$ticket_b"
python3 -B scripts/task.py run review-01 writing
# Finish after all associated tickets are accepted or resolved.
python3 -B scripts/task.py run review-01 done --summary 'Checked index coverage and documented one exception'
```

### 同一 Run 内续派

原票未结清时用原票 `resume`。已验收的工作需要继续时，沿用原团队、角色和窗格，核对基线后给 `task.py send` 的新票加 `"run_id":"review-01","continues":"R1"`。保留原来的 team、session、member 等必填字段，换新 task、scope 和 check。无需重新执行 create-team.py。原团队以最后一张已验收票回收。

- 前票必须是同一开放 Run 的 `accepted` 票，有可核验的 conversation_id 和 generation。每张票只能被续派一次。下一轮从上一张新票继续，不能从同一张票分叉。续派与 `replaces` 互斥。
- 同一 CLI 的同一会话 UUID 跨窗格、项目、Run 和 Rex 服务检查在途票。旧 Codex 票兼容 thread_id。只有 accepted、resolved 释放占用。未绑定票仍按窗格互斥，延迟绑定遇到占用时先检查原窗格，不自动重发。
- 独立评审另开上下文。跨 Run 恢复后，按下方借用流程核验新窗格，传 `borrowed: true` 和 `expected_conversation_id`，使用新票，不带 continues。新窗格不继承原团队回收权。没有可核验身份时不能使用 continues。

普通派发可在原票已核实停止并 resolve 后为替代票加 replaces 指向原票。关联不触发重试、接管或重发。旧版无 run_id 时仍可派发。先同步协调端脚本再启用新字段，旧版看板可能将动态字段变化误判为身份变更。

成员用原票号在当前轮次单独一行写进度摘要，步骤号严格递增。正常里程碑形如 `[R17 PROGRESS] 1 [step] Checked caller [/]`，实际重试和恢复时改用 `[retrying]` 和 `[recovered]`。成功首行可写 `[R17 DONE] [result] All callers checked [/]`，随后另起行给证据，末行单独重复原标记。每条摘要只取到同行第一个 `[/]` 为止，OMP 必须匹配结束标记才保存摘要。旧格式仍按原协议处理。

主控并行运行各票的 task.py resume --timeout，收集仍可见的标记。只在标记所在行写适合展示的短摘要，不放凭据、命令输出或私有原文。每票保留最近 32 条显式进度。看板的进度和结果摘要每条至多 160 字符，不限制报告正文。屏幕滚动或换行可能导致遗漏或截断，不据此自动验收。计时依据登记、首次观察到回报及主控结清的本地时刻。只读看板不采集终端正文。已结票的树形摘要只展示验收依据首行，其余内容可在详情中查看。

## 任务持久化与恢复

从建队时的发起目录执行。只投递用户已授权的 Rex 任务。先核对成员、目录、输入框和写入边界。取一行 Rex 分工，补上 `team`（建队返回的 `lifecycle.team`）、完整 Session ID、Block ID 和本轮票号。`role` 用实际 Block 标签。只有在成员尚未就绪、未拿到票号时才另用 `wait-team.py --ready`。已有票沿用原号。以下变量分别来自已核实的组队结果和就绪回执。

```sh
task_cli="$skill_dir/scripts/task.py"
python3 -B "$task_cli" send <<JSON
{"team":"$team","session":"$sid","member":"$block","role":"reviewer","agent":"claude","task":"$ticket","scope":"Review the API diff","check":"Cite evidence for each finding","writes":[],"baseline":"main"}
JSON
```

- `scope`、`check`、可选的 `baseline` 写最小可交接摘要。写入路径沿用清单，跨仓用绝对路径。额外指令、原文材料、语言和验证命令等放可选 `context`，只发送，不存正文。含特殊字符时用 JSON 序列化，禁止拼接未转义输入。不要放凭据或把标准答案发给评审员。
- 借用或常驻成员需显式传 `"borrowed":true`、已核对的前台 `pid` 和 `agent`，从该成员工作目录发起。借用 Codex、Claude Code 或 AGY 时还必须传 `expected_conversation_id`，取自已核实的目标会话 UUID。缺失、无法读取现场身份或 UUID 不符时，派发在登记新票和发送前停止。借用不授予回收权限。已有草稿或不支持的输入框须停下核实。候补、跳过成员、主控和已派发的启动评审不得再次派发。
- 同票同目标同内容重复请求返回 `duplicate:true`，同票换人或修改内容会拒绝。未结清的成员和写入范围不能凭换票重派。发送前同时写入 `uncertain` 和适用的原生回执标记，成功后改为 `submitted`。标记不随投递结果改变。未收到成功响应也可能已经投递，禁止盲重试。
- 执行者先单独输出 `[R17 ACK]`（用实际票号），继续任务。显式 ACK 或本票有效进度、最终回执可确认接收。没有观察到 ACK 时不推断未接收。回报只算候选，核实原文、证据、评审基线和清单后才验收。以下为独立操作示例。

```sh
python3 -B "$task_cli" list
python3 -B "$task_cli" list --team "$team"
python3 -B "$task_cli" resume "$ticket"
python3 -B "$task_cli" resume "$ticket" --timeout 90
printf '%s' "$handoff" | python3 -B "$task_cli" checkpoint "$ticket"
printf '%s' "$evidence" | python3 -B "$task_cli" accept "$ticket"
```

- `list` 列出发起目录未结任务，加 `--team` 包括该队终态。新主控先核实目标、旧主控状态和实际工作区，再按原票 resume。不带超时时观察一次，带超时时流式等待。观察不发送输入，`live` 表示现场，`state` 表示持久记录。现场无法确认时保留记录，人工核实。历史 ACK 和回报不可当作当前活跃证明。
- Claude 派发时缺少会话 ID 的自有成员，可通过原票补查。原进程、前台会话、完整派发摘要、终态和占用检查全部通过才写入绑定。借用成员仍需预先核实 UUID。旧版未标记的 Codex 或 Claude `uncertain` 票仅提示核查。
- `python3 -B "$task_cli" recheck "$ticket"` 仅复核一张有原生标记且没有原生回执的 `failed` 票。无证据时拒绝写入。已有原生 FAILED、已验收、已结清和无原生标记的记录不适用。
- `checkpoint` 保存最近一条交接备注，可引用已有计划、交付路径、测试结果和下一步。`accept` 需要已回报和非空验收依据。放弃、接管或失败任务只有在核实原执行者停止、修改归属和用户授权后，才用 `printf '%s' "$reason" | python3 -B "$task_cli" resolve "$ticket"` 结清。它不停止进程、不授权重做，也不算成功。
- 私有 `~/.local/state/rex-collab/tasks.json` 独立于回收记录，保留终态用于防重。只保护同一台机器、同一用户和该入口的原票。不要清空记录、依赖聊天记忆发新票或同时运行两个主控。原生回执、故障转移新票仍按原协议核实。启动评审成功建队后自动登记，启动途中中断先检查实际布局和原票。

## 评审协议

只读评审在 plan 输入中加顶层 `review`。明确独立全量时填 `independent`，各行使用同一完整 `scope`。互补评审填 `complementary`，为每人列不同覆盖项和检查。复核填 `incremental`，在 `scope` 列明原问题、变化文件和关联接口。脚本检查只读、职责和范围文本一致性。实际覆盖和依赖仍由主控核实。方案、实施等非评审轮省略该项。

同仓评审从 Git 根运行以下命令，主控在上下文中保留清单。仅用 stdin 和 stdout，避免提交清单或向成员传递无关文件名。

```sh
python3 -B "$skill_dir/scripts/roster.py" plan --native --snapshot
# Bind actual worker IDs, final reports and coordinator checks before checking.
python3 -B "$skill_dir/scripts/roster.py" check
```

`snapshot` 绑定 HEAD 和 Git 状态列出的暂存、工作区修改、非忽略未跟踪路径及内容摘要。软链接记录目标文本。纯 Rex 可单独用 `snapshot` 子命令，再将原 JSON 交给 `drift`，无变化返回空对象和退出码 0。发现变化退出 1，`recheck` 给出变化路径，`full_review` 表示 HEAD 变化。清单 check 遇到变化时已核实项标为 stale，禁止直接替换原摘要。用新基线、新票复核变化和受影响范围，与原轮未受影响的证据合并验收。主控判断影响面，无法界定时升级全量。冲突、变化的子模块或特殊文件需单独核实。

指纹仅比较两个时间点，无法发现中途改写后还原、Git 忽略或隐藏的修改。它不冻结文件。工作区很大或包含敏感未跟踪文件时用干净的隔离副本。纯进度仅供跟进，失败经核实按 BLOCKED 记录，不能通过检查。

## 交付语义验收

只给有明确依据的成员添加非空 `criteria`。键是短标识符，值是主控从契约确认的规范短码，参与任务摘要。例子中旧 UI 会把空值当作 0，必须先兼容空值，回滚时反向操作。实际顺序取决于项目。独立派发只提供问题和可选值，不泄露预期结论。

```json
{"criteria":{"rollout":"ui_first","rollback":"api_first"}}
```

回执在原有 `evidence` 外附 `answers`，主控只记录真实答复。下例是增量字段，仍需清单中的真实任务号、身份和状态。

```json
{"answers":{"rollout":"ui_first","rollback":"api_first"}}
```

这类任务的 `checks` 值改为各项独立依据，包含相关验证结果。其他任务仍用字符串。

```json
{"checks":{"R17":{"rollout":"Old UI coerces null to zero in count.ts. New UI handles both shapes.","rollback":"Revert API to numbers before restoring the old UI. Both client fixtures passed."}}}
```

缺项、短码不一致或依据空白会返回 `needs_review` 与 `missing_or_mismatched`。不认识的键或错误结构视为输入错误。脚本只比较短码和证据完整性，不能判断自然语言真假。主控核实引用、兼容窗口和交接原文后才能填 checks。使用新票复核错误项，保留原票，禁止为通过而改动原答案或预期值。

## 主控验收

主控把绑定后的清单送给 `python3 -B "$skill_dir/scripts/roster.py" check`。追加顶层 `reports` 数组，每项含原通道实际返回的 `task`、`via`、`member`、Rex 的 `session`、`status`（DONE 或 BLOCKED）和非空 `evidence`。仅收录核实过来源的回报。不能照抄清单作为收到回复的证明。任务分配、发出和命令退出都不能作完成证明。

主控独立检查文件、diff、测试结果和基线后，将通过项的核实依据写入顶层 `checks`，键为任务号，值为非空说明。执行者不能替主控填写。退出码 0 要求全部 accepted，1 表示有 pending、reported、blocked、stale 或 needs_review，格式、身份或票号错误时检查诊断。脚本只校验清单一致性，不认证身份或判断证据真假。最终报告逐项列出证据、缺口和总体结论。完成评审可以得到拒绝合并的结论。
