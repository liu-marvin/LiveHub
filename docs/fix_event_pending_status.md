# 事件状态"待调度"根因分析与修复记录

## 问题现象
系统中所有事件状态均显示为"待调度"（pending），无法流转到后续状态（如"已播放"、"未命中规则"、"切换限流"等）。

## 根因分析

### 1. WebSocket 协议库缺失导致调度结果无法回传
- **现象**：裸 uvicorn 缺少 `websockets` 或 `wsproto` 库时，`/ready` 仍返回 200，但实际 WS 升级失败
- **影响**：前端无法接收 `play`/`status`/`alert` 推送，dyhub 事件永远停在"待调度"
- **代码位置**：`src/broadcast_director/api.py` 第85-92行 `ws_protocol_available()`，第488-489行 `/ready` 检查
- **修复状态**：已有测试覆盖（`test_ready_rejects_missing_ws_protocol`），生产部署需确保 `uvicorn[standard]` 依赖

### 2. 审计同步覆盖不全
- **现象**：`ConsoleB.tsx` 中 `syncAuditResults` 只处理 `clip_unmatched` 和 `clip_throttled` 两种 action
- **缺失场景**：
  - `clip_rejected` - 整包拒绝（索引缺失、角色池为空、所有候选冷却/排除）
  - `clip_ignored` - Realism 引擎拒绝
  - `clip_degraded` - rank_board_error、switch 异常等内部错误
- **影响**：dyhub 事件无法通过审计同步更新状态，永远停在"待调度"

### 3. 切换预算拒绝时 decision 状态不一致
- **现象**：`api.py` 切换预算拒绝时写审计 `clip_throttled`，但 `decide` 返回 `{"status": "accepted", "played": 0, ...}`
- **影响**：console 事件显示为"待播放队列"但实际未播放，状态不准确

### 4. 初始状态设计导致的"待调度"残留风险
- **现象**：`event_adapter.py` 第103行，`event_idem` 初始插入时 `status: "pending"`
- **正常流转**：`decide` 执行完成后更新 `decision_json`
- **异常风险**：如果 `decide` 抛出未捕获异常，`decision_json` 永远停在 "pending"

---

## 修复方案

### 修复 1：完善后端审计记录（`src/broadcast_director/api.py`）

新增专用审计记录函数：
- `_record_rejected()` - 整包拒绝
- `_record_ignored()` - Realism 引擎拒绝
- `_record_degraded()` - 处理降级/内部错误

更新所有失败路径调用对应审计函数：
- `IndexError_` 整包拒绝 → `_record_rejected`
- Realism 拒绝 → `_record_ignored`
- rank_board_error → `_record_degraded`
- switch 异常 → `_record_degraded`

### 修复 2：修正切换预算拒绝的 decision status（`src/broadcast_director/api.py`）

```python
# 修复前：返回 accepted 但 played=0
# 修复后：返回 throttled status
else:
    _record_throttled(evt, receipt.detail)
    return {"status": "throttled", "reason": receipt.detail,
            "clips": picks[:played], "played": played, "overlay": overlay}
```

### 修复 3：扩展前端审计同步（`web/src/pages/ConsoleB.tsx`）

`syncAuditResults` 新增处理：
- `clip_rejected` → 状态 'unmatched'，备注"整包拒绝：索引缺失或池为空"
- `clip_ignored` → 状态 'unmatched'，备注"Realism引擎拒绝"
- `clip_degraded` → 状态 'unmatched'，备注"处理降级：内部错误"

### 修复 4：前端 console 事件正确显示 throttled 状态（`web/src/pages/ConsoleB.tsx`）

`addConsoleEvent` 单独处理 `throttled` 状态，不再统一映射为 `unmatched`。

### 修复 5：确保 WebSocket 协议库依赖（`requirements/web.txt`）

```txt
uvicorn[standard]==0.54.0  # 包含 websockets 和 wsproto
```

---

## 验证步骤

### 1. 自动化验证脚本
```bash
uv run python scripts/verify_event_status_fix.py
```
预期输出：7/7 测试通过

### 2. 单元测试回归
```bash
uv run python -m pytest tests/unit/test_ws_dispatch_results.py -v
uv run python -m pytest tests/fault_injection/test_b_failures.py -v
uv run python -m pytest tests/unit/ -v -k "not real_backends"
```
预期：核心测试通过，无回归

### 3. 手动验证清单

| 验证项 | 步骤 | 预期结果 |
|--------|------|----------|
| WS 连接 | 启动服务，打开控制台 B，检查"调度结果通道" | 显示"已连接" |
| dyhub 事件未命中 | 发送无匹配意图的 dyhub 事件 | 事件时间线显示"未命中规则" |
| dyhub 事件限流 | 连续发送事件触发 12/min 限制 | 事件时间线显示"切换限流（12 次/分）" |
| 整包拒绝 | 使用空 bundle 或缺索引 bundle | 事件时间线显示"整包拒绝：索引缺失或池为空" |
| Realism 拒绝 | 启用 realism 引擎并配置拒绝规则 | 事件时间线显示"Realism引擎拒绝" |
| 内部错误降级 | 模拟 switch 抛出异常 | 事件时间线显示"处理降级：内部错误" |
| Console 事件限流 | 连续发送 console 事件触发限流 | 事件时间线显示"切换限流"状态 |
| 审计表记录 | 检查 `audit_event` 表 | 包含所有 5 种 action 记录 |

### 4. 数据库验证查询
```sql
-- 检查审计 action 覆盖
SELECT DISTINCT action FROM audit_event WHERE action LIKE 'clip_%';

-- 检查 event_idem 状态流转
SELECT json_extract(decision_json, '$.status') as status, COUNT(*)
FROM event_idem WHERE kind='EVT' GROUP BY status;

-- 检查播放事件
SELECT COUNT(*) FROM play_event;
```

---

## 影响范围

| 组件 | 影响 | 兼容性 |
|------|------|--------|
| `broadcast_director/api.py` | 新增审计 action，修正 status 返回 | 向后兼容，仅增加审计记录 |
| `broadcast_director/event_adapter.py` | 无变更 | 无影响 |
| `broadcast_director/scheduler.py` | 无变更 | 无影响 |
| `ConsoleB.tsx` | 扩展审计同步，优化状态显示 | 向后兼容，新增状态处理 |
| `event_idem` 表 | decision_json status 字段值变更 | 兼容，前端已适配所有值 |
| `audit_event` 表 | 新增 action 值 | 兼容，action 字段无 CHECK 约束 |

---

## 部署清单

- [ ] 更新 `requirements/web.txt` 确保 `uvicorn[standard]`
- [ ] 部署后端代码变更（`api.py`）
- [ ] 部署前端代码变更（`ConsoleB.tsx`）
- [ ] 运行验证脚本确认修复生效
- [ ] 观察生产环境事件状态流转是否正常
- [ ] 监控 `audit_event` 表新 action 记录情况

---

## 相关文件

| 文件 | 修改类型 |
|------|----------|
| `src/broadcast_director/api.py` | 核心修复：审计记录完善、status 修正 |
| `web/src/pages/ConsoleB.tsx` | 前端同步：审计处理扩展、throttled 显示 |
| `scripts/verify_event_status_fix.py` | 新增：自动化验证脚本 |
| `docs/fix_event_pending_status.md` | 新增：本文档 |

---

## 经验总结

1. **状态机完整性**：所有状态流转路径（成功、失败、异常）都必须有对应的持久化记录（审计/数据库），否则前端无法感知最终状态。

2. **WebSocket 依赖显性化**：`uvicorn[standard]` 必须显式声明，不能依赖系统环境。

3. **前后端状态同步**：后端决策 status 值变更必须同步更新前端 `FAILED_DECISIONS` 和显示逻辑。

4. **审计作为真相来源**：dyhub 事件依赖审计表同步状态，审计 action 必须覆盖所有业务失败场景。

5. **测试驱动修复**：`test_ws_dispatch_results.py` 已覆盖两个核心断点，新增验证脚本确保修复完整性。
