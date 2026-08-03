"""결제 서비스 — PayApp 결제 시작 및 웹훅 처리."""

import logging
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.config import settings
from src.plans.models import Plan
from src.subscription.models import Subscription, SubscriptionPlan, SubscriptionType

from .models import PaymentRecord, SubscriptionEvent
from .payapp import cancel_payment, cancel_rebill, register_rebill
from .plans import plan_key
from .schemas import PaymentHistoryItem, PaymentInitiateRequest, PaymentInitiateResponse

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 이벤트 로깅 헬퍼
# ---------------------------------------------------------------------------

async def _log_event(
    session: AsyncSession,
    user_id: UUID,
    sub_type: SubscriptionType | str,
    event_type: str,
    *,
    plan: str | None = None,
    rebill_no: str | None = None,
    amount: int | None = None,
    payapp_response: str | None = None,
    notes: str | None = None,
) -> None:
    """subscription_events에 이벤트를 기록한다."""
    sub_type_str = sub_type.value if isinstance(sub_type, SubscriptionType) else sub_type
    event = SubscriptionEvent(
        user_id=user_id,
        sub_type=sub_type_str,
        event_type=event_type,
        plan=plan,
        rebill_no=rebill_no,
        amount=amount,
        payapp_response=payapp_response,
        notes=notes,
    )
    session.add(event)


async def _log_webhook_failure(
    session: AsyncSession,
    reason: str,
    form_data: dict[str, str],
    *,
    user_id: UUID | None,
    sub_type_str: str = "unknown",
    plan_str: str | None = None,
    rebill_no: str | None = None,
) -> None:
    """
    웹훅 처리 실패를 감사 로그(subscription_events)에 남긴다.

    PayApp 대시보드에서는 결제가 승인됐는데 서버에는 반영이 안 되는 사고를 진단하려면
    "왜 실패했는지"가 DB에 남아있어야 한다 (logger만으로는 어드민 화면에서 확인 불가).
    user_id를 특정할 수 없는 경우(예: var1 파싱 자체가 실패)는 FK 제약상 남길 수 없어
    애플리케이션 로그에만 남는다.
    """
    if user_id is None:
        return
    await _log_event(
        session, user_id, sub_type_str, "WEBHOOK_REJECTED",
        plan=plan_str,
        rebill_no=rebill_no,
        payapp_response=str({k: v for k, v in form_data.items() if k not in ("userid", "linkkey", "linkval")}),
        notes=reason,
    )
    await session.commit()


# ---------------------------------------------------------------------------
# 결제 내역 조회
# ---------------------------------------------------------------------------

async def get_payment_history(
    session: AsyncSession,
    user_id: UUID,
) -> list[PaymentHistoryItem]:
    """유저의 결제 완료 내역을 최신순으로 반환한다."""
    records = (await session.execute(
        select(PaymentRecord)
        .where(
            PaymentRecord.user_id == user_id,
            PaymentRecord.paid_at.isnot(None),
        )
        .order_by(PaymentRecord.paid_at.desc())
    )).scalars().all()

    return [PaymentHistoryItem.from_record(r) for r in records]


# ---------------------------------------------------------------------------
# 결제 시작
# ---------------------------------------------------------------------------

async def initiate_payment(
    session: AsyncSession,
    user_id: UUID,
    req: PaymentInitiateRequest,
) -> PaymentInitiateResponse:
    """
    PayApp 정기결제 등록 URL을 반환한다.

    DB 저장 없음 — 결제 확인은 웹훅에서만 처리한다.
    var1=user_id, var2=plan_key 로 웹훅 매칭에 필요한 정보를 전달한다.

    같은 플랜으로 자동갱신 중인 구독이 이미 있으면 중복 결제를 차단한다.
    취소 예약(is_auto_renew=False) 상태에서 같은 플랜 재구독은 만료 후에만 허용된다.
    다른 플랜으로의 변경(업그레이드/다운그레이드)은 위 두 제약과 무관하게 항상 허용한다 —
    남은 기간을 일할 계산하지 않고 새 플랜 가격을 전액 청구하며, 웹훅 처리 시
    (_activate_subscription) 결제 주기가 오늘부터 즉시 다시 시작되고 월간 토큰도
    바로 재지급된다. 기존 정기결제는 같은 시점에 PayApp에서 취소된다.
    """
    if not settings.PAYAPP_USERID or not settings.PAYAPP_LINKKEY:
        raise RuntimeError("PayApp credentials are not configured.")

    # 중복 결제 방지: "같은 플랜"으로 자동갱신 중인 구독이 이미 있으면 차단.
    # 다른 플랜으로 바꾸려는 시도(업그레이드/다운그레이드)는 차단하지 않는다 —
    # is_auto_renew=False(취소 예약)는 PayApp 등록이 삭제된 상태이므로 재구독 허용
    now = datetime.now(timezone.utc)
    existing_sub = (await session.execute(
        select(Subscription).where(
            Subscription.user_id == user_id,
            Subscription.sub_type == req.subscription_type,
            Subscription.is_active == True,  # noqa: E712
        )
    )).scalar_one_or_none()

    is_same_plan = existing_sub is not None and existing_sub.plan == req.plan

    if existing_sub and existing_sub.is_active and is_same_plan:
        if existing_sub.is_auto_renew and (existing_sub.expires_at is None or existing_sub.expires_at > now):
            raise ValueError(
                f"이미 자동갱신 중인 {req.subscription_type.value} {req.plan.value} 구독이 있습니다. "
                f"만료일: {existing_sub.expires_at.strftime('%Y-%m-%d') if existing_sub.expires_at else '무기한'}"
            )
        if not existing_sub.is_auto_renew and existing_sub.expires_at and existing_sub.expires_at > now:
            raise ValueError(
                f"현재 구독이 {existing_sub.expires_at.strftime('%Y년 %m월 %d일')}에 종료됩니다. "
                "종료 후 재구독해주세요."
            )

    pkey = plan_key(req.subscription_type, req.plan)
    db_plan = (await session.execute(
        select(Plan).where(Plan.id == pkey, Plan.is_active == True)  # noqa: E712
    )).scalar_one_or_none()
    if db_plan is None:
        raise ValueError(f"지원하지 않는 플랜입니다: {pkey}")

    # 재구독 시(같은 플랜, 취소 예약 상태) 기존 만료일 기준으로 결제 주기일 설정.
    # 플랜 변경(다른 플랜)은 오늘을 새 결제 주기일로 삼아야 하므로 적용하지 않는다.
    cycle_day: int | None = None
    if is_same_plan and existing_sub and existing_sub.expires_at and existing_sub.expires_at > now:
        cycle_day = existing_sub.expires_at.day

    try:
        result = await register_rebill(
            userid=settings.PAYAPP_USERID,
            linkkey=settings.PAYAPP_LINKKEY,
            good_name=db_plan.name,
            price=db_plan.price,
            user_id=str(user_id),
            plan_key=pkey,
            feedback_url=settings.PAYAPP_CALLBACK_URL,
            phone=req.phone,
            return_url=f"{settings.FRONTEND_URL}/payment/complete",
            cycle_day=cycle_day,
        )
    except Exception as e:
        logger.error("PayApp API 호출 오류: %s", e)
        raise RuntimeError(f"PayApp 연결 오류: {e}") from e

    if result.get("state") != "1":
        logger.error("PayApp rebillRegist 실패: %s", result)
        raise RuntimeError(
            f"PayApp 오류: {result.get('errorMessage') or result.get('errno', '알 수 없는 오류')}"
        )

    await _log_event(
        session, user_id, req.subscription_type, "INITIATED",
        plan=pkey,
        rebill_no=result.get("rebill_no"),
        amount=db_plan.price,
        payapp_response=str(result),
        notes="결제 페이지 요청",
    )
    await session.commit()

    logger.info(
        "결제 시작: user_id=%s plan=%s rebill_no=%s",
        user_id, plan_key(req.subscription_type, req.plan), result.get("rebill_no"),
    )
    return PaymentInitiateResponse(payurl=result["payurl"], rebill_no=result["rebill_no"])


# ---------------------------------------------------------------------------
# 구독 취소 (사용자 요청)
# ---------------------------------------------------------------------------

async def cancel_subscription(
    session: AsyncSession,
    user_id: UUID,
    sub_type: SubscriptionType,
) -> None:
    """
    구독 자동갱신을 해지한다.

    1. PayApp rebillDelete로 다음 달 자동결제를 중단한다.
       → PayApp 실패 시 RuntimeError를 발생시켜 DB를 업데이트하지 않는다.
    2. is_auto_renew=False로 표시해 만료 시 갱신하지 않음을 기록한다.
    3. 현재 결제 기간(expires_at)까지는 계속 사용 가능하다.
    """
    sub = (await session.execute(
        select(Subscription).where(
            Subscription.user_id == user_id,
            Subscription.sub_type == sub_type,
            Subscription.is_active == True,  # noqa: E712
        )
    )).scalar_one_or_none()

    if sub is None:
        raise ValueError(f"활성화된 {sub_type.value} 구독이 없습니다.")

    if not sub.is_auto_renew:
        raise ValueError(f"이미 취소 예약된 구독입니다. 만료일: {sub.expires_at.strftime('%Y-%m-%d') if sub.expires_at else '없음'}")

    # 가장 최근 결제 레코드에서 rebill_no 조회
    last_record = (await session.execute(
        select(PaymentRecord)
        .where(
            PaymentRecord.user_id == user_id,
            PaymentRecord.subscription_type == sub_type.value,
            PaymentRecord.paid_at.isnot(None),
        )
        .order_by(PaymentRecord.paid_at.desc())
        .limit(1)
    )).scalar_one_or_none()

    rebill_no = last_record.rebill_no if last_record else None

    # PayApp 취소 요청
    if settings.PAYAPP_USERID and settings.PAYAPP_LINKKEY:
        if not rebill_no:
            logger.error(
                "취소 시도했으나 rebill_no 없음: user_id=%s type=%s last_record=%s",
                user_id, sub_type, last_record,
            )
            raise RuntimeError("결제 기록(rebill_no)을 찾을 수 없어 PayApp 취소를 진행할 수 없습니다.")

        logger.info("PayApp rebillDelete 요청: rebill_no=%s user_id=%s type=%s", rebill_no, user_id, sub_type)

        try:
            result = await cancel_rebill(
                userid=settings.PAYAPP_USERID,
                linkkey=settings.PAYAPP_LINKKEY,
                rebill_no=rebill_no,
            )
        except Exception as e:
            logger.error(
                "PayApp rebillDelete 네트워크 오류: rebill_no=%s user_id=%s error=%s",
                rebill_no, user_id, e,
            )
            await _log_event(
                session, user_id, sub_type, "CANCEL_PAYAPP_FAIL",
                plan=sub.plan.value if sub.plan else None,
                rebill_no=rebill_no,
                notes=f"네트워크 오류: {e}",
            )
            await session.commit()
            raise RuntimeError(f"PayApp 연결 오류: {e}") from e

        if result.get("state") != "1":
            errno = result.get("errno", "")
            errmsg = result.get("errorMessage", "알 수 없는 오류")
            logger.error(
                "PayApp rebillDelete 실패: rebill_no=%s errno=%s message=%s response=%s",
                rebill_no, errno, errmsg, result,
            )
            await _log_event(
                session, user_id, sub_type, "CANCEL_PAYAPP_FAIL",
                plan=sub.plan.value if sub.plan else None,
                rebill_no=rebill_no,
                payapp_response=str(result),
                notes=f"errno={errno}: {errmsg}",
            )
            await session.commit()
            raise RuntimeError(f"PayApp 정기결제 취소 실패 (errno={errno}): {errmsg}")

        logger.info("PayApp rebillDelete 성공: rebill_no=%s result=%s", rebill_no, result)
        await _log_event(
            session, user_id, sub_type, "CANCEL_PAYAPP_OK",
            plan=sub.plan.value if sub.plan else None,
            rebill_no=rebill_no,
            payapp_response=str(result),
        )
    else:
        # 로컬 개발 환경 (PayApp 미설정)
        logger.warning("PayApp 미설정 — DB만 취소 예약: user_id=%s type=%s", user_id, sub_type)

    # DB 업데이트 + 최종 이벤트 로그
    sub.is_auto_renew = False
    session.add(sub)

    await _log_event(
        session, user_id, sub_type, "CANCELLED",
        plan=sub.plan.value if sub.plan else None,
        rebill_no=rebill_no,
        notes=f"사용자 취소 요청. 만료일: {sub.expires_at.strftime('%Y-%m-%d') if sub.expires_at else '없음'}",
    )
    await session.commit()
    logger.info("구독 취소 완료: user_id=%s type=%s expires_at=%s", user_id, sub_type, sub.expires_at)


# ---------------------------------------------------------------------------
# 구독 즉시 비활성화 (관리자 전용)
# ---------------------------------------------------------------------------

async def admin_deactivate_subscription(
    session: AsyncSession,
    user_id: UUID,
    sub_type: SubscriptionType,
    admin_notes: str = "관리자 직접 비활성화",
) -> None:
    """
    관리자가 구독을 즉시 비활성화한다.

    1. PayApp rebillDelete 호출 (실패 시에도 DB는 업데이트)
    2. is_active=False, is_auto_renew=False
    3. MCP 토큰 무효화
    """
    sub = (await session.execute(
        select(Subscription).where(
            Subscription.user_id == user_id,
            Subscription.sub_type == sub_type,
        )
    )).scalar_one_or_none()

    if sub is None:
        raise ValueError(f"{sub_type.value} 구독이 없습니다.")

    # 가장 최근 결제 레코드에서 rebill_no 조회
    last_record = (await session.execute(
        select(PaymentRecord)
        .where(
            PaymentRecord.user_id == user_id,
            PaymentRecord.subscription_type == sub_type.value,
            PaymentRecord.paid_at.isnot(None),
        )
        .order_by(PaymentRecord.paid_at.desc())
        .limit(1)
    )).scalar_one_or_none()

    rebill_no = last_record.rebill_no if last_record else None
    payapp_result_str: str | None = None

    # PayApp 취소 시도 (관리자 비활성화는 PayApp 실패해도 DB 업데이트)
    if settings.PAYAPP_USERID and settings.PAYAPP_LINKKEY and rebill_no:
        logger.info("관리자 비활성화 — PayApp rebillDelete 요청: rebill_no=%s user_id=%s", rebill_no, user_id)
        try:
            result = await cancel_rebill(
                userid=settings.PAYAPP_USERID,
                linkkey=settings.PAYAPP_LINKKEY,
                rebill_no=rebill_no,
            )
            payapp_result_str = str(result)
            if result.get("state") != "1":
                logger.error(
                    "관리자 비활성화 — PayApp rebillDelete 실패 (DB는 업데이트): rebill_no=%s result=%s",
                    rebill_no, result,
                )
                await _log_event(
                    session, user_id, sub_type, "CANCEL_PAYAPP_FAIL",
                    rebill_no=rebill_no,
                    payapp_response=payapp_result_str,
                    notes=f"관리자 비활성화 중 PayApp 실패. {admin_notes}",
                )
            else:
                logger.info("관리자 비활성화 — PayApp 취소 성공: rebill_no=%s", rebill_no)
                await _log_event(
                    session, user_id, sub_type, "CANCEL_PAYAPP_OK",
                    rebill_no=rebill_no,
                    payapp_response=payapp_result_str,
                )
        except Exception as e:
            logger.error("관리자 비활성화 — PayApp 오류 (DB는 업데이트): rebill_no=%s error=%s", rebill_no, e)
            await _log_event(
                session, user_id, sub_type, "CANCEL_PAYAPP_FAIL",
                rebill_no=rebill_no,
                notes=f"네트워크 오류: {e}. {admin_notes}",
            )
    else:
        logger.warning(
            "관리자 비활성화 — PayApp 스킵 (설정 없음 또는 rebill_no 없음): user_id=%s type=%s",
            user_id, sub_type,
        )

    # DB 즉시 비활성화
    sub.is_active = False
    sub.is_auto_renew = False
    if sub_type == SubscriptionType.MCP:
        sub.token = None
    session.add(sub)

    await _log_event(
        session, user_id, sub_type, "DEACTIVATED",
        plan=sub.plan.value if sub.plan else None,
        rebill_no=rebill_no,
        notes=admin_notes,
    )
    await session.commit()
    logger.info("구독 즉시 비활성화 완료: user_id=%s type=%s notes=%s", user_id, sub_type, admin_notes)


# ---------------------------------------------------------------------------
# 구독 수동 활성화 (관리자 전용 — PayApp 승인됐으나 웹훅 미반영된 사고 구제용)
# ---------------------------------------------------------------------------

async def admin_activate_subscription(
    session: AsyncSession,
    user_id: UUID,
    sub_type: SubscriptionType,
    plan: SubscriptionPlan,
    *,
    rebill_no: str | None = None,
    mul_no: str | None = None,
    amount: int | None = None,
    admin_notes: str = "관리자 수동 활성화",
) -> None:
    """
    관리자가 구독을 수동으로 활성화한다.

    PayApp 대시보드에서는 결제가 승인됐지만 웹훅 처리 실패 등으로 서버에
    반영되지 않은 사용자를 구제하기 위한 엔드포인트. 웹훅 처리와 동일하게
    PaymentRecord(pay_state=4)를 남기고 _activate_subscription으로 구독을 활성화한다.
    """
    pkey = plan_key(sub_type, plan)
    db_plan = (await session.execute(
        select(Plan).where(Plan.id == pkey)
    )).scalar_one_or_none()
    if db_plan is None:
        raise ValueError(f"지원하지 않는 플랜입니다: {pkey}")

    now = datetime.now(timezone.utc)
    record = PaymentRecord(
        id=uuid4(),
        user_id=user_id,
        subscription_type=sub_type.value,
        plan=plan.value,
        amount=amount if amount is not None else db_plan.price,
        rebill_no=rebill_no,
        mul_no=mul_no,
        pay_state=4,
        paid_at=now,
        raw_webhook_data=f"관리자 수동 활성화: {admin_notes}",
    )
    session.add(record)
    await _activate_subscription(session, record)

    await _log_event(
        session, user_id, sub_type, "ACTIVATED",
        plan=plan.value,
        rebill_no=rebill_no,
        amount=record.amount,
        notes=f"관리자 수동 활성화. {admin_notes}",
    )
    await session.commit()
    logger.info(
        "관리자 수동 구독 활성화 완료: user_id=%s type=%s plan=%s rebill_no=%s",
        user_id, sub_type.value, plan.value, rebill_no,
    )


# ---------------------------------------------------------------------------
# 웹훅 처리
# ---------------------------------------------------------------------------

async def handle_webhook(
    session: AsyncSession,
    form_data: dict[str, str],
) -> str:
    """
    PayApp 웹훅 처리.

    결제 완료(pay_state=4) 시에만 PaymentRecord를 생성한다.
    취소·환불(8/9/32/64) 시에는 기존 레코드를 찾아 구독을 비활성화한다.

    Returns:
        "SUCCESS" or "FAIL"
    """
    if not settings.PAYAPP_USERID or not settings.PAYAPP_LINKKEY or not settings.PAYAPP_LINKVAL:
        logger.error("PayApp 인증 정보가 설정되지 않았습니다.")
        return "FAIL"

    if not _verify_webhook(form_data):
        logger.warning("PayApp 웹훅 검증 실패: %s", form_data)
        parsed_user_id: UUID | None = None
        try:
            parsed_user_id = UUID(form_data.get("var1", ""))
        except ValueError:
            pass
        parsed_var2 = form_data.get("var2", "")
        await _log_webhook_failure(
            session, "웹훅 검증 실패 (userid/linkkey/linkval 불일치)", form_data,
            user_id=parsed_user_id,
            sub_type_str=parsed_var2.split(":")[0] if ":" in parsed_var2 else "unknown",
        )
        return "FAIL"

    rebill_no = form_data.get("rebill_no", "")
    pay_state = int(form_data.get("pay_state", "0"))
    mul_no = form_data.get("mul_no")

    logger.info(
        "PayApp 웹훅 수신: rebill_no=%s mul_no=%s pay_state=%s price=%s var1=%s var2=%s",
        rebill_no, mul_no, pay_state,
        form_data.get("price"), form_data.get("var1"), form_data.get("var2"),
    )

    if pay_state == 4:
        return await _handle_payment_complete(session, form_data, rebill_no, mul_no)
    elif pay_state in (8, 9, 32, 64):
        return await _handle_payment_cancel(session, form_data, rebill_no, pay_state, mul_no)
    else:
        logger.info("PayApp 웹훅: 처리 대상 아닌 pay_state=%s", pay_state)
        return "SUCCESS"


def _verify_webhook(form_data: dict[str, str]) -> bool:
    """PayApp 웹훅 인증 — timing-safe 비교."""
    return (
        secrets.compare_digest(form_data.get("userid", ""), settings.PAYAPP_USERID or "")
        and secrets.compare_digest(form_data.get("linkkey", ""), settings.PAYAPP_LINKKEY or "")
        and secrets.compare_digest(form_data.get("linkval", ""), settings.PAYAPP_LINKVAL or "")
    )


async def _handle_payment_complete(
    session: AsyncSession,
    form_data: dict[str, str],
    rebill_no: str,
    mul_no: str | None,
) -> str:
    """결제 완료 처리 — PaymentRecord 생성 + 구독 활성화 + 이벤트 로그."""

    # 중복 웹훅 방지
    # rebill_no는 정기결제 "계약"당 고정값이라 매월 자동 재결제 때도 동일하게
    # 유지된다 (PayApp 공식 문서: rebill_no=계약 식별, mul_no=거래마다 새로 발급).
    # rebill_no로 dedupe하면 최초 결제 이후의 모든 자동 재결제 웹훅이 "이미 처리됨"으로
    # 오인되어 무시되고, 구독 연장·월간 토큰 재지급이 두 번째 달부터 전혀 안 일어난다.
    # 반드시 거래 단위로 유일한 mul_no 기준으로 dedupe해야 한다.
    if not mul_no:
        logger.warning("웹훅 mul_no 누락 — 중복 방지 스킵: rebill_no=%s", rebill_no)
    else:
        existing = (await session.execute(
            select(PaymentRecord).where(PaymentRecord.mul_no == mul_no)
        )).scalar_one_or_none()

        if existing and existing.paid_at is not None:
            logger.info("중복 웹훅 무시: mul_no=%s", mul_no)
            return "SUCCESS"

    # var1=user_id, var2=plan_key 파싱
    try:
        user_id = UUID(form_data.get("var1", ""))
    except ValueError:
        logger.error("웹훅 var1(user_id) 파싱 실패: %s", form_data.get("var1"))
        return "FAIL"

    plan_key_str = form_data.get("var2", "")
    db_plan = (await session.execute(
        select(Plan).where(Plan.id == plan_key_str)
    )).scalar_one_or_none()
    if db_plan is None:
        logger.error("웹훅 var2(plan_key) 알 수 없음: %s", plan_key_str)
        await _log_webhook_failure(
            session, f"var2(plan_key) 알 수 없음: {plan_key_str}", form_data,
            user_id=user_id,
            sub_type_str=plan_key_str.split(":")[0] if ":" in plan_key_str else "unknown",
            rebill_no=rebill_no,
        )
        return "FAIL"

    sub_type_str, plan_str = plan_key_str.split(":")

    # 금액 검증 (위변조 방지) — payapp은 모든 웹훅에 price를 항상 포함
    webhook_price_str = form_data.get("price", "")
    if not webhook_price_str:
        logger.warning("웹훅 price 필드 누락: rebill_no=%s", rebill_no)
        await _log_webhook_failure(
            session, "price 필드 누락", form_data,
            user_id=user_id, sub_type_str=sub_type_str, plan_str=plan_str, rebill_no=rebill_no,
        )
        return "FAIL"
    try:
        if int(webhook_price_str) != db_plan.price:
            logger.warning(
                "웹훅 금액 불일치: expected=%d received=%s rebill_no=%s",
                db_plan.price, webhook_price_str, rebill_no,
            )
            await _log_webhook_failure(
                session,
                f"금액 불일치: expected={db_plan.price} received={webhook_price_str}",
                form_data,
                user_id=user_id, sub_type_str=sub_type_str, plan_str=plan_str, rebill_no=rebill_no,
            )
            return "FAIL"
    except ValueError:
        logger.warning("웹훅 price 파싱 불가: %s rebill_no=%s", webhook_price_str, rebill_no)
        await _log_webhook_failure(
            session, f"price 파싱 불가: {webhook_price_str}", form_data,
            user_id=user_id, sub_type_str=sub_type_str, plan_str=plan_str, rebill_no=rebill_no,
        )
        return "FAIL"

    now = datetime.now(timezone.utc)

    record = PaymentRecord(
        id=uuid4(),
        user_id=user_id,
        subscription_type=sub_type_str,
        plan=plan_str,
        amount=db_plan.price,
        rebill_no=rebill_no,
        mul_no=mul_no,
        pay_state=4,
        paid_at=now,
        card_name=form_data.get("card_name"),
        card_number=form_data.get("card_num"),
        receipt_url=form_data.get("csturl"),
        raw_webhook_data=str({k: v for k, v in form_data.items() if k not in ("userid", "linkkey", "linkval")}),
    )
    session.add(record)
    await _activate_subscription(session, record)

    sub_type = SubscriptionType(sub_type_str)
    await _log_event(
        session, user_id, sub_type, "ACTIVATED",
        plan=plan_str,
        rebill_no=rebill_no,
        amount=db_plan.price,
        payapp_response=str({k: v for k, v in form_data.items() if k not in ("userid", "linkkey", "linkval")}),
        notes=f"결제 완료. mul_no={mul_no}",
    )
    await session.commit()

    logger.info("결제 완료 처리: user_id=%s plan=%s rebill_no=%s amount=%d", user_id, plan_key_str, rebill_no, db_plan.price)
    return "SUCCESS"


async def _handle_payment_cancel(
    session: AsyncSession,
    form_data: dict[str, str],
    rebill_no: str,
    pay_state: int,
    mul_no: str | None,
) -> str:
    """취소·환불 처리 — 기존 PaymentRecord 업데이트 + 구독 비활성화 + 이벤트 로그."""

    pay_state_labels = {8: "취소", 9: "환불", 32: "취소", 64: "환불"}
    label = pay_state_labels.get(pay_state, f"pay_state={pay_state}")

    # rebill_no는 정기결제 계약당 고정값이라 여러 달의 PaymentRecord가 같은 rebill_no를
    # 공유할 수 있다 (mul_no만 거래마다 유일). 이 취소/환불이 특정 거래(mul_no)를
    # 가리키면 그 거래를 우선 특정하고, 없으면 가장 최근 결제 건을 사용한다.
    record = None
    if mul_no:
        record = (await session.execute(
            select(PaymentRecord).where(PaymentRecord.mul_no == mul_no)
        )).scalar_one_or_none()
    if record is None:
        record = (await session.execute(
            select(PaymentRecord)
            .where(PaymentRecord.rebill_no == rebill_no)
            .order_by(PaymentRecord.created_at.desc())
            .limit(1)
        )).scalar_one_or_none()

    user_id: UUID | None = None
    sub_type_str: str | None = None

    if record is not None:
        record.pay_state = pay_state
        record.raw_webhook_data = str({k: v for k, v in form_data.items() if k not in ("userid", "linkkey", "linkval")})
        session.add(record)
        user_id = record.user_id
        sub_type_str = record.subscription_type
        await _deactivate_subscription(session, record.user_id, SubscriptionType(record.subscription_type))
    else:
        # 결제 완료 이전 취소 — var1/var2로 구독만 비활성화
        try:
            user_id = UUID(form_data.get("var1", ""))
            sub_type_str = form_data.get("var2", "").split(":")[0]
            sub_type = SubscriptionType(sub_type_str)
        except (ValueError, IndexError):
            logger.error("취소 웹훅 파싱 실패: %s", form_data)
            return "FAIL"
        await _deactivate_subscription(session, user_id, sub_type)

    if user_id and sub_type_str:
        await _log_event(
            session, user_id, SubscriptionType(sub_type_str), "DEACTIVATED",
            rebill_no=rebill_no,
            payapp_response=str({k: v for k, v in form_data.items() if k not in ("userid", "linkkey", "linkval")}),
            notes=f"PayApp 웹훅 {label}. pay_state={pay_state}",
        )

    await session.commit()
    logger.info("취소·환불 처리 완료: rebill_no=%s pay_state=%s(%s)", rebill_no, pay_state, label)
    return "SUCCESS"


async def refund_payment(
    session: AsyncSession,
    payment_id: UUID,
    admin_notes: str = "관리자 환불",
) -> None:
    """
    어드민이 단건 결제를 환불한다.

    - PayApp cancel 호출로 즉시 환불
    - PaymentRecord.pay_state = 9(환불)로 업데이트
    - 구독 기간은 유지 (남은 기간 사용 가능)
    - REFUNDED 이벤트 로그
    """
    # SELECT FOR UPDATE: 동시 요청 시 이중 환불 방지
    record = (await session.execute(
        select(PaymentRecord).where(PaymentRecord.id == payment_id).with_for_update()
    )).scalar_one_or_none()

    if record is None:
        raise ValueError("결제 기록을 찾을 수 없습니다.")
    if record.pay_state != 4:
        raise ValueError(f"완료 상태(4)인 결제만 환불 가능합니다. 현재 pay_state={record.pay_state}")
    if not record.mul_no:
        raise RuntimeError("PayApp 거래번호(mul_no)가 없어 환불할 수 없습니다.")

    if not settings.PAYAPP_USERID or not settings.PAYAPP_LINKKEY:
        raise RuntimeError("PayApp credentials are not configured.")

    try:
        result = await cancel_payment(
            userid=settings.PAYAPP_USERID,
            linkkey=settings.PAYAPP_LINKKEY,
            mul_no=record.mul_no,
            cancel_memo=admin_notes,
        )
    except Exception as e:
        logger.error("PayApp 환불 오류: payment_id=%s mul_no=%s error=%s", payment_id, record.mul_no, e)
        raise RuntimeError(f"PayApp 연결 오류: {e}") from e

    if result.get("state") != "1":
        errno = result.get("errno", "")
        errmsg = result.get("errorMessage", "알 수 없는 오류")
        logger.error("PayApp 환불 실패: payment_id=%s errno=%s msg=%s result=%s", payment_id, errno, errmsg, result)
        raise RuntimeError(f"PayApp 환불 실패 (errno={errno}): {errmsg}")

    record.pay_state = 9
    session.add(record)

    await _log_event(
        session, record.user_id, SubscriptionType(record.subscription_type), "REFUNDED",
        plan=record.plan,
        rebill_no=record.rebill_no,
        amount=record.amount,
        payapp_response=str(result),
        notes=f"{admin_notes}. mul_no={record.mul_no}",
    )
    await session.commit()
    logger.info("환불 완료: payment_id=%s mul_no=%s amount=%d", payment_id, record.mul_no, record.amount)


async def _cancel_previous_rebill(
    session: AsyncSession,
    record: PaymentRecord,
) -> None:
    """
    플랜 변경으로 대체되는 이전 정기결제를 PayApp에서 취소한다.

    실패해도 새 구독 활성화는 계속 진행한다 (사용자가 이미 새 플랜 결제를 완료했으므로
    이걸 막을 이유가 없다) — 다만 이중 청구 위험이 남으므로 반드시 로그를 남겨
    운영자가 수동으로 PayApp 정기결제를 확인/해지할 수 있게 한다.
    """
    prev = (await session.execute(
        select(PaymentRecord)
        .where(
            PaymentRecord.user_id == record.user_id,
            PaymentRecord.subscription_type == record.subscription_type,
            PaymentRecord.paid_at.isnot(None),
            PaymentRecord.id != record.id,
        )
        .order_by(PaymentRecord.paid_at.desc())
        .limit(1)
    )).scalar_one_or_none()

    if prev is None or not prev.rebill_no or prev.rebill_no == record.rebill_no:
        return

    if not settings.PAYAPP_USERID or not settings.PAYAPP_LINKKEY:
        logger.warning(
            "플랜 변경 — 이전 정기결제 취소 스킵 (PayApp 미설정, 수동 확인 필요): prev_rebill_no=%s",
            prev.rebill_no,
        )
        return

    try:
        result = await cancel_rebill(
            userid=settings.PAYAPP_USERID,
            linkkey=settings.PAYAPP_LINKKEY,
            rebill_no=prev.rebill_no,
        )
        if result.get("state") != "1":
            logger.error(
                "플랜 변경 — 이전 정기결제 취소 실패 (이중 청구 위험, 수동 확인 필요): "
                "user_id=%s prev_rebill_no=%s result=%s",
                record.user_id, prev.rebill_no, result,
            )
        else:
            logger.info(
                "플랜 변경 — 이전 정기결제 취소 성공: user_id=%s prev_rebill_no=%s new_rebill_no=%s",
                record.user_id, prev.rebill_no, record.rebill_no,
            )
    except Exception as e:
        logger.error(
            "플랜 변경 — 이전 정기결제 취소 오류 (이중 청구 위험, 수동 확인 필요): "
            "user_id=%s prev_rebill_no=%s error=%s",
            record.user_id, prev.rebill_no, e,
        )


async def _activate_subscription(
    session: AsyncSession,
    record: PaymentRecord,
) -> None:
    """
    결제 완료 후 구독을 1개월 활성화한다. MCP는 즉시 토큰도 발급.

    started_at을 항상 지금 시각으로 갱신하므로, 플랜 변경(업그레이드/다운그레이드) 시
    월간 토큰 지급 기준일(anchor)도 오늘로 자동 이동한다 (tokens/service.py의
    _current_billing_period_start가 subscription.started_at.day를 그때그때 다시 읽기 때문).
    """
    from src.security import create_mcp_token

    sub_type = SubscriptionType(record.subscription_type)
    plan = SubscriptionPlan(record.plan)
    now = datetime.now(timezone.utc)

    stmt = select(Subscription).where(
        Subscription.user_id == record.user_id,
        Subscription.sub_type == sub_type,
    )
    sub = (await session.execute(stmt)).scalar_one_or_none()

    expires = now + timedelta(days=31)

    # 플랜 변경(업그레이드/다운그레이드) — 기존에 자동갱신 중이던 정기결제가 있으면
    # PayApp에서 취소해야 한다. 안 그러면 예전 플랜과 새 플랜이 매달 동시에
    # 이중 청구된다. initiate_payment가 "다른 플랜"으로의 결제는 기존 구독 상태와
    # 무관하게 허용하므로, 여기서 대체되는 이전 정기결제를 정리해줘야 한다.
    if sub is not None and sub.is_auto_renew:
        await _cancel_previous_rebill(session, record)

    if sub is None:
        sub = Subscription(
            user_id=record.user_id,
            sub_type=sub_type,
            is_active=True,
            is_auto_renew=True,
            plan=plan,
            started_at=now,
            expires_at=expires,
        )
    else:
        sub.is_active = True
        sub.is_auto_renew = True
        sub.plan = plan
        sub.started_at = now
        sub.expires_at = expires

    if sub_type == SubscriptionType.MCP:
        sub.token = create_mcp_token(subject=str(record.user_id), expires_at=expires)

    record.subscription_started_at = now
    record.subscription_expires_at = expires

    session.add(sub)


async def _deactivate_subscription(
    session: AsyncSession,
    user_id: UUID,
    sub_type: SubscriptionType,
) -> None:
    """결제 취소·환불 웹훅 수신 시 구독을 즉시 비활성화한다."""
    sub = (await session.execute(
        select(Subscription).where(
            Subscription.user_id == user_id,
            Subscription.sub_type == sub_type,
        )
    )).scalar_one_or_none()

    if sub is None:
        logger.warning("비활성화할 구독 없음: user_id=%s type=%s", user_id, sub_type)
        return

    sub.is_active = False
    sub.is_auto_renew = False
    if sub_type == SubscriptionType.MCP:
        sub.token = None

    session.add(sub)
    logger.info("구독 즉시 비활성화: user_id=%s type=%s", user_id, sub_type)
