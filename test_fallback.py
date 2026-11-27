"""
Test fallback bentrok ruangan (module 7), aturan dosen pendamping, dan
panjang blok lab (1 + LAB_EXTRA_PERIODS) -- SQLite in-memory.

    python test_fallback.py
"""

import os
import uuid
from datetime import time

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
from algorithm.models.category import Category  # noqa: E402
from algorithm.models.course import Course, CourseSpecialization  # noqa: E402
from algorithm.models.lecturer import (  # noqa: E402
    Lecturer, LecturerSchedule, LecturerScheduleTime, LecturerSpecialization,
)
from algorithm.models.room import LabGroup, LabSpecialization, Room  # noqa: E402
from algorithm.models.schedule import Schedule  # noqa: E402
from algorithm.models.specialization import Specialization  # noqa: E402
from algorithm.models.timeline import (  # noqa: E402
    CourseSchedule, Lecture, LectureLecturer, TimelineGeneration,
)
from algorithm import main as algo_main  # noqa: E402
from algorithm import room_fallback  # noqa: E402
from algorithm.scheduling_common import LAB_EXTRA_PERIODS  # noqa: E402

TG = "tg-fb"


def check(label, cond):
    print(f"{'OK  ' if cond else 'FAIL'}: {label}")
    if not cond:
        raise AssertionError(label)


def nid():
    return str(uuid.uuid4())


def reset(period_count, specs):
    Base.metadata.drop_all(test_engine)
    Base.metadata.create_all(test_engine)
    db = database.SessionLocal()
    db.add(TimelineGeneration(id=TG, academicYear=2026, isOdd=True, generatedBy="u"))
    db.add(Category(id="cat", name="IF", isProdi=True, deletedAt=None))
    for s in specs:
        db.add(Specialization(id=s, name=s, deletedAt=None))
    for i in range(period_count):
        db.add(Schedule(id=f"p{i + 1}", timeStart=time(7 + i, 0), timeEnd=time(7 + i, 50)))
    return db


def add_lecturer(db, lid, specs, monday_slots=None):
    db.add(Lecturer(id=lid, name=lid, religion="ISLAM", isActive=True, isInterdiscipline=False,
                    isMale=True, deletedAt=None, categoryId="cat"))
    for s in specs:
        db.add(LecturerSpecialization(id=nid(), lecturerId=lid, specializationId=s))
    if monday_slots:
        ls_id = nid()
        db.add(LecturerSchedule(id=ls_id, day="MONDAY", lecturerId=lid))
        for sid in monday_slots:
            db.add(LecturerScheduleTime(id=nid(), lecturerScheduleId=ls_id, scheduleId=sid))


def add_course(db, cid, specs, sks=2, is_lab=False, lecturer_count=1):
    db.add(Course(id=cid, name=cid, capacity=20, lecturerCount=lecturer_count, semester=1, sksCount=sks,
                  isActive=True, isInterdiscipline=False, isLab=is_lab, isOdd=True, deletedAt=None,
                  categoryId="cat", submajorId=None))
    for s in specs:
        db.add(CourseSpecialization(id=nid(), courseId=cid, specializationId=s))


def load_sessions():
    db = database.SessionLocal()
    rows = []
    for cs, lec in (
        db.query(CourseSchedule, Lecture)
        .join(Lecture, Lecture.courseScheduleId == CourseSchedule.id)
        .filter(Lecture.timelineGenerationId == TG)
    ):
        lls = db.query(LectureLecturer).filter(LectureLecturer.lectureId == lec.id).all()
        rows.append({
            "course": cs.courseId, "day": cs.day, "start": cs.scheduleId, "room": cs.roomId,
            "sks": cs.sksCount, "isLab": cs.isLab, "reason": lec.fallbackReason,
            "main": next((x.lecturerId for x in lls if x.isMainLecturer), None),
            "co": sorted(x.lecturerId for x in lls if not x.isMainLecturer),
        })
    db.close()
    return rows


def periods(row):
    start = int(row["start"][1:])
    n = row["sks"] + (LAB_EXTRA_PERIODS if row["isLab"] else 0)
    return {(row["day"], f"p{start + k}") for k in range(n)}


def no_main_lecturer_overlap(rows):
    seen = set()
    for r in rows:
        for slot in periods(r):
            key = (r["main"], slot)
            if key in seen:
                return False
            seen.add(key)
    return True


# ---------------------------------------------------------------------------

def seed_room_scarcity():
    """Semua dosen part-time hanya Senin p1-p2, hanya 2 ruangan -> slot
    Senin p1-p2 cuma muat 2 sesi; sisanya harus lewat fallback."""
    db = reset(2, ["s1", "s2", "s3", "s5"])
    db.add(Room(id="r1", name="R1", capacity=40, deletedAt=None, labGroupId=None))
    db.add(Room(id="r2", name="R2", capacity=40, deletedAt=None, labGroupId=None))
    for i in (1, 2, 3, 5):
        add_lecturer(db, f"L{i}", [f"s{i}"], monday_slots=["p1", "p2"])
        add_course(db, f"C{i}", [f"s{i}"])
    # C4 hanya bisa diajar L1, yang sudah penuh mengajar C1 -> bukan masalah
    # ruangan, jadi TIDAK boleh lewat fallback.
    add_course(db, "C4", ["s1"])
    db.commit()
    db.close()


def test_room_overlap_fallback():
    print("-- fallback bentrok ruangan --")

    room_fallback.ALLOW_ROOM_OVERLAP_FALLBACK = False
    try:
        seed_room_scarcity()
        off_result = algo_main.generate_timeline(TG, True)
        off_rows = {r["course"]: r for r in load_sessions()}
    finally:
        room_fallback.ALLOW_ROOM_OVERLAP_FALLBACK = True

    seed_room_scarcity()
    result = algo_main.generate_timeline(TG, True)
    rows = load_sessions()
    by_course = {r["course"]: r for r in rows}
    fallback_rows = [r for r in rows if r["reason"]]
    normal_rows = [r for r in rows if not r["reason"]]
    print("  ", result)
    for r in sorted(rows, key=lambda x: x["course"]):
        print(f"   {r['course']} {r['day']} {r['start']} {r['room']} main={r['main']} "
              f"fallback={'ya' if r['reason'] else '-'}")

    check(f"tanpa fallback: 2 terjadwal, 3 gagal (dapat {off_result['scheduled']}/{off_result['unscheduled_count']})",
          off_result["scheduled"] == 2 and off_result["unscheduled_count"] == 3)
    check("dengan fallback: 4 terjadwal, 2 lewat fallback, 1 tetap gagal",
          result["scheduled"] == 4 and result["room_overlap_fallback_count"] == 2
          and result["unscheduled_count"] == 1)
    check("C4 (dosennya penuh, bukan masalah ruangan) tetap TIDAK dijadwalkan", "C4" not in by_course)
    check("sesi normal tidak berubah dibanding tanpa fallback",
          {c: (r["day"], r["start"], r["room"], r["main"]) for c, r in by_course.items() if not r["reason"]}
          == {c: (r["day"], r["start"], r["room"], r["main"]) for c, r in off_rows.items()})
    check("sesi normal tanpa fallback_reason", all(r["reason"] is None for r in normal_rows))
    check("sesi fallback punya fallback_reason yang menjelaskan bentroknya",
          all("Fallback bentrok ruangan" in r["reason"] and r["room"].upper() in r["reason"]
              for r in fallback_rows))
    check("dua sesi fallback disebar ke ruangan berbeda (bukan menumpuk di satu ruangan)",
          len({r["room"] for r in fallback_rows}) == 2)
    check("dosen utama tetap tidak pernah bentrok", no_main_lecturer_overlap(rows))
    check("dosen utama fallback tetap di jam ketersediaannya (Senin p1-p2)",
          all(periods(r) <= {("MONDAY", "p1"), ("MONDAY", "p2")} for r in fallback_rows))


def test_co_lecturer_overlap_allowed():
    print("\n-- dosen pendamping boleh bentrok --")
    db = reset(2, ["a", "b", "c"])
    db.add(Room(id="r1", name="R1", capacity=40, deletedAt=None, labGroupId=None))
    db.add(Room(id="r2", name="R2", capacity=40, deletedAt=None, labGroupId=None))
    add_lecturer(db, "LA", ["a", "c"], monday_slots=["p1", "p2"])
    add_lecturer(db, "LB", ["a", "b"], monday_slots=["p1", "p2"])
    add_course(db, "X", ["a", "c"], lecturer_count=2)   # utama LA (paling cocok), butuh 1 pendamping
    add_course(db, "Y", ["b"])                           # hanya LB yang bisa
    db.commit()
    db.close()

    algo_main.generate_timeline(TG, True)
    by_course = {r["course"]: r for r in load_sessions()}
    for c, r in sorted(by_course.items()):
        print(f"   {c} {r['day']} {r['start']} main={r['main']} co={r['co']}")
    x, y = by_course.get("X"), by_course.get("Y")
    check("X dan Y sama-sama terjadwal", x is not None and y is not None)
    check("X dan Y beririsan waktunya", bool(periods(x) & periods(y)))
    check("utama X = LA, utama Y = LB", x["main"] == "LA" and y["main"] == "LB")
    check("LB tetap dipilih jadi pendamping X walau sedang jadi utama Y di jam yang sama",
          x["co"] == ["LB"])
    check("tidak ada dosen yang jadi UTAMA di dua sesi beririsan", no_main_lecturer_overlap(list(by_course.values())))


def test_lab_block_length():
    print("\n-- panjang blok lab --")
    db = reset(4, ["net"])
    db.add(LabGroup(id="lg", name="Lab", deletedAt=None))
    db.add(LabSpecialization(id=nid(), labGroupId="lg", specializationId="net"))
    db.add(Room(id="lab1", name="LAB1", capacity=40, deletedAt=None, labGroupId="lg"))
    db.add(Room(id="r1", name="R1", capacity=40, deletedAt=None, labGroupId=None))
    add_lecturer(db, "N1", ["net"])
    add_lecturer(db, "N2", ["net"])
    add_course(db, "LAB-A", ["net"], sks=1, is_lab=True)
    add_course(db, "LAB-B", ["net"], sks=1, is_lab=True)
    db.commit()
    db.close()

    algo_main.generate_timeline(TG, True)
    rows = load_sessions()
    for r in rows:
        print(f"   {r['course']} {r['day']} {r['start']} {r['room']} sks={r['sks']} main={r['main']}")
    check("sesi lab tetap disimpan sks_count = 1", all(r["sks"] == 1 for r in rows))
    check(f"blok lab ({1 + LAB_EXTRA_PERIODS} periode menurut backend) tidak melewati slot terakhir",
          all(int(r["start"][1:]) + LAB_EXTRA_PERIODS <= 4 for r in rows))
    lab_periods = [periods(r) for r in rows if r["room"] == "lab1"]
    check("dua sesi di lab yang sama tidak beririsan di seluruh 3 periodenya",
          len(lab_periods) == 2 and not (lab_periods[0] & lab_periods[1]))
    check("tidak ada fallback yang dibutuhkan", all(r["reason"] is None for r in rows))


if __name__ == "__main__":
    test_room_overlap_fallback()
    test_co_lecturer_overlap_allowed()
    test_lab_block_length()
    print("\nSEMUA TEST LOLOS.")
