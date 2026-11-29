from pydantic import BaseModel, ConfigDict, Field


class PersonaCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    role_definition: str = Field(min_length=1, max_length=4000)
    tone: str = Field(min_length=1, max_length=4000)
    style_rules: str = Field(default="", max_length=4000)
    constraints: str = Field(default="", max_length=4000)


class PersonaUpdate(PersonaCreate):
    pass


class PersonaOut(PersonaCreate):
    id: int | None
    owner_id: int | None
    version: int
    is_system: bool

    model_config = ConfigDict(from_attributes=True)


class DefaultPersonaUpdate(BaseModel):
    persona_id: int | None = None


class ConversationPersonaUpdate(BaseModel):
    persona_id: int