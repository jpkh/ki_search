"""Simple searchable footprint chooser (works without pcbnew)."""
import threading
import wx

from .footprint_library import (known_footprints,installed_footprint_ids,
                                 filter_choices,suggested_footprints)
from .part_metadata import validate_footprint
from .footprint_aliases import read_aliases, set_alias
from .report_sort import ReportSort


class FootprintPicker(wx.Dialog):
    def __init__(self,parent,db_path,meta,installed=None,known=None,aliases=None,alias_setter=None):
        super().__init__(parent,title='Edit Footprint',size=(940,525))
        self.db_path=db_path
        self.alias_setter=alias_setter
        if aliases is not None: self.aliases=dict(aliases)
        else:
            try: self.aliases=read_aliases(db_path)
            except Exception: self.aliases={}
        self.visible_ids=[]
        self.sorter=ReportSort()
        self._rebuilding=False
        self.current=meta.get('footprint') or ''
        self.candidate=meta.get('footprint_candidate') or ''
        self.known=list(known or [])
        self.installed=list(installed or [])
        self.loading=installed is None or known is None
        self._selected=self.current
        p=wx.Panel(self)
        v=wx.BoxSizer(wx.VERTICAL)
        part=meta.get('identity',('','','',''))
        pkg=meta.get('package') or ''
        self.package=pkg
        self.description=meta.get('description') or ''
        self.suggested=suggested_footprints(self.package,self.description,self.known,self.installed)
        v.Add(wx.StaticText(p,label='{}  |  {}  |  Package: {}'.format(
            part[1],part[2],pkg or 'unknown')),flag=wx.EXPAND|wx.ALL,border=10)
        v.Add(wx.StaticText(p,label='Current: '+(self.current or '(unassigned)')),
              flag=wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,border=10)
        if self.candidate:
            row=wx.BoxSizer(wx.HORIZONTAL)
            text=wx.StaticText(p,label='Review candidate: '+self.candidate)
            text.SetToolTip(meta.get('footprint_evidence') or 'Verify manufacturer land pattern before assigning.')
            row.Add(text,1,wx.ALIGN_CENTER_VERTICAL|wx.RIGHT,5)
            use=wx.Button(p,label='Select candidate')
            use.Bind(wx.EVT_BUTTON,lambda event:self.chosen.SetValue(self.candidate))
            row.Add(use)
            v.Add(row,flag=wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,border=10)
        row=wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(p,label='Filter:'),flag=wx.ALIGN_CENTER_VERTICAL|wx.RIGHT,border=6)
        self.filter=wx.TextCtrl(p,value='',style=wx.TE_PROCESS_ENTER)
        self.filter.SetHint('Filter by KiCad ID, short name or package')
        row.Add(self.filter,1,wx.RIGHT,5)
        self.scope=wx.Choice(p,choices=['Suggested + used','Used footprints','All libraries'])
        self.scope.SetSelection(0)
        row.Add(self.scope)
        v.Add(row,flag=wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,border=10)
        self.listbox=wx.ListCtrl(p,style=wx.LC_REPORT|wx.LC_SINGLE_SEL)
        self.listbox.InsertColumn(0,'KiCad original name',width=630)
        self.listbox.InsertColumn(1,'Short name',width=230)
        self.listbox.SetToolTip('Double-click original name to select. Double-click Short name to edit the display alias only.')
        v.Add(self.listbox,1,wx.EXPAND|wx.LEFT|wx.RIGHT,border=10)
        self.count=wx.StaticText(p,label='')
        v.Add(self.count,flag=wx.LEFT|wx.TOP,border=10)
        row=wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(p,label='Selected ID:'),flag=wx.ALIGN_CENTER_VERTICAL|wx.RIGHT,border=5)
        self.chosen=wx.TextCtrl(p,value=self.current)
        self.chosen.SetToolTip('You can paste an exact Library:Footprint ID directly.')
        row.Add(self.chosen,1,wx.RIGHT,5)
        clear=wx.Button(p,label='Clear')
        clear.Bind(wx.EVT_BUTTON,self._clear)
        row.Add(clear)
        v.Add(row,flag=wx.EXPAND|wx.ALL,border=10)
        note=wx.StaticText(p,label='Double-click Short name to edit the global alias. Original name selects a footprint. Check land pattern before confirming.')
        v.Add(note,flag=wx.LEFT|wx.RIGHT|wx.BOTTOM,border=10)
        buttons=wx.StdDialogButtonSizer()
        ok=wx.Button(p,wx.ID_OK,label='OK');cancel=wx.Button(p,wx.ID_CANCEL)
        buttons.AddButton(ok);buttons.AddButton(cancel);buttons.Realize()
        v.Add(buttons,flag=wx.ALIGN_RIGHT|wx.ALL,border=10)
        p.SetSizer(v); outer=wx.BoxSizer(wx.VERTICAL);outer.Add(p,1,wx.EXPAND)
        self.SetSizer(outer);self.SetMinSize((680,420));self.Centre()
        self.filter.Bind(wx.EVT_TEXT,self._refresh)
        self.filter.Bind(wx.EVT_TEXT_ENTER,self._refresh)
        self.scope.Bind(wx.EVT_CHOICE,self._refresh)
        self.listbox.Bind(wx.EVT_LIST_COL_CLICK,self._sort)
        self.listbox.Bind(wx.EVT_LIST_ITEM_SELECTED,self._select)
        self.listbox.Bind(wx.EVT_LIST_ITEM_ACTIVATED,self._select_double)
        self.listbox.Bind(wx.EVT_LEFT_DOWN,self._left_down)
        self.listbox.Bind(wx.EVT_LEFT_DCLICK,self._left_double)
        ok.Bind(wx.EVT_BUTTON,self._accept)
        cancel.Bind(wx.EVT_BUTTON,lambda event:self.EndModal(wx.ID_CANCEL))
        self._refresh(None)
        self.filter.SetFocus()
        self.filter.SelectAll()
        if self.loading:
            def worker():
                try: used=known_footprints(db_path) if known is None else self.known
                except Exception: used=[]
                try: available=installed_footprint_ids() if installed is None else self.installed
                except Exception: available=[]
                wx.CallAfter(done,used,available)
            def done(used,available):
                try:
                    if self.IsBeingDeleted(): return
                    self.known=used;self.installed=available;self.loading=False
                    self.suggested=suggested_footprints(self.package,self.description,self.known,self.installed)
                    self._refresh(None)
                except RuntimeError:
                    pass
            threading.Thread(target=worker,daemon=True).start()

    def _refresh(self,event):
        first=[x for x in (self.current,self.candidate) if x]
        scope=self.scope.GetSelection()
        if scope==0:
            source=self.suggested
        elif scope==1:
            source=self.known
        else:
            source=self.known+self.installed
        ids,total=filter_choices(first,source,self.filter.GetValue(),aliases=self.aliases)
        # Keep the relevance-limited shortlist, but present its rows alphabetically.
        ids=sorted(ids,key=str.casefold)
        self.visible_ids=ids
        self._rebuilding=True
        self.listbox.Freeze()
        try:
            self.listbox.DeleteAllItems()
            for index,fp in enumerate(ids):
                self.listbox.InsertItem(index,fp)
                self.listbox.SetItem(index,1,self.aliases.get(fp,''))
            ids=self.sorter.apply(self.listbox,ids)
            self.visible_ids=ids
            if self.chosen.GetValue() in ids:
                index=ids.index(self.chosen.GetValue())
                self.listbox.SetItemState(index,wx.LIST_STATE_SELECTED,wx.LIST_STATE_SELECTED)
                self.listbox.EnsureVisible(index)
        finally:
            self.listbox.Thaw()
            self._rebuilding=False
        message='{} of {} matches'.format(len(ids),total)
        if self.loading: message+=' | Loading library names...'
        elif total>len(ids): message+=' | Narrow the filter'
        elif scope==0 and not ids: message+=' | Try All libraries'
        self.count.SetLabel(message)

    def _sort(self,event):
        self.sorter.click(event.GetColumn())
        self._rebuilding=True
        try:self.visible_ids=self.sorter.apply(self.listbox,self.visible_ids)
        finally:self._rebuilding=False

    def _select(self,event):
        if self._rebuilding:
            return
        idx=self.listbox.GetFirstSelected()
        if 0 <= idx < len(self.visible_ids):
            self.chosen.SetValue(self.visible_ids[idx])

    def _select_double(self,event):
        self._select(event)
        if self.listbox.GetFirstSelected()!=wx.NOT_FOUND:
            self._accept(event)

    def _cell(self,pos):
        try:
            item, _flags, column = self.listbox.HitTestSubItem(pos)
            if item >= 0 and column >= 0:
                return item,column
        except (AttributeError,NotImplementedError):
            pass
        item,_flags=self.listbox.HitTest(pos)
        if item >= 0:
            try: edge=self.listbox.GetSubItemRect(item,1).x
            except (AttributeError,NotImplementedError): edge=self.listbox.GetColumnWidth(0)
            return item,1 if pos.x>=edge else 0
        return wx.NOT_FOUND,wx.NOT_FOUND

    def _left_down(self,event):
        item,column=self._cell(event.GetPosition())
        # Alias clicks must not change the selected footprint assignment.
        if item >= 0 and column == 1:
            return
        event.Skip()

    def _left_double(self,event):
        item,column=self._cell(event.GetPosition())
        if not (0 <= item < len(self.visible_ids)):
            return
        if column==1:
            self._edit_alias(item)
        elif column==0:
            self.chosen.SetValue(self.visible_ids[item])
            self._accept(event)

    def _edit_alias(self,index):
        fp=self.visible_ids[index]
        dlg=wx.TextEntryDialog(self,"Short name for all occurrences of:\n"+fp+
                              "\nLeave blank to display the full KiCad ID.",
                              "Footprint display name",self.aliases.get(fp,''))
        try:
            if dlg.ShowModal()!=wx.ID_OK:
                return
            value=dlg.GetValue().strip()
        finally:
            dlg.Destroy()
        try:
            if self.alias_setter:
                self.aliases=self.alias_setter(fp,self.aliases.get(fp,''),value)
            else:
                set_alias(self.db_path,fp,value)
                self.aliases=read_aliases(self.db_path)
        except Exception as exc:
            wx.MessageBox(str(exc),"Footprint display name",wx.OK|wx.ICON_ERROR,self)
            return
        self._refresh(None)

    def _clear(self,event):
        self.chosen.SetValue('')
        index=self.listbox.GetFirstSelected()
        if index != wx.NOT_FOUND:
            self.listbox.SetItemState(index,0,wx.LIST_STATE_SELECTED)

    def _accept(self,event):
        try:
            self._selected=validate_footprint(self.chosen.GetValue())
        except ValueError as exc:
            wx.MessageBox(str(exc),'Edit Footprint',wx.OK|wx.ICON_WARNING)
            return
        self.EndModal(wx.ID_OK)

    def GetValue(self):
        return self._selected
