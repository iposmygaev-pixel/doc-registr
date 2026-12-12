"""Автонумерация документов по шаблону вида. Не зависит от Qt.

Шаблон — текст с подстановками:
    {N}      порядковый номер: 1, 2, … 10;
    {N:3}    порядковый номер с ведущими нулями до 3 цифр: 001, 002, … 1000;
    {ГГГГ}   год (2026), {ГГ} — две цифры года (26), {ММ} — месяц (03).
Латинские {YYYY}, {YY}, {MM} тоже понимаются.

Следующий номер = наибольший порядковый номер среди номеров этого вида, подходящих под шаблон
с тем же годом (и месяцем, если он есть в шаблоне), плюс один. Поэтому, если в шаблоне есть год,
нумерация с нового года начинается с 1.
"""
import datetime as dt
import re

_TOKEN_RE = re.compile(r"\{([^{}]*)\}")
_COUNTER_RE = re.compile(r"^[NnНн](?::([1-9]))?$")
_YEAR4 = {"ГГГГ", "YYYY", "гггг", "yyyy"}
_YEAR2 = {"ГГ", "YY", "гг", "yy"}
_MONTH = {"ММ", "MM", "мм", "mm"}

EXAMPLES = ["{N}", "П-{N}", "П-{N}/{ГГГГ}", "{ГГ}-{N:3}", "СЗ-{ММ}/{N}"]


def check_pattern(pattern):
    """Текст ошибки для пользователя или None, если шаблон годится. Пустой шаблон — без автонумерации."""
    pattern = (pattern or "").strip()
    if not pattern:
        return None
    counters = 0
    for tok in _TOKEN_RE.findall(pattern):
        if _COUNTER_RE.match(tok):
            counters += 1
        elif tok not in _YEAR4 | _YEAR2 | _MONTH:
            return f"Непонятная подстановка {{{tok}}}. Можно: {{N}}, {{N:3}}, {{ГГГГ}}, {{ГГ}}, {{ММ}}."
    if counters != 1:
        return "В шаблоне должна быть ровно одна подстановка порядкового номера {N}."
    if _TOKEN_RE.sub("", pattern).count("{") or _TOKEN_RE.sub("", pattern).count("}"):
        return "Фигурные скобки в шаблоне — только для подстановок."
    return None


def _parts(pattern, on_date):
    """Шаблон по частям: ("text", строка) или ("n", ширина)."""
    out, pos = [], 0
    for m in _TOKEN_RE.finditer(pattern):
        if m.start() > pos:
            out.append(("text", pattern[pos:m.start()]))
        tok = m.group(1)
        c = _COUNTER_RE.match(tok)
        if c:
            out.append(("n", int(c.group(1) or 0)))
        elif tok in _YEAR4:
            out.append(("text", f"{on_date:%Y}"))
        elif tok in _YEAR2:
            out.append(("text", f"{on_date:%y}"))
        else:
            out.append(("text", f"{on_date:%m}"))
        pos = m.end()
    if pos < len(pattern):
        out.append(("text", pattern[pos:]))
    return out


def render(pattern, n, on_date=None):
    on_date = on_date or dt.date.today()
    return "".join(str(n).zfill(w) if kind == "n" else w for kind, w in _parts(pattern.strip(), on_date))


def counter_of(pattern, number, on_date=None):
    """Порядковый номер из номера документа, если номер подходит под шаблон на эту дату, иначе None."""
    on_date = on_date or dt.date.today()
    rx = "".join(r"(\d+)" if kind == "n" else re.escape(w) for kind, w in _parts(pattern.strip(), on_date))
    m = re.fullmatch(rx, (number or "").strip(), re.IGNORECASE)
    return int(m.group(1)) if m else None


def next_number(pattern, numbers, on_date=None):
    """Следующий номер по шаблону с учётом уже занятых номеров. Пустой или неверный шаблон → None."""
    if not (pattern or "").strip() or check_pattern(pattern):
        return None
    used = [c for c in (counter_of(pattern, x, on_date) for x in numbers) if c is not None]
    return render(pattern, max(used, default=0) + 1, on_date)
