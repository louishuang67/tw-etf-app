#!/usr/bin/env python3
"""台股 ETF 資料抓取：全部取自官方來源（TWSE / TPEx / TDCC / SITCA）。
輸出 data/etfs.json（清單＋指標＋分類標籤）與 data/detail.json（各檔明細）。
可重複執行：已抓過的日期/月份存在 data/cache/，每日只補新資料。"""
import requests, time, json, re, os, sys, csv, io, datetime as dt, math, statistics, html, unicodedata
from bs4 import BeautifulSoup
from urllib.parse import urlparse

OUT = sys.argv[1] if len(sys.argv) > 1 else 'data'
CACHE = os.path.join(OUT, 'cache'); os.makedirs(CACHE, exist_ok=True)
S = requests.Session(); S.headers['User-Agent'] = 'Mozilla/5.0 (etf-app)'
GAP = {'www.twse.com.tw': 10, 'mis.twse.com.tw': 10, 'openapi.twse.com.tw': 1, 'www.sitca.org.tw': 1.5}
_last = {}
TODAY = dt.date.today()
NDAYS = int(os.environ.get('NDAYS', 60))      # 價格序列回補交易日數
NINST = int(os.environ.get('NINST', 20))      # 法人回補交易日數
NMON = int(os.environ.get('NMON', 6))         # 持股月份數

def log(*a): print(*a, file=sys.stderr, flush=True)

import hashlib
def get(url, method='GET', data=None, tries=6, kind='json'):
    r = _get(url, method, data, tries, kind)
    if method == 'GET':
        fp = os.path.join(CACHE, 'http', hashlib.md5(url.encode()).hexdigest() + '.json'); os.makedirs(os.path.dirname(fp), exist_ok=True)
        if r is not None and kind != 'text': jsave(fp, r)
        else: r = jload(fp, r)
    return r
T0 = time.time(); TWMAX = float(os.environ.get('TWSE_MAX_MIN', 0)) * 60   # >0：證交所等候總時間上限（排程用）
def _get(url, method='GET', data=None, tries=6, kind='json'):
    h = urlparse(url).netloc
    if TWMAX and 'twse.com.tw' in h and h != 'openapi.twse.com.tw' and time.time() - T0 > TWMAX: return None
    if os.environ.get('REUSE') and method == 'GET' and os.path.exists(os.path.join(CACHE, 'http', hashlib.md5(url.encode()).hexdigest() + '.json')): return None
    if os.environ.get('SKIPTW') and h in ('www.twse.com.tw', 'mis.twse.com.tw'): return None
    for i in range(tries):
        w = GAP.get(h, 1.2) - (time.time() - _last.get(h, 0))
        if w > 0: time.sleep(w)
        try:
            r = S.request(method, url, data=data, timeout=60)
            _last[h] = time.time()
            if 'SECURITY REASONS' in r.text[:2000]:
                if TWMAX and time.time() - T0 > TWMAX: return None
                log('  blocked, wait', 60 * (i + 1), url[:90]); time.sleep(60 * (i + 1)); continue
            r.raise_for_status()
            if kind == 'json': return r.json()
            r.encoding = r.encoding if kind == 'raw' else 'utf-8'
            return r.text
        except Exception as e:
            _last[h] = time.time()
            log('  err', type(e).__name__, str(e)[:80], url[:90]); time.sleep(5 * (i + 1))
    return None

def num(s):
    if s is None: return None
    s = str(s).replace(',', '').replace('+', '').strip()
    if s in ('', '-', '--', 'N/A', 'X'): return None
    try: return float(s)
    except: return None

def roc(s):  # '115/12/11' or '115年12月11日' or '1151211' -> date
    m = re.match(r'(\d{2,3})\D?(\d{1,2})\D?(\d{1,2})', s.strip())
    if not m: return None
    return dt.date(int(m[1]) + 1911, int(m[2]), int(m[3]))

def jload(p, d):
    try: return json.load(open(p, encoding='utf-8'))
    except: return d
def jsave(p, o): json.dump(o, open(p, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))

# ---------------- 1. 清單 ----------------
log('1 universe')
twl = get('https://www.twse.com.tw/rwd/zh/ETF/list?response=json') or {}
t47 = {x['基金代號']: x for x in (get('https://openapi.twse.com.tw/v1/opendata/t187ap47_L') or [])}
tpx = get('https://info.tpex.org.tw/api/etfFilter') or {}
allf = get('https://mis.twse.com.tw/stock/data/all_etf.txt') or {}
mis = {m['a']: m for g in allf.get('a1', []) for m in g.get('msgArray', [])}

U = {}
for r in twl.get('data', []):
    c = r[1].strip()
    U[c] = dict(c=c, n=r[2].strip(), mk='上市', iss=(r[3] or '').strip(), idx=re.sub(r'<[^>]+>', ' ', r[4] or '').strip(), ld=(re.search(r'\d{4}\D\d{2}\D\d{2}', r[0] or '') or [''])[0].replace('.', '-'))
for r in tpx.get('data', []):
    c = r['stockNo'].strip(); ld = r['listingDate']
    U[c] = dict(c=c, n=r['stockName'].strip(), mk='上櫃', iss=r['issuer'].strip(), idx=(r.get('indexName') or '').strip(),
                ld=f'{ld[:4]}-{ld[4:6]}-{ld[6:]}', aum=num(r.get('totalAv')), hold=num(r.get('holders')))
if not twl.get('data'):  # 備援：基金基本資料（含已下市）× 今日有成交行情
    live = {r.get('Code') for r in (get('https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL') or [])}
    for c, x in t47.items():
        if c not in live: continue
        ld = roc(x['上市日期']) if x.get('上市日期') else None
        U[c] = dict(c=c, n=x['基金簡稱'].strip(), mk='上市', iss=x['基金中文名稱'][:2], idx=x['標的指數/追蹤指數名稱'], ld=ld.isoformat() if ld else '')
if len(U) < 200:
    log('universe too small, abort', len(U)); sys.exit(1)
for c, e in U.items():
    e['n'] = html.unescape(e['n'])
    x = t47.get(c)
    if x:
        e['ft'] = x['基金類型']; e['fn'] = x['基金中文名稱']; e['mgr'] = x['基金經理人'].strip()
        e['units'] = num(x['發行單位數/轉換數']); e['foreign'] = x['是否包含國外成分股'] == '是'
        if e['idx'] in ('', '不適用'): e['idx'] = x['標的指數/追蹤指數名稱']
    m = mis.get(c)
    if m:
        e['fn'] = e.get('fn') or m['b']
        e['units'] = num(m['c']) or e.get('units'); e['nav'] = num(m['f']); e['pnav'] = num(m['h'])
        e['prem'] = num(m['g']); e['mp'] = num(m['e']); e['navd'] = m['i']
    if e['idx'] in ('不適用',): e['idx'] = ''
    e['iss'] = re.sub(r'(證券)?投資信託股份有限公司|投資信託|股份有限公司|投信$', '', e['iss']).strip() or e['iss']
log('  universe', len(U), 'twse', len(twl.get('data', [])), 'tpex', len(tpx.get('data', [])), 'mis', len(mis))

# ---------------- 2. 每日行情（序列，增量） ----------------
log('2 quotes')
QP = os.path.join(CACHE, 'quotes.json'); Q = jload(QP, {})   # date -> {code:[close,vol,units?]}
CP = os.path.join(CACHE, 'closed.json'); CLOSED = set(jload(CP, []))

def twse_day(d):
    j = get(f'https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d:%Y%m%d}&type=0099P&response=json')
    if j is None: return None
    if j.get('stat') != 'OK': return 'closed'
    out = {}
    for t in j.get('tables', []):
        if '(ETF)' in (t.get('title') or '') or '(ETN)' in (t.get('title') or ''):
            for r in t.get('data', []):
                out[r[0].strip()] = [num(r[8]), num(r[2])]
    return out

def tpex_day(d):
    j = get(f'https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={d:%Y/%m/%d}&type=EW&response=json')
    if not j or not j.get('tables') or not j['tables'][0].get('data'): return None
    if j.get('date') != f'{d:%Y%m%d}': return None
    out = {}
    for r in j['tables'][0]['data']:
        c = r[0].strip()
        if c in U: out[c] = [num(r[2]), num(r[8]), num(r[15])]
    return out

def trading_days_back(n, maxcal=None):
    days, d = [], TODAY
    maxcal = maxcal or n * 2 + 20
    for _ in range(maxcal):
        if d.weekday() < 5 and d.isoformat() not in CLOSED: days.append(d)
        if len([x for x in days if x.isoformat() in Q]) >= n: break
        if len(days) >= n * 1.6 + 10: break
        d -= dt.timedelta(days=1)
    return days

def fill(d):
    k = d.isoformat()
    if k in Q or k in CLOSED: return k in Q
    a = twse_day(d)
    if a == 'closed':
        if d < TODAY: CLOSED.add(k); jsave(CP, sorted(CLOSED))
        return False
    if a is None: return False   # 證交所暫時擋住：不記錄，下次再補
    b = tpex_day(d)
    a.update(b or {}); Q[k] = a; jsave(QP, Q); jsave(CP, sorted(CLOSED))
    log('  day', k, len(a))
    return True

got = 0
d = TODAY
while got < NDAYS and (TODAY - d).days < NDAYS * 2 + 30:
    if d.weekday() < 5:
        if fill(d): got += 1
    d -= dt.timedelta(days=1)
# 報酬錨點：1月、3月、1年前（各自往前找最近交易日）
anchors = {}
for lab, delta in (('r1m', 30), ('r3m', 91), ('r1y', 365)):
    d = TODAY - dt.timedelta(days=delta)
    for _ in range(8):
        if d.weekday() < 5 and fill(d): anchors[lab] = d.isoformat(); break
        d -= dt.timedelta(days=1)
# 只保留近 400 天
for k in list(Q):
    if k < (TODAY - dt.timedelta(days=400)).isoformat(): del Q[k]
jsave(QP, Q)
qdays = sorted(Q)
sdays = []
for k in qdays[::-1]:
    if sdays and (dt.date.fromisoformat(sdays[-1]) - dt.date.fromisoformat(k)).days > 6: break
    sdays.append(k)
sdays = sdays[::-1]
# 每日淨值累積（官方 mis 僅提供當日，逐日累積）
NP = os.path.join(CACHE, 'nav.json'); NAV = jload(NP, {})
for c, e in U.items():
    if e.get('nav') and e.get('navd'):
        k = f"{e['navd'][:4]}-{e['navd'][4:6]}-{e['navd'][6:]}"
        NAV.setdefault(k, {})[c] = e['nav']
if len(qdays) >= 2:
    for c, e in U.items():
        if e.get('pnav') and e.get('navd'):
            k = f"{e['navd'][:4]}-{e['navd'][4:6]}-{e['navd'][6:]}"
            pk = max([d for d in qdays if d < k], default=None)
            if pk: NAV.setdefault(pk, {}).setdefault(c, e['pnav'])
jsave(NP, NAV)

# ---------------- 3. 三大法人 ----------------
log('3 institutional')
IP = os.path.join(CACHE, 'inst.json'); INST = jload(IP, {})
recent = [d for d in qdays[::-1]][:NINST]
for k in recent:
    if k in INST: continue
    d = dt.date.fromisoformat(k); out = {}
    j = get(f'https://www.twse.com.tw/rwd/zh/fund/T86?date={d:%Y%m%d}&selectType=0099P&response=json')
    if j and j.get('stat') == 'OK':
        for r in j['data']:
            c = r[0].strip()
            out[c] = [num(r[4]) + (num(r[7]) or 0), num(r[10]), num(r[11]), num(r[18])]
    if not out: continue   # 證交所未取得：不記錄，下次再補
    j = get(f'https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={d:%Y/%m/%d}&response=json')
    if j and j.get('tables'):
        for r in j['tables'][0].get('data', []):
            c = r[0].strip()
            if c in U: out[c] = [num(r[10]), num(r[13]), num(r[22]), num(r[23])]
    if out: INST[k] = out; jsave(IP, INST); log('  inst', k, len(out))
for k in list(INST):
    if k < qdays[0]: del INST[k]
jsave(IP, INST)

# ---------------- 4. 集保股權分散（大戶動向，週資料累積） ----------------
log('4 tdcc')
TP = os.path.join(CACHE, 'tdcc.json'); TD = jload(TP, {})
txt = get('https://opendata.tdcc.com.tw/getOD.ashx?id=1-5', kind='text')
if txt:
    rows = csv.reader(io.StringIO(txt.lstrip('﻿')))
    next(rows, None); wk = None; tmp = {}
    for r in rows:
        if len(r) < 6: continue
        wk = r[0]; c = r[1].strip()
        if c not in U: continue
        lv = int(r[2]); t = tmp.setdefault(c, {})
        t[lv] = (int(r[3]), float(r[5]))
    if wk:
        k = f'{wk[:4]}-{wk[4:6]}-{wk[6:]}'
        TD[k] = {c: [t.get(17, (0, 0))[0], round(t.get(15, (0, 0))[1], 2),
                     round(sum(t.get(l, (0, 0))[1] for l in (12, 13, 14, 15)), 2),
                     t.get(15, (0, 0))[0], round(sum(t.get(l, (0, 0))[1] for l in range(1, 6)), 2)] for c, t in tmp.items()}
        log('  tdcc week', k, len(TD[k]))
for k in sorted(TD)[:-26]: del TD[k]
jsave(TP, TD)

# ---------------- 5. 配息 ----------------
log('5 dividends')
DIV = {}
st = TODAY - dt.timedelta(days=760)
j = get(f'https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={st:%Y%m%d}&endDate={TODAY:%Y%m%d}&response=json')
for r in (j or {}).get('data', []):
    c = r[1].strip()
    if c in U and '息' in r[6]:
        v = num(r[5]); d = roc(r[0])
        if v and d: DIV.setdefault(c, []).append([d.isoformat(), v, num(r[3])])
j = get(f'https://www.tpex.org.tw/www/zh-tw/bulletin/exDailyQ?startDate={st:%Y/%m/%d}&endDate={TODAY:%Y/%m/%d}&response=json')
for t in (j or {}).get('tables', []):
    for r in t.get('data', []):
        c = r[1].strip()
        if c in U:
            v = num(r[6]); d = roc(r[0])
            if v and d: DIV.setdefault(c, []).append([d.isoformat(), v, num(r[3])])
# 預告（未來除息）
UP = {}
for r in get('https://openapi.twse.com.tw/v1/exchangeReport/TWT48U_ALL') or []:
    c = (r.get('Code') or r.get('股票代號') or '').strip()
    if c in U:
        d = roc(r.get('Date') or r.get('除權除息日期') or '')
        v = num(r.get('CashDividend') or r.get('現金股利'))
        if d and d >= TODAY: UP[c] = [d.isoformat(), v]
for r in get('https://www.tpex.org.tw/openapi/v1/tpex_exright_prepost') or []:
    c = (r.get('SecuritiesCompanyCode') or '').strip()
    if c in U:
        d = roc(r.get('ExRightsExDividendDate') or r.get('Date') or '')
        v = num(r.get('CashDividend') or r.get('CashDividendPerShare'))
        if d and d >= TODAY: UP[c] = [d.isoformat(), v]

# ---------------- 6. 持股（投信投顧公會 月前十大） ----------------
log('6 holdings (SITCA)')
HP = os.path.join(CACHE, 'sitca.json'); HS = jload(HP, {})  # ym -> {fundname: [[type,code,name,pct],...]}
SURL = 'https://www.sitca.org.tw/ROC/Industry/IN2629.aspx?pid=IN22601_04'
h = get(SURL, kind='text')
if h:
    sp = BeautifulSoup(h, 'html.parser')
    yms = [o['value'] for o in sp.select('#ctl00_ContentPlaceHolder1_ddlQ_YM option')][-NMON:]
    coms = [o['value'] for o in sp.select('#ctl00_ContentPlaceHolder1_ddlQ_Class option') if re.match(r'A[HL]\d', o['value'])]
    hidden = {i['name']: i.get('value', '') for i in sp.select('input[type=hidden]')}
    for ym in yms:
        if ym in HS: continue
        funds = {}
        d0 = dict(hidden); d0.update({'__EVENTTARGET': 'ctl00$ContentPlaceHolder1$ddlQ_YM', 'ctl00$ContentPlaceHolder1$ddlQ_YM': ym,
                                      'ctl00$ContentPlaceHolder1$rdo1': 'rbClass', 'ctl00$ContentPlaceHolder1$ddlQ_Class': coms[0]})
        r0 = get(SURL, 'POST', d0, kind='text')
        if not r0: continue
        hid2 = {i['name']: i.get('value', '') for i in BeautifulSoup(r0, 'html.parser').select('input[type=hidden]')}
        hid2['__EVENTTARGET'] = ''
        for cm in coms:
            data = dict(hid2)
            data.update({'ctl00$ContentPlaceHolder1$ddlQ_YM': ym, 'ctl00$ContentPlaceHolder1$rdo1': 'rbClass',
                         'ctl00$ContentPlaceHolder1$ddlQ_Class': cm, 'ctl00$ContentPlaceHolder1$BtnQuery': '查詢'})
            r = get(SURL, 'POST', data, kind='text')
            if not r: continue
            b = BeautifulSoup(r, 'html.parser')
            tbs = [t for t in b.find_all('table') if t.find(string=re.compile('合計'))]
            if not tbs: continue
            cur = None
            for tr in tbs[-1].find_all('tr'):
                cs = [c.get_text(strip=True) for c in tr.find_all(['td', 'th'], recursive=False)]
                if not cs or cs[0].startswith('基金名稱'): continue
                if cs[0] == '合計': continue
                if len(cs) == 10: cur = cs[0]; cs = cs[1:]
                if len(cs) == 9 and cur and cs[0].isdigit():
                    funds.setdefault(cur, []).append([cs[1], cs[2], cs[3], num(cs[8])])
        if funds: HS[ym] = funds; jsave(HP, HS); log('  sitca', ym, len(funds))
    for k in sorted(HS)[:-NMON]: del HS[k]
    jsave(HP, HS)

# 基金全名 ↔ 代號 對應
def norm(s):
    s = unicodedata.normalize('NFKC', html.unescape(s)).replace('\uf9ea', '金')
    s = re.sub(r'加掛.*|-國外.*|—.*', '', s)
    s = re.sub(r'[（(][^)）]*[)）]', '', s)
    s = re.sub(r'證券投資信託基金|證券投資信託|指數股票型期貨信託基金|期貨信託基金|指數股票型基金|指數股票型|交易所交易基金|主動式|基金|證券|ETF|指數|受益憑證', '', s)
    return re.sub(r'\s', '', s).replace('臺', '台')
def fkey(s):
    n = norm(s)
    if '之' in n:
        a, b = n.split('之', 1); return a[:2] + b
    return n
def bigrams(s): return {s[i:i + 2] for i in range(len(s) - 1)}
fund_names = {}
for ym in HS:
    for fname in HS[ym]: fund_names.setdefault(fkey(fname), set()).add(fname)
fmap = {}
for c, e in U.items():
    fn = e.get('fn')
    if not fn: continue
    key = fkey(fn)
    if key in fund_names: fmap[c] = key; continue
    kb = bigrams(key); best, bs = None, 0
    for k2 in fund_names:
        if k2[:2] != key[:2]: continue
        b2 = bigrams(k2); sc = len(kb & b2) / max(1, len(kb | b2))
        if len(key) > 3 and (key[2:] in k2 or k2[2:] in key): sc = max(sc, 0.9 - abs(len(k2) - len(key)) * 0.02)
        if sc > bs: best, bs = k2, sc
    if bs >= 0.6: fmap[c] = best
log('  holdings matched', len(fmap), '/', len(U))

# ---------------- 7. 產業別 ----------------
IND_NAMES = {'01':'水泥','02':'食品','03':'塑膠','04':'紡織纖維','05':'電機機械','06':'電器電纜','08':'玻璃陶瓷','09':'造紙','10':'鋼鐵','11':'橡膠','12':'汽車','14':'建材營造','15':'航運','16':'觀光餐旅','17':'金融保險','18':'貿易百貨','19':'綜合','20':'其他','21':'化學','22':'生技醫療','23':'油電燃氣','24':'半導體','25':'電腦週邊','26':'光電','27':'通信網路','28':'電子零組件','29':'電子通路','30':'資訊服務','31':'其他電子','32':'文化創意','33':'農業科技','34':'電子商務','35':'綠能環保','36':'數位雲端','37':'運動休閒','38':'居家生活','80':'管理股票','91':'存託憑證'}
IND = {}
for r in get('https://openapi.twse.com.tw/v1/opendata/t187ap03_L') or []:
    IND[r['公司代號'].strip()] = IND_NAMES.get(r['產業別'].strip(), '其他')
for r in get('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O') or []:
    IND[r['SecuritiesCompanyCode'].strip()] = IND_NAMES.get(r['SecuritiesIndustryCode'].strip(), '其他')
def industry(tp, code, name):
    if tp.startswith('國內上') or tp.startswith('國內上櫃'):
        b = re.sub(r'[A-Z]$', '', code)
        if code != b and code[-1] in 'ABCDE': return '特別股'
        return IND.get(code, '其他')
    if '債' in tp: return '政府公債' if '政府' in tp else ('公司債' if '公司' in tp else '債券')
    if 'ETF' in tp or '基金' in tp: return '基金/ETF'
    if '期貨' in tp: return '期貨'
    if '國外股票' in tp: return '海外股票'
    if '存款' in tp or '附買回' in tp: return '現金類'
    return tp[:6] or '其他'

# ---------------- 8. 指標與分類 ----------------
log('8 metrics & tags')
def px(c, k):
    v = Q.get(k, {}).get(c); return v[0] if v and v[0] else None
last_day = qdays[-1] if qdays else None
RULES = [  # (群組, 標籤, regex on 名稱+指數+全名)
 ('投資方向','市值型', r'台灣50|臺灣50|台50|中型100|加權|市值|公司治理|摩台|MSCI台灣|標普500|S&P 500|S&P500|全市場|大型|NASDAQ-100|那斯達克100|道瓊工業|日經225|上證50|滬深300|富時'),
 ('投資方向','AI', r'AI|人工智慧|智能|機器人|未來科技|大數據|雲端|生成式'),
 ('投資方向','半導體', r'半導體|晶片|IC設計|SOX|費城|台積'),
 ('投資方向','科技', r'科技|資訊|電子|5G|通訊|網通|FANG|創新|NASDAQ|那斯達克|Nasdaq|數位|軟體|網路'),
 ('投資方向','電力基建', r'電力|基建|基礎建設|公用事業|電網|電能|重電'),
 ('投資方向','金融', r'金融|銀行|保險'),
 ('投資方向','高股息', r'高股息|高息|股息|優息|收息|息收|月配|收益|價值高息|紅利'),
 ('投資方向','ESG', r'ESG|永續|低碳|淨零|治理|社會責任|碳'),
 ('投資方向','電動車', r'電動車|電動|車用|自駕|電池|鋰'),
 ('投資方向','醫療生技', r'醫療|生技|醫藥|健康|製藥|生物'),
 ('投資方向','綠能', r'綠能|潔淨能源|乾淨能源|太陽能|風電|氫|再生能源|新能源'),
 ('投資方向','航太衛星', r'航太|衛星|太空|國防|軍工'),
 ('投資方向','REITs', r'REIT|不動產|房地產'),
 ('投資方向','黃金原物料', r'黃金|金礦|原油|石油|黃豆|銅|白銀|原物料|商品|農產|天然資源|能源'),
 ('投資方向','特別股', r'特別股'),
]
MKTS = [('台灣', r'台灣|臺灣|台股|臺股|台50|臺50|櫃買|富櫃|中型100|加權|TIP|台指|台灣50'), ('美國', r'美國|美股|標普|S&P|NASDAQ|那斯達克|道瓊|費城|FANG|美債|美元'),
        ('日本', r'日本|日經|東証|東京'), ('中國', r'中國|滬|深|上証|上證|A股|陸|恒生|香港|港'), ('印度', r'印度|NIFTY'),
        ('越南', r'越南'), ('歐洲', r'歐洲|歐盟|德國|STOXX'), ('韓國', r'韓國|KOSPI'), ('全球', r'全球|世界|國際|環球'), ('新興市場', r'新興')]
BONDS = [('美國公債', r'美國?政府|美國?公債|美債|美國國債|公債'), ('投資級公司債', r'投資級|公司債|BBB|A級'), ('非投資等級債', r'非投資等級|高收益'),
         ('新興市場債', r'新興.*債'), ('金融債', r'金融債|銀行債'), ('產業債', r'科技.*債|電信.*債|醫療.*債|公用.*債|能源.*債|產業')]

def tagset(e, m):
    T = {}
    add = lambda g, t: T.setdefault(g, []).append(t)
    c = e['c']; txt = f"{e['n']} {e['idx']} {e.get('fn','')}".replace('中國信託', '中信'); ft = e.get('ft', '')
    add('市場', e['mk'])
    lev = c[-1] in 'LR' or '槓桿' in ft or '反向' in ft or re.search(r'正2|正二|反1|反一|兩倍|2倍|反向', e['n'])
    fut = c[-1] == 'U' or '期貨' in ft or ('期貨' in txt and not lev)
    act = c[-1] == 'A' or '主動' in ft or e['n'].startswith('主動')
    bond = c[-1] == 'B' or '債' in ft or re.search(r'債', e['n'])
    bal = '平衡' in ft or re.search(r'平衡|多重資產|多元資產|股債', txt)
    if bond: add('類型', '債券型')
    elif bal: add('類型', '平衡型')
    elif not lev and not fut: add('類型', '股票型')
    if act: add('類型', '主動式')
    if lev: add('類型', '槓桿反向')
    if fut: add('類型', '期貨型')
    if ft: foreign = bool(e.get('foreign')) or '國外' in ft or '境外' in ft
    else: foreign = any(re.search(p, e['n'] + ' ' + e['idx']) for n, p in MKTS if n != '台灣') and not re.search(MKTS[0][1], e['n'])
    if foreign: add('類型', '海外成分')
    for g, t, p in RULES:
        if t in ('高股息', '市值型') and (bond or lev or fut): continue
        if re.search(p, txt): add(g, t)
    if bond:
        add('投資方向', '債券類')
        for n, p in BONDS:
            if re.search(p, txt): add('債券', n)
        y = re.search(r'(\d+)[-~至](\d+)年', txt); y2 = re.search(r'(\d+)年(期)?以上', txt); y3 = re.search(r'(\d+)年', e['n'])
        yr = int(y[2]) if y else int(y2[1]) if y2 else int(y3[1]) if y3 else None
        if '短' in txt or (yr and yr <= 3): add('債券年期', '短天期(≤3年)')
        elif yr and yr < 10: add('債券年期', '中天期(3–10年)')
        elif yr: add('債券年期', '長天期(≥10年)')
        if re.search(r'非投資等級|高收益', txt): add('債券信用', '非投資等級')
        elif re.search(r'政府|公債|國債|美債', txt): add('債券信用', '政府債')
        elif re.search(r'投資級|BBB|A級|公司債', txt): add('債券信用', '投資級')
    mk = [n for n, p in MKTS if re.search(p, txt)] or (['台灣'] if not foreign else ['全球'])
    for n in mk[:2]: add('各市場', n)
    if act and e.get('mgr'): add('主動式經理人', e['mgr'])
    if act: add('主動式發行公司', e['iss'])
    add('發行公司', e['iss'])
    # 進階
    f = m.get('freq')
    add('配息頻率', {12: '月配', 4: '季配', 2: '半年配', 1: '年配', 0: '不配息'}.get(f, '其他') if f is not None else '不配息')
    def bucket(g, v, cuts, labs):
        BORD[g] = labs
        if v is None: return
        for cut, lab in zip(cuts, labs):
            if v < cut: add(g, lab); return
        add(g, labs[-1])
    if m.get('yld') is not None and m['yld'] > 0: bucket('殖利率', m['yld'], [3, 5, 7, 10], ['<3%', '3–5%', '5–7%', '7–10%', '≥10%'])
    bucket('規模', m.get('aum'), [10, 50, 200, 1000], ['<10億', '10–50億', '50–200億', '200–1000億', '≥1000億'])
    yrs = (TODAY - dt.date.fromisoformat(e['ld'])).days / 365.25 if e.get('ld') else None
    bucket('成立年限', yrs, [1, 3, 5, 10], ['<1年', '1–3年', '3–5年', '5–10年', '≥10年'])
    for k, nm in (('r1m', '近1月'), ('r3m', '近3月'), ('r1y', '近1年')):
        bucket(nm, m.get(k), [-10, 0, 10, 30], ['跌逾10%', '下跌0–10%', '上漲0–10%', '上漲10–30%', '上漲≥30%'])
    bucket('風險', m.get('vol'), [10, 20, 35], ['低波動(<10%)', '中波動(10–20%)', '高波動(20–35%)', '極高波動(≥35%)'])
    p = m.get('prem')
    if p is not None: bucket('折溢價', p, [-1, -0.2, 0.2, 1], ['折價>1%', '折價0.2–1%', '平價±0.2%', '溢價0.2–1%', '溢價>1%'])
    bucket('成交量', m.get('vol20'), [100, 1000, 10000], ['<100張', '100–1000張', '1000–1萬張', '≥1萬張'])
    if m.get('tsmc') is not None:
        bucket('台積電占比', m['tsmc'], [0.01, 10, 30, 50], ['前十大無台積電', '<10%', '10–30%', '30–50%', '≥50%'])
    bucket('集中度', m.get('top10'), [30, 50, 70], ['前十大<30%', '前十大30–50%', '前十大50–70%', '前十大≥70%'])
    if yrs is not None and yrs < 0.25: add('新上市', '新上市')
    return {g: sorted(set(v)) for g, v in T.items()}

ETFS, DET = [], {}
BORD = {'配息頻率': ['月配', '季配', '半年配', '年配', '不配息', '其他'], '債券年期': ['短天期(≤3年)', '中天期(3–10年)', '長天期(≥10年)']}
ym_sorted = sorted(HS)
for c, e in sorted(U.items()):
    m = {}
    ser = [[k, px(c, k)] for k in sdays]
    ser = [[k, v] for k, v in ser if v]
    cur = px(c, last_day) if last_day else None
    m['p'] = cur or e.get('mp')
    prev = None
    if len(ser) >= 2: prev = ser[-2][1]
    m['chg'] = round((m['p'] / prev - 1) * 100, 2) if m['p'] and prev and ser[-1][0] == last_day else None
    divs = sorted({d[0]: d for d in DIV.get(c, [])}.values())
    for k, a in anchors.items():
        p0 = px(c, a)
        if p0 and m['p']:
            dsum = sum(d[1] for d in divs if d[0] > a)
            r = (m['p'] + dsum) / p0 - 1
            m[k] = round(r * 100, 2) if r > -0.75 else None
    rets = [math.log(ser[i][1] / ser[i - 1][1]) for i in range(1, len(ser)) if ser[i - 1][1]]
    rets = [x for x in rets if abs(x) < 0.25]
    m['vol'] = round(statistics.pstdev(rets) * math.sqrt(252) * 100, 1) if len(rets) >= 6 else None
    vols = [Q[k][c][1] for k in sdays[-20:] if c in Q.get(k, {}) and Q[k][c][1] is not None]
    m['vol20'] = round(sum(vols) / len(vols) / 1000) if vols else None
    y1 = [d for d in divs if d[0] > (TODAY - dt.timedelta(days=365)).isoformat()]
    m['div12'] = round(sum(d[1] for d in y1), 4)
    m['freq'] = min([12, 4, 2, 1, 0], key=lambda f: abs(f - len(y1))) if y1 else 0
    if 5 <= len(y1) <= 9: m['freq'] = 4 if len(y1) < 7 else 12
    m['yld'] = round(m['div12'] / m['p'] * 100, 2) if m['p'] and m['div12'] else None
    nav = e.get('nav')
    m['nav'] = nav; m['navchg'] = round((nav / e['pnav'] - 1) * 100, 2) if nav and e.get('pnav') else None
    m['prem'] = e.get('prem') if e.get('prem') is not None else (round((m['p'] / nav - 1) * 100, 2) if nav and m['p'] else None)
    units = e.get('units') or (Q[last_day][c][2] if last_day and c in Q.get(last_day, {}) and len(Q[last_day][c]) > 2 else None)
    m['aum'] = round(units * (nav or m['p'] or 0) / 1e8, 1) if units and (nav or m['p']) else e.get('aum')
    # 持股
    hold = []
    if c in fmap:
        for ym in ym_sorted:
            names = fund_names.get(fmap[c], set())
            rows = next((HS[ym][n] for n in names if n in HS[ym]), None)
            if rows: hold.append([ym, [[r[1], r[2], r[3], industry(r[0], r[1], r[2])] for r in rows]])
    if hold:
        lastH = hold[-1][1]
        m['top10'] = round(sum(r[2] or 0 for r in lastH), 1)
        ts = sum(r[2] or 0 for r in lastH if r[0] == '2330' or r[1] in ('台積電',) or 'TAIWAN SEMICONDUCTOR' in r[1].upper())
        tw_eq = any(r[3] not in ('海外股票', '公司債', '政府公債', '債券', '基金/ETF', '期貨', '現金類') for r in lastH)
        m['tsmc'] = round(ts, 2) if (ts or tw_eq) else None
    # 大戶
    td = [[k, TD[k][c]] for k in sorted(TD) if c in TD[k]]
    ins = [[k] + INST[k][c] for k in sorted(INST) if c in INST[k]]
    navs = [[k, NAV[k][c]] for k in sorted(NAV) if c in NAV[k]]
    tags = tagset(e, m)
    row = dict(c=c, n=e['n'], mk=e['mk'], iss=e['iss'], idx=e['idx'], ld=e.get('ld'), ft=e.get('ft', ''), mgr=e.get('mgr', ''),
               hold=(td[-1][1][0] if td else e.get('hold')), up=UP.get(c), t=tags,
               **{k: v for k, v in m.items() if k not in ('freq',)}, fq=m['freq'])
    ETFS.append(row)
    DET[c] = dict(fn=e.get('fn', ''), s=[[k[5:].replace('-', '/') if False else k, v] for k, v in ser[-260:]], nv=navs[-260:],
                  ins=ins[-NINST:], td=td, dv=divs[::-1], h=hold, an=anchors)

meta = dict(updated=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime('%Y-%m-%d %H:%M'), lastDay=last_day,
            count=len(ETFS), tdccWeek=(sorted(TD)[-1] if TD else None), holdMonth=(ym_sorted[-1] if ym_sorted else None),
            anchors=anchors, order=BORD, src=['臺灣證券交易所 OpenAPI/ETF專區', '證券櫃檯買賣中心', '臺灣集中保管結算所 集保戶股權分散表', '投信投顧公會 基金月前十大持股'])
jsave(os.path.join(OUT, 'etfs.json'), dict(meta=meta, etfs=ETFS))
jsave(os.path.join(OUT, 'detail.json'), DET)
log('done', len(ETFS), 'etfs; holdings', sum(1 for r in ETFS if r.get('top10')))
