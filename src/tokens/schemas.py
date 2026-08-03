"""토큰 API 스키마."""

from pydantic import BaseModel, Field


class TokenBalanceResponse(BaseModel):
    balance: int = Field(description="현재 남은 토큰 잔액")
    plan: str = Field(description="사용자의 현재 구독 플랜 키")
    monthly_tokens: int = Field(description="현재 플랜의 월간 토큰 지급 한도(고정값, 누적 지급액이 아님)")
    monthly_used: int = Field(
        description="이번 결제 주기 동안 실제로 소모한 토큰 순수량(채팅/초안 사용 - 환불, 관리자 조정 제외)"
    )
    today_received_amount: int = Field(
        default=0, description="오늘(자정 기준) 지급받은 토큰 총량(지급성 거래만 합산, 결제 주기와 무관)"
    )
    monthly_grant_amount: int = Field(
        default=0, description="이번 요청 처리 중 이번 달 월간 토큰이 방금 새로 지급됐다면 그 수량(아니면 0)"
    )
    signup_bonus_amount: int = Field(
        default=0, description="이번 요청 처리 중 신규 가입 보너스가 방금 새로 지급됐다면 그 수량(아니면 0)"
    )
    attendance_amount: int = Field(
        default=0, description="오늘 처음 조회하여 출석 보상이 방금 지급됐다면 그 수량(아니면 0)"
    )
    referral_reward_amount: int = Field(
        default=0, description="친구가 내 초대 코드를 사용해 보상이 방금 지급됐다면 그 총량(아니면 0)"
    )
    referral_reward_count: int = Field(
        default=0, description="referral_reward_amount에 반영된, 방금 새로 집계된 초대 성공 인원 수"
    )
