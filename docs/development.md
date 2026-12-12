# Разработка

## Окружение

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux/macOS
pip install -r requirements-dev.txt
```

## Запуск

```bash
python run.py
# или
pip install -e . && python -m docreg
```

Чтобы не трогать рабочую базу, укажите отдельную папку данных:

```bash
set DOCREG_DATA=C:\temp\docreg-test   # Windows
python run.py
```

## Тесты

```bash
pytest
```

- `tests/test_status.py`: расчёт статусов и сроков, включая граничные дни.
- `tests/test_formats.py`: даты, числа, сортировка номеров, пути.
- `tests/test_storage.py`: база, отмена, файлы, свои поля, ежедневная копия базы.
- `tests/test_registry_rules.py`: проверка данных, транзакции, круги отмен, пути из Windows, защита от удаления чужих файлов, поиск, фильтр, напоминание.
- `tests/test_trash.py`: корзина, восстановление, окончательное удаление и журнал, автоочистка, миграция старой базы, архивы с корзиной.
- `tests/test_file_check.py`: отсутствующие и лишние файлы, служебные файлы, перенос в `lost_files`.
- `tests/test_report.py`: листы отчёта Excel, типы ячеек, отбор документов, защита от формул, файл открыт в Excel.
- `tests/test_archive.py`: экспорт, восстановление на «другом компьютере», отказ на повреждённых и опасных архивах, откат при сбое замены, автокопии и удаление старых.
- `tests/test_ui.py`: главное окно, карточка, настройки, корзина и проверка файлов в режиме Qt `offscreen` (без показа на экране).

Дисплей не нужен. На Linux для `test_ui.py` нужны системные библиотеки Qt (`libegl1`, `libxkbcommon0`, `libfontconfig1`, `libdbus-1-3`). Если Qt не запускается, эти тесты пропускаются.

## Сборка .exe

**Автоматически.** После каждого push в `main` workflow `.github/workflows/build.yml`:
1. прогоняет тесты на Ubuntu;
2. собирает `DocRegistry.exe` на Windows (PyInstaller, `--onefile --windowed`);
3. сохраняет артефакт и публикует `DocRegistry.zip` в Releases с тегом `build-<номер>`.

Сборку можно запустить вручную: Actions → «Тесты и сборка .exe» → Run workflow.

**Локально на Windows:** запустите `build.bat`. Готовый файл появится в `dist\DocRegistry.exe`.

## Версия

Номер версии хранится в `src/docreg/__init__.py` (`__version__`) и показывается в заголовке окна. При изменениях обновляйте `CHANGELOG.md`.

## Правила

- Логика без интерфейса (`status.py`, `storage.py`) не импортирует Qt.
- Новая логика сопровождается тестом.
- Тексты интерфейса и документация на русском.
- Интерфейс консервативный и понятный: стандартный системный вид, меню и кнопки с текстом, без значков-эмодзи. Функциональность важнее оформления.
- Схему базы меняйте только с миграцией: `CREATE TABLE IF NOT EXISTS` и `ALTER TABLE ... ADD COLUMN` с проверкой наличия столбца. Пользовательские данные терять нельзя.
