"""문항 API 엔드포인트"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from src.common.responses import RESPONSES_CREATE_WITH_AUTH, RESPONSES_CRUD_WITH_AUTH
from src.questions import service
from src.questions.schemas import (
    BulkQuestionCreate,
    QuestionCreate,
    QuestionListItem,
    QuestionRead,
    QuestionUpdate,
)
from src.users.dependencies import ActiveUser, SessionDep

router = APIRouter()


@router.post(
    "/",
    response_model=QuestionListItem,
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES_CREATE_WITH_AUTH,
    summary="문항 생성",
)
async def create_question(
    project_id: UUID,
    question_in: QuestionCreate,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    새로운 문항을 생성합니다.

    - **project_id**: 문항이 속할 프로젝트의 UUID
    - **question_in**: 문항 내용
    """
    return await service.create_question(
        session=session,
        question_create=question_in,
        project_id=project_id,
        user_id=current_user.id,
    )


@router.post(
    "/bulk",
    response_model=list[QuestionListItem],
    status_code=status.HTTP_201_CREATED,
    responses=RESPONSES_CREATE_WITH_AUTH,
    summary="문항 다건 생성",
)
async def create_questions_bulk(
    project_id: UUID,
    bulk_in: BulkQuestionCreate,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    여러 문항을 한번에 생성합니다.

    - **project_id**: 문항이 속할 프로젝트의 UUID
    - **questions**: 문항 목록
    """
    return await service.create_questions_bulk(
        session=session,
        bulk_create=bulk_in,
        project_id=project_id,
        user_id=current_user.id,
    )


@router.get(
    "/",
    response_model=list[QuestionListItem],
    responses=RESPONSES_CRUD_WITH_AUTH,
    summary="문항 목록 조회",
)
async def read_questions(
    project_id: UUID,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    프로젝트의 문항 목록을 조회합니다.

    - **project_id**: 문항을 조회할 프로젝트의 UUID
    """
    return await service.get_questions(
        session=session, project_id=project_id, user_id=current_user.id
    )


@router.get(
    "/{question_id}",
    response_model=QuestionRead,
    responses=RESPONSES_CRUD_WITH_AUTH,
    summary="문항 상세 조회",
)
async def read_question(
    project_id: UUID,
    question_id: UUID,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    특정 문항의 상세 정보를 조회합니다.

    - **project_id**: 프로젝트의 UUID
    - **question_id**: 조회할 문항의 UUID
    """
    question = await service.get_question(
        session=session,
        question_id=question_id,
        project_id=project_id,
        user_id=current_user.id,
    )
    if not question:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found.",
        )
    return question


@router.patch(
    "/{question_id}",
    response_model=QuestionRead,
    responses=RESPONSES_CRUD_WITH_AUTH,
    summary="문항 수정",
)
async def update_question(
    project_id: UUID,
    question_id: UUID,
    question_in: QuestionUpdate,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    기존 문항의 내용을 수정합니다.

    - **project_id**: 프로젝트의 UUID
    - **question_id**: 수정할 문항의 UUID
    - **question_in**: 수정할 필드 (부분 업데이트 지원)
    """
    question = await service.get_question(
        session=session,
        question_id=question_id,
        project_id=project_id,
        user_id=current_user.id,
    )
    if not question:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found.",
        )
    return await service.update_question(
        session=session, db_question=question, question_update=question_in
    )


@router.patch(
    "/{question_id}/complete",
    response_model=QuestionRead,
    responses=RESPONSES_CRUD_WITH_AUTH,
    summary="문항 작성완료 토글 (레거시, 하위 호환용 — PATCH /{question_id}에 is_completed 지정 권장)",
)
async def toggle_question_complete(
    project_id: UUID,
    question_id: UUID,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    문항의 작성완료 상태를 토글합니다 (레거시 경로, 하위 호환용).

    - **project_id**: 프로젝트의 UUID
    - **question_id**: 토글할 문항의 UUID
    - `is_completed`가 `False`이면 `True`로, `True`이면 `False`로 변경
    - 토글이라 멱등하지 않음(PATCH 원칙과 안 맞음) — 신규 클라이언트는
      `PATCH /{question_id}`에 `{"is_completed": true/false}`를 명시적으로
      보내는 방식을 사용할 것.
    """
    question = await service.get_question(
        session=session,
        question_id=question_id,
        project_id=project_id,
        user_id=current_user.id,
    )
    if not question:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found.",
        )
    return await service.toggle_question_complete(
        session=session, db_question=question
    )


@router.delete(
    "/{question_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=RESPONSES_CRUD_WITH_AUTH,
    summary="문항 삭제",
)
async def delete_question(
    project_id: UUID,
    question_id: UUID,
    session: SessionDep,
    current_user: ActiveUser,
):
    """
    문항을 삭제합니다.

    - **project_id**: 프로젝트의 UUID
    - **question_id**: 삭제할 문항의 UUID
    - soft delete 방식으로 처리됩니다.
    """
    question = await service.get_question(
        session=session,
        question_id=question_id,
        project_id=project_id,
        user_id=current_user.id,
    )
    if not question:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Question not found.",
        )
    await service.delete_question(session=session, db_question=question)
    return None
