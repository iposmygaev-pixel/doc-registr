"""Позволяет запускать программу командой `python -m docreg`."""
import sys

from .app import main

sys.exit(main())
