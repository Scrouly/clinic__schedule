"""
excel_io.py — Чтение источника и запись в шаблон.
Изолирует работу с openpyxl от бизнес-логики.
100% СОВМЕСТИМОСТЬ С WPS OFFICE И MS EXCEL ЗА СЧЕТ ЗЕРКАЛЬНОЙ ЛОГИКИ СРАВНЕНИЯ.
"""

import calendar
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, List, Optional, Tuple

from openpyxl.comments import Comment
from openpyxl.formatting.formatting import ConditionalFormattingList
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import PatternFill, Alignment
from openpyxl.utils import get_column_letter
from pydantic import ValidationError

from . import norms
from .config import CONFIG
from .models import DoctorRecord, Shift
from .utils import (combine_times, calculate_total_hours, normalize_time_legacy, yo_to_ye, calculate_monthly_norm,
                    is_holiday, normalize_name, parse_time_intervals)
from .xlsx_slim import load_sheet_workbook
from .xlstyle import styles_for

logger = logging.getLogger(__name__)


# Строки, которые pandas.read_excel считал «пустыми» (его список NA по умолчанию).
# Сохранены, чтобы разбор источника вёл себя так же, как до отказа от pandas.
_NA_STRINGS = frozenset({
    "", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan", "1.#IND", "1.#QNAN",
    "<NA>", "N/A", "NA", "NULL", "NaN", "None", "n/a", "nan", "null",
})


def _clean_cell(cell) -> Any:
    """Значение ячейки для сетки: пусто и «NA-подобное» → None, целое число → int."""
    value = cell.value
    if value is None or cell.data_type == "e":
        return None
    if cell.data_type == "n":
        as_int = int(value)
        return as_int if as_int == value else float(value)
    if isinstance(value, str) and value in _NA_STRINGS:
        return None
    return value


def load_excel_with_merges(file_path: str, sheet_name: str) -> List[List[Any]]:
    """Лист как прямоугольная сетка значений (список строк), объединённые ячейки заполнены.

    Хвостовые пустые строки и столбцы отрезаются, ведущие остаются; пустые ячейки — None.
    Ошибки (#N/A…) и «NA»-подобный текст тоже превращаются в None, но размер сетки задают.

    Остальные листы книги не разбираются (см. core/xlsx_slim.py): сводный график — это 12+ листов
    по несколько мегабайт, и разбор всех ради одного занимал около 20 секунд."""
    wb = load_sheet_workbook(file_path, sheet_name)
    try:
        ws = wb[sheet_name]
        grid = []
        for row in ws.iter_rows():
            # Данными считаются ячейки до последней непустой; «NA»-текст и ошибки — данные,
            # хотя в сетку попадают как None.
            width = 0
            for idx, cell in enumerate(row, 1):
                if cell.value is not None and cell.value != "":
                    width = idx
            grid.append([_clean_cell(cell) for cell in row[:width]])
        while grid and not grid[-1]:
            grid.pop()
        n_cols = max((len(row) for row in grid), default=0)
        for row in grid:
            row.extend([None] * (n_cols - len(row)))
        n_rows = len(grid)

        for merged_cell in ws.merged_cells.ranges:
            min_col, min_row, max_col, max_row = merged_cell.bounds
            start_row, start_col = min_row - 1, min_col - 1
            if start_row >= n_rows or start_col >= n_cols:
                continue
            end_row, end_col = min(max_row, n_rows), min(max_col, n_cols)
            value = grid[start_row][start_col]
            for r in range(start_row, end_row):
                grid[r][start_col:end_col] = [value] * (end_col - start_col)
    finally:
        wb.close()
    return grid


def _detect_source_rows(grid: List[List[Any]]) -> dict:
    LABEL_KEYS = {'отделение': 'department', 'кабинет': 'cabinet', 'специалист': 'specialist', 'дата': 'header', }
    found = {}
    for i in range(min(20, len(grid))):
        cell = grid[i][0]
        if cell is None: continue
        label = str(cell).strip().lower()
        for key, role in LABEL_KEYS.items():
            if label == key:
                found[role] = i
                break
    return found


def _text(value) -> str:
    """Текст ячейки для разбора смен и часов; пустая ячейка — пустая строка."""
    return "" if value is None else str(value)


def parse_source(source_file: str, month_sheet: str, progress_cb=None) -> List[DoctorRecord]:
    def _prog(v):
        if progress_cb: progress_cb(v)

    try:
        _prog(0.05)
        grid = load_excel_with_merges(source_file, month_sheet)
        _prog(0.20)
    except Exception as e:
        logger.error(f"Ошибка загрузки листа '{month_sheet}': {e}")
        raise

    struct = _detect_source_rows(grid)
    required = ['cabinet', 'specialist', 'header']
    missing = [k for k in required if k not in struct]
    if missing:
        # Показываем подписи строк так, как они выглядят в Excel, а не внутренние ключи.
        row_labels = {'cabinet': 'Кабинет', 'specialist': 'Специалист', 'header': 'Дата'}
        names = ", ".join(f"«{row_labels[k]}»" for k in missing)
        raise ValueError(
            f"Лист '{month_sheet}': в первом столбце не найдены строки {names}. "
            f"Возможно, лист этого месяца ещё не заполнен — проверьте выбранный месяц и год."
        )

    dept_idx = struct.get('department')
    cab_idx = struct['cabinet']
    name_idx = struct['specialist']
    hdr_idx = struct['header']
    data_start_idx = hdr_idx + 1

    n_rows = len(grid)
    n_cols = len(grid[0]) if grid else 0
    department_row = grid[dept_idx] if dept_idx is not None else [None] * n_cols
    cabinet_row = grid[cab_idx]
    header_row = grid[hdr_idx]

    # Ячейки из одних пробелов считаются пустыми.
    name_row_raw = [None if isinstance(v, str) and re.search(r'^\s*$', v) else v for v in grid[name_idx]]
    name_row = list(name_row_raw)
    for ci in range(3, n_cols):
        if name_row_raw[ci] is None:
            hdr_val = str(header_row[ci]).lower().strip() if header_row[ci] is not None else ''
            if any(k in hdr_val for k in ['смен', 'опер', 'прием', 'приём', 'час']):
                prev = name_row[ci - 1]
                if prev is not None:
                    name_row[ci] = prev

    doctors_map = {}
    current_block_id = 0
    prev_raw_val = None

    for ci in range(2, n_cols):
        val = name_row[ci]
        if val is None:
            prev_raw_val = None
            continue

        s = str(val).strip()
        if not s or 'итого' in s.lower():
            prev_raw_val = None
            continue

        name = normalize_name(s)
        if not name:
            prev_raw_val = None
            continue

        if val != prev_raw_val:
            current_block_id += 1
            prev_raw_val = val

        raw_str = str(val).replace('\n', ' ').strip()
        hint_m = re.search(r'[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+(.*)$', raw_str)
        spec_hint = hint_m.group(1).strip() if hint_m else ""

        cabinet = str(cabinet_row[ci]).strip() if cabinet_row[ci] is not None and str(
            cabinet_row[ci]).strip().lower() != 'кабинет' else ''
        direction = str(department_row[ci]).strip() if department_row[ci] is not None and str(
            department_row[ci]).strip().lower() not in ('отделение', 'направление') else ''

        doc_key = (direction, cabinet, name, spec_hint, current_block_id)
        if doc_key not in doctors_map:
            doctors_map[doc_key] = {'time_cols': [], 'hours_cols': []}

        own_hdr = str(header_row[ci]).lower().strip() if header_row[ci] is not None else ''

        if any(k in own_hdr for k in ['смен', 'опер', 'прием', 'приём']):
            doctors_map[doc_key]['time_cols'].append(ci)
        elif 'час' in own_hdr:
            doctors_map[doc_key]['hours_cols'].append(ci)
        else:
            if len(doctors_map[doc_key]['time_cols']) == len(doctors_map[doc_key]['hours_cols']):
                doctors_map[doc_key]['time_cols'].append(ci)
            else:
                doctors_map[doc_key]['hours_cols'].append(ci)

    DEPT_TYPO_MAP = {'хиругическое': 'Хирургическое', 'хирургическое': 'Хирургическое',
                     'гинекологическое': 'Гинекологическое', 'консультативное': 'Консультативное',
                     'диагностическое': 'Диагностическое', 'мибс': 'МИБС'}

    records: List[DoctorRecord] = []
    for (direction, cabinet, name, spec_hint, block_id), cols in doctors_map.items():
        direction = DEPT_TYPO_MAP.get(direction.lower().strip(), direction)

        if not cols['time_cols'] and not cols['hours_cols']:
            continue

        sched = {}
        for day in range(1, 32):
            ri = data_start_idx + (day - 1)
            if ri >= n_rows: break

            hours_val = 0.0
            for h_col in cols['hours_cols']:
                if h_col < n_cols:
                    try:
                        hours_str = _text(grid[ri][h_col]).replace(',', '.').strip()
                        hours_val += float(hours_str) if hours_str and hours_str.lower() != 'nan' else 0.0
                    except ValueError:
                        pass

            daily_times = []
            for t_col in cols['time_cols']:
                if t_col < n_cols:
                    t_str = _text(grid[ri][t_col]).strip()
                    if t_str and t_str.lower() not in ['nan', '0', '-', '']:
                        daily_times.append(t_str)

            if not daily_times and hours_val == 0.0: continue

            combined_time = ""
            for t_str in daily_times:
                combined_time = t_str if not combined_time else combine_times(combined_time, t_str)

            try:
                sched[day] = Shift(time=combined_time, hours=hours_val)
            except ValidationError:
                sched[day] = Shift(time=combined_time, hours=0.0)

        records.append(DoctorRecord(name=yo_to_ye(name), direction=direction, cabinet=cabinet, spec_hint=spec_hint,
                                    schedule=sched))

    _prog(0.30)
    return records


# ── Вспомогательные функции для write_sheet_data ─────────────────────────────

def _update_sheet_headers(wb, month_str: str) -> None:
    """Обновляет строки «ГРАФИК РАБОТЫ НА …» и «на … года» на всех листах."""
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        for row_idx in range(1, 8):
            for col_idx in range(1, 4):
                cell = ws.cell(row=row_idx, column=col_idx)
                if not isinstance(cell.value, str):
                    continue
                val = cell.value
                if "ГРАФИК РАБОТЫ" in val.upper() and "НА " in val.upper():
                    cell.value = re.sub(r'(?i)(НА\s+)[А-ЯЁа-яё]+\s+\d{4}(\s*Г\.?)?', f'\\g<1>{month_str.upper()} г.',
                                        val, )
                elif "ОЗНАКОМЛЕНИ" in val.upper() or "ПРИЛОЖЕНИЕ" in val.upper():
                    cell.value = re.sub(r'(?i)(на\s+)[А-ЯЁа-яё]+\s+\d{4}(\s*года?)?', f'на {month_str.lower()} года',
                                        val, )


def _find_norm_col(ws, sheet_name: str) -> int:
    """Ищет столбец «Расчетная норма» в строках 1–15. При неудаче — фолбэк на 34."""
    for row_idx in range(1, 16):
        for cell in ws[row_idx]:
            if cell.value and "Расчетная норма" in str(cell.value):
                return cell.column
    logger.warning(f"§WARN§ Лист «{sheet_name}»: заголовок «Расчетная норма» не найден "
                   f"в строках 1–15. Используется столбец 34 по умолчанию. Проверьте шаблон.")
    return 34


def get_daily_hours_norm(title: str) -> Optional[float]:
    """Определяет БАЗОВУЮ норму часов в день для врача по его специальности
    (норма, соответствующая ставке 1,0). Ставка здесь не учитывается —
    это делает отдельно get_rate_from_title(); итоговая формула подсветки
    (недоработка / переработка) строится в _fill_doctor_role в зависимости от ставки.

    Специальности с нормой:
    - УЗД: 5,6 часа/день
    - ОЛО (ЛОР): 6,16 часа/день
    - Гинеколог: 6,16 часа/день
    - Хирург: 6,16 часа/день
    - Травматолог-ортопед: 6,16 часа/день

    Стоматологи сюда не попадают: их нормы задаёт get_dental_day_limits().

    Возвращает None, если специальность не в списке выше.
    """
    if not title or not isinstance(title, str):
        return None

    title_lower = title.lower()

    # Стоматологи (врач-стоматолог-хирург / -ортопед) и зубные фельдшеры работают по своей
    # норме: слова «хирург» и «ортопед» в их должности не должны включать нормы хирургов
    # и травматологов-ортопедов.
    if 'стоматолог' in title_lower or 'зубной' in title_lower:
        return None

    if any(kw in title_lower for kw in ['узи', 'ультразвуков']):
        return 5.6
    elif re.search(r'(?<![а-яё])(лор|оториноларинголог)', title_lower):
        return 6.16
    elif any(kw in title_lower for kw in ['гинеколог', 'гинекология']):
        return 6.16
    elif 'хирург' in title_lower:
        return 6.16
    elif any(kw in title_lower for kw in ['ортопед', 'травматолог']):
        return 6.16

    return None


# Дневные нормы стоматологов-терапевтов, -ортопедов и -хирургов (часов за день).
# У остальных стоматологов ограничений нет: сколько стоит часов, столько и можно.
DENTAL_FULL_MIN = 5.28      # ставка 1,0: не менее
DENTAL_FULL_MAX = 6.6       # ставка 1,0: не более
DENTAL_PART_MAX = 5.27      # ставка меньше 1,0: не более

_DENTAL_MARK_RE = re.compile(r'(?<![а-яё])стоматолог')
_DENTAL_SPECIALTY_RE = re.compile(r'(?<![а-яё])(терапевт|ортопед|хирург)')


def get_dental_day_limits(title: str) -> Optional[Tuple[Optional[float], float]]:
    """Дневные границы часов (минимум, максимум) для стоматолога-терапевта, -ортопеда, -хирурга.

    • ставка 1,0           → (DENTAL_FULL_MIN, DENTAL_FULL_MAX);
    • ставка меньше 1,0    → (None, DENTAL_PART_MAX), нижней границы нет;
    • ставка больше 1,0 или не указана, другая специальность или не стоматолог → None (правила нет).
    """
    if not title or not isinstance(title, str):
        return None
    low = title.lower().replace('ё', 'е')
    if not (_DENTAL_MARK_RE.search(low) and _DENTAL_SPECIALTY_RE.search(low)):
        return None

    rate = norms.rate_from_title(title)
    if rate is None:
        return None
    if abs(rate - 1.0) < 1e-9:
        return DENTAL_FULL_MIN, DENTAL_FULL_MAX
    if rate < 1.0:
        return None, DENTAL_PART_MAX
    return None


def get_rate_from_title(title: str) -> Optional[str]:
    """Определяет ставку врача по тексту должности: '1.0', '0.75', '0.5', '0.25'.
    Возвращает None, если ставка не распознана (в этом случае подсветка нормы
    часов не применяется вовсе — не с чем сравнивать порог)."""
    if not title or not isinstance(title, str):
        return None

    fraction = norms.rate_from_title(title)
    return {1.0: '1.0', 0.75: '0.75', 0.5: '0.5', 0.25: '0.25'}.get(fraction)


def _find_hours_total_col(ws, day_row_num: int) -> int:
    """Динамически находит столбец общего количества фактически отработанных часов."""
    for col in range(1, ws.max_column + 1):
        # Сканируем три смежные строки заголовков (например, 7, 8 и 9)
        for delta in range(3):
            val = str(ws.cell(row=day_row_num + delta, column=col).value or "").lower()
            if "час" in val:  # покрывает «часы», «часов», «час»
                if "норма" not in val:
                    return col
    return 36  # Безопасный фолбэк


def _day_type(year_num: int, month_num: int, day: int, transfers_work: list, transfers_rest: list):
    """Возвращает (is_hol, is_weekend) для конкретного дня с учётом переносов."""
    is_hol = is_holiday(day, month_num, year_num)
    is_weekend = (calendar.weekday(year_num, month_num, day) >= 5 or [year_num, month_num,
                                                                      day] in transfers_rest) and not is_hol
    if [year_num, month_num, day] in transfers_work:
        is_hol = is_weekend = False
    return is_hol, is_weekend


def _paint_day_header(ws, day_row_num: int, days_in_month: int, get_col, year_num: int, month_num: int,
                      transfers_work: list, transfers_rest: list, pink_fill, gray_fill) -> None:
    header_alignment = Alignment(horizontal='center', vertical='center')

    for day in range(1, 32):
        col = get_col(day)
        if not col:
            continue

        cell = ws.cell(row=day_row_num, column=col)

        if day <= days_in_month:
            cell.value = day
            cell.alignment = header_alignment

            is_hol, is_weekend = _day_type(year_num, month_num, day, transfers_work, transfers_rest)
            if is_hol:
                cell.fill = pink_fill
            elif is_weekend:
                cell.fill = gray_fill
        else:
            cell.value = None


# ─── ИЗМЕНЕНИЕ В excel_io.py ───────────────────────────────────────────────

@dataclass(frozen=True)
class FillContext:
    """Всё, что одинаково для каждого врача книги: календарь, нормы и заливки."""
    year: int
    month: int
    days_in_month: int
    transfers_work: list
    transfers_rest: list
    base_norm: float
    uzd_norm: float
    highlight_enabled: bool
    pink_fill: PatternFill
    gray_fill: PatternFill
    clear_fill: PatternFill
    mismatch_fill: PatternFill
    light_gray_fill: PatternFill
    red_fill: PatternFill
    green_fill: PatternFill
    fit_alignment: Alignment


@dataclass(frozen=True)
class SheetLayout:
    """Раскладка одного листа: где какой день и столбцы итогов."""
    get_col: Callable[[int], Optional[int]]
    norm_col: int
    hours_total_col: Optional[int]


_NIGHT_RANGES = (
    (0, 360),       # 00:00 - 06:00
    (1320, 1440),   # 22:00 - 24:00
    (1440, 1800),   # 24:00 - 30:00 (для переходящих смен)
)


def _night_hours(time_str: str):
    """Ночные часы (22:00–06:00) в строке времени смены: int, float или None, если их нет."""
    total_night_minutes = 0
    for start, end in parse_time_intervals(str(time_str)):
        for n_start, n_end in _NIGHT_RANGES:
            overlap_start = max(start, n_start)
            overlap_end = min(end, n_end)
            if overlap_start < overlap_end:
                total_night_minutes += (overlap_end - overlap_start)
    if total_night_minutes <= 0:
        return None
    night_hours = total_night_minutes / 60.0
    return int(night_hours) if night_hours.is_integer() else night_hours


def _add_norm_vs_hours_rules(ws, ctx: FillContext, layout: SheetLayout, data_r: int, norm_col: int) -> None:
    """Подсветка ячейки нормы: красная, если норма < часов, зелёная, если норма > часов."""
    norm_col_letter = get_column_letter(norm_col)
    h_col_letter = get_column_letter(layout.hours_total_col) if layout.hours_total_col else None
    if not (norm_col_letter and h_col_letter):
        return
    norm_range = f"{norm_col_letter}{data_r}:{norm_col_letter}{data_r}"

    # Знак "=" НЕ нужен в формулах CellIsRule для WPS! Только ссылка на ячейку
    rule_over = CellIsRule(operator='lessThan', formula=[f'${h_col_letter}${data_r}'], fill=ctx.red_fill)
    rule_under = CellIsRule(operator='greaterThan', formula=[f'${h_col_letter}${data_r}'], fill=ctx.green_fill)

    ws.conditional_formatting.add(norm_range, rule_over)
    ws.conditional_formatting.add(norm_range, rule_under)


def _add_daily_hours_rule(ws, ctx: FillContext, title: str, data_r: int, time_r: int) -> None:
    """Оранжевая подсветка часов по дневной норме специальности.

    Не зависит от highlight_enabled — работает всегда, если для должности задана дневная норма
    и распознана ставка.

    Стоматологи-терапевты, -ортопеды, -хирурги (get_dental_day_limits):
      ставка 1,0       → подсвечиваем часы < 5,28 и часы > 6,6;
      ставка < 1,0     → подсвечиваем часы > 5,27;
      ставка > 1,0     → правила нет.
    Остальные стоматологи — без ограничений.

    Остальные специальности (get_daily_hours_norm):
    Ставка 1,0  → подсвечиваем НЕДОРАБОТКУ: часы < норма (как раньше).
    Ставка 0,25 / 0,5 / 0,75 → логика другая: используем ту же норму (как для 1,0),
    но подсвечиваем ПЕРЕРАБОТКУ — случай, когда врач на неполной ставке фактически
    отработал почти как на полной. Порог — (норма - 0.1), подсветка при hours > порог."""
    if not (data_r and time_r):
        return

    hours_col_start = 3
    hours_col_end = min(33, hours_col_start + ctx.days_in_month - 1)
    hours_range_start = get_column_letter(hours_col_start)
    hours_range_end = get_column_letter(hours_col_end)

    # Целевой диапазон заливки — строка времени (time_r)
    time_range = f"{hours_range_start}{time_r}:{hours_range_end}{time_r}"
    cell_ref = f'{hours_range_start}${data_r}'

    dental_limits = get_dental_day_limits(title)
    if dental_limits is not None:
        low, high = dental_limits
        conditions = []
        if low is not None:
            conditions.append(f'{cell_ref}<{low}')
        conditions.append(f'{cell_ref}>{high}')
        check = conditions[0] if len(conditions) == 1 else f'OR({", ".join(conditions)})'
        formula = f'AND(ISNUMBER({cell_ref}), {check})'
    else:
        daily_norm = get_daily_hours_norm(title)
        rate = get_rate_from_title(title)
        if not (daily_norm and rate):
            return

        # ISNUMBER отсекает текст (В, П, О, Б) и предотвращает ошибки при парсинге пустых ячеек.
        if rate == '1.0':
            formula = f'AND(ISNUMBER({cell_ref}), {cell_ref}<{daily_norm})'
        else:
            threshold = round(daily_norm - 0.01, 2)
            formula = f'AND(ISNUMBER({cell_ref}), {cell_ref}>{threshold})'

    orange_hex = "FFA500"
    orange_fill = PatternFill(start_color=orange_hex, end_color=orange_hex, fill_type="solid")

    ws.conditional_formatting.add(time_range, FormulaRule(formula=[formula], fill=orange_fill))


def _fill_doctor_role(ws, role: dict, has_records: bool, ctx: FillContext, layout: SheetLayout) -> None:
    """Записывает расписание одного врача, включая ночные часы, и накладывает стили."""
    styles = styles_for(ws.parent)       # индексы стилей книги считаются один раз (см. core/xlstyle.py)
    sched = role['assigned_schedule']
    data_r = role['data_r']
    time_r = role['time_r']
    night_r = role.get('night_r')  # Извлекаем строку ночных часов для МИБС
    title = role.get('title', '')
    norm_name = role.get('norm_name', '')
    get_col = layout.get_col

    total_hours = 0.0
    has_time_written = False
    row_has_multiple_shifts = False

    for day in range(1, ctx.days_in_month + 1):
        col = get_col(day)
        if col is None:
            continue

        dc = ws.cell(row=data_r, column=col)
        tc = ws.cell(row=time_r, column=col)
        nc = ws.cell(row=night_r, column=col) if night_r else None

        is_hol, is_weekend = _day_type(ctx.year, ctx.month, day, ctx.transfers_work, ctx.transfers_rest)

        current_fill = ctx.pink_fill if is_hol else (ctx.gray_fill if is_weekend else ctx.clear_fill)
        styles.apply(dc, fill=current_fill, alignment=ctx.fit_alignment)
        styles.apply(tc, fill=current_fill, alignment=ctx.fit_alignment)

        if nc:
            styles.apply(nc, fill=current_fill, alignment=ctx.fit_alignment)

        if has_records:
            add = sched.get(day, Shift())
            special = CONFIG["special_codes"].get((add.time or "").lower())

            if add.hours > 0:
                dc.value = add.hours
                time_str = normalize_time_legacy(add.time) if add.time else None
                tc.value = time_str
                total_hours += add.hours

                if tc.value and str(tc.value).strip():
                    has_time_written = True
                    if '/' in str(time_str) or '\\' in str(time_str):
                        row_has_multiple_shifts = True

                # ─── АВТОМАТИЧЕСКИЙ ПОДЧЕТ НОЧНЫХ ЧАСОВ (22:00 - 06:00) ───
                if nc:
                    nc.value = _night_hours(time_str) if time_str else None

                if time_str:
                    calc_h = calculate_total_hours(str(time_str))
                    if abs(calc_h - add.hours) > 0.04:
                        styles.apply(dc, fill=ctx.mismatch_fill)
                        diff = round(calc_h - add.hours, 2)
                        logger.warning(f"§WARN§ Расхождение ч/время — {norm_name}, "
                                       f"день {day:02d}: в графике {add.hours} ч., "
                                       f"по времени ({time_str}) = {calc_h} ч. "
                                       f"(разница {diff:+.2f} ч.)")
                        dc.comment = Comment(f"Расхождение!\nВ графике: {add.hours} ч.\n"
                                             f"По времени ({time_str}): {calc_h} ч.\n"
                                             f"Разница: {diff:+.2f} ч.", "Система", )
                        dc.comment.width = 240
                        dc.comment.height = 80
            elif special and special != 'В':
                dc.value, tc.value = special, None
                if nc: nc.value = None
            else:
                dc.value, tc.value = ('П' if is_hol else 'В'), None
                if nc: nc.value = None
        else:
            dc.value = tc.value = None
            if nc: nc.value = None

    if has_time_written:
        if row_has_multiple_shifts:
            ws.row_dimensions[time_r].height = 45.0
        else:
            ws.row_dimensions[time_r].height = 22.5

    # Дни за концом месяца — светло-серые и пустые
    for day in range(ctx.days_in_month + 1, 32):
        col = get_col(day)
        if col:
            for row in ((data_r, time_r, night_r) if night_r else (data_r, time_r)):
                cell = ws.cell(row=row, column=col)
                styles.apply(cell, fill=ctx.light_gray_fill)
                cell.value = None

    calculated_norm = calculate_monthly_norm(title, ctx.base_norm, ctx.uzd_norm, ctx.year, ctx.month)
    ws.cell(row=data_r, column=layout.norm_col).value = calculated_norm

    if ctx.highlight_enabled:
        _add_norm_vs_hours_rules(ws, ctx, layout, data_r, layout.norm_col)
    _add_daily_hours_rule(ws, ctx, title, data_r, time_r)


# ── Оркестратор ───────────────────────────────────────────────────────────────

def write_sheet_data(wb, sheets, sheet_configs, template_docs, doctor_found_map, month_num, year_num, days_in_month,
                     pink_fill, gray_fill, clear_fill, month_str=""):
    """Физическая запись готовых данных обратно на листы Excel."""

    if month_str:
        _update_sheet_headers(wb, month_str)

    hours_ctrl = CONFIG.get("hours_control", {})
    colors = CONFIG.get("excel_colors", {})

    def solid(hex_color: str) -> PatternFill:
        return PatternFill(start_color=hex_color, end_color=hex_color, fill_type="solid")

    ctx = FillContext(
        year=year_num, month=month_num, days_in_month=days_in_month,
        transfers_work=CONFIG.get("transfers_work_days", []),
        transfers_rest=CONFIG.get("transfers_rest_days", []),
        base_norm=hours_ctrl.get("base_norm", 38.5),
        uzd_norm=hours_ctrl.get("uzd_norm", 35.0),
        highlight_enabled=hours_ctrl.get("highlight_diff", True),
        pink_fill=pink_fill, gray_fill=gray_fill, clear_fill=clear_fill,
        mismatch_fill=solid("FFFF0000"),
        light_gray_fill=solid("FFD9D9D9"),
        red_fill=solid(colors.get("overwork_red", "FFC7CE").replace("#", "")),
        green_fill=solid(colors.get("underwork_green", "C6EFCE").replace("#", "")),
        fit_alignment=Alignment(horizontal='center', vertical='center', wrap_text=True),
    )

    for sheet_name in sheets:
        ws = wb[sheet_name]

        # Сброс старых правил шаблона
        ws.conditional_formatting = ConditionalFormattingList()

        config = sheet_configs.get(sheet_name)
        if not config:
            continue

        day_row_num = config['day_row_num']
        day_col_map = config['day_col_map']

        def get_col(d, _map=day_col_map):
            if d in _map: return _map[d]
            if 1 in _map: return _map[1] + (d - 1)
            return None

        norm_col = _find_norm_col(ws, sheet_name)

        # Находим hours_total_col точно так же, как в рабочем файле сравнения
        hours_total_col = _find_hours_total_col(ws, day_row_num)

        layout = SheetLayout(get_col=get_col, norm_col=norm_col, hours_total_col=hours_total_col)

        _paint_day_header(ws, day_row_num, days_in_month, get_col, year_num, month_num, ctx.transfers_work,
                          ctx.transfers_rest, pink_fill, gray_fill)

        for norm_name, roles in template_docs.items():
            has_records = doctor_found_map.get(norm_name, False)
            for role in roles:
                if role['sheet'] != sheet_name:
                    continue
                role['norm_name'] = norm_name
                _fill_doctor_role(ws, role, has_records, ctx, layout)
