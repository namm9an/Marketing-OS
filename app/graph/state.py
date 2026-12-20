"""
LangGraph Swarm State Definition
"""

from typing import TypedDict, List, Dict, Any, Optional

class SwarmState(TypedDict, total=False):
    goal_statement: str
    active_agent: str  # 'branding' | 'pr' | 'crawler' | 'governance'
    provider: str
    messages: List[Dict[str, str]]
    positioning_statement: Optional[str]
    selected_option: Optional[str]
    rationale: Optional[str]
    risks: Optional[str]
    confidence: Optional[str]
    knowledge_units: List[Dict[str, Any]]
    trace_id: Optional[str]
    # Written by the governance node.
    escalated: Optional[bool]
    escalation_reason: Optional[str]
    decision_id: Optional[str]
    request_id: Optional[str]
    notice: Optional[str]
    telemetry: Dict[str, Any]
    # Telemetry and provenance citations
    latency_ms: Optional[float]
    total_wall_ms: Optional[float]
    retrieval_ms: Optional[float]
    attempts: Optional[int]
    prompt_tokens: Optional[int]
    completion_tokens: Optional[int]
    thoughts_tokens: Optional[int]
    facts_retrieved: Optional[int]
    source: Optional[str]
    model: Optional[str]
    requested_model: Optional[str]
    fallback_used: Optional[bool]
    evidence_ids: Optional[List[str]]
    invalid_evidence_ids_count: Optional[int]
    unsupported_claims_count: Optional[int]
    grounding: Optional[Dict[str, Any]]
    recalled_memories: Optional[List[Dict[str, Any]]]
    # Tenant & maker-checker identity propagated explicitly across graph nodes
    tenant_id: Optional[str]
    target_org: Optional[str]
    target_industry: Optional[str]
    created_by: Optional[str]
    created_by_user_id: Optional[str]
    social_options: Optional[Dict[str, Any]]
    content_studio: Optional[Dict[str, Any]]
    _defer_persist: Optional[bool]
