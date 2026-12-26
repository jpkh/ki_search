"""KiCad-only registration adapter. Copyright (c) 2026 Jani Hirvinen, GPL-3.0."""

import os
import wx
import pcbnew

from .search import SearchDialog


class SearchDatabasePlugin(pcbnew.ActionPlugin):
    def __init__(self):
        super().__init__()
        self.name = "Component Search"
        self.category = "Component Management"
        self.description = "Search for components in the database"
        self.show_toolbar_button = True
        self.icon_file_name = os.path.join(os.path.dirname(__file__), 'icon.png')

    def Run(self):
        frame = wx.GetActiveWindow()
        dlg = SearchDialog(frame, board_provider=pcbnew.GetBoard)
        dlg.ShowModal()
        dlg.Destroy()
