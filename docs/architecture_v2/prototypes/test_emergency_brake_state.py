"""紧急制动状态机反向校准测试。"""

from __future__ import annotations

import unittest

from emergency_brake_state import (
    apply_transition,
    p99_latency_ms,
    safe_scene_ok,
    watchdog_decision,
)


class EmergencyBrakeStateTest(unittest.TestCase):
    def test_valid_transitions(self) -> None:
        cases = [
            ("AI_LIVE", "emergency_stop", "operator", "console", "EMERGENCY_STOP"),
            ("EMERGENCY_STOP", "confirm_safe", "gate", "watchdog", "SAFE"),
            ("SAFE", "recover", "operator", "console", "AI_LIVE"),
            ("SAFE", "emergency_stop", "operator", "console", "EMERGENCY_STOP"),
            ("EMERGENCY_STOP", "abort", "operator", "console", "AI_LIVE"),
        ]
        for state, action, actor, source, expected in cases:
            with self.subTest(state=state, action=action):
                decision = apply_transition(state, action, actor, source)
                self.assertTrue(decision.allowed, decision.reason)
                self.assertEqual(decision.next_state, expected)

    def test_scheduler_cannot_propose(self) -> None:
        decision = apply_transition("AI_LIVE", "emergency_stop", "scheduler", "console")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "actor_role_forbidden")

    def test_invalid_transition(self) -> None:
        decision = apply_transition("AI_LIVE", "recover", "operator", "console")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "invalid_transition")

    def test_watchdog_thresholds(self) -> None:
        self.assertEqual(watchdog_decision(179), "wait")
        self.assertEqual(watchdog_decision(180), "force_safe")
        self.assertEqual(watchdog_decision(201), "hard_cap_exceeded")

    def test_safe_scene_requires_ai_label(self) -> None:
        self.assertTrue(safe_scene_ok(True))
        self.assertFalse(safe_scene_ok(False))

    def test_p99_zero_tolerance(self) -> None:
        samples = [900] * 50
        self.assertLessEqual(p99_latency_ms(samples), 1000)
        samples[-1] = 1001
        self.assertGreater(p99_latency_ms(samples), 1000)


if __name__ == "__main__":
    unittest.main()
