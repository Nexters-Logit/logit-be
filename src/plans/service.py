"""요금제 설정 조회 (DB 우선, Redis 캐시)."""

import json
import logging
from dataclasses import dataclass

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Plan

logger = logging.getLogger(__name__)

# 어드민에서 플랜을 수정해도 즉시 반영은 필요 없다고 판단(2026-07-25 논의) —
# 매 요청마다 DB를 조회하지 않도록 이 정도 TTL로 캐싱한다.
_CACHE_TTL_SECONDS = 3600

_CACHE_KEY_PREFIX = "plan:config:"


@dataclass(frozen=True)
class PlanConfig:
    monthly_tokens: int
    price: int


async def get_plan_config(
    session: AsyncSession,
    redis: Redis,
    plan_id: str,
    *,
    fallback_monthly_tokens: int = 0,
    fallback_price: int = 0,
) -> PlanConfig:
    """
    플랜 설정(월 지급 토큰, 가격)을 조회한다.

    `plans` 테이블(어드민에서 관리)을 우선 참조하고 Redis에 캐싱해 매 요청마다
    DB를 조회하지 않도록 한다. `plan_id`는 "{subscription_type}:{plan_key}"
    형식(예: "logit:lite")이며, 이 값에 대응하는 DB 행이 없으면(예: 상품화되지
    않은 무료 티어) 호출자가 넘긴 fallback 값을 사용한다.
    """
    cache_key = f"{_CACHE_KEY_PREFIX}{plan_id}"

    cached = await redis.get(cache_key)
    if cached is not None:
        data = json.loads(cached)
        return PlanConfig(monthly_tokens=data["monthly_tokens"], price=data["price"])

    result = await session.execute(
        select(Plan.monthly_tokens, Plan.price).where(Plan.id == plan_id)
    )
    row = result.first()
    if row is not None:
        config = PlanConfig(monthly_tokens=row.monthly_tokens, price=row.price)
    else:
        config = PlanConfig(monthly_tokens=fallback_monthly_tokens, price=fallback_price)
        logger.warning("Plan not found in DB, using fallback config: plan_id=%s", plan_id)

    await redis.set(
        cache_key,
        json.dumps({"monthly_tokens": config.monthly_tokens, "price": config.price}),
        ex=_CACHE_TTL_SECONDS,
    )
    return config
