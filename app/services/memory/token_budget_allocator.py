"""
Dynamic Token Budget Allocator for Capping LLM Prompt Context.
Proportionally scales token budgets based on target LLM max context size.
"""
import logging
from typing import Dict, Any

logger = logging.getLogger("runtimeforce.service.memory.token_budget")


class TokenBudgetAllocator:
    @staticmethod
    def calculate_allocation(total_context_limit: int = 128000) -> Dict[str, int]:
        effective_limit = min(total_context_limit, 128000)
        
        return {
            "system_prompt": int(effective_limit * 0.08),
            "user_prompt": int(effective_limit * 0.05),
            "files": int(effective_limit * 0.25),
            "graph_memory": int(effective_limit * 0.15),
            "git": int(effective_limit * 0.10),
            "decisions": int(effective_limit * 0.07),
            "terminal": int(effective_limit * 0.05),
            "reserve": int(effective_limit * 0.25),
        }

    @staticmethod
    def estimate_tokens(text: str) -> int:
        from app.services.memory.token_estimator import estimate_tokens
        return estimate_tokens(text)

    @staticmethod
    def get_provider_safe_budget(provider: str) -> int:
        """Deprecated: use QuotaTracker.safe_request_tokens (learned limits)."""
        from app.services.llm.quota_tracker import DEFAULT_REQUEST_TOKENS
        return DEFAULT_REQUEST_TOKENS.get((provider or "").lower().strip(), 8000)
