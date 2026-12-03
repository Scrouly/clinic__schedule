"""
dental_split.py — разбивка смен одного врача по нескольким строкам табеля.

Врач не может работать больше чем на одну ставку в одной строке. Если в графике он записан,
например, на 1,25 ставки, а в табеле у него две строки (1,0 и 0,25), смены нужно разложить
по этим строкам. Модуль чистый: не знает ни про Excel, ни про сопоставление имён — получает
смены по дням и список строк («слотов») с их ставкой и дневными границами часов.

Порядок разбивки (все расчёты — в сотых долях часа, без ошибок float):
 1. Целые дни раздаются по строкам: самые большие дни — строке с большей ставкой, самые
    маленькие — строке с меньшей. Строке выделяется доля месяца, пропорциональная её ставке.
 2. Дни, не влезающие в дневные границы строки, чинятся: лишнее переносится в другую строку
    того же дня (и смена делится по времени), слишком короткий день дополняется или
    целиком отдаётся другой строке.
 3. Месячные итоги подтягиваются к доле ставки, пока это возможно в границах дня.
Сумма часов врача никогда не меняется. Если уложиться в границы нельзя (например, 12 часов
в день при максимуме 6,6 + 5,27), день остаётся как есть и попадает в SplitResult.problems.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .models import Shift
from .utils import format_intervals, parse_time_intervals

_NO_LIMIT = 10 ** 9


@dataclass(frozen=True)
class Slot:
    """Строка табеля: ставка и границы часов за день (None — границы нет)."""
    rate: float
    low: Optional[float] = None     # минимум часов в день, когда врач в этот день работает
    high: Optional[float] = None    # максимум часов в день


@dataclass
class SplitResult:
    parts: List[Dict[int, Shift]]                    # расписание каждой строки, в порядке слотов
    problems: List[Tuple[int, int, float]] = field(default_factory=list)   # (день, номер слота, часы)


def _h100(value) -> int:
    return int(round(float(value) * 100))


class _Splitter:
    def __init__(self, slots: Sequence[Slot], work: Dict[int, int]):
        self.n = len(slots)
        self.work = work
        self.lo = [_h100(s.low) if s.low else 1 for s in slots]
        self.hi = [_h100(s.high) if s.high is not None else _NO_LIMIT for s in slots]
        self.order = sorted(range(self.n), key=lambda i: (-slots[i].rate, i))     # большая ставка — первой
        total, rate_sum = sum(work.values()), sum(s.rate for s in slots)
        self.targets = [total * s.rate / rate_sum for s in slots]
        self.cells: List[Dict[int, int]] = [{} for _ in slots]

    # ── вспомогательное ──────────────────────────────────────────────────────

    def total(self, i: int) -> int:
        return sum(self.cells[i].values())

    def valid(self, i: int, value: int) -> bool:
        return value == 0 or self.lo[i] <= value <= self.hi[i]

    def allowed(self, day: int, src: int, dst: int) -> List[Tuple[int, int]]:
        """Сколько можно перенести из src в dst в этот день, чтобы обе строки остались в границах:
        интервалы (мин, макс) в сотых часа. Отдать день целиком можно, даже если остаток
        был бы ниже минимума."""
        s, t = self.cells[src].get(day, 0), self.cells[dst].get(day, 0)
        if s == 0:
            return []
        b_lo, b_hi = max(1, self.lo[dst] - t), self.hi[dst] - t
        lo = max(1, s - self.hi[src], b_lo)
        hi = min(s - self.lo[src], b_hi)
        out = []
        if lo <= hi:
            out.append((lo, hi))
        if b_lo <= s <= b_hi and not (lo <= s <= hi):
            out.append((s, s))
        return out

    def move(self, day: int, src: int, dst: int, amount: int) -> None:
        left = self.cells[src][day] - amount
        if left:
            self.cells[src][day] = left
        else:
            del self.cells[src][day]
        self.cells[dst][day] = self.cells[dst].get(day, 0) + amount

    def nearest(self, day: int, src: int, dst: int, wanted: int, limit: Optional[int] = None) -> int:
        """Допустимый перенос, ближайший к wanted (0 — переносить нечего)."""
        best = 0
        for lo, hi in self.allowed(day, src, dst):
            if limit is not None:
                hi = min(hi, limit)
            if lo > hi:
                continue
            amount = min(max(wanted, lo), hi)
            if not best or abs(amount - wanted) < abs(best - wanted):
                best = amount
        return best

    # ── шаг 1: целые дни, большие — большей ставке ───────────────────────────

    def assign(self) -> None:
        days = deque(sorted(self.work, key=lambda d: (-self.work[d], d)))
        for pos, i in enumerate(self.order):
            last = pos == self.n - 1
            acc = 0
            while days and (last or acc < self.targets[i]):
                hours = self.work[days[0]]
                if not last and acc and acc + hours - self.targets[i] > self.targets[i] - acc:
                    break                       # лишний день уведёт дальше от доли, чем её нехватка
                day = days.popleft()
                self.cells[i][day] = hours
                acc += hours

    # ── шаг 2: границы дня ───────────────────────────────────────────────────

    def repair(self) -> None:
        for day in sorted(self.work):
            for i in range(self.n):
                value = self.cells[i].get(day, 0)
                if self.valid(i, value):
                    continue
                if value > self.hi[i]:
                    self._push_out(day, i, value - self.hi[i])
                else:
                    self._fix_short(day, i)

    def _push_out(self, day: int, i: int, excess: int) -> None:
        for j in self.order:
            if j == i:
                continue
            amount = self.nearest(day, i, j, excess)
            if amount:
                self.move(day, i, j, amount)
                return

    def _fix_short(self, day: int, i: int) -> None:
        value = self.cells[i][day]
        options = []
        for rank, j in enumerate(self.order):
            if j == i:
                continue
            pull = self.nearest(day, j, i, self.lo[i] - value)      # дополнить из другой строки
            if pull:
                options.append((pull, 0, rank, j))
            give = self.nearest(day, i, j, value)                   # отдать день целиком
            if give:
                options.append((give, 1, rank, j))
        if not options:
            return
        amount, kind, _, j = min(options)
        if kind == 0:
            self.move(day, j, i, amount)
        else:
            self.move(day, i, j, amount)

    # ── шаг 3: месячные итоги ────────────────────────────────────────────────

    def balance(self) -> None:
        for _ in range(self.n * 4):
            dev = [self.total(i) - self.targets[i] for i in range(self.n)]
            src = max(range(self.n), key=lambda i: dev[i])
            dst = min(range(self.n), key=lambda i: dev[i])
            remaining = int(min(dev[src], -dev[dst]))
            if remaining < 1 or not self._transfer(src, dst, remaining):
                return

    def _transfer(self, src: int, dst: int, remaining: int) -> int:
        """Переносит до remaining из src в dst, понемногу по всем подходящим дням (ровно, без
        одного «рваного» дня). Возвращает, сколько перенесено."""
        moved = 0
        while remaining > 0:
            days = [d for d in sorted(self.work) if self.allowed(d, src, dst)]
            if not days:
                break
            per_day = max(1, remaining // len(days))
            progress = False
            for day in days:
                amount = self.nearest(day, src, dst, min(per_day, remaining), limit=remaining)
                if amount:
                    self.move(day, src, dst, amount)
                    remaining -= amount
                    moved += amount
                    progress = True
                if remaining <= 0:
                    break
            if not progress:
                break
        return moved

    def problems(self) -> List[Tuple[int, int, float]]:
        return [(day, i, value / 100)
                for i in range(self.n) for day, value in sorted(self.cells[i].items())
                if not self.valid(i, value)]


def _split_time(time_str: str, amounts: Sequence[int], total: int) -> List[str]:
    """Делит время смены между строками (amounts — сотые часа, первая строка получает начало дня).
    Время, которое не разобрать, достаётся всем строкам как есть."""
    n = len(amounts)
    intervals = parse_time_intervals(time_str or "")
    if not intervals:
        return [time_str or ""] * n
    span = sum(end - start for start, end in intervals)
    if abs(span - total * 0.6) <= 2:                    # время совпадает с часами — режем по часам
        minutes = [round(a * 0.6) for a in amounts]
    else:                                               # не совпадает — режем пропорционально
        minutes = [round(span * a / total) for a in amounts]
    minutes[-1] = max(0, span - sum(minutes[:-1]))

    pieces: List[List[Tuple[int, int]]] = [[] for _ in range(n)]
    k = 0
    for start, end in intervals:
        while start < end:
            while k < n and minutes[k] <= 0:
                k += 1
            if k >= n:
                break
            take = min(end - start, minutes[k])
            pieces[k].append((start, start + take))
            start += take
            minutes[k] -= take
    return [format_intervals(p) if p else "" for p in pieces]


def split_schedule(days: Dict[int, Shift], slots: Sequence[Slot]) -> SplitResult:
    """Раскладывает смены врача по строкам. days — объединённое расписание врача (день → смена)."""
    work = {d: _h100(s.hours) for d, s in days.items() if _h100(s.hours) > 0}
    parts: List[Dict[int, Shift]] = [
        {d: s.model_copy() for d, s in days.items() if d not in work}      # «вых», «учеба» — всем строкам
        for _ in slots
    ]
    if not work:
        return SplitResult(parts)

    sp = _Splitter(slots, work)
    sp.assign()
    sp.repair()
    sp.balance()

    for day in sorted(work):
        holders = [i for i in sp.order if day in sp.cells[i]]
        amounts = [sp.cells[i][day] for i in holders]
        original = days[day]
        if len(holders) == 1:
            parts[holders[0]][day] = Shift(time=original.time, hours=original.hours)
            continue
        times = _split_time(original.time, amounts, work[day])
        for i, amount, time_str in zip(holders, amounts, times):
            parts[i][day] = Shift(time=time_str, hours=amount / 100)
    return SplitResult(parts, sp.problems())
