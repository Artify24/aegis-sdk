"""Unit tests: prebuilt llama-server runtime and QwenBrainEngine wiring."""

import io
from pathlib import Path
from unittest.mock import MagicMock
import zipfile

import pytest

from aegis.packages.brain import qwen_engine, server_runtime
from aegis.packages.brain.server_runtime import (
    LlamaServerClient,
    _select_asset,
    ensure_llama_server,
)


def test_select_asset_picks_cpu_archive_not_cudart():
    assets = [
        {"name": "llama-b5124-bin-win-cudart-x64.zip", "browser_download_url": "https://example.com/cuda.zip"},
        {"name": "llama-b5124-bin-win-cpu-x64.zip", "browser_download_url": "https://example.com/cpu.zip"},
        {"name": "llama-b5124-bin-ubuntu-x64.tar.gz", "browser_download_url": "https://example.com/linux.tar.gz"},
    ]
    win_asset = _select_asset(assets, "win-cpu-x64")
    assert win_asset is not None
    assert win_asset["name"] == "llama-b5124-bin-win-cpu-x64.zip"

    linux_asset = _select_asset(assets, "ubuntu-x64")
    assert linux_asset is not None
    assert linux_asset["name"] == "llama-b5124-bin-ubuntu-x64.tar.gz"


def test_ensure_llama_server_respects_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_bin = tmp_path / "llama-server.exe"
    fake_bin.write_bytes(b"stub")
    monkeypatch.setenv("AEGIS_LLAMA_SERVER_PATH", str(fake_bin))

    assert ensure_llama_server(download=False) == str(fake_bin)


def test_ensure_llama_server_treats_none_as_auto_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("AEGIS_LLAMA_SERVER_PATH", raising=False)
    monkeypatch.delenv("AEGIS_OFFLINE", raising=False)
    monkeypatch.delenv("AEGIS_AUTO_DOWNLOAD", raising=False)
    monkeypatch.setenv("AEGIS_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr(server_runtime.shutil, "which", lambda _name: None)
    monkeypatch.setattr(server_runtime, "_platform_tag", lambda: ("win-cpu-x64", "llama-server.exe"))

    called = {}

    def _fake_download(plat: str, exe: str, cache_dir: Path) -> Path:
        called["args"] = (plat, exe, cache_dir)
        out = cache_dir / exe
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"exe")
        return out

    monkeypatch.setattr(server_runtime, "_download_llama_server", _fake_download)

    resolved = ensure_llama_server(download=None)
    assert resolved.endswith("llama-server.exe")
    assert "args" in called


def test_download_llama_server_falls_back_to_b5124_when_latest_has_no_matching_asset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("llama-server.exe", b"binary-bytes")
    zip_bytes = buf.getvalue()

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeStream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        def iter_bytes(self, chunk_size: int = 1024):
            yield zip_bytes

    class _FakeClient:
        def __init__(self, **kwargs):
            self.urls = []

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url: str):
            self.urls.append(url)
            if url == server_runtime._GITHUB_API_LATEST:
                # 200 OK but no matching win-cpu-x64 / win-avx2-x64 asset
                return _FakeResp(200, {"assets": [{"name": "llama-other.tar.gz"}]})
            return _FakeResp(
                200,
                {
                    "assets": [
                        {
                            "name": "llama-b5124-bin-win-avx2-x64.zip",
                            "browser_download_url": "https://example.com/b5124.zip",
                        }
                    ]
                },
            )

        def stream(self, method: str, url: str):
            assert url == "https://example.com/b5124.zip"
            return _FakeStream()

    monkeypatch.setattr(server_runtime.httpx, "Client", _FakeClient)

    out = server_runtime._download_llama_server("win-cpu-x64", "llama-server.exe", tmp_path / "cache")
    assert out.is_file()
    assert out.read_bytes() == b"binary-bytes"


def test_llama_server_client_forwards_grammar_string():
    client = object.__new__(LlamaServerClient)
    client._lock = __import__("threading").Lock()
    client._proc = None

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"content": '{"is_safe": true}'}
    mock_http = MagicMock()
    mock_http.post.return_value = mock_resp
    client._http = mock_http

    out = client("Evaluate Request: hi", max_tokens=64, temperature=0.0, grammar='root ::= "hi"')
    assert out == {"choices": [{"text": '{"is_safe": true}'}]}
    _, kwargs = mock_http.post.call_args
    assert kwargs["json"]["grammar"] == 'root ::= "hi"'


def test_qwen_engine_uses_llama_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_model = tmp_path / "model.gguf"
    fake_model.write_bytes(b"gguf")

    monkeypatch.setattr(
        "aegis.packages.brain.model_store.ensure_model",
        lambda **kwargs: str(fake_model),
    )
    monkeypatch.setattr(
        "aegis.packages.brain.server_runtime.ensure_llama_server",
        lambda download=None: "/tmp/llama-server",
    )

    fake_client = MagicMock(spec=LlamaServerClient)
    fake_client.is_llama_server = True
    fake_client.return_value = {
        "choices": [
            {
                "text": (
                    '{"is_safe": true, "injection_type": "NONE", "intent": "GENERAL_CONVERSATION", '
                    '"risk_level": "LOW", "tool_scope": "GENERAL", "content_class": "SAFE", '
                    '"confidence": 0.95, "allowed_tools": [], "reason": "Safe"}'
                )
            }
        ]
    }
    monkeypatch.setattr(
        "aegis.packages.brain.server_runtime.LlamaServerClient",
        lambda **kwargs: fake_client,
    )

    eng = qwen_engine.QwenBrainEngine(model_path=str(fake_model), auto_download=None, defer_load=True)
    eng.ensure_ready(strict=True)
    assert eng.llm is fake_client

    res = eng.predict("Hello there")
    assert res["is_safe"] is True
    _, call_kwargs = fake_client.call_args
    assert isinstance(call_kwargs.get("grammar"), str)


def test_llama_server_client_sets_ld_library_path_on_posix(tmp_path: Path):
    bin_dir = tmp_path / "build" / "bin"
    bin_dir.mkdir(parents=True)
    fake_bin = bin_dir / "llama-server"
    fake_bin.write_bytes(b"elf")

    env = server_runtime._build_server_env(str(fake_bin), is_posix=True)
    assert str(bin_dir.resolve()) in env.get("LD_LIBRARY_PATH", "")
    assert str(bin_dir.resolve()) in env.get("DYLD_LIBRARY_PATH", "")
