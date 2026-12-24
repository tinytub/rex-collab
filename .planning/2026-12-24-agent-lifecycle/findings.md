# Findings & Decisions
- 当前 create-team 能区分 added 和 reused，failover 可能追加候补。wait-team 的 report 只是候选，需主控验收。
- 用户配置在 dotfiles 中，Codex/Claude 使用其同版本独立子模块，Magpie 还维护共享副本。同步前核对相关文件。
- 只从 Rex 创建结果登记，不从标签、过期时间或空闲状态推断归属。主控丢失时仅列出遗留，按显式决定恢复。
- 实测复用成员先就绪时 wait-ready 可能返回新成员 pending。对新成员单独 wait-team --ready 再用 release-team bind，正常完成。
- 验证恢复时用 Rex 定向关闭真实主控 Block，保留执行者及对照成员。recover 仅检查，人工验收后的 manual 才退出。
