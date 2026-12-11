"""Aegis Easy-Integrate Wrappers & Framework Adapters."""

from .adapters import (
    wrap_langchain_model,
    wrap_openai_agents_sdk,
    wrap_openai_client,
    wrap_tool_runner,
)
from .bootstrap import AegisBootstrap
from .llm_wrapper import WrappedLLM
from .tool_wrapper import ApprovalRequiredError, WrappedToolRunner, compute_args_hash

__all__ = [
    "AegisBootstrap",
    "ApprovalRequiredError",
    "WrappedLLM",
    "WrappedToolRunner",
    "compute_args_hash",
    "wrap_langchain_model",
    "wrap_openai_agents_sdk",
    "wrap_openai_client",
    "wrap_tool_runner",
]
