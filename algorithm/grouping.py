import logging
from math import ceil, floor

from .models.specialization import *
from .models.category import *
from .models.course import *
from .models.room import *
from .models.lecturer import *
from .models.schedule import *
from .splitter import *
from .scheduling_common import course_required_periods

logger = logging.getLogger("grouping")


# ---------------------------------------------------------------------------
# Skala skor (bounded)
# ---------------------------------------------------------------------------
# Semua skor dibangun dari "level" kecil 1..SCORE_LEVELS, dan kriteria yang
# harus SELALU menang atas kriteria lain ditumpuk sebagai TIER di atas
# rentang itu (tier * SCORE_LEVELS + level) -- bukan dengan pengali besar.
# Jadi batas atas tiap skor sudah pasti dan dihitung dari konstanta di
# bawah (dicek lewat assert saat modul di-load).
#
# Untuk resolusi lebih halus cukup naikkan SCORE_LEVELS (mis. 20); semua
# batas ikut menyesuaikan.
#
# Skor dosen (urut dari prioritas tertinggi):
#   tier 3 = part-time  + dosen riwayat (pernah mengajar course ini)
#   tier 2 = part-time
#   tier 1 = full-time  + dosen riwayat
#   tier 0 = full-time
#   skor   = tier * SCORE_LEVELS + fit_level        -> 1..MAX_LECTURER_SCORE
#   dosen interdisipliner beda kategori digeser ke bawah semua tier:
#   skor - (MAX_LECTURER_SCORE + 1)                 -> -MAX_LECTURER_SCORE..-1
#   0 = tidak cocok sama sekali (tidak dijadikan kandidat).
#
# "Part-time" (DLB) = dosen yang punya baris lecturer_schedules (komitmen
# hari/jam tetap); "full-time" = tidak punya sama sekali (semua hari & jam
# terbuka) -- sama dengan cara scheduling_common.lecturer_availability()
# memperlakukannya. Part-time selalu didahulukan karena jadwalnya jauh
# lebih padat & tidak fleksibel.
# ---------------------------------------------------------------------------
SCORE_LEVELS = 10

LECTURER_TIER_PART_TIME = 2
LECTURER_TIER_HISTORY = 1
LECTURER_TIER_COUNT = LECTURER_TIER_PART_TIME + LECTURER_TIER_HISTORY + 1  # 4 tier: 0..3
MAX_LECTURER_SCORE = LECTURER_TIER_COUNT * SCORE_LEVELS
MAX_ROOM_SCORE = SCORE_LEVELS
MAX_LAB_SCORE = SCORE_LEVELS

# Riwayat mengajar: utamakan dosen yang pernah mengajar course ini (di
# timeline_generation LAIN, semester ganjil/genap mana pun, sebagai dosen
# utama maupun pendamping). Dosen yang belum pernah boleh ikut masuk tier
# riwayat HANYA kalau (a) jauh lebih cocok: irisan spesialisasinya
# >= HISTORY_OVERRIDE_MIN_FIT_SCORE, DAN (b) sangat dibutuhkan di course
# ini: untuk part-time, (slot ketersediaan - periode yang dibutuhkan
# course) ada di 0..HISTORY_OVERRIDE_MAX_SLACK; full-time dianggap tidak
# pernah "mepet", jadi syarat (b) otomatis lolos.
PRIORITIZE_LECTURER_HISTORY = True     # False -> tier riwayat tidak dipakai
HISTORY_OVERRIDE_MIN_FIT_SCORE = 2     # jumlah spesialisasi yang beririsan
HISTORY_OVERRIDE_MAX_SLACK = 0

# Tiap tier selebar SCORE_LEVELS, dan fit_level <= SCORE_LEVELS, jadi tier
# lebih tinggi selalu menang atas fit berapa pun -- asal urutan tier ini
# dijaga: part-time harus mengalahkan dosen riwayat dengan fit tertinggi.
assert SCORE_LEVELS >= 1
assert LECTURER_TIER_HISTORY >= 1
assert LECTURER_TIER_PART_TIME > LECTURER_TIER_HISTORY


def _ratio_to_level(ratio: float) -> int:
    """Rasio (0, 1] -> level 1..SCORE_LEVELS. Dibulatkan ke ATAS supaya
    irisan sekecil apa pun tetap bernilai >= 1 (0 berarti 'tidak cocok')."""
    return max(1, min(SCORE_LEVELS, ceil(ratio * SCORE_LEVELS)))


# ---------------------------------------------------------------------------
# Precompute spesialisasi
# ---------------------------------------------------------------------------
# Versi sebelumnya membangun ulang list spesialisasi course DAN dosen di
# dalam set_lecturer_priority_rates(), yang dipanggil untuk SETIAP pasangan
# (course x dosen) -- jadi list yang sama dibangun ribuan kali, lalu dicek
# dengan `spec in list` yang O(n). Di sini semuanya dihitung SEKALI di awal
# sebagai set of specialization_id, sehingga pengecekan irisan jadi operasi
# set O(1) rata-rata.
#
# Memakai ID (bukan objek ORM Specialization) juga membuat perbandingan
# tidak lagi bergantung pada identity-map SQLAlchemy.
# ---------------------------------------------------------------------------

def _course_specialization_ids(course) -> set:
    return {cs.specializationId for cs in course.courseSpecializations}


def _lecturer_specialization_ids(lecturer) -> set:
    return {ls.specializationId for ls in lecturer.lecturerSpecializations}


def _lab_specialization_ids(lab) -> set:
    if lab.labGroup is None:
        return set()
    return {ls.specializationId for ls in lab.labGroup.labSpecializations}


# Lecturer Grouping Logic
def is_part_time(lecturer) -> bool:
    """Part-time (DLB) = punya komitmen hari/jam tetap di lecturer_schedules."""
    return len(lecturer.lecturerSchedules) > 0


def count_lecturer_specializations_priority(course_spec_ids: set, lecturer_spec_ids: set) -> int:
    """Level kecocokan spesialisasi 1..SCORE_LEVELS (0 kalau tidak beririsan)."""
    target = len(course_spec_ids)
    overlap = len(course_spec_ids & lecturer_spec_ids)
    if target == 0 or overlap == 0:
        return 0
    return _ratio_to_level(overlap / target)


def _lecturer_slot_slack(lecturer, needed_periods: int):
    """
    Sisa slot ketersediaan dosen part-time setelah dikurangi kebutuhan
    course: (jumlah (hari, periode) yang tersedia) - needed_periods.

    Return None kalau ketersediaannya tidak terbatas: dosen full-time,
    atau punya hari yang tercatat tanpa jam spesifik (hari itu terbuka
    seluruh jamnya -- lihat scheduling_common.lecturer_availability).
    """
    if not is_part_time(lecturer):
        return None
    slots = set()
    for lecturer_schedule in lecturer.lecturerSchedules:
        if not lecturer_schedule.scheduleTimes:
            return None
        for schedule_time in lecturer_schedule.scheduleTimes:
            slots.add((lecturer_schedule.day, schedule_time.scheduleId))
    return len(slots) - needed_periods


def _history_front_tier(course, lecturer, overlap_count: int, lecturer_history) -> bool:
    """
    Apakah dosen ini masuk tier riwayat untuk course ini.

    - Pernah mengajar course ini -> ya.
    - Belum pernah -> ya HANYA kalau jauh lebih cocok
      (overlap_count >= HISTORY_OVERRIDE_MIN_FIT_SCORE) DAN sangat
      dibutuhkan di sini (slack 0..HISTORY_OVERRIDE_MAX_SLACK; full-time
      / tak terbatas otomatis lolos). Slack negatif = slot dosen tidak
      cukup untuk seluruh course, jadi tidak dinaikkan.
    """
    if not PRIORITIZE_LECTURER_HISTORY:
        return False
    if course.id in (lecturer_history or {}).get(lecturer.id, ()):
        return True
    if overlap_count < HISTORY_OVERRIDE_MIN_FIT_SCORE:
        return False
    slack = _lecturer_slot_slack(lecturer, course_required_periods(course))
    return slack is None or 0 <= slack <= HISTORY_OVERRIDE_MAX_SLACK


def set_lecturer_priority_rates(
    course,
    course_spec_ids: set,
    lecturer,
    lecturer_spec_ids: set,
    isInterdiciplinary: bool,
    lecturer_history=None,
) -> int:
    """Skor dosen untuk course ini, dalam -MAX_LECTURER_SCORE..MAX_LECTURER_SCORE
    (0 = tidak cocok). Lihat penjelasan tier di bagian 'Skala skor'."""
    fit_level = count_lecturer_specializations_priority(course_spec_ids, lecturer_spec_ids)
    if fit_level == 0:
        return 0

    tier = 0
    if is_part_time(lecturer):
        tier += LECTURER_TIER_PART_TIME
    overlap_count = len(course_spec_ids & lecturer_spec_ids)
    if _history_front_tier(course, lecturer, overlap_count, lecturer_history):
        tier += LECTURER_TIER_HISTORY

    priority_rate = tier * SCORE_LEVELS + fit_level
    if isInterdiciplinary:
        # Digeser (bukan dikali -1) supaya tetap di bawah semua dosen
        # non-interdisipliner, TAPI urutan di antara sesama dosen
        # interdisipliner tidak terbalik (yang paling cocok tetap duluan).
        priority_rate -= MAX_LECTURER_SCORE + 1
    return int(priority_rate)


# Room Grouping Logic
def set_room_priority_rates(course: "Course", room: "Room") -> int:
    """
    Level kepasan kapasitas 1..MAX_ROOM_SCORE: makin sedikit kursi yang
    terbuang (relatif terhadap kapasitas ruangan), makin tinggi. Hanya
    dipanggil untuk ruangan yang muat (room.capacity >= course.capacity).
    Tie-break kapasitas terkecil ada di scheduling_common.sort_rooms_by_fit,
    sehingga urutan ruangan tetap sama dengan versi lama
    (course.capacity - room.capacity).
    """
    if room.capacity <= 0:
        return MAX_ROOM_SCORE
    wasted = max(0, room.capacity - course.capacity)
    level = SCORE_LEVELS - floor(wasted / room.capacity * SCORE_LEVELS)
    return int(max(1, min(MAX_ROOM_SCORE, level)))


# Lab Grouping Logic
def count_lab_specializations_priority(course_spec_ids: set, lab_spec_ids: set) -> int:
    """Jumlah spesialisasi lab yang TIDAK dibutuhkan course (makin sedikit makin pas)."""
    return len(lab_spec_ids - course_spec_ids)


def set_lab_priority_rates(course_spec_ids: set, lab_spec_ids: set) -> int:
    """
    Level kecocokan lab 1..MAX_LAB_SCORE (0 = tidak beririsan): dikurangi
    1 untuk tiap spesialisasi lab yang tidak dibutuhkan course. Urutannya
    sama dengan versi lama (specializations_count - extra) selama extra <
    SCORE_LEVELS - 1; di atas itu lab-lab tsb seri di level 1.
    """
    if not (course_spec_ids & lab_spec_ids):
        return 0
    extra = count_lab_specializations_priority(course_spec_ids, lab_spec_ids)
    return int(max(1, MAX_LAB_SCORE - extra))


# Main Function
def group_scheduling_data(
    courses: list["Course"],
    lecturers: list["Lecturer"],
    rooms: list["Room"],
    labs: list["Room"],
    lecturer_history=None,
):
    """
    Untuk tiap course, hitung kandidat dosen & ruangan/lab beserta skor
    kecocokannya. Return list of
    [course, index, suitable_lecturers, suitable_rooms_or_labs, isLab].

    `lecturer_history`: dict {lecturer_id: set(course_id)} riwayat mengajar
    (lihat filter.get_lecturer_course_history). None/kosong -> tidak ada
    dosen yang masuk tier riwayat lewat riwayat (override tetap berlaku).

    Mengembalikan list KOSONG (bukan None) kalau tidak ada data yang bisa
    diproses -- pemanggilnya mengiterasi hasil ini, jadi None akan bikin
    TypeError di main.py.
    """
    if not courses:
        logger.warning("No courses available for grouping.")
        return []
    if not lecturers:
        logger.warning("No lecturers available for grouping.")
        return []
    if not rooms:
        logger.warning("No rooms available for grouping.")
        return []

    # Precompute sekali untuk semua dosen & lab, dipakai ulang di seluruh
    # loop course.
    lecturer_spec_cache = {lecturer.id: _lecturer_specialization_ids(lecturer) for lecturer in lecturers}
    lab_spec_cache = {lab.id: _lab_specialization_ids(lab) for lab in labs}
    lecturer_history = lecturer_history or {}

    grouped_courses = []
    for course in courses:
        course_spec_ids = _course_specialization_ids(course)

        suitable_lecturers = []
        suitable_rooms = []
        suitable_labs_by_specialization = []
        suitable_labs = []
        expected_room = False
        expected_lab = False
        index = "A"

        for lecturer in lecturers:
            isInterdiciplinary = lecturer.categoryId != course.categoryId and lecturer.isInterdiscipline
            priority_rate = set_lecturer_priority_rates(
                course, course_spec_ids, lecturer, lecturer_spec_cache[lecturer.id],
                isInterdiciplinary, lecturer_history,
            )
            if priority_rate == 0:
                continue
            suitable_lecturers.append((lecturer, priority_rate))

        # Urutkan dari skor tertinggi SEKARANG, supaya suitable_lecturers[0]
        # benar-benar kandidat utama. schedule_controller._split_priority
        # memakai [0] untuk menentukan priority (dosen part-time -> module 3,
        # dosen-dulu); tanpa ini [0] = urutan baris DB, sehingga course yang
        # kandidat terbaiknya part-time bisa jatuh ke module 4 dan diambil
        # dosen full-time yang kebetulan kosong di slot lebih awal.
        suitable_lecturers.sort(key=lambda item: item[1], reverse=True)

        if (course.isLab and course.sksCount > 1) or not course.isLab:
            expected_room = True
            for room in rooms:
                if room.capacity < course.capacity:
                    continue
                suitable_rooms.append((room, set_room_priority_rates(course, room)))
            if len(suitable_rooms) > 0:
                grouped_courses.append([course, index, suitable_lecturers, suitable_rooms, False])

        if course.isLab:
            expected_lab = True
            for lab in labs:
                priority_rate_lab = set_lab_priority_rates(course_spec_ids, lab_spec_cache[lab.id])
                if priority_rate_lab == 0:
                    continue
                suitable_labs_by_specialization.append((lab, priority_rate_lab))

                if lab.capacity < course.capacity:
                    continue
                suitable_labs.append((lab, set_room_priority_rates(course, lab), priority_rate_lab))
            if len(suitable_labs) > 0:
                grouped_courses.append([course, index, suitable_lecturers, suitable_labs, True])

        if (expected_room and not suitable_rooms) or (expected_lab and not suitable_labs):
            if not (expected_lab and not suitable_labs_by_specialization):
                split_courses = split_room_course(course, rooms, suitable_labs_by_specialization)
                for split_course in split_courses:
                    split_course_course, split_course_index, split_course_room, isLab = split_course
                    grouped_courses.append(
                        [split_course_course, split_course_index, suitable_lecturers, split_course_room, isLab]
                    )
            else:
                logger.warning(
                    "Course %s has no suitable rooms or labs available. It will be removed from scheduling.",
                    course.name,
                )

    return grouped_courses
