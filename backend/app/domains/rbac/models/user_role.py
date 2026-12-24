from typing import Optional
from sqlmodel import Field, SQLModel

class UserRoleLink(SQLModel, table=True):
    __tablename__ = "dl_user_role" # type: ignore[assignment]
    # Loose reference to the legacy `user` table; there is no FK constraint.
    user_id: Optional[int] = Field(default=None, primary_key=True)
    role_id: Optional[int] = Field(default=None, foreign_key="dl_role.id", primary_key=True)
