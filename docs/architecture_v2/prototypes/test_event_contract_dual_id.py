"""事件双标识红线反向校准测试。"""

from __future__ import annotations

import unittest

from event_contract_dual_id import replay_decision, resolve_dedup_id, validate_event_ids


class EventContractDualIdTest(unittest.TestCase):
    def test_source_required(self) -> None:
        self.assertEqual(
            validate_event_ids("", "e1", None),
            (400, "source is required"),
        )

    def test_both_ids_missing(self) -> None:
        self.assertEqual(
            validate_event_ids("dyhub", None, "   "),
            (400, "one of upstream_event_id / event_id is required"),
        )

    def test_ids_disagree(self) -> None:
        self.assertEqual(
            validate_event_ids("dyhub", "e1", "e2"),
            (409, "upstream_event_id and event_id disagree"),
        )

    def test_equal_ids_pass(self) -> None:
        self.assertEqual(validate_event_ids("dyhub", "e1", "e1"), (200, "ok"))
        self.assertEqual(resolve_dedup_id("e1", "e1"), "e1")

    def test_single_id_pass(self) -> None:
        self.assertEqual(validate_event_ids("dyhub", "e1", None), (200, "ok"))
        self.assertEqual(resolve_dedup_id("e1", None), "e1")
        self.assertEqual(validate_event_ids("dyhub", None, "e2"), (200, "ok"))
        self.assertEqual(resolve_dedup_id(None, "e2"), "e2")

    def test_no_uuid_fallback(self) -> None:
        self.assertIsNone(resolve_dedup_id(None, None))

    def test_replay_returns_first_decision(self) -> None:
        first = {"decision": "clip_001", "replay": False}
        result = replay_decision(first, "clip_999")
        self.assertEqual(result["decision"], "clip_001")
        self.assertIs(result["replay"], True)
        self.assertIs(result["rescheduled"], False)

    def test_first_call_schedules(self) -> None:
        result = replay_decision(None, "clip_001")
        self.assertEqual(result["decision"], "clip_001")
        self.assertIs(result["replay"], False)
        self.assertIs(result["rescheduled"], True)


if __name__ == "__main__":
    unittest.main()
