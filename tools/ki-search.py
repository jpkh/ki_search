#!/usr/bin/env python3
"""Launch KI-Search without PCB Editor (requires wxPython).

Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
import argparse
import importlib
import os
import pathlib
import re
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = '_ki_search_standalone'
SETTINGS_FILE = 'ki-search-options.json'


def discover_settings(documents=None):
    """Reuse the latest installed KI-Search settings, if present."""
    docs = pathlib.Path(documents or os.environ.get('USER_DOCS')
                        or pathlib.Path.home() / 'Documents')
    kicad = docs / 'KiCad'
    if kicad.is_dir():
        versions = [d for d in kicad.iterdir()
                    if d.is_dir() and re.fullmatch(r'\d+(?:\.\d+)*', d.name)]
        versions.sort(key=lambda d: tuple(map(int, d.name.split('.'))), reverse=True)
        for version in versions:
            candidate = (version / '3rdparty' / 'plugins'
                         / 'com_github_jpkh_ki-search' / SETTINGS_FILE)
            if candidate.is_file():
                return candidate
    return ROOT / 'plugins' / SETTINGS_FILE


def load_ui(settings_path, legacy_hint=None):
    """Load shared GUI modules, deliberately not the PCB plugin registration."""
    package = types.ModuleType(PACKAGE)
    package.__path__ = [str(ROOT / 'plugins')]
    sys.modules[PACKAGE] = package
    settings = importlib.import_module(PACKAGE + '.settings')
    settings.set_settings_file_override(settings_path)
    settings.set_legacy_settings_hint(legacy_hint)
    return importlib.import_module(PACKAGE + '.search')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings', type=pathlib.Path,
                        help='Use a specific KI-Search options JSON file.')
    parser.add_argument('--search', help='Optional initial search term.')
    args = parser.parse_args(argv)
    try:
        import wx
        import wx.adv
    except ImportError:
        parser.exit(1, 'wxPython is required. Use the Python bundled with KiCad '
                       'or a Python environment with wxPython installed.\n')
    ui = load_ui(args.settings,legacy_hint=discover_settings() if args.settings is None else None)
    app = wx.App(False)
    dlg = ui.SearchDialog(None)
    app.SetTopWindow(dlg)
    if args.search:
        dlg.search_ctrl.SetValue(args.search)
        wx.CallAfter(dlg.on_search, None)
    try:
        dlg.ShowModal()
    finally:
        dlg.Destroy()
    return 0


if __name__ == '__main__':
    sys.exit(main())
