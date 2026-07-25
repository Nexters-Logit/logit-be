"""구독 상태 응답 스키마."""

from datetime import datetime

from pydantic import BaseModel, Field

from .models import SubscriptionPlan, SubscriptionType


class PlanStatus(BaseModel):
    subscription_type: SubscriptionType = Field(description="구독 상품 종류 (logit 또는 mcp)")
    plan: SubscriptionPlan | None = Field(description="현재 가입된 플랜. None이면 구독 없음(무료 플랜)")
    is_active: bool = Field(description="현재 이 구독이 활성 상태인지 여부")
    is_auto_renew: bool = Field(
        description="다음 결제일에 자동 갱신될지 여부. false면 취소가 예약된 상태로, expires_at까지는 계속 이용 가능"
    )
    started_at: datetime | None = Field(description="현재 구독 시작 일시. 구독 없으면 None")
    expires_at: datetime | None = Field(description="현재 구독 만료(또는 취소 예약 시 이용 종료) 일시")
    amount: int | None = Field(description="현재 플랜의 월 결제 금액(원, KRW). 구독 없으면 None")
    next_payment_date: datetime | None = Field(
        description="다음 자동 결제 예정일. 취소 예약 상태(is_auto_renew=false)이거나 구독이 없으면 None"
    )


class SubscriptionStatusResponse(BaseModel):
    logit: PlanStatus = Field(description="Logit(자소서 작성) 구독 상태")
    mcp: PlanStatus = Field(description="MCP 구독 상태")
