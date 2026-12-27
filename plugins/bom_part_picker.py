"""Searchable sortable BOM candidate table; selection is always explicit."""
import wx
from .inventory_query import SYMBOLS,filter_parts
from .report_sort import ReportSort


class PartPicker(wx.Dialog):
    def __init__(self,parent,refs,parts,query=None):
        manual=query is not None
        super().__init__(parent,title=('Find other part' if manual else 'Choose BOM candidate')+' | '+refs,size=(1280,570))
        self.parts=list(parts)
        self.shown=[]
        self.selected=None
        self.sorter=ReportSort()
        v=wx.BoxSizer(wx.VERTICAL)
        v.Add(wx.StaticText(self,label='Review the selected component identity and compatibility. No footprint is changed.'),0,wx.ALL,10)
        row=wx.BoxSizer(wx.HORIZONTAL)
        self.search=wx.TextCtrl(self,value=query or '',style=wx.TE_PROCESS_ENTER)
        self.search.SetHint('Search value, package, MPN, supplier PN, manufacturer, description')
        self.search.SetToolTip('Exact value/package: 0R 0402   |   Wildcards: * and ?')
        row.Add(self.search,1,wx.RIGHT,6)
        for symbol in SYMBOLS:
            btn=wx.Button(self,label=symbol,size=(32,-1))
            btn.Bind(wx.EVT_BUTTON,lambda event,s=symbol:self.insert(s))
            row.Add(btn,0,wx.RIGHT,3)
        go=wx.Button(self,label='Search / filter')
        go.Bind(wx.EVT_BUTTON,self.refresh)
        row.Add(go)
        v.Add(row,0,wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,10)
        self.table=wx.ListCtrl(self,style=wx.LC_REPORT|wx.LC_SINGLE_SEL|wx.LC_VRULES)
        for i,(name,width) in enumerate((('Supplier',75),('Supplier Pn',115),('Mfg Part Nr',160),('Manufacturer',115),('Package',90),('Footprint',165),('Located',75),('Unlocated',80),('Description',410),('Evidence',300))):
            self.table.InsertColumn(i,name,width=width)
        self.table.Bind(wx.EVT_LIST_COL_CLICK,self.on_sort)
        self.table.Bind(wx.EVT_LIST_ITEM_SELECTED,self.on_selection)
        self.table.Bind(wx.EVT_LIST_ITEM_DESELECTED,self.on_selection)
        self.table.Bind(wx.EVT_LIST_ITEM_ACTIVATED,self.accept)
        v.Add(self.table,1,wx.EXPAND|wx.LEFT|wx.RIGHT,10)
        self.count=wx.StaticText(self,label='')
        v.Add(self.count,0,wx.ALL,10)
        self.detail=wx.TextCtrl(self,style=wx.TE_MULTILINE|wx.TE_READONLY,size=(-1,70))
        v.Add(self.detail,0,wx.EXPAND|wx.LEFT|wx.RIGHT,10)
        buttons=wx.StdDialogButtonSizer()
        self.ok=wx.Button(self,wx.ID_OK,label='Select part');self.ok.Disable()
        cancel=wx.Button(self,wx.ID_CANCEL)
        buttons.AddButton(self.ok);buttons.AddButton(cancel);buttons.Realize()
        self.ok.Bind(wx.EVT_BUTTON,self.accept)
        cancel.Bind(wx.EVT_BUTTON,lambda event:self.EndModal(wx.ID_CANCEL))
        v.Add(buttons,0,wx.ALIGN_RIGHT|wx.ALL,10)
        self.search.Bind(wx.EVT_TEXT_ENTER,self.refresh)
        self.SetSizer(v);self.SetMinSize((760,420));self.Centre()
        self.refresh()
        self.search.SetFocus();self.search.SelectAll()

    def insert(self,symbol):
        self.search.WriteText(symbol);self.search.SetFocus()

    def refresh(self,event=None):
        query=self.search.GetValue().strip()
        self.shown=filter_parts(self.parts,query) if query else list(self.parts)
        self.table.DeleteAllItems()
        for i,p in enumerate(self.shown):
            self.table.InsertItem(i,p.supplier)
            for col,value in enumerate((p.pn,p.mpn,p.maker,p.package,p.footprint,p.located,p.unlocated,p.description,p.reason),1):
                self.table.SetItem(i,col,str(value))
        self.shown=self.sorter.apply(self.table,self.shown,(6,7))
        self.count.SetLabel('{} matching parts'.format(len(self.shown)) if self.shown else 'No results. Try a different query.')
        self.ok.Disable();self.detail.SetValue('');self.Layout()

    def on_sort(self,event):
        self.sorter.click(event.GetColumn());self.shown=self.sorter.apply(self.table,self.shown,(6,7));self.on_selection()

    def on_selection(self,event=None):
        i=self.table.GetFirstSelected()
        p=self.shown[i] if 0<=i<len(self.shown) else None
        self.ok.Enable(p is not None)
        self.detail.SetValue('{} | {}\n{}\n{}'.format(p.pn,p.mpn,p.description,p.reason) if p else '')

    def accept(self,event=None):
        i=self.table.GetFirstSelected()
        if 0<=i<len(self.shown):
            self.selected=self.shown[i]
            self.EndModal(wx.ID_OK)

    def GetValue(self):
        return self.selected
