"""
dental_filter.py — отсев стоматологии из СВОДНОГО графика медицинского центра.

Табель стоматологии формируется только из графика стоматологии (см. core/dental.py), а стоматологи,
записанные в сводном графике, в табель медцентра не попадают. Стоматолог опознаётся по признаку
в строках «Отделение», «Кабинет» или в пометке у фамилии
(«Иванов Иван Иванович, врач-стоматолог-терапевт (1,0 ст)»).
Слова-признаки по умолчанию: «стомат», «зубн» (стоматология, зубной врач, зубной техник).
Свой список можно задать в локальном auto_schedule_config.json, ключ "dental_markers":
    "dental_markers": ["стомат", "зубн", "ортодонт"]
"""
from typing import List, Tuple

from . import dental
from .config import CONFIG
from .models import DoctorRecord
from .utils import yo_to_ye

DEFAULT_MARKERS = ("стомат", "зубн")


def markers() -> List[str]:
    raw = CONFIG.get("dental_markers", DEFAULT_MARKERS)
    if not isinstance(raw, (list, tuple)):
        raw = DEFAULT_MARKERS
    found = [yo_to_ye(str(m)).strip().lower() for m in raw]
    return [m for m in found if m] or list(DEFAULT_MARKERS)


def is_dental_marked(record: DoctorRecord) -> bool:
    """Запись сводного графика относится к стоматологии."""
    text = yo_to_ye(f"{record.direction} {record.cabinet} {record.spec_hint}").lower()
    return any(m in text for m in markers())


def split_shared(records: List[DoctorRecord]) -> Tuple[List[DoctorRecord], List[DoctorRecord]]:
    """(медицинский центр, стоматология). Стоматологам направление принудительно
    «Стоматологическое» — по нему auto_schedule узнаёт их записи; исходные записи не меняются."""
    medical: List[DoctorRecord] = []
    dentists: List[DoctorRecord] = []
    for rec in records:
        if is_dental_marked(rec):
            dentists.append(rec.model_copy(update={"direction": dental.DENTAL_DIRECTION}))
        else:
            medical.append(rec)
    return medical, dentists
