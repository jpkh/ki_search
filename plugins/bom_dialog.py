"""BOM review and explicitly confirmed schematic metadata assignments."""
import threading
import os
from pathlib import Path
import wx
from .bom_core import match_bom, catalog, with_reason, package_size, availability_warning, passive_kind
from .bom_board import saved_schematic_check
from .bom_part_picker import PartPicker
from .report_sort import ReportSort
from . import bom_writeback

# Per PCB Editor process only, scoped to saved board and inventory source.
# Retained drafts are never applied automatically and never stored on disk.
_DRAFTS={}


def component_signature(row):
    return tuple(sorted((c.ref,c.path,c.value,c.footprint,tuple(sorted(c.fields.items())))
                        for c in row.components))


def candidate_signature(p):
    return (p.supplier,p.pn,p.mpn,p.maker,p.package,p.footprint,p.description,p.metadata_variants)


class BOMDialog(wx.Dialog):
    def __init__(self,parent,board_snapshot,load_inventory,draft_scope=None):
        super().__init__(parent,title='KI-Search | BOM review',size=(1320,690))
        self.board_path,self.components,self.skipped=board_snapshot
        self.load_inventory=load_inventory
        self.rows=[]
        self.table_sort=ReportSort()
        self._sorting=False
        self.inventory=None
        self.offline_notice=""
        self.closed=False
        self.applying=False
        self.applied=False
        self.staged={}
        self.staged_exclusions=set()
        self.draft_key=(os.path.normcase(os.path.abspath(self.board_path)),draft_scope) if self.board_path and Path(self.board_path).is_file() and draft_scope is not None else None
        self.draft_notice=''
        self.lock_paths=(Path(self.board_path).with_suffix('.kicad_sch').resolve(),) if self.board_path else ()
        box=wx.BoxSizer(wx.VERTICAL)
        top=wx.BoxSizer(wx.HORIZONTAL)
        top.Add(wx.StaticText(self,label='Boards:'),0,wx.ALIGN_CENTER_VERTICAL|wx.RIGHT,5)
        self.copies=wx.SpinCtrl(self,min=1,max=10000,initial=1)
        top.Add(self.copies,0,wx.RIGHT,10)
        self.status=wx.StaticText(self,label='Loading inventory and checking saved schematic...')
        top.Add(self.status,1,wx.ALIGN_CENTER_VERTICAL)
        box.Add(top,0,wx.EXPAND|wx.ALL,10)
        self.lock_notice=wx.StaticText(self,label='Close schematic before applying. Draft remains in this PCB Editor session.')
        box.Add(self.lock_notice,0,wx.EXPAND|wx.LEFT|wx.RIGHT|wx.BOTTOM,10)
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
        self.discard_btn=wx.Button(self,label='Discard draft')
        self.apply_btn=wx.Button(self,label='Preview / apply to schematic...')
        for btn in (self.choose_btn,self.search_btn,self.exclude_btn,self.clear_btn,self.discard_btn,self.apply_btn):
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
        self.discard_btn.Bind(wx.EVT_BUTTON,self.discard)
        self.apply_btn.Bind(wx.EVT_BUTTON,self.preview)
        self.copies.Bind(wx.EVT_SPINCTRL,self.recalculate)
        self.table.Bind(wx.EVT_LIST_COL_CLICK,self.on_sort)
        self.table.Bind(wx.EVT_LIST_ITEM_SELECTED,self.on_select)
        self.table.Bind(wx.EVT_LIST_ITEM_ACTIVATED,self.activate_row)
        self.Bind(wx.EVT_ACTIVATE,self.on_activate)
        self.sch_warnings=[]
        self.refresh_lock_notice()
        wx.CallAfter(self.start)

    def start(self):
        if self.closed:
            return
        def run():
            try:
                rows=self.load_inventory()
                notice=""
                if isinstance(rows,tuple) and len(rows)==2 and isinstance(rows[1],str): rows,notice=rows
                warnings=saved_schematic_check(self.board_path,self.components)
                try:
                    root=Path(self.board_path).with_suffix('.kicad_sch').resolve()
                    paths=tuple(bom_writeback.read_sheets(root)[0]) if self.board_path else ()
                except (OSError,ValueError):
                    paths=()
                wx.CallAfter(self.loaded,rows,warnings,None,paths,notice)
            except Exception as exc:
                wx.CallAfter(self.loaded,None,[],str(exc))
        threading.Thread(target=run,daemon=True).start()

    def loaded(self,rows,warnings,error,paths=(),notice=""):
        if self.closed:
            return
        if error:
            self.status.SetLabel('Inventory unavailable: '+error)
            self.details.SetValue('No local fallback or project changes made.')
            return
        self.inventory=rows
        self.offline_notice=notice
        self.sch_warnings=warnings
        if paths:
            self.lock_paths=paths
        self.rows=match_bom(self.components,self.inventory,self.copies.GetValue())
        self.restore_draft()
        self.recalculate()

    @staticmethod
    def key(row):
        return tuple(sorted(c.path or c.ref for c in row.components))

    def refresh_lock_notice(self):
        try:
            bom_writeback.locked(self.lock_paths)
            message='Close schematic before applying. Draft remains in this PCB Editor session.'
            color='#555555'
        except (ValueError,OSError):
            message='Schematic editor is open or locked. Stage freely; close BOM and schematic, then reopen BOM to resume draft.'
            color='#9b2525'
        self.lock_notice.SetLabel(message)
        self.lock_notice.SetForegroundColour(wx.Colour(color))

    def on_activate(self,event):
        if not self.closed:
            self.refresh_lock_notice()
        event.Skip()

    def save_draft(self):
        if self.draft_key is None or self.inventory is None or self.applied:
            return
        entries={}
        for row in self.rows:
            key=self.key(row)
            if key in self.staged:
                entries[key]=(component_signature(row),self.staged[key])
            elif key in self.staged_exclusions:
                entries[key]=(component_signature(row),None)
        if entries:
            _DRAFTS[self.draft_key]=(self.copies.GetValue(),entries)
        else:
            _DRAFTS.pop(self.draft_key,None)

    def restore_draft(self):
        draft=_DRAFTS.get(self.draft_key)
        if draft is None:
            return
        copies,entries=draft
        self.copies.SetValue(copies)
        rows={self.key(row):row for row in self.rows}
        candidates={candidate_signature(p):p for p in catalog(self.inventory)}
        skipped=[]
        for key,(signature,old) in entries.items():
            row=rows.get(key)
            if row is None or component_signature(row)!=signature or (old is not None and candidate_signature(old) not in candidates):
                skipped.extend(c[0] for c in signature)
                continue
            if old is None:
                self.staged_exclusions.add(key)
            else:
                self.staged[key]=with_reason(candidates[candidate_signature(old)],old.reason)
        self.draft_notice='Restored {} staged groups from this PCB Editor session.'.format(len(self.staged)+len(self.staged_exclusions))
        if skipped:
            self.draft_notice+=' Changed board or inventory rows require reselection: '+', '.join(skipped)

    def active_row(self):
        i=self.table.GetFirstSelected()
        return self.rows[i] if 0<=i<len(self.rows) else None

    def recalculate(self,event=None):
        if self.inventory is None or self.applying or self.applied:
            return
        old=self.active_row()
        selected_key=self.key(old) if old else None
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
        self.sort_rows()
        from collections import Counter
        counts=Counter(row.status for row in self.rows)
        order=('Exact ID','Multiple exact IDs','Suggested','Review only','Missing','Conflict','ID not found')
        labels=' | '.join('{} {}'.format(counts.pop(k,0),k) for k in order)
        if counts: labels+=' | '+' | '.join('{} {}'.format(v,k) for k,v in sorted(counts.items()))
        self.status.SetLabel((self.offline_notice+'\n' if self.offline_notice else '')+'{} fitted / {} groups; {} excluded; {} required; {} assignments; {} exclusion groups staged\n{}'.format(
             len(self.components),len(self.rows),self.skipped,len(self.components)*copies,len(self.staged),len(self.staged_exclusions),labels))
        self.Layout()
        self.details.SetValue(self.warning_text())
        i=next((i for i,row in enumerate(self.rows) if self.key(row)==selected_key),-1)
        if 0<=i<len(self.rows):
            self.table.Select(i)
            self.show_row(self.rows[i])
        self.update_buttons()
        self.save_draft()
        self.refresh_lock_notice()
        self.Layout()

    def warning_text(self):
        return ((self.draft_notice+'\n\n' if self.draft_notice else '')+'Saved schematic warnings (saved file only; unsaved edits may differ):\n'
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
            ', '.join(p.locations) or '(none)','; '.join(x for x in (p.reason,p.metadata_warning) if x),p.display_description) for p in row.candidates)
        if not row.candidates:
            lines.append('No candidate. Use Find other part or verify the schematic fields.')
        self.details.SetValue('\n'.join(lines)+'\n\n'+self.warning_text())

    def sort_rows(self):
        self._sorting=True
        try:self.rows=self.table_sort.apply(self.table,self.rows,(3,6,7))
        finally:self._sorting=False

    def on_sort(self,event):
        if self.applying:return
        self.table_sort.click(event.GetColumn());self.sort_rows()
        row=self.active_row()
        if row and not self.applied:self.show_row(row)
        self.update_buttons()

    def on_select(self,event):
        if not self.applied and not self._sorting and 0<=event.GetIndex()<len(self.rows):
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
        self.apply_btn.Enable(bool(writable and not self.offline_notice and (self.staged or self.staged_exclusions)))
        self.discard_btn.Enable(bool(writable and (self.staged or self.staged_exclusions)))

    def select_from(self,row,parts,query=None):
        if not parts and query is None:
            wx.MessageBox('No matching inventory parts.','BOM',wx.OK|wx.ICON_INFORMATION,self)
            return
        all_parts=[with_reason(p,'Manual choice; verify compatibility') for p in catalog(self.inventory)]
        picker=PartPicker(self,', '.join(c.ref for c in row.components),parts,query,all_parts=all_parts)
        try:
            if picker.ShowModal()!=wx.ID_OK or picker.GetValue() is None:
                return
            self.staged[self.key(row)]=picker.GetValue()
        finally:
            picker.Destroy()
        self.recalculate()

    def activate_row(self,event=None):
        row=self.active_row()
        if row and row.candidates and row.status!='Review only':
            self.choose()
        elif row:
            self.search()

    def choose(self,event=None):
        row=self.active_row()
        if row and row.candidates and self.key(row) not in self.staged_exclusions and not self.applying and not self.applied:
            self.select_from(row,row.candidates)

    def search(self,event=None):
        row=self.active_row()
        if row is None or self.key(row) in self.staged_exclusions or self.applying or self.applied:
            return
        c=row.components[0]
        size=package_size(c.footprint)
        value=c.value.replace('/',' ') if passive_kind(c) else c.value
        query=' '.join(x for x in (value,size) if x).strip()
        parts=[with_reason(p,'Manual choice; verify compatibility') for p in catalog(self.inventory)]
        self.select_from(row,parts,query)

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

    def discard(self,event=None):
        if self.applying or self.applied or not (self.staged or self.staged_exclusions):
            return
        if wx.MessageBox('Discard all staged assignments and exclusions? No schematic will change.', 'Discard BOM draft',wx.YES_NO|wx.NO_DEFAULT|wx.ICON_QUESTION,self)==wx.YES:
            self.staged.clear()
            self.staged_exclusions.clear()
            self.draft_notice='Draft discarded.'
            self.recalculate()

    def preview(self,event=None):
        if self.offline_notice or self.applying or self.applied or not (self.staged or self.staged_exclusions):
            return
        assignments=[(c,self.staged[self.key(row)]) for row in self.rows
                     if self.key(row) in self.staged for c in row.components]
        exclusions=[c for row in self.rows if self.key(row) in self.staged_exclusions for c in row.components]
        try:
            plan=bom_writeback.prepare(self.board_path,assignments,exclusions)
        except Exception as exc:
            self.save_draft()
            self.refresh_lock_notice()
            wx.MessageBox(str(exc)+'\n\nStaging is retained. Close BOM and schematic, then reopen BOM in this same PCB Editor session.', 'Cannot safely update schematic',wx.OK|wx.ICON_WARNING,self)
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
        _DRAFTS.pop(self.draft_key,None)
        self.status.SetLabel('Updated {} schematic fields. Reopen schematic and use F8 to update the PCB.'.format(count))
        self.details.SetValue('Backup: '+str(backup)+'\nNo DNP, on-board, footprint, value, net, PCB or inventory changes.\n'
                              'Close this dialog, reopen the schematic and use Update PCB from Schematic (F8).')
        self.update_buttons()

    def on_close(self,event):
        if self.applying:
            if isinstance(event,wx.CloseEvent) and event.CanVeto():
                event.Veto()
            return
        self.save_draft()
        self.closed=True
        if self.IsModal():
            self.EndModal(wx.ID_CLOSE)
        else:
            self.Destroy()
