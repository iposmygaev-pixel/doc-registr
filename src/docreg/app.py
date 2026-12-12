"""Запуск приложения."""
import datetime as dt
import os
import sys
import traceback

from PySide6.QtCore import QLibraryInfo, QLocale, QTimer, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_NAME, __version__
from .storage import Registry, RegistryError
from .ui.main_window import MainWindow

ERROR_LOG = "error.log"


def install_excepthook(data_dir):
    """Непредвиденные ошибки записываются в data/error.log и показываются окном.

    В собранном .exe нет консоли, без этого ошибка в обработчике кнопки пропадала бы бесследно.
    """
    log_path = os.path.join(data_dir, ERROR_LOG)

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"--- {dt.datetime.now():%Y-%m-%d %H:%M:%S}, версия {__version__}\n{text}\n")
        except OSError:
            pass
        if sys.stderr is not None:
            sys.stderr.write(text)
        if QApplication.instance() is not None:
            QMessageBox.critical(None, APP_NAME,
                                 f"Произошла непредвиденная ошибка:\n{exc}\n\n"
                                 f"Подробности записаны в файл:\n{log_path}")

    sys.excepthook = hook
    return hook


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    # Русские подписи стандартных кнопок и окон Qt («Отмена», «Да», «Нет», окно выбора файла)
    QLocale.setDefault(QLocale(QLocale.Russian, QLocale.Russia))
    translator = QTranslator(app)
    if translator.load("qtbase_ru", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)
    try:
        reg = Registry()
    except RegistryError as e:  # база от более новой версии программы
        QMessageBox.critical(None, APP_NAME, str(e))
        return 1
    except Exception as e:  # нет прав на запись в папку и т.п.
        QMessageBox.critical(None, APP_NAME,
                             f"Не удалось открыть базу данных:\n{e}\n\n"
                             "Убедитесь, что программа лежит в папке, куда есть права на запись.")
        return 1
    install_excepthook(reg.data_dir)
    window = MainWindow(reg)
    window.show()
    QTimer.singleShot(300, window.startup)
    try:
        return app.exec()
    finally:
        reg.close()
