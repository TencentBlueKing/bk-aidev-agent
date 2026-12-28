"""Logical targets share canonical construction, lazy initialization and ownership."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock

import pytest

from aidev_agent.core.tools.runtime_tools.provider import RuntimeBackendResolver
from aidev_agent.core.tools.runtime_tools.types import RuntimeBackend


@pytest.fixture
def backend():
    instance = RuntimeBackend()
    instance.close = MagicMock()
    return instance


def test_alias_does_not_duplicate_deferred_ownership(backend):
    manager = MagicMock()
    resolver = RuntimeBackendResolver(
        defer_manager=manager,
        tenant_id="t",
        agent_code="agent",
        username="alice",
        session_code="session",
    )
    resolver.register_runtime("chosen-file-kit", backend)
    resolver.register_alias("ptc", "chosen-file-kit")
    assert resolver.resolve_backend("ptc") is resolver.resolve_backend("chosen-file-kit")
    key = resolver.compose_runtime_id("chosen-file-kit")
    assert resolver.compose_runtime_id("ptc") == key
    resolver.close()
    manager.defer.assert_called_once_with({key: backend})
    backend.close.assert_not_called()


def test_lazy_alias_is_loaded_once_under_concurrency(backend):
    resolver = RuntimeBackendResolver()
    factory = MagicMock(side_effect=lambda: resolver.register_runtime("chosen", backend))
    resolver.register_lazy_backend("chosen", factory)
    resolver.register_alias("ptc", "chosen")
    factory.assert_not_called()
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(resolver.resolve_backend, ["ptc", "chosen", "ptc", "chosen"]))
    assert all(result is backend for result in results)
    factory.assert_called_once()
    resolver.close()
    resolver.close()
    backend.close.assert_called_once()


def test_alias_get_or_create_uses_the_original_lazy_factory(backend):
    resolver = RuntimeBackendResolver()
    factory = MagicMock(side_effect=lambda: resolver.register_runtime("chosen", backend))
    resolver.register_lazy_backend("chosen", factory)
    resolver.register_alias("ptc", "chosen")
    assert resolver.get_or_create_backend("ptc", "not-a-new-runtime") is backend
    factory.assert_called_once()
    assert resolver.canonical_runtime("ptc") == "chosen"
    resolver.close()


@pytest.mark.parametrize("target", ["missing", "ptc"])
def test_invalid_alias_is_rejected(backend, target):
    resolver = RuntimeBackendResolver().register_runtime("chosen", backend)
    with pytest.raises(ValueError):
        resolver.register_alias("ptc", target)
    resolver.close()


@pytest.mark.parametrize("field", ["tenant_id", "agent_code", "username", "session_code"])
def test_reuse_requires_complete_matching_identity(field):
    manager = MagicMock()
    scope = dict(tenant_id="t", agent_code="g", username="u", session_code="s")
    first = RuntimeBackendResolver(defer_manager=manager, **scope)
    scope[field] += ":other"
    second = RuntimeBackendResolver(defer_manager=manager, **scope)
    assert first.compose_runtime_id("rt") != second.compose_runtime_id("rt")
    scope[field] = ""
    missing = RuntimeBackendResolver(defer_manager=manager, **scope)
    missing.register_runtime_cls("fake", MagicMock())
    missing.get_or_create_backend("rt", "fake", {})
    missing.close()
    manager.get_runtime.assert_not_called()
    manager.defer.assert_not_called()
