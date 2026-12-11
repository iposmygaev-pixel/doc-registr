"""Запуск приложения."""
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from . import APP_NAME
from .storage import Registry
from .ui.main_window import MainWindow


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setStyle("Fusion")
    try:
        reg = Registry()
    except Exception as e:  # нет прав на запись в папку и т.п.
        QMessageBox.critical(None, APP_NAME,
                             f"Не удалось открыть базу данных:\n{e}\n\n"
                             "Убедитесь, что программа лежит в папке, куда есть права на запись.")
        return 1
    window = MainWindow(reg)
    window.show()
    QTimer.singleShot(300, window.remind)
    return app.exec()
