"""
Module 7 - room_fallback.py

Fallback TERAKHIR untuk unit penjadwalan yang tetap gagal setelah module 3
(lecturer_scheduler) dan module 4 (room_scheduler): sesi tetap dijadwalkan
walau ruangannya BENTROK dengan sesi lain, alih-alih hilang dari timeline.

Aturan supaya fallback ini mengganggu data sesedikit mungkin:

1. Jalan PALING AKHIR, hanya untuk entry yang masih `unscheduled`. Sesi
   yang sudah terjadwal normal tidak dipindah, diubah, atau dihapus.
2. Dosen UTAMA tetap wajib bebas bentrok dan sesuai jam ketersediaannya --
   yang boleh bentrok hanya ruangannya. Pasangan teori/lab tetap dipaksa
   dosen utama yang sama.
3. Ruangan hanya dipilih dari suitable_rooms_or_labs (kapasitas &
   spesialisasi lab tetap cocok).
4. Dipilih kombinasi dengan bentrok PALING SEDIKIT: jumlah sesi yang sudah
   menempati ruangan itu, dijumlah per periode di seluruh blok (sesi
   fallback sebelumnya ikut dihitung, jadi fallback tidak menumpuk di satu
   ruangan yang sama). Seri -> dosen dengan skor tertinggi, lalu hari/jam
   paling awal, lalu ruangan paling cocok.
5. Setiap sesi fallback ditandai di `lectures.fallback_reason` (ruangan,
   hari, jam, jumlah periode bentrok) supaya admin tahu sesi mana yang
   harus dipindah; backend juga menandainya lewat /timeline/conflicts.
   Tidak ada perubahan skema.
6. Unit yang sama sekali tidak punya dosen utama yang bisa mengajar (bukan
   masalah ruangan) TETAP unscheduled -- fallback ini khusus ruangan.

Bisa dimatikan lewat ALLOW_ROOM_OVERLAP_FALLBACK = False (perilaku lama:
unit gagal hanya dilaporkan lewat log & unscheduled_count).
"""

import logging

from .scheduling_common import (
    WEEKDAYS,
    build_assignment,
    build_day_blocks,
    lecturer_allows_block,
    lecturer_availability,
    resolve_forced_lecturer_id,
    session_duration,
    sort_lecturers_by_priority,
    sort_rooms_by_fit,
    sort_schedules,
)
from .scheduling_pairing import schedule_entries

logger = logging.getLogger("room_fallback")

ALLOW_ROOM_OVERLAP_FALLBACK = True


def _fallback_reason(room, day, block, overlap_periods: int) -> str:
    return (
        f"Fallback bentrok ruangan: {room.name} pada {day} "
        f"{block[0].timeStart:%H:%M}-{block[-1].timeEnd:%H:%M} sudah dipakai sesi lain "
        f"({overlap_periods} periode beririsan). Dosen utama bebas bentrok; "
        f"pindahkan ruangan/jam sesi ini secara manual."
    )


def _overlapping_periods(state, room_id, day, block) -> int:
    booked = state.room_bookings[room_id]
    return sum(1 for schedule in block if (day, schedule.id) in booked)


def _least_overlap_choice(ranked_lecturers, sorted_rooms, blocks, state):
    """
    (cost, lecturer, room, day, block) dengan cost = room_occupancy_cost
    terkecil, dosen utama kosong & tersedia di blok itu. Iterasi urut dosen
    skor tertinggi -> hari -> jam -> ruangan paling cocok, dan hanya diganti
    kalau cost LEBIH kecil, jadi seri dimenangkan urutan itu. None kalau
    tidak ada dosen utama yang bisa sama sekali.
    """
    best = None
    for lecturer, _priority in ranked_lecturers:
        availability = lecturer_availability(lecturer)
        for day in WEEKDAYS:
            for block in blocks:
                if not lecturer_allows_block(availability, day, block):
                    continue
                if not state.is_lecturer_free_block(lecturer.id, day, block):
                    continue
                for room in sorted_rooms:
                    cost = state.room_occupancy_cost(room.id, day, block)
                    if best is None or cost < best[0]:
                        best = (cost, lecturer, room, day, block)
                        if cost <= 1:
                            # Bentrok paling ringan yang mungkin (0 berarti
                            # module 3/4 seharusnya sudah berhasil).
                            return best
    return best


def assign_with_room_overlap(course_schedule_entry, schedules, state, forced_lecturer_id=None):
    """
    Cari (dosen, hari, blok, ruangan) dengan bentrok ruangan paling
    sedikit, dengan dosen utama tetap bebas bentrok. Return dict assignment
    (dengan fallback_reason) atau None kalau tidak ada dosen utama yang bisa.
    """
    course = course_schedule_entry["course"]
    isLab = course_schedule_entry["isLab"]

    ranked_lecturers = sort_lecturers_by_priority(course_schedule_entry["suitable_lecturers"])
    if forced_lecturer_id is not None:
        ranked_lecturers = [item for item in ranked_lecturers if item[0].id == forced_lecturer_id]

    sorted_rooms = [entry[0] for entry in sort_rooms_by_fit(course_schedule_entry["suitable_rooms_or_labs"], isLab)]
    blocks = build_day_blocks(sort_schedules(schedules), session_duration(course, isLab))
    if not sorted_rooms or not blocks:
        return None

    best = _least_overlap_choice(ranked_lecturers, sorted_rooms, blocks, state)
    if best is None:
        return None

    cost, lecturer, room, day, block = best
    if cost == 0:
        # Ruangan ternyata kosong (mis. entry gagal hanya karena urutan
        # pairing) -- jadwalkan normal, tanpa tanda fallback.
        state.book_block(lecturer.id, room.id, day, block)
        return build_assignment(course_schedule_entry, lecturer, room, day, block)

    reason = _fallback_reason(room, day, block, _overlapping_periods(state, room.id, day, block))
    state.book_block_allow_room_overlap(lecturer.id, room.id, day, block)
    logger.warning("Course '%s' (index %s, isLab=%s): %s",
                   course.name, course_schedule_entry["index"], isLab, reason)
    return build_assignment(course_schedule_entry, lecturer, room, day, block, fallback_reason=reason)


def schedule_room_overlap_fallbacks(unscheduled_entries, schedules, state):
    """
    Return (assigned, still_unscheduled, state). `unscheduled_entries`
    sudah harus bebas duplikat dan hanya berisi entry yang belum punya
    assignment (lihat schedule_controller.plan_schedules).
    """
    if not ALLOW_ROOM_OVERLAP_FALLBACK or not unscheduled_entries:
        return [], list(unscheduled_entries), state

    return schedule_entries(
        unscheduled_entries,
        schedules,
        state,
        assign_fn=assign_with_room_overlap,
        resolve_forced_lecturer_id=resolve_forced_lecturer_id,
        failure_message=(
            "Fallback gagal untuk course '%s' (index %s, isLab=%s): "
            "tidak ada dosen utama yang kosong & tersedia, ruangan bukan masalahnya."
        ),
        logger_obj=logger,
        label="Room-overlap fallback",
    )
