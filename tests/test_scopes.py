"""Табели медицинского центра и стоматологии формируются независимо друг от друга;
сравнение работает для обоих.

Фамилии в тестах вымышленные: реальные ФИО в репозиторий не попадают."""
import pytest
from openpyxl import load_workbook

from core import auto_schedule, compare_schedules, dental
from core.auto_schedule import SCOPE_ALL, SCOPE_DENTAL, SCOPE_MEDICAL
from core.models import DoctorRecord, Shift
from tests.builders import SrcDoc, TplDoc, make_source_book, make_template_book

MONTH = "апрель 2026"
DAY1 = 3                                   # день 1 — столбец C
DOC_ROW = 9                                # первая строка врача в make_template_book
SHIFT = {1: Shift(time="09:00-15:00", hours=6.0)}

IVANOV = TplDoc("Иванов И.И.", "Врач-терапевт (1,0 ст.)")
TESTOV = TplDoc("Тестов А.В.", "врач-стоматолог-ортопед (1,0 ст.)")


def med_record():
    return DoctorRecord(name="Иванов И.И.", direction="Консультативное", cabinet="101",
                        spec_hint=", врач-терапевт (1,0 ст)", schedule=dict(SHIFT))


def dental_record():
    return DoctorRecord(name="Тестов А.В.", direction=dental.DENTAL_DIRECTION, cabinet="25 каб",
                        spec_hint=", врач-стоматолог-ортопед (1,0 ст)", schedule=dict(SHIFT))


def add_ack(path, title):
    book = load_workbook(path)
    book.create_sheet(title)["A1"] = "ПРИЛОЖЕНИЕ. С графиком работы на март 2026 года ознакомлены:"
    book.save(path)


def report_text(book):
    ws = book["Отчет_по_ошибкам"]
    return " ".join(str(c.value) for row in ws.iter_rows() for c in row if c.value)


@pytest.fixture
def combined_template(tmp_path):
    """Шаблон, где есть и медицинский лист, и стоматологический (прежний «общий» вид)."""
    path = make_template_book(str(tmp_path / "tpl.xlsx"),
                              {"Терапия": [IVANOV], "Стоматологическое": [TESTOV]})
    add_ack(path, "Ознакомление СО (стоматология)")
    return path


def fill(tpl, records, tmp_path, scope):
    out = str(tmp_path / f"out_{scope}.xlsx")
    auto_schedule.fill_template(tpl, records, MONTH, out, scope=scope)
    return load_workbook(out)


# ── медицинский центр ────────────────────────────────────────────────────────

def test_medical_scope_ignores_and_removes_dental(combined_template, tmp_path, april_2026):
    wb = fill(combined_template, [med_record(), dental_record()], tmp_path, SCOPE_MEDICAL)
    assert wb.sheetnames == ["Терапия", "Ознакомление", "Отчет_по_ошибкам"]
    ws = wb["Терапия"]
    assert (ws.cell(DOC_ROW, DAY1).value, ws.cell(DOC_ROW + 1, DAY1).value) == (6, "09:00-15:00")
    text = report_text(wb)
    assert "Тестов" not in text                    # стоматолог не попал ни в «не найдены», ни в «вне шаблона»


def test_medical_scope_works_without_any_dental_data(combined_template, tmp_path, april_2026):
    wb = fill(combined_template, [med_record()], tmp_path, SCOPE_MEDICAL)
    assert "Стоматологическое" not in wb.sheetnames


def test_medical_scope_fails_clearly_on_a_dental_only_template(tmp_path, april_2026):
    tpl = make_template_book(str(tmp_path / "d.xlsx"), {"Стоматологическое": [TESTOV]})
    with pytest.raises(ValueError, match="нет листов медицинского центра"):
        auto_schedule.fill_template(tpl, [med_record()], MONTH, str(tmp_path / "o.xlsx"), scope=SCOPE_MEDICAL)
    assert not (tmp_path / "o.xlsx").exists()


# ── стоматология ─────────────────────────────────────────────────────────────

def test_dental_scope_fills_a_dedicated_template_whatever_its_sheets_are_called(tmp_path, april_2026):
    tpl = make_template_book(str(tmp_path / "d.xlsx"), {"Ортопедия": [TESTOV]})     # без «Стомат» в названии
    wb = fill(tpl, [dental_record(), med_record()], tmp_path, SCOPE_DENTAL)
    ws = wb["Ортопедия"]
    assert (ws.cell(DOC_ROW, DAY1).value, ws.cell(DOC_ROW + 1, DAY1).value) == (6, "09:00-15:00")
    text = report_text(wb) if "Отчет_по_ошибкам" in wb.sheetnames else ""
    assert "Иванов" not in text                    # врач медцентра в стоматологическом табеле не упоминается


def test_dental_scope_does_not_touch_medical_names_in_a_dental_template(tmp_path, april_2026):
    tpl = make_template_book(str(tmp_path / "d.xlsx"), {"Ортопедия": [TESTOV]})
    wb = fill(tpl, [dental_record()], tmp_path, SCOPE_DENTAL)
    assert wb.sheetnames[0] == "Ортопедия"
    assert wb["Ортопедия"]["A1"].value == "ГРАФИК РАБОТЫ НА АПРЕЛЬ 2026 г."


def test_dental_scope_with_a_combined_template_keeps_dental_sheets_only(combined_template, tmp_path, april_2026):
    """Если по ошибке выбран «общий» шаблон, стоматология заполняется независимо от медицины."""
    wb = fill(combined_template, [dental_record()], tmp_path, SCOPE_DENTAL)
    assert wb["Стоматологическое"].cell(DOC_ROW, DAY1).value == 6


def test_dental_scope_fails_clearly_on_a_template_without_day_tables(tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    book.active["A1"] = "пусто"
    path = str(tmp_path / "x.xlsx")
    book.save(path)
    with pytest.raises(ValueError, match="не найдено ни одного листа"):
        auto_schedule.fill_template(path, [], MONTH, str(tmp_path / "o.xlsx"), scope=SCOPE_DENTAL)


# ── прежнее поведение ────────────────────────────────────────────────────────

def test_default_scope_is_unchanged_combined_mode(combined_template, tmp_path, april_2026):
    wb = fill(combined_template, [med_record(), dental_record()], tmp_path, SCOPE_ALL)
    assert wb["Терапия"].cell(DOC_ROW, DAY1).value == 6
    assert wb["Стоматологическое"].cell(DOC_ROW, DAY1).value == 6
    assert "Ознакомление СО (стоматология)" in wb.sheetnames


def test_scope_argument_defaults_to_all():
    import inspect
    assert inspect.signature(auto_schedule.fill_template).parameters["scope"].default == SCOPE_ALL


# ── общий график: медцентр и стоматология берутся из одного файла ────────────

def shared_source(tmp_path, extra_docs=()):
    """Один общий график: терапевт, хирург и стоматолог (в «Консультативном» отделении, как у людей)."""
    docs = [
        SrcDoc("Иванов Иван Иванович", ", врач-терапевт (1,0 ст)", "Консультативное", "101",
               [{1: ("09:00-17:00", 8)}]),
        SrcDoc("Петров Пётр Петрович", ", врач-хирург (1,0 ст)", "Хирургическое", "205",
               [{1: ("09:00-12:00", 3)}]),
        SrcDoc("Тестов Тест Тестович", ", врач-стоматолог-ортопед (1,0 ст)", "Консультативное", "25",
               [{1: ("09:00-15:00", 6)}]),
        *extra_docs,
    ]
    return make_source_book(str(tmp_path / "shared.xlsx"), docs)


def test_shared_graph_is_split_between_medical_and_dental(tmp_path):
    src = shared_source(tmp_path)
    med = auto_schedule.parse_records(SCOPE_MEDICAL, src, "Апрель 2026")
    den = auto_schedule.parse_records(SCOPE_DENTAL, src, "Апрель 2026")
    assert [r.name for r in med] == ["Иванов И.И.", "Петров П.П."]          # стоматолога в медцентре нет
    assert [r.name for r in den] == ["Тестов Т.Т."]                        # а в стоматологии — только он
    assert den[0].direction == dental.DENTAL_DIRECTION and dental.is_dental_record(den[0])


def test_each_tabel_is_filled_from_the_same_graph_independently(tmp_path, april_2026):
    src = shared_source(tmp_path)
    med_tpl = make_template_book(str(tmp_path / "med.xlsx"), {"Терапия": [TplDoc("Иванов И.И.", "Врач-терапевт (1,0 ст.)")]})
    den_tpl = make_template_book(str(tmp_path / "den.xlsx"), {"Ортопедия": [TplDoc("Тестов Т.Т.", "врач-стоматолог-ортопед (1,0 ст.)")]})

    med_wb = fill(med_tpl, auto_schedule.parse_records(SCOPE_MEDICAL, src, "Апрель 2026"), tmp_path, SCOPE_MEDICAL)
    den_wb = fill(den_tpl, auto_schedule.parse_records(SCOPE_DENTAL, src, "Апрель 2026"), tmp_path, SCOPE_DENTAL)

    assert (med_wb["Терапия"].cell(DOC_ROW, DAY1).value, med_wb["Терапия"].cell(DOC_ROW + 1, DAY1).value) == (8, "09:00-17:00")
    assert (den_wb["Ортопедия"].cell(DOC_ROW, DAY1).value, den_wb["Ортопедия"].cell(DOC_ROW + 1, DAY1).value) == (6, "09:00-15:00")
    # у каждого табеля в отчёте только свои врачи
    assert "Тестов" not in report_text(med_wb) and "Петров" in report_text(med_wb)      # хирург — «вне шаблона» медцентра
    assert "Иванов" not in report_text(den_wb) and "Петров" not in report_text(den_wb)


def test_dental_marker_is_found_in_department_cabinet_or_hint(tmp_path):
    docs = [
        SrcDoc("Альфов Альф Альфович", ", врач-терапевт (1,0 ст)", "Стоматологическое", "1", [{1: ("09:00-10:00", 1)}]),
        SrcDoc("Бетов Бет Бетович", ", врач-терапевт (1,0 ст)", "Консультативное", "Стоматология, 2 этаж", [{1: ("09:00-10:00", 1)}]),
        SrcDoc("Гаммов Гамм Гаммович", ", зубной врач (1,0 ст)", "Консультативное", "3", [{1: ("09:00-10:00", 1)}]),
    ]
    src = make_source_book(str(tmp_path / "s.xlsx"), docs)
    assert [r.name for r in auto_schedule.parse_records(SCOPE_DENTAL, src, "Апрель 2026")] == \
        ["Альфов А.А.", "Бетов Б.Б.", "Гаммов Г.Г."]
    assert auto_schedule.parse_records(SCOPE_MEDICAL, src, "Апрель 2026") == []


def test_dental_markers_can_be_changed_in_the_config(tmp_path, monkeypatch):
    from core import utils
    docs = [SrcDoc("Альфов Альф Альфович", ", врач-ортодонт (1,0 ст)", "Консультативное", "1", [{1: ("09:00-10:00", 1)}])]
    src = make_source_book(str(tmp_path / "s.xlsx"), docs)
    assert auto_schedule.parse_records(SCOPE_DENTAL, src, "Апрель 2026") == []
    monkeypatch.setitem(utils.CONFIG, "dental_markers", ["ортодонт"])
    assert [r.name for r in auto_schedule.parse_records(SCOPE_DENTAL, src, "Апрель 2026")] == ["Альфов А.А."]


def test_no_dentists_in_the_graph_is_reported_in_the_log(tmp_path, caplog):
    import logging
    src = make_source_book(str(tmp_path / "s.xlsx"), [
        SrcDoc("Иванов Иван Иванович", ", врач-терапевт (1,0 ст)", "Консультативное", "101", [{1: ("09:00-17:00", 8)}])])
    with caplog.at_level(logging.WARNING, logger="core.auto_schedule"):
        assert auto_schedule.parse_records(SCOPE_DENTAL, src, "Апрель 2026") == []
    assert any("не найдено врачей-стоматологов" in r.getMessage() for r in caplog.records)


def test_separate_dental_graph_is_still_supported(tmp_path, monkeypatch):
    """Если у стоматологии всё же отдельный файл — читается он, общий график не нужен."""
    calls = []
    monkeypatch.setattr(auto_schedule.dental, "parse_dental_source",
                        lambda src, month, cb=None: calls.append((src, month)) or ["из-отдельного-файла"])
    assert auto_schedule.parse_records(SCOPE_DENTAL, "общий.xlsx", "Апрель 2026", dental_file="стом.xlsx") == ["из-отдельного-файла"]
    assert calls == [("стом.xlsx", "Апрель 2026")]


# ── сравнение работает для обоих табелей ────────────────────────────────────

def _compare_pair(tmp_path, sheet, doc):
    def book(name, shifts):
        d = TplDoc(doc.name, doc.title, shifts)
        return make_template_book(str(tmp_path / name), {sheet: [d]}, header="ГРАФИК РАБОТЫ НА АПРЕЛЬ 2026 г.")

    auto = book("auto.xlsx", {1: ("09:00-15:00", 6), 2: ("09:00-15:00", 6)})
    manual = book("manual.xlsx", {1: ("09:00-15:00", 6), 2: ("09:00-14:00", 5)})
    return auto, manual


@pytest.mark.parametrize("sheet,doc", [("Терапия", IVANOV), ("Стоматологическое", TESTOV)])
def test_compare_works_for_medical_and_dental_tabels(tmp_path, sheet, doc):
    auto, manual = _compare_pair(tmp_path, sheet, doc)
    result = compare_schedules.compare(auto, manual)
    assert result.diffs == 2                       # день 2: и время, и часы
    book = load_workbook(result.path)
    assert book.sheetnames == [sheet]
    names = [c.value for c in book[sheet]["A"] if c.value]
    assert f"{doc.name} (АВТО)" in names and f"{doc.name} (РУЧНОЙ)" in names


def test_compare_of_two_independent_tabels_keeps_them_separate(tmp_path):
    """Отчёты медицины и стоматологии не смешиваются: у каждого своё имя файла."""
    med_dir, dent_dir = tmp_path / "med", tmp_path / "dent"
    med_dir.mkdir()
    dent_dir.mkdir()
    m_auto, m_manual = _compare_pair(med_dir, "Терапия", IVANOV)
    d_auto, d_manual = _compare_pair(dent_dir, "Стоматологическое", TESTOV)
    m = compare_schedules.compare(m_auto, m_manual)
    d = compare_schedules.compare(d_auto, d_manual)
    assert m.path != d.path
    assert load_workbook(m.path).sheetnames == ["Терапия"]
    assert load_workbook(d.path).sheetnames == ["Стоматологическое"]
