"""Дневные нормы часов стоматологов-терапевтов, -ортопедов и -хирургов.

На 1,0 ставку: не менее 5,28 и не более 6,6 часа. Меньше 1,0 ставки: не более 5,27 часа.
У остальных стоматологов, у врачей со ставкой больше 1,0 и без ставки правила нет.

Фамилии в тестах вымышленные: реальные ФИО в репозиторий не попадают."""
import pytest
from openpyxl import load_workbook

from core import auto_schedule, excel_io
from core.auto_schedule import SCOPE_DENTAL
from core.excel_io import get_dental_day_limits
from tests.builders import TplDoc, make_template_book

MONTH = "апрель 2026"
SURNAMES = ["Альфов", "Бетов", "Гаммов", "Дельтов", "Эпсилонов", "Зетов"]

FULL = (5.28, 6.6)
PART = (None, 5.27)


# ── get_dental_day_limits ────────────────────────────────────────────────────

def test_constants():
    assert (excel_io.DENTAL_FULL_MIN, excel_io.DENTAL_FULL_MAX, excel_io.DENTAL_PART_MAX) == (5.28, 6.6, 5.27)


@pytest.mark.parametrize("title,expected", [
    ("врач-стоматолог-терапевт (1,0 ст.)", FULL),
    ("Врач-стоматолог-ортопед (1,0 ст.)", FULL),
    ("врач-стоматолог-хирург (1,0 ст.)", FULL),
    ("ВРАЧ-СТОМАТОЛОГ-ТЕРАПЕВТ (1,0 СТ.)", FULL),
    ("врач-стоматолог-терапевт (0,25 ст.)", PART),
    ("врач-стоматолог-ортопед (0,5 ст.)", PART),
    ("врач-стоматолог-хирург (0,75 ст.)", PART),
    ("Врач-стоматолог-терапевт 0,5 ст", PART),
])
def test_limits_for_the_three_dental_specialties(title, expected):
    assert get_dental_day_limits(title) == expected


@pytest.mark.parametrize("title", [
    "врач-стоматолог-терапевт (1,25 ст.)",      # ставка больше 1,0 — пока без правила
    "врач-стоматолог-терапевт",                 # ставка не указана
    "врач-стоматолог-ортодонт (1,0 ст.)",       # другая специальность стоматолога
    "врач-стоматолог (1,0 ст.)",
    "зубной врач (1,0 ст.)",
    "Врач-хирург (1,0 ст.)",                    # не стоматолог
    "Врач-терапевт (0,5 ст.)",
    "Врач-ортопед (1,0 ст.)",
    "",
    None,
])
def test_no_limits_for_everyone_else(title):
    assert get_dental_day_limits(title) is None


# ── Правила условного форматирования в готовом табеле ────────────────────────

def _day_rules(tmp_path, titles):
    """{диапазон строки времени: формула} для врачей на одном стоматологическом листе.
    Врач i: строка часов 9 + 2i, строка времени 10 + 2i; апрель — столбцы C…AF."""
    docs = [TplDoc(f"{SURNAMES[i]} А.А.", title) for i, title in enumerate(titles)]
    tpl = make_template_book(str(tmp_path / "dent.xlsx"), {"Ортопедия": docs})
    out = str(tmp_path / "out.xlsx")
    auto_schedule.fill_template(tpl, [], MONTH, out, scope=SCOPE_DENTAL)
    book = load_workbook(out)
    try:
        return {str(cf.sqref): rule.formula[0]
                for cf in book["Ортопедия"].conditional_formatting
                for rule in cf.rules if rule.type == "expression"}
    finally:
        book.close()


def test_full_rate_highlights_below_minimum_and_above_maximum(tmp_path, april_2026):
    rules = _day_rules(tmp_path, ["врач-стоматолог-терапевт (1,0 ст.)"])
    assert rules == {"C10:AF10": "AND(ISNUMBER(C$9), OR(C$9<5.28, C$9>6.6))"}


def test_part_rate_highlights_only_above_maximum(tmp_path, april_2026):
    rules = _day_rules(tmp_path, ["врач-стоматолог-ортопед (0,5 ст.)"])
    assert rules == {"C10:AF10": "AND(ISNUMBER(C$9), C$9>5.27)"}


def test_each_doctor_gets_the_rule_for_their_own_rows(tmp_path, april_2026):
    rules = _day_rules(tmp_path, [
        "врач-стоматолог-ортопед (1,0 ст.)",
        "врач-стоматолог-хирург (0,75 ст.)",
        "врач-стоматолог-терапевт (1,25 ст.)",      # без правила
    ])
    assert rules == {
        "C10:AF10": "AND(ISNUMBER(C$9), OR(C$9<5.28, C$9>6.6))",
        "C12:AF12": "AND(ISNUMBER(C$11), C$11>5.27)",
    }


def test_other_dentists_have_no_rule(tmp_path, april_2026):
    assert _day_rules(tmp_path, ["врач-стоматолог-ортодонт (1,0 ст.)", "врач-стоматолог (0,5 ст.)"]) == {}


def test_rule_does_not_depend_on_the_red_green_highlight_switch(tmp_path, april_2026, monkeypatch):
    monkeypatch.setitem(april_2026, "hours_control", {"highlight_diff": False, "base_norm": 38.5, "uzd_norm": 35.0})
    rules = _day_rules(tmp_path, ["врач-стоматолог-терапевт (1,0 ст.)"])
    assert rules == {"C10:AF10": "AND(ISNUMBER(C$9), OR(C$9<5.28, C$9>6.6))"}


def test_rule_is_orange_like_other_daily_norms(tmp_path, april_2026):
    docs = [TplDoc("Альфов А.А.", "врач-стоматолог-терапевт (1,0 ст.)")]
    tpl = make_template_book(str(tmp_path / "dent.xlsx"), {"Ортопедия": docs})
    out = str(tmp_path / "out.xlsx")
    auto_schedule.fill_template(tpl, [], MONTH, out, scope=SCOPE_DENTAL)
    book = load_workbook(out)
    try:
        rules = [r for cf in book["Ортопедия"].conditional_formatting for r in cf.rules if r.type == "expression"]
        assert len(rules) == 1
        assert rules[0].dxf.fill.bgColor.rgb.endswith("FFA500")
    finally:
        book.close()


def test_regular_surgeon_keeps_the_old_daily_rule(tmp_path, april_2026):
    """Обычные нормы (хирург 6,16) не затронуты: правило стоматологов включается только по должности."""
    rules = _day_rules(tmp_path, ["Врач-хирург (1,0 ст.)"])
    assert rules == {"C10:AF10": "AND(ISNUMBER(C$9), C$9<6.16)"}
