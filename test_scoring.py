"""
Test skor grouping (bounded) + prioritas riwayat mengajar.

Bagian 1: unit test fungsi skor di algorithm/grouping.py pakai objek stub.
Bagian 2: SQLite in-memory -- query riwayat (filter.get_lecturer_course_history)
          dan efeknya di pipeline penuh (dosen mana yang jadi dosen utama).

Dijalankan tanpa MariaDB:
    python test_scoring.py
"""

import os
import random
import uuid
from datetime import time
from types import SimpleNamespace as NS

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

from algorithm import grouping as g  # noqa: E402
from algorithm.database import Base  # noqa: E402
from algorithm.filter import get_lecturer_course_history  # noqa: E402
from algorithm.models.category import Category  # noqa: E402
from algorithm.models.course import Course, CourseSpecialization  # noqa: E402
from algorithm.models.lecturer import (  # noqa: E402
    Lecturer, LecturerSchedule, LecturerScheduleTime, LecturerSpecialization,
)
from algorithm.models.room import Room  # noqa: E402
from algorithm.models.schedule import Schedule  # noqa: E402
from algorithm.models.specialization import Specialization  # noqa: E402
from algorithm.models.timeline import (  # noqa: E402
    CourseSchedule, Lecture, LectureLecturer, TimelineGeneration,
)
from algorithm import main as algo_main  # noqa: E402
from algorithm.scheduling_common import sort_rooms_by_fit  # noqa: E402


def check(label, cond):
    print(f"{'OK  ' if cond else 'FAIL'}: {label}")
    if not cond:
        raise AssertionError(label)


def nid():
    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# Bagian 1: unit test skor
# ---------------------------------------------------------------------------

def stub_lecturer(lid, part_time_slots=None):
    """part_time_slots: None -> full-time; list of (day, [schedule_id...]) -> part-time."""
    schedules = []
    for day, slot_ids in (part_time_slots or []):
        schedules.append(NS(day=day, scheduleTimes=[NS(scheduleId=s) for s in slot_ids]))
    return NS(id=lid, lecturerSchedules=schedules)


def score(course, course_specs, lecturer, lecturer_specs, interdisc=False, history=None):
    return g.set_lecturer_priority_rates(
        course, set(course_specs), lecturer, set(lecturer_specs), interdisc, history
    )


def unit_tests():
    course = NS(id="c1", sksCount=2, isLab=False)
    specs = [f"s{i}" for i in range(12)]
    full = stub_lecturer("full")
    part = stub_lecturer("part", [("MONDAY", ["p1", "p2", "p3", "p4"])])

    # -- Batas skor --
    seen = set()
    for n_course in range(1, 13):
        for overlap in range(1, n_course + 1):
            for lecturer in (full, part):
                for interdisc in (False, True):
                    for hist in (None, {lecturer.id: {"c1"}}):
                        seen.add(score(course, specs[:n_course], lecturer, specs[:overlap], interdisc, hist))
    check(f"semua skor dosen di [-{g.MAX_LECTURER_SCORE}, {g.MAX_LECTURER_SCORE}] dan != 0 "
          f"(min={min(seen)}, max={max(seen)})",
          0 not in seen and min(seen) >= -g.MAX_LECTURER_SCORE and max(seen) <= g.MAX_LECTURER_SCORE)
    check("tidak ada irisan -> 0 (bukan kandidat)", score(course, ["a"], full, ["b"]) == 0)
    check("irisan kecil (1 dari 11) tetap >= 1 berkat ceil",
          score(course, specs[:11], full, specs[:1]) >= 1)

    # -- Urutan tier: part-time > riwayat > fit --
    hist_full = {"full": {"c1"}}
    hist_part = {"part": {"c1"}}
    pt_fit1 = score(course, specs[:10], part, specs[:1])
    ft_hist_fit10 = score(course, specs[:10], full, specs[:10], history=hist_full)
    ft_fit10 = score(course, specs[:1], full, specs[:1])
    pt_hist_fit1 = score(course, specs[:10], part, specs[:1], history=hist_part)
    pt_fit10 = score(course, specs[:1], part, specs[:1])
    check(f"part-time fit terendah ({pt_fit1}) > full-time riwayat fit tertinggi ({ft_hist_fit10})",
          pt_fit1 > ft_hist_fit10)
    check(f"full-time riwayat ({ft_hist_fit10}) > full-time tanpa riwayat ({ft_fit10})",
          ft_hist_fit10 > ft_fit10)
    check(f"part-time riwayat fit 1 ({pt_hist_fit1}) > part-time tanpa riwayat fit 10 ({pt_fit10})",
          pt_hist_fit1 > pt_fit10)

    # -- Interdisipliner: selalu di bawah, urutan internal tidak terbalik --
    inter_best = score(course, specs[:1], part, specs[:1], interdisc=True, history=hist_part)
    inter_worst = score(course, specs[:10], full, specs[:1], interdisc=True)
    normal_worst = score(course, specs[:10], full, specs[:1])
    check(f"interdisipliner terbaik ({inter_best}) < non-interdisipliner terburuk ({normal_worst})",
          inter_best < normal_worst)
    check(f"di antara interdisipliner, yang paling cocok tetap di atas ({inter_best} > {inter_worst})",
          inter_best > inter_worst)

    # -- Override riwayat --
    no_hist = {}
    check("full-time belum pernah, irisan >= 2 -> masuk tier riwayat",
          g._history_front_tier(course, full, 2, no_hist))
    check("full-time belum pernah, irisan 1 -> tidak",
          not g._history_front_tier(course, full, 1, no_hist))
    tight = stub_lecturer("tight", [("MONDAY", ["p1", "p2"])])      # 2 slot, butuh 2 -> slack 0
    loose = stub_lecturer("loose", [("MONDAY", ["p1", "p2", "p3", "p4"])])  # slack 2
    short = stub_lecturer("short", [("MONDAY", ["p1"])])            # slack -1
    open_day = stub_lecturer("open", [("MONDAY", [])])              # hari tanpa jam -> tak terbatas
    check("part-time mepet (slack 0), irisan 2 -> masuk tier riwayat",
          g._history_front_tier(course, tight, 2, no_hist))
    check("part-time longgar (slack 2), irisan 2 -> tidak",
          not g._history_front_tier(course, loose, 2, no_hist))
    check("part-time slot kurang (slack -1) -> tidak",
          not g._history_front_tier(course, short, 2, no_hist))
    check("part-time dengan hari tanpa jam spesifik dianggap tak terbatas -> masuk",
          g._history_front_tier(course, open_day, 2, no_hist))
    check("pernah mengajar -> selalu masuk, walau irisan 1",
          g._history_front_tier(course, loose, 1, {"loose": {"c1"}}))
    g.PRIORITIZE_LECTURER_HISTORY = False
    try:
        check("PRIORITIZE_LECTURER_HISTORY=False -> tidak ada tier riwayat",
              not g._history_front_tier(course, full, 5, {"full": {"c1"}}))
    finally:
        g.PRIORITIZE_LECTURER_HISTORY = True

    # -- Ruangan: skor terbatas, urutan sama dengan skor lama --
    rng = random.Random(7)
    same_order = True
    in_bounds = True
    for _ in range(300):
        c = NS(capacity=rng.randint(0, 120))
        rooms = [NS(id=f"r{i}", capacity=rng.randint(c.capacity, 400)) for i in range(rng.randint(1, 15))]
        new_entries = [(r, g.set_room_priority_rates(c, r)) for r in rooms]
        in_bounds &= all(1 <= s <= g.MAX_ROOM_SCORE for _, s in new_entries)
        old = [r.id for r in sorted(rooms, key=lambda r: c.capacity - r.capacity, reverse=True)]
        new = [r.id for r, _ in sort_rooms_by_fit(new_entries, isLab=False)]
        old_caps = [next(r.capacity for r in rooms if r.id == x) for x in old]
        new_caps = [next(r.capacity for r in rooms if r.id == x) for x in new]
        same_order &= old_caps == new_caps
    check(f"skor ruangan di [1, {g.MAX_ROOM_SCORE}]", in_bounds)
    check("urutan ruangan identik dengan skor lama (course.capacity - room.capacity)", same_order)

    # -- Lab: skor terbatas, urutan sama selama extra < SCORE_LEVELS - 1 --
    course_specs = {"a", "b"}
    labs = {f"lab{extra}": {"a"} | {f"x{i}" for i in range(extra)} for extra in range(g.SCORE_LEVELS - 1)}
    lab_scores = {lid: g.set_lab_priority_rates(course_specs, s) for lid, s in labs.items()}
    old_scores = {lid: 50 + len(course_specs & s) - len(s) for lid, s in labs.items()}
    check(f"skor lab di [1, {g.MAX_LAB_SCORE}]",
          all(1 <= v <= g.MAX_LAB_SCORE for v in lab_scores.values()))
    check("urutan lab identik dengan skor lama",
          sorted(labs, key=lambda k: -lab_scores[k]) == sorted(labs, key=lambda k: -old_scores[k]))
    check("lab tanpa irisan -> 0", g.set_lab_priority_rates({"a"}, {"z"}) == 0)


# ---------------------------------------------------------------------------
# Bagian 2: SQLite -- query riwayat & efeknya di pipeline
# ---------------------------------------------------------------------------

CURRENT_TG = "tg-now"
OLD_TG = "tg-old"


def add_lecturer(db, lid, name, spec="spec-x", part_time_slots=None):
    db.add(Lecturer(id=lid, name=name, religion="ISLAM", isActive=True, isInterdiscipline=False,
                    isMale=True, deletedAt=None, categoryId="cat"))
    db.add(LecturerSpecialization(id=nid(), lecturerId=lid, specializationId=spec))
    for day, slot_ids in (part_time_slots or []):
        ls_id = nid()
        db.add(LecturerSchedule(id=ls_id, day=day, lecturerId=lid))
        for sid in slot_ids:
            db.add(LecturerScheduleTime(id=nid(), lecturerScheduleId=ls_id, scheduleId=sid))


def add_course(db, cid, name):
    db.add(Course(id=cid, name=name, capacity=20, lecturerCount=1, semester=1, sksCount=2,
                  isActive=True, isInterdiscipline=False, isLab=False, isOdd=True, deletedAt=None,
                  categoryId="cat", submajorId=None))
    db.add(CourseSpecialization(id=nid(), courseId=cid, specializationId="spec-x"))


def add_history(db, tg_id, course_id, lecturer_id):
    cs_id, lec_id = nid(), nid()
    db.add(CourseSchedule(id=cs_id, courseIndex="A", day="MONDAY", isLab=False, name="old",
                          sksCount=2, courseId=course_id, roomId="r1", scheduleId="p1"))
    db.flush()
    db.add(Lecture(id=lec_id, fallbackReason=None, courseScheduleId=cs_id, timelineGenerationId=tg_id))
    db.flush()
    db.add(LectureLecturer(id=nid(), isMainLecturer=True, lectureId=lec_id, lecturerId=lecturer_id))


def seed():
    Base.metadata.create_all(test_engine)
    db = database.SessionLocal()
    db.add_all([
        TimelineGeneration(id=CURRENT_TG, academicYear=2027, isOdd=True, generatedBy="u"),
        TimelineGeneration(id=OLD_TG, academicYear=2026, isOdd=True, generatedBy="u"),
        Category(id="cat", name="IF", isProdi=True, deletedAt=None),
        Specialization(id="spec-x", name="X", deletedAt=None),
        Room(id="r1", name="R1", capacity=40, deletedAt=None, labGroupId=None),
    ])
    for i in range(1, 7):
        db.add(Schedule(id=f"p{i}", timeStart=time(7 + i, 0), timeEnd=time(7 + i, 50)))

    # Course "hist": dua dosen full-time setara; F2 pernah mengajarnya.
    add_lecturer(db, "F1", "Full Satu")
    add_lecturer(db, "F2", "Full Dua (riwayat)")
    add_course(db, "c-hist", "Course Riwayat")
    # Course "pt": dosen full-time ber-riwayat vs dosen part-time -> part-time menang.
    add_lecturer(db, "F3", "Full Tiga (riwayat)", spec="spec-y")
    add_lecturer(db, "P1", "Part Satu", spec="spec-y", part_time_slots=[("WEDNESDAY", ["p1", "p2", "p3"])])
    db.add(Specialization(id="spec-y", name="Y", deletedAt=None))
    db.add(Course(id="c-pt", name="Course PartTime", capacity=20, lecturerCount=1, semester=1,
                  sksCount=2, isActive=True, isInterdiscipline=False, isLab=False, isOdd=True,
                  deletedAt=None, categoryId="cat", submajorId=None))
    db.add(CourseSpecialization(id=nid(), courseId="c-pt", specializationId="spec-y"))
    db.flush()

    add_history(db, OLD_TG, "c-hist", "F2")
    add_history(db, OLD_TG, "c-pt", "F3")
    # Riwayat milik generation YANG SEDANG berjalan -> harus diabaikan.
    add_history(db, CURRENT_TG, "c-hist", "F1")
    db.commit()
    db.close()


def integration_tests():
    seed()

    db = database.SessionLocal()
    history = get_lecturer_course_history(db, exclude_timeline_generation_id=CURRENT_TG)
    all_history = get_lecturer_course_history(db)
    db.close()
    check("riwayat F2 -> c-hist terbaca", history.get("F2") == {"c-hist"})
    check("riwayat dari generation yang sedang berjalan diabaikan", "F1" not in history)
    check("tanpa exclude, riwayat F1 ikut terbaca", all_history.get("F1") == {"c-hist"})

    algo_main.generate_timeline(CURRENT_TG, True)

    db = database.SessionLocal()
    main_by_course = {
        cs.courseId: ll.lecturerId
        for ll, lec, cs in (
            db.query(LectureLecturer, Lecture, CourseSchedule)
            .join(Lecture, Lecture.id == LectureLecturer.lectureId)
            .join(CourseSchedule, CourseSchedule.id == Lecture.courseScheduleId)
            .filter(Lecture.timelineGenerationId == CURRENT_TG, LectureLecturer.isMainLecturer.is_(True))
        )
    }
    db.close()
    print("  dosen utama per course:", main_by_course)
    check("c-hist diajar dosen ber-riwayat (F2), bukan F1", main_by_course.get("c-hist") == "F2")
    check("c-pt diajar dosen part-time (P1) walau F3 punya riwayat", main_by_course.get("c-pt") == "P1")


if __name__ == "__main__":
    print("-- unit test skor --")
    unit_tests()
    print("\n-- integrasi riwayat --")
    integration_tests()
    print("\nSEMUA TEST LOLOS.")
