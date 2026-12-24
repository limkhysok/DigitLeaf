from sqlmodel import Field, SQLModel
from datetime import datetime
from app.core.config import cambodia_now


class SackRegistration(SQLModel, table=True):
    # Table 'dl_sack_registration'
    __tablename__ = "dl_sack_registration"  # type: ignore[assignment]
    
    id: int | None = Field(default=None, primary_key=True)
    sack_in_kg: float | None = Field(default=None)
    notes: str | None = Field(default=None, max_length=500)
    action_by: str = Field(max_length=255)
    represent_id: int = Field(index=True)
    farmer_id: int = Field(index=True)
    action_by_id: int = Field(index=True)
    created_at: datetime = Field(default_factory=lambda: cambodia_now(), index=True)
    updated_at: datetime = Field(default_factory=cambodia_now)

    def __str__(self):
        return str(self.id)
