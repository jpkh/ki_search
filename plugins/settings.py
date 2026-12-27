##########################################################
#
# Script: settings.py
# Author: Jani Hirvinen (jpkh)
# Contact: jphelirc@gmail.com
# Repository: https://github.com/jpkh/ki_search
#
# Copyright (c) 2026 Jani Hirvinen
# License: GPL-3.0 - see the LICENSE file
#
# Description: Settings dialog and options persistence.
#
##########################################################

import json
import os
import sqlite3
import pathlib
from contextlib import closing
import wx
from .report_sort import ReportSort
from .offline_cache import refresh as refresh_cache
from .client_config import config_dir,atomic_write,save_credential,clear_credential,credential_path
import threading

from .config import settingsFileName, COLUMNS, default_db_filename, default_db_relpath
from .inventory_backend import (RemoteInventory, validate_url, get_session_token,
                                set_session_token)
from .importer import (ensure_schema, get_locations, add_location, update_location,
                       set_location_disabled)


_settings_file_override = None
_legacy_settings_hint = None

def set_legacy_settings_hint(path):
    global _legacy_settings_hint
    _legacy_settings_hint=path


def set_settings_file_override(path):
    """Use the installed plugin options from the standalone launcher."""
    global _settings_file_override
    _settings_file_override = os.path.abspath(os.fspath(path)) if path is not None else None


def get_settings_file_path():
    """Use the shared options override, else the existing plugin-local file."""
    return _settings_file_override or str(config_dir()/settingsFileName)


DEFAULT_OPTIONS = {
    'active_columns': [c[0] for c in COLUMNS],
    'columns_schema': 2,
    'db_path': '',
    'db_mode': 'local',
    'remote_url': '',
    'remote_private_http': False,
    'show_source_tooltip': True,
}


def load_options():
    try:
        path=get_settings_file_path()
        if not _settings_file_override and not os.path.isfile(path):
            path=_legacy_settings_hint or os.path.join(os.path.dirname(os.path.realpath(__file__)),settingsFileName)
        with open(path, 'r',encoding='utf-8') as f:
            user = json.load(f)
    except Exception:
        user = {}

    options = DEFAULT_OPTIONS.copy()
    options.update(user)

    # Validate columns against the known list
    valid = [c[0] for c in COLUMNS]
    active = [k for k in options.get('active_columns', []) if k in valid]
    if active and user.get('columns_schema', 1) < 2 and 'footprint' not in active:
        active.append('footprint')
    options['columns_schema'] = 2
    options['active_columns'] = active if active else valid
    options['db_path'] = (options.get('db_path') or '').strip()
    options['db_mode'] = ('remote' if options.get('db_mode') == 'remote' else 'local')
    options['remote_url'] = (options.get('remote_url') or '').strip()
    options['remote_private_http'] = bool(options.get('remote_private_http', False))
    options['show_source_tooltip'] = bool(options.get('show_source_tooltip', True))
    return options


def save_options(options):
    try:
        safe={k:v for k,v in options.items() if k not in ('remote_token','write_token','read_token','api_token')}
        atomic_write(get_settings_file_path(),json.dumps(safe,indent=4).encode('utf-8'))
    except Exception as e:
        wx.MessageBox("Error saving settings: {}".format(e), "Error", wx.OK | wx.ICON_ERROR)


def database_path(folder):
    folder = (folder or "").strip()
    if folder:
        return os.path.join(os.path.normpath(folder), default_db_filename)
    return os.path.join(os.getenv("USER_DOCS") or os.path.expanduser("~/Documents"),
                        default_db_relpath)


def read_local_locations(path):
    """Inspect a selected file without creating or migrating it."""
    if not os.path.isfile(path):
        return ("invalid" if os.path.exists(path) else "missing"), []
    try:
        with closing(sqlite3.connect(pathlib.Path(path).resolve().as_uri() + '?mode=ro',
                                     uri=True, timeout=1)) as conn:
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if 'components' not in tables:
                return "invalid", []
            columns = {r[1] for r in conn.execute("PRAGMA table_info(components)")}
            if not {'lcsc_part_number','manufacture_part_number','description','order_qty'} <= columns:
                return "invalid", []
            if 'locations' not in tables:
                return "legacy", []
            rows = conn.execute("SELECT id, code, COALESCE(name,''), COALESCE(disabled,0) "
                                "FROM locations ORDER BY disabled, id").fetchall()
            return "ready", rows
    except (sqlite3.Error, OSError, ValueError):
        return "invalid", []


class SettingsDialog(wx.Dialog):
    def __init__(self, parent, options, db_path):
        super().__init__(parent, title="KI-Search Settings", size=(860, 540))
        self.db_path = db_path
        self._remote_generation = 0
        self.cache_refresh_requested=False
        self._remote_editable=False
        self._remote_location_states={}

        vbox = wx.BoxSizer(wx.VERTICAL)

        columns_box = wx.BoxSizer(wx.VERTICAL)

        columns_box.Add(wx.StaticText(self, label="Visible columns:"),
                        flag=wx.ALL, border=10)

        self.column_checks = {}
        for key, header, _width, _right in COLUMNS:
            cb = wx.CheckBox(self, label=header)
            cb.SetValue(key in options.get('active_columns', []))
            self.column_checks[key] = cb
            columns_box.Add(cb, flag=wx.LEFT | wx.RIGHT, border=20)

        mode_label = wx.StaticText(self, label="Database source:")
        mode_hint = ("Local: use components.db in the selected folder and allow normal inventory edits. "
                     "Remote: use a running inventory server for search, BOM review and authorized edits; "
                     "no automatic local fallback to your original DB. An internal dated read-only cache is available offline.")
        mode_label.SetToolTip(mode_hint)
        columns_box.Add(mode_label, flag=wx.ALL, border=10)
        self.db_mode_choice = wx.Choice(self, choices=["Local SQLite file", "Remote inventory API (server)"])
        self.db_mode_choice.SetSelection(1 if options.get("db_mode") == "remote" else 0)
        self.db_mode_choice.SetToolTip(mode_hint)
        columns_box.Add(self.db_mode_choice, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)
        columns_box.Add(wx.StaticText(self, label="Database folder (components.db is created inside;\nempty = Documents/KiCad/ki-search):"),
                        flag=wx.ALL, border=10)
        self.db_path_ctrl = wx.DirPickerCtrl(self, message="Choose the database folder")
        self.db_path_ctrl.SetToolTip("Select the folder containing components.db, not the database file. "
                                     "Leave empty to use Documents/KiCad/ki-search.")
        if options.get('db_path'):
            self.db_path_ctrl.SetPath(options.get('db_path', ''))
        else:
            # Empty setting: leave the picker field empty (SetPath('') would
            # show the current directory instead).
            self.db_path_ctrl.GetTextCtrl().SetValue('')
        columns_box.Add(self.db_path_ctrl,
                        flag=wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, border=10)
        self.local_status = wx.StaticText(self, label="Select the database folder.")
        self.local_status.SetToolTip("Location list updates when the folder changes. "
                                     "A missing database is never created without confirmation.")
        columns_box.Add(self.local_status, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM, border=10)
        self.create_db_btn = wx.Button(self, label="Create empty database...")
        self.create_db_btn.SetToolTip("Create components.db in the selected folder after confirmation. "
                                      "Never overwrites an existing database.")
        columns_box.Add(self.create_db_btn, flag=wx.LEFT | wx.BOTTOM, border=10)
        self.create_db_btn.Bind(wx.EVT_BUTTON, self._create_database)
        self.db_path_ctrl.Bind(wx.EVT_DIRPICKER_CHANGED, self._local_folder_changed)
        if self.db_path_ctrl.GetTextCtrl():
            self.db_path_ctrl.GetTextCtrl().Bind(wx.EVT_TEXT, self._local_folder_changed)

        self.remote_url_label = wx.StaticText(self, label="Remote API base URL:")
        url_hint = ("Enter the address of a running KI-Search inventory API, including its port. "
                    "Local test example: http://127.0.0.1:18766 (requires the test server). "
                    "Use the server's base URL without /v2/status or /v2/search. "
                    "The KiCad HTTP symbol library is a separate service.")
        self.remote_url_label.SetToolTip(url_hint)
        columns_box.Add(self.remote_url_label, flag=wx.LEFT | wx.RIGHT | wx.TOP, border=10)
        self.remote_url_ctrl = wx.TextCtrl(self, value=options.get("remote_url", ""))
        self.remote_url_ctrl.SetHint("http://127.0.0.1:18766 (example only)")
        self.remote_url_ctrl.SetToolTip(url_hint)
        columns_box.Add(self.remote_url_ctrl, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)
        self.remote_http_check = wx.CheckBox(self, label="Allow HTTP over a trusted private network")
        self.remote_http_check.SetValue(bool(options.get("remote_private_http", False)))
        self.remote_http_check.SetToolTip("Only enable for a trusted private network or encrypted VPN "
                                          "with a private IPv4 address. HTTP itself does not encrypt data. "
                                          "Use HTTPS on other networks. Loopback HTTP needs no checkbox.")
        columns_box.Add(self.remote_http_check, flag=wx.LEFT | wx.TOP, border=10)
        self.remote_token_label = wx.StaticText(self, label="API token (read or write):")
        token_hint = ("Paste the matching inventory server token here. Masked on screen; "
                      "retained in memory for this server during the current application session. "
                      "Not stored in JSON or the URL. Optionally encrypted with Windows DPAPI. "
                      "An environment token is optional for command-line users.")
        self.remote_token_label.SetToolTip(token_hint)
        columns_box.Add(self.remote_token_label, flag=wx.LEFT | wx.RIGHT | wx.TOP, border=10)
        try:
            token = get_session_token(options.get("remote_url",""), options.get("remote_private_http",False))
        except ValueError:
            token = ""
        self.remote_token_ctrl = wx.TextCtrl(self, value=token, style=wx.TE_PASSWORD)
        self.remote_token_ctrl.SetToolTip(token_hint)
        columns_box.Add(self.remote_token_ctrl, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)
        self.remember_token=wx.CheckBox(self,label='Remember token securely on this Windows account')
        self.remember_token.Enable(os.name=='nt')
        try: self.remember_token.SetValue(os.name=='nt' and credential_path(validate_url(options.get('remote_url',''),options.get('remote_private_http',False))).is_file())
        except ValueError: pass
        columns_box.Add(self.remember_token,flag=wx.LEFT|wx.TOP,border=10)
        self.remote_test = wx.Button(self, label="Test Connection")
        self.remote_test.SetToolTip("Check authentication, API version and database availability. "
                                    "Returns the number of recorded lots; does not change stock or settings.")
        self.cache_btn=wx.Button(self,label="Refresh offline copy")
        self.cache_btn.SetToolTip("Update the internal read-only inventory cache now; no stock or settings changes.")
        actions=wx.BoxSizer(wx.HORIZONTAL)
        actions.Add(self.remote_test,flag=wx.RIGHT,border=8)
        actions.Add(self.cache_btn)
        columns_box.Add(actions, flag=wx.LEFT | wx.TOP, border=10)
        self.remote_status = wx.StaticText(self, label="Enter server URL/token, then Test Connection.")
        self.remote_status.SetToolTip(token_hint)
        columns_box.Add(self.remote_status, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM, border=10)
        self.db_mode_choice.Bind(wx.EVT_CHOICE, self._mode_changed)
        self.remote_test.Bind(wx.EVT_BUTTON, self._test_remote)
        self.cache_btn.Bind(wx.EVT_BUTTON,lambda event:self._test_remote(event,refresh_offline=True))
        self.remote_url_ctrl.Bind(wx.EVT_TEXT, self._remote_endpoint_changed)
        self.remote_token_ctrl.Bind(wx.EVT_TEXT, self._remote_fields_changed)
        self.remote_http_check.Bind(wx.EVT_CHECKBOX, self._remote_fields_changed)
        self.Bind(wx.EVT_BUTTON, self._validate_ok, id=wx.ID_OK)

        self.show_tooltip_check = wx.CheckBox(self, label='Show source CSV file name in row tooltips')
        self.show_tooltip_check.SetValue(bool(options.get('show_source_tooltip', True)))
        self.show_tooltip_check.SetToolTip("Show the original supplier CSV filename for a result row "
                                          "when available.")
        columns_box.Add(self.show_tooltip_check, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM, border=10)

        hbox = wx.BoxSizer(wx.HORIZONTAL)
        hbox.Add(columns_box, proportion=1, flag=wx.EXPAND | wx.ALL, border=10)
        hbox.Add(self._build_locations_panel(), proportion=1,
                 flag=wx.EXPAND | wx.ALL, border=10)
        vbox.Add(hbox, proportion=1, flag=wx.EXPAND)

        btns = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        vbox.Add(btns, flag=wx.ALIGN_RIGHT | wx.ALL, border=10)

        self.SetSizer(vbox)
        self.Fit()
        self.SetMinSize(self.GetSize())
        self.Centre(wx.BOTH)

        self._mode_changed(None)

    def _invalidate_remote(self):
        self._remote_generation += 1
        self._remote_editable=False;self._remote_location_states={}
        if self.db_mode_choice.GetSelection()==1:
            self._remote_controls(False)
        self.remote_test.Enable(self.db_mode_choice.GetSelection() == 1)
        self.cache_btn.Enable(self.db_mode_choice.GetSelection() == 1)
        self.remote_status.SetLabel("Enter server URL/token, then Test Connection.")

    def _remote_endpoint_changed(self, event):
        # Never carry a token typed for one destination to another.
        self.remote_token_ctrl.ChangeValue("")
        self.remember_token.SetValue(False)
        self._remote_fields_changed(event)

    def _remote_fields_changed(self, event):
        self._invalidate_remote()
        if self.db_mode_choice.GetSelection() == 1:
            self._show_loc_rows([])
            self.loc_note.SetLabel("Remote locations (read only). Test Connection to load.")
        if event is not None:
            event.Skip()

    def _remote_controls(self, editable):
        self.loc_code_ctrl.SetEditable(editable)
        self.loc_name_ctrl.SetEditable(editable)
        for control in (self.loc_upd_btn,self.loc_add_btn,self.loc_dien_btn): control.Enable(editable)

    def _settings_remote_client(self):
        return RemoteInventory(self.remote_url_ctrl.GetValue(),self.remote_http_check.GetValue(),token=self.remote_token_ctrl.GetValue().strip())

    def _remote_loc_mutate(self,action,params):
        if not self._remote_editable: return
        self._remote_controls(False)
        try: self._settings_remote_client().mutate(action,params)
        except Exception as exc: wx.MessageBox(str(exc),'Remote inventory',wx.OK|wx.ICON_ERROR,self)
        self._test_remote(None)

    def _mode_changed(self, event):
        remote = self.db_mode_choice.GetSelection() == 1
        self._invalidate_remote()
        self.db_path_ctrl.Enable(not remote)
        for control in (self.remote_url_ctrl,self.remote_http_check,
                        self.remote_token_ctrl,self.remote_test,self.cache_btn):
            control.Enable(remote)
        self.remember_token.Enable(remote and os.name=='nt')
        self.loc_code_ctrl.SetEditable(not remote)
        self.loc_name_ctrl.SetEditable(not remote)
        for control in (self.loc_upd_btn,self.loc_add_btn,self.loc_dien_btn):
            control.Enable(not remote)
        if remote:
            self._show_loc_rows([])
            self.loc_note.SetLabel("Remote locations (read only). Test Connection to load.")
            if self.remote_url_ctrl.GetValue().strip() and self.remote_token_ctrl.GetValue():
                self._test_remote(None)
        else:
            self.loc_note.SetLabel(self.local_loc_note)
            self._local_folder_changed(None)
        if remote:
            self.local_status.SetLabel("Local folder is not used in Remote mode.")
            self.create_db_btn.Disable()

    def _selected_folder(self):
        ctrl = self.db_path_ctrl.GetTextCtrl()
        return (ctrl.GetValue() if ctrl else self.db_path_ctrl.GetPath()).strip()

    def _local_folder_changed(self, event):
        if self.db_mode_choice.GetSelection() == 0:
            self.db_path = database_path(self._selected_folder())
            state, rows = read_local_locations(self.db_path)
            labels = {
                "ready": "Database found ({} locations).".format(len(rows)),
                "missing": "No components.db: create new or choose another folder.",
                "legacy": "Existing database: locations are initialized when opened.",
                "invalid": "Cannot read components.db: choose another folder."
            }
            self.local_status.SetLabel(labels[state])
            self.create_db_btn.Enable(state == "missing" and not os.path.exists(self.db_path))
            for control in (self.loc_upd_btn,self.loc_add_btn,self.loc_dien_btn):
                control.Enable(state == "ready")
            self._show_loc_rows(rows)
        if event is not None:
            event.Skip()

    def _create_database(self, event):
        if self.db_mode_choice.GetSelection() != 0:
            return False
        path = database_path(self._selected_folder())
        if os.path.exists(path):
            self._local_folder_changed(None)
            return False
        answer = wx.MessageBox("No components.db in:\n{}\n\nCreate a new empty database here? "
                               "Choose No to select another folder.".format(os.path.dirname(path)),
                               "Database missing", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION, self)
        if answer != wx.YES:
            return False
        try:
            # Exclusively reserve the new file; never initialize an existing
            # file accidentally created by another process during the prompt.
            os.makedirs(os.path.dirname(os.path.abspath(path)),exist_ok=True)
            with open(path,'xb'):
                pass
            ensure_schema(path)
        except (OSError, sqlite3.Error) as exc:
            wx.MessageBox("Could not create database: {}".format(exc),"Database error",
                          wx.OK | wx.ICON_ERROR,self)
            self._local_folder_changed(None)
            return False
        self._local_folder_changed(None)
        return True

    def _validate_ok(self, event):
        if self.db_mode_choice.GetSelection() == 1:
            try:
                url = self.remote_url_ctrl.GetValue()
                allow = self.remote_http_check.GetValue()
                token = self.remote_token_ctrl.GetValue().strip()
                # Validate and retain only on OK; cancel never saves a token.
                RemoteInventory(url, allow, token=token)
                base=validate_url(url,allow)
                if self.remember_token.GetValue(): save_credential(base,token)
                elif os.name=='nt': clear_credential(base)
                set_session_token(url, allow, token)
            except (ValueError,RuntimeError,OSError) as exc:
                wx.MessageBox(str(exc), "Remote inventory", wx.OK | wx.ICON_WARNING)
                return
        else:
            self._local_folder_changed(None)
            state, _rows = read_local_locations(self.db_path)
            if state == "missing" and not self._create_database(None):
                return
            if state == "invalid":
                wx.MessageBox("Cannot read components.db. Choose another database folder.",
                              "Database error",wx.OK | wx.ICON_ERROR,self)
                return
        self.EndModal(wx.ID_OK)

    def _test_remote(self, event, refresh_offline=False):
        if self.db_mode_choice.GetSelection() != 1:
            return
        url = self.remote_url_ctrl.GetValue()
        allow_http = self.remote_http_check.GetValue()
        token = self.remote_token_ctrl.GetValue().strip()
        self._remote_generation += 1
        generation = self._remote_generation
        self.remote_test.Disable()
        self.cache_btn.Disable()
        self._remote_editable=False;self._remote_location_states={}
        self._remote_controls(False)
        if refresh_offline:self.cache_refresh_requested=True
        self.remote_status.SetLabel("Refreshing offline copy..." if refresh_offline else "Checking connection...")
        self._show_loc_rows([])
        self.loc_note.SetLabel("Loading remote locations (read only)...")
        def worker():
            rows = []; states={}; writable=False
            note = "Remote locations could not be loaded."
            try:
                if refresh_offline:
                    snap,obj,_,_,online,warning=refresh_cache(url,allow_http,token=token)
                    timestamp=snap.get('verified',snap['updated']).replace('T',' ')[:19]+' UTC'
                    if not online:
                        message="OFFLINE / READ ONLY | Verified: "+timestamp+warning
                        wx.CallAfter(done,message,rows,note,False,{})
                        return
                    writable=bool(obj.get('writable'))
                    message=("Offline copy verified: {} lots | {}".format(len(snap['rows']),timestamp)
                             if not warning else "Server connected; offline copy not saved"+warning)
                    client=RemoteInventory(url,allow_http,token=token)
                else:
                    client = RemoteInventory(url, allow_http, token=token)
                    obj = client.status()
                    writable=bool(client.capabilities().get("writable"))
                    message = "Connected: {} lots ({})".format(obj["total"],"read/write test" if writable else "read only")
                try:
                    if writable: rows,states=client.location_states()
                    else: rows=client.locations()
                    note = "Remote locations: {} ({}).".format(len(rows),"editable" if writable else "read only")
                except Exception:
                    writable=False
                    note = "Location list unavailable; update/check inventory server."
            except Exception as exc:
                message = str(exc)
            wx.CallAfter(done, message, rows, note, writable, states)
        def done(message, rows, note,writable,states):
            try:
                if (self.IsBeingDeleted() or generation != self._remote_generation or
                        self.db_mode_choice.GetSelection() != 1):
                    return
                self.remote_status.SetLabel(message)
                self.loc_note.SetLabel(note)
                self._show_loc_rows(rows)
                self._remote_editable=writable;self._remote_location_states=states
                self._remote_controls(writable)
                self.remote_test.Enable(True)
                self.cache_btn.Enable(True)
                self.Layout()
            except RuntimeError:
                pass
        threading.Thread(target=worker, daemon=True).start()

    # ----- Storage locations editor --------------------------------------

    def _build_locations_panel(self):
        box = wx.StaticBox(self, label="Storage locations")
        sizer = wx.StaticBoxSizer(box, wx.VERTICAL)

        self.loc_list = wx.ListCtrl(box,size=(310,250),style=wx.LC_REPORT|wx.LC_SINGLE_SEL)
        self.loc_sort=ReportSort()
        self._sorting_locations=False
        for i,(n,w) in enumerate((('UID',55),('Code',70),('Name',135),('State',75))):
            self.loc_list.InsertColumn(i,n,width=w)
        sizer.Add(self.loc_list, proportion=1, flag=wx.EXPAND | wx.ALL, border=10)

        fields = wx.GridSizer(3, 2, 5, 5)
        fields.Add(wx.StaticText(box, label="UID:"),
                   flag=wx.ALIGN_CENTER_VERTICAL)
        self.loc_uid_ctrl = wx.TextCtrl(box)
        self.loc_uid_ctrl.SetEditable(False)
        fields.Add(self.loc_uid_ctrl, flag=wx.EXPAND)
        fields.Add(wx.StaticText(box, label="CODE:"),
                   flag=wx.ALIGN_CENTER_VERTICAL)
        self.loc_code_ctrl = wx.TextCtrl(box)
        fields.Add(self.loc_code_ctrl, flag=wx.EXPAND)
        fields.Add(wx.StaticText(box, label="NAME:"),
                   flag=wx.ALIGN_CENTER_VERTICAL)
        self.loc_name_ctrl = wx.TextCtrl(box)
        fields.Add(self.loc_name_ctrl, flag=wx.EXPAND)
        sizer.Add(fields, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)

        btn_row = wx.BoxSizer(wx.HORIZONTAL)
        self.loc_upd_btn = wx.Button(box, label="UPD")
        self.loc_add_btn = wx.Button(box, label="Add")
        self.loc_dien_btn = wx.Button(box, label="DI")
        btn_row.Add(self.loc_upd_btn, flag=wx.RIGHT, border=5)
        btn_row.Add(self.loc_add_btn, flag=wx.RIGHT, border=5)
        btn_row.Add(self.loc_dien_btn)
        sizer.Add(btn_row, flag=wx.LEFT | wx.RIGHT | wx.TOP, border=10)

        note = wx.StaticText(
            box,
            label="By default, disabled locations follow the\n"
                  "active ones and cannot be newly assigned;\n"
                  "existing rows keep them. UPD saves CODE\n"
                  "and NAME of the selected row. Add uses\n"
                  "the CODE box; the UID is auto-assigned.")
        self.loc_note = note
        self.local_loc_note = note.GetLabel()
        note_font = note.GetFont()
        note_font.SetPointSize(max(6, note_font.GetPointSize() - 1))
        note.SetFont(note_font)
        note.SetForegroundColour(
            wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        sizer.Add(note, flag=wx.LEFT | wx.RIGHT | wx.BOTTOM, border=10)

        self.loc_list.Bind(wx.EVT_LIST_COL_CLICK,self.on_loc_sort)
        self.loc_list.Bind(wx.EVT_LIST_ITEM_SELECTED,self.on_loc_select)
        self.loc_upd_btn.Bind(wx.EVT_BUTTON, self.on_loc_update)
        self.loc_add_btn.Bind(wx.EVT_BUTTON, self.on_loc_add)
        self.loc_dien_btn.Bind(wx.EVT_BUTTON, self.on_loc_toggle)
        return sizer

    def _refresh_locations(self, select_id=None, select_code=None):
        if self.db_mode_choice.GetSelection() == 1:
            return
        try:
            rows = get_locations(self.db_path, include_disabled=True)
        except Exception:
            rows = []
        self._show_loc_rows(rows, select_id, select_code)

    def _show_loc_rows(self, rows, select_id=None, select_code=None):
        self._loc_rows=list(rows)
        self.loc_list.DeleteAllItems()
        for i,(loc_id,code,name,disabled) in enumerate(self._loc_rows):
            self.loc_list.InsertItem(i,str(loc_id))
            for col,value in enumerate((code,name,'Disabled' if disabled else 'Active'),1):
                self.loc_list.SetItem(i,col,str(value))
        self._loc_rows=self.loc_sort.apply(self.loc_list,self._loc_rows,(0,))
        index = None
        if select_id is not None:
            for i, (loc_id, _c, _n, _d) in enumerate(self._loc_rows):
                if loc_id == select_id:
                    index = i
                    break
        elif select_code is not None:
            for i, (_i, code, _n, _d) in enumerate(self._loc_rows):
                if code == select_code:
                    index = i
                    break
        if index is None and self._loc_rows:
            index = 0
        if index is None:
            self._clear_loc_fields()
        else:
            self.loc_list.Select(index)
            self._fill_loc_fields(index)

    def _clear_loc_fields(self):
        self.loc_uid_ctrl.SetValue('')
        self.loc_code_ctrl.SetValue('')
        self.loc_name_ctrl.SetValue('')
        self.loc_dien_btn.SetLabel("DI")
        self._loc_index = None

    def _fill_loc_fields(self, index):
        loc_id, code, name, disabled = self._loc_rows[index]
        self.loc_uid_ctrl.SetValue(str(loc_id))
        self.loc_code_ctrl.SetValue(code)
        self.loc_name_ctrl.SetValue(name)
        self.loc_dien_btn.SetLabel("EN" if disabled else "DI")
        self._loc_index = index

    def on_loc_sort(self,event):
        self.loc_sort.click(event.GetColumn())
        self._sorting_locations=True
        try:
            self._loc_rows=self.loc_sort.apply(self.loc_list,self._loc_rows,(0,))
            index=self.loc_list.GetFirstSelected()
            self._loc_index=index if index!=wx.NOT_FOUND else None
        finally:self._sorting_locations=False

    def on_loc_select(self, event):
        if self._sorting_locations:return
        index = self.loc_list.GetFirstSelected()
        if index != wx.NOT_FOUND:
            self._fill_loc_fields(index)
        else:
            self._clear_loc_fields()

    def on_loc_update(self, event):
        if self.db_mode_choice.GetSelection() == 1:
            if self._remote_editable and self._loc_index is not None:
                loc_id,_,_,disabled=self._loc_rows[self._loc_index]
                self._remote_loc_mutate('location.update',{'id':loc_id,'etag':self._remote_location_states[str(loc_id)]['etag'],'code':self.loc_code_ctrl.GetValue(),'name':self.loc_name_ctrl.GetValue(),'disabled':bool(disabled)})
            return
        if self.db_path != database_path(self._selected_folder()):
            self._local_folder_changed(None)
            return
        if not os.path.isfile(self.db_path):
            self._local_folder_changed(None)
            return
        if self._loc_index is None:
            wx.MessageBox("Select a location first.", "Warning",
                          wx.OK | wx.ICON_WARNING)
            return
        loc_id, _code, _name, _disabled = self._loc_rows[self._loc_index]
        try:
            update_location(self.db_path, loc_id,
                            self.loc_code_ctrl.GetValue(),
                            self.loc_name_ctrl.GetValue())
        except Exception as e:
            wx.MessageBox(str(e), "Error", wx.OK | wx.ICON_ERROR)
        self._refresh_locations(select_id=loc_id)

    def on_loc_add(self, event):
        if self.db_mode_choice.GetSelection() == 1:
            self._remote_loc_mutate('location.create',{'code':self.loc_code_ctrl.GetValue(),'name':self.loc_name_ctrl.GetValue()})
            return
        if self.db_path != database_path(self._selected_folder()):
            self._local_folder_changed(None)
            return
        if not os.path.isfile(self.db_path):
            self._local_folder_changed(None)
            return
        code = self.loc_code_ctrl.GetValue().strip()
        if not code:
            wx.MessageBox("Type the new location code in the CODE box first.",
                          "Warning", wx.OK | wx.ICON_WARNING)
            return
        try:
            add_location(self.db_path, code, self.loc_name_ctrl.GetValue())
        except Exception as e:
            wx.MessageBox(str(e), "Error", wx.OK | wx.ICON_ERROR)
        self._refresh_locations(select_code=code)

    def on_loc_toggle(self, event):
        if self.db_mode_choice.GetSelection() == 1:
            if self._remote_editable and self._loc_index is not None:
                loc_id,code,name,disabled=self._loc_rows[self._loc_index]
                self._remote_loc_mutate('location.update',{'id':loc_id,'etag':self._remote_location_states[str(loc_id)]['etag'],'code':code,'name':name,'disabled':not bool(disabled)})
            return
        if self.db_path != database_path(self._selected_folder()):
            self._local_folder_changed(None)
            return
        if not os.path.isfile(self.db_path):
            self._local_folder_changed(None)
            return
        if self._loc_index is None:
            wx.MessageBox("Select a location first.", "Warning",
                          wx.OK | wx.ICON_WARNING)
            return
        loc_id, _code, _name, disabled = self._loc_rows[self._loc_index]
        try:
            set_location_disabled(self.db_path, loc_id, not disabled)
        except Exception as e:
            wx.MessageBox(str(e), "Error", wx.OK | wx.ICON_ERROR)
        self._refresh_locations(select_id=loc_id)

    def get_options(self):
        active = [k for k, cb in self.column_checks.items() if cb.GetValue()]
        if not active:
            active = [c[0] for c in COLUMNS]
        db_path = self._selected_folder()
        if db_path:
            db_path = os.path.normpath(db_path)
        return {
            'active_columns': active,
            'columns_schema': 2,
            'db_path': db_path,
            'db_mode': 'remote' if self.db_mode_choice.GetSelection() == 1 else 'local',
            'remote_url': self.remote_url_ctrl.GetValue().strip(),
            'remote_private_http': self.remote_http_check.GetValue(),
            'show_source_tooltip': self.show_tooltip_check.GetValue(),
        }
