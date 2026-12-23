import csv, json, sys, datetime as dt
sys.path.insert(0,'scripts')
import fin_tw as tw
raw=[]; om=tw.merge; ob=tw.build
def merge(store, parsed):
    parsed=list(parsed); raw.append(parsed); om(store, parsed)
def build(store, universe, today):
    res={}
    keep=("ticker","name","market","status","net_income_ttm","revenue_ttm","operating_income_ttm","operating_cash_flow_ttm","free_cash_flow_ttm","missing")
    for t in (1e9,0.05,0.02,0.01,0.005,0.001,0.0):
        tw.RESTATED=t; s={}
        for p in raw: om(s,p)
        _,l=ob(s,universe,today)
        res[t]=[{k:r.get(k) for k in keep} for r in l]
    json.dump(res,open('results/_probe.json','w'),ensure_ascii=False)
    tw.RESTATED=0.005
    return ob(store,universe,today)
tw.merge=merge; tw.build=build
if __name__=="__main__": sys.exit(tw.main())
