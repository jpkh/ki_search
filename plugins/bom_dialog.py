"""BOM review and explicitly confirmed schematic metadata assignments."""
import threading
import wx
from .bom_core import match_bom, catalog, with_reason, package_size, availability_warning
from .bom_board import saved_schematic_check
from . import bom_writeback


class BOMDialog(wx.Dialog):
    def __init__(self,parent,board_snapshot,load_inventory):
        super().__init__(parent,title='KI-Search | BOM review',size=(1320,690))
        self.board_path,self.components,self.skipped=board_snapshot
        self.load_inventory=load_inventory
        self.rows=[]
        self.inventory=None
        self.closed=False
        self.applying=False
        self.applied=False
        self.staged={}
        self.staged_exclusions=set()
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
            ('Est. located',85),('Unlocated',80),('Warnings',300))):
            self.table.InsertColumn(i,name,width=width)
        box.Add(self.table,2,wx.EXPAND|wx.LEFT|wx.RIGHT,10)
        box.Add(wx.StaticText(self,label='Candidates / saved schematic warnings (select a row):'),0,wx.ALL,10)
        self.details=wx.TextCtrl(self,style=wx.TE_MULTILINE|wx.TE_READONLY|wx.TE_DONTWRAP)
        box.Add(self.details,1,wx.EXPAND|wx.LEFT|wx.RIGHT,10)
        controls=wx.BoxSizer(wx.HORIZONTAL)
        self.choose_btn=wx.Button(self,label='Choose candidate...')
        self.search_btn=wx.Button(self,label='Find other part...')
        self.exclude_btn=wx.Button(self,label='Exclude from BOM')
        self.exclude_btn.SetToolTip('Stage all references on the selected row for native schematic BOM exclusion (not DNP). Preview and apply to confirm.')
        self.clear_btn=wx.Button(self,label='Clear selection')
        self.apply_btn=wx.Button(self,label='Preview / apply to schematic...')
        for btn in (self.choose_btn,self.search_btn,self.exclude_btn,self.clear_btn,self.apply_btn):
            btn.Disable()
            controls.Add(btn,0,wx.RIGHT,8)
        controls.AddStretchSpacer(1)
        self.close_btn=wx.Button(self,wx.ID_CLOSE)
        controls.Add(self.close_btn)
        box.Add(controls,0,wx.EXPAND|wx.ALL,10)
        self.SetSizer(box)
        self.Centre()
        self.Bind(wx.EVT_CLOSE,self.on_close)
        self.close_btn.Bind(wx.EVT_BUTTON,self.on_close)
        self.choose_btn.Bind(wx.EVT_BUTTON,self.choose)
        self.search_btn.Bind(wx.EVT_BUTTON,self.search)
        self.exclude_btn.Bind(wx.EVT_BUTTON,self.exclude)
        self.clear_btn.Bind(wx.EVT_BUTTON,self.clear)
        self.apply_btn.Bind(wx.EVT_BUTTON,self.preview)
        self.copies.Bind(wx.EVT_SPINCTRL,self.recalculate)
        self.table.Bind(wx.EVT_LIST_ITEM_SELECTED,self.on_select)
        self.table.Bind(wx.EVT_LIST_ITEM_ACTIVATED,self.choose)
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

    @staticmethod
    def key(row):
        return tuple(c.path or c.ref for c in row.components)

    def active_row(self):
        i=self.table.GetFirstSelected()
        return self.rows[i] if 0<=i<len(self.rows) else None

    def recalculate(self,event=None):
        if self.inventory is None or self.applying or self.applied:
            return
        i=self.table.GetFirstSelected()
        copies=self.copies.GetValue()
        self.rows=match_bom(self.components,self.inventory,copies)
        self.table.DeleteAllItems()
        for index,row in enumerate(self.rows):
            c=row.components[0]
            staged=self.staged.get(self.key(row))
            excluded=self.key(row) in self.staged_exclusions
            p=None if excluded else (staged or (row.candidates[0] if row.candidates else None))
            self.table.InsertItem(index,', '.join(c.ref for c in row.components))
            warn=[w for w in row.warnings if w not in ('Purchased quantity sufficient; storage location unassigned','Estimated total purchase quantity below required')]
            if staged:
                if staged.footprint and staged.footprint!=c.footprint:
                    warn.append('Selected footprint differs (not changed)')
                size=package_size(c.footprint)
                if size and staged.package and staged.package!=size:
                    warn.append('Selected package differs; cannot apply')
            if p:
                shortage=availability_warning([p],len(row.components)*copies)
                if shortage:
                    warn.append(shortage)
            if excluded:
                warn=['BOM exclusion staged; not DNP. Preview/apply, then F8.']
            values=(c.value,c.footprint or '(none)',len(row.components)*copies,
                    'Exclude staged' if excluded else ('Staged' if staged else row.status),
                    p.supplier+' '+p.pn+' | '+p.mpn if p else '',
                    p.located if p else '', p.unlocated if p else '', '; '.join(dict.fromkeys(warn)))
            for j,v in enumerate(values,1):
                self.table.SetItem(index,j,str(v))
            color = '#875800' if staged or excluded else ('#9b2525' if row.status in ('Missing','Conflict','ID not found') else (
                '#946500' if row.status in ('Suggested','Multiple exact IDs') or row.warnings else '#126a36'))
            self.table.SetItemTextColour(index,wx.Colour(color))
        self.status.SetLabel('{} fitted / {} groups; {} excluded; {} required; {} assignments; {} exclusion groups staged'.format(
            len(self.components),len(self.rows),self.skipped,len(self.components)*copies,len(self.staged),len(self.staged_exclusions)))
        self.details.SetValue(self.warning_text())
        if 0<=i<len(self.rows):
            self.table.Select(i)
            self.show_row(self.rows[i])
        self.update_buttons()
        self.Layout()

    def warning_text(self):
        return ('Saved schematic warnings (saved file only; unsaved edits may differ):\n'
            + ('\n'.join(self.sch_warnings) if self.sch_warnings else 'None found.')
            + '\n\nStock estimates use marked/location-assigned purchase quantities, not audited remaining counts; '
              'unlocated purchases may be on hand or still awaiting receiving. Quantities are not reserved across BOM groups. No candidates are assigned automatically. '
              'Footprints, values, nets, DNP and on-board flags are never changed by BOM review.')

    def show_row(self,row):
        selected=self.staged.get(self.key(row))
        lines=['{} | {}'.format(', '.join(c.ref for c in row.components),row.status)]
        if self.key(row) in self.staged_exclusions:
            lines.append('BOM exclusion staged for all references above; no DNP or layout changes. Clear selection to undo before apply.')
        if selected:
            lines.append('Staged: '+selected.supplier+' '+selected.pn+' | '+selected.mpn)
        lines.extend('{} {} | {} | {} | {} | Est. located {} | Unlocated purchases {} | Locations {} | {} | {}'.format(
            p.supplier,p.pn,p.mpn,p.maker,p.package,p.located,p.unlocated,
            ', '.join(p.locations) or '(none)',p.reason,p.description) for p in row.candidates)
        if not row.candidates:
            lines.append('No candidate. Use Find other part or verify the schematic fields.')
        self.details.SetValue('\n'.join(lines)+'\n\n'+self.warning_text())

    def on_select(self,event):
        if not self.applied:
            self.show_row(self.rows[event.GetIndex()])
            self.update_buttons()

    def update_buttons(self):
        row=self.active_row()
        writable=not self.applying and not self.applied and self.inventory is not None
        excluded=bool(row and self.key(row) in self.staged_exclusions)
        assigned=bool(row and self.key(row) in self.staged)
        self.choose_btn.Enable(bool(writable and row and row.candidates and not excluded))
        self.search_btn.Enable(bool(writable and row and not excluded))
        self.exclude_btn.Enable(bool(writable and row and not assigned and not excluded))
        self.clear_btn.Enable(bool(writable and row and (assigned or excluded)))
        self.apply_btn.Enable(bool(writable and (self.staged or self.staged_exclusions)))

    def select_from(self,row,parts):
        if not parts:
            wx.MessageBox('No matching inventory parts.','BOM',wx.OK|wx.ICON_INFORMATION,self)
            return
        labels=['{} {} | {} | {} | {} | {}'.format(
            p.supplier,p.pn,p.mpn,p.package,p.reason,p.description)[:220] for p in parts]
        picker=wx.SingleChoiceDialog(self,'Review the exact component before selecting it. No footprint will be changed.',
                                   'Choose BOM part for '+', '.join(c.ref for c in row.components),labels)
        try:
            if picker.ShowModal()!=wx.ID_OK:
                return
            candidate=parts[picker.GetSelection()]
            self.staged[self.key(row)]=candidate
        finally:
            picker.Destroy()
        self.recalculate()

    def choose(self,event=None):
        row=self.active_row()
        if row and row.candidates and self.key(row) not in self.staged_exclusions and not self.applying and not self.applied:
            self.select_from(row,row.candidates)

    def search(self,event=None):
        row=self.active_row()
        if row is None or self.key(row) in self.staged_exclusions or self.applying or self.applied:
            return
        text=wx.TextEntryDialog(self,'Search inventory by supplier PN, MPN or description.','Find other part')
        try:
            if text.ShowModal()!=wx.ID_OK:
                return
            q=text.GetValue().strip().casefold()
        finally:
            text.Destroy()
        if len(q)<2:
            wx.MessageBox('Enter at least two characters.','BOM',wx.OK|wx.ICON_INFORMATION,self)
            return
        matches=[p for p in catalog(self.inventory) if any(q in str(x).casefold() for x in
                  (p.pn,p.mpn,p.description,p.package))]
        matches.sort(key=lambda p:(q not in (p.pn.casefold(),p.mpn.casefold()),
                                    p.located<=0,p.pn))
        if len(matches)>100:
            wx.MessageBox('More than 100 matches. Narrow the search.','BOM',wx.OK|wx.ICON_INFORMATION,self)
            return
        self.select_from(row,[with_reason(p,'Manual choice; verify compatibility') for p in matches])

    def exclude(self,event=None):
        row=self.active_row()
        if row is not None and not self.applying and not self.applied:
            key=self.key(row)
            if key not in self.staged:
                self.staged_exclusions.add(key)
                self.recalculate()

    def clear(self,event=None):
        row=self.active_row()
        if row:
            self.staged.pop(self.key(row),None)
            self.staged_exclusions.discard(self.key(row))
            self.recalculate()

    def preview(self,event=None):
        if self.applying or self.applied or not (self.staged or self.staged_exclusions):
            return
        assignments=[(c,self.staged[self.key(row)]) for row in self.rows
                     if self.key(row) in self.staged for c in row.components]
        exclusions=[c for row in self.rows if self.key(row) in self.staged_exclusions for c in row.components]
        try:
            plan=bom_writeback.prepare(self.board_path,assignments,exclusions)
        except Exception as exc:
            wx.MessageBox(str(exc),'Cannot safely update schematic',wx.OK|wx.ICON_WARNING,self)
            return
        if not plan.changes:
            wx.MessageBox('The selected schematic metadata is already up to date.','BOM',wx.OK|wx.ICON_INFORMATION,self)
            return
        preview=wx.Dialog(self,title='Confirm schematic BOM changes',size=(810,550))
        box=wx.BoxSizer(wx.VERTICAL)
        box.Add(wx.StaticText(preview,label='Only the fields below will change. Backups and native netlist verification are required.\n'
                             'No DNP, on-board, footprint, value, net, PCB or inventory edits. Close the schematic editor first.'),0,wx.ALL,10)
        body=wx.TextCtrl(preview,style=wx.TE_MULTILINE|wx.TE_READONLY)
        body.SetValue('\n'.join('{} | {}: {} -> {}'.format(ref,name,old or '(empty)',new)
                                 for ref,name,old,new in plan.changes)
                      + '\n\nBOM exclusions (symbols remain fitted): '+(', '.join(c.ref for c in exclusions) or '(none)')+ '\n\nSelected parts (verify compatibility; no footprint replacements):\n'
                      + '\n'.join('{} | {} {} | {} | PCB FP: {} | inventory FP: {} | {}'.format(c.ref,p.supplier,p.pn,p.mpn,c.footprint,p.footprint or '(unknown)',p.reason) for c,p in assignments))
        box.Add(body,1,wx.EXPAND|wx.ALL,10)
        box.Add(preview.CreateStdDialogButtonSizer(wx.OK|wx.CANCEL),0,wx.ALIGN_RIGHT|wx.ALL,10)
        preview.SetSizer(box);preview.Centre()
        try:
            if preview.ShowModal()!=wx.ID_OK:
                return
        finally:
            preview.Destroy()
        self.applying=True
        self.update_buttons()
        self.close_btn.Disable()
        self.copies.Disable()
        self.status.SetLabel('Validating selected schematic changes and creating backups...')
        def run():
            try:
                backup=bom_writeback.apply(plan)
                wx.CallAfter(self.finished_apply,backup,len(plan.changes),None)
            except Exception as exc:
                wx.CallAfter(self.finished_apply,None,0,str(exc))
        threading.Thread(target=run,daemon=True).start()

    def finished_apply(self,backup,count,error):
        self.applying=False
        self.close_btn.Enable()
        if error:
            self.status.SetLabel('Schematic update did not complete.')
            self.details.SetValue(error)
            self.copies.Enable()
            self.update_buttons()
            wx.MessageBox(error,'BOM writeback',wx.OK|wx.ICON_WARNING,self)
            return
        self.applied=True
        self.status.SetLabel('Updated {} schematic fields. Reopen schematic and use F8 to update the PCB.'.format(count))
        self.details.SetValue('Backup: '+str(backup)+'\nNo DNP, on-board, footprint, value, net, PCB or inventory changes.\n'
                              'Close this dialog, reopen the schematic and use Update PCB from Schematic (F8).')
        self.update_buttons()

    def on_close(self,event):
        if self.applying:
            if isinstance(event,wx.CloseEvent) and event.CanVeto():
                event.Veto()
            return
        self.closed=True
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            self.Destroy()
