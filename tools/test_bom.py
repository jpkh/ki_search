"""BOM regression: passive values, stock lots, board snapshot, real wx window."""
import sys
import importlib
import importlib.util
import pathlib
import tempfile
import unittest
import wx

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('bom_launcher',ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
# A separate package alias prevents plugin registration.
ui=launcher.load_ui(ROOT/'tools'/'nonexistent-bom-test-settings.json')
core=importlib.import_module(launcher.PACKAGE+'.bom_core')
adapter=importlib.import_module(launcher.PACKAGE+'.bom_board')
dialogmod=importlib.import_module(launcher.PACKAGE+'.bom_dialog')
R='Resistor_SMD:R_0402_1005Metric'
C='Capacitor_SMD:C_0603_1608Metric'


def row(i,pn,mpn,pkg,fp,desc,qty,location='',supplier='LCSC'):
    return (i,pn,mpn,'Maker',pkg,fp,desc,qty,0,0,location,1 if location else None,
            1,'order.csv',supplier,'standard_package','','')


class BOMTest(unittest.TestCase):
    def test_exact_and_stock(self):
        components=[core.Component('R1','4.7k',R,{'LCSC':'C1'}),
                    core.Component('R2','4.7k',R,{'LCSC':'C1'})]
        rows=[row(1,'C1','RES','0402',R,'4.7kΩ Resistors',3,'BU1'),
              row(2,'C1','RES','0402',R,'4.7kΩ Resistors',6,''),
              row(3,'C1','RES','0402',R,'4.7kΩ Resistors',3,'BU2')]
        result=core.match_bom(components,rows,4)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].status,'Exact ID')
        p=result[0].candidates[0]
        self.assertEqual((p.located,p.unlocated,p.locations),(6,6,('BU1','BU2')))
        self.assertIn('Purchased quantity sufficient; storage location unassigned', result[0].warnings)
        self.assertEqual(len(result[0].components),2)

    def test_passive_suggestions(self):
        rows=[row(1,'C1','RES','0402',R,'4.7kΩ Chip Resistor',12,'BU1'),
              row(2,'C2','RES2','0603','x','4.7kΩ Chip Resistor',12,'BU1'),
              row(3,'C3','CAP','0603',C,'16V 100nF X7R MLCC',10,'BU2'),
              row(4,'C4','CAP2','0603',C,'6.3V 100nF X7R MLCC',10,'BU2'),
              row(5,'C5','CAP3','0603',C,'25V 1uF X7R MLCC',10,'BU2'),
              row(6,'C6','CAP4','0603',C,'25V 0.1uF X7R MLCC',10,'BU2')]
        result=core.match_bom([core.Component('R1','4k7',R,{}),
                    core.Component('C1','100nF/16V',C,{})],rows)
        self.assertEqual(result[0].status,'Suggested')
        self.assertEqual([x.pn for x in result[0].candidates],['C1'])
        self.assertEqual({x.pn for x in result[1].candidates},{'C3','C6'})
        self.assertNotEqual(core.passive_value('1M','R'),core.passive_value('1m','R'))

    def test_kilovolt_and_availability(self):
        self.assertEqual(core.voltage('1nF/2kV'),2000)
        self.assertEqual(core.voltage('2000V 2 kV'),2000)
        rows=[row(1,'C1','HV','0603',C,'2kV 1nF MLCC',10,''),
              row(2,'C2','LV','0603',C,'50V 1nF MLCC',20,'BU1')]
        result=core.match_bom([core.Component('C1','1nF/2kV',C,{})],rows)[0]
        self.assertEqual([p.pn for p in result.candidates],['C1'])
        self.assertIn('Purchased quantity sufficient; storage location unassigned',result.warnings)
        self.assertEqual(core.availability_warning(result.candidates,11),'Estimated total purchase quantity below required')

    def test_inductor_suggestions(self):
        fp='Inductor_SMD:L_1008_2520Metric'
        c=core.Component('L1','1.5uH',fp,{})
        rows=[row(1,'C1','IND1','1008','','3.7A 1.5uH 44mΩ 1008 Fixed Inductors',100,''),
              row(2,'C2','IND2','1008','','1500nH Fixed Inductors',2,'BU1'),
              row(3,'C3','IND3','1008','','15uH Fixed Inductors',10,'BU1'),
              row(4,'C4','IND4','0805','','1.5uH Fixed Inductors',10,'BU1'),
              row(5,'C5','BEAD','1008','','1.5uH Ferrite Beads',10,'BU1')]
        result=core.match_bom([c],rows)[0]
        self.assertEqual(result.status,'Suggested')
        self.assertEqual({p.pn for p in result.candidates},{'C1','C2'})
        self.assertEqual(core.package_size(fp),'1008')
        self.assertEqual(core.passive_value('1.5µH','L'),core.passive_value('1500nH','L'))
        self.assertIn('Inventory footprint unverified',result.warnings)
        self.assertIn('Verify inductor current/DCR/type',result.warnings)

    def test_lot_description_grouping_and_conflict(self):
        target=core.Component('R17','75R',R,{})
        rows=[row(1,'C25133','0402WGF750JTCE','0402',R,'62.5mW Thick Film Resistors 50V 75\u03a9 0402 Chip Resistor',10000),
              row(2,'C25133','0402WGF750JTCE','0402',R,'62.5mW Thick Film Resistor 50V 75\u03a9 0402 Chip Resistor',11000)]
        m=core.match_bom([target],rows)[0]
        self.assertEqual(m.status,'Suggested');self.assertEqual(m.candidates[0].pn,'C25133')
        self.assertEqual(m.candidates[0].unlocated,21000)
        self.assertFalse(m.candidates[0].metadata_warning)
        self.assertEqual(len(m.candidates[0].lot_rows),2)
        changed=rows+[row(3,'C25133','0402WGF750JTCE','0402',R,'100\u03a9 Chip Resistor',10000)]
        c=core.catalog(changed)[0]
        self.assertTrue(c.metadata_warning);self.assertEqual(core.match_bom([target],changed)[0].status,'Missing')
        self.assertTrue(core.passive_lot_conflict(target,c))
        # True variations with a common nominal remain visible, review only.
        changed=rows+[row(3,'C25133','0402WGF750JTCE','0402',R,'75\u03a9 25V Chip Resistor',1000)]
        m=core.match_bom([target],changed)[0];self.assertEqual(m.status,'Review only');self.assertEqual(m.candidates[0].pn,'C25133')

    def test_fixed_ldo_candidates(self):
        fp='Package_TO_SOT_SMD:SOT-23-5'
        rows=[row(1,'C176944','AP2112K-1.8TRG1','SOT-25','','1.8V Positive Fixed Voltage Regulators - Linear',12),
              row(2,'C460310','AP2112K-1.2TRG1','SOT-25','','600mA Fixed 1.2V Positive 6V Voltage Regulators - Linear',12),
              row(3,'C23380830','AP2112K-3.3TRG1','SOT-23-5','','3.3V Positive Fixed LDO Regulators',12),
              row(4,'C668215','TP4054','SOT-23-5L','','4.2V~6.5V Lithium Battery 1 500mA Battery Chargers ICs',12),
              row(5,'C_OTHER','OTHER123','SOT-23-5','','6V input 0.9V fixed positive output LDO',12),
              row(6,'C_UNKNOWN','UNKNOWN123','SOT-23-5','','6V input LDO',12),
              row(7,'C_INPUT','UNKNOWN456','SOT-23-5','','0.9V input LDO',12)]
        ti=list(row(8,'C2861883','TLV75709PDBVR','SOT-23-5','','Linear Voltage Regulator IC Positive Fixed 1 Output 1A SOT-23-5',12));ti[3]='TI';rows.append(tuple(ti))
        cs=[core.Component('U12','AP2112K-1.8',fp,{}),core.Component('U10','AP2112K-1.2',fp,{}),core.Component('U11','LDO 0.9v',fp,{'Description':'600mA low dropout linear regulator, 2.5V-6V input voltage range, 0.9V fixed positive output'})]
        results=core.match_bom(cs,rows)
        self.assertEqual([x.status for x in results],['Review only']*3)
        self.assertEqual([p.pn for p in results[0].candidates],['C176944'])
        self.assertEqual([p.pn for p in results[1].candidates],['C460310'])
        self.assertEqual({p.pn for p in results[2].candidates},{'C2861883','C_OTHER'})
        parts={p.pn:p for p in core.catalog(rows)}
        self.assertTrue(core.regulator_conflict(cs[0],parts['C23380830']))
        assigned=core.Component('U12','AP2112K-1.8',fp,{'MPN':'AP2112K-3.3TRG1'})
        self.assertTrue(core.regulator_conflict(assigned,parts['C23380830']))
        self.assertIn('Selected regulator output voltage differs',core.match_bom([assigned],rows)[0].warnings)
        self.assertTrue(core.regulator_conflict(cs[2],parts['C668215']))
        self.assertFalse(core.regulator_conflict(cs[2],parts['C2861883']))
        self.assertEqual(core.output_voltage('900mV output voltage'),core.Decimal('0.9'))

    def test_generic_review_candidates_not_exact(self):
        cases=[(core.Component('U1','ABC123-1.2V','Package_TO_SOT_SMD:SOT-23-5',{}),row(1,'C1','ABC123K-1.2','SOT-23-5','','1.2V Fixed LDO Voltage Regulators',12,'BU1')),
               (core.Component('Q1','NPN','Package_TO_SOT_SMD:SOT-23',{}),row(2,'C2','TR123','SOT-23','','Bipolar Transistors',12,'BU1')),
               (core.Component('D1','Schottky','Diode_SMD:D_SOD-123',{}),row(3,'C3','DIODE1','SOD-123','','Schottky Diodes',12,'BU1')),
               (core.Component('D2','LED','LED_SMD:LED_0603_1608Metric',{}),row(4,'C4','LED1','0603','','Light Emitting Diodes - LED',12,'BU1')),
               (core.Component('Y1','24MHz','Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm',{}),row(5,'C5','XTAL1','SMD3225-4P','','24MHz Crystals',12,'BU1')),
               (core.Component('J1','Connector','Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical',{}),row(6,'C6','CONN1','P=2.54mm','','Pin Headers',12,'BU1')),
               (core.Component('X1','Custom','Custom:SpecialFootprint',{}),row(7,'C7','SPECIAL','unknown','Custom:SpecialFootprint','Special parts',12,'BU1'))]
        for c,r in cases:
            match=core.match_bom([c],[r])[0]
            self.assertEqual(match.status,'Review only',(c,match))
            self.assertEqual([x.pn for x in match.candidates],[r[1]])
            self.assertIn('Review only: no confirmed electrical match',match.warnings)
        jack=core.Component('J2','RJ45_LED','Connector_RJ:RJ45_Horizontal',{})
        rows=[row(8,'C8','JACK','Through Hole','','RJ45 Receptacle Ethernet Connectors',12,'BU1')]
        self.assertEqual(core.match_bom([jack],rows)[0].status,'Review only')
        regulator=core.Component('U2','ABC1117-3.3','Package_TO_SOT_SMD:SOT-223-3_TabPin2',{})
        rows=[row(11,'C11','ABC1117MPX-3.3','SOT-223-4','','3.3V Voltage Regulators',12,'BU1')]
        self.assertEqual(core.match_bom([regulator],rows)[0].status,'Review only')
        wrong=row(9,'C9','ABC123K-1.2','SOT-23-6','','LDO Voltage Regulators',12,'BU1')
        self.assertFalse(core.match_bom([cases[0][0]],[wrong])[0].candidates)
        wrongfreq=row(10,'C10','XTAL2','SMD3225-4P','','25MHz Crystals',12,'BU1')
        self.assertFalse(core.match_bom([cases[4][0]],[wrongfreq])[0].candidates)

    def test_conflict_and_missing_fp(self):
        c=core.Component('U1','MCU','',{'LCSC':'C1','MPN':'WRONG'})
        rows=[row(1,'C1','RIGHT','QFN','Package:QFN','IC',10,'BU1')]
        match=core.match_bom([c],rows)[0]
        self.assertEqual(match.status,'Conflict')
        self.assertFalse(match.candidates)
        self.assertIn('Missing footprint ID',match.warnings)

    def test_explicit_value_and_voltage_warning(self):
        rows=[row(1,'C1','CAP','0603',C,'6.3V 1uF X7R MLCC',10,'BU2')]
        result=core.match_bom([core.Component('C1','100nF/16V',C,{'LCSC':'C1'})],rows)[0]
        self.assertEqual(result.status,'Exact ID')
        self.assertIn('Inventory nominal value differs',result.warnings)
        self.assertIn('Inventory voltage rating below required',result.warnings)
        result=core.match_bom([core.Component('U1','CAP','Package:X',{})],rows)[0]
        self.assertEqual(result.status,'Missing') # Generic value is not a part code.
        result=core.match_bom([core.Component('U1','XYZ123','Package:X',{})],
            [row(3,'C7','XYZ123','QFN','Package:X','IC',4,'BU1')])[0]
        self.assertEqual(result.status,'Exact ID')

    def test_schematic_missing(self):
        xml=b'''<export><components><comp ref="R1"><footprint/></comp>
        <comp ref="R2"><property name="dnp"/><footprint/></comp>
        <comp ref="R3"><footprint>Device:X</footprint></comp>
        <comp ref="R4"><property name="exclude_from_board"/></comp>
        </components></export>'''
        warnings=adapter.schematic_warnings(xml,[])
        self.assertEqual(len(warnings),2)
        self.assertIn('R1: schematic symbol has no assigned footprint',warnings)
        self.assertTrue(warnings[1].startswith('R3:'))

    def test_session_draft_and_lock_notice(self):
        from unittest.mock import patch
        app=wx.GetApp() or wx.App(False)
        with tempfile.TemporaryDirectory() as td:
            board=pathlib.Path(td)/'draft.kicad_pcb'; board.touch()
            board.with_suffix('.kicad_sch').write_text('(kicad_sch (uuid root))',encoding='utf-8')
            lock=board.with_suffix('.kicad_sch.lck'); lock.touch()
            cs=(core.Component('R1','4.7k',R,{},'/r1'),core.Component('U1','UNKNOWN','Package:IC',{},'/u1'))
            data=[row(1,'C1','RES','0402',R,'4.7k\u03a9 Chip Resistor',12,'BU1')]
            scope=('local','testdb'); snap=(str(board),cs,0)
            with patch.object(wx,'CallAfter',lambda *args:None):
                d=dialogmod.BOMDialog(None,snap,lambda:data,scope)
                try:
                    d.loaded(data,[],None)
                    self.assertIn('open or locked',d.lock_notice.GetLabel())
                    d.table.Select(0); m=d.rows[0]; d.staged[d.key(m)]=m.candidates[0]; d.recalculate()
                    d.table.Select(1)
                    with patch.object(d,'search') as search:
                        d.activate_row(); search.assert_called_once()
                    d.exclude(); self.assertEqual(len(d.staged_exclusions),1)
                    with patch.object(wx,'MessageBox') as warn:
                        d.preview(); self.assertIn('Close the Schematic Editor',warn.call_args.args[0]); self.assertIn('Staging is retained',warn.call_args.args[0])
                    self.assertEqual(len(d.staged),1)
                finally:
                    d.closed=True;d.Destroy()
                lock.unlink()
                d2=dialogmod.BOMDialog(None,snap,lambda:data,scope)
                try:
                    d2.loaded(data,[],None)
                    self.assertEqual(len(d2.staged),1)
                    self.assertEqual(len(d2.staged_exclusions),1)
                    self.assertIn('Restored 2',d2.draft_notice)
                    evt=wx.ListEvent(wx.EVT_LIST_COL_CLICK.typeId,d2.table.GetId());evt.SetColumn(0)
                    d2.on_sort(evt);d2.on_sort(evt)
                    self.assertEqual(d2.rows[0].components[0].ref,'U1')
                    self.assertEqual(d2.table.GetItemText(0,0),'U1')
                    self.assertIn(d2.key(d2.rows[0]),d2.staged_exclusions)
                    self.assertIn(d2.key(d2.rows[1]),d2.staged)

                    self.assertNotIn('open or locked',d2.lock_notice.GetLabel())
                    with patch.object(wx,'MessageBox',return_value=wx.YES):d2.discard()
                    self.assertFalse(d2.staged);self.assertFalse(d2.staged_exclusions)
                    self.assertNotIn(d2.draft_key,dialogmod._DRAFTS)
                finally:
                    d2.closed=True;d2.Destroy()

    def test_real_kicad_and_wx(self):
        # Import pcbnew only in this test, after the standalone tests run.
        import pcbnew as p
        from unittest.mock import patch
        logger=importlib.import_module(launcher.PACKAGE+'.log_util')
        # Actual KiCad 10 bindings lack GetKernel(); log must not raise.
        with patch('builtins.print') as output:
            logger.log_message('test logging')
            output.assert_called_once_with('[KI-Search] [INFO] test logging')
        # Simulate the installed package's real __init__ path, with registration
        # stubbed only to avoid registering a standalone test process in KiCad.
        registration_spec=importlib.util.spec_from_file_location(
            '_ki_search_registration_test',ROOT/'plugins/__init__.py',
            submodule_search_locations=[str(ROOT/'plugins')])
        registered=importlib.util.module_from_spec(registration_spec)
        sys.modules[registration_spec.name]=registered
        with patch.object(p.ActionPlugin,'register') as register:
            registration_spec.loader.exec_module(registered)
            register.assert_called_once()
            self.assertIsNotNone(registered.plugin)
        board=p.BOARD()
        def add(ref,dnp=False,excluded=False):
            fp=p.FOOTPRINT(board);board.Add(fp)
            fp.SetReference(ref);fp.SetValue('4.7k')
            fp.SetFPIDAsString(R)
            fp.SetDNP(dnp);fp.SetExcludedFromBOM(excluded)
            return fp
        add('R1'); add('R2',dnp=True); add('R3',excluded=True)
        s=adapter.snapshot(board)
        self.assertEqual(len(s[1]),1)
        self.assertEqual(s[2],2)
        self.assertEqual(s[1][0].footprint,R)
        app=wx.GetApp() or wx.App(False)
        d=dialogmod.BOMDialog(None,s,lambda:[])
        try:
            d.loaded([row(1,'C1','RES','0402',R,'4.7kΩ Chip Resistors',12,'BU1')],[],None)
            self.assertEqual(d.table.GetItemCount(),1)
            self.assertEqual(d.table.GetItemText(0,4),'Suggested')
            d.copies.SetValue(20); d.recalculate()
            self.assertEqual(d.table.GetItemText(0,3),'20')
            self.assertTrue('quantity below' in d.table.GetItemText(0,8))
            d.table.Select(0)
            from unittest.mock import patch
            class FakePicker:
                def __init__(self,parent,refs,parts,query=None,all_parts=None): self.value=parts[0]
                def ShowModal(self): return wx.ID_OK
                def GetValue(self): return self.value
                def Destroy(self): pass
            with patch.object(dialogmod,'PartPicker',FakePicker):
                d.choose()
            self.assertEqual(len(d.staged),1)
            self.assertEqual(d.table.GetItemText(0,4),'Staged')
            self.assertTrue(d.apply_btn.IsEnabled())
            d.clear()
            self.assertFalse(d.staged)
            d.table.Select(0)
            d.exclude()
            self.assertEqual(len(d.staged_exclusions),1)
            self.assertEqual(d.table.GetItemText(0,4),'Exclude staged')
            self.assertTrue(d.apply_btn.IsEnabled())
            self.assertFalse(d.choose_btn.IsEnabled())
            d.clear()
            self.assertFalse(d.staged_exclusions)
            d.offline_notice='OFFLINE / READ ONLY | Verified test timestamp'
            d.recalculate()
            self.assertIn('OFFLINE / READ ONLY',d.status.GetLabel())
            d.table.Select(0)
            self.assertTrue(d.search_btn.IsEnabled())
            d.exclude()
            self.assertFalse(d.apply_btn.IsEnabled())
        finally:
            d.closed=True
            d.Destroy()
        with tempfile.TemporaryDirectory() as tmp:
            import json
            f=pathlib.Path(tmp)/'settings.json'
            f.write_text(json.dumps({'db_path':tmp}),encoding='utf-8')
            ui2=launcher.load_ui(f)
            importlib.import_module(launcher.PACKAGE+".importer").ensure_schema(str(pathlib.Path(tmp)/"components.db"))
            standalone=ui2.SearchDialog(None)
            plugin=ui2.SearchDialog(None,board_provider=lambda:board)
            try:
                self.assertFalse(standalone.bom_btn.IsShown())
                self.assertTrue(plugin.bom_btn.IsShown())
                wx.YieldIfNeeded()
                actual=importlib.import_module(launcher.PACKAGE+'.bom_dialog')
                opened=[]
                def accept_modal(self):
                    opened.append(self)
                    self.loaded([],[],None)
                    return wx.ID_CANCEL
                # Actual button event, real construction, no live editor needed.
                with patch.object(actual.BOMDialog,'ShowModal',accept_modal), patch.object(wx,'CallAfter',lambda fn,*args: None):
                    evt=wx.CommandEvent(wx.EVT_BUTTON.typeId,plugin.bom_btn.GetId())
                    plugin.bom_btn.ProcessEvent(evt)
                self.assertEqual(len(opened),1)
                self.assertTrue(plugin.bom_btn.IsEnabled())
                with patch.object(actual,'BOMDialog',side_effect=RuntimeError('test construction failure')), patch.object(wx,'MessageBox') as warning, patch.object(ui2.traceback,'print_exc'):
                    plugin.bom_btn.ProcessEvent(evt)
                    self.assertIn('test construction failure',warning.call_args.args[0])
                self.assertTrue(plugin.bom_btn.IsEnabled())
                observed=[]
                def close_real():
                    for child in wx.GetTopLevelWindows():
                        if isinstance(child,actual.BOMDialog) and child.IsModal():
                            observed.append(child.IsShown())
                            child.closed=True
                            child.EndModal(wx.ID_CANCEL)
                # The actual modal nesting is important: the installed
                # ActionPlugin itself shows SearchDialog with ShowModal.
                def click_real():
                    wx.CallLater(150,close_real)
                    plugin.bom_btn.ProcessEvent(evt)
                    plugin.EndModal(wx.ID_CANCEL)
                wx.CallAfter(click_real)
                self.assertEqual(plugin.ShowModal(),wx.ID_CANCEL)
                self.assertEqual(observed,[True])
            finally:
                standalone.Destroy();plugin.Destroy()



if __name__=='__main__':
    unittest.main()
