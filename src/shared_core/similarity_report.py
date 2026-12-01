"""循环特征风险缓解度量：零 IO 的纯函数相似度报告。

只度量、不去重、不落盘、不改媒体；循环特征风险缓解度量，不是规避平台监管的功能；
所有参数可审计、可关闭、不隐藏。

本报告为 A 库生产侧序列间隔（代理指标），不等价于基线 §5.3 的
B 库 `cooldown_state` 播出间隔；该判据维持 OPEN，不作通过声明。
replay_gaps / min_gap_ms / interval_violations 一律为观测列，不得作为 pass/fail 门禁、不得参与任何业务判定分支。

本模块不读取时钟、不访问网络、不接触文件系统，也不依赖任何上层包；
generated_at_ms 由调用方显式传入（默认 0），因此同一输入永远产生同一报告。
ngram / window / similarity_threshold / min_replay_interval_ms 均为工程占位默认值，
待产品裁决，不得固化进硬断言；全部可由调用方注入覆盖，报告显式回写实际值。
本模块是纯度量、零扰动，不新增 enabled 开关：可审计性由「报告回写全部实际参数值 +
全部参数可注入覆盖 + 模块零写入」共同保证。
"""
from __future__ import annotations

import itertools
from collections import Counter
from dataclasses import dataclass

# 话术文本源口径（声明用；本模块为纯函数，不查询数据库）。
TEXT_SOURCE = "content_contract.transcript_speech"
TEXT_SOURCE_NOTE = (
    "话术文本源仅取已落库的 content_contract.transcript_speech；"
    "不并入 transcript_product、不读未落库的 Script.text"
)
# 语义键的固定拼接分隔符：窗口内容为 "intent|role|topic" 形式的键序列。
KEY_SEPARATOR = "|"


@dataclass(frozen=True)
class SliceSample:
    clip_id: str
    text: str
    intent: str
    role: str
    topic: str
    played_at_ms: int


@dataclass(frozen=True)
class SimilarityPair:
    left: str
    right: str
    score: float


@dataclass(frozen=True)
class ReplayGap:
    clip_id: str
    gap_ms: int


@dataclass(frozen=True)
class SimilarityReport:
    """聚合度量报告。

    text_source 恒为 TEXT_SOURCE：话术文本源只取已落库的
    content_contract.transcript_speech，不并入 transcript_product、不读未落库的
    Script.text；本模块为纯函数，不查询数据库。
    replay_gaps / min_gap_ms / interval_violations 仅为观测列（代理指标），
    不参与任何通过性判定；全部阈值参数原样回写，供审计与关闭。
    """

    sample_count: int
    ngram: int
    window: int
    similarity_threshold: float
    min_replay_interval_ms: int
    max_score: float
    mean_score: float
    pairs: tuple[SimilarityPair, ...]
    over_threshold_pairs: tuple[SimilarityPair, ...]
    fixed_order_patterns: tuple[tuple[str, ...], ...]
    replay_gaps: tuple[ReplayGap, ...]
    min_gap_ms: int
    interval_violations: int
    generated_at_ms: int
    text_source: str


def char_ngrams(text: str, n: int) -> frozenset[str]:
    """字符 n-gram 集合。n<1 抛 ValueError；空文本为空集；n>=len(text) 时返回 {text}。"""
    if n < 1:
        raise ValueError("n must be >= 1")
    if not text:
        return frozenset()
    if n >= len(text):
        return frozenset((text,))
    return frozenset(text[i:i + n] for i in range(len(text) - n + 1))


def jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    """Jaccard 相似度。两边均为空集时按确定性约定返回 1.0；否则为交集/并集，不做 round。"""
    if not left and not right:
        return 1.0
    return len(left & right) / len(left | right)


def text_similarity(left: str, right: str, n: int = 3) -> float:
    """基于字符 n-gram 与 Jaccard 的文本相似度；n=3 为工程占位默认值，待产品裁决。"""
    return jaccard(char_ngrams(left, n), char_ngrams(right, n))


def pairwise_similarity(
    samples: tuple[SliceSample, ...] | list[SliceSample], n: int = 3
) -> tuple[SimilarityPair, ...]:
    """按输入顺序取两两组合；n=3 为工程占位默认值，待产品裁决，可由调用方注入。"""
    return tuple(
        SimilarityPair(left=a.clip_id, right=b.clip_id, score=text_similarity(a.text, b.text, n))
        for a, b in itertools.combinations(samples, 2)
    )


def fixed_order_patterns(
    samples: tuple[SliceSample, ...] | list[SliceSample], window: int = 3
) -> tuple[tuple[str, ...], ...]:
    """固定顺序模式：以 (intent, role, topic) 拼成的键序列切连续窗口。

    仅保留出现次数 >=2 的窗口，按首次出现顺序去重返回；window<1 抛 ValueError，
    window>len(samples) 返回空 tuple；window=3 为工程占位默认值，待产品裁决。
    空样本返回结构化空结果，不抛异常。
    """
    if window < 1:
        raise ValueError("window must be >= 1")
    items = tuple(samples)
    if window > len(items):
        return ()
    keys = tuple(KEY_SEPARATOR.join((s.intent, s.role, s.topic)) for s in items)
    windows = tuple(keys[i:i + window] for i in range(len(keys) - window + 1))
    counts = Counter(windows)
    seen: set[tuple[str, ...]] = set()
    ordered: list[tuple[str, ...]] = []
    for current in windows:
        if counts[current] >= 2 and current not in seen:
            seen.add(current)
            ordered.append(current)
    return tuple(ordered)


def replay_gaps(samples: tuple[SliceSample, ...] | list[SliceSample]) -> tuple[ReplayGap, ...]:
    """同 clip 相邻播放时刻的间隔（A 库生产侧代理指标，仅观测）。

    按 (clip_id, 出现顺序) 确定性排序；单次出现不产生间隔。
    """
    grouped: dict[str, list[int]] = {}
    for sample in samples:
        grouped.setdefault(sample.clip_id, []).append(sample.played_at_ms)
    gaps: list[ReplayGap] = []
    for clip_id in sorted(grouped):
        times = sorted(grouped[clip_id])
        for earlier, later in itertools.pairwise(times):
            gaps.append(ReplayGap(clip_id=clip_id, gap_ms=later - earlier))
    return tuple(gaps)


def build_report(
    samples: tuple[SliceSample, ...] | list[SliceSample],
    *,
    ngram: int = 3,
    window: int = 3,
    similarity_threshold: float = 0.8,
    min_replay_interval_ms: int = 0,
    generated_at_ms: int = 0,
) -> SimilarityReport:
    """聚合度量结果：只产出报告数据，不取当前时间、不写任何外部状态。

    ngram / window / similarity_threshold / min_replay_interval_ms 均为工程占位默认值，
    待产品裁决，不得固化进硬断言；全部由调用方注入并原样回写进报告。
    text_source 恒为 TEXT_SOURCE；空样本返回结构化空报告。
    min_gap_ms / interval_violations 仅为观测列，不参与任何通过性判定。
    pairs 为空时 max_score/mean_score 为 0.0，replay_gaps 为空时 min_gap_ms 为 0。
    """
    items = tuple(samples)
    pairs = pairwise_similarity(items, ngram)
    over_threshold = tuple(p for p in pairs if p.score >= similarity_threshold)
    patterns = fixed_order_patterns(items, window)
    gaps = replay_gaps(items)
    return SimilarityReport(
        sample_count=len(items),
        ngram=ngram,
        window=window,
        similarity_threshold=similarity_threshold,
        min_replay_interval_ms=min_replay_interval_ms,
        max_score=max((p.score for p in pairs), default=0.0),
        mean_score=sum(p.score for p in pairs) / len(pairs) if pairs else 0.0,
        pairs=pairs,
        over_threshold_pairs=over_threshold,
        fixed_order_patterns=patterns,
        replay_gaps=gaps,
        min_gap_ms=min((g.gap_ms for g in gaps), default=0),
        interval_violations=sum(1 for g in gaps if g.gap_ms < min_replay_interval_ms),
        generated_at_ms=generated_at_ms,
        text_source=TEXT_SOURCE,
    )
