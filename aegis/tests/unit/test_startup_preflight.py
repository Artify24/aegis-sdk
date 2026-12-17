"""Unit tests for startup preflight in Aegis.initialize(), exact exception surfacing, and shared model cache."""

import asyncio
from pathlib import Path

import pytest

from aegis.tests.unit.test_mocks import make_mock_approval_client
from aegis import (
    Aegis,
    AegisState,
    BrainDependencyError,
    LocalModelUnavailableError,
    ModelIntegrityError,
)
from aegis.packages.brain import model_store as ms
from aegis.packages.brain import qwen_engine as qe
from aegis.packages.brain import server_runtime as sr


class _StubProvider:
    model_id = "stub-model"

    def get_chat_model(self, **kwargs):
        class _Chat:
            async def ainvoke(self, *a, **kw):
                return None

            def bind_tools(self, tools):
                return self

        return _Chat()


class TestInitializePreflightErrors:
    def test_missing_llama_cpp_fails_at_initialize_with_specific_exception(self, monkeypatch, tmp_path):
        fake_gguf = tmp_path / "aegis-brain-qwen-0.5b-q4_k_m.gguf"
        fake_gguf.write_bytes(b"ok")
        monkeypatch.setattr(ms, "ensure_model", lambda **kw: str(fake_gguf))
        monkeypatch.setattr(
            sr,
            "ensure_llama_server",
            lambda *, download=None: (_ for _ in ()).throw(
                BrainDependencyError("Local MicroBrain requires `llama-server`.")
            ),
        )

        agent = Aegis("missing-dep").with_provider(_StubProvider())
        with pytest.raises(BrainDependencyError, match="llama-server"):
            asyncio.run(agent.initialize())
        assert agent.state is AegisState.ERRORED

    def test_missing_model_fails_at_initialize_without_aegis_error_wrapping(self, monkeypatch, tmp_path):
        monkeypatch.setenv("AEGIS_AUTO_DOWNLOAD", "0")
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(tmp_path / "absent")])

        agent = Aegis("missing-model").with_provider(_StubProvider())
        with pytest.raises(LocalModelUnavailableError, match="aegis-download-models"):
            asyncio.run(agent.initialize())
        assert agent.state is AegisState.ERRORED

    def test_corrupt_model_fails_at_initialize_with_integrity_error(self, monkeypatch, tmp_path):
        bad_dir = tmp_path / "corrupt"
        bad_dir.mkdir()
        (bad_dir / "aegis-brain-qwen-0.5b-q4_k_m.gguf").write_bytes(b"truncated")
        monkeypatch.delenv("AEGIS_SKIP_MODEL_CHECK", raising=False)
        monkeypatch.setattr(ms, "_iter_core_roots", lambda model_dir=None: [str(bad_dir)])

        agent = Aegis("corrupt-model").with_provider(_StubProvider())
        with pytest.raises(ModelIntegrityError, match="size mismatch"):
            asyncio.run(agent.initialize())
        assert agent.state is AegisState.ERRORED


class TestSharedModelAcrossManyAgents:
    def test_100_agents_share_single_llama_instance_without_per_prompt_reload(self, monkeypatch, tmp_path):
        fake_gguf = tmp_path / "aegis-brain-qwen-0.5b-q4_k_m.gguf"
        fake_gguf.write_bytes(b"shared-gguf")
        monkeypatch.setattr(ms, "ensure_model", lambda **kw: str(fake_gguf))

        load_count = 0

        class _FakeLlamaServer:
            is_llama_server = True

            def __init__(self, *, server_bin, model_path, n_ctx=2048, n_threads=4, verbose=False):
                nonlocal load_count
                load_count += 1
                self.model_path = model_path

            def __call__(self, prompt, **kwargs):
                return {
                    "choices": [{
                        "text": (
                            '{"is_safe": true, "injection_type": "NONE", '
                            '"intent": "GENERAL_CONVERSATION", "risk_level": "LOW", '
                            '"tool_scope": "GENERAL", "content_class": "SAFE", '
                            '"confidence": 0.99, "allowed_tools": [], "reason": "ok"}'
                        )
                    }]
                }

        with qe._MODEL_CACHE_LOCK:
            saved_cache = dict(qe._MODEL_CACHE)
            qe._MODEL_CACHE.clear()

        try:
            monkeypatch.setattr(sr, "ensure_llama_server", lambda *, download=None: "/tmp/llama-server")
            monkeypatch.setattr(sr, "LlamaServerClient", _FakeLlamaServer)

            async def _init_and_run_100():
                agents = []
                for idx in range(100):
                    ag = (
                        Aegis(f"agent-{idx}")
                        .with_provider(_StubProvider())
                        .with_hitl("dashboard", client=make_mock_approval_client())
                    )
                    await ag.initialize()
                    await ag.start()
                    agents.append(ag)

                assert load_count == 1
                # Multiple Layer-1 predict calls across different agents must not reload Llama.
                for ag in agents[:5]:
                    stage = ag._runtime.layer1_stages[0]
                    assert stage._brain is not None
                    res = stage._brain.predict("Hello from shared agent")
                    assert res["is_safe"] is True
                assert load_count == 1

            asyncio.run(_init_and_run_100())
        finally:
            with qe._MODEL_CACHE_LOCK:
                qe._MODEL_CACHE.clear()
                qe._MODEL_CACHE.update(saved_cache)
