#!/usr/bin/env python3
"""美股 ETF 資料：清單取自 Nasdaq Trader 官方代號目錄（全部美國上市 ETF），
行情、歷史價格、配息、市值取自 Nasdaq 官方行情 API。
每次執行：全部 ETF 的最新收盤（批次報價）＋ 依成交金額優先輪流補抓 USN 檔的歷史／配息／市值。
輸出 data/us.json 與 data/us_d{0..7}.json。"""
import requests, time, json, re, os, sys, datetime as dt, math, statistics, threading
from concurrent.futures import ThreadPoolExecutor

OUT = sys.argv[1] if len(sys.argv) > 1 else 'data'
CACHE = os.path.join(OUT, 'cache'); os.makedirs(CACHE, exist_ok=True)
USN = int(os.environ.get('USN', 150))        # 本次補抓明細檔數
THREADS = int(os.environ.get('US_THREADS', 4))
MAXMIN = float(os.environ.get('US_MAX_MIN', 20))
T0 = time.time()
TODAY = dt.date.today()
API = 'https://api.nasdaq.com/api/'
_tl = threading.local()
def sess():
    if not hasattr(_tl, 's'):
        _tl.s = requests.Session(); _tl.s.headers.update({'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})
    return _tl.s
def log(*a): print(*a, file=sys.stderr, flush=True)
def jload(p, d):
    try: return json.load(open(p, encoding='utf-8'))
    except: return d
def jsave(p, o): json.dump(o, open(p, 'w', encoding='utf-8'), ensure_ascii=False, separators=(',', ':'))
def num(s):
    if s in (None, '', 'N/A', '--'): return None
    try: return float(str(s).replace('$', '').replace(',', '').replace('%', '').replace('+', ''))
    except: return None
def mdy(s):
    try: m, d, y = s.split('/'); return dt.date(int(y), int(m), int(d)).isoformat()
    except: return None
def get(path, tries=3):
    for i in range(tries):
        try:
            r = sess().get(API + path, timeout=40)
            if r.status_code == 200:
                j = r.json()
                if j.get('data') is not None: return j['data']
                return None
        except Exception as e:
            pass
        time.sleep(2 * (i + 1))
    return None

# ---------- 1. 清單 ----------
log('1 symbol directory')
def txt(u):
    for i in range(3):
        try:
            r = requests.get(u, timeout=60, headers={'User-Agent': 'Mozilla/5.0'})
            if r.ok and '|' in r.text: return r.text
        except Exception: pass
        time.sleep(5)
    return ''
EXN = {'A': 'NYSE American', 'N': 'NYSE', 'P': 'NYSE Arca', 'Z': 'Cboe BZX', 'V': 'IEX', 'F': '其他'}
U = {}
for l in txt('https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt').splitlines()[1:]:
    r = l.split('|')
    if len(r) > 6 and r[6] == 'Y' and r[3] == 'N': U[r[0]] = dict(c=r[0], n=r[1].strip(), ex='Nasdaq')
for l in txt('https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt').splitlines()[1:]:
    r = l.split('|')
    if len(r) > 6 and r[4] == 'Y' and r[6] == 'N': U[r[0]] = dict(c=r[0], n=r[1].strip(), ex=EXN.get(r[2], r[2]))
U = {k: v for k, v in U.items() if re.fullmatch(r'[A-Z]{1,6}', k)}
if len(U) < 3000: log('universe too small', len(U)); sys.exit(1)
SEEN = jload(os.path.join(CACHE, 'us_seen.json'), {})
first = not SEEN
for c in U: SEEN.setdefault(c, '2000-01-01' if first else TODAY.isoformat())
SEEN = {c: d for c, d in SEEN.items() if c in U}
jsave(os.path.join(CACHE, 'us_seen.json'), SEEN)
log('  US ETFs', len(U))

# ---------- 2. 批次報價（全部） ----------
log('2 quotes')
CL = jload(os.path.join(CACHE, 'us_close.json'), {})   # date -> {sym: [close, vol]}
syms = sorted(U); batches = [syms[i:i + 50] for i in range(0, len(syms), 50)]
QT = {}
def wl(b):
    d = get('quote/watchlist?' + '&'.join(f'symbol={s.lower()}%7cetf' for s in b))
    return d or []
for rnd in range(3):   # 漏掉的代號重新分批再查（被限流時回傳空值）
    with ThreadPoolExecutor(min(THREADS, 3)) as ex:
        for res in ex.map(wl, batches):
            for q in res:
                s = q.get('symbol')
                if s in U: QT[s] = q
    miss = [s for s in syms if s not in QT]
    log('  round', rnd, 'quoted', len(QT), 'missing', len(miss))
    if len(miss) < 50: break
    batches = [miss[i:i + 50] for i in range(0, len(miss), 50)]
    time.sleep(10)
log('  quoted', len(QT))
for s, q in QT.items():
    ts = q.get('lastTradeTimestampDateTime') or ''
    d = ts[:10] if re.match(r'\d{4}-\d{2}-\d{2}', ts) else None
    p = num(q.get('lastSalePrice')); v = num(q.get('volume'))
    if d and p:
        CL.setdefault(d, {})[s] = [p, v]
    pc = q.get('previousClosePrice')
    U[s].update(p=p, pc=num(pc), vol=v, chg=num(q.get('percentageChange')), qd=d)
for k in sorted(CL)[:-80]: del CL[k]
jsave(os.path.join(CACHE, 'us_close.json'), CL)

# ---------- 3. 明細輪補 ----------
log('3 details')
DP = os.path.join(CACHE, 'us_det.json'); DET = jload(DP, {})  # sym -> {f:date, h:[[d,c]...], dv:[[d,amt]], mc, hi, lo, y}
def prio(s):
    e = U[s]; f = DET.get(s, {}).get('f')
    age = (TODAY - dt.date.fromisoformat(f)).days if f else 9999
    dv = (e.get('p') or 0) * (e.get('vol') or 0)
    if age < 7: return (2, -dv)
    return (0 if not f else 1, -dv)
todo = sorted([s for s in U if U[s].get('p')], key=prio)[:USN]
todo = [s for s in todo if prio(s)[0] < 2]
def det(s):
    if time.time() - T0 > MAXMIN * 60: return s, None
    st = (TODAY - dt.timedelta(days=400)).isoformat()
    h = get(f'quote/{s}/historical?assetclass=etf&fromdate={st}&todate={TODAY.isoformat()}&limit=400')
    if h is None: return s, None
    rows = ((h.get('tradesTable') or {}).get('rows')) or []
    hist = sorted([[mdy(r['date']), num(r['close'])] for r in rows if mdy(r['date']) and num(r['close'])])
    dvd = get(f'quote/{s}/dividends?assetclass=etf') or {}
    divs = sorted([[mdy(r['exOrEffDate']), num(r['amount'])] for r in ((dvd.get('dividends') or {}).get('rows') or [])
                   if mdy(r.get('exOrEffDate') or '') and num(r.get('amount')) and r.get('type', 'Cash') == 'Cash'])
    sm = (get(f'quote/{s}/summary?assetclass=etf') or {}).get('summaryData') or {}
    hl = (sm.get('FiftTwoWeekHighLow') or {}).get('value', '')
    hi, lo = (num(x) for x in (hl.split('/') + [None, None])[:2]) if '/' in hl else (None, None)
    # 壓縮：近 80 日每日＋更早每週一點
    cut = hist[-80:][0][0] if len(hist) > 80 else ''
    old = [r for r in hist if r[0] < cut]
    wk = [r for i, r in enumerate(old) if i % 5 == 0]
    return s, dict(f=TODAY.isoformat(), h=wk + hist[-80:], dv=[d for d in divs if d[0] >= (TODAY - dt.timedelta(days=760)).isoformat()],
                   mc=num((sm.get('MarketCap') or {}).get('value')), hi=hi, lo=lo, y=num((sm.get('Yield') or {}).get('value')))
n = 0
with ThreadPoolExecutor(THREADS) as ex:
    for s, d in ex.map(det, todo):
        if d: DET[s] = d; n += 1
        if n and n % 50 == 0: jsave(DP, DET); log('  details', n)
DET = {s: d for s, d in DET.items() if s in U}
jsave(DP, DET)
log('  details fetched', n, 'total covered', len(DET))

# ---------- 4. 指標與分類 ----------
log('4 metrics & tags')
ISS = ['State Street SPDR', 'State Street', 'iShares', 'Vanguard', 'SPDR', 'Invesco', 'Schwab', 'First Trust', 'Global X', 'ProShares', 'Direxion', 'ARK', 'JPMorgan', 'J.P. Morgan',
       'Fidelity', 'VanEck', 'WisdomTree', 'Pacer', 'Roundhill', 'YieldMax', 'NEOS', 'Amplify', 'Franklin', 'Goldman Sachs', 'BlackRock',
       'Dimensional', 'Avantis', 'Xtrackers', 'Defiance', 'GraniteShares', 'Tidal', 'Innovator', 'FT Vest', 'AllianzIM', 'T. Rowe Price',
       'Capital Group', 'Columbia', 'Nuveen', 'PIMCO', 'Janus Henderson', 'American Century', 'Hartford', 'Principal', 'Virtus', 'Simplify',
       'Grayscale', 'Bitwise', 'Rex', 'REX', 'Tema', 'Harbor', 'Alpha Architect', 'Cambria', 'Sprott', 'abrdn', 'KraneShares', 'Franklin Templeton',
       'Texas Capital', 'Main', 'Aptus', 'Strive', 'Kurv', 'Themes', 'Range', 'Matthews', 'Calamos', 'BondBloxx', 'Eaton Vance', 'MFS',
       'Morgan Stanley', 'Putnam', 'Federated Hermes', 'Thrivent', 'Neuberger Berman', 'Western Asset', 'DoubleLine', 'Return Stacked',
       'Leverage Shares', 'Tradr', 'T-Rex', 'Volatility Shares', 'Teucrium', 'United States', 'Invesco DB', 'iPath', 'MicroSectors', 'Sterling']
def issuer(n):
    for i in sorted(ISS, key=len, reverse=True):
        if n.lower().startswith(i.lower()): return {'State Street SPDR': 'SPDR', 'State Street': 'SPDR', 'J.P. Morgan': 'JPMorgan', 'REX': 'Rex', 'T-Rex': 'Rex', 'Franklin Templeton': 'Franklin', 'Invesco DB': 'Invesco'}.get(i, i)
    return re.split(r'\s+', n)[0]
R = lambda p: re.compile(p, re.I)
THEME = [('市值型', R(r'S&P 500|Total (Stock )?Market|Russell (1000|2000|3000)|Large[- ]Cap|Mid[- ]Cap|Small[- ]Cap|Dow Jones Industrial|NASDAQ[- ]100|Nasdaq-100|Core S&P|Total World|Broad Market')),
         ('AI', R(r'\bAI\b|Artificial Intelligence|Robotic|Automation|Machine Learning|Generative')),
         ('半導體', R(r'Semiconductor|Semi\b|Chip')),
         ('科技', R(r'Technology|\bTech\b|Nasdaq|Innovation|Internet|Software|Cloud|Cyber|Digital|FANG|Communication|Information')),
         ('電力基建', R(r'Utilit|Infrastructure|Power|Grid|Nuclear|Uranium|Electrification|Data Center')),
         ('金融', R(r'Financial|Bank|Insurance|Broker')),
         ('高股息', R(r'Dividend|Equity Income|High Yield Equity|Shareholder Yield|Income Equity|Dividend Growth')),
         ('選擇權收益', R(r'Covered Call|Option Income|Premium Income|Buy-?Write|Enhanced Income|Option Strategy|YieldMax|Buffer|Defined Outcome|0DTE|WeeklyPay')),
         ('ESG', R(r'\bESG\b|Sustainab|Climate|Low Carbon|Paris|Responsible|Social')),
         ('電動車', R(r'Electric Vehicle|\bEV\b|Autonomous|Lithium|Battery|Self-Driving')),
         ('醫療生技', R(r'Health|Biotech|Pharma|Medical|Genomic|Life Science')),
         ('綠能', R(r'Clean Energy|Solar|Wind|Hydrogen|Renewable|Green')),
         ('航太衛星', R(r'Aerospace|Defense|Space|Satellite|Drone')),
         ('REITs', R(r'REIT|Real Estate|Mortgage Real')),
         ('黃金原物料', R(r'Gold|Silver|Oil|Crude|Natural Gas|Commodit|Natural Resource|Copper|Metal|Mining|Miners|Agricultur|Energy\b|Platinum|Palladium|Steel')),
         ('加密貨幣', R(r'Bitcoin|Ether|Crypto|Blockchain|Solana|XRP|Digital Asset')),
         ('特別股', R(r'Preferred'))]
MK = [('全球', R(r'Global|World|All Country|ACWI')), ('國際已開發', R(r'International|Developed|EAFE|ex-US|ex US|Ex-U\.S\.')),
      ('新興市場', R(r'Emerging')), ('中國', R(r'China|Chinese|Hong Kong|CSI')), ('日本', R(r'Japan')), ('歐洲', R(r'Europe|Euro|Germany|United Kingdom|U\.K\.|France|Eurozone')),
      ('印度', R(r'India')), ('台灣', R(r'Taiwan')), ('韓國', R(r'Korea')), ('拉丁美洲', R(r'Latin|Brazil|Mexico')), ('亞洲', R(r'Asia|Pacific'))]
BOND = R(r'Bond|Treasury|Treasuries|T-Bill|Muni|Municipal|Corporate|Credit|Fixed Income|Aggregate|TIPS|Mortgage-Backed|\bMBS\b|Floating Rate|Loan|CLO|High Yield(?! Equity)|Income Opportun|Duration|Govt|Government')
def tags(e, m):
    T = {}
    add = lambda g, t: T.setdefault(g, []).append(t)
    n = e['n']
    add('交易所', e['ex'])
    lev = re.search(r'\b[23]X\b|Ultra|Inverse|\bShort\b|\bBear\b|\bBull\b|Leveraged|-1X|1\.5X|2x|3x|Daily Target|Daily Inverse', n, re.I)
    fut = re.search(r'Futures|Strategy Fund|\bDB\b|Commodity Index', n, re.I)
    act = re.search(r'\bActive\b|Actively', n, re.I)
    bond = BOND.search(n) and not lev
    bal = re.search(r'Allocation|Balanced|Multi-Asset|60/40|Moderate|Conservative|Growth & Income', n, re.I)
    if bond: add('類型', '債券型')
    elif bal: add('類型', '平衡型')
    elif not lev: add('類型', '股票型')
    if act: add('類型', '主動式')
    if lev: add('類型', '槓桿反向')
    if fut: add('類型', '期貨型')
    if re.search(r'\bETN\b|Exchange Traded Note', n, re.I): add('類型', 'ETN')
    for t, p in THEME:
        if t in ('高股息', '市值型') and (bond or lev): continue
        if p.search(n): add('投資方向', t)
    if bond:
        add('投資方向', '債券類')
        for t, p in (('美國公債', r'Treasur|T-Bill|Govt|Government'), ('投資級公司債', r'Corporate|Investment Grade|Credit'), ('非投資等級債', r'High Yield|Junk|Fallen Angel'),
                     ('市政債', r'Muni'), ('抗通膨債', r'TIPS|Inflation'), ('房貸證券', r'Mortgage|MBS'), ('浮動利率／貸款', r'Floating|Loan|CLO'), ('綜合債', r'Aggregate|Total Bond|Core Bond')):
            if re.search(p, n, re.I): add('債券', t)
        if re.search(r'0-3 Month|0-1|1-3 Year|Short|Ultra-?Short|T-Bill|Treasury Bill', n, re.I): add('債券年期', '短天期(≤3年)')
        elif re.search(r'3-7|7-10|Intermediate|5-10|3-10', n, re.I): add('債券年期', '中天期(3–10年)')
        elif re.search(r'10-20|20\+|20 Year|25\+|Long', n, re.I): add('債券年期', '長天期(≥10年)')
    mk = [t for t, p in MK if p.search(n)]
    for t in (mk or ['美國'])[:2]: add('各市場', t)
    if act: add('主動式發行公司', e['iss'])
    add('發行公司', e['iss'])
    f = m.get('fq')
    add('配息頻率', {12: '月配', 4: '季配', 2: '半年配', 1: '年配', 0: '不配息'}.get(f, '其他') if f is not None else '資料補齊中')
    def bucket(g, v, cuts, labs):
        BORD[g] = labs
        if v is None: return
        for c, l in zip(cuts, labs):
            if v < c: add(g, l); return
        add(g, labs[-1])
    if m.get('yld'): bucket('殖利率', m['yld'], [2, 4, 6, 10], ['<2%', '2–4%', '4–6%', '6–10%', '≥10%'])
    bucket('規模', m.get('aum'), [0.1, 1, 10, 100], ['<1億美元', '1–10億美元', '10–100億美元', '100–1000億美元', '≥1000億美元'])
    for k, g in (('r1m', '近1月'), ('r3m', '近3月'), ('r1y', '近1年')):
        bucket(g, m.get(k), [-10, 0, 10, 30], ['跌逾10%', '下跌0–10%', '上漲0–10%', '上漲10–30%', '上漲≥30%'])
    bucket('風險', m.get('vola'), [10, 20, 35], ['低波動(<10%)', '中波動(10–20%)', '高波動(20–35%)', '極高波動(≥35%)'])
    bucket('成交金額', m.get('dvol'), [1, 10, 100], ['<100萬美元', '100–1000萬美元', '1000萬–1億美元', '≥1億美元'])
    if SEEN.get(e['c'], '2000') >= (TODAY - dt.timedelta(days=90)).isoformat(): add('新上市', '新上市')
    return {g: sorted(set(v)) for g, v in T.items()}

BORD = {'配息頻率': ['月配', '季配', '半年配', '年配', '不配息', '其他', '資料補齊中'], '債券年期': ['短天期(≤3年)', '中天期(3–10年)', '長天期(≥10年)']}
cdays = sorted(CL)
ROWS = []; SH = [dict(d=[], x={}) for _ in range(8)]
for c, e in sorted(U.items()):
    e['iss'] = issuer(e['n'])
    d = DET.get(c, {})
    h = {k: v for k, v in d.get('h', [])}
    for k in cdays:
        if c in CL[k]: h[k] = CL[k][c][0]
    hs = sorted(h.items())
    m = {}
    p = e.get('p') or (hs[-1][1] if hs else None)
    m['p'] = p; m['chg'] = e.get('chg')
    divs = d.get('dv', [])
    for k, days in (('r1m', 30), ('r3m', 91), ('r1y', 365)):
        a = (TODAY - dt.timedelta(days=days)).isoformat()
        cand = [x for x in hs if x[0] <= a and x[0] >= (TODAY - dt.timedelta(days=days + 9)).isoformat()]
        if cand and p:
            ad, p0 = cand[-1]
            r = (p + sum(v for dd, v in divs if dd > ad)) / p0 - 1
            m[k] = round(r * 100, 2) if r > -0.95 else None
    daily = [x for x in hs if x[0] >= (TODAY - dt.timedelta(days=120)).isoformat()]
    rets = [math.log(daily[i][1] / daily[i - 1][1]) for i in range(1, len(daily)) if daily[i - 1][1]]
    m['vola'] = round(statistics.pstdev(rets[-60:]) * math.sqrt(252) * 100, 1) if len(rets) >= 20 else None
    y1 = [x for x in divs if x[0] > (TODAY - dt.timedelta(days=365)).isoformat()]
    if d:
        m['div12'] = round(sum(v for _, v in y1), 4)
        nn = len(y1); m['fq'] = 0 if not nn else 12 if nn >= 10 else 4 if nn >= 3 else 2 if nn == 2 else 1
        if nn > 13: m['fq'] = 12
        m['yld'] = round(m['div12'] / p * 100, 2) if p and m['div12'] else None
    m['aum'] = round(d['mc'] / 1e9, 2) if d.get('mc') else None   # 單位：十億美元＝10億美元
    m['dvol'] = round((p or 0) * (e.get('vol') or 0) / 1e6, 2) if e.get('vol') else None
    t = tags(e, m)
    row = dict(c=c, n=e['n'], ex=e['ex'], iss=e['iss'], t=t, **{k: v for k, v in m.items() if v is not None and k != 'fq'})
    if 'fq' in m: row['fq'] = m['fq']
    if d.get('hi'): row['hi'] = d['hi']; row['lo'] = d['lo']
    if d.get('f'): row['df'] = d['f']
    ROWS.append(row)
    sh = SH[ord(c[0]) % 8]
    sh['x'][c] = dict(s=[x for x in hs if x[0] >= (TODAY - dt.timedelta(days=100)).isoformat()], dv=divs[::-1])
meta = dict(updated=dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime('%Y-%m-%d %H:%M'), lastDay=max([r.get('qd') or '' for r in U.values()] or ['']),
            count=len(ROWS), covered=len(DET), order=BORD, src=['Nasdaq Trader 代號目錄（全美上市 ETF）', 'Nasdaq 官方行情（收盤、歷史價格、配息、市值）'])
jsave(os.path.join(OUT, 'us.json'), dict(meta=meta, etfs=ROWS))
for i, sh in enumerate(SH): jsave(os.path.join(OUT, f'us_d{i}.json'), sh['x'])
log('done', len(ROWS), 'covered', len(DET), 'minutes', round((time.time() - T0) / 60, 1))
