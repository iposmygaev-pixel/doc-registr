"""Запуск приложения."""
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QTimer, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_NAME
from .storage import Registry
from .ui.main_window import MainWindow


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
    except Exception as e:  # нет прав на запись в папку и т.п.
        QMessageBox.critical(None, APP_NAME,
                             f"Не удалось открыть базу данных:\n{e}\n\n"
                             "Убедитесь, что программа лежит в папке, куда есть права на запись.")
        return 1
    window = MainWindow(reg)
    window.show()
    QTimer.singleShot(300, window.startup)
    return app.exec()
