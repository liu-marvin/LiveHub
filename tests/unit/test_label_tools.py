"""Production label defaults (real XMP) and configurable CLI adapters."""
from __future__ import annotations

import pytest

from content_factory import implicit_label, label_tools
from content_factory.providers.real import RealLabelReader, RealLabelWriter
from shared_core.provider_ports import ProviderUnavailable


def test_production_default_is_real_xmp() -> None:
    assert isinstance(implicit_label.carrier_writer(), RealLabelWriter)
    assert isinstance(implicit_label.carrier_reader(), RealLabelReader)
    writer, reader = implicit_label.production_label_ports()
    assert isinstance(writer, RealLabelWriter) and isinstance(reader, RealLabelReader)


@pytest.mark.parametrize("carrier", ["sidecar", "both", "dry_run"])
def test_non_xmp_carrier_fails_loudly(carrier: str) -> None:
    with pytest.raises(implicit_label.LabelError, match="production requires xmp"):
        implicit_label.carrier_writer(carrier)
    with pytest.raises(implicit_label.LabelError, match="production requires xmp"):
        implicit_label.carrier_reader(carrier)


@pytest.mark.parametrize("tool,env_key", [
    (label_tools.cntc260, "CNTC260_BIN"),
    (label_tools.gtkit, "GTKIT_BIN"),
    (label_tools.dsh_ai_label_verify, "DSH_AI_LABEL_VERIFY_BIN"),
])
def test_label_tool_missing_env_fails_loudly(monkeypatch, tool, env_key) -> None:
    monkeypatch.delenv(env_key, raising=False)
    with pytest.raises(ProviderUnavailable, match=env_key):
        tool(["--version"])


def test_label_tool_runs_configured_binary(tmp_path, monkeypatch) -> None:
    script = tmp_path / "fake_tool.sh"
    script.write_text("#!/bin/sh\nprintf 'ok'\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("CNTC260_BIN", str(script))
    result = label_tools.cntc260(["--probe"])
    assert result.ok is True and result.stdout.strip() == "ok"
