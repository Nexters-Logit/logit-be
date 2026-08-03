"""결제 요청/응답 스키마."""

import re
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from src.subscription.models import SubscriptionPlan, SubscriptionType

_PHONE_RE = re.compile(r"^01[0-9]{8,9}$")


class PaymentInitiateRequest(BaseModel):
    subscription_type: SubscriptionType = Field(description="결제할 구독 상품 종류 (logit 또는 mcp)")
    plan: SubscriptionPlan = Field(
        description="결제할 플랜. subscription_type=mcp면 basic만, logit이면 lite/pro만 허용"
    )
    phone: str = Field(
        description="구매자 휴대폰 번호. 숫자만 남긴 01012345678 형식으로 정규화되어 저장되며, "
        "PG사(PayApp) 결제 요청의 필수 파라미터(recvphone)로 전달됨"
    )

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, v: str) -> str:
        digits = re.sub(r"\D", "", v)
        if not _PHONE_RE.match(digits):
            raise ValueError("올바른 휴대폰 번호를 입력해주세요. (예: 01012345678)")
        return digits

    @field_validator("plan")
    @classmethod
    def validate_plan_for_type(cls, plan: SubscriptionPlan, info: object) -> SubscriptionPlan:
        sub_type = getattr(info, "data", {}).get("subscription_type")
        if sub_type == SubscriptionType.MCP and plan != SubscriptionPlan.BASIC:
            raise ValueError("MCP 구독은 basic 플랜만 지원합니다.")
        if sub_type == SubscriptionType.LOGIT and plan not in (
            SubscriptionPlan.LITE,
            SubscriptionPlan.PRO,
        ):
            raise ValueError("Logit 구독은 lite 또는 pro 플랜만 지원합니다.")
        return plan


class PaymentInitiateResponse(BaseModel):
    payurl: str = Field(description="결제사(PayApp) 결제 진행 페이지 URL. 클라이언트는 이 URL로 이동/리다이렉트해야 함")
    rebill_no: str = Field(description="정기결제(재청구) 식별을 위해 결제사가 발급한 빌링 번호")


class AdminActivateSubscriptionRequest(BaseModel):
    """PayApp에서는 승인됐지만 웹훅 미반영 등으로 구독이 활성화되지 않은 사용자를 어드민이 수동 구제할 때 사용."""

    plan: SubscriptionPlan = Field(description="활성화할 플랜")
    rebill_no: str | None = Field(default=None, description="PayApp 빌링 번호 (알고 있으면 결제 이력에 기록)")
    mul_no: str | None = Field(default=None, description="PayApp 거래번호 (알고 있으면 결제 이력에 기록)")
    amount: int | None = Field(default=None, description="결제 금액. 미지정 시 현재 plan 가격을 사용")
    notes: str | None = Field(default=None, description="관리자 메모 (구제 사유 등)")


PAY_STATE_LABEL: dict[int, str] = {
    4: "결제완료",
    8: "취소",
    9: "환불",
    32: "취소",
    64: "환불",
}


class PaymentHistoryItem(BaseModel):
    id: UUID = Field(description="결제 기록 ID")
    subscription_type: str = Field(description="구독 상품 종류 (logit 또는 mcp)")
    plan: str = Field(description="결제 시점의 플랜 키")
    amount: int = Field(description="결제 금액(원, KRW)")
    pay_state: int | None = Field(
        description="결제사(PayApp)가 내려주는 원본 상태 코드. 의미는 pay_state_label 참고 "
        "(4=결제완료, 8/32=취소, 9/64=환불)"
    )
    pay_state_label: str | None = Field(description="pay_state를 한글로 변환한 라벨")
    paid_at: datetime | None = Field(description="실제 결제 승인 일시. 아직 승인 전이면 None")
    created_at: datetime = Field(description="결제 기록 생성 일시")
    card_name: str | None = Field(description="결제에 사용된 카드사명")
    card_number: str | None = Field(
        description="결제사가 전달한 카드 식별 문자열. 마스킹 형식은 결제사(PayApp) 정책을 따름"
    )
    receipt_url: str | None = Field(description="결제 영수증 조회 URL")
    subscription_started_at: datetime | None = Field(description="이 결제로 시작된 구독의 시작 일시")
    subscription_expires_at: datetime | None = Field(description="이 결제로 연장된 구독의 만료 일시")

    @classmethod
    def from_record(cls, record: object) -> "PaymentHistoryItem":
        return cls(
            id=record.id,
            subscription_type=record.subscription_type,
            plan=record.plan,
            amount=record.amount,
            pay_state=record.pay_state,
            pay_state_label=PAY_STATE_LABEL.get(record.pay_state) if record.pay_state else None,
            paid_at=record.paid_at,
            created_at=record.created_at,
            card_name=record.card_name,
            card_number=record.card_number,
            receipt_url=record.receipt_url,
            subscription_started_at=record.subscription_started_at,
            subscription_expires_at=record.subscription_expires_at,
        )
