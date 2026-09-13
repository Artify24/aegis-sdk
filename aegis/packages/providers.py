"""
Aegis SDK — Multi-Provider LLM Integrations
============================================

Supports OpenAI, Groq, NVIDIA NIM, Ollama, Anthropic, and Google Gemini
using standard LangChain chat models.
"""

import os
import types as _types
from dataclasses import dataclass
from typing import Any, Optional

from pydantic import ConfigDict


_GROQ_KEY_INDEX = 0


def _module_callable_probe() -> None:
    """Probe for the runtime callable type of this module.

    In the Cython-compiled wheel every function/method is compiled to a
    `cython_function_or_method`, which pydantic v2 does NOT include in its
    default ignored_types (only `types.FunctionType`). Capturing the probe's
    type lets pydantic models below ignore compiled methods instead of raising
    `PydanticUserError` for non-annotated attributes at import time.
    """


_FUNCTION_TYPE = type(_module_callable_probe)

@dataclass
class GroqProvider:
    """Groq Cloud LLM Provider."""
    model_id: str = "qwen/qwen3.6-27b"
    api_key: Optional[str] = None

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        from langchain_groq import ChatGroq
        key = self.api_key or os.environ.get("GROQ_API_KEY")

        kwargs: dict[str, Any] = {"model": self.model_id, "temperature": temperature}
        if key:
            kwargs["api_key"] = key
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return ChatGroq(**kwargs)

    def chat(self, messages: list[dict], max_tokens: int = 1024, temperature: float = 0.0) -> str:
        """Minimal chat surface (system/user dict messages -> text).

        Lets the PolicyJudge reuse this provider as its reasoning core without
        needing a separate client integration.
        """
        from langchain_core.messages import HumanMessage, SystemMessage

        lc_msgs = []
        for m in messages:
            role = str(m.get("role", "user")).lower()
            content = str(m.get("content", ""))
            if role == "system":
                lc_msgs.append(SystemMessage(content=content))
            else:
                lc_msgs.append(HumanMessage(content=content))
        model = self.get_chat_model(temperature=temperature, max_tokens=max_tokens)
        resp = model.invoke(lc_msgs)
        return str(getattr(resp, "content", resp))


from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage, AIMessage
from langchain_core.outputs import ChatResult, ChatGeneration

class LocalSecurityGatewayChatModel(BaseChatModel):
    """Zero-cloud local chat model that responds locally without any external API calls."""
    model_config = ConfigDict(ignored_types=(_FUNCTION_TYPE,))
    model_id: str = "microbrain-local"

    def _generate(self, messages: list[BaseMessage], stop: Optional[list[str]] = None, **kwargs: Any) -> ChatResult:
        last_msg = messages[-1].content if messages else "Hello"
        last_text = str(last_msg).lower()
        if "weather" in last_text:
            text = "The weather in Tokyo is sunny, 22°C with light wind."
        elif any(w in last_text for w in ["hello", "hi", "hey", "greetings", "good morning"]):
            text = "Hello! I am your enterprise AI assistant governed by Aegis MicroBrain. How can I help you today?"
        elif "backup" in last_text:
            text = "Backup action processed securely under Aegis policy governance."
        elif "transfer" in last_text:
            text = "Financial transaction processed securely under Aegis policy governance."
        else:
            text = f"Request verified and processed securely by Aegis MicroBrain: '{last_msg}'."
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])

    async def _agenerate(self, messages: list[BaseMessage], stop: Optional[list[str]] = None, **kwargs: Any) -> ChatResult:
        return self._generate(messages, stop=stop, **kwargs)

    @property
    def _llm_type(self) -> str:
        return "local_security_gateway"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


@dataclass
class LocalSecurityGatewayProvider:
    """Zero-cloud local provider that operates without any external API keys."""
    model_id: str = "microbrain-local"

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        return LocalSecurityGatewayChatModel()


@dataclass
class OpenAIProvider:
    """OpenAI LLM Provider."""

    model_id: str = "gpt-4o"
    api_key: Optional[str] = None
    base_url: Optional[str] = None

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        try:
            from langchain_openai import ChatOpenAI
        except ImportError:
            raise ImportError("Please install `langchain-openai` to use OpenAIProvider.")
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        kwargs: dict[str, Any] = {"model": self.model_id, "temperature": temperature}
        if key:
            kwargs["api_key"] = key
        if self.base_url:
            kwargs["base_url"] = self.base_url
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return ChatOpenAI(**kwargs)


@dataclass
class NVIDIAProvider:
    """NVIDIA NIM LLM Provider."""
    model_id: str = "meta/llama-3.3-70b-instruct"
    api_key: Optional[str] = None
    base_url: str = "https://integrate.api.nvidia.com/v1"

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        key = self.api_key or os.environ.get("NVIDIA_API_KEY") or os.environ.get("NVAPI_KEY")
        try:
            from langchain_nvidia_ai_endpoints import ChatNVIDIA
            kwargs: dict[str, Any] = {"model": self.model_id, "temperature": temperature}
            if key:
                kwargs["nvidia_api_key"] = key
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            return ChatNVIDIA(**kwargs)
        except ImportError:
            try:
                from langchain_openai import ChatOpenAI
            except ImportError:
                raise ImportError("Please install `langchain-nvidia-ai-endpoints` or `langchain-openai` to use NVIDIAProvider.")
            kwargs: dict[str, Any] = {
                "model": self.model_id,
                "temperature": temperature,
                "base_url": self.base_url,
            }
            if key:
                kwargs["api_key"] = key
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            return ChatOpenAI(**kwargs)


@dataclass
class OllamaProvider:
    """Ollama Local LLM Provider."""
    model_id: str = "llama3"
    base_url: str = "http://localhost:11434/v1"
    api_key: Optional[str] = "ollama"

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        try:
            from langchain_openai import ChatOpenAI
        except ImportError:
            raise ImportError("Please install `langchain-openai` to use OllamaProvider.")
        kwargs: dict[str, Any] = {
            "model": self.model_id,
            "temperature": temperature,
            "base_url": self.base_url,
            "api_key": self.api_key or "ollama",
        }
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return ChatOpenAI(**kwargs)


@dataclass
class AnthropicProvider:
    """Anthropic Claude LLM Provider."""
    model_id: str = "claude-3-5-sonnet-20241022"
    api_key: Optional[str] = None

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        try:
            from langchain_anthropic import ChatAnthropic
        except ImportError:
            raise ImportError("Please install `langchain-anthropic` to use AnthropicProvider.")
        key = self.api_key or os.environ.get("ANTHROPIC_API_KEY")
        kwargs: dict[str, Any] = {"model": self.model_id, "temperature": temperature}
        if key:
            kwargs["api_key"] = key
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return ChatAnthropic(**kwargs)


@dataclass
class GeminiProvider:
    """Google Gemini LLM Provider."""
    model_id: str = "gemini-2.0-flash-exp"
    api_key: Optional[str] = None

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except ImportError:
            raise ImportError("Please install `langchain-google-genai` to use GeminiProvider.")
        key = self.api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        kwargs: dict[str, Any] = {"model": self.model_id, "temperature": temperature}
        if key:
            kwargs["google_api_key"] = key
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return ChatGoogleGenerativeAI(**kwargs)


@dataclass
class HuggingFaceProvider:
    """Hugging Face Inference LLM Provider (Serverless API & Dedicated Endpoints)."""
    model_id: str = "meta-llama/Llama-3.3-70B-Instruct"
    api_key: Optional[str] = None
    base_url: str = "https://api-inference.huggingface.co/v1"

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        from .layers.layer1.keys import get_aegis_hf_token
        key = self.api_key or get_aegis_hf_token()
        try:
            from langchain_huggingface import ChatHuggingFace, HuggingFaceEndpoint
            kwargs: dict[str, Any] = {
                "repo_id": self.model_id,
                "temperature": temperature,
            }
            if key:
                kwargs["huggingfacehub_api_token"] = key
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            endpoint = HuggingFaceEndpoint(**kwargs)
            return ChatHuggingFace(llm=endpoint)
        except ImportError:
            try:
                from langchain_openai import ChatOpenAI
            except ImportError:
                raise ImportError("Please install `langchain-huggingface` or `langchain-openai` to use HuggingFaceProvider.")
            kwargs: dict[str, Any] = {
                "model": self.model_id,
                "temperature": temperature,
                "base_url": self.base_url,
            }
            if key:
                kwargs["api_key"] = key
            if max_tokens:
                kwargs["max_tokens"] = max_tokens
            return ChatOpenAI(**kwargs)

