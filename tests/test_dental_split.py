"""Врач на несколько ставок в графике (1,25 ст) и несколько строк в табеле (1,0 и 0,25):
смены делятся по строкам, большие дни — большей ставке, в границах дневных норм.

Фамилии в тестах вымышленные: реальные ФИО в репозиторий не попадают."""
import pytest

from core import dental
from core.dental_split import Slot, _split_time, split_schedule
from core.models import DiagReport, DoctorRecord, Shift

FULL = Slot(rate=1.0, low=5.28, high=6.6)
QUARTER = Slot(rate=0.25, low=None, high=5.27)


def shifts(hours_by_day, time="09:00-16:30"):
    return {d: Shift(time=time, hours=h) for d, h in hours_by_day.items()}


def total(part):
    return round(sum(s.hours for s in part.values()), 2)


def within_limits(part, slot):
    return all(s.hours == 0 or ((slot.low or 0) <= s.hours <= (slot.high or 1e9)) for s in part.values())


# ── split_schedule ───────────────────────────────────────────────────────────

def test_equal_long_days_are_split_inside_daily_limits_and_in_proportion_to_rates():
    days = shifts({d: 7.5 for d in range(1, 22)})                 # 21 день × 7,5 ч = 157,5 ч
    result = split_schedule(days, [FULL, QUARTER])
    full, quarter = result.parts
    assert result.problems == []
    assert within_limits(full, FULL) and within_limits(quarter, QUARTER)
    assert total(full) + total(quarter) == 157.5                  # часы не теряются
    assert total(full) == pytest.approx(126.0, abs=0.02)          # доля 1,0 / 1,25
    assert total(quarter) == pytest.approx(31.5, abs=0.02)
    for d in days:                                                # каждый день собран целиком
        assert full.get(d, Shift()).hours + quarter.get(d, Shift()).hours == pytest.approx(7.5)


def test_big_days_go_to_the_big_rate_and_small_days_to_the_small_one():
    hours = {**{d: 6.0 for d in range(1, 7)}, **{d: 1.0 for d in range(7, 13)}}   # 6 больших, 6 малых
    full, quarter = split_schedule(shifts(hours), [FULL, QUARTER]).parts
    for d in range(1, 7):
        assert full[d].hours >= 5.28                              # большой день остался у большей ставки
    for d in range(7, 13):
        assert d not in full                                      # малые дни — только у меньшей
        assert quarter[d].hours == 1.0
    assert total(full) == pytest.approx(33.6, abs=0.02)           # итоги подтянуты к доле ставки
    assert total(quarter) == pytest.approx(8.4, abs=0.02)


def test_slot_order_does_not_matter():
    days = shifts({d: 7.5 for d in range(1, 12)})
    a = split_schedule(days, [FULL, QUARTER]).parts
    b = split_schedule(days, [QUARTER, FULL]).parts
    assert b == [a[1], a[0]]


def test_day_over_the_big_rate_maximum_spills_into_the_small_row_and_time_is_cut():
    full, quarter = split_schedule(shifts({1: 7.5, 2: 7.5, 3: 7.5}), [FULL, QUARTER]).parts
    day1 = (full[1], quarter[1])
    assert day1[0].hours + day1[1].hours == pytest.approx(7.5)
    # время дня — одним куском: у большей ставки начало, у меньшей хвост
    assert day1[0].time.startswith("09:00") and day1[1].time.endswith("16:30")
    assert day1[0].time.split("-")[1] == day1[1].time.split("-")[0]


def test_short_days_below_the_big_rate_minimum_are_not_left_in_the_big_row():
    full, quarter = split_schedule(shifts({d: 3.0 for d in range(1, 11)}), [FULL, QUARTER]).parts
    assert full == {}                                             # 3 ч < 5,28: в 1,0 строке дня быть не может
    assert total(quarter) == 30.0 and within_limits(quarter, QUARTER)


def test_impossible_day_is_kept_and_reported():
    result = split_schedule(shifts({1: 12.0}, "08:00-20:00"), [FULL, QUARTER])
    assert [p[:2] for p in result.problems] and total(result.parts[0]) + total(result.parts[1]) == 12.0
    assert {day for day, _, _ in result.problems} == {1}


def test_zero_hour_marks_are_copied_to_every_row():
    days = {**shifts({1: 6.0}), 2: Shift(time="учеба", hours=0.0)}
    full, quarter = split_schedule(days, [FULL, QUARTER]).parts
    assert full[2].time == "учеба" and quarter[2].time == "учеба"


def test_slots_without_limits_are_just_split_by_rate_share():
    free = [Slot(rate=1.0), Slot(rate=0.5)]
    a, b = split_schedule(shifts({d: 6.0 for d in range(1, 10)}), free).parts
    assert total(a) == pytest.approx(36.0, abs=0.02) and total(b) == pytest.approx(18.0, abs=0.02)


def test_whole_days_keep_original_time_and_hours():
    free = [Slot(rate=1.0), Slot(rate=0.25)]                      # доли 24 ч и 6 ч сходятся с днями без дробления
    full, quarter = split_schedule(shifts({d: 6.0 for d in range(1, 6)}, "09:00-15:00"), free).parts
    assert sorted(full) == [1, 2, 3, 4] and sorted(quarter) == [5]
    assert quarter[5] == Shift(time="09:00-15:00", hours=6.0)
    assert all(s == Shift(time="09:00-15:00", hours=6.0) for s in full.values())


def test_split_time_cuts_across_intervals():
    assert _split_time("09:00-12:00/14:00-18:00", [600, 100], 700) == ["09:00-12:00/14:00-17:00", "17:00-18:00"]


def test_split_time_with_text_gives_it_to_every_part():
    assert _split_time("по записи", [300, 200], 500) == ["по записи", "по записи"]


# ── сопоставление в match_dental ─────────────────────────────────────────────

def role(title, sheet="Стоматологическое"):
    return {"sheet": sheet, "title": title, "assigned_schedule": {}}


def record(hint, sched, name="Тестов А.В.", cab="25 каб"):
    return DoctorRecord(name=name, direction=dental.DENTAL_DIRECTION, cabinet=cab, spec_hint=hint, schedule=sched)


THER = ", врач-стоматолог-терапевт (1,25 ст)"


def test_doctor_on_1_25_is_split_between_the_1_0_and_0_25_rows():
    full, quarter = role("врач-стоматолог-терапевт (1,0 ст.)"), role("врач-стоматолог-терапевт (0,25 ст.)")
    diag = DiagReport()
    found = dental.match_dental({"Тестов А.В.": [full, quarter]},
                                [record(THER, shifts({d: 7.5 for d in range(1, 22)}))], diag)
    assert found == {"Тестов А.В.": True}
    assert total(full["assigned_schedule"]) + total(quarter["assigned_schedule"]) == 157.5
    assert within_limits(full["assigned_schedule"], FULL) and within_limits(quarter["assigned_schedule"], QUARTER)
    assert diag.dubious == []
    assert {x["sheet"] for x in diag.ok} == {"Стоматологическое"} and len(diag.ok) == 2


def test_several_cabinets_of_a_split_doctor_are_merged_before_splitting():
    full, quarter = role("врач-стоматолог-терапевт (1,0 ст.)"), role("врач-стоматолог-терапевт (0,25 ст.)")
    a = record(THER, shifts({d: 4.0 for d in range(1, 11)}, "09:00-13:00"), cab="25 каб")
    b = record(THER, shifts({d: 3.5 for d in range(1, 11)}, "13:00-16:30"), cab="37 каб")
    dental.match_dental({"Тестов А.В.": [full, quarter]}, [a, b], DiagReport())
    assert total(full["assigned_schedule"]) + total(quarter["assigned_schedule"]) == 75.0


def test_row_with_the_exact_rate_is_not_split():
    one_25 = role("врач-стоматолог-терапевт (1,25 ст.)")
    full = role("врач-стоматолог-терапевт (1,0 ст.)")
    dental.match_dental({"Тестов А.В.": [full, one_25]}, [record(THER, shifts({1: 6.0}))], DiagReport())
    assert list(one_25["assigned_schedule"]) == [1] and not full["assigned_schedule"]


def test_ambiguous_combinations_are_not_guessed():
    roles = [role("врач-стоматолог-терапевт (1,0 ст.)"), role("врач-стоматолог-терапевт (0,25 ст.)"),
             role("врач-стоматолог-терапевт (0,25 ст.)")]
    diag = DiagReport()
    dental.match_dental({"Тестов А.В.": roles}, [record(THER, shifts({1: 6.0}))], diag)
    assert [d["name"] for d in diag.dubious] == ["Тестов А.В."]


def test_other_specialty_row_is_not_part_of_the_split():
    ther_full, ortho = role("врач-стоматолог-терапевт (1,0 ст.)"), role("врач-стоматолог-ортопед (0,25 ст.)")
    diag = DiagReport()
    dental.match_dental({"Тестов А.В.": [ther_full, ortho]}, [record(THER, shifts({1: 6.0}))], diag)
    assert not ortho["assigned_schedule"]


def test_unfittable_day_is_reported_in_the_log(caplog):
    import logging
    full, quarter = role("врач-стоматолог-терапевт (1,0 ст.)"), role("врач-стоматолог-терапевт (0,25 ст.)")
    with caplog.at_level(logging.WARNING, logger="core.auto_schedule"):
        dental.match_dental({"Тестов А.В.": [full, quarter]},
                            [record(THER, shifts({1: 12.0}, "08:00-20:00"))], DiagReport())
    assert any("не укладываются" in r.getMessage() and "01" in r.getMessage() for r in caplog.records)
