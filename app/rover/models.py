"""Where a robot's SMART-MATE ESP32 can be reached on the LAN."""
from datetime import datetime, timezone

from sqlalchemy import CHAR, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.models import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RoverLink(Base):
    """One row per robot that is driven through the ESP32 HTTP API. Credentials are NOT stored here;
    the optional ESP32 login comes from ROVER_ESP32_USER / ROVER_ESP32_PASSWORD."""
    __tablename__ = "rover_links"

    robot_id: Mapped[str] = mapped_column(
        CHAR(36), ForeignKey("robots.id", ondelete="CASCADE"), primary_key=True)
    base_url: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utcnow)
