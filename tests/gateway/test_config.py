"""Unit tests for M1 ConfigStore (validation, fail-fast, and hot reload)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from routellm.contracts import PolicyProfile
from routellm.gateway.config import ConfigStore

ROOT = Path(__file__).resolve().parents[2]


def test_config_store_loads_repo_configs() -> None:
    store = ConfigStore(ROOT / "config")
    cfg = store.current
    assert cfg.models.baseline_model == "ext-large"
    assert len(cfg.models.models) >= 7
    assert cfg.policies.version == 3
    assert PolicyProfile.BALANCED in cfg.policies.profiles
    assert cfg.tools.intent_to_tool["arithmetic"] == "calculator"


def test_config_store_hot_reload_preserves_last_good_on_invalid(tmp_path: Path) -> None:
    for name in ("models.yaml", "policies.yaml", "tools.yaml"):
        (tmp_path / name).write_text((ROOT / "config" / name).read_text(encoding="utf-8"))

    store = ConfigStore(tmp_path)
    assert store.current.policies.version == 3

    # Write invalid policies.yaml (tau > 1.0)
    bad_policies = (tmp_path / "policies.yaml").read_text(encoding="utf-8").replace(
        "tau: 0.80", "tau: 1.50"
    )
    (tmp_path / "policies.yaml").write_text(bad_policies, encoding="utf-8")

    with pytest.raises(ValidationError):
        store.reload()

    # Previous valid config remains active
    assert store.current.policies.profiles[PolicyProfile.BALANCED].tau == 0.80
