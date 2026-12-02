# Copyright (c) 2026 Agentic Payments Authors
# Distributed under the terms of the MIT License.

import time
import pytest
from agentic_payments.subscriptions import (
    SubscriptionManager,
    SubscriptionError,
    TIER_COMMUNITY,
    TIER_ENTERPRISE,
    SubscriptionTier,
)


def test_community_tier_default():
    manager = SubscriptionManager()
    # Anonymous request should receive default community limits (2 RPS)
    assert manager.get_tier_for_key(None) == TIER_COMMUNITY
    assert manager.validate_request(None) is True
    assert manager.validate_request(None) is True


def test_community_rate_limit_exceeded():
    manager = SubscriptionManager()
    # 2 requests allowed per second
    manager.validate_request(None)
    manager.validate_request(None)

    # 3rd request in the same second must fail with HTTP 429
    with pytest.raises(SubscriptionError) as exc_info:
        manager.validate_request(None)
    assert exc_info.value.status_code == 429
    assert "Rate limit exceeded" in str(exc_info.value)


def test_enterprise_high_throughput_access():
    manager = SubscriptionManager()
    ent_key = "sk_live_enterprise_tier_999"
    manager.register_api_key(ent_key, TIER_ENTERPRISE)

    # Enterprise key should allow high RPS (e.g., 10 requests rapidly)
    for _ in range(10):
        assert manager.validate_request(ent_key) is True


def test_custom_sla_tier():
    manager = SubscriptionManager()
    custom_tier = SubscriptionTier(name="vip_sla", max_rps=100, is_enterprise=True)
    custom_key = "sk_live_vip_key"
    manager.register_api_key(custom_key, custom_tier)

    assert manager.get_tier_for_key(custom_key).max_rps == 100