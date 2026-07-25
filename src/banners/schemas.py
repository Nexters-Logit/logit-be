"""배너 응답 스키마."""

from datetime import datetime

from pydantic import BaseModel, Field


class BannerResponse(BaseModel):
    id: int = Field(description="배너 ID")
    image_url: str = Field(description="배너 이미지 URL")
    link_url: str | None = Field(description="배너 클릭 시 이동할 URL. 없으면 클릭해도 이동하지 않음")
    is_visible: bool = Field(description="현재 노출 중인지 여부")
    display_order: int = Field(description="배너 노출 순서(오름차순)")
    created_at: datetime = Field(description="배너 생성 일시")

    @classmethod
    def from_model(cls, banner: object) -> "BannerResponse":
        return cls(
            id=banner.id,
            image_url=banner.image_url,
            link_url=banner.link_url,
            is_visible=banner.is_visible,
            display_order=banner.display_order,
            created_at=banner.created_at,
        )
