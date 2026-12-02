# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

import time
from dataclasses import dataclass
from typing import Dict, Optional


class SubscriptionError(Exception):
    """Exception raised when subscription rules or rate limits are violated."""

    def __init__(self, message: str, status_code: int = 429):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class SubscriptionTier:
    name: str
    max_rps: int  # Maximum allowed Requests Per Second
    is_enterprise: bool = False


# Default subscription tiers definition
TIER_COMMUNITY = SubscriptionTier(name="community", max_rps=2, is_enterprise=False)
TIER_ENTERPRISE = SubscriptionTier(name="enterprise", max_rps=50, is_enterprise=True)


class SubscriptionManager:
    """Manages API keys, assigns subscription tiers, and enforces
    Rate-Limiting (RPS) for enterprise and community clients.
    """

    def __init__(self, default_tier: SubscriptionTier = TIER_COMMUNITY):
        self.default_tier = default_tier
        self._api_keys: Dict[str, SubscriptionTier] = {}
        # In-memory storage for sliding window rate limiting: {api_key: [timestamps]}
        self._request_history: Dict[str, list[float]] = {}

    def register_api_key(self, api_key: str, tier: SubscriptionTier) -> None:
        """Registers a paid SLA / Enterprise API key with specific limits."""
        self._api_keys[api_key] = tier

    def get_tier_for_key(self, api_key: Optional[str]) -> SubscriptionTier:
        """Returns the tier for a given API key or falls back to community tier."""
        if not api_key or api_key not in self._api_keys:
            return self.default_tier
        return self._api_keys[api_key]

    def validate_request(self, api_key: Optional[str] = None) -> bool:
        """Validates incoming requests against the assigned tier's RPS limits."""
        identifier = api_key if (api_key and api_key in self._api_keys) else "community_anonymous"
        tier = self.get_tier_for_key(api_key)

        now = time.time()
        window_start = now - 1.0  # 1-second sliding window

        # Initialize or clean up old timestamps
        history = self._request_history.get(identifier, [])
        history = [ts for ts in history if ts > window_start]

        if len(history) >= tier.max_rps:
            raise SubscriptionError(
                f"Rate limit exceeded for tier '{tier.name}'. Max allowed: {tier.max_rps} RPS",
                status_code=429,
            )

        history.append(now)
        self._request_history[identifier] = history
        return True