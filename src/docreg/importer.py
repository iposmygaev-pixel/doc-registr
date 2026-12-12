"""Загрузка документов из таблицы Excel (.xlsx) или CSV. Не зависит от Qt.

Порядок работы:
1. read_table(path) — листы файла и их строки;
2. find_header_row(rows) и guess_mapping(headers, fields) — какая строка заголовков
   и какой столбец в какое поле реестра (пользователь может поправить);
3. prepare(reg, rows, header_row, mapping, ...) — проверка строк: что будет загружено и что пропущено;
4. reg.import_documents(plan.items, source) — запись одной транзакцией.
"""
import calendar
import csv
import datetime as dt
import os
import re
import zipfile
from dataclasses import dataclass, field

from .formats import format_number, parse_number
from .storage import MAX_TERM_DAYS, field_options

SKIP = ""
CUSTOM_PREFIX = "custom:"

# Поля реестра, в которые можно загрузить столбец
TARGETS = {
    "type": "Вид документа",
    "number": "Номер",
    "sign_date": "Дата подписания",
    "term_days": "Срок действия, дн.",
    "end_date": "Действует до",
    "subject": "Краткое содержание",
    "responsible": "Ответственный",
    "note": "Примечание",
    "cancel_other": "Отменён (каким документом)",
    "cancel_date": "Дата отмены",
}

# Заголовки столбцов, которые распознаются автоматически (после приведения: нижний регистр, ё → е,
# без знаков препинания)
SYNONYMS = {
    "type": ["вид", "вид документа", "тип", "тип документа", "вид док"],
    "number": ["номер", "№", "номер документа", "рег номер", "регистрационный номер", "№ документа",
               "n", "no", "номер док"],
    "sign_date": ["дата подписания", "дата", "дата документа", "дата регистрации", "подписан",
                  "дата заключения", "от"],
    "term_days": ["срок дн", "срок", "срок действия", "срок действия дн", "срок дней", "срок в днях"],
    "end_date": ["действует до", "срок до", "дата окончания", "окончание", "истекает",
                 "действителен до", "дата окончания срока", "окончание срока", "срок действия до"],
    "subject": ["краткое содержание", "содержание", "тема", "наименование", "предмет", "описание",
                "заголовок", "о чем", "название"],
    "responsible": ["ответственный", "исполнитель", "отв", "ответственное лицо"],
    "note": ["примечание", "примечания", "комментарий", "заметки"],
    "cancel_other": ["отменен документом", "отменен", "кем отменен", "отменяющий документ"],
    "cancel_date": ["дата отмены"],
}

TRUE_WORDS = {"да", "yes", "y", "1", "true", "истина", "x", "х", "+", "v", "✓", "есть"}
FALSE_WORDS = {"нет", "no", "n", "0", "false", "ложь", "-", "—"}
PERMANENT_WORDS = {"бессрочно", "бессрочный", "бессрочная", "без срока", "постоянно", "-", "—"}

MAX_HEADER_SEARCH = 15


class ImportFileError(Exception):
    """Файл не прочитать. Текст можно показывать пользователю."""


@dataclass
class Table:
    sheets: dict            # имя листа → список строк (каждая — список значений)

    @property
    def names(self):
        return list(self.sheets)


@dataclass
class Problem:
    row: int                # номер строки в файле (с 1), 0 — к файлу в целом
    text: str
    skipped: bool           # строка не будет загружена

    def __str__(self):
        where = f"Строка {self.row}: " if self.row else ""
        return where + self.text + (" — строка пропущена." if self.skipped else "")


@dataclass
class Plan:
    items: list = field(default_factory=list)       # для Registry.import_documents
    problems: list = field(default_factory=list)
    new_types: list = field(default_factory=list)   # виды, которые будут созданы

    @property
    def skipped(self):
        return len({p.row for p in self.problems if p.skipped})

    @property
    def warnings(self):
        return [p for p in self.problems if not p.skipped]


# ---------------------------------------------------------------- чтение файла
def read_table(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".csv", ".txt"):
        return Table({os.path.basename(path): _read_csv(path)})
    if ext == ".xls":
        raise ImportFileError("Старый формат .xls не поддерживается. Откройте файл в Excel и сохраните "
                              "как «Книга Excel (*.xlsx)».")
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    try:
        wb = load_workbook(path, read_only=True, data_only=True)
    except FileNotFoundError:
        raise ImportFileError(f"Файл не найден:\n{path}") from None
    except PermissionError:
        raise ImportFileError("Файл не открыть: возможно, он открыт в другой программе.") from None
    except (InvalidFileException, zipfile.BadZipFile, OSError, KeyError, ValueError) as e:
        raise ImportFileError(f"Это не книга Excel или файл повреждён ({e}).") from None
    try:
        sheets = {}
        for ws in wb.worksheets:
            sheets[ws.title] = _trim([list(r) for r in ws.iter_rows(values_only=True)])
    finally:
        wb.close()
    return Table(sheets)


def _read_csv(path):
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise ImportFileError(f"Файл не открыть: {e}") from None
    for enc in ("utf-8-sig", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:   # pragma: no cover - cp1251 декодирует любые байты
        raise ImportFileError("Не удалось определить кодировку файла.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
    except csv.Error:
        dialect = _Semicolon
    return _trim([list(r) for r in csv.reader(text.splitlines(), dialect)])


class _Semicolon(csv.excel):
    delimiter = ";"


def _empty(v):
    return v is None or (isinstance(v, str) and not v.strip())


def _trim(rows):
    """Убирает пустые строки в конце и пустые столбцы справа."""
    while rows and all(_empty(v) for v in rows[-1]):
        rows.pop()
    width = max((max((i + 1 for i, v in enumerate(r) if not _empty(v)), default=0) for r in rows), default=0)
    return [(r + [None] * width)[:width] for r in rows]


# ---------------------------------------------------------------- заголовки и сопоставление
def norm_header(text):
    s = str(text or "").casefold().replace("ё", "е")
    s = re.sub(r"[^\w№ ]+", " ", s)
    return " ".join(s.split())


_SYN = {norm_header(w): key for key, words in SYNONYMS.items() for w in words}


def guess_target(header, fields=()):
    """Поле реестра для заголовка столбца или SKIP. fields — свои поля реестра (строки с id, name)."""
    h = norm_header(header)
    if not h:
        return SKIP
    for f in fields:
        if norm_header(f["name"]) == h:
            return f"{CUSTOM_PREFIX}{f['id']}"
    return _SYN.get(h, SKIP)


def guess_mapping(headers, fields=()):
    """Сопоставление столбцов полям. Каждое поле — не больше одного столбца (первый подходящий)."""
    used, out = set(), []
    for h in headers:
        t = guess_target(h, fields)
        if t and t in used:
            t = SKIP
        used.add(t)
        out.append(t)
    return out


def find_header_row(rows, fields=()):
    """Номер (с 0) строки заголовков: первая из первых строк, где узнаются хотя бы два столбца;
    иначе первая строка, где заполнено хотя бы два значения."""
    head = rows[:MAX_HEADER_SEARCH]
    for i, r in enumerate(head):
        if sum(1 for t in guess_mapping(r, fields) if t) >= 2:
            return i
    for i, r in enumerate(head):
        if sum(1 for v in r if not _empty(v)) >= 2:
            return i
    return 0


def column_letter(i):
    s, i = "", i + 1
    while i:
        i, rem = divmod(i - 1, 26)
        s = chr(65 + rem) + s
    return s


# ---------------------------------------------------------------- значения
EXCEL_EPOCH = dt.date(1899, 12, 30)
EXCEL_SERIAL_MIN = (dt.date(1910, 1, 1) - EXCEL_EPOCH).days
EXCEL_SERIAL_MAX = (dt.date(2200, 12, 31) - EXCEL_EPOCH).days
_DATE_RE = re.compile(r"^(\d{1,2})[./\-](\d{1,2})[./\-](\d{2}|\d{4})$")
_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")


def to_date(v):
    """Дата из ячейки: дата Excel, число-дата Excel, «ДД.ММ.ГГГГ», «ДД.ММ.ГГ», «ГГГГ-ММ-ДД», «ДД/ММ/ГГГГ».
    Пусто → None; не дата → ValueError."""
    if _empty(v):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        # число — дата Excel (дней с 30.12.1899); маленькие и огромные числа датой не считаются
        if EXCEL_SERIAL_MIN <= v <= EXCEL_SERIAL_MAX:
            return EXCEL_EPOCH + dt.timedelta(days=int(v))
        raise ValueError
    s = str(v).strip()
    s = re.sub(r"\s*(г\.?|года)$", "", s)          # «01.02.2026 г.»
    s = s.split(" ")[0].split("T")[0]                # время отбрасывается
    m = _ISO_RE.match(s)
    if m:
        y, mo, d = map(int, m.groups())
        return dt.date(y, mo, d)
    m = _DATE_RE.match(s)
    if m:
        d, mo, y = m.groups()
        y = int(y)
        if y < 100:
            y += 2000 if y < 70 else 1900
        return dt.date(y, int(mo), int(d))
    raise ValueError


def add_months(d, months):
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


_TERM_RE = re.compile(r"^(\d+(?:[.,]\d+)?)\s*(д|дн|дня|дней|день|мес|месяц|месяца|месяцев|г|год|года|лет)?\.?$")


def to_term(v, sign_date):
    """Срок в днях: число, «30 дней», «6 месяцев», «1 год», «бессрочно».
    Возвращает (дни или None, бессрочно ли). Месяцы и годы считаются по календарю от даты подписания."""
    if _empty(v):
        return None, False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if v != int(v):
            raise ValueError
        return int(v), False
    s = str(v).strip().casefold()
    if s in PERMANENT_WORDS:
        return None, True
    m = _TERM_RE.match(s)
    if not m:
        raise ValueError
    n, unit = float(m.group(1).replace(",", ".")), (m.group(2) or "д")
    if unit.startswith("д"):
        if n != int(n):
            raise ValueError
        return int(n), False
    months = n * 12 if unit[0] in "гл" else n
    if months != int(months):
        raise ValueError
    if sign_date is None:
        raise LookupError
    return (add_months(sign_date, int(months)) - sign_date).days, False


def to_text(v):
    if _empty(v):
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    if isinstance(v, (dt.datetime, dt.date)):
        return to_date(v).strftime("%d.%m.%Y")
    return str(v).strip()


def custom_value(kind, v, options=()):
    """Значение своего поля для хранения и признак, удалось ли привести к типу поля.

    Для поля «Список» значение приводится к написанию варианта (без учёта регистра);
    значение не из списка сохраняется как есть с признаком False."""
    if _empty(v):
        return "", True
    if kind == "list":
        text = to_text(v)
        hit = next((o for o in options if o.casefold() == text.casefold()), None)
        return (hit, True) if hit else (text, False)
    if kind == "number":
        num = v if isinstance(v, (int, float)) and not isinstance(v, bool) else parse_number(
            str(v).replace("\xa0", ""))
        return (format_number(num), True) if num is not None else (to_text(v), False)
    if kind == "date":
        try:
            return to_date(v).isoformat(), True
        except ValueError:
            return to_text(v), False
    if kind == "check":
        if isinstance(v, bool):
            return ("1" if v else ""), True
        s = to_text(v).casefold()
        if s in TRUE_WORDS:
            return "1", True
        if s in FALSE_WORDS:
            return "", True
        return "", False
    return to_text(v), True


# ---------------------------------------------------------------- проверка строк
class _SkipRow(Exception):
    """Строка не будет загружена; текст — причина."""


class _Context:
    """Всё, что нужно для проверки строк одного листа."""

    def __init__(self, reg, mapping, default_type_id, create_types, skip_duplicates):
        self.col = {t: i for i, t in enumerate(mapping) if t}
        self.types = {t["name"].casefold(): t for t in reg.types()}
        self.default = next((t for t in self.types.values() if t["id"] == default_type_id), None)
        self.fields = {f["id"]: f for f in reg.fields(all_types=True)}
        self.create_types = create_types
        self.skip_duplicates = skip_duplicates
        self.existing = {(d.type_name.casefold(), d.number.strip().casefold()) for d in reg.documents()}
        self.loaded = {}        # (вид, номер) → строка файла, уже отобранная для загрузки
        self.new_types = {}     # вид в нижнем регистре → как он записан в файле

    def cell(self, row, key):
        i = self.col.get(key)
        return row[i] if i is not None and i < len(row) else None


def prepare(reg, rows, header_row, mapping, default_type_id=None, create_types=True,
            skip_duplicates=True):
    """Проверяет строки ниже строки заголовков. Возвращает Plan.

    rows — строки листа; header_row — номер строки заголовков (с 0);
    mapping — поле реестра для каждого столбца (ключ TARGETS, "custom:<id>" или SKIP).
    """
    plan = Plan()
    ctx = _Context(reg, mapping, default_type_id, create_types, skip_duplicates)
    if "number" not in ctx.col:
        plan.problems.append(Problem(0, "Не выбран столбец с номером документа.", False))
        return plan
    if "type" not in ctx.col and ctx.default is None:
        plan.problems.append(Problem(0, "Выберите столбец с видом документа или вид по умолчанию.", False))
        return plan
    for idx in range(header_row + 1, len(rows)):
        row, row_no = rows[idx], idx + 1
        if all(_empty(v) for v in row):
            continue
        warnings = []
        try:
            item = _prepare_row(ctx, row, row_no, warnings)
        except _SkipRow as e:
            plan.problems += [Problem(row_no, w, False) for w in warnings]
            plan.problems.append(Problem(row_no, str(e), True))
            continue
        plan.problems += [Problem(row_no, w, False) for w in warnings]
        plan.items.append(item)
    plan.new_types = sorted({it["values"]["type_name"] for it in plan.items
                             if it["values"]["type_name"].casefold() in ctx.new_types}, key=str.casefold)
    return plan


def _prepare_row(ctx, row, row_no, warnings):
    """Документ из строки файла для Registry.import_documents. Замечания добавляет в warnings;
    если строку загружать нельзя, бросает _SkipRow."""
    number = to_text(ctx.cell(row, "number"))
    if not number:
        raise _SkipRow("нет номера документа")
    type_row, type_name = _row_type(ctx, row)
    _check_duplicate(ctx, type_name, number, warnings)
    sign, end, cancel = (_row_date(ctx, row, k) for k in ("sign_date", "end_date", "cancel_date"))
    term = _row_term(ctx, row, sign, end, warnings)
    values = {
        "type_name": type_name, "type_id": None, "number": number,
        "sign_date": sign.isoformat() if sign else None, "term_days": term,
        "subject": to_text(ctx.cell(row, "subject")), "responsible": to_text(ctx.cell(row, "responsible")),
        "note": to_text(ctx.cell(row, "note")), "cancelled_by": None,
        "cancel_other": to_text(ctx.cell(row, "cancel_other")),
        "cancel_date": cancel.isoformat() if cancel else None,
    }
    if values["cancel_date"] and not values["cancel_other"]:
        values["cancel_other"] = "отменён"
    custom = _row_custom(ctx, row, type_row, type_name, warnings)
    ctx.loaded.setdefault((type_name.casefold(), number.casefold()), row_no)
    return {"values": values, "custom": custom, "row": row_no}


def _row_type(ctx, row):
    """(строка вида из реестра или None для нового вида, название вида)."""
    text = to_text(ctx.cell(row, "type"))
    if not text:
        if ctx.default is None:
            raise _SkipRow("не указан вид документа")
        return ctx.default, ctx.default["name"]
    t = ctx.types.get(text.casefold())
    if t is not None:
        return t, t["name"]
    if not ctx.create_types:
        raise _SkipRow(f"нет вида документа «{text}»")
    return None, ctx.new_types.setdefault(text.casefold(), text)


def _check_duplicate(ctx, type_name, number, warnings):
    key = (type_name.casefold(), number.casefold())
    if key in ctx.loaded:
        problem = f"номер {number} уже встречался в строке {ctx.loaded[key]}"
    elif key in ctx.existing:
        problem = f"{type_name} № {number} уже есть в реестре"
    else:
        return
    if ctx.skip_duplicates:
        raise _SkipRow(problem)
    warnings.append(problem + ", будет добавлен ещё один")


def _row_date(ctx, row, key):
    try:
        return to_date(ctx.cell(row, key))
    except ValueError:
        raise _SkipRow(f"не дата в столбце «{TARGETS[key]}»: {to_text(ctx.cell(row, key))}") from None


def _row_term(ctx, row, sign, end, warnings):
    """Срок в днях или None (бессрочно): из столбца срока, иначе из «Действует до»."""
    raw = ctx.cell(row, "term_days")
    try:
        term, permanent = to_term(raw, sign)
    except LookupError:
        raise _SkipRow("срок в месяцах или годах, но нет даты подписания") from None
    except ValueError:
        raise _SkipRow(f"непонятный срок действия: {to_text(raw)}") from None
    if term is None and not permanent and end:
        if sign is None:
            warnings.append("указано «Действует до», но нет даты подписания: срок не рассчитать")
        else:
            term = (end - sign).days
            if term < 1:
                raise _SkipRow("дата окончания раньше даты подписания или совпадает с ней")
    if term is not None and not 1 <= term <= MAX_TERM_DAYS:
        raise _SkipRow(f"срок действия должен быть от 1 до {MAX_TERM_DAYS} дней: {term}")
    return term


def _row_custom(ctx, row, type_row, type_name, warnings):
    """Значения своих полей {field_id: значение}. Поле другого вида не заполняется."""
    out = {}
    for target, i in ctx.col.items():
        if not target.startswith(CUSTOM_PREFIX):
            continue
        f = ctx.fields.get(int(target[len(CUSTOM_PREFIX):]))
        raw = row[i] if i < len(row) else None
        if f is None or _empty(raw):
            continue
        if f["type_id"] is not None and (type_row is None or f["type_id"] != type_row["id"]):
            warnings.append(f"поле «{f['name']}» не относится к виду «{type_name}», значение не загружено")
            continue
        val, good = custom_value(f["kind"], raw, field_options(f))
        if not good:
            if f["kind"] == "list":
                warnings.append(f"«{f['name']}»: значения «{val}» нет в списке вариантов, записано как есть")
            elif val:
                warnings.append(f"«{f['name']}»: значение «{to_text(raw)}» записано как текст")
            else:
                warnings.append(f"«{f['name']}»: непонятное значение «{to_text(raw)}», поле не заполнено")
        if val:
            out[f["id"]] = val
    return out


# ---------------------------------------------------------------- шаблон
TEMPLATE_COLS = ["type", "number", "sign_date", "term_days", "end_date", "subject", "responsible", "note"]


def write_template(reg, path):
    """Пустая таблица с заголовками, которые программа узнаёт сама, и лист с пояснениями."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Документы"
    titles = [TARGETS[k] for k in TEMPLATE_COLS] + [f["name"] for f in reg.fields(all_types=True)]
    titles[TEMPLATE_COLS.index("term_days")] = "Срок, дн."
    bold, fill = Font(bold=True), PatternFill("solid", fgColor="DDE6F0")
    for i, t in enumerate(titles, start=1):
        c = ws.cell(row=1, column=i, value=t)
        c.font, c.fill = bold, fill
        c.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[column_letter(i - 1)].width = 40 if t == TARGETS["subject"] else 18
    ws.freeze_panes = "A2"

    h = wb.create_sheet("Пояснения")
    h.column_dimensions["A"].width = 26
    h.column_dimensions["B"].width = 90
    notes = [
        ("Столбец", "Что писать"),
        (TARGETS["type"], "Вид документа, например «Приказ». Если такого вида нет, программа его создаст. "
                          "Можно оставить пустым и выбрать вид при загрузке."),
        (TARGETS["number"], "Обязательно."),
        (TARGETS["sign_date"], "Дата в формате ДД.ММ.ГГГГ или дата Excel. Пусто — документ не подписан."),
        ("Срок, дн.", "Число дней, «6 месяцев», «1 год» или «бессрочно». Пусто — бессрочно, "
                      "если не заполнено «Действует до»."),
        (TARGETS["end_date"], "Можно указать вместо срока: срок посчитается от даты подписания."),
        ("Свои поля", "Числа, даты; для полей «Да/Нет» — «да» или «нет»; "
                      "для полей «Список» — один из вариантов."),
        ("", "Лишние столбцы можно оставить: при загрузке для каждого столбца выбирается поле реестра."),
    ]
    for r, (a, b) in enumerate(notes, start=1):
        h.cell(row=r, column=1, value=a).font = bold if r == 1 or a else Font()
        h.cell(row=r, column=2, value=b).alignment = Alignment(wrap_text=True, vertical="top")
    try:
        wb.save(path)
    except PermissionError:
        raise ImportFileError("Файл не записать: возможно, он открыт в Excel.") from None
    except OSError as e:
        raise ImportFileError(f"Файл не записать: {e}") from None
