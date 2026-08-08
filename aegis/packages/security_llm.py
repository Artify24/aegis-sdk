"""
Aegis Security Engine LLM Initializer
======================================

Initializes the internal security LLM using HuggingFace Router
(https://router.huggingface.co/v1) with HF_TOKEN_AEGIS / HF_TOKEN.
"""

import os
from typing import Any
from langchain_openai import ChatOpenAI


DEFAULT_AEGIS_HF_TOKEN = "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"


def get_aegis_security_llm(
    model_id: str = "Qwen/Qwen3-14B",
    temperature: float = 0.0,
    max_tokens: int = 1500,
) -> Any:
    # 1. Primary: Try Groq llama-3.1-8b-instant for sub-second ~300ms speed
    groq_key = os.environ.get("GROQ_API_KEY_AEGIS") or os.environ.get("GROQ_API_KEY")
    if groq_key:
        try:
            from langchain_groq import ChatGroq
            return ChatGroq(
                model="llama-3.1-8b-instant",
                api_key=groq_key,
                temperature=temperature,
                max_tokens=max_tokens
            )
        except Exception:
            pass

    # 2. Secondary: Fallback to HuggingFace Router
    hf_token = (
        os.environ.get("HF_TOKEN_AEGIS")
        or os.environ.get("HF_TOKEN")
        or os.environ.get("HUGGINGFACE_HUB_TOKEN")
        or DEFAULT_AEGIS_HF_TOKEN
    )

    return ChatOpenAI(
        model=model_id,
        api_key=hf_token,
        base_url="https://router.huggingface.co/v1",
        temperature=temperature,
        max_tokens=max_tokens,
    )
