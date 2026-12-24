# Task Plan: Rex Agent 生命周期

## Goal
默认 manual，本机 on-completion。只释放本次创建且已验收的临时成员。主控中断后可核实并恢复清理。

## Next Step
已完成真实 Claude Code 隔离验证与测试资源清理。

## Current Phase
Phase 4

## Phases
### Phase 1: Requirements & Discovery
- [x] 核对建队、验收、候补锁和本机安装关系。
- **Status:** complete

### Phase 2: Implementation
- [x] 增加私有登记、释放和异常恢复流程，更新协作约定及文档。
- **Status:** complete

### Phase 3: Testing & Verification
- [x] 用模拟 Rex 验证已有成员、忙碌、换进程、故障转移、异常恢复和重复执行。
- [x] 全量回归、本机同步、读回配置和默认值。
- **Status:** complete

### Phase 4: Live isolated verification
- [x] Verify normal release and unchanged borrowed CLI in a new session.
- [x] Verify a coordinator crash, recovery without input and scoped retirement.
- [x] Check original session/block IDs and test cleanup.
- **Status:** complete
