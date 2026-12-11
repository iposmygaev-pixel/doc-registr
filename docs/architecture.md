# Архитектура

## Стек

- **Python 3.10+** и **PySide6** (Qt 6) для интерфейса.
- **SQLite** (модуль `sqlite3` из стандартной библиотеки) для хранения данных.
- **PyInstaller** собирает один файл `DocRegistry.exe`.

## Модули

| Модуль | Что делает |
|---|---|
| `docreg/status.py` | Чистые функции расчёта статуса и даты окончания. Не зависят от Qt и базы, полностью покрыты тестами |
| `docreg/storage.py` | Класс `Registry`: схема БД, документы, виды, свои поля, файлы, история, настройки, ежедневная копия базы. Класс `Doc`: запись документа и вычисляемые поля |
| `docreg/archive.py` | Архивы: `export_archive`, `read_manifest`, `import_archive`, автоматические копии (`backup_due`, `run_backup`, `prune`). Не зависит от Qt |
| `docreg/ui/common.py` | Цвета статусов, работа с датами Qt, открытие файлов системой |
| `docreg/ui/main_window.py` | `MainWindow`: список видов документов слева (`QListWidget` в `QSplitter`), таблица (`QStandardItemModel` + `QSortFilterProxyModel`), поиск, фильтр, меню столбцов, напоминание |
| `docreg/ui/doc_dialog.py` | `DocDialog`: карточка с вкладками «Документ», «Файлы», «История», блокировка, описание изменений для истории |
| `docreg/ui/settings_dialog.py` | `SettingsDialog`: общие настройки, виды документов, свои поля |
| `docreg/app.py` | Создаёт `QApplication`, открывает `Registry`, показывает главное окно |

Зависимости идут в одну сторону: `ui` → `archive` → `storage` → `status`.

## Где лежат данные

`Registry(data_dir)` ищет папку в таком порядке:
1. аргумент `data_dir`, его используют тесты;
2. переменная окружения `DOCREG_DATA`;
3. `<папка программы>/data`: рядом с `.exe`, а при запуске из исходников в корне проекта.

## Схема базы

```
settings(key PK, value)                      — настройки, в т.ч. ширина/скрытие столбцов (JSON)
doc_types(id, name UNIQUE, sort)             — виды документов
fields(id, name, kind, type_id NULL, sort)   — свои поля; type_id NULL = для всех видов
documents(id, type_id, number, sign_date, term_days NULL,
          subject, responsible, note,
          cancelled_by → documents.id, cancel_other, cancel_date,
          locked, created_at, updated_at)
custom_values(doc_id, field_id, value)       — значения своих полей
files(id, doc_id, role, orig_name, stored_path, added_at, added_by)
                                             — role: source | signed | attachment
history(id, doc_id, ts, user, action, details)
```

- Даты хранятся как текст ISO (`YYYY-MM-DD`).
- `kind` у своего поля: `text`, `number`, `date` или `check`.
- `stored_path` хранится относительно `data/`, поэтому папку можно переносить.
- Внешние ключи включены (`PRAGMA foreign_keys = ON`). При удалении документа удаляются его файлы, история и значения полей, а ссылки «отменён документом» на него обнуляются.

## Файлы

`Registry.attach()` копирует файл в `data/files/<doc_id>/` с префиксом `исходник_` или `подписан_` (у приложений префикса нет). При совпадении имён добавляет ` (2)`, ` (3)` и так далее. В карточке нового документа файлы до сохранения хранятся в списке `pending_add` и копируются только после записи документа.

## Статус

`status.compute_status()` применяет условия по порядку:
1. отменён, и дата отмены пустая или уже наступила → **Отменён**;
2. нет даты подписания → **Не подписан**;
3. нет срока → **Бессрочный**;
4. сегодня позже даты окончания → **Истёк**;
5. осталось дней не больше, чем `warn_days` → **Истекает**;
6. иначе → **Действует**.

Статус нигде не хранится, он пересчитывается при каждой загрузке списка. Поэтому сам меняется со сменой даты.

## Архивы

Архив — это zip-файл:

```
manifest.json   — {format, app_version, created_at, documents, files}
registry.db     — согласованная копия базы (sqlite3 backup API)
files/<doc_id>/ — прикреплённые файлы
```

**Восстановление** (`import_archive`):
1. Проверить архив: zip читается, есть `registry.db`, нет путей с `..` и абсолютных путей, нет посторонних файлов.
2. Распаковать во временную папку и проверить, что база открывается и в ней есть таблица `documents`.
3. Сохранить текущее состояние в `backup/before_import_docreg_….zip`. Хранятся последние 5.
4. Закрыть соединение, заменить `registry.db` и `files/`, открыть снова. Схема досоздаётся через `CREATE TABLE IF NOT EXISTS`.
5. Вернуть настройки этого компьютера из `LOCAL_SETTINGS` (папка, период, число архивов, дата последней копии).

Если ошибка случится на шагах 1–2, текущие данные не меняются.

**Автокопии:** `MainWindow.startup()` при запуске вызывает `archive.backup_due()`. Если с прошлой копии прошло `backup_every_days` дней (0 — выключено), создаётся `docreg_ГГГГ-ММ-ДД_ЧЧММСС.zip` в папке `backup_dir` (если она недоступна — в `data/backup`). Лишние архивы сверх `backup_keep` удаляются.
