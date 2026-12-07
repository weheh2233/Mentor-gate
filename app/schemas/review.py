from pydantic import BaseModel


class ReviewStreamRequest(BaseModel):
    repo: str | None = None
    base: str
    head: str
    client_request_id: str | None = None