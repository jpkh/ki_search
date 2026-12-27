"""Searchable sortable BOM candidate table; selection is always explicit."""
import wx
from .inventory_query import SYMBOLS,filter_parts
from .report_sort import ReportSort
from .settings import load_options, save_options


class PartPicker(wx.Dialog):
    def __init__(self,parent,refs,parts,query=None,all_parts=None):
        manual=query is not None
        super().__init__(parent,title=('Find other part' if manual else 'Choose BOM candidate')+' | '+refs,size=(1280,570))
        self.parts=list(parts)
        self.all_parts=list(all_parts) if all_parts is not None else self.parts
        self.manual=manual
        main=parent.GetParent() if parent is not None else None
        self.options=getattr(main,'options',None)
        if self.options is None:self.options=load_options()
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
        self.all_check=wx.CheckBox(self,label='All inventory')
        self.all_check.SetValue(manual)
        self.all_check.SetToolTip('Search the full inventory, not just BOM suggestions.')
        self.all_check.Bind(wx.EVT_CHECKBOX,self.refresh)
        row.Add(self.all_check,0,wx.ALIGN_CENTER_VERTICAL|wx.LEFT,8)
        v.Add(row,0,wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,10)
        self.table=wx.ListCtrl(self,style=wx.LC_REPORT|wx.LC_SINGLE_SEL|wx.LC_VRULES)
        widths=self.options.get('bom_picker_column_widths',{})
        if not isinstance(widths,dict):widths={}
        for i,(name,width) in enumerate((('Supplier',75),('Supplier Pn',115),('Mfg Part Nr',160),('Manufacturer',115),('Package',90),('Footprint',105),('Located',75),('Unlocated',80),('Description',410),('Evidence',300))):
            saved=widths.get(name,width)
            self.table.InsertColumn(i,name,width=saved if isinstance(saved,int) and 25<=saved<=3000 else width)
        self.initial_widths=self.column_widths()
        self.widths_changed=False
        self.table.Bind(wx.EVT_LIST_COL_END_DRAG,self.on_column_resize)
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
        self.search.Bind(wx.EVT_TEXT,self.on_text)
        self.SetSizer(v);self.SetMinSize((760,420));self.Centre()
        self.refresh()
        self.search.SetFocus();self.search.SelectAll()

    def insert(self,symbol):
        self.search.WriteText(symbol);self.search.SetFocus()

    def column_widths(self):
        return {self.table.GetColumn(i).GetText():self.table.GetColumnWidth(i) for i in range(self.table.GetColumnCount())}

    def on_column_resize(self,event):
        self.widths_changed=True
        event.Skip()

    def Destroy(self):
        widths=self.column_widths()
        if self.widths_changed and widths!=self.initial_widths:
            # Keep the parent SearchDialog options in sync, avoiding stale saves.
            self.options['bom_picker_column_widths']=widths
            save_options(self.options)
        return super().Destroy()

    def on_text(self,event):
        # Typing in even the suggested-candidate popup searches all inventory.
        self.all_check.SetValue(True)
        self.refresh()

    def refresh(self,event=None):
        query=self.search.GetValue().strip()
        selected=self.all_parts if self.all_check.GetValue() else self.parts
        self.shown=filter_parts(selected,query) if query else list(selected)
        self.table.DeleteAllItems()
        for i,p in enumerate(self.shown):
            self.table.InsertItem(i,p.supplier)
            for col,value in enumerate((p.pn,p.mpn,p.maker,p.package,p.footprint,p.located,p.unlocated,p.display_description,'; '.join(x for x in (p.reason,p.metadata_warning) if x)),1):
                self.table.SetItem(i,col,str(value))
        self.shown=self.sorter.apply(self.table,self.shown,(6,7))
        self.count.SetLabel('{} matching parts | {}'.format(len(self.shown),'All inventory' if self.all_check.GetValue() else 'BOM candidates'))
        self.ok.Disable();self.detail.SetValue('');self.Layout()

    def on_sort(self,event):
        self.sorter.click(event.GetColumn());self.shown=self.sorter.apply(self.table,self.shown,(6,7));self.on_selection()

    def on_selection(self,event=None):
        i=self.table.GetFirstSelected()
        p=self.shown[i] if 0<=i<len(self.shown) else None
        self.ok.Enable(p is not None)
        self.detail.SetValue('{} | {}\n{}\n{}'.format(p.pn,p.mpn,p.display_description,'; '.join(x for x in (p.reason,p.metadata_warning) if x)) if p else '')

    def accept(self,event=None):
        i=self.table.GetFirstSelected()
        if 0<=i<len(self.shown):
            self.selected=self.shown[i]
            self.EndModal(wx.ID_OK)

    def GetValue(self):
        return self.selected
