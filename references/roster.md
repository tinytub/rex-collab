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

1. 保存 plan 返回值作为本轮清单。有基线时在 plan 前填 `baseline`。保留各行 `contract`，用于检查基线、角色、职责、通道、范围、写入路径和验收标准是否变化。改分工需另开一轮并换票。旧清单缺失该字段时人工核对，不能补签旧回执。主控有真实 ID 时填 `lead.member`。默认保留在主控上下文。已有任务计划时可在原进度中只记必要字段，纯只读任务不落盘。不得反复运行 plan 产生新票并重发。
2. 仅把 Rex 角色传给 create-team.py。用返回的完整 Session ID 填 `session`，Block ID 填 `member`。按角色采用 `ready.blocks[block].task`、`review.tasks[role]` 或优先采用已绑定的 `failover.task` 替换预分配号。派发前检查全队票号唯一。启动时已派发的评审不再发送。原样保留组队返回的 `failover`。其中的 `standby`、`skipped` 和旧版顶层同名字段都排除在普通成员之外。
3. 原生角色使用宿主委派工具，在启动消息中给出清单中的 `[task]`、基线、分工、写入范围、验收条件和回报要求。禁止转派。启动即投递，以返回的真实原生 ID 填 `member`，不提供虚构的 Session 或 Block。不得用另一个外部 CLI 假扮原生工具。
4. 向用户展示两边的成员、职责、任务号和状态。将完整 ID 留在主控清单。已发任务按原通道等待；原生看宿主回执，Rex 看原窗格。部分失败要记录已有成员，不能整组重建。来源不确定时标为待核实。
5. 一个原生失败不能触发 AGY 故障转移。为受监控的只读角色填好 `via`（rex）、`session`、`member`、`task`，主控用 `lead` 行。核实监控日志及候补回报后，把完整的 `reported` 事件放入顶层 `handoff`，将清单从 stdin 交给 `python3 -B "$skill_dir/scripts/roster.py" takeover`。以返回清单继续验收。它核对原任务、角色、会话和双方 ID，仅释放对应候补，保留 `failover.previous` 及新票，停用原窗格和旧票。新票必须重新提供回执和核实依据，主控接管也一样。Rex 替补看不到原生回执时必须说明缺口，不得认定全队已验收。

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
