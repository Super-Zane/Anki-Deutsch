"""Deutsch Studio desktop add-on. Core tests can import this package without launching Qt."""
import sys

if getattr(getattr(sys.modules.get("aqt"),"mw",None),"form",None) is not None:
    from .app import install
    install()
