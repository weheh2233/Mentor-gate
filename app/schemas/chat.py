from pydantic import BaseModel, field_validator

from app.config import settings


class ChatRequest(BaseModel):
    message: str
    images: list[str] = []  # base64 data URLs
    thread_id: str
    persona_id: int | None = None
    turn_id: str | None = None
    regenerate: bool = False

    @field_validator("images")
    @classmethod
    def validate_images(cls, v):
        if len(v) > settings.max_images_per_request:
            raise ValueError(f"最多上传 {settings.max_images_per_request} 张图片")
        for img in v:
            if not img.startswith("data:image/"):
                raise ValueError("图片格式错误，需要 data URL")
        return v


class ResumeRequest(BaseModel):
    thread_id: str
    decisions: list[dict]