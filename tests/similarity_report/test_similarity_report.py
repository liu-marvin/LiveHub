"""V4 增量：similarity_report 零 IO 纯函数的单元 / 契约测试。

覆盖 AC-1 确定性、AC-2 边界、AC-7 固定讲解顺序检测、AC-7b 代理指标不作通过声明、
AC-9 参数可审计、G1 纯度与 TEXT_SOURCE 口径。

主理人裁决 A：最小重播间隔仅为「A 库生产侧序列间隔（代理指标）」的观测值，
基线 V2 §5.3 的判据对象是 B 库 cooldown_state，维持 OPEN；本文件禁止任何
「间隔最小值 >= 阈值」式的通过性断言，只断言确定性观测值与参数回写。
"""
from __future__ import annotations

import dataclasses
import inspect
import itertools

import pytest

from shared_core import similarity_report as sr
from tests.guard import ast_guards as G

_EXPECTED_REPORT_FIELDS = frozenset({
    "sample_count", "ngram", "window", "similarity_threshold", "min_replay_interval_ms",
    "max_score", "mean_score", "pairs", "over_threshold_pairs", "fixed_order_patterns",
    "replay_gaps", "min_gap_ms", "interval_violations", "generated_at_ms", "text_source",
})


def _sample(clip_id: str, text: str = "", intent: str = "i", role: str = "r", topic: str = "t",
            played_at_ms: int = 0) -> sr.SliceSample:
    return sr.SliceSample(
        clip_id=clip_id, text=text, intent=intent, role=role, topic=topic, played_at_ms=played_at_ms
    )


def _scattered(count: int = 9) -> tuple[sr.SliceSample, ...]:
    """已打散序列：每个 (intent, role, topic) 键都不同，任何长度 3 窗口都不会重复出现。"""
    return tuple(
        _sample(f"s{i}", f"文本{i}", intent=f"i{i}", role=f"r{i}", topic=f"t{i}",
                played_at_ms=i * 1000)
        for i in range(count)
    )


def _repeated_sequence() -> tuple[sr.SliceSample, ...]:
    """固定讲解顺序：A/B/C 三键序列连播两轮，[A,B,C] 窗口重复出现。"""
    keys = (("gi", "gr", "gt"), ("hi", "hr", "ht"), ("ki", "kr", "kt"))
    out: list[sr.SliceSample] = []
    for j in range(6):
        intent, role, topic = keys[j % 3]
        out.append(_sample(f"r{j}", "固定话术", intent=intent, role=role, topic=topic,
                           played_at_ms=j * 1000))
    return tuple(out)


# ---------------------------------------------------------------------------
# AC-2 边界：char_ngrams / jaccard / text_similarity
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("n", [0, -1, -5])
def test_char_ngrams_rejects_n_less_than_one(n: int) -> None:
    with pytest.raises(ValueError):
        sr.char_ngrams("abc", n)


def test_char_ngrams_empty_text_returns_empty_set() -> None:
    assert sr.char_ngrams("", 3) == frozenset()
    assert sr.char_ngrams("", 1) == frozenset()


def test_char_ngrams_n_at_least_len_returns_whole_text() -> None:
    assert sr.char_ngrams("abc", 3) == frozenset({"abc"})
    assert sr.char_ngrams("abc", 9) == frozenset({"abc"})


def test_char_ngrams_normal_sliding_window() -> None:
    assert sr.char_ngrams("abcd", 2) == frozenset({"ab", "bc", "cd"})
    assert sr.char_ngrams("aaaa", 2) == frozenset({"aa"}), "重复 n-gram 必须收敛为集合"


def test_jaccard_two_empty_sets_is_one() -> None:
    assert sr.jaccard(frozenset(), frozenset()) == 1.0


def test_jaccard_one_empty_one_nonempty_is_zero() -> None:
    assert sr.jaccard(frozenset({"a"}), frozenset()) == 0.0
    assert sr.jaccard(frozenset({"a", "b"}), frozenset({"c", "d"})) == 0.0


def test_jaccard_ratio_is_not_rounded() -> None:
    third = sr.jaccard(frozenset({"a", "b"}), frozenset({"b", "c"}))
    assert third == 1 / 3
    assert third != round(1 / 3, 2), "Jaccard 不得擅自 round"
    assert sr.jaccard(frozenset({"x", "y", "z"}), frozenset({"y", "z", "w", "v"})) == 2 / 5
    assert sr.jaccard(frozenset({"a"}), frozenset({"a"})) == 1.0


def test_text_similarity_identical_and_empty() -> None:
    assert sr.text_similarity("你好世界", "你好世界") == 1.0
    assert sr.text_similarity("", "") == 1.0, "两空文本按 jaccard 两空集约定为 1.0"


def test_text_similarity_disjoint_ngrams_is_zero() -> None:
    assert sr.text_similarity("aaaa", "bbbb", n=2) == 0.0


def test_text_similarity_custom_n_matches_manual_jaccard() -> None:
    left, right = "abcde", "abxyz"
    assert sr.text_similarity(left, right, n=2) == sr.jaccard(
        sr.char_ngrams(left, 2), sr.char_ngrams(right, 2)
    )
    assert sr.text_similarity(left, right) == sr.jaccard(
        sr.char_ngrams(left, 3), sr.char_ngrams(right, 3)
    ), "默认 n=3"


# ---------------------------------------------------------------------------
# AC-1 确定性 + 输入顺序：pairwise_similarity
# ---------------------------------------------------------------------------

def test_pairwise_similarity_empty_and_single_are_empty() -> None:
    assert sr.pairwise_similarity(()) == ()
    assert sr.pairwise_similarity((_sample("solo", "abc"),)) == ()


def test_pairwise_similarity_uses_input_order_combinations_and_is_deterministic() -> None:
    samples = (_sample("a", "aaaa"), _sample("b", "bbbb"), _sample("c", "cccc"))
    pairs = sr.pairwise_similarity(samples)
    assert [(p.left, p.right) for p in pairs] == [("a", "b"), ("a", "c"), ("b", "c")], \
        "必须按 itertools.combinations 的输入顺序"
    expected = tuple(
        sr.SimilarityPair(a.clip_id, b.clip_id, sr.text_similarity(a.text, b.text, 3))
        for a, b in itertools.combinations(samples, 2)
    )
    assert pairs == expected
    assert pairs == sr.pairwise_similarity(samples), "AC-1 同输入重复调用逐字段相等"
    assert all(isinstance(p, sr.SimilarityPair) for p in pairs)


# ---------------------------------------------------------------------------
# AC-2 + AC-7：fixed_order_patterns
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("window", [0, -1, -3])
def test_fixed_order_patterns_rejects_window_less_than_one(window: int) -> None:
    with pytest.raises(ValueError):
        sr.fixed_order_patterns((_sample("a"), _sample("b")), window=window)


def test_fixed_order_patterns_window_longer_than_sequence_is_empty() -> None:
    samples = (_sample("a"), _sample("b"))
    assert sr.fixed_order_patterns(samples, window=3) == ()
    assert sr.fixed_order_patterns((), window=1) == ()
    assert sr.fixed_order_patterns((_sample("a"),), window=1) == (), "单条窗口只出现 1 次，不达 >=2"


def test_ac7_scattered_sequence_has_zero_fixed_order_hits() -> None:
    patterns = sr.fixed_order_patterns(_scattered(), window=3)
    assert len(patterns) == 0, "已打散序列：固定讲解顺序检测命中必须为 0（基线 V2 §5.3）"


def test_ac7_fixed_repeated_sequence_has_positive_hits() -> None:
    patterns = sr.fixed_order_patterns(_repeated_sequence(), window=3)
    assert len(patterns) > 0, "固定重复序列必须被检出（反假绿：检测器不能恒返回空）"
    assert all(len(p) == 3 for p in patterns), "每个模式长度必须等于 window"
    assert len(set(patterns)) == len(patterns), "同一模式必须去重"
    assert patterns == sr.fixed_order_patterns(_repeated_sequence(), window=3), "AC-1 确定性"


def test_fixed_order_patterns_only_returns_windows_seen_at_least_twice() -> None:
    # A B C D E F G A B C => 窗口 [A,B,C] 出现 2 次，其余窗口各 1 次
    keys = (0, 1, 2, 3, 4, 5, 6, 0, 1, 2)
    samples = tuple(
        _sample(f"p{j}", intent=f"k{key}", role="r", topic="t", played_at_ms=j)
        for j, key in enumerate(keys)
    )
    patterns = sr.fixed_order_patterns(samples, window=3)
    assert len(patterns) == 1, "仅出现 1 次的窗口不得入列，出现 >=2 次的窗口必须入列"
    assert len(patterns[0]) == 3


def test_fixed_order_patterns_ordered_by_first_occurrence() -> None:
    # window=1：Z/A/B 各出现 >=2 次，按首次出现顺序应为 Z, A, B
    tokens = ("Z", "A", "Z", "B", "A", "B", "Z")
    samples = tuple(
        _sample(f"o{j}", intent=token, role="r", topic="t", played_at_ms=j)
        for j, token in enumerate(tokens)
    )
    patterns = sr.fixed_order_patterns(samples, window=1)
    assert len(patterns) == 3, "Z/A/B 各出现 >=2 次"
    assert all(len(p) == 1 for p in patterns)
    assert "Z" in patterns[0][0], "首次出现的模式必须排在最前"
    assert "A" in patterns[1][0]
    assert "B" in patterns[2][0]


# ---------------------------------------------------------------------------
# AC-7b：replay_gaps 只作确定性观测
# ---------------------------------------------------------------------------

def test_replay_gaps_empty_and_single_occurrences_produce_no_gap() -> None:
    assert sr.replay_gaps(()) == ()
    assert sr.replay_gaps((_sample("a", played_at_ms=100),)) == ()
    assert sr.replay_gaps((_sample("a", played_at_ms=1), _sample("b", played_at_ms=2))) == ()


def test_replay_gaps_adjacent_sorted_differences_per_clip() -> None:
    samples = (
        _sample("b", played_at_ms=300),
        _sample("a", played_at_ms=200),
        _sample("b", played_at_ms=100),
        _sample("a", played_at_ms=50),
        _sample("a", played_at_ms=90),
    )
    gaps = sr.replay_gaps(samples)
    assert gaps == sr.replay_gaps(samples), "AC-1 确定性"
    per_clip: dict[str, list[int]] = {}
    for gap in gaps:
        per_clip.setdefault(gap.clip_id, []).append(gap.gap_ms)
    assert per_clip == {"a": [40, 110], "b": [200]}, "同 clip 内按 played_at_ms 升序取相邻差"
    assert all(g.gap_ms >= 0 for g in gaps)


# ---------------------------------------------------------------------------
# AC-1 / AC-2 / AC-7b / AC-9：build_report
# ---------------------------------------------------------------------------

def test_build_report_empty_samples_structured_zeros() -> None:
    report = sr.build_report(())
    assert report.sample_count == 0
    assert report.pairs == ()
    assert report.over_threshold_pairs == ()
    assert report.fixed_order_patterns == ()
    assert report.replay_gaps == ()
    assert report.max_score == 0.0
    assert report.mean_score == 0.0
    assert report.min_gap_ms == 0
    assert report.interval_violations == 0
    assert report.generated_at_ms == 0, "缺省不得自行取当前时间"
    assert report.text_source == sr.TEXT_SOURCE, "text_source 恒为 TEXT_SOURCE"


def test_ac1_build_report_is_deterministic_field_by_field() -> None:
    kwargs = dict(ngram=2, window=3, similarity_threshold=0.5,
                  min_replay_interval_ms=1000, generated_at_ms=42)
    first = sr.build_report(_repeated_sequence(), **kwargs)
    second = sr.build_report(_repeated_sequence(), **kwargs)
    assert first == second, "frozen dataclass 同输入必须逐字段相等"
    other = sr.build_report(_repeated_sequence(), **{**kwargs, "generated_at_ms": 43})
    assert other.generated_at_ms == 43
    assert other != first, "generated_at_ms 必须原样回写，不能取墙钟或常量"


def test_ac9_build_report_writes_back_all_injected_parameters() -> None:
    report = sr.build_report(
        _scattered(), ngram=4, window=2, similarity_threshold=0.375,
        min_replay_interval_ms=9000, generated_at_ms=1_700_000_000_123,
    )
    assert report.ngram == 4
    assert report.window == 2
    assert report.similarity_threshold == 0.375
    assert report.min_replay_interval_ms == 9000
    assert report.generated_at_ms == 1_700_000_000_123
    assert (report.ngram, report.window) != (3, 3), "回写的必须是实际传入值，不是默认常量"
    assert report.similarity_threshold != 0.8
    assert report.min_replay_interval_ms != 0
    assert report.text_source == sr.TEXT_SOURCE


def test_ac7b_generated_at_ms_is_injected_not_wall_clock() -> None:
    fixed = 123_456_789
    report = sr.build_report(_scattered(), generated_at_ms=fixed)
    assert report.generated_at_ms == fixed
    assert report.generated_at_ms != 0
    assert sr.build_report(_scattered()).generated_at_ms == 0, "缺省 0，绝不能自行取当前时间"


def test_ac7b_replay_interval_is_observational_only_no_pass_fail_claim() -> None:
    """裁决 A：replay_gaps / min_gap_ms / interval_violations 只是 A 库生产侧序列间隔
    （代理指标）的确定性观测值；基线 V2 §5.3 判据对象为 B 库 cooldown_state，维持 OPEN。
    本用例刻意不写任何「最小间隔 >= 阈值」式通过性断言。"""
    samples = (
        _sample("x", played_at_ms=1000),
        _sample("x", played_at_ms=1500),
        _sample("x", played_at_ms=9000),
    )
    report = sr.build_report(samples, min_replay_interval_ms=2000, generated_at_ms=77)
    assert report.replay_gaps == sr.replay_gaps(samples)
    assert report.replay_gaps == (sr.ReplayGap("x", 500), sr.ReplayGap("x", 7500))
    assert report.min_gap_ms == min(g.gap_ms for g in report.replay_gaps)
    assert report.interval_violations == sum(1 for g in report.replay_gaps if g.gap_ms < 2000)
    assert report.interval_violations == 1
    assert report.generated_at_ms == 77
    assert sr.build_report(samples, min_replay_interval_ms=2000, generated_at_ms=77) == report
    assert not hasattr(report, "interval_passed"), "代理指标不得冒充验收通过"


def test_build_report_over_threshold_uses_score_ge_threshold_including_equality() -> None:
    samples = (
        _sample("a", "完全相同的讲解话术"),
        _sample("b", "完全相同的讲解话术"),
        _sample("c", "完全不同的另一段话术"),
    )
    report = sr.build_report(samples, similarity_threshold=1.0)
    assert len(report.pairs) == 3
    assert report.over_threshold_pairs == tuple(p for p in report.pairs if p.score >= 1.0)
    assert any(p.score == 1.0 for p in report.over_threshold_pairs), \
        "score 恰等于阈值必须入列（>= 而非 >）"
    assert report.max_score == 1.0


def test_build_report_max_and_mean_are_exact_for_known_scores() -> None:
    samples = (_sample("a", "aaaa"), _sample("b", "bbbb"), _sample("c", "cccc"))
    report = sr.build_report(samples, ngram=2)
    assert len(report.pairs) == 3
    assert all(p.score == 0.0 for p in report.pairs)
    assert report.max_score == 0.0
    assert report.mean_score == 0.0


def test_build_report_mean_is_arithmetic_mean_of_pair_scores() -> None:
    samples = (_sample("a", "aaaa"), _sample("b", "aaaa"), _sample("c", "bbbb"))
    report = sr.build_report(samples, ngram=2)
    # a-b: 1.0, a-c: 0.0, b-c: 0.0 => max 1.0 / mean 1/3
    assert report.max_score == 1.0
    assert report.mean_score == 1 / 3


# ---------------------------------------------------------------------------
# G1 纯度 / TEXT_SOURCE 口径 / 数据结构契约
# ---------------------------------------------------------------------------

def test_text_source_constant_matches_frozen_contract() -> None:
    assert sr.TEXT_SOURCE == "content_contract.transcript_speech"
    assert "transcript_speech" in sr.TEXT_SOURCE
    assert "transcript_product" not in sr.TEXT_SOURCE


def test_every_report_declares_text_source() -> None:
    for samples in ((), _scattered(), _repeated_sequence()):
        assert sr.build_report(samples).text_source == sr.TEXT_SOURCE


def test_similarity_report_module_is_zero_io_and_clock_free() -> None:
    src = inspect.getsource(sr)
    banned_imports = G._banned_module_hits(G.collect_imports_from_source(src), G.G1_BANNED_MODULES)
    assert banned_imports == [], f"G1 违规：导入了 {banned_imports}"
    banned_calls = G.find_banned_calls_from_source(src)
    assert banned_calls == [], f"G1 违规：存在文件写 / 网络 / 子进程调用 {banned_calls}"
    forbidden_objects = {
        "subprocess", "socket", "urllib", "http", "requests", "httpx", "os", "shutil",
        "pathlib", "time", "datetime", "wall_ms", "sqlite3",
    }
    assert not (forbidden_objects & set(vars(sr))), "模块 __dict__ 不得持有 IO / 时钟对象"
    build_src = inspect.getsource(sr.build_report)
    assert "wall_ms" not in build_src and "time.time" not in build_src, \
        "build_report 不得读取墙钟"
    assert not any(token in src for token in ("write_text(", "write_bytes(", "open(", "subprocess."))


def test_dataclass_shapes_match_frozen_signature() -> None:
    assert {f.name for f in dataclasses.fields(sr.SliceSample)} == {
        "clip_id", "text", "intent", "role", "topic", "played_at_ms",
    }
    assert {f.name for f in dataclasses.fields(sr.SimilarityPair)} == {"left", "right", "score"}
    assert {f.name for f in dataclasses.fields(sr.ReplayGap)} == {"clip_id", "gap_ms"}
    assert {f.name for f in dataclasses.fields(sr.SimilarityReport)} == _EXPECTED_REPORT_FIELDS


def test_value_objects_are_frozen_dataclasses() -> None:
    report = sr.build_report(())
    sample = _sample("a")
    with pytest.raises(dataclasses.FrozenInstanceError):
        sample.clip_id = "b"
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.generated_at_ms = 1
