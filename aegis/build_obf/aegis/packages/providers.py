"""
Aegis SDK — Multi-Provider LLM Integrations
============================================

Supports OpenAI, Groq, NVIDIA NIM, Ollama, Anthropic, and Google Gemini
using standard LangChain chat models.
"""

import os
from dataclasses import dataclass
from typing import Any, Optional


_GROQ_KEY_INDEX = 0

@dataclass
class GroqProvider:
    """Groq Cloud LLM Provider."""
    model_id: str = "llama-3.3-70b-versatile"
    api_key: Optional[str] = None

    def get_chat_model(self, temperature: float = 0.5, max_tokens: Optional[int] = None) -> Any:
        global _GROQ_KEY_INDEX
        from langchain_groq import ChatGroq
        from .layers.layer1.keys import get_aegis_groq_keys
        keys = get_aegis_groq_keys()
        if self.api_key:
            key = self.api_key
        elif keys:
            key = keys[_GROQ_KEY_INDEX % len(keys)]
            _GROQ_KEY_INDEX += 1
        else:
            key = os.environ.get("GROQ_API_KEY")

        kwargs: dict[str, Any] = {"model": self.model_id, "temperature": temperature}
        if key:
            kwargs["api_key"] = key
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return ChatGroq(**kwargs)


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

