from sqlmodel import Field, SQLModel, Relationship
from sqlalchemy import Column, Enum, String
from datetime import date, datetime
from app.core.config import cambodia_now
from .tobacco_purchase_detail import TobaccoPurchaseDetail
from ..constants import ClosingStatus
from app.domains.farmers.models.member_farmer import MemberFarmer

class TobaccoPurchase(SQLModel, table=True):
    __tablename__ = "tobacco_purchase" # type: ignore[assignment]

    tp_id: int | None = Field(default=None, primary_key=True)
    invoice_num: str = Field(max_length=255, index=True)
    buyer: int = Field(default=0)
    vendor_id: str | None = Field(default=None, sa_column=Column("vendor", String(255)))
    v_addr: str = Field(default="", max_length=255)
    region: int = Field(default=0)
    tp_date: date = Field(default_factory=lambda: cambodia_now().date())
    tp_note: str = Field(default="", max_length=255)
    user: str = Field(default="", max_length=255)
    closing: ClosingStatus = Field(default=ClosingStatus.NO, sa_type=Enum(ClosingStatus, native_enum=False, length=3))  # type: ignore[call-overload]
    oven: int = Field(default=0)

    rate: int = Field() # Required input
    do_date: datetime = Field(default_factory=cambodia_now)
    ip_address: str = Field(default="")
    edit_user: str = Field(default="", max_length=50)
    edit_do_date: datetime = Field(default_factory=cambodia_now)
    edit_ip_address: str = Field(default="")
    total_net_weight: float = Field(default=0.0, index=True)
    grand_total: float = Field(default=0.0, index=True)

    # Relationships
    # lazy="noload" prevents automatic selectin queries on every fetch.
    # Use explicit selectinload() in get_purchase() where details are needed.
    details: list["TobaccoPurchaseDetail"] = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "TobaccoPurchase.tp_id == foreign(TobaccoPurchaseDetail.m_id)",
            "cascade": "all, delete-orphan",
            "lazy": "noload",
        }
    )
    vendor: MemberFarmer | None = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "func.dl_text_to_int(foreign(TobaccoPurchase.vendor_id)) == remote(MemberFarmer.mf_id)",
            "viewonly": True,
            "lazy": "noload"
        }
    )

    def __str__(self):
        return self.invoice_num

