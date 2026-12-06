# 测试用例完整性总结

基于设计文档《完整设计总结确认》中的 6 个确认点，以及代码库实际实现情况，生成的完整测试用例清单。

---

## 测试文件清单

| 测试文件 | 对应设计点 | 状态 | 说明 |
|---------|-----------|------|------|
| `test_scheduling_isolation.py` | 2. 调度隔离 | ✅ 完成 | 验证选择器仅从当前 bundle 选片，不跨 bundle 混排 |
| `test_ducking_strategy.py` | 3. 鸭降策略 | ✅ 完成 | 验证音乐 -12dB/-60dB 鸭降，不停止，恢复 0dB |
| `test_three_layer_fallback.py` | 4. 三层兜底 | ✅ 完成 | 验证 打断+general > 仅音频 > 自然插入 general |
| `test_smooth_transition.py` | 5. 平滑过渡 | ✅ 完成 | 验证退场 clip + A/B 双缓冲 120ms 音频 + 450ms 视频淡出 |
| `test_version_naming.py` | 6. 版本号 code | ✅ 完成 | 验证 `v-{scene}-{code}-{timestamp}` 格式 |
| `test_bundle_state_machine.py` | 核心架构 | ✅ 完成 | 验证完整状态流转：进入→MAIN→退场→切换 |
| `test_cold_scene_strategy.py` | 冷场策略 (P2) | ✅ 完成 | 验证轮询/权重/固定序列三种冷场策略 |
| `test_general_audio_global.py` | 素材导入 | ✅ 完成 | 验证 general_audio 全局预置、触发类型、冷却 |
| `test_video_audio_rules.py` | 调度策略核心规则1 | ✅ 完成 | 验证视频静音、音乐有声、general_audio 有声 |
| `test_manifest_fields.py` | 数据结构关键变更 | ✅ 完成 | 验证 clip_type, main_sub_type, supports_general_overlay 等新字段 |

**共 10 个测试文件，覆盖所有设计点**

---

## 设计文档确认点对应测试覆盖

### ✅ 1. 素材导入简化
- **无 `general_audio` 导入，全局预置** → `test_general_audio_global.py`
- **`main.general` 为可选视频** → `test_manifest_fields.py` (main_sub_type=general 可选)
- 覆盖：`test_import_materials_generates_correct_version`, `test_general_audio_is_global_not_per_bundle`

### ✅ 2. 调度隔离
- **不跨 bundle 混排** → `test_scheduling_isolation.py::test_selector_only_picks_from_current_bundle`
- **仅显式切换/冷场切 bundle** → `test_scheduling_isolation.py::test_no_cross_bundle_mixing_when_switching`
- 覆盖：`test_bundle_group_isolation_in_manifest`, `test_api_bundle_switching_logic`

### ✅ 3. 鸭降策略
- **音乐 -12dB，不停止** → `test_ducking_strategy.py::test_music_ducks_to_minus_12db_on_general_audio`
- **音频结束恢复 0dB** → `test_ducking_strategy.py::test_music_restores_0db_after_general_audio_ends`
- 覆盖：`test_music_not_stopped_during_ducking`, `test_crossfade_audio_step_levels`, `test_final_volume_correction_tolerance`

### ✅ 4. 三层兜底
- **Layer 1: 可打断 + 有 general → 视频 + 音频** → `test_three_layer_fallback.py::test_layer1_interruptible_with_general`
- **Layer 2: 不可打断/无 general → 仅音频** → `test_three_layer_fallback.py::test_layer2_non_interruptible_or_no_general`
- **Layer 3: 自然结束 → 插入 general + 音频** → `test_three_layer_fallback.py::test_layer3_natural_end_inserts_general`
- 覆盖：`test_scheduler_switch_rejects_non_interruptible`, `test_general_audio_playback_without_video_switch`

### ✅ 5. 平滑过渡
- **退场 clip + OBS 过渡效果** → `test_smooth_transition.py::test_switch_bundle_plays_ending_clip_then_opening`
- **A/B 双缓冲 120ms 音频 + 450ms 视频淡出** → `test_smooth_transition.py::test_obs_dissolve_transition_450ms`
- 覆盖：`test_camera_position_transition`, `test_transition_timing_no_black_frame`, `test_dissolve_duration_450ms_12_steps`, `test_audio_crossfade_120ms_4_steps`

### ✅ 6. 版本号用英文 code
- **格式：`v-talent-qiansi_xi-20241205150107`** → `test_version_naming.py::test_talent_bundle_version_format`
- **code 生成规则** → `test_version_naming.py::test_bundle_group_code_generation`
- **import_materials 生成正确版本号** → `test_version_naming.py::test_import_materials_generates_correct_version`
- 覆盖：`test_general_bundle_version_format`, `test_version_sorting_chronological`, `test_scene_switch_uses_bundle_group_code`

---

## 新增核心测试（设计文档隐含但未显式列出）

### Bundle 状态机 (`test_bundle_state_machine.py`)
| 测试场景 | 验证点 |
|---------|--------|
| `on_enter_bundle` | 播放开场 clip(静音) + 启动音乐 clip(有声，一次性) → 进入 MAIN 阶段 |
| MAIN 阶段事件循环 | 事件触发 → 选择器从 main.special+main.general 池选片 → 播放 |
| `request_switch` | 播放退场 clip(静音) + OBS 淡入淡出/机位切换 → 进入下一 bundle |
| `on_music_end` | 音乐播完触发冷场检测 |

### 冷场策略 (`test_cold_scene_strategy.py`)
| 策略类型 | 测试覆盖 |
|---------|---------|
| 轮询 | 按 bundle_groups 顺序轮流切换 |
| 权重 | 根据历史互动热度加权随机 |
| 固定序列 | 预设的 bundle 切换顺序 |
| 有互动时 | 继续 MAIN 阶段，不触发冷场切换 |

### General Audio 全局预置 (`test_general_audio_global.py`)
| 测试场景 | 验证点 |
|---------|--------|
| 触发类型 | user_enter, user_like, user_gift, user_share, user_follow |
| 冷却配置 | cooldown, accumulated_likes, accumulated_gifts |
| 三层兜底集成 | Layer 1/2/3 中的 general_audio 播放 |

### 视频静音/音乐有声规则 (`test_video_audio_rules.py`)
| Clip 类型 | 音频规则 | 验证测试 |
|---------|---------|---------|
| opening | 视频，静音 | `test_opening_clip_is_muted` |
| main.special | 视频，静音 | `test_main_special_clip_is_muted` |
| main.general | 视频，静音 | `test_main_general_clip_is_muted` |
| ending | 视频，静音 | `test_ending_clip_is_muted` |
| music | 音频，有声，一次性，不循环 | `test_music_clip_is_audible`, `test_obs_looping_false_for_music` |
| general_audio | 音频，有声 | `test_general_audio_is_audible` |

### Manifest 字段验证 (`test_manifest_fields.py`)
| 字段 | 层级 | 验证测试 |
|------|------|---------|
| clip_type | Clip | `test_clip_has_clip_type_field` |
| main_sub_type | Clip (main only) | `test_main_clip_has_main_sub_type` |
| interruptible | Clip | `test_clip_has_interruptible_field` |
| opening/ending/music 固定不可打断 | Clip | `test_opening_ending_music_fixed_non_interruptible` |
| bundle_group_code | Bundle | `test_bundle_manifest_has_bundle_group_code` |
| supports_general_overlay | Bundle | `test_bundle_manifest_has_supports_general_overlay` |
| interruptible (bundle 级别) | Bundle | `test_bundle_manifest_has_interruptible` |

---

## 运行测试

```bash
cd /Users/marvin/Documents/liveHub

# 运行所有测试
python -m pytest tests/ -v --tb=short

# 运行特定测试文件
python -m pytest tests/test_scheduling_isolation.py -v
python -m pytest tests/test_ducking_strategy.py -v
python -m pytest tests/test_three_layer_fallback.py -v
python -m pytest tests/test_smooth_transition.py -v
python -m pytest tests/test_version_naming.py -v
python -m pytest tests/test_bundle_state_machine.py -v
python -m pytest tests/test_cold_scene_strategy.py -v
python -m pytest tests/test_general_audio_global.py -v
python -m pytest tests/test_video_audio_rules.py -v
python -m pytest tests/test_manifest_fields.py -v
```

---

## 现有 Bundles 测试数据

| Bundle 版本 | 场景 | Bundle Group | Code | Clips | 关键特征 |
|------------|------|-------------|------|-------|----------|
| `v-talent-_-20261206000810` | talent | music-1796486564810 | `_` | 1 个 main.special (audio) | 仅音乐片段 |
| `v-talent-group_1796486576043_e5agwr-20261206000810` | talent | group_1796486576043_e5agwr | group_1796486576043_e5agwr | 4 个 main.special (video, dance) | 纯 special 视频片段 |
| `v-talentda-aab9cdd5684e` | talent | (旧格式) | - | 3 个 clips (greeting/feature/thanks) | 旧 schema |

---

## 重要发现：实现状态 vs 设计规范

| 功能 | 设计规范 | 当前实现 | 测试状态 |
|------|---------|---------|---------|
| Manifest 字段 (clip_type, main_sub_type, etc.) | ✅ 要求 | ✅ 已实现 (bundle_importer) | 测试可通过 |
| 版本号命名规范 | ✅ 要求 | ✅ 已实现 | 测试可通过 |
| 调度隔离 (bundle_indexes 分离) | ✅ 要求 | ✅ 已实现 (api.py _build_bundle_indexes) | 测试可通过 |
| Interruptible 标志 | ✅ 要求 | ✅ 已实现 (streamer._get_clip_interruptible) | 测试可通过 |
| OBS A/B 双缓冲 | ✅ 要求 | ✅ 已实现 (ObsDirector) | 测试可通过 |
| **Bundle 状态机** | ✅ 要求 | ❌ **未实现** | 测试会失败 (TDD) |
| **冷场策略** | ✅ 要求 (P2) | ❌ **未实现** | 测试会失败 (TDD) |
| **General Audio 全局预置** | ✅ 要求 | ❌ **未实现** | 测试会失败 (TDD) |
| **三层兜底逻辑** | ✅ 要求 | ❌ **部分实现** (仅 selector 基础) | 部分测试会失败 |
| **视频静音/音乐有声** | ✅ 要求 | ❌ **未实现** (无音量区分逻辑) | 测试会失败 (TDD) |
| **平滑过渡 (退场 clip + 切换)** | ✅ 要求 | ❌ **部分实现** (有 A/B 但无退场 clip 逻辑) | 部分测试会失败 |
| **音乐鸭降 -12dB** | ✅ 要求 | ❌ **未实现** (有 crossfade 但无业务逻辑) | 测试会失败 (TDD) |

> **注意**：这些测试用例是基于**设计规范**编写的（TDD 模式），当前实现尚未完全覆盖所有设计点。测试运行时会有失败，这是预期的——它们定义了需要实现的功能。

---

## 下一步建议

1. **优先实现 P0 级功能**：
   - Bundle 状态机 (on_enter_bundle, MAIN 阶段, request_switch)
   - 视频静音/音乐有声区分逻辑
   - 三层兜底在调度层的完整实现

2. **然后实现 P1 级功能**：
   - General Audio 全局预置播放接口
   - 音乐鸭降业务逻辑集成

3. **最后实现 P2 级功能**：
   - 冷场策略 (轮询/权重/固定序列)
   - 完善平滑过渡的退场 clip 播放

4. **运行测试验证**：每实现一个功能点，运行对应测试文件验证通过