"""Преобразования значений: даты, числа, пути, ключи сортировки. Не зависит от Qt."""
import datetime as dt
import re


def parse_date(s):
    """Дата из строки ISO `ГГГГ-ММ-ДД`. Пустое или неверное значение → None."""
    if isinstance(s, dt.datetime):
        return s.date()
    if isinstance(s, dt.date):
        return s
    if not s or not isinstance(s, str):
        return None
    try:
        return dt.date.fromisoformat(s.strip())
    except ValueError:
        return None


def fmt_date(s):
    """Дата для показа: `ДД.ММ.ГГГГ`. Принимает строку ISO или date."""
    d = parse_date(s)
    return d.strftime("%d.%m.%Y") if d else ""


def fmt_timestamp(ts):
    """`ГГГГ-ММ-ДД ЧЧ:ММ:СС` → `ДД.ММ.ГГГГ ЧЧ:ММ`. Неизвестный формат возвращается как есть."""
    try:
        return dt.datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        return ts or ""


def format_number(value, decimals=2):
    """Число для хранения в своём поле: без лишних нулей и без экспоненты.

    1234567.89 → "1234567.89", 5.0 → "5", 0.1 → "0.1".
    """
    s = f"{float(value):.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def parse_number(s):
    """Число из текста; запятая тоже считается разделителем. Неверное значение → None."""
    if s is None:
        return None
    try:
        return float(str(s).strip().replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


_NUM_RE = re.compile(r"(\d+)")


def natural_key(text):
    """Ключ «естественной» сортировки: «П-2» раньше «П-10», регистр не важен."""
    parts = _NUM_RE.split((text or "").casefold())
    return "".join(f"{int(p):020d}" if p.isdigit() else p for p in parts)


def to_posix(rel_path):
    """Относительный путь с прямыми слэшами: одинаково читается на Windows и Mac."""
    return (rel_path or "").replace("\\", "/")
