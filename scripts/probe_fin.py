import os, re, time, zipfile, requests, gzip, pathlib, collections, json, concurrent.futures as cf
H={"User-Agent":"Mozilla/5.0 (jc-market-data research; github.com/JC0303/jc-market-data)"}
O=pathlib.Path("probe"); O.mkdir(exist_ok=True)
def save(n,b): (O/(n+".gz")).write_bytes(gzip.compress(b,9))
def dl(u,p,h):
    t=time.time(); r=requests.get(u,headers=h,timeout=60,stream=True); n=0
    with open(p,"wb") as o:
        for c in r.iter_content(1<<20): o.write(c); n+=len(c)
    print(u[-50:],r.status_code,n,round(time.time()-t,1)); return n
P="/tmp/t.zip"
def one(names):
    z=zipfile.ZipFile(P); out=[]
    for n in names:
        t=z.read(n).decode("utf-8","replace")
        k=re.search(r"m1-(\w+)-(\w+)-(\w+)-",n)
        out.append((k.groups() if k else ("?","?",n), set(re.findall(r'<ix:nonFraction[^>]*? name="([^"]+)"',t))))
    return out
def main():
    dl("https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&functionName=t203sb02&filePath=/home/html/nas/ifrs/2026/&fileName=tifrs-2026Q3.zip",P,H)
    z=zipfile.ZipFile(P); N=[e.filename for e in z.infolist()]
    t0=time.time(); C=collections.defaultdict(collections.Counter); K=collections.Counter(); codes=[]
    with cf.ProcessPoolExecutor() as ex:
        for r in ex.map(one,[N[i::16] for i in range(16)]):
            for (cat,cr,code),tags in r:
                K[cat,cr]+=1; codes.append(f"{code},{cat},{cr}")
                for t in tags:
                    if not t.startswith(("tifrs-notes","tifrs-ar")): C[cat][t]+=1
    print("parse",time.time()-t0,K)
    save("codes",("\n".join(sorted(codes))).encode()); save("tags",json.dumps({k:v.most_common() for k,v in C.items()}).encode())
    for code in "2330 2881 2801 2855 2816 1409 6505 2207 9904 5876".split():
        for n in N:
            if f"-{code}-" in n: save("x_"+n,z.read(n))
    seen=set()
    for n in N:
        k=re.search(r"m1-(\w+)-",n)
        if k and k[1] not in seen: seen.add(k[1]); save("x_"+n,z.read(n))
    for q in ("2025Q4","2024Q4"): dl(f"https://mopsov.twse.com.tw/server-java/FileDownLoad?step=9&functionName=t203sb02&filePath=/home/html/nas/ifrs/{q[:4]}/&fileName=tifrs-{q}.zip","/tmp/u.zip",H); print(q,len(zipfile.ZipFile("/tmp/u.zip").namelist()))
    UA={"User-Agent":os.environ["SEC_UA"]}
    dl("https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip","/tmp/sub.zip",UA)
    s=zipfile.ZipFile("/tmp/sub.zip"); print(len(s.namelist()))
    for t,c in dict(DUK=1326160,C=831001,PLD=1045609,AEE=1002910,SYY=2134688).items():
        j=json.loads(s.read(f"CIK{c:010d}.json")); r=j["filings"]["recent"]
        x=[{k:r[k][i] for k in r} for i in range(len(r["form"])) if r["form"][i] in("10-Q","10-K","10-Q/A","8-K12B")][:4]; print(t,{k:v for k,v in j.items() if k!="filings"}); print(json.dumps(x))
        if x:
            a=x[0]; u=f"https://www.sec.gov/Archives/edgar/data/{c}/{a['accessionNumber'].replace('-','')}/{a['primaryDocument'].replace('.htm','_htm.xml')}"
            g=requests.get(u,headers=UA,timeout=60); print(u,g.status_code,len(g.content))
            if t in("DUK","PLD","C"): save("inst_"+t,g.content)
if __name__=="__main__": main()
