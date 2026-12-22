import sys, os, faulthandler, time, zipfile, re, collections, json, gzip, pathlib
faulthandler.dump_traceback_later(150, repeat=True)
sys.path.insert(0,"scripts")
O=pathlib.Path("probe"); O.mkdir(exist_ok=True)
def save(n,b): (O/(n+".gz")).write_bytes(gzip.compress(b,9))
if __name__=="__main__":
    if sys.argv[1]=="tw":
        import fin_tw as t
        p=t.download(2026,3,"/tmp"); print("dl",time.process_time(),flush=True)
        z=zipfile.ZipFile(p); ch=t.choose(z.namelist()); K=collections.Counter(c for _,c in ch.values()); print(K, [n for n in z.namelist() if not t.NAME.search(n)][:10],flush=True)
        C=collections.defaultdict(collections.Counter); s=0; got=collections.Counter()
        for code,(n,cat) in sorted(ch.items()):
            if cat!="ci":
                h=z.read(n).decode("utf-8","replace")
                for x in set(re.findall(r'<ix:nonFraction name="([^"]+)"',h)):
                    if not x.startswith(("tifrs-notes","tifrs-ar")): C[cat][x]+=1
                if got[cat]<2: got[cat]+=1; save("x_"+n,h.encode())
        save("tags",json.dumps({k:v.most_common() for k,v in C.items()}).encode()); print("tags ok",flush=True)
        import runpy; sys.exit(t.main())
    import fin_us as u
    print(u.SUBS_URL,flush=True); r=u.main()
    T=os.environ.get("RUNNER_TEMP","/tmp"); z=zipfile.ZipFile(T+"/companyfacts.zip"); by=u.universe(u.fetch(u.TICKERS_URL)); cik={t:c for c,v in by.items() for t,_,_ in v}
    for t in "OGS MTH APA MC AMH CLSK BKNG VTRS BDX CNK AGNC T DOV GEHC LEN SEIC WGO AAMI TRUP AMT CMG DDOG PLTR CRM NOW".split():
        try:
            g=json.loads(z.read(f"CIK{cik[t]:010d}.json"))["facts"]["us-gaap"]; hi=max(d["end"] for c in g.values() for l in c["units"].values() for d in l if d["form"] in("10-Q","10-K"))
            print("@@",t,hi,[(c,l[-1]["val"]) for c,b in g.items() for un,l in b["units"].items() if l[-1]["end"]==hi and un=="USD" and re.search("^Revenue|RevenueNet|NetIncome|^ProfitLoss$|OperatingActivities|^Assets$|DebtC|DebtN|LongTermDebt|Notes|Borrowings|CommercialPaper|^Stockholders|PaymentsToAcquireP",c)])
        except Exception as e: print(t,repr(e))
    sys.exit(r)
