# 03 SKU 切片扩展规格（v2 可选字段）

> 状态：实施规格 · 基于 2026-12-01 已确认的改动计划。本文只描述本次增量；`00_口径与边界基线.md` 仍是唯一事实源。
> 约束：不改 SQLite DDL，不新增第三方依赖，不宣称 LIVE 合规放行，真机 RV 项仍 OPEN。

## 1. 目标

在现有「离线切片 + ContentContract v2 + 不可变 bundle + 单一 ACTIVE 指针 + SAFE 安全态」之上，增加：

1. SKU 级切片检索：商品专属切片与通用切片分层。
2. 触发短语标注：把近义问法写进切片元数据，供选择器优先命中。
3. 可变信息隔离：价格、库存、优惠、倒计时不得烤进口播。
4. 未命中回流：未命中不硬播无关切片，记录审计并在 Web 命中看板可见。

## 2. ContentContract v2 可选字段

`semantic` 新增以下**可选**字段；缺失一律合法，旧 contract / manifest 继续通过 `validate_v2`：

| 字段 | 类型 | 约束 | 说明 |
|---|---|---|---|
| `clip_category` | str | 九类枚举 | `opening/introduction/demonstration/qa/interaction/transition/marketing/rhythm/fallback` |
| `action` | str | ≤64 | 如 `show_back`、`qa_size`、`idle` |
| `trigger_phrases` | list[str] | ≤50，每项 ≤128 | 触发该切片的近义问法 |
| `has_variable_info` | bool | — | 标记口播含可变信息；为 true 时合规门禁拒绝 |
| `interruptible` | bool | — | 高优先级事件是否可打断 |
| `in_pose` | str | ≤64 | 起始衔接姿势 |
| `out_pose` | str | ≤64 | 结束衔接姿势 |

`product_id` 继续复用 `semantic.transcript.product`，不新增重复字段；值必须是 `config/compliance_lexicon.json` 中 `product_db` 的审核键。

## 3. Manifest 与索引

`build_manifest()` 在 manifest clip 顶层投影 `product_id`，并在 `semantic` 中投影全部新增字段。`build_five_indexes()` 保持五个主索引和原有拒绝语义不变，新增两个派生索引：

- `by_product`：商品专属切片按 `product_id` 分桶；通用切片（分类属于 `opening/interaction/transition/rhythm/fallback`，或无产品键）放入 `__common__` 桶。
- `by_trigger_phrase`：触发短语 → clip_id 列表。

派生索引缺失不会导致旧 bundle 被拒绝；选择器对缺失字段一律使用 `.get()` 兜底。

## 4. 事件与未命中

`EventRequest` 增加可选 `product_id`、`trigger_phrase`，不带时行为完全不变。

选择器行为：

1. 事件带 `product_id` 时，候选池 = `by_product[product_id] + by_product["__common__"]`。
2. 若候选池为空，返回明确 `unmatched` 原因，不退化到全库随机播放。
3. 命中时按 `by_trigger_phrase` 的精确/包含匹配优先排序，再保留原 `intent → role → cooldown → recent` 语义。
4. 所有路径仍受整包索引缺失、role 池为空、全部冷却的整包拒绝约束。

未命中审计复用现有 DDL 合法值：`event_type='spot_check'`、`result='degrade'`、`action='clip_unmatched'`、`actor_role='operator'`、`actor_source='console'`；问法与原因写入 `after_json`。不新增 `event_type/result` 枚举，不改 `001_init.sql`。

## 5. 可变信息与 OBS 图层

- 口播文本命中 `现货/库存/优惠/倒计时/限时/价格/促销价` 或 `has_variable_info=true` 时，`compliance_check` 拒绝，错误前缀 `variable_info:baked_into_script`。
- 可变信息改由 OBS 动态文本源承载：复用 `SetInputSettings.inputSettings.text` 机制，新增独立文本源配置名 `OBS_PRODUCT_INFO_TEXT_SOURCE`，不改写 VIP 昵称语义。
- 未配置该文本源或 OBS 不可用时必须显式失败，不伪造 `accepted=true`；SAFE 态不得绕过门禁写文本源。

## 6. Console 指标接口

`GET /api/metrics/clips?limit=50`：console shell 本地只读接口。

- 命中数：从 `event_idem.decision_json` 解析 `status=accepted` 的首次事件。
- 播放数：从 `play_event` 按 `clip_id` 聚合。
- 未命中 Top 问法：从 `audit_event.after_json` 解析 `action=clip_unmatched` 的 `trigger_phrase`。
- 切片使用分布：按 `play_event.clip_id` 聚合。

所有 SQL 参数化、`limit` 固定上限；DB 缺失返回 503 信封；不读取 `alert_event.detail_json`。

## 7. 兼容性与验收

- 旧合同、旧 manifest、旧事件请求、旧 Web 请求继续可用。
- 新字段写入后 bundle 字节、checksums 与 `content_sha256` 按既有打包流程重新生成；绝不就地修改 ACTIVE bundle。
- SAFE 态、watchdog、AI 标识常驻、每事件一行 `play_event`、100 次 replay 幂等均不得改变。
- 验收命令：`npm run build`、pytest smoke/guard、全量 pytest（real_verify 显式 skip）、ruff、guard_all.py。
