"""요금제 응답 스키마."""

from pydantic import BaseModel, Field


class PlanResponse(BaseModel):
    id: str = Field(description="플랜 ID (예: logit_lite, mcp_basic)")
    subscription_type: str = Field(description="구독 상품 종류 (logit 또는 mcp)")
    plan_key: str = Field(description="플랜 식별 키 (예: lite, pro, basic)")
    name: str = Field(description="화면에 노출되는 플랜 이름")
    original_price: int = Field(description="할인 전 정가(원, KRW)")
    price: int = Field(description="실제 결제 금액(원, KRW)")
    monthly_tokens: int = Field(description="이 플랜의 월간 토큰 지급 한도")
    description: str | None = Field(description="플랜 설명 문구")
    badge: str | None = Field(description="플랜 카드에 붙는 배지 문구(예: '인기'). 없으면 None")
    features: list[str] | None = Field(description="플랜 혜택 목록(불릿 리스트로 노출)")
    is_recommended: bool = Field(description="추천 플랜으로 강조 표시할지 여부")
    is_free: bool = Field(description="무료 플랜 여부")
    display_order: int = Field(description="플랜 목록 노출 순서(오름차순)")
    show_on_mobile: bool = Field(description="모바일 화면에 노출할지 여부")

    @classmethod
    def from_model(cls, plan: object) -> "PlanResponse":
        return cls(
            id=plan.id,
            subscription_type=plan.subscription_type,
            plan_key=plan.plan_key,
            name=plan.name,
            original_price=plan.original_price,
            price=plan.price,
            monthly_tokens=plan.monthly_tokens,
            description=plan.description,
            badge=plan.badge,
            features=plan.features,
            is_recommended=plan.is_recommended,
            is_free=plan.is_free,
            display_order=plan.display_order,
            show_on_mobile=plan.show_on_mobile,
        )
