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
    if os.path.exists("/tmp/submissions.zip") or 1:
        T=os.environ.get("RUNNER_TEMP","/tmp"); s=zipfile.ZipFile(T+"/submissions.zip")
        for t,c in dict(DUK=1326160,C=831001,PLD=1045609,SYY=2134688).items():
            j=json.loads(s.read(f"CIK{c:010d}.json")); f=u.periodic(j)[:3]; print(t,j.get("sic"),j.get("formerNames"),f)
            if f and t in("DUK","PLD"):
                try:
                    a=f[0]; x=u.fetch(f"https://www.sec.gov/Archives/edgar/data/{c}/{a[0].replace('-','')}/{a[4][:-4]}_htm.xml"); save("inst_"+t,x)
                except Exception as e: print(e)
    sys.exit(r)
