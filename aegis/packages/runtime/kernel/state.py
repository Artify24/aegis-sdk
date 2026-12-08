from typing import Annotated, Any
from pydantic import BaseModel, Field
from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from ...models import BehaviorState


class State(BaseModel):
    messages: Annotated[list[BaseMessage], add_messages] = Field(default_factory=list)
    layer1_context: dict = Field(default_factory=dict)
    behavior_state: BehaviorState | None = None
    tool_telemetry: list[dict] = Field(default_factory=list)
    pending_approval: bool = False
    pending_prompt: str | None = None
    pending_sig: str | None = None
    is_approved: bool = False
    session_killed: bool = False
    ifc_taints: dict[str, str] = Field(default_factory=dict)
    aegis_mode: str = "enforce"
    hitl_mode: str = "chat"
    execution_id: str = ""
    policy_rules: list[str] = Field(default_factory=list)
    monitoring_alerts: list[dict[str, Any]] = Field(default_factory=list)
    planner_tool_schema_retries: int = 0
    parked_batch_id: str | None = None
