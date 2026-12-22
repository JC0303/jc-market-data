import os, re, time, zipfile, requests, gzip, pathlib, csv, collections, json
H={"User-Agent":"Mozilla/5.0 (jc-market-data research; github.com/JC0303/jc-market-data)"}
O=pathlib.Path("probe"); O.mkdir(exist_ok=True)
def save(n,b): (O/(n+".gz")).write_bytes(gzip.compress(b,9))
for u in ("https://mopsov.twse.com.tw/mops/web/t203sb02","https://mopsov.twse.com.tw/mops/web/ajax_t203sb02"):
    for kw in ({}, {"data":dict(encodeURIComponent=1,step=1,firstin=1,off=1)}):
        try:
            r=requests.request("POST" if kw else "GET",u,headers=H,timeout=60,**kw); print(u,r.status_code,len(r.content)); r.encoding="utf-8"
            print(re.findall(r"[^\"' ]*(?:FileDownLoad|\.zip|tifrs)[^\"' ]*",r.text)[:20]); save("t203_"+u[-8:]+str(len(kw)),r.content)
        except Exception as e: print(u,e)
        time.sleep(2)
def dl(u,p,h):
    r=requests.get(u,headers=h,timeout=60,stream=True); n=0
    with open(p,"wb") as o:
        for c in r.iter_content(1<<20): o.write(c); n+=len(c)
    return r.status_code,n
for u in ("https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&functionName=t203sb02&filePath=/ifrs/2026/&fileName=tifrs-2026Q2.zip","https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&functionName=t203sb02&filePath=/home/html/nas/ifrs/2026/&fileName=tifrs-2026Q3.zip","https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&fileName=tifrs-2026Q3.zip&filePath=/home/html/nas/ifrs/2026/"):
    try: 
        s=dl(u,"/tmp/t.zip",H); print(u[-70:],s)
        if s[1]>1e5:
            z=zipfile.ZipFile("/tmp/t.zip"); i=z.infolist(); print(len(i),[(e.filename,e.file_size) for e in i[:6]],sum(e.file_size for e in i))
            for e in i:
                if "2330" in e.filename or "3036" in e.filename: print(e.filename); save("x_"+e.filename.split("/")[-1],z.read(e))
            break
    except Exception as e: print(u,e)
r=requests.get("https://mopsov.twse.com.tw/server-java/t164sb01?step=1&CO_ID=3036&SYEAR=2026&SSEASON=3&REPORT_ID=C",headers=H,timeout=60); print("t164",r.status_code,len(r.content)); save("t164_3036",r.content)
for t in ("sii","otc","rotc","pub"):
    for a in ("t163sb04","t163sb05","t163sb20"):
        r=requests.post(f"https://mopsov.twse.com.tw/mops/web/ajax_{a}",headers=H,timeout=90,data=dict(encodeURIComponent=1,step=1,firstin=1,off=1,isQuery="Y",TYPEK=t,year="115",season="03" if t in("sii","otc") else "02"))
        r.encoding="utf-8"; print(t,a,r.status_code,len(r.content),r.text.count("<tr")); save(f"{t}_{a}",r.content); time.sleep(4)
UA={"User-Agent":os.environ["SEC_UA"]}
tk=requests.get("https://www.sec.gov/files/company_tickers_exchange.json",headers=UA,timeout=60); save("tickers",tk.content)
print(dl("https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip","/tmp/s.zip",UA))
z=zipfile.ZipFile("/tmp/s.zip"); T=json.loads(tk.content)["data"]; byt={d[2]:d[0] for d in T}
print(len(T),collections.Counter(d[3] for d in T))
for t in "AAPL AVGO COST A AEE C JPM ASML TSM PLD PDD DUK SYF NBIS CCEP SYY FER TRI MPT KKR AIG".split():
    try:
        j=json.loads(z.read(f"CIK{byt[t]:010d}.json"))
        for tx in j["facts"].values():
            for c in tx.values():
                c.pop("description",None)
                for k in c["units"]: c["units"][k]=[f for f in c["units"][k] if f["end"]>="2024-06-01"]
        save("sec_"+t,json.dumps(j,separators=(",",":")).encode())
    except Exception as e: print(t,repr(e))
