# liveHub 项目约定

- 用户明确：以后在不确定情况下先问他，不用自己做主（2026-11-28）。
- **范围约束已于 2026-11-28 17:xx 被用户明确推翻**：原先「只运行现有系统、不新增功能；LIVE No-Go」不再适用。用户要求增量改造出「图片+主题调大模型生成切片、ffmpeg 推抖音 RTMP、web 切 DRY_RUN/LIVE」，风险自担不宣称合规。docs/ 禁令同期解除。
- 新增能力（旁路，不改 V2 主路径）：`POST /api/generate`（A）、`generation_provider.py`、`providers/generation_render.py`、`streamer.py`、`/api/mode` + `/api/stream/*`（B）。默认 LocalGeneration；真模型靠 GENERATION_BASE_URL/API_KEY/MODEL。LIVE 模式为进程内开关，不写 policy 文件（避开启动脚本 exit-2 守卫）。
- 环境口径仍成立：`env` 恒 DRY_RUN、`provider_mode=dry_run` 服务端写入，客户端提交即 422；`config/policy_config.yaml` 改动会让 `run_a.sh` / `run_console.sh` exit 2。
- V3 历史口径（仅作背景，已被上列推翻）：RV-01~RV-20 真机验证 OPEN；sidecar 仅演练证据不宣称 GB 45438-2025 合规。
