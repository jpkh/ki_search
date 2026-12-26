"""Simple searchable footprint chooser (works without pcbnew)."""
import threading
import wx

from .footprint_library import (known_footprints,installed_footprint_ids,
                                 filter_choices,suggested_footprints)
from .part_metadata import validate_footprint


class FootprintPicker(wx.Dialog):
    def __init__(self,parent,db_path,meta,installed=None,known=None):
        super().__init__(parent,title='Edit Footprint',size=(770,525))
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
        self.filter.SetHint('Type to filter by name or package')
        row.Add(self.filter,1,wx.RIGHT,5)
        self.scope=wx.Choice(p,choices=['Suggested + used','Used footprints','All libraries'])
        self.scope.SetSelection(0)
        row.Add(self.scope)
        v.Add(row,flag=wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,border=10)
        self.listbox=wx.ListBox(p,style=wx.LB_SINGLE|wx.LB_HSCROLL)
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
        note=wx.StaticText(p,label='Check dimensions and pins before confirming. The change applies to all lots of this exact part.')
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
        self.listbox.Bind(wx.EVT_LISTBOX,self._select)
        self.listbox.Bind(wx.EVT_LISTBOX_DCLICK,self._select_double)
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
        ids,total=filter_choices(first,source,self.filter.GetValue())
        self.listbox.Set(ids)
        if self.chosen.GetValue() in ids:
            self.listbox.SetSelection(ids.index(self.chosen.GetValue()))
        message='{} of {} matches'.format(len(ids),total)
        if self.loading: message+=' | Loading library names...'
        elif total>len(ids): message+=' | Narrow the filter'
        elif scope==0 and not ids: message+=' | Try All libraries'
        self.count.SetLabel(message)

    def _select(self,event):
        idx=self.listbox.GetSelection()
        if idx!=wx.NOT_FOUND:
            self.chosen.SetValue(self.listbox.GetString(idx))

    def _select_double(self,event):
        self._select(event)
        self._accept(event)

    def _clear(self,event):
        self.chosen.SetValue('')
        self.listbox.SetSelection(wx.NOT_FOUND)

    def _accept(self,event):
        try:
            self._selected=validate_footprint(self.chosen.GetValue())
        except ValueError as exc:
            wx.MessageBox(str(exc),'Edit Footprint',wx.OK|wx.ICON_WARNING)
            return
        self.EndModal(wx.ID_OK)

    def GetValue(self):
        return self._selected
