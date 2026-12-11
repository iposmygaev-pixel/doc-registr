"""Точка входа для PyInstaller и запуска из исходников: python run.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

from docreg.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
