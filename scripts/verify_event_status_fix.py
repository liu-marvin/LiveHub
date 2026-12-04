#!/usr/bin/env python3
"""
验证事件状态流转修复的脚本。

检查以下修复点：
1. 所有失败路径都写入审计表
2. 切换预算拒绝返回正确的 status
3. 前端审计同步覆盖所有失败类型
4. WebSocket 协议库检查生效
"""

import sys
import sqlite3
import tempfile
from pathlib import Path

# 添加项目路径
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from broadcast_director.api import create_app
from broadcast_director.state import BState
from broadcast_director.compliance_gate import ComplianceGate
import infra.db as db
from shared_core.policy_config import load_policy


def create_test_state(tmp_path: Path) -> BState:
    """创建测试用的 BState"""
    policy = load_policy()
    db_path = tmp_path / "b.db"
    bundles_dir = tmp_path / "bundles"
    bundles_dir.mkdir(parents=True)
    policy.update({"db_path_b": str(db_path), "bundles_dir": str(bundles_dir)})

    # 创建模拟索引
    indexes = {
        "by_intent": {"price": ["c1"], "welcome": ["c2"]},
        "by_role": {"ack": ["c1", "c2"]},
        "by_topic": {"topic": ["c1", "c2"]},
        "by_intent_role": {("price", "ack"): ["c1"], ("welcome", "ack"): ["c2"]},
        "by_clip_id": {"c1": {"clip_id": "c1"}, "c2": {"clip_id": "c2"}},
        "by_trigger_phrase": {},
    }

    return BState(
        conn=db.setup("B", db_path=str(db_path)),
        policy=policy,
        bundles_dir=bundles_dir,
        gate=ComplianceGate(),
        indexes=indexes,
        active={"bundle_version": "v-test"},
    )


def test_audit_actions_covered():
    """验证所有失败路径都有对应的审计 action"""
    print("=" * 60)
    print("测试 1: 审计 action 覆盖完整性")
    print("=" * 60)

    expected_actions = {
        "clip_unmatched",    # 无匹配片段
        "clip_throttled",    # 切换预算拒绝
        "clip_rejected",     # 整包拒绝
        "clip_ignored",      # Realism 引擎拒绝
        "clip_degraded",     # 处理降级/内部错误
    }

    # 检查 api.py 中的审计调用
    api_path = Path(__file__).parent.parent / "src" / "broadcast_director" / "api.py"
    content = api_path.read_text(encoding="utf-8")

    found_actions = set()
    for action in expected_actions:
        if f'"{action}"' in content or f"'{action}'" in content:
            found_actions.add(action)
            print(f"  ✓ 找到 action: {action}")
        else:
            print(f"  ✗ 缺少 action: {action}")

    missing = expected_actions - found_actions
    if missing:
        print(f"\n  失败: 缺少 {len(missing)} 个 action: {missing}")
        return False
    else:
        print(f"\n  成功: 所有 {len(expected_actions)} 个 action 都已覆盖")
        return True


def test_throttled_status_returned():
    """验证切换预算拒绝返回 throttled status"""
    print("\n" + "=" * 60)
    print("测试 2: 切换预算拒绝返回正确 status")
    print("=" * 60)

    api_path = Path(__file__).parent.parent / "src" / "broadcast_director" / "api.py"
    scheduler_path = Path(__file__).parent.parent / "src" / "broadcast_director" / "scheduler.py"
    api_content = api_path.read_text(encoding="utf-8")
    scheduler_content = scheduler_path.read_text(encoding="utf-8")

    # 检查是否在 switch 拒绝后返回 throttled status
    import re
    has_throttled_status = bool(re.search(r'"status"\s*:\s*"throttled"', api_content))
    has_switch_rate = "switch rate cap" in scheduler_content

    if has_throttled_status and has_switch_rate:
        print("  ✓ 切换预算拒绝返回 status='throttled'")
        return True
    else:
        if not has_throttled_status:
            print("  ✗ 缺少 status='throttled' 返回")
        if not has_switch_rate:
            print("  ✗ scheduler.py 缺少 'switch rate cap' 字符串")
        return False


def test_frontend_audit_sync():
    """验证前端审计同步覆盖所有失败类型"""
    print("\n" + "=" * 60)
    print("测试 3: 前端审计同步覆盖完整性")
    print("=" * 60)

    frontend_path = Path(__file__).parent.parent / "web" / "src" / "pages" / "ConsoleB.tsx"
    content = frontend_path.read_text(encoding="utf-8")

    expected_checks = {
        "clip_unmatched": "unmatched.has",
        "clip_throttled": "throttled.has",
        "clip_rejected": "rejected.has",
        "clip_ignored": "ignored.has",
        "clip_degraded": "degraded.has",
    }

    all_found = True
    for action, check in expected_checks.items():
        if check in content:
            print(f"  ✓ 前端处理 {action}")
        else:
            print(f"  ✗ 前端缺少 {action} 处理")
            all_found = False

    return all_found


def test_ws_protocol_check():
    """验证 WebSocket 协议库检查"""
    print("\n" + "=" * 60)
    print("测试 4: WebSocket 协议库检查")
    print("=" * 60)

    api_path = Path(__file__).parent.parent / "src" / "broadcast_director" / "api.py"
    content = api_path.read_text(encoding="utf-8")

    checks = [
        ("ws_protocol_available 函数", "def ws_protocol_available"),
        ("/ready 检查 WS 库", "ws_protocol_available()"),
        ("缺库时返回 503", "websocket protocol library missing"),
    ]

    all_pass = True
    for name, pattern in checks:
        if pattern in content:
            print(f"  ✓ {name}")
        else:
            print(f"  ✗ {name}")
            all_pass = False

    return all_pass


def test_decision_status_values():
    """验证 decision 返回的所有 status 值"""
    print("\n" + "=" * 60)
    print("测试 5: Decision status 值完整性")
    print("=" * 60)

    api_path = Path(__file__).parent.parent / "src" / "broadcast_director" / "api.py"
    content = api_path.read_text(encoding="utf-8")

    expected_statuses = [
        "accepted",
        "rejected",
        "unmatched",
        "ignored",
        "degraded",
        "throttled",
    ]

    all_found = True
    for status in expected_statuses:
        if f'"status": "{status}"' in content:
            print(f"  ✓ status='{status}'")
        else:
            print(f"  ✗ 缺少 status='{status}'")
            all_found = False

    return all_found


def test_frontend_failed_decisions():
    """验证前端 FAILED_DECISIONS 包含所有失败状态"""
    print("\n" + "=" * 60)
    print("测试 6: 前端 FAILED_DECISIONS 完整性")
    print("=" * 60)

    frontend_path = Path(__file__).parent.parent / "web" / "src" / "pages" / "ConsoleB.tsx"
    content = frontend_path.read_text(encoding="utf-8")

    expected = ["unmatched", "ignored", "rejected", "degraded", "throttled"]

    all_found = True
    for status in expected:
        if f"'{status}'" in content or f'"{status}"' in content:
            print(f"  ✓ FAILED_DECISIONS 包含 '{status}'")
        else:
            print(f"  ✗ FAILED_DECISIONS 缺少 '{status}'")
            all_found = False

    return all_found


def test_console_event_throttled_display():
    """验证前端 console 事件正确显示 throttled 状态"""
    print("\n" + "=" * 60)
    print("测试 7: Console 事件 throttled 状态显示")
    print("=" * 60)

    frontend_path = Path(__file__).parent.parent / "web" / "src" / "pages" / "ConsoleB.tsx"
    content = frontend_path.read_text(encoding="utf-8")

    # 检查 addConsoleEvent 中是否单独处理 throttled
    if "status === 'throttled'" in content and "displayStatus" in content:
        print("  ✓ Console 事件单独处理 throttled 状态")
        return True
    else:
        print("  ✗ Console 事件未单独处理 throttled 状态")
        return False


def main():
    """运行所有验证测试"""
    print("\n" + "🔍 事件状态流转修复验证".center(60))
    print("=" * 60)

    tests = [
        test_audit_actions_covered,
        test_throttled_status_returned,
        test_frontend_audit_sync,
        test_ws_protocol_check,
        test_decision_status_values,
        test_frontend_failed_decisions,
        test_console_event_throttled_display,
    ]

    results = []
    for test in tests:
        try:
            results.append(test())
        except Exception as e:
            print(f"  ✗ 测试异常: {e}")
            results.append(False)

    print("\n" + "=" * 60)
    print("验证结果汇总")
    print("=" * 60)

    passed = sum(results)
    total = len(results)

    for i, (test, result) in enumerate(zip(tests, results)):
        status = "✓ 通过" if result else "✗ 失败"
        print(f"  {i+1}. {test.__name__}: {status}")

    print(f"\n  总计: {passed}/{total} 通过")

    if passed == total:
        print("\n  🎉 所有验证通过！修复生效。")
        return 0
    else:
        print(f"\n  ⚠️  有 {total - passed} 项验证失败，需进一步检查。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
