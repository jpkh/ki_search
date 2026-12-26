"""Read-only BOM review dialog (no footprint or design writes)."""
import threading
import wx
from .bom_core import match_bom
from .bom_board import saved_schematic_check


class BOMDialog(wx.Dialog):
    def __init__(self,parent,board_snapshot,load_inventory):
        super().__init__(parent,title='KI-Search | BOM review (read only)',size=(1320,690))
        self.board_path,self.components,self.skipped=board_snapshot
        self.load_inventory=load_inventory
        self.rows=[]
        self.inventory=None
        self.closed=False
        box=wx.BoxSizer(wx.VERTICAL)
        top=wx.BoxSizer(wx.HORIZONTAL)
        top.Add(wx.StaticText(self,label='Boards:'),0,wx.ALIGN_CENTER_VERTICAL|wx.RIGHT,5)
        self.copies=wx.SpinCtrl(self,min=1,max=10000,initial=1)
        top.Add(self.copies,0,wx.RIGHT,10)
        self.status=wx.StaticText(self,label='Loading inventory and checking saved schematic...')
        top.Add(self.status,1,wx.ALIGN_CENTER_VERTICAL)
        box.Add(top,0,wx.EXPAND|wx.ALL,10)
        self.table=wx.ListCtrl(self,style=wx.LC_REPORT|wx.LC_SINGLE_SEL)
        for i,(name,width) in enumerate((
            ('References',175),('Value',105),('Footprint',245),('Required',70),
            ('Match status',130),('Supplier / MPN (first candidate)',220),
            ('Est. located',85),('Warnings',260))):
            self.table.InsertColumn(i,name,width=width)
        box.Add(self.table,2,wx.EXPAND|wx.LEFT|wx.RIGHT,10)
        box.Add(wx.StaticText(self,label='Candidates / saved schematic warnings (select a row):'),0,wx.ALL,10)
        self.details=wx.TextCtrl(self,style=wx.TE_MULTILINE|wx.TE_READONLY|wx.TE_DONTWRAP)
        box.Add(self.details,1,wx.EXPAND|wx.LEFT|wx.RIGHT,10)
        controls=self.CreateStdDialogButtonSizer(wx.CLOSE)
        box.Add(controls,0,wx.ALIGN_RIGHT|wx.ALL,10)
        self.SetSizer(box)
        self.Centre()
        self.Bind(wx.EVT_CLOSE,self.on_close)
        self.Bind(wx.EVT_BUTTON,self.on_close,id=wx.ID_CLOSE)
        self.copies.Bind(wx.EVT_SPINCTRL,self.recalculate)
        self.table.Bind(wx.EVT_LIST_ITEM_SELECTED,self.on_select)
        self.sch_warnings=[]
        wx.CallAfter(self.start)

    def start(self):
        if self.closed:
            return
        def run():
            try:
                rows=self.load_inventory()
                warnings=saved_schematic_check(self.board_path,self.components)
                wx.CallAfter(self.loaded,rows,warnings,None)
            except Exception as exc:
                wx.CallAfter(self.loaded,None,[],str(exc))
        threading.Thread(target=run,daemon=True).start()

    def loaded(self,rows,warnings,error):
        if self.closed:
            return
        if error:
            self.status.SetLabel('Inventory unavailable: '+error)
            self.details.SetValue('No local fallback or project changes made.')
            return
        self.inventory=rows
        self.sch_warnings=warnings
        self.recalculate()

    def recalculate(self,event=None):
        if self.inventory is None:
            return
        copies=self.copies.GetValue()
        self.rows=match_bom(self.components,self.inventory,copies)
        self.table.DeleteAllItems()
        for i,row in enumerate(self.rows):
            c=row.components[0]
            p=row.candidates[0] if row.candidates else None
            self.table.InsertItem(i,', '.join(c.ref for c in row.components))
            values=(c.value,c.footprint or '(none)',len(row.components)*copies,row.status,
                    p.supplier+' '+p.pn+' | '+p.mpn if p else '',
                    p.located if p else '', '; '.join(row.warnings))
            for j,v in enumerate(values,1):
                self.table.SetItem(i,j,str(v))
            color = '#9b2525' if row.status in ('Missing','Conflict','ID not found') else (
                '#946500' if row.status in ('Suggested','Multiple exact IDs') or row.warnings else '#126a36')
            self.table.SetItemTextColour(i,wx.Colour(color))
        self.status.SetLabel('{} fitted components / {} groups; {} excluded; {} required total'.format(
            len(self.components),len(self.rows),self.skipped,len(self.components)*copies))
        self.details.SetValue(self.warning_text())
        self.Layout()

    def warning_text(self):
        return ('Saved schematic warnings (saved file only; unsaved edits may differ):\n'
            + ('\n'.join(self.sch_warnings) if self.sch_warnings else 'None found.')
            + '\n\nStock estimates use marked/location-assigned purchase quantities, not audited remaining counts; quantities are not reserved across BOM groups. '
              'No candidates are assigned automatically.')

    def on_select(self,event):
        row=self.rows[event.GetIndex()]
        lines=['{} | {}'.format(', '.join(c.ref for c in row.components),row.status)]
        lines.extend('{} {} | {} | {} | {} | Est. located {} | Unlocated purchases {} | Locations {} | {}'.format(
            p.supplier,p.pn,p.mpn,p.maker,p.package,p.located,p.unlocated,
            ', '.join(p.locations) or '(none)',p.reason) for p in row.candidates)
        if not row.candidates:
            lines.append('No candidate. Search manually or verify the schematic fields.')
        self.details.SetValue('\n'.join(lines)+'\n\n'+self.warning_text())

    def on_close(self,event):
        self.closed=True
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            self.Destroy()
