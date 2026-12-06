"""VectorStore 状态机、冷却与「绝不阻塞」契约（D2/D3/D6）。"""
from __future__ import annotations

import time

import pytest

from threadkeep.memory.vector.settings import VectorSettings
from threadkeep.memory.vector.store import VectorStore


class _FakeModel:
    """最小 sentence-transformers 替身：返回固定维度向量。"""

    def __init__(self, dim: int = 4) -> None:
        self._dim = dim
        self.encode_calls = 0

    def get_sentence_embedding_dimension(self) -> int:
        return self._dim

    def encode(self, texts, normalize_embeddings=True):
        self.encode_calls += 1
        import numpy as np

        return np.ones((len(texts), self._dim), dtype="float32")


def _settings(**kw) -> VectorSettings:
    base = {"enabled": True, "dimensions": 4, "device": "cpu"}
    base.update(kw)
    return VectorSettings(**base)


@pytest.fixture(autouse=True)
def _no_background_load(monkeypatch):
    """状态机测试只验证状态迁移，不真正启动模型加载线程。"""
    monkeypatch.setattr(VectorStore, "_start_background_load", lambda self: None)


def test_disabled_store_is_inert(tmp_path):
    """D5：enabled=False 时不建目录、不起线程、不联网。"""
    s = VectorStore(_settings(enabled=False), workspace=tmp_path)
    assert s.enabled is False
    assert s.search("x") == []
    assert not (tmp_path / "memory" / "chromadb").exists()


def test_loading_state_never_blocks(tmp_path, monkeypatch):
    """D3/D6：加载中查询立即返回空，不等模型。"""
    s = VectorStore(_settings(), workspace=tmp_path)
    monkeypatch.setattr(s, "_state", "loading")
    t0 = time.perf_counter()
    assert s.search("慢查询") == []
    assert time.perf_counter() - t0 < 0.05


def test_constructor_returns_immediately(tmp_path):
    """D6：向量层对启动耗时的贡献 < 100 ms。"""
    t0 = time.perf_counter()
    VectorStore(_settings(), workspace=tmp_path)
    assert time.perf_counter() - t0 < 0.1


def test_failed_state_sets_fixed_cooldown(tmp_path):
    """D2：普通失败固定 300 s 冷却。"""
    s = VectorStore(_settings(), workspace=tmp_path)
    s._mark_failed(RuntimeError("boom"), is_import_error=False)
    assert s.state == "failed"
    assert s.error and "boom" in s.error
    assert s._cooldown_seconds == pytest.approx(300.0)


def test_cooldown_expiry_triggers_reload(tmp_path, monkeypatch):
    """D2：冷却到期后任一公开方法访问应重启后台加载（重试机制必须真的生效）。

    回归锁定：`_ready()` 曾读 `self._settings.enabled` 而非 `self.enabled`，
    导致 `enabled` 属性全仓无调用方、重试逻辑成为死代码——失败后永久停在
    failed 直到进程重启。
    """
    s = VectorStore(_settings(), workspace=tmp_path)
    s._mark_failed(RuntimeError("boom"), is_import_error=False)
    assert s.state == "failed"

    reloads: list[int] = []
    monkeypatch.setattr(s, "_start_background_load", lambda: reloads.append(1))

    # 冷却未到期 → 不重启
    assert s.search("x") == []
    assert reloads == []

    # 冷却到期 → 触发重启
    monkeypatch.setattr(s, "_cooldown_until", 0.0)
    assert s.search("x") == []
    assert reloads == [1]


def test_import_error_uses_exponential_backoff_capped(tmp_path):
    """D2：ImportError 指数退避，3600 s 封顶。"""
    s = VectorStore(_settings(), workspace=tmp_path)
    s._mark_failed(ImportError("no chromadb"), is_import_error=True)
    assert s._cooldown_seconds == pytest.approx(600.0)
    s._mark_failed(ImportError("no chromadb"), is_import_error=True)
    assert s._cooldown_seconds == pytest.approx(1200.0)
    for _ in range(10):
        s._mark_failed(ImportError("no chromadb"), is_import_error=True)
    assert s._cooldown_seconds == pytest.approx(3600.0)


def test_dimension_mismatch_rejects_init(tmp_path):
    """R-3：模型实际维度与配置不符 → 拒绝启用并写 vector_error。"""
    s = VectorStore(_settings(), workspace=tmp_path)
    s._activate(_FakeModel(dim=8), object())
    assert s.state == "failed"
    assert s.error and "dimension" in s.error.lower()


def test_matching_dimension_reaches_ready(tmp_path):
    s = VectorStore(_settings(), workspace=tmp_path)
    s._activate(_FakeModel(dim=4), object())
    assert s.state == "ready"
    assert s.error is None


def test_activate_accepts_new_embedding_dimension_api(tmp_path):
    class _NewModel:
        def get_embedding_dimension(self) -> int:
            return 4

    s = VectorStore(_settings(), workspace=tmp_path)
    s._activate(_NewModel(), object())
    assert s.state == "ready"
    assert s.error is None
