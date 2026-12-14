from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlmodel import Field, SQLModel


class Base(DeclarativeBase):
    pass


class AccountRow(Base):
    __tablename__ = "accounts"

    account_code: Mapped[str] = mapped_column(primary_key=True)
    display_name: Mapped[str] = mapped_column()
    tier_label: Mapped[str] = mapped_column()
    billing_region: Mapped[str] = mapped_column()

    def format_label(self) -> str:
        return f"{self.account_code}:{self.display_name}"


class SubscriptionRow(SQLModel, table=True):
    sub_code: str = Field(primary_key=True)
    plan_slug: str
    seat_limit: int
    renewal_cycle: str

    def summary_tag(self) -> str:
        return f"{self.sub_code}:{self.plan_slug}"
