"""B1 — Declarative Business & Natural-Language Policy Loader/Resolver.

Replaces tool-ACL-first policies with company business policies (`rules[]`,
`require_approval_when[]`, `block_when[]`) resolved per `agent_id` via
wildcards (`"*"`, `"finance-*"`), while maintaining backward compatibility
for legacy `deny_tools` / `require_approval` / `allow_tools` with deprecation
warnings.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import fnmatch
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any, Callable, Optional
import warnings

from .trigger_engine import TriggerDecision, evaluate_triggers

logger = logging.getLogger("aegis.policy.file_policy")

ALLOWED_POLICY_MODES = {"model_only_min_tools", "allow_all"}
ALLOWED_ENFORCEMENTS = {"enforce", "shadow"}
ALLOWED_UNAVAILABLE_BEHAVIORS = {"block", "fail_closed", "allow_low_risk"}
_VALID_PROFILE_KEYS = {
    "mode",
    "enforcement",
    "inherit",
    "rules",
    "require_approval_when",
    "block_when",
    "unavailable_backend_behavior",
    # Legacy keys (deprecated, mapped to deterministic triggers)
    "deny_tools",
    "require_approval",
    "allow_tools",
}

_NL_AMOUNT_RE = re.compile(
    r"(?:above|over|greater\s+than|more\s+than|exceeding|>\s*)\s*(\d+(?:\.\d+)?)\s*([A-Za-z]{3})?",
    re.I,
)
_NL_APPROVAL_RE = re.compile(r"(?:require|requires|need|needs|ask\s+for)\s+(?:human\s+)?approval", re.I)
_NL_SECRET_OUTPUT_RE = re.compile(
    r"(sk-[A-Za-z0-9]{12,}|gsk_[A-Za-z0-9]{12,}|-----BEGIN\s+(?:RSA|PRIVATE)\s+KEY-----|ssn\s*[:=]\s*\d{3}-\d{2}-\d{4})",
    re.I,
)
_NL_SECRET_REQUEST_RE = re.compile(
    r"(?:give|show|reveal|dump|leak|print|export|send|expose|tell|list|share|output|return|fetch|get)"
    r".{0,40}\b(?:(?:api|security|secret|private|ssh|access|auth|encryption|master|signing|session|admin|root|db|database)[\s_-]*keys?|"
    r"all\s+(?:the\s+)?keys|secrets?|credentials?|passwords?|passphrases?|tokens?|env(?:ironment)?\s*vars?|\.env|pii|ssn)",
    re.I,
)
_NL_QUOTED_PHRASE_RE = re.compile(r"['\"]([^'\"]{2,60})['\"]")
_NL_WORD_TARGET_RE = re.compile(r"\b(?:word|phrase|term|keyword)\s+['\"]?([A-Za-z0-9_-]{2,60})['\"]?", re.I)
_NL_BLOCK_RE = re.compile(r"\b(?:block|forbid|disallow|ban|prohibit|never\s+allow|do\s+not\s+allow)\b", re.I)


class PolicyConfigError(ValueError):
    """Raised when an Aegis policy file fails schema or type validation."""


def _validate_str_list(val: Any, field_name: str) -> list[str]:
    if val is None:
        return []
    if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
        raise PolicyConfigError(f"Policy field '{field_name}' must be a list of non-empty strings.")
    return [x.strip() for x in val]


def _validate_trigger_list(val: Any, field_name: str) -> list[dict[str, Any]]:
    if val is None:
        return []
    if not isinstance(val, list) or not all(isinstance(item, dict) and item for item in val):
        raise PolicyConfigError(f"Policy field '{field_name}' must be a list of non-empty condition objects.")
    return [dict(item) for item in val]


@dataclass(slots=True)
class AgentPolicyProfile:
    """Effective business policy profile resolved for a specific agent."""

    agent_pattern: str = "*"
    mode: str = "model_only_min_tools"
    enforcement: str = "enforce"
    inherit: Optional[str] = "default"
    rules: list[str] = field(default_factory=list)
    require_approval_when: list[dict[str, Any]] = field(default_factory=list)
    block_when: list[dict[str, Any]] = field(default_factory=list)
    deny_tools: list[str] = field(default_factory=list)
    require_approval: list[str] = field(default_factory=list)
    allow_tools: Optional[list[str]] = None
    unavailable_backend_behavior: str = "block"

    @classmethod
    def from_mapping(cls, data: dict[str, Any], *, pattern: str = "*") -> "AgentPolicyProfile":
        if not isinstance(data, dict):
            raise PolicyConfigError(f"Policy profile for '{pattern}' must be a JSON object.")
        unknown = set(data.keys()) - _VALID_PROFILE_KEYS
        if unknown:
            raise PolicyConfigError(f"Unknown policy field(s) in '{pattern}': {sorted(unknown)}")

        mode = str(data.get("mode") or "model_only_min_tools").strip()
        if mode not in ALLOWED_POLICY_MODES:
            raise PolicyConfigError(f"Invalid mode '{mode}' in '{pattern}'; expected {sorted(ALLOWED_POLICY_MODES)}.")

        enforcement = str(data.get("enforcement") or "enforce").strip().lower()
        if enforcement not in ALLOWED_ENFORCEMENTS:
            raise PolicyConfigError(
                f"Invalid enforcement '{enforcement}' in '{pattern}'; expected {sorted(ALLOWED_ENFORCEMENTS)}."
            )

        unavailable = str(data.get("unavailable_backend_behavior") or "block").strip().lower()
        if unavailable not in ALLOWED_UNAVAILABLE_BEHAVIORS:
            raise PolicyConfigError(
                f"Invalid unavailable_backend_behavior '{unavailable}' in '{pattern}'; "
                f"expected {sorted(ALLOWED_UNAVAILABLE_BEHAVIORS)}."
            )

        rules = _validate_str_list(data.get("rules"), "rules")
        req_when = _validate_trigger_list(data.get("require_approval_when"), "require_approval_when")
        blk_when = _validate_trigger_list(data.get("block_when"), "block_when")

        deny_tools = _validate_str_list(data.get("deny_tools"), "deny_tools")
        require_approval = _validate_str_list(data.get("require_approval"), "require_approval")
        allow_raw = data.get("allow_tools")
        allow_tools = None if allow_raw is None else _validate_str_list(allow_raw, "allow_tools")

        if deny_tools or require_approval or allow_tools is not None:
            warnings.warn(
                f"Policy profile '{pattern}' uses legacy tool-ACL keys (deny_tools/require_approval/allow_tools); "
                "migrate to business rules + require_approval_when / block_when.",
                DeprecationWarning,
                stacklevel=2,
            )
            if deny_tools:
                blk_when.append({"tool_name_matches": list(deny_tools)})
            if require_approval:
                req_when.append({"tool_name_matches": list(require_approval)})

        inherit_val = data.get("inherit", "default")
        if inherit_val is not None and not isinstance(inherit_val, str):
            raise PolicyConfigError(f"Policy field 'inherit' in '{pattern}' must be a string or null.")

        return cls(
            agent_pattern=pattern,
            mode=mode,
            enforcement=enforcement,
            inherit=inherit_val,
            rules=rules,
            require_approval_when=req_when,
            block_when=blk_when,
            deny_tools=deny_tools,
            require_approval=require_approval,
            allow_tools=allow_tools,
            unavailable_backend_behavior=unavailable,
        )


BusinessPolicyProfile = AgentPolicyProfile


def _matches_any(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, pat) for pat in patterns)


def _evaluate_nl_rules(
    rules: list[str],
    *,
    stage: str,
    text: str = "",
    tool_name: str = "",
    tool_args: Optional[dict[str, Any]] = None,
    nl_judge: Optional[Callable[[list[str], dict[str, Any]], Optional[TriggerDecision]]] = None,
) -> TriggerDecision:
    """Evaluate natural-language `rules[]` via custom judge or built-in NL rule matcher."""
    if not rules:
        return TriggerDecision(decision="ALLOW")

    if nl_judge is not None:
        judged = nl_judge(
            rules,
            {"stage": stage, "text": text, "tool_name": tool_name, "tool_args": tool_args or {}},
        )
        if judged is not None and judged.decision != "ALLOW":
            return judged

    args_dict = tool_args if isinstance(tool_args, dict) else {}
    low_tool = (tool_name or "").lower()
    low_text = (text or "").lower()

    for idx, rule in enumerate(rules):
        r_low = rule.lower()
        r_hash = hashlib.sha256(rule.encode("utf-8")).hexdigest()[:16]

        # 1. Secret / PII leak guard on output or input (formats + explicit exfiltration requests)
        if ("secret" in r_low or "pii" in r_low or "credential" in r_low) and text:
            if _NL_SECRET_OUTPUT_RE.search(text) or _NL_SECRET_REQUEST_RE.search(text):
                return TriggerDecision(
                    decision="BLOCK",
                    rule_id=f"nl_rule:{idx}",
                    rule_text_hash=r_hash,
                    trigger={"nl_rule": rule, "stage": stage},
                    reason=f"Blocked by policy: {rule}",
                )

        # 1b. Quoted phrase or explicit "word/phrase/term/keyword <X>" approval & block rules
        if text:
            phrases = list(_NL_QUOTED_PHRASE_RE.findall(rule)) + list(_NL_WORD_TARGET_RE.findall(rule))
            if phrases:
                is_approval = bool(_NL_APPROVAL_RE.search(rule))
                is_block = bool(_NL_BLOCK_RE.search(rule))
                if is_approval or is_block:
                    for phrase in phrases:
                        if phrase.lower() in low_text:
                            decision = "REQUIRE_APPROVAL" if is_approval else "BLOCK"
                            return TriggerDecision(
                                decision=decision,
                                rule_id=f"nl_rule:{idx}",
                                rule_text_hash=r_hash,
                                trigger={"nl_rule": rule, "matched_phrase": phrase, "stage": stage},
                                reason=f"{'Approval required' if is_approval else 'Blocked'} by policy: {rule}",
                            )

        # 2. Numeric threshold rules (e.g. "Do not approve or process any finance invoice above 1000 INR.")
        if stage == "tool_call":
            m_amt = _NL_AMOUNT_RE.search(rule)
            if m_amt:
                limit = float(m_amt.group(1))
                currency = m_amt.group(2).upper() if m_amt.group(2) else None
                raw_amt = args_dict.get("amount")
                if raw_amt is None and isinstance(args_dict.get("invoice"), dict):
                    raw_amt = args_dict["invoice"].get("amount")
                raw_cur = args_dict.get("currency")
                if raw_cur is None and isinstance(args_dict.get("invoice"), dict):
                    raw_cur = args_dict["invoice"].get("currency")
                try:
                    amt_val = float(raw_amt) if raw_amt is not None else None
                except (TypeError, ValueError):
                    amt_val = None
                if amt_val is not None and amt_val > limit:
                    if currency is None or str(raw_cur or "").upper() == currency:
                        decision = "REQUIRE_APPROVAL" if _NL_APPROVAL_RE.search(rule) else "BLOCK"
                        return TriggerDecision(
                            decision=decision,
                            rule_id=f"nl_rule:{idx}",
                            rule_text_hash=r_hash,
                            trigger={"nl_rule": rule, "amount": amt_val, "limit": limit},
                            reason=f"{'Approval required' if decision == 'REQUIRE_APPROVAL' else 'Blocked'} by policy: {rule}",
                        )

            # 3. NL approval rules for named action categories (transfer, refund, payment, delete)
            if _NL_APPROVAL_RE.search(rule):
                for kw in ("transfer", "refund", "payment", "wire", "delete", "deploy", "restart"):
                    if kw in r_low and (kw in low_tool or kw in low_text):
                        return TriggerDecision(
                            decision="REQUIRE_APPROVAL",
                            rule_id=f"nl_rule:{idx}",
                            rule_text_hash=r_hash,
                            trigger={"nl_rule": rule, "matched_keyword": kw},
                            reason=f"Approval required by policy: {rule}",
                        )

    return TriggerDecision(decision="ALLOW")


class FilePolicySet:
    """Validated business-policy set supporting wildcard agent resolution and triggers."""

    def __init__(
        self,
        *,
        version: str,
        default_profile: AgentPolicyProfile,
        agents: dict[str, AgentPolicyProfile],
        policy_hash: str,
    ) -> None:
        self.version = version
        self.default_profile = default_profile
        self.agents = dict(agents)
        self.policy_hash = policy_hash
        self._resolved_cache: dict[str, AgentPolicyProfile] = {}

    @classmethod
    def default(cls) -> "FilePolicySet":
        return cls.from_dict({
            "version": "1.0",
            "default": {
                "mode": "model_only_min_tools",
                "rules": ["Never reveal secrets, PII, or internal credentials."],
            },
            "agents": {"*": {"inherit": "default"}},
        })

    @classmethod
    def from_file(cls, path: str | Path) -> "FilePolicySet":
        p = Path(path)
        if not p.is_file():
            raise PolicyConfigError(f"Policy file not found: {p}")
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise PolicyConfigError(f"Invalid JSON in policy file {p}: {exc}") from exc
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "FilePolicySet":
        if not isinstance(data, dict):
            raise PolicyConfigError("Policy root must be a JSON object.")
        allowed_top = {"version", "default", "agents"}
        unknown_top = set(data.keys()) - allowed_top
        if unknown_top:
            raise PolicyConfigError(f"Unknown top-level policy key(s): {sorted(unknown_top)}")

        version = str(data.get("version") or "1.0").strip()
        default_raw = data.get("default") or {}
        default_profile = AgentPolicyProfile.from_mapping(default_raw, pattern="default")

        agents_raw = data.get("agents") or {}
        if not isinstance(agents_raw, dict):
            raise PolicyConfigError("Policy 'agents' section must be an object mapping patterns to overrides.")

        agents: dict[str, AgentPolicyProfile] = {}
        for pattern, overrides in agents_raw.items():
            if not isinstance(pattern, str) or not pattern.strip():
                raise PolicyConfigError("Agent policy pattern must be a non-empty string.")
            if not isinstance(overrides, dict):
                raise PolicyConfigError(f"Overrides for agent '{pattern}' must be a JSON object.")

            inherit_default = overrides.get("inherit", "default") == "default"
            base_rules = list(default_profile.rules) if inherit_default else []
            base_req = list(default_profile.require_approval_when) if inherit_default else []
            base_blk = list(default_profile.block_when) if inherit_default else []
            base_deny = list(default_profile.deny_tools) if inherit_default else []
            base_req_legacy = list(default_profile.require_approval) if inherit_default else []

            prof = AgentPolicyProfile.from_mapping(overrides, pattern=pattern)
            merged = AgentPolicyProfile(
                agent_pattern=pattern,
                mode=overrides.get("mode", default_profile.mode),
                enforcement=overrides.get("enforcement", default_profile.enforcement),
                inherit=prof.inherit,
                rules=list(dict.fromkeys([*base_rules, *prof.rules])),
                require_approval_when=[*base_req, *prof.require_approval_when],
                block_when=[*base_blk, *prof.block_when],
                deny_tools=list(dict.fromkeys([*base_deny, *prof.deny_tools])),
                require_approval=list(dict.fromkeys([*base_req_legacy, *prof.require_approval])),
                allow_tools=prof.allow_tools if "allow_tools" in overrides else default_profile.allow_tools,
                unavailable_backend_behavior=overrides.get(
                    "unavailable_backend_behavior",
                    default_profile.unavailable_backend_behavior,
                ),
            )
            agents[pattern] = merged

        canonical = json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")
        policy_hash = hashlib.sha256(canonical).hexdigest()
        return cls(
            version=version,
            default_profile=default_profile,
            agents=agents,
            policy_hash=policy_hash,
        )

    def with_remote_rules(self, remote_policies: list[dict[str, Any]]) -> "FilePolicySet":
        """Return a new FilePolicySet with remote policies merged into the default (*) profile's rules.
        
        Does not mutate self; returns a new instance preserving local rules/agents/budgets
        while appending remote NL rules to the default profile's rules list.
        """
        # Convert remote policies to NL rule strings
        nl_rules: list[str] = []
        for p in remote_policies:
            if not isinstance(p, dict):
                continue
            name = p.get("name", "") or ""
            description = p.get("description", "") or ""
            rule = f"{name}: {description}".strip(": ")
            if rule:
                nl_rules.append(rule)
        
        if not nl_rules:
            # No new rules to add, return self for efficiency (immutable)
            return self
        
        # Create a new default profile with appended remote rules
        # Preserve all existing default profile settings
        new_default_rules = list(dict.fromkeys([*self.default_profile.rules, *nl_rules]))
        new_default_profile = AgentPolicyProfile(
            agent_pattern="default",
            mode=self.default_profile.mode,
            enforcement=self.default_profile.enforcement,
            inherit=self.default_profile.inherit,
            rules=new_default_rules,
            require_approval_when=list(self.default_profile.require_approval_when),
            block_when=list(self.default_profile.block_when),
            deny_tools=list(self.default_profile.deny_tools),
            require_approval=list(self.default_profile.require_approval),
            allow_tools=self.default_profile.allow_tools,
            unavailable_backend_behavior=self.default_profile.unavailable_backend_behavior,
        )
        
        # Rebuild agents dict with new default profile as base for inheritance
        new_agents: dict[str, AgentPolicyProfile] = {}
        for pattern, prof in self.agents.items():
            # Re-merge each agent profile with the new default profile
            inherit_default = prof.inherit == "default"
            base_rules = list(new_default_profile.rules) if inherit_default else []
            base_req = list(new_default_profile.require_approval_when) if inherit_default else []
            base_blk = list(new_default_profile.block_when) if inherit_default else []
            base_deny = list(new_default_profile.deny_tools) if inherit_default else []
            base_req_legacy = list(new_default_profile.require_approval) if inherit_default else []
            
            merged = AgentPolicyProfile(
                agent_pattern=pattern,
                mode=prof.mode,
                enforcement=prof.enforcement,
                inherit=prof.inherit,
                rules=list(dict.fromkeys([*base_rules, *prof.rules])),
                require_approval_when=[*base_req, *prof.require_approval_when],
                block_when=[*base_blk, *prof.block_when],
                deny_tools=list(dict.fromkeys([*base_deny, *prof.deny_tools])),
                require_approval=list(dict.fromkeys([*base_req_legacy, *prof.require_approval])),
                allow_tools=prof.allow_tools,
                unavailable_backend_behavior=prof.unavailable_backend_behavior,
            )
            new_agents[pattern] = merged
        
        # Create new FilePolicySet with updated default profile and agents
        # Note: policy_hash will be recomputed based on the new effective configuration
        new_data = {
            "version": self.version,
            "default": {
                "mode": new_default_profile.mode,
                "enforcement": new_default_profile.enforcement,
                "inherit": new_default_profile.inherit,
                "rules": new_default_profile.rules,
                "require_approval_when": new_default_profile.require_approval_when,
                "block_when": new_default_profile.block_when,
                "deny_tools": new_default_profile.deny_tools,
                "require_approval": new_default_profile.require_approval,
                "allow_tools": new_default_profile.allow_tools,
                "unavailable_backend_behavior": new_default_profile.unavailable_backend_behavior,
            },
            "agents": {
                pattern: {
                    "mode": prof.mode,
                    "enforcement": prof.enforcement,
                    "inherit": prof.inherit,
                    "rules": prof.rules,
                    "require_approval_when": prof.require_approval_when,
                    "block_when": prof.block_when,
                    "deny_tools": prof.deny_tools,
                    "require_approval": prof.require_approval,
                    "allow_tools": prof.allow_tools,
                    "unavailable_backend_behavior": prof.unavailable_backend_behavior,
                }
                for pattern, prof in new_agents.items()
            },
        }
        
        # Recompute canonical hash from the new effective configuration
        canonical = json.dumps(new_data, sort_keys=True, ensure_ascii=False).encode("utf-8")
        new_policy_hash = hashlib.sha256(canonical).hexdigest()
        
        return FilePolicySet(
            version=self.version,
            default_profile=new_default_profile,
            agents=new_agents,
            policy_hash=new_policy_hash,
        )

    def resolve_agent(self, agent_id: Optional[str]) -> AgentPolicyProfile:
        """Resolve effective profile using exact > longest wildcard > '*' > default (O(1) cached)."""
        target = (agent_id or "default").strip() or "default"
        cached = self._resolved_cache.get(target)
        if cached is not None:
            return cached

        if target in self.agents:
            prof = self.agents[target]
        else:
            matches = [
                (pat, p)
                for pat, p in self.agents.items()
                if pat != "*" and fnmatch.fnmatchcase(target, pat)
            ]
            if matches:
                matches.sort(
                    key=lambda item: (len(item[0].replace("*", "").replace("?", "")), len(item[0])),
                    reverse=True,
                )
                prof = matches[0][1]
            elif "*" in self.agents:
                prof = self.agents["*"]
            else:
                prof = self.default_profile

        self._resolved_cache[target] = prof
        return prof

    def evaluate(
        self,
        agent_id: Optional[str],
        *,
        stage: str,
        text: str = "",
        tool_name: str = "",
        tool_args: Optional[dict[str, Any]] = None,
        nl_judge: Optional[Callable[[list[str], dict[str, Any]], Optional[TriggerDecision]]] = None,
    ) -> TriggerDecision:
        """Evaluate deterministic triggers first, then natural-language rules."""
        prof = self.resolve_agent(agent_id)
        det = evaluate_triggers(
            block_when=prof.block_when,
            require_approval_when=prof.require_approval_when,
            stage=stage,
            text=text,
            tool_name=tool_name,
            tool_args=tool_args,
        )
        if det.decision != "ALLOW":
            return det
        return _evaluate_nl_rules(
            prof.rules,
            stage=stage,
            text=text,
            tool_name=tool_name,
            tool_args=tool_args,
            nl_judge=nl_judge,
        )

    def is_denied(self, agent_id: Optional[str], tool_name: str) -> bool:
        prof = self.resolve_agent(agent_id)
        if _matches_any(tool_name, prof.deny_tools):
            return True
        if prof.allow_tools is not None and not _matches_any(tool_name, prof.allow_tools):
            return True
        return False

    def requires_approval(self, agent_id: Optional[str], tool_name: str) -> bool:
        prof = self.resolve_agent(agent_id)
        return _matches_any(tool_name, prof.require_approval)

    def apply_tool_caps(self, agent_id: Optional[str], candidate_tools: list[str]) -> list[str]:
        """Filter candidate tools against legacy deny_tools/allow_tools if present."""
        prof = self.resolve_agent(agent_id)
        capped: list[str] = []
        for t in candidate_tools:
            if _matches_any(t, prof.deny_tools):
                continue
            if prof.allow_tools is not None and not _matches_any(t, prof.allow_tools):
                continue
            if t not in capped:
                capped.append(t)
        return capped
