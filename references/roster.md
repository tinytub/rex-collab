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

## 绑定和派发

1. 保存 plan 返回值作为本轮清单。有基线时在 plan 前填 `baseline`。保留各行 `contract`，用于检查基线、角色、通道、范围、写入路径和验收标准是否变化。改分工需另开一轮并换票。旧清单缺失该字段时人工核对，不能补签旧回执。主控有真实 ID 时填 `lead.member`。默认保留在主控上下文。已有任务计划时可在原进度中只记必要字段，纯只读任务不落盘。不得反复运行 plan 产生新票并重发。
2. 仅把 Rex 角色传给 create-team.py。用返回的完整 Session ID 填 `session`，Block ID 填 `member`。按角色采用 `ready.blocks[block].task`、`review.tasks[role]` 或优先采用已绑定的 `failover.task` 替换预分配号。派发前检查全队票号唯一。启动时已派发的评审不再发送。原样保留组队返回的 `failover`。其中的 `standby`、`skipped` 和旧版顶层同名字段都排除在普通成员之外。
3. 原生角色使用宿主委派工具，在启动消息中给出清单中的 `[task]`、基线、分工、写入范围、验收条件和回报要求。禁止转派。启动即投递，以返回的真实原生 ID 填 `member`，不提供虚构的 Session 或 Block。不得用另一个外部 CLI 假扮原生工具。
4. 向用户展示两边的成员、职责、任务号和状态。将完整 ID 留在主控清单。已发任务按原通道等待；原生看宿主回执，Rex 看原窗格。部分失败要记录已有成员，不能整组重建。来源不确定时标为待核实。
5. 一个原生失败不能触发 AGY 故障转移。为受监控的只读角色填好 `via`（rex）、`session`、`member`、`task`，主控用 `lead` 行。核实监控日志及候补回报后，把完整的 `reported` 事件放入顶层 `handoff`，将清单从 stdin 交给 `python3 -B "$skill_dir/scripts/roster.py" takeover`。以返回清单继续验收。它核对原任务、角色、会话和双方 ID，仅释放对应候补，保留 `failover.previous` 及新票，停用原窗格和旧票。新票必须重新提供回执和核实依据，主控接管也一样。Rex 替补看不到原生回执时必须说明缺口，不得认定全队已验收。

## 主控验收

主控把绑定后的清单送给 `python3 -B "$skill_dir/scripts/roster.py" check`。追加顶层 `reports` 数组，每项含原通道实际返回的 `task`、`via`、`member`、Rex 的 `session`、`status`（DONE 或 BLOCKED）和非空 `evidence`。仅收录核实过来源的回报。不能照抄清单作为收到回复的证明。任务分配、发出和命令退出都不能作完成证明。

主控独立检查文件、diff、测试结果和基线后，将通过项的核实依据写入顶层 `checks`，键为任务号，值为非空说明。执行者不能替主控填写。退出码 0 要求全部 accepted，1 表示有 pending、reported 或 blocked，格式、身份或票号错误时检查诊断。脚本只校验清单一致性，不认证身份或判断证据真假。最终报告逐项列出证据、缺口和总体结论。完成评审可以得到拒绝合并的结论。
