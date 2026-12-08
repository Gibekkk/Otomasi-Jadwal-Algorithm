"""
models/blocked_time.py

Jam blokir yang dikelola admin di backend (tabel blocked_times +
blocked_time_days, dibuat Hibernate). Pada setiap hari di blocked_time_days,
slot dari start_schedule_id sampai end_schedule_id (inklusif, urut jam) tidak
boleh dipakai sesi kuliah apa pun -- berlaku untuk semua ruangan & dosen.
Generator hanya MEMBACA tabel ini.
"""

from sqlalchemy import Column, DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import relationship

from ..database import Base

BLOCKED_DAY_ENUM = Enum(
    "FRIDAY", "MONDAY", "THURSDAY", "TUESDAY", "WEDNESDAY", name="blocked_day_enum"
)


class BlockedTime(Base):
    __tablename__ = "blocked_times"

    id = Column("id", String(255), primary_key=True)
    name = Column("name", String(50), nullable=False)
    startScheduleId = Column("start_schedule_id", String(255), ForeignKey("schedules.id"), nullable=False)
    endScheduleId = Column("end_schedule_id", String(255), ForeignKey("schedules.id"), nullable=False)
    deletedAt = Column("deleted_at", DateTime, nullable=True)

    days = relationship("BlockedTimeDay", lazy="selectin")


class BlockedTimeDay(Base):
    __tablename__ = "blocked_time_days"

    blockedTimeId = Column("blocked_time_id", String(255), ForeignKey("blocked_times.id"), primary_key=True)
    day = Column("day", BLOCKED_DAY_ENUM, primary_key=True)
