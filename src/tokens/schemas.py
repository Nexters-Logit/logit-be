"""토큰 API 스키마."""

from pydantic import BaseModel, Field


class TokenBalanceResponse(BaseModel):
    balance: int = Field(description="현재 남은 토큰 잔액")
    plan: str = Field(description="사용자의 현재 구독 플랜 키")
    monthly_tokens: int = Field(description="현재 플랜의 월간 토큰 지급 한도(고정값, 누적 지급액이 아님)")
    monthly_grant_received: bool = Field(
        default=False, description="이번 요청 처리 중 이번 달 월간 토큰이 방금 새로 지급되었는지 여부"
    )
    monthly_grant_amount: int = Field(
        default=0, description="monthly_grant_received가 true일 때 방금 지급된 토큰 수량(그 외에는 0)"
    )
    signup_bonus_received: bool = Field(
        default=False, description="이번 요청 처리 중 신규 가입 보너스가 방금 새로 지급되었는지 여부"
    )
    signup_bonus_amount: int = Field(
        default=0, description="signup_bonus_received가 true일 때 방금 지급된 토큰 수량(그 외에는 0)"
    )
    attendance_received: bool = Field(
        default=False, description="오늘 처음 조회하여 출석 보상이 방금 새로 지급되었는지 여부"
    )
    attendance_amount: int = Field(
        default=0, description="attendance_received가 true일 때 방금 지급된 토큰 수량(그 외에는 0)"
    )
    referral_reward_received: bool = Field(
        default=False, description="친구가 내 초대 코드를 사용해 보상이 방금 새로 지급되었는지 여부"
    )
    referral_reward_amount: int = Field(
        default=0, description="referral_reward_received가 true일 때 방금 지급된 토큰 총량(그 외에는 0)"
    )
    referral_reward_count: int = Field(
        default=0, description="referral_reward_amount에 반영된, 방금 새로 집계된 초대 성공 인원 수"
    )
