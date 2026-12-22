import sys, pathlib, collections, time, requests
sys.path.insert(0,"scripts")
import fin_tw as t
O=pathlib.Path("probe"); O.mkdir(exist_ok=True)
for a in ("t187ap06","t187ap07") if sys.argv[1]=="tw" else ():
    for m in "LO":
        for c in ("ci","basi","bd","fh","ins","mim"):
            n=f"{a}_{m}_{c}.csv"
            try:
                r=requests.get("https://mopsfin.twse.com.tw/opendata/"+n,headers=t.HDR,timeout=40); r.raise_for_status(); (O/n).write_bytes(r.content); print(n,len(r.content),flush=True)
            except Exception as e: print(n,type(e).__name__,flush=True)
M=collections.Counter(); old=t.build
def build(store,u,today):
    print(collections.Counter(c["info"].get("Market") for c in store.values()),flush=True); return old(store,u,today)
t.build=build
if __name__=="__main__" and sys.argv[1]=="us":
    import fin_us; sys.exit(fin_us.main())
if __name__=="__main__":
    s=time.time(); r=t.main(); print("secs",time.time()-s); sys.exit(r)
