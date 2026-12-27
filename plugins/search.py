##########################################################
#
# Script: search.py
# Author: Jani Hirvinen (jpkh)
# Contact: jphelirc@gmail.com
# Repository: https://github.com/jpkh/ki_search
#
# Copyright (c) 2026 Jani Hirvinen
# License: GPL-3.0 - see the LICENSE file
#
# Description: Main search dialog and ActionPlugin for KI-Search.
#
##########################################################

import os
import threading
import traceback
import wx
import wx.adv
import webbrowser

from .config import COLUMNS, plugin_version, LOCATION_EMPTY
from .settings import load_options, save_options, SettingsDialog, database_path
from .importer import (get_db_stats, ensure_schema, ImportDialog,
                       set_component_location, get_locations, split_component_lot)
from .qrscan_dialog import ScanQRDialog
from .log_util import log_message
from .inventory_backend import RemoteInventory, search as inventory_search
from .part_metadata import identity, set_footprint, key as part_key
from .footprint_picker import FootprintPicker
from .inventory_query import structured, filter_rows, SYMBOLS
from .report_sort import ReportSort
from .offline_cache import refresh as refresh_cache, filter_snapshot
from .footprint_aliases import display_footprint_id, read_aliases, set_alias


class EditLocationDialog(wx.Dialog):
    """Small picker for a component's storage location (id-based)."""

    CLEAR_LABEL = '(clear location)'

    def __init__(self, parent, current_location_id, locations):
        super().__init__(parent, title="Edit Location")
        self._ids = [self.CLEAR_LABEL] + [str(loc_id) for loc_id, _c, _n, _d in locations]
        choices = [self.CLEAR_LABEL] + [
            "{} — {}".format(code, name) if name else code
            for _id, code, name, _disabled in locations]

        vbox = wx.BoxSizer(wx.VERTICAL)
        vbox.Add(wx.StaticText(self, label="Storage location:"),
                 flag=wx.ALL, border=10)
        self.choice = wx.Choice(self, choices=choices)
        index = 0
        if current_location_id:
            try:
                index = self._ids.index(str(current_location_id))
            except ValueError:
                index = 0
        self.choice.SetSelection(index)
        vbox.Add(self.choice, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)

        btns = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        vbox.Add(btns, flag=wx.ALIGN_RIGHT | wx.ALL, border=10)

        self.SetSizer(vbox)
        self.Fit()
        self.SetMinSize(self.GetSize())
        self.Centre(wx.BOTH)

    def get_location(self):
        """Return the chosen location id, or None for the clear option."""
        selection = self.choice.GetSelection()
        raw = self._ids[selection]
        return None if raw == self.CLEAR_LABEL else int(raw)


class SearchDialog(wx.Dialog):
    # Fixed SELECT order; displayed columns are a subset chosen in settings
    DB_COLUMN_ORDER = [c[0] for c in COLUMNS]

    # Quick-insert buttons shown after the search box
    INSERT_SYMBOLS = SYMBOLS

    def __init__(self, parent, board_provider=None):
        self.board_provider = board_provider
        title = "Search Components  Ki-Search V{}".format(plugin_version)
        super().__init__(parent, title=title, size=(1400, 440))
        self.options = load_options()
        self._remote_epoch = 0
        self._remote_writable = False
        self._remote_import_qr=False
        self._remote_states = {}
        self._remote_known = []
        self._remote_busy = False
        self._cache_busy = False
        self._cache_snapshot = None
        self._cache_result = None
        self._cache_online = False
        self._active_query = ""
        self._cache_refresh_pending = False
        self._footprint_aliases = {}
        # Last used storage location; offers a one-click "Add to <code>"
        # entry in the row context menu. Persisted across sessions.
        self._last_location_id = self.options.get('last_location') or None

        panel = wx.Panel(self)
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Row 1: search + actions
        hbox1 = wx.BoxSizer(wx.HORIZONTAL)
        self.search_ctrl = wx.TextCtrl(panel, size=(400, -1), style=wx.TE_PROCESS_ENTER)
        self.search_ctrl.SetToolTip(
            "Exact values and packages: 0R 0402, 100nF 0603. Wildcards: * and ?")
        self.search_btn = wx.Button(panel, label="Search")
        self.import_btn = wx.Button(panel, label="Import CSV…")
        self.scanqr_btn = wx.Button(panel, label="Scan QR…")
        self.settings_btn = wx.Button(panel, label="Settings…")
        hbox1.Add(wx.StaticText(panel, label="Search: "),
                  flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        hbox1.Add(self.search_ctrl,
                  flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        hbox1.Add(wx.StaticText(panel, label="Add:"),
                  flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=2)
        for symbol in self.INSERT_SYMBOLS:
            btn = wx.Button(panel, label=symbol, size=(30, -1))
            btn.SetToolTip("Insert {} at the cursor".format(symbol))
            btn.Bind(wx.EVT_BUTTON,
                     lambda evt, s=symbol: self.on_insert_symbol(s))
            hbox1.Add(btn,
                      flag=wx.ALIGN_CENTER_VERTICAL | wx.LEFT, border=2)
        hbox1.Add(self.search_btn,
                  flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        hbox1.Add(self.import_btn,
                  flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        hbox1.Add(self.scanqr_btn,
                  flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        self.bom_btn = wx.Button(panel, label="BOM")
        self.bom_btn.SetToolTip("Review fitted parts on the current PCB and compare them against inventory.")
        hbox1.Add(self.bom_btn, flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        self.bom_btn.Show(board_provider is not None)
        hbox1.Add(self.settings_btn, flag=wx.ALIGN_CENTER_VERTICAL, border=5)
        vbox.Add(hbox1, flag=wx.EXPAND | wx.ALL, border=10)

        # Row 2: results
        self.result_list = wx.ListCtrl(panel, style=wx.LC_REPORT)
        self.result_sort=ReportSort()
        self._rebuild_columns()
        vbox.Add(self.result_list, proportion=1, flag=wx.EXPAND | wx.ALL, border=10)

        # Row 3: info line (left) + version/copyright (right-aligned)
        self.info_label = wx.StaticText(panel, label="")
        hbox_info = wx.BoxSizer(wx.HORIZONTAL)
        hbox_info.Add(self.info_label, flag=wx.ALIGN_CENTER_VERTICAL)
        hbox_info.AddStretchSpacer(1)
        hbox_info.Add(wx.StaticText(panel, label="Ki-Search V{}".format(plugin_version)),
                      flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=10)
        hbox_info.Add(wx.StaticText(panel, label="(c)2026 "),
                      flag=wx.ALIGN_CENTER_VERTICAL)
        hbox_info.Add(wx.adv.HyperlinkCtrl(panel, wx.ID_ANY, "jpkh/fi",
                                           "https://github.com/jpkh"),
                      flag=wx.ALIGN_CENTER_VERTICAL)
        vbox.Add(hbox_info, flag=wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, border=10)

        self.search_btn.Bind(wx.EVT_BUTTON, self.on_search)
        self.search_ctrl.Bind(wx.EVT_TEXT_ENTER, self.on_search)
        self.import_btn.Bind(wx.EVT_BUTTON, self.on_import)
        self.scanqr_btn.Bind(wx.EVT_BUTTON, self.on_scan_qr)
        self.settings_btn.Bind(wx.EVT_BUTTON, self.on_settings)
        self.bom_btn.Bind(wx.EVT_BUTTON, self.on_bom)
        self.result_list.Bind(wx.EVT_LIST_COL_CLICK,self.on_result_sort)
        self.result_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.on_item_click)
        self.result_list.Bind(wx.EVT_LEFT_DCLICK,self.on_cell_double_click)
        self.result_list.Bind(wx.EVT_MOTION, self.on_result_motion)
        self.result_list.Bind(wx.EVT_LIST_ITEM_RIGHT_CLICK, self.on_result_right_click)
        self._row_meta = []  # dicts (rowid, import_id, source_file, supplier, location) aligned with list rows

        panel.SetSizer(vbox)
        # Defer the info refresh so the main dialog shows before any
        # create-database prompt appears
        self._cache_timer=wx.Timer(self)
        self.Bind(wx.EVT_TIMER,self._poll_cache,self._cache_timer)
        self._cache_timer.Start(30000)
        self.Bind(wx.EVT_WINDOW_DESTROY,self._stop_cache_timer)
        wx.CallAfter(self._refresh_info)

    def on_bom(self,event):
        if self.board_provider is None:
            return
        dialog=None
        self.bom_btn.Disable()
        original_label=self.bom_btn.GetLabel()
        self.bom_btn.SetLabel("Opening BOM...")
        try:
            # Imports and modal construction can also fail; report the
            # reason to the user rather than silently losing a wx event.
            from .bom_board import snapshot
            from .bom_dialog import BOMDialog
            board_snapshot=snapshot(self.board_provider())
            if self._remote():
                url=self.options.get('remote_url','')
                allow=self.options.get('remote_private_http',False)
                def load():
                    snap,stats,states,known,online,warning=refresh_cache(url,allow)
                    return snap['rows'], '' if online else 'OFFLINE / READ ONLY | Verified '+snap.get('verified',snap['updated'])
                scope=('remote',url.rstrip('/'))
            else:
                path=self.get_database_path()
                if not self._ensure_database(path):
                    return
                load=lambda: inventory_search(path,'*')
                scope=('local',os.path.normcase(os.path.abspath(path)))
            dialog=BOMDialog(self,board_snapshot,load,scope)
            wx.CallAfter(lambda: dialog.Raise() if not dialog.closed else None)
            dialog.ShowModal()
        except Exception as exc:
            traceback.print_exc()
            wx.MessageBox("{}: {}".format(type(exc).__name__,exc),
                          'KI-Search BOM could not open',wx.OK|wx.ICON_ERROR,self)
        finally:
            if dialog is not None:
                dialog.closed=True
                dialog.Destroy()
            self.bom_btn.SetLabel(original_label)
            self.bom_btn.Enable()

    # ----- UI helpers ------------------------------------------------------

    def _rebuild_columns(self):
        self.result_sort=ReportSort()
        self.result_list.ClearAll()
        active = self.options['active_columns']
        self.columns = [c for c in COLUMNS if c[0] in active]
        for i, (key, header, width, right) in enumerate(self.columns):
            fmt = wx.LIST_FORMAT_RIGHT if right else wx.LIST_FORMAT_LEFT
            self.result_list.InsertColumn(i, header, format=fmt, width=width)
        self.lcsc_col = next(
            (i for i, c in enumerate(self.columns) if c[0] == 'lcsc_part_number'), None)
        self.loc_col = next(
            (i for i, c in enumerate(self.columns) if c[0] == 'location'), None)
        self.footprint_col = next(
            (i for i,c in enumerate(self.columns) if c[0]=='footprint'),None)

    def _remote(self):
        return self.options.get("db_mode") == "remote"

    def _remote_call(self, operation, done):
        epoch = self._remote_epoch
        url = self.options.get("remote_url", "")
        allow_http = self.options.get("remote_private_http", False)
        def worker():
            try:
                result = operation(RemoteInventory(url, allow_http))
                error = None
            except Exception as exc:
                result, error = None, str(exc)
            wx.CallAfter(finished, result, error)
        def finished(result,error):
            try:
                if not self.IsBeingDeleted() and epoch == self._remote_epoch and self._remote():
                    done(result,error)
            except RuntimeError:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def _remote_client(self):
        return RemoteInventory(self.options.get('remote_url',''),self.options.get('remote_private_http',False))

    def _can_remote_edit(self,item_index):
        return (self._remote_writable and not self._remote_busy and not self._cache_busy and
                0 <= item_index < len(self._row_meta) and
                str(self._row_meta[item_index]['rowid']) in self._remote_states)

    def _remote_mutate(self,action,params,part=None,location=None):
        if self._remote_busy or self._cache_busy or not self._remote_writable: return
        self._remote_busy=True
        self.search_btn.Disable(); self.settings_btn.Disable(); self.import_btn.Disable();self.scanqr_btn.Disable()
        def done(result,error):
            self._remote_busy=False
            self.search_btn.Enable();self.settings_btn.Enable()
            if error: wx.MessageBox(error,'Remote inventory',wx.OK|wx.ICON_ERROR,self)
            elif location is not None: self._remember_location(location)
            if part: self.search_ctrl.SetValue(part)
            self._active_query=self.search_ctrl.GetValue().strip()
            self._refresh_info()
        self._remote_call(lambda c:c.mutate(action,params),done)

    def _stop_cache_timer(self,event):
        if event.GetEventObject() is self:
            self._cache_timer.Stop()
            self._remote_epoch += 1
        event.Skip()

    def _poll_cache(self,event):
        if self._remote() and not self._remote_busy and not self._cache_busy:
            self._refresh_info()

    def _refresh_info(self):
        remote = self._remote()
        if remote:
            if self._remote_busy:return
            if self._cache_busy:
                self._cache_refresh_pending=True
                return
            self._cache_busy=True
            self.import_btn.Disable();self.scanqr_btn.Disable()
            if self._cache_snapshot is None:
                self.info_label.SetLabel("Remote inventory | Connecting...")
            def done(result,error):
                self._cache_busy=False
                previous=self._cache_snapshot
                was_online=self._cache_online
                self._cache_online=False
                self._remote_writable=False;self._remote_import_qr=False
                if error:
                    self._cache_snapshot=None; self._cache_result=None
                    self._remote_states={};self._remote_known=[]
                    self.result_list.DeleteAllItems();self._row_meta=[]
                    self.info_label.SetLabel("Remote inventory | Unavailable: "+error)
                    self.info_label.SetForegroundColour(wx.Colour("#a14100"))
                else:
                    snap,stats,states,known,online,warning=result
                    self._cache_snapshot=snap; self._cache_result=result
                    self._cache_online=online
                    self._remote_writable=online and bool(stats.get("writable"))
                    self._remote_import_qr=self._remote_writable and bool(stats.get("import_and_qr_write"))
                    self._remote_states=states if self._remote_writable else {}
                    self._remote_known=known if self._remote_writable else []
                    self._footprint_aliases=snap['aliases']
                    timestamp=snap.get('verified',snap['updated']).replace('T',' ')[:19]+' UTC'
                    if online:
                        label="Remote inventory | {} lots | {} | Verified: {}".format(len(snap['rows']),"Read/write" if self._remote_writable else "Read only",timestamp)
                    else:
                        label="OFFLINE / READ ONLY | {} cached lots | Verified: {}".format(len(snap['rows']),timestamp)
                    self.info_label.SetToolTip('Server last import: '+str(stats.get('last_update') or 'unknown') if online else 'Cached inventory may be stale. Inventory writes are disabled until reconnection.')
                    self.info_label.SetLabel(label+warning)
                    self.info_label.SetForegroundColour(wx.Colour('#333333' if online else '#a14100'))
                    if self._active_query and (not previous or previous['revision']!=snap['revision'] or was_online!=online):
                        self._show_cached_search(self._active_query,notify=False)
                self.import_btn.Enable(self._remote_import_qr and not self._remote_busy)
                self.scanqr_btn.Enable(self._remote_import_qr and not self._remote_busy)
                self.Layout()
                if self._cache_refresh_pending:
                    self._cache_refresh_pending=False
                    self._refresh_info()
            epoch=self._remote_epoch
            url=self.options.get('remote_url','')
            allow=self.options.get('remote_private_http',False)
            previous_live=self._cache_result
            def worker():
                try: result,error=refresh_cache(url,allow,previous_live),None
                except Exception as exc: result,error=None,str(exc)
                def finish():
                    try:
                        if not self.IsBeingDeleted() and epoch==self._remote_epoch and self._remote():
                            done(result,error)
                    except RuntimeError: pass
                wx.CallAfter(finish)
            threading.Thread(target=worker,daemon=True).start()
            return
        self.import_btn.Enable(True)
        self.scanqr_btn.Enable(True)
        self.search_btn.Enable(True)
        db_path = self.get_database_path()
        stats = get_db_stats(db_path)
        if not stats['exists']:
            if not self._ensure_database(db_path):
                self.info_label.SetLabel("Database not found: {}".format(db_path))
                return
            stats = get_db_stats(db_path)
        self.info_label.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOWTEXT))
        last = stats['last_update'] or 'unknown'
        self.info_label.SetLabel(
            "Component lots in DB: {}   |   DB: {}   |   Last update: {}".format(
                stats['total'], db_path, last))

    def _ensure_database(self, db_path):
        """Ask the user to create the database when it does not exist."""
        if os.path.isfile(db_path):
            # Idempotent: also covers schema migrations for existing DBs
            ensure_schema(db_path)
            return True
        dlg = wx.MessageDialog(
            self,
            "Database not found:\n{}\n\nCreate a new empty database?".format(db_path),
            "Database missing", wx.YES_NO | wx.ICON_QUESTION)
        result = dlg.ShowModal()
        dlg.Destroy()
        if result == wx.ID_YES:
            ensure_schema(db_path)
            return True
        return False

    # ----- Paths -----------------------------------------------------------

    def get_database_path(self):
        """Database file path: settings folder override, else USER_DOCS default."""
        return database_path(self.options.get('db_path'))

    # ----- Events ----------------------------------------------------------

    def on_cell_double_click(self,event):
        if self.footprint_col is not None and hasattr(self.result_list,'HitTestSubItem'):
            try:
                row,_flags,col=self.result_list.HitTestSubItem(event.GetPosition())
            except (AttributeError,NotImplementedError):
                event.Skip()
                return
            if col==self.footprint_col and 0<=row<len(self._row_meta):
                if (not self._remote() or self._can_remote_edit(row)) and all(self._row_meta[row]['identity']):
                    self.on_edit_footprint(row)
                return
        event.Skip()

    def on_item_click(self, event):
        """Open the supplier search page (LCSC or DigiKey) for the part."""
        if self.lcsc_col is None:
            return
        item_index = event.GetIndex()
        part_number = self.result_list.GetItemText(item_index, self.lcsc_col)
        if not part_number:
            return
        supplier = 'LCSC'
        if 0 <= item_index < len(self._row_meta):
            supplier = self._row_meta[item_index]['supplier'] or 'LCSC'
        if supplier == 'DK':
            url = "https://www.digikey.com/en/products/result?keywords={}".format(part_number)
        else:
            url = "https://www.lcsc.com/search?q={}".format(part_number)
        webbrowser.open(url)

    def on_insert_symbol(self, symbol):
        """Insert the clicked symbol at the search box cursor position."""
        self.search_ctrl.WriteText(symbol)
        self.search_ctrl.SetFocus()

    def on_search(self, event):
        """Perform a database search based on user input."""
        if self._remote_busy: return
        search_term = self.search_ctrl.GetValue().strip()
        self.result_list.DeleteAllItems()
        self._row_meta = []
        if self._remote() and not self.search_btn.IsEnabled():
            return

        if not search_term:
            wx.MessageBox("Please enter a search term", "Warning", wx.OK | wx.ICON_WARNING)
            return

        if self._remote():
            self._active_query=search_term
            if self._cache_snapshot is None:
                if not self._cache_busy: self._refresh_info()
                return
            self._show_cached_search(search_term)
            return
        db_path = self.get_database_path()
        if not self._ensure_database(db_path):
            return
        results = self.search_database(db_path, search_term)
        self._footprint_aliases = read_aliases(db_path)
        self._render_results(results)

    def _show_cached_search(self,term,notify=True):
        self.result_list.DeleteAllItems()
        self._row_meta=[]
        rows=filter_snapshot(self._cache_snapshot,term)
        if rows or notify: self._render_results(rows)

    def _render_results(self, results):
        if not results:
            wx.MessageBox("No results found.", "Info", wx.OK | wx.ICON_INFORMATION)
            return

        link_font = wx.Font(10, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL,
                            wx.FONTWEIGHT_NORMAL, underline=True)
        for row in results:
            values = dict(zip(
                ['rowid'] + self.DB_COLUMN_ORDER + ['location_id', 'import_id', 'source_file', 'supplier',
                     'footprint_status', 'footprint_evidence', 'footprint_candidate'],
                row))
            first_value = str(values.get(self.columns[0][0], ''))
            index = self.result_list.InsertItem(self.result_list.GetItemCount(), first_value)
            for col, (key, _header, _width, _right) in enumerate(self.columns):
                cell = values.get(key, '')
                if key == 'location' and not cell:
                    cell = LOCATION_EMPTY
                elif key == 'footprint':
                    cell = display_footprint_id(cell,self._footprint_aliases)
                self.result_list.SetItem(index, col, str(cell))
            if self.lcsc_col is not None:
                # Style the LCSC Pn column as a blue, underlined link
                self.result_list.SetItemFont(index, link_font)
                self.result_list.SetItemTextColour(index, wx.Colour(0, 0, 255))
            self._row_meta.append({
                'rowid': values.get('rowid'),
                'import_id': values.get('import_id'),
                'source_file': values.get('source_file'),
                'supplier': values.get('supplier'),
                'location_id': values.get('location_id'),
                'order_qty': values.get('order_qty'),
                'part_number': values.get('lcsc_part_number'),
                'package': values.get('package') or '',
                'description': values.get('description') or '',
                'identity': identity(values.get('supplier'),values.get('lcsc_part_number'),
                                     values.get('manufacture_part_number'),values.get('manufacturer')),
                'footprint': values.get('footprint') or '',
                'footprint_status': values.get('footprint_status') or '',
                'footprint_evidence': values.get('footprint_evidence') or '',
                'footprint_candidate': values.get('footprint_candidate') or '',
            })
        self.sort_results()

    def sort_results(self):
        self._row_meta=self.result_sort.apply(self.result_list,self._row_meta,tuple(i for i,c in enumerate(self.columns) if c[3]))

    def on_result_sort(self,event):
        self.result_sort.click(event.GetColumn())
        self.sort_results()

    def _result_tooltip(self, meta):
        lines = []
        if self.options.get('show_source_tooltip', True):
            lines.append('Source: {}'.format(meta['source_file'] or 'unknown'))
        # Footprint full ID is always available, even with CSV source hidden.
        if meta['footprint']:
            lines.append('Footprint: {} ({})'.format(meta['footprint'],meta['footprint_status'].replace('_',' ')))
        elif meta['footprint_candidate']:
            lines.append('Footprint candidate (review only): '+meta['footprint_candidate'])
        if meta['footprint_evidence']:
            lines.append('Evidence: '+meta['footprint_evidence'])
        return '\n'.join(lines)

    def on_result_motion(self, event):
        """Show the exact footprint ID and optional source CSV on hover."""
        item, _flags = self.result_list.HitTest(event.GetPosition())
        label = self._result_tooltip(self._row_meta[item]) if 0 <= item < len(self._row_meta) else ''
        if label:
            tip = self.result_list.GetToolTip()
            if tip is None:
                self.result_list.SetToolTip(label)
            elif tip.GetTip() != label:
                tip.SetTip(label)
        else:
            self.result_list.SetToolTip(None)
        event.Skip()

    def on_result_right_click(self, event):
        """Right-click context menu on a result row: Edit Location… plus a
        quick "Add to <last used location>" entry."""
        item_index = event.GetIndex()
        if not (0 <= item_index < len(self._row_meta)):
            return
        menu = wx.Menu()
        meta = self._row_meta[item_index]
        if meta["footprint"]:
            copy_item = menu.Append(wx.ID_ANY, "Copy Footprint ID")
            menu.Bind(wx.EVT_MENU,lambda evt: self.on_copy_footprint(item_index),copy_item)
        if self._remote() and not self._can_remote_edit(item_index):
            if menu.GetMenuItemCount():
                self.result_list.PopupMenu(menu)
            menu.Destroy()
            return
        if meta["footprint"]:
            alias_item = menu.Append(wx.ID_ANY, "Edit Footprint Display Name...")
            menu.Bind(wx.EVT_MENU,lambda evt: self.on_edit_footprint_alias(item_index),alias_item)
        edit_fp = menu.Append(wx.ID_ANY,"Edit Footprint...")
        edit_fp.Enable(all(meta["identity"]))
        menu.Bind(wx.EVT_MENU,lambda evt: self.on_edit_footprint(item_index),edit_fp)
        edit_item = menu.Append(wx.ID_ANY, "Edit Location…")
        self.Bind(wx.EVT_MENU,
                  lambda evt: self.on_edit_location(item_index), edit_item)
        qty = self._row_meta[item_index].get('order_qty')
        split_item = menu.Append(wx.ID_ANY, "Split Quantity...")
        split_item.Enable(type(qty) is int and qty > 1)
        menu.Bind(wx.EVT_MENU, lambda evt: self.on_split_quantity(item_index), split_item)
        if self._last_location_id:
            locations = [] if self._remote() else get_locations(self.get_database_path())
            code = next((c for i, c, _n, _d in locations
                         if i == self._last_location_id), None)
            if code:
                quick_item = menu.Append(wx.ID_ANY, "Add to {}".format(code))
                self.Bind(wx.EVT_MENU,
                          lambda evt: self.on_quick_add_location(item_index),
                          quick_item)
        self.result_list.PopupMenu(menu)
        menu.Destroy()

    def on_edit_footprint_alias(self,item_index):
        if (self._remote() and not self._can_remote_edit(item_index)) or not (0 <= item_index < len(self._row_meta)):
            return
        fp=self._row_meta[item_index]['footprint']
        if not fp:
            return
        dlg=wx.TextEntryDialog(self,"Short name for all occurrences of:\n"+fp+
                              "\nLeave blank to display the full KiCad ID.",
                              "Footprint display name",self._footprint_aliases.get(fp,''))
        try:
            if dlg.ShowModal()!=wx.ID_OK:
                return
            alias=dlg.GetValue().strip()
        finally:
            dlg.Destroy()
        if self._remote():
            self._remote_mutate('footprint.alias',{'footprint':fp,'expected_alias':self._footprint_aliases.get(fp,''),'alias':alias})
            return
        try:
            set_alias(self.get_database_path(),fp,alias)
            self._footprint_aliases=read_aliases(self.get_database_path())
        except Exception as exc:
            wx.MessageBox(str(exc),"Footprint display name",wx.OK|wx.ICON_ERROR)
            return
        if self.footprint_col is not None:
            for index,row in enumerate(self._row_meta):
                if row['footprint']==fp:
                    self.result_list.SetItem(index,self.footprint_col,
                        display_footprint_id(fp,self._footprint_aliases))

    def on_copy_footprint(self,item_index):
        value=self._row_meta[item_index]['footprint']
        if value and wx.TheClipboard.Open():
            try:
                wx.TheClipboard.SetData(wx.TextDataObject(value))
            finally:
                wx.TheClipboard.Close()

    def on_edit_footprint(self,item_index):
        if self._remote() and not self._can_remote_edit(item_index): return
        meta=self._row_meta[item_index]
        remote=self._remote()
        state=self._remote_states.get(str(meta['rowid'])) if remote else None
        def remote_alias(fp,expected,value):
            if not self._remote_writable or self._cache_busy: raise RuntimeError('Remote inventory is read only or refreshing.')
            client=self._remote_client()
            client.mutate('footprint.alias',{'footprint':fp,'expected_alias':expected,'alias':value})
            return client.footprint_aliases()
        dlg=(FootprintPicker(self,None,meta,known=self._remote_known,aliases=self._footprint_aliases,alias_setter=remote_alias) if remote
             else FootprintPicker(self,self.get_database_path(),meta))
        try:
            if dlg.ShowModal()!=wx.ID_OK:
                return
            value=dlg.GetValue()
        finally:
            remote_aliases=dict(dlg.aliases) if remote else None
            dlg.Destroy()
            # Alias edits are explicitly confirmed independently of the
            # footprint assignment, so refresh even if the chooser is cancelled.
            try:
                self._footprint_aliases=remote_aliases if remote else read_aliases(self.get_database_path())
            except Exception:
                pass  # Keep last known labels if the database is temporarily unavailable.
            if remote: wx.CallAfter(self._refresh_info)
            if self.footprint_col is not None:
                for index,row in enumerate(self._row_meta):
                    self.result_list.SetItem(index,self.footprint_col,
                        display_footprint_id(row['footprint'],self._footprint_aliases))
        if value==meta['footprint']:
            return  # Opening and accepting an unchanged candidate is not a write.
        if remote:
            self._remote_mutate('part.footprint',{'rowid':meta['rowid'],'etag':state['etag'],'footprint_etag':state['footprint_etag'],'footprint':value})
            return
        try:
            set_footprint(self.get_database_path(),meta['rowid'],meta['identity'],value)
        except Exception as exc:
            wx.MessageBox(str(exc),"Edit Footprint",wx.OK | wx.ICON_ERROR)
            return
        # Keep the user's results and update all visible lots of the same part.
        for index,row in enumerate(self._row_meta):
            if part_key(row['identity'])==part_key(meta['identity']):
                row['footprint']=value
                row['footprint_status']='manual_verified' if value else 'review'
                row['footprint_evidence']='User verified assignment' if value else 'User cleared assignment'
                row['footprint_candidate']=''
                if self.footprint_col is not None:
                    self.result_list.SetItem(index,self.footprint_col,display_footprint_id(value,self._footprint_aliases))

    def on_split_quantity(self, item_index):
        """Create a separately locatable lot without adding purchased stock."""
        if self._remote() and not self._can_remote_edit(item_index): return
        if not (0 <= item_index < len(self._row_meta)):
            return
        meta = self._row_meta[item_index]
        qty = meta.get('order_qty')
        if type(qty) is not int or qty < 2:
            wx.MessageBox("This lot needs at least two components to split.",
                          "Split Quantity", wx.OK | wx.ICON_INFORMATION)
            return
        part = meta['part_number']
        state=self._remote_states.get(str(meta['rowid'])) if self._remote() else None
        dlg = wx.NumberEntryDialog(
            self,
            "{}: {} components in this lot.\n"
            "The original lot keeps its location. The new lot is unassigned."
            .format(part, qty),
            "Quantity for the new lot:", "Split Quantity", 1, 1, qty - 1)
        try:
            if dlg.ShowModal() != wx.ID_OK:
                return
            new_qty = dlg.GetValue()
        finally:
            dlg.Destroy()
        if self._remote():
            if not state:return
            self._remote_mutate('lot.split',{'rowid':meta['rowid'],'etag':state['etag'],'new_qty':new_qty},part=part)
            return
        try:
            split_component_lot(self.get_database_path(), meta['rowid'],
                                new_qty, qty, part, meta['import_id'])
        except Exception as e:
            wx.MessageBox(str(e), "Split Quantity", wx.OK | wx.ICON_ERROR)
            return
        # Show both lots even if the previous search used the old quantity.
        self.search_ctrl.SetValue(part or "")
        self._refresh_info()
        self.on_search(None)

    def on_edit_location(self, item_index):
        """Open the small location picker and persist the choice to the DB."""
        if self._remote():
            if not self._can_remote_edit(item_index): return
            meta=self._row_meta[item_index]
            state=self._remote_states.get(str(meta['rowid']))
            try: locations=[row for row in self._remote_client().locations() if not row[3]]
            except Exception as exc:
                wx.MessageBox(str(exc),'Remote inventory',wx.OK|wx.ICON_ERROR,self);return
            dlg=EditLocationDialog(self,meta.get('location_id'),locations)
            try:
                if dlg.ShowModal()==wx.ID_OK:
                    new_id=dlg.get_location()
                    if not state:return
                    self._remote_mutate('lot.location',{'rowid':meta['rowid'],'etag':state['etag'],'location_id':new_id},location=new_id)
            finally: dlg.Destroy()
            return
        meta = self._row_meta[item_index]
        if meta.get('rowid') is None:
            wx.MessageBox("This row has no database id; cannot edit its location.",
                          "Error", wx.OK | wx.ICON_ERROR)
            return
        db_path = self.get_database_path()
        if not self._ensure_database(db_path):
            return
        locations = get_locations(db_path)  # active locations only
        dlg = EditLocationDialog(self, meta.get('location_id'), locations)
        if dlg.ShowModal() == wx.ID_OK:
            new_id = dlg.get_location()
            self._apply_location(item_index, new_id)
            if new_id is not None:
                self._remember_location(new_id)
        dlg.Destroy()

    def on_quick_add_location(self, item_index):
        """Assign the last used location without opening the picker."""
        if self._remote():
            return
        self._apply_location(item_index, self._last_location_id)
        self._remember_location(self._last_location_id)

    def _apply_location(self, item_index, location_id):
        """Write location_id for the row and update the visible LOC cell."""
        if self._remote():
            return
        meta = self._row_meta[item_index]
        if meta.get('rowid') is None:
            wx.MessageBox("This row has no database id; cannot edit its location.",
                          "Error", wx.OK | wx.ICON_ERROR)
            return
        db_path = self.get_database_path()
        if not self._ensure_database(db_path):
            return
        set_component_location(db_path, meta['rowid'], location_id)
        meta['location_id'] = location_id
        if self.loc_col is not None:
            if location_id is None:
                label = LOCATION_EMPTY
            else:
                locations = get_locations(db_path)
                label = next((code for i, code, _n, _d in locations
                              if i == location_id), LOCATION_EMPTY)
            self.result_list.SetItem(item_index, self.loc_col, label)

    def _remember_location(self, location_id):
        """Remember the last used location for the quick-add menu entry."""
        self._last_location_id = location_id
        self.options['last_location'] = location_id
        save_options(self.options)

    def on_import(self, event):
        if self._remote() and (not self._remote_import_qr or self._remote_busy or self._cache_busy): return
        dlg = ImportDialog(self,None if self._remote() else self.get_database_path(),remote_client=self._remote_client() if self._remote() else None)
        if dlg.ShowModal() == wx.ID_OK:
            self._refresh_info()
        dlg.Destroy()

    def on_scan_qr(self, event):
        """Open the Scan QR dialog for bag scanning against the DB."""
        if self._remote() and (not self._remote_import_qr or self._remote_busy or self._cache_busy): return
        db_path = None if self._remote() else self.get_database_path()
        if not self._remote() and not self._ensure_database(db_path): return
        try: dlg = ScanQRDialog(self,db_path,self.options,remote_client=self._remote_client() if self._remote() else None)
        except Exception as exc:
            wx.MessageBox(str(exc),'Scan QR',wx.OK|wx.ICON_ERROR,self);return
        dlg.ShowModal()
        dlg.Destroy()
        self._refresh_info()

    def on_settings(self, event):
        dlg = SettingsDialog(self, self.options, self.get_database_path())
        result=dlg.ShowModal()
        if result == wx.ID_OK:
            old_source = (self.options.get("db_mode"),self.options.get("db_path"),self.options.get("remote_url"))
            self._remote_epoch += 1
            self._remote_states={}; self._remote_known=[]; self._remote_writable=False
            self._cache_snapshot=None;self._cache_result=None;self._cache_online=False;self._cache_busy=False;self._cache_refresh_pending=False;self._active_query=""
            self.options.update(dlg.get_options())
            self._row_meta = []
            if old_source != (self.options.get("db_mode"),self.options.get("db_path"),self.options.get("remote_url")):
                self._last_location_id = None
                self.options.pop("last_location", None)
            save_options(self.options)
            self._rebuild_columns()
            self._refresh_info()
            log_message("Settings saved: db folder = '{}'".format(
                self.options.get('db_path', '')))
        refresh_requested=dlg.cache_refresh_requested
        dlg.Destroy()
        if refresh_requested and self._remote() and result!=wx.ID_OK:
            self._refresh_info()

    # ----- Search ----------------------------------------------------------

    def search_database(self, db_path, search_term):
        """Query the SQLite database for matching components."""
        if not os.path.isfile(db_path):
            wx.MessageBox("Database not found at {}".format(db_path),
                          "Error", wx.OK | wx.ICON_ERROR)
            return []

        try:
            if structured(search_term):
                return filter_rows(inventory_search(db_path,"*"),search_term,read_aliases(db_path))
            return inventory_search(db_path, search_term)
        except Exception as e:
            wx.MessageBox("Database error: {}".format(e), "Error", wx.OK | wx.ICON_ERROR)
            return []
