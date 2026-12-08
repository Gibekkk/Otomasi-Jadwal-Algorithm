"""
Test aturan hari Rabu (scheduling_common.allowed_days):

- Rabu hanya untuk course kategori Umum & Entrepreneurship.
- Course kategori lain tidak pernah dijadwalkan Rabu, walau Rabu satu-satunya
  hari yang kosong (lebih baik tidak terjadwal).
- Course Umum / Entrepreneurship mencoba Rabu lebih dulu.

    python test_wednesday_rule.py
"""

import os
import uuid
from datetime import time
from types import SimpleNamespace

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
from algorithm.scheduling_common import allowed_days, is_wednesday_course  # noqa: E402

TIMELINE_ID = "tg-wed"
SLOTS = [("p1", 7, 30), ("p2", 8, 20), ("p3", 9, 10), ("p4", 10, 0)]


def nid():
    return str(uuid.uuid4())


def check(label, cond):
    print(f"{'OK  ' if cond else 'FAIL'}: {label}")
    if not cond:
        raise AssertionError(label)


def course_in(category_name):
    return SimpleNamespace(category=SimpleNamespace(name=category_name))


def unit_tests():
    check("Umum boleh Rabu", is_wednesday_course(course_in("Umum")))
    check("Entrepreneurship boleh Rabu (huruf & spasi bebas)", is_wednesday_course(course_in("  entrepreneurship ")))
    check("Informatics tidak boleh Rabu", not is_wednesday_course(course_in("Informatics")))
    check("tanpa kategori tidak boleh Rabu", not is_wednesday_course(SimpleNamespace(category=None)))
    check("kategori lain: semua hari kecuali Rabu",
          allowed_days(course_in("Informatics")) == ["MONDAY", "TUESDAY", "THURSDAY", "FRIDAY"])
    check("Umum: Rabu dulu, lalu hari lain",
          allowed_days(course_in("Umum")) == ["WEDNESDAY", "MONDAY", "TUESDAY", "THURSDAY", "FRIDAY"])
    check("urutan hari dosen dipertahankan (selain Rabu di depan)",
          allowed_days(course_in("Umum"), ["FRIDAY", "WEDNESDAY", "MONDAY"]) == ["WEDNESDAY", "FRIDAY", "MONDAY"])
    check("hari dosen tanpa Rabu tetap tanpa Rabu",
          allowed_days(course_in("Umum"), ["FRIDAY"]) == ["FRIDAY"])


def add_course(db, cid, name, category_id):
    db.add(Course(id=cid, name=name, capacity=30, lecturerCount=1, semester=3,
                  sksCount=2, isActive=True, isInterdiscipline=False, isLab=False, isOdd=True,
                  deletedAt=None, categoryId=category_id, submajorId=None))
    db.add(CourseSpecialization(id=nid(), courseId=cid, specializationId="spec"))


def seed(block_all_but_wednesday):
    Base.metadata.drop_all(test_engine)
    Base.metadata.create_all(test_engine)
    db = database.SessionLocal()
    db.add(TimelineGeneration(id=TIMELINE_ID, academicYear=2026, isOdd=True, generatedBy="u1"))
    db.add(Category(id="cat-if", name="Informatics", isProdi=True, deletedAt=None))
    db.add(Category(id="cat-umum", name="Umum", isProdi=False, deletedAt=None))
    db.add(Category(id="cat-ent", name="Entrepreneurship", isProdi=False, deletedAt=None))
    db.add(Specialization(id="spec", name="General", deletedAt=None))
    for sid, h, m in SLOTS:
        end_h, end_m = (h, m + 50) if m + 50 < 60 else (h + 1, m + 50 - 60)
        db.add(Schedule(id=sid, timeStart=time(h, m), timeEnd=time(end_h, end_m)))
    db.add(Room(id="r1", name="R101", capacity=40, deletedAt=None, labGroupId=None))
    for i, category in enumerate(["cat-if", "cat-umum", "cat-ent"]):
        lid = f"L{i}"
        db.add(Lecturer(id=lid, name=f"Dosen {i}", religion="ISLAM", isActive=True,
                        isInterdiscipline=False, isMale=True, deletedAt=None, categoryId=category))
        db.add(LecturerSpecialization(id=nid(), lecturerId=lid, specializationId="spec"))
    add_course(db, "c-if", "Algoritma", "cat-if")
    add_course(db, "c-umum", "Pancasila", "cat-umum")
    add_course(db, "c-ent", "Kewirausahaan", "cat-ent")
    if block_all_but_wednesday:
        db.add(BlockedTime(id="b1", name="Tutup", startScheduleId="p1", endScheduleId="p4", deletedAt=None))
        for day in ["MONDAY", "TUESDAY", "THURSDAY", "FRIDAY"]:
            db.add(BlockedTimeDay(blockedTimeId="b1", day=day))
    db.commit()
    db.close()


def scheduled_days():
    db = database.SessionLocal()
    rows = db.query(CourseSchedule).all()
    db.close()
    for r in rows:
        print(f"  {r.name:16} day={r.day:9} start={r.scheduleId}")
    return {r.name.split(" ")[0]: r.day for r in rows}


def run():
    unit_tests()

    print("\n-- tanpa jam blokir")
    seed(block_all_but_wednesday=False)
    algo_main.generate_timeline(TIMELINE_ID, True)
    days = scheduled_days()
    check("Pancasila (Umum) di hari Rabu", days.get("Pancasila") == "WEDNESDAY")
    check("Kewirausahaan (Entrepreneurship) di hari Rabu", days.get("Kewirausahaan") == "WEDNESDAY")
    check("Algoritma (Informatics) terjadwal, bukan Rabu",
          days.get("Algoritma") not in (None, "WEDNESDAY"))

    print("\n-- semua hari selain Rabu diblokir")
    seed(block_all_but_wednesday=True)
    result = algo_main.generate_timeline(TIMELINE_ID, True)
    days = scheduled_days()
    check("Algoritma tidak dijadwalkan sama sekali (Rabu tertutup untuk Informatics)", "Algoritma" not in days)
    check("unscheduled = 1", result["unscheduled_count"] == 1)
    check("Umum & Entrepreneurship tetap dapat Rabu",
          days.get("Pancasila") == "WEDNESDAY" and days.get("Kewirausahaan") == "WEDNESDAY")

    print("\nSEMUA TEST LOLOS.")


if __name__ == "__main__":
    import logging
    logging.basicConfig(level=logging.ERROR, format="%(levelname)s [%(name)s] %(message)s")
    run()
