"""Sortable wx report headers with stable row identity and natural numeric ordering."""
from decimal import Decimal, InvalidOperation
import re


def sort_key(value,numeric=False):
    text=str(value if value is not None else '').strip()
    if numeric:
        try:
            n=Decimal(text.replace(',',''))
            if n.is_finite():return (0,n)
        except InvalidOperation:pass
    return (1,tuple((0,int(x)) if x.isdigit() else (1,x.casefold())
                   for x in re.split(r'(\d+)',text) if x))


class ReportSort:
    def __init__(self):
        self.column=None
        self.ascending=True

    def click(self,column):
        if self.column==column:self.ascending=not self.ascending
        else:self.column=column;self.ascending=True

    def apply(self,ctrl,items,numeric_columns=()):
        if self.column is None or self.column>=ctrl.GetColumnCount():return list(items)
        assert len(items)==ctrl.GetItemCount()
        keys=[]
        for i in range(len(items)):
            keys.append(sort_key(ctrl.GetItemText(i,self.column),self.column in numeric_columns))
            ctrl.SetItemData(i,i+1)
        def compare(a,b):
            ka,kb=keys[a-1],keys[b-1]
            result=(ka>kb)-(ka<kb)
            return (result if self.ascending else -result) or ((a>b)-(a<b))
        if items:ctrl.SortItems(compare)
        order=[ctrl.GetItemData(i)-1 for i in range(len(items))]
        if sorted(order)!=list(range(len(items))):
            raise RuntimeError('Report sort lost row identity.')
        for i in range(ctrl.GetColumnCount()):
            header=ctrl.GetColumn(i); name=header.GetText().removesuffix(' \u2191').removesuffix(' \u2193')
            if i==self.column:name+=' \u2191' if self.ascending else ' \u2193'
            header.SetText(name);ctrl.SetColumn(i,header)
        return [items[i] for i in order]
