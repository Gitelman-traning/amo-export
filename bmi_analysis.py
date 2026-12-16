"""One-time read-only BMI summary. No raw rows, numbers or links in the report."""
from collections import Counter, defaultdict
from datetime import date,datetime,timedelta
from decimal import Decimal,ROUND_HALF_UP
import os, io, re, json, csv, time, sys, zipfile
from urllib.parse import urlsplit
import requests, openpyxl

def api(endpoint,p):
    # Only the operator gets the existing account credential.
    host = "https://rest.bmi.io/v1"
    hdr = {"X-API-Key":os.environ["BMI_API_KEY"].strip(),"Accept":"application/json"}
    for i in range(3):
        r=requests.get(host+endpoint,headers=hdr,params=p,timeout=80,allow_redirects=False)
        if r.status_code == 200:return r.json()
        if r.status_code not in (429,502,503,504):break
        time.sleep(4*(1+i))
    raise ValueError('Bad status')
def fetch(left,right):
    params={'date_from':left.isoformat(),'date_to':right.isoformat()}
    data=api('/stats/calls/export',params)
    if data.get('truncated'):
        if left==right:raise ValueError()
        mid=left+(right-left)//2
        yield from fetch(left,mid)
        yield from fetch(mid+timedelta(days=1),right)
        return
    if not int(data.get('count',0)):return
    url=data['file_url']
    if urlsplit(url).scheme!='https':raise ValueError()
    # A separate, anonymous file request. Never pass the API headers.
    resp=requests.get(url,timeout=180,allow_redirects=False)
    if resp.status_code!=200:raise ValueError()
    if str(data.get('format')).lower()=='csv':
        rows=csv.reader(io.StringIO(resp.content.decode('utf-8-sig')),delimiter=';')
    else:
        stream=io.BytesIO(resp.content)
        with zipfile.ZipFile(stream) as z:
            if sum(x.file_size for x in z.infolist())>150000000: raise ValueError()
        wb=openpyxl.load_workbook(stream,read_only=True,data_only=True,keep_links=False)
        rows=wb.active.iter_rows(values_only=True)
    header=[str(h).strip() for h in next(rows)]
    if not {'Дата и время','Направление','Страна (куда)','Длительность, сек','Цена','Ответ','B-номер'}<=set(header):raise ValueError()
    counted=0
    for row in rows:
        if not any(row):continue
        counted+=1
        yield dict(zip(header,row))
    if abs(counted-int(data['count']))>1:raise ValueError()
def money(v):
    return int((Decimal(str(v or 0).replace(',','.').replace(' ',''))*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))
def build(start,end):
    if (end-start).days not in range(0,94):raise ValueError()
    c=start
    rows=[]
    checks=[]
    while c<=end:
        right=min(end,(c.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1))
        for f in fetch(c,right):
            if f.get('Направление')!='Исходящий':continue
            if str(f.get('Валюта') or 'RUB').strip().upper() not in ['RUB','RUR','РУБ','РУБ.','₽','810','643']:raise ValueError()
            t=f['Дата и время']
            if not isinstance(t,datetime):t=datetime.fromisoformat(str(t)[:19])
            dst=re.sub(r'\D','',str(f['B-номер'] or ''))
            country=str(f['Страна (куда)'] or '—').strip()
            if len(country)>100 or any(x.isdigit() for x in country) or '@' in country: country='—'
            rows.append((t,country,dst,int(float(f['Длительность, сек'] or 0)),money(f['Цена']),str(f.get('Ответ') or '').strip().lower() in ('да','1','true','yes')))
        time.sleep(.4)
        amt=api('/billing/spend',{'date_from':c.isoformat(),'date_to':right.isoformat()})
        checks.append([c.isoformat(),right.isoformat(),money(amt.get('calls_cost')),money(amt.get('monthly_fee'))])
        c=right+timedelta(days=1)
    # Report both billing-day and UTC-to-Moscow interpretations for reconciliation.
    return dict(checks=checks,variants=[summarize(rows,start,end,h) for h in [0,3]])

def summarize(rows,start,end,shift):
    daily=defaultdict(Counter)
    seen=Counter()
    prev={}
    for t,country,number,sec,cost,ans in sorted(rows):
        day=(t+timedelta(hours=shift)).date()
        if not start<=day<=end:continue
        group=daily[(day.isoformat(),country)]
        group['calls']+=1; group['cost']+=cost;group['sec']+=sec
        group['answers']+=int(ans)
        if ans and sec>30:group['long']+=1
        if ans and sec>60:group['over60']+=1
        group['positive']+=int(sec>0)
        if sec>30:group['duration30']+=1
        if cost>0:
            bucket=('0' if sec==0 else '1_10' if sec<=10 else '11_30' if sec<=30 else '31_60' if sec<=60 else '61plus')
            group['rub100_'+bucket]+=cost
            group['paid_n_'+bucket]+=1
            group['paid']+=1;group['paid_sec']+=sec
            if sec<=10:group['short_paid']+=1;group['short_cost']+=cost
            if not ans:group['miss_cost']+=cost
            if ans and sec>30:group['long_cost']+=cost
        if number and len(number)>=8:
            key=(day,number)
            seen[key]+=1
            if seen[key]==1:group['destdays']+=1
            if seen[key]>=2:
                fast=(t-prev[key]).total_seconds()<=300
                group['again']+=1;group['again_cost']+=cost;group['again_long']+=int(ans and sec>30)
                if fast:
                    group['quick']+=1;group['quick_cost']+=cost;group['quick_long']+=int(ans and sec>30)
            prev[key]=t
            if seen[key]>=3:
                group['third']+=1;group['third_cost']+=cost;group['third_long']+=int(ans and sec>30)
            if seen[key]>=4:
                group['late']+=1;group['late_cost']+=cost;group['late_long']+=int(ans and sec>30)
    return dict(shift=shift,totals=[[d,c,dict(v)] for (d,c),v in sorted(daily.items())])
if __name__=='__main__':
    try:
        result=build(date.fromisoformat(os.environ['DATE_FROM']),date.fromisoformat(os.environ['DATE_TO']))
        blob=json.dumps(result,ensure_ascii=False,separators=(',',':')).encode()
        if os.environ.get('REPORT_PUBLIC_KEY'):
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.hazmat.primitives import hashes,serialization
            from cryptography.hazmat.primitives.asymmetric import padding
            import base64,zlib
            pub=serialization.load_der_public_key(base64.b64decode(os.environ['REPORT_PUBLIC_KEY']))
            k=AESGCM.generate_key(bit_length=256);iv=os.urandom(12)
            encrypted_key=pub.encrypt(k,padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()),algorithm=hashes.SHA256(),label=None))
            blob=encrypted_key+iv+AESGCM(k).encrypt(iv,zlib.compress(blob),b'BMI-COUNTRIES-v1')
        elif os.environ.get('GITHUB_ACTIONS'):raise ValueError()
        with open(os.environ['REPORT_FILE'],'xb') as fp:fp.write(blob)
        print('Report prepared')
    except Exception as exc:
        import traceback
        print('Report stopped:',type(exc).__name__,[f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename.endswith('bmi_analysis.py')],file=sys.stderr)
        sys.exit(1)
