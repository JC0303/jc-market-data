import os, re, time, zipfile, requests, json
H={"User-Agent":"Mozilla/5.0 (jc-market-data research; github.com/JC0303/jc-market-data)"}
def show(n,f):
    t=time.time()
    try: print("##",n,f(),round(time.time()-t,1),"s",flush=True)
    except Exception as e: print("##",n,"ERR",type(e).__name__,str(e)[:200],flush=True)
def csvp(u):
    def f():
        r=requests.get(u,headers=H,timeout=60); x=r.content.decode("utf-8-sig","replace"); L=x.splitlines()
        return r.status_code,len(r.content),len(L),L[:2]
    return f
for m in ("L","O","R"):
    for t in ("06","07"):
        for k in ("ci","basi","bd","fh","ins","mim"):
            show(f"{t}_{m}_{k}",csvp(f"https://mopsfin.twse.com.tw/opendata/t187ap{t}_{m}_{k}.csv"))
for host in ("mopsov.twse.com.tw","mops.twse.com.tw"):
    for a in ("t163sb04","t163sb05","t163sb20"):
        def f():
            r=requests.post(f"https://{host}/mops/web/ajax_{a}",headers=H,timeout=90,data=dict(encodeURIComponent=1,step=1,firstin=1,off=1,isQuery="Y",TYPEK="sii",year="115",season="03"))
            r.encoding="utf-8"; x=re.sub(r"\s+"," ",re.sub(r"<[^>]+>"," ",r.text)); return r.status_code,len(r.content),r.text.count("<tr"),x[:500]
        show(host+a,f); time.sleep(4)
def dl(u,p,h):
    r=requests.get(u,headers=h,timeout=120,stream=True); n=0
    with open(p,"wb") as o:
        for c in r.iter_content(1<<20): o.write(c); n+=len(c)
    return r.status_code,r.headers.get("content-type"),n
for host in ("mopsov.twse.com.tw","mops.twse.com.tw"):
    for y,q in ((2026,3),(2025,4)):
        u=f"https://{host}/server-java/FileDownLoad?step=9&functionName=t203sb02&filePath=/ifrs/{y}/&fileName=tifrs-{y}Q{q}.zip"
        def g():
            s=dl(u,"/tmp/t.zip",H)
            if s[2]<100000: return s,open("/tmp/t.zip","rb").read(400)
            z=zipfile.ZipFile("/tmp/t.zip"); i=z.infolist(); return s,len(i),[(e.filename,e.file_size) for e in i[:8]],sum(e.file_size for e in i)
        show(u,g)
S={"User-Agent":os.environ["SEC_UA"],"Accept-Encoding":"gzip"}
def s():
    a=dl("https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip","/tmp/s.zip",{"User-Agent":os.environ["SEC_UA"]})
    if a[2]<1e6: return a,open("/tmp/s.zip","rb").read(400)
    z=zipfile.ZipFile("/tmp/s.zip"); i=z.infolist(); return a,len(i),sum(e.file_size for e in i)
show("sec bulk",s)
os.system("df -h / | tail -1")
