"""
Test jam blokir (tabel blocked_times + blocked_time_days dari backend):

1. Generator tidak menjadwalkan sesi di slot yang diblokir: satu-satunya
   celah yang tersisa adalah Kamis p4-p6, jadi course 3 SKS harus jatuh di sana.
2. Jam blokir yang sudah dihapus (deleted_at terisi) diabaikan.
3. Lab ikut dicek sampai 2 periode sesudah bloknya (rentang yang tampil di
   backend), lewat SchedulingState.is_blocked.
4. Tabel belum ada (backend lama) -> dianggap tidak ada jam blokir.

    python test_blocked_times.py
"""

import os
import uuid
from datetime import datetime, time

os.environ.setdefault("DB_USER", "x")
os.environ.setdefault("DB_PASS", "x")
os.environ.setdefault("DB_HOST", "x")
os.environ.setdefault("DB_PORT", "3306")
os.environ.setdefault("DB_NAME", "x")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import algorithm.database as database

test_engine = create_engine("sqlite://")
database.engine = test_engine
database.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

from algorithm.database import Base  # noqa: E402
from algorithm.models.blocked_time import BlockedTime, BlockedTimeDay  # noqa: E402
from algorithm.models.category import Category  # noqa: E402
from algorithm.models.course import Course, CourseSpecialization  # noqa: E402
from algorithm.models.lecturer import Lecturer, LecturerSpecialization  # noqa: E402
from algorithm.models.room import Room  # noqa: E402
from algorithm.models.schedule import Schedule  # noqa: E402
from algorithm.models.specialization import Specialization  # noqa: E402
from algorithm.models.timeline import CourseSchedule, TimelineGeneration  # noqa: E402
from algorithm import main as algo_main  # noqa: E402
from algorithm.filter import get_blocked_slots  # noqa: E402
from algorithm.scheduling_common import SchedulingState  # noqa: E402

TIMELINE_ID = "tg-block"
SLOTS = [("p1", 7, 30), ("p2", 8, 20), ("p3", 9, 10),
         ("p4", 10, 0), ("p5", 10, 50), ("p6", 11, 40)]


def nid():
    return str(uuid.uuid4())


def check(label, cond):
    print(f"{'OK  ' if cond else 'FAIL'}: {label}")
    if not cond:
        raise AssertionError(label)


def add_blocked(db, name, days, start, end, deleted=False):
    blocked_id = nid()
    db.add(BlockedTime(id=blocked_id, name=name, startScheduleId=start, endScheduleId=end,
                       deletedAt=datetime(2026, 1, 1) if deleted else None))
    for day in days:
        db.add(BlockedTimeDay(blockedTimeId=blocked_id, day=day))


def seed():
    Base.metadata.create_all(test_engine)
    db = database.SessionLocal()
    db.add(TimelineGeneration(id=TIMELINE_ID, academicYear=2026, isOdd=True, generatedBy="u1"))
    db.add(Category(id="cat-if", name="Informatika", isProdi=True, deletedAt=None))
    db.add(Specialization(id="spec-be", name="Backend", deletedAt=None))
    for sid, h, m in SLOTS:
        end_h, end_m = (h, m + 50) if m + 50 < 60 else (h + 1, m + 50 - 60)
        db.add(Schedule(id=sid, timeStart=time(h, m), timeEnd=time(end_h, end_m)))
    db.add(Room(id="r1", name="R101", capacity=40, deletedAt=None, labGroupId=None))

    # Dosen full-time: tanpa jam blokir, course bisa jatuh di Senin p1.
    db.add(Lecturer(id="L-ft", name="Ani", religion="ISLAM", isActive=True,
                    isInterdiscipline=False, isMale=False, deletedAt=None, categoryId="cat-if"))
    db.add(LecturerSpecialization(id=nid(), lecturerId="L-ft", specializationId="spec-be"))
    db.add(Course(id="c-3sks", name="Tiga SKS", capacity=30, lecturerCount=1, semester=3,
                  sksCount=3, isActive=True, isInterdiscipline=False, isLab=False, isOdd=True,
                  deletedAt=None, categoryId="cat-if", submajorId=None))
    db.add(CourseSpecialization(id=nid(), courseId="c-3sks", specializationId="spec-be"))

    # Blokir semua hari kecuali Kamis, ditambah Kamis p1-p3 (rentang dibuka p1..p3).
    # (Rabu memang tertutup untuk kategori Informatika -- aturan hari Rabu.)
    add_blocked(db, "Libur", ["MONDAY", "TUESDAY", "WEDNESDAY", "FRIDAY"], "p1", "p6")
    add_blocked(db, "Rapat Pagi", ["THURSDAY"], "p1", "p3")
    # Sudah dihapus: kalau tidak diabaikan, Kamis p4-p6 ikut tertutup.
    add_blocked(db, "Lama", ["THURSDAY"], "p4", "p6", deleted=True)
    db.commit()
    db.close()


def run():
    seed()

    db = database.SessionLocal()
    schedules = db.query(Schedule).all()
    blocked = get_blocked_slots(db, schedules)
    db.close()
    check("rentang dibuka per slot: 4 hari x 6 + Kamis x 3 = 27 slot", len(blocked) == 27)
    check("jam blokir yang dihapus diabaikan", ("THURSDAY", "p4") not in blocked)

    result = algo_main.generate_timeline(TIMELINE_ID, True)
    print("\nsummary:", result, "\n")
    db = database.SessionLocal()
    rows = db.query(CourseSchedule).all()
    db.close()
    for r in rows:
        print(f"  {r.name:10} day={r.day:9} start={r.scheduleId} sks={r.sksCount}")
    check("course tetap terjadwal", len(rows) == 1)
    check("hanya di celah yang tidak diblokir: Kamis mulai p4", rows[0].day == "THURSDAY" and rows[0].scheduleId == "p4")

    # Lab: blok 1 periode di p2 tampil p2..p4 di backend -> kena blokir di p4.
    ordered = sorted(schedules, key=lambda s: s.timeStart)
    by_id = {s.id: s for s in ordered}
    state = SchedulingState({("MONDAY", "p4")}, schedules)
    check("lab di p2 kena blokir p4 (2 periode tambahan)", state.is_blocked("MONDAY", (by_id["p2"],), isLab=True))
    check("non-lab di p2 tidak kena blokir p4", not state.is_blocked("MONDAY", (by_id["p2"],), isLab=False))
    check("lab di p1 (tampil p1..p3) tidak kena", not state.is_blocked("MONDAY", (by_id["p1"],), isLab=True))
    check("hari lain tidak kena", not state.is_blocked("TUESDAY", (by_id["p4"],), isLab=False))
    check("tanpa jam blokir tidak ada yang kena", not SchedulingState().is_blocked("MONDAY", (by_id["p4"],)))

    # Backend lama: tabel belum ada.
    BlockedTimeDay.__table__.drop(test_engine)
    BlockedTime.__table__.drop(test_engine)
    db = database.SessionLocal()
    check("tabel belum ada -> tidak ada jam blokir", get_blocked_slots(db, schedules) == set())
    db.close()

    print("\nSEMUA TEST LOLOS.")


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s [%(name)s] %(message)s")
    run()
