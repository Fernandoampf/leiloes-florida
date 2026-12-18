#!/usr/bin/env python3
"""Local comparable sales (DOR NAL roll, offline): restrict comps to the subject's SUBDIVISION first, then to rings
around it, then fall back to the old ZIP comps.

Location without coordinates: NAL sales carry no lat/lon, but every parcel has its PLSS Township / Range / Section.
Sections are ~1 x 1 mile cells, so the section centroid places a parcel within ~0.5 mi. Rings are therefore
approximate: '≈0,5 mi' = same section, '≈1 mi' = section centres ≤ 1 mi apart (same + 4 adjacent), '≈3 mi'.

Subdivision: S_LEGAL (short legal) starts with the plat name ('SOUTHERN HILLS PLANTATION PH 2 ...'); we strip
phase/unit/lot/block tokens. NBRHD_CD (appraiser neighbourhood) is the fallback key when the legal is empty.
Cache: cache/local/<county>.json (re-scanned when the raw roll is newer or new subject parcels appear)."""
import csv, io, json, math, os, re, statistics, zipfile
import nal

HERE = os.path.dirname(os.path.abspath(__file__))
C = os.path.join(HERE, 'cache', 'local')
MONTHS = 18                      # sales window
CUT = re.compile(r'\b(PH(ASE)?|UNIT|UNREC|REPLAT|ADD(ITION)?|SEC(TION)?|BLK|BLOCK|LOT|LOTS|TRACT|TR|PB|PG|ORB|OR|REV|AMENDED|AMD|FIRST|SECOND|THIRD|1ST|2ND|3RD|4TH)\b.*$')
CACHE_VER = 5
LANDBANK = re.compile(r'\b(LAND|LANDS|INVEST\w*|PROPERT\w*|HOLDINGS?|CAPITAL|FINANCIAL|REALTY|ACQUISITIONS?|FUNDS?|PARTNERS|VENTURES|ASSETS?|EQUITY|TRUST)\b')
# builders: national/regional brands + generic builder words (current owner of a vacant lot bought in the last 12 months)
BRANDS = [('D.R. Horton', r'\bD\s*R\s*HORTON|\bDR HORTON'), ('Lennar', r'LENNAR'), ('LGI Homes', r'\bLGI\b'), ('Adams Homes', r'ADAMS HOMES'),
          ('Maronda Homes', r'MARONDA'), ('Perry Homes', r'PERRY HOMES'), ('Meritage Homes', r'MERITAGE'), ('Taylor Morrison', r'TAYLOR MORRISON'),
          ('KB Home', r'\bKB HOME'), ('Pulte / Centex / Del Webb', r'PULTE|CENTEX|DEL WEBB'), ('Highland Homes', r'HIGHLAND HOMES'),
          ('Holiday Builders', r'HOLIDAY BUILDERS'), ('Dream Finders', r'DREAM FINDERS'), ('Mattamy Homes', r'MATTAMY'), ('Ryan Homes / NVR', r'RYAN HOMES|\bNVR\b'),
          ('Toll Brothers', r'TOLL BROTHERS|\bTOLL FL'), ('Ashton Woods', r'ASHTON WOODS'), ('Stanley Martin', r'STANLEY MARTIN'), ('William Ryan', r'WILLIAM RYAN'),
          ('Park Square', r'PARK SQUARE'), ('Starlight Homes', r'STARLIGHT HOMES'), ('Landsea Homes', r'LANDSEA'), ('Smart Homes', r'SMART HOMES'),
          ('Ryland', r'RYLAND'), ('GL Homes', r'\bG\s*L HOMES'), ('Clayton Homes', r'CLAYTON'), ('Dream Homes', r'DREAM HOMES')]
BRAND_RE = [(n, re.compile(r)) for n, r in BRANDS]
BLD_RE = re.compile(r'\b(HOMES|HOMEBUILDERS?|BUILDERS?|BUILDING|CONSTRUCTION|CONTRACTORS?|CONTRACTING|DEVELOPMENT|DEVELOPERS?|COMMUNITIES|RESIDENTIAL)\b')
NOT_BLD = re.compile(r'CONSERVANCY|PRESERVE|DISTRICT|AUTHORITY|CHURCH|MINISTR|SCHOOL|UNIVERSITY|HOMEOWNERS|ASSOCIATION|\bASSN\b|\bPOA\b|\bHOA\b|COUNTY|CITY OF|STATE OF|TRUSTEE|\bBANK\b|HABITAT')
CORP = re.compile(r'\b(LLC|INC|CORP|CORPORATION|LP|LTD|CO)\b')
def builder_name(own):
    o = re.sub(r'[^A-Z0-9 &]', ' ', (own or '').upper()); o = re.sub(r'\s+', ' ', o).strip()
    if not o or NOT_BLD.search(o): return None, o
    for n, rx in BRAND_RE:
        if rx.search(o): return n, o
    if BLD_RE.search(o) and CORP.search(o): return o.title(), o
    return None, o

GOLF = re.compile(r'GOLF|COUNTRY CLUB|\bG ?& ?CC\b|\bCC\b|PLANTATION|FAIRWAY|LINKS')

def subname(legal):
    s = re.sub(r'[^A-Z0-9 &]', ' ', str(legal or '').upper())
    s = re.sub(r'\s+', ' ', s).strip()
    if not s or re.match(r'^(\d|COM |BEG |N |S |E |W |THE [NSEW] |PARCEL|PT |PART |ALL |TRACT |SEC |SECTION )', s): return ''
    s = CUT.sub('', s).strip()
    s = re.sub(r'\s+\d+[A-Z]?$', '', s).strip()
    return s if len(s) >= 4 else ''

def trs_xy(twn, rng, sec):
    """approximate PLSS section centre in miles (x east, y north) from Township/Range/Section (Tallahassee meridian)."""
    mt = re.match(r'\s*0*(\d+)\s*([NS])', str(twn or '').upper()); mr = re.match(r'\s*0*(\d+)\s*([EW])', str(rng or '').upper())
    try: s = int(float(sec))
    except Exception: return None
    if not mt or not mr or not (1 <= s <= 36): return None
    t, ns = int(mt.group(1)), mt.group(2); r, ew = int(mr.group(1)), mr.group(2)
    row = (s - 1) // 6; k = (s - 1) % 6
    col = (5 - k) if row % 2 == 0 else k                                # sections run 1→6 east-to-west, then back
    west = (r - 1) * 6 if ew == 'E' else -r * 6
    north = -(t - 1) * 6 if ns == 'S' else t * 6
    return (round(west + col + 0.5, 2), round(north - row - 0.5, 2))

def data_anchor(hist, nowm):
    """last month (y*12+m) with >= 50% of the median monthly sale count — the roll's sales cutoff; never after today."""
    vs = sorted(v for m, v in hist.items() if m <= nowm)
    if len(vs) < 6: return nowm
    med = vs[len(vs) // 2]
    ok = [m for m, v in hist.items() if m <= nowm and v >= 0.5 * med]
    return max(ok) if ok else nowm

def anchor_ym(d, today):
    """(year, month) where the 12-month sales window ends for this county cache (falls back to today)."""
    a = (d or {}).get('anc')
    return (int(a[0]), int(a[1])) if a else (int(today[:4]), int(today[5:7]))

def _i(v):
    try: return int(float(v))
    except Exception: return None

def scan(county, zpath, targets, today):
    """targets: set of normalised parcel ids. Returns subjects, recent qualified sales and per-area counters."""
    z = zipfile.ZipFile(zpath); n = [x for x in z.namelist() if x.lower().endswith('.csv')][0]
    rd = csv.DictReader(io.TextIOWrapper(z.open(n), encoding='latin-1', newline=''))
    ty, tm = int(today[:4]), int(today[5:7]); lim = ty * 12 + tm - MONTHS
    subj, sales, area = {}, [], {}
    lotbuys, newc, lsale = [], {}, {}            # (owner, sub key, zip key) of vacant-lot sales in 12 months; new construction per area
    hist, cand = {}, []                          # sale-month histogram (data cutoff) and candidate vacant-lot sales (window applied after the pass)
    for row in rd:
        uc = (row.get('DOR_UC') or '').zfill(3)
        sub = subname(row.get('S_LEGAL')); nb = (row.get('NBRHD_CD') or '').strip().lstrip('0')
        xy = trs_xy(row.get('TWN'), row.get('RNG'), row.get('SEC'))
        jv = _i(row.get('JV')); lvg = _i(row.get('TOT_LVG_AREA')); lsq = _i(row.get('LND_SQFOOT')); ayb = _i(row.get('ACT_YR_BLT'))
        res = uc in ('000', '001', '002', '004', '005', '008')
        st = nal.nstreet(row.get('PHY_ADDR1') or ''); st = ('r:' + st + '|' + (row.get('PHY_ZIPCD') or '')[:5]) if st else None
        xk = ('x:%s' % (xy,)) if xy else None             # PLSS section ≈ 1 sq mi ≈ 0.5 mi radius around the lot
        for key in (('s:' + sub) if sub else None, ('n:' + nb) if nb else None, st, xk):
            if not key or not res: continue
            a = area.get(key)
            if a is None: a = area[key] = [0, 0, 0, []]
            a[0] += 1
            if uc == '000': a[1] += 1
            else:
                a[2] += 1
                if jv and uc in ('001', '004') and len(a[3]) < 400: a[3].append(jv)
        zk = 'z:' + (row.get('PHY_ZIPCD') or '')[:5] if row.get('PHY_ZIPCD') else None
        if uc in ('001', '002', '004', '007') and ayb and ayb >= int(today[:4]) - 2:
            for k in (('s:' + sub) if sub else None, zk):
                if k: newc[k] = newc.get(k, 0) + 1
        for k in ('1', '2'):
            yr_ = _i(row.get('SALE_YR' + k))
            if yr_ and yr_ >= ty - 2:
                mm = yr_ * 12 + (_i(row.get('SALE_MO' + k)) or 6); hist[mm] = hist.get(mm, 0) + 1
        if uc == '000':
            ks_ = [(_i(row.get('SALE_YR' + k)), _i(row.get('SALE_MO' + k)) or 6, _i(row.get('SALE_PRC' + k)) or 0, row.get('VI_CD' + k), (row.get('MULTI_PAR_SAL' + k) or '').strip()) for k in ('1', '2')]
            if any(y and y >= ty - 3 for y, *_ in ks_):
                cand.append((ks_, (row.get('OWN_NAME') or '').strip(), ('s:' + sub) if sub else None, ('n:' + nb) if nb else None, zk, xk))
        pid = nal.npid(row.get('PARCEL_ID')); ak = nal.npid(row.get('ALT_KEY'))
        hit = pid if pid in targets else (ak if ak and ak in targets else None)
        if hit:
            subj[hit] = dict(sub=sub, nb=nb, st=st, xy=xy, xk=xk, uc=uc, lsq=lsq, lvg=lvg, ayb=ayb, jv=jv, leg=(row.get('S_LEGAL') or '')[:80], pid=row.get('PARCEL_ID'))
        for k in ('1', '2'):
            prc = _i(row.get('SALE_PRC' + k)); yr = _i(row.get('SALE_YR' + k)); mo = _i(row.get('SALE_MO' + k)) or 6
            if not prc or not yr or yr * 12 + mo < lim: continue
            if prc < 1000 or row.get('QUAL_CD' + k) != '01' or row.get('MULTI_PAR_SAL' + k): continue
            if jv and (prc < 0.25 * jv or prc > 4 * jv): continue          # obvious non-market vs the parcel's own value
            sales.append([sub, nb, xy[0] if xy else None, xy[1] if xy else None, uc, prc, yr, mo, lvg, ayb, lsq,
                          (row.get('PHY_ADDR1') or '').strip().title(), (row.get('PHY_ZIPCD') or '')[:5], row.get('VI_CD' + k), pid])
            break
    # 12-month window ends at the roll's data cutoff (last month with ≥ 50% of the median monthly sales), not at today:
    # the 2026 preliminary roll stops in ~May 2026, so "12 months before today (Oct)" kept only ~7 months of data (bug 28/10)
    anc = data_anchor(hist, ty * 12 + tm)
    for ks_, own, sk, nk, zk, xk in cand:
        for yr_, mo_, pr_, vi_, mp_ in ks_:
            if yr_ and anc - 12 < yr_ * 12 + mo_ <= anc and pr_ >= 1000 and vi_ == 'V':
                if not mp_:          # absorption: every single-parcel vacant-lot sale (any qualification code)
                    for kk in (sk, nk, zk, xk):
                        if kk: lsale[kk] = lsale.get(kk, 0) + 1
                lotbuys.append((own, sk, zk, xk)); break
    out_area = {}
    for k, a in area.items():
        out_area[k] = [a[0], a[1], a[2], round(statistics.median(a[3])) if a[3] else None]
    # builders = known brands / builder words, or companies that bought ≥ 5 vacant lots in 12 months in this county
    cnt = {}
    for own, _, _, _ in lotbuys:
        _, o = builder_name(own); cnt[o] = cnt.get(o, 0) + 1
    bld, tops = {}, {}
    for own, sk, zk, xk in lotbuys:
        n, o = builder_name(own)
        if not n and cnt.get(o, 0) >= 5 and CORP.search(o) and not NOT_BLD.search(o) and not LANDBANK.search(o): n = o.title()
        if not n: continue
        tops[n] = tops.get(n, 0) + 1
        for k in (sk, zk, xk):
            if not k: continue
            b = bld.setdefault(k, [0, {}]); b[0] += 1; b[1][n] = b[1].get(n, 0) + 1
    out_bld = {k: [v[0], newc.get(k, 0), sorted(v[1].items(), key=lambda t: -t[1])[:5]] for k, v in bld.items()}
    for k, v in newc.items():
        if k not in out_bld and v >= 5: out_bld[k] = [0, v, []]
    return dict(subj=subj, sales=sales, area=out_area, bld=out_bld, btop=sorted(tops.items(), key=lambda t: -t[1])[:25], ls=lsale, anc=[(anc - 1) // 12, (anc - 1) % 12 + 1], ver=CACHE_VER)

def load(county, targets, today):
    zp = nal.zips().get(county)
    if not zp: return None
    os.makedirs(C, exist_ok=True)
    p = os.path.join(C, county + '.json')
    d = None
    if os.path.exists(p):
        try: d = json.load(open(p))
        except Exception: d = None
    if d is None or d.get('ver') != CACHE_VER or os.path.getmtime(zp) > os.path.getmtime(p) or not set(targets) <= set(d.get('tp', [])) or d.get('today', '')[:7] != today[:7]:
        tp = sorted(set(targets) | set((d or {}).get('tp', [])))
        d = scan(county, zp, set(tp), today); d['tp'] = tp; d['today'] = today
        json.dump(d, open(p, 'w'))
    return d

TH_RE = re.compile(r'\b(TOWNHOM\w*|TOWNHOUS\w*|TWNHS|TWNHM|ROW\s*HOUSE)\b', re.I)
TH_LSQ_MAX = 3600    # parcela com área de terreno pequena (parede comum / townhouse)

def is_townhouse(sub, leg, lsq, ty_hint=None):
    """PROPOSTA 46 (aprovada 15/12): distingue townhouse de casa térrea dentro do grupo sfr (DOR 001)."""
    if ty_hint == 'Townhouse': return True
    if sub and TH_RE.search(str(sub)): return True
    if leg and TH_RE.search(str(leg)): return True
    if lsq and 0 < lsq <= TH_LSQ_MAX: return True
    return False

def _group(uc):
    return 'land' if uc == '000' else 'sfr' if uc in ('001', '007') else 'condo' if uc in ('004', '005') else 'mob' if uc == '002' else 'multi' if uc in ('003', '008') else None

LEVELS = [('sub', 'mesma subdivisão'), ('r05', '≈0,5 mi (mesma seção)'), ('r1', '≈1 mi'), ('r2', '≈2 mi (US$/pé², mesma área e idade)'), ('r3', '≈3 mi')]
BASE = dict(sub=75, r05=65, r1=55, r2=45, r3=40)

def estimate(d, pid, zh_of, today, ty_hint=None):
    """-> dict(lvl, lvlTxt, n, est, lo, hi, conf, confTxt, comps[], ctx{}) or None. zh_of(zip) -> Zillow ZHVI series."""
    s = d['subj'].get(pid) if d else None
    if not s: return None
    g = _group(s['uc'])
    if not g: return None
    land = g == 'land'
    size = s['lsq'] if land else s['lvg']
    ctx = dict(sub=s['sub'] or None, leg=s['leg'] or None)
    a = d['area'].get('s:' + s['sub']) if s['sub'] else None
    if not a and s['nb']: a = d['area'].get('n:' + s['nb']); ctx['by'] = 'bairro do PA'
    if a and a[0]:
        ctx.update(nTot=a[0], nVac=a[1], nBuilt=a[2], pctBuilt=round(100 * a[2] / a[0]), medBuilt=a[3])
    rs = d['area'].get(s.get('st')) if s.get('st') else None
    if rs and rs[0] >= 4: ctx.update(stTot=rs[0], stPct=round(100 * rs[2] / rs[0]))
    if s['sub'] and GOLF.search(s['sub']): ctx['golf'] = True
    B = d.get('bld') or {}
    bs = B.get('s:' + s['sub']) if s['sub'] else None
    zk = 'z:' + (s.get('st') or '|').split('|')[-1] if s.get('st') else None
    bz = B.get(zk) if zk else None
    if bs or bz: ctx['bld'] = dict(sub=bs, zip=bz, zk=zk[2:] if zk else None)
    # ≈0.5 mi around the lot (its PLSS section): stock, 12-month lot sales and builder buys — used by the supply rule
    xk = s.get('xk')
    if xk and d['area'].get(xk):
        ax = d['area'][xk]; bx = B.get(xk)
        ctx['sec05'] = dict(nTot=ax[0], nVac=ax[1], nBuilt=ax[2], s12=(d.get('ls') or {}).get(xk, 0), bld=(bx[0] if bx else 0),
                          pctBuilt=round(100 * ax[2] / ax[0]) if ax[0] else None)
    big = bool(a and a[0] > 3000)
    # absorption: qualified sales in the last 12 months inside the same subdivision (or appraiser neighbourhood)
    ty_, tm_ = int(today[:4]), int(today[5:7]); nowm = ty_ * 12 + tm_   # (28/10: a âncora do rol vale só para a liquidez; mudar a absorção daqui é mudança de regra — proposta no DIARIO)
    keyf = (lambda r: r[0] == s['sub']) if s['sub'] else ((lambda r: r[1] == s['nb']) if s['nb'] else None)
    if keyf and a:
        sl = sb = 0
        for r in d['sales']:
            if nowm - (r[6] * 12 + r[7]) > 12 or not keyf(r): continue
            if r[4] == '000' and r[13] == 'V': sl += 1
            elif r[4] in ('001', '002', '004', '005', '007', '008') and r[13] != 'V': sb += 1
        LS = d.get('ls') or {}
        lk = ('s:' + s['sub']) if s['sub'] else ('n:' + s['nb'])
        if lk in LS: sl = LS[lk]
        ctx['abs'] = dict(lots=sl, built=sb, nVac=a[1], nBuilt=a[2],
                          rLots=round(sl / a[1], 4) if a[1] else None, rBuilt=round(sb / a[2], 4) if a[2] else None)
    ty, tm = int(today[:4]), int(today[5:7])
    def fac(z, yr, mo):
        zz = zh_of(z)
        if not zz or not zz.get('v'): return 1.0
        ends, vs = zz['end'], zz['v']; key = f'{yr}-{mo:02d}'
        at = next((v for e, v in zip(ends, vs) if e[:7] == key), None)
        if at is None: at = vs[0] if key < ends[0][:7] else None
        return max(0.85, min(1.15, vs[-1] / at)) if at else 1.0
    if land and s['xy']:
        # saída "construir": casas novas (construídas nos últimos 4 anos, ≥ 2022) vendidas a ≈1 mi — P50/P75/P90 de preço e US$/pé²
        P_, F_, Z_ = [], [], []
        for r in d['sales']:
            if _group(r[4]) != 'sfr' or r[13] == 'V' or not r[9] or r[9] < ty - 4 or not r[8] or r[2] is None: continue
            if math.hypot(r[2] - s['xy'][0], r[3] - s['xy'][1]) > 1.01: continue
            f = fac(r[12], r[6], r[7]); P_.append(r[5] * f); F_.append(r[5] * f / r[8]); Z_.append(r[8])
        if len(P_) >= 3:
            P_.sort(); F_.sort(); Z_.sort()
            qq = lambda v, p: v[min(len(v) - 1, int(p * (len(v) - 1) + 0.5))]
            ctx['newH'] = dict(n=len(P_), p50=round(qq(P_, .5)), p75=round(qq(P_, .75)), p90=round(qq(P_, .9)),
                               f50=round(qq(F_, .5)), f75=round(qq(F_, .75)), f90=round(qq(F_, .9)), sz50=round(qq(Z_, .5)), sz75=round(qq(Z_, .75)), since=ty - 4)
    subj_th = is_townhouse(s['sub'], s['leg'], s['lsq'], ty_hint) if g == 'sfr' else False
    cand = []
    drop_type = 0
    for r in d['sales']:
        sub, nb, x, y, uc, prc, yr, mo, lvg, ayb, lsq, addr, zp, vi, rpid = r
        if rpid == nal.npid(s['pid']) or _group(uc) != g: continue
        if land:
            if vi != 'V' or not lsq or not size or not (0.5 * size <= lsq <= 1.5 * size): continue
        else:
            if vi == 'V' or not lvg: continue
            if size and not (0.75 * size <= lvg <= 1.25 * size): continue
            if s['ayb'] and ayb and abs(ayb - s['ayb']) > 10: continue   # PROPOSTA 46(c): ano ±10
            if g == 'sfr':
                same_sub_ = bool(s['sub'] and sub == s['sub'])
                sale_th = is_townhouse(sub, '', lsq, 'Townhouse' if (same_sub_ and subj_th and (not lsq or lsq <= 5500)) else None)
                if sale_th != subj_th:
                    dist_ = math.hypot(x - s['xy'][0], y - s['xy'][1]) if (x is not None and s['xy']) else None
                    if same_sub_ or (dist_ is not None and dist_ <= 2.01): drop_type += 1
                    continue
        dist = math.hypot(x - s['xy'][0], y - s['xy'][1]) if (x is not None and s['xy']) else None
        f = fac(zp, yr, mo)
        imp = prc * f * ((size / lsq) ** 0.3 if land else (size / lvg if size else 1))
        cand.append(dict(addr=addr or '(sem endereço)', d=f'{yr}-{mo:02d}', p=prc, adj=round(imp), sz=lsq if land else lvg, yb=ayb,
                         mi=round(dist, 1) if dist is not None else None, sub=bool(s['sub'] and sub == s['sub']) or bool(not s['sub'] and s['nb'] and nb == s['nb']), age=(ty * 12 + tm) - (yr * 12 + mo)))
    pick = None
    for lv, txt in LEVELS:
        if lv == 'sub':
            L = [c for c in cand if c['sub'] and (not big or (c['mi'] is not None and c['mi'] <= 1.01))]
            if big: txt = 'mesma subdivisão (≤1 mi)'
        else:
            if (lv == 'r2' and land) or (lv == 'r3' and not land): continue          # houses widen to 2 mi (same size/age, US$/sqft); lots keep the 3 mi ring
            lim = {'r05': 0.01, 'r1': 1.01, 'r2': 2.01, 'r3': 3.01}[lv]
            L = [c for c in cand if c['mi'] is not None and c['mi'] <= lim]
        if len(L) >= 3: pick = (lv, txt, L); break
    if not pick: return dict(lvl=None, ctx=ctx, n=0)
    lv, txt, L = pick
    L.sort(key=lambda c: (c['mi'] if c['mi'] is not None else 9, c['age']))
    L = L[:12]
    # outliers (teardown/assemblage sales coded vacant, distressed transfers): drop comps >1.8x or <0.5x the median when >=3 remain
    m0 = statistics.median(c['adj'] for c in L)
    K = [c for c in L if 0.5 * m0 <= c['adj'] <= 1.8 * m0]
    nout = len(L) - len(K)
    if len(K) >= 3: L = K
    else: nout = 0
    vals = sorted(c['adj'] for c in L)
    q = lambda p: vals[min(len(vals) - 1, int(p * (len(vals) - 1) + 0.5))]
    lo, hi = q(0.25), q(0.75)
    # PROPOSTA 46(d): mediana; quando < 5 comps do mesmo tipo (construído), usar P25 (conservador) e marcar "revenda conservadora"
    cons = (not land) and len(L) < 5
    est = lo if cons else statistics.median(vals)
    conf = BASE[lv] + min(15, 2 * (len(L) - 3))
    disp = (hi - lo) / est if est else 1
    conf -= 25 if disp > 0.6 else 12 if disp > 0.35 else 0
    if min(c['age'] for c in L) > 12: conf -= 5
    conf = max(0, min(100, conf))
    return dict(lvl=lv, lvlTxt=txt, n=len(L), est=round(est), lo=round(lo), hi=round(hi), conf=conf,
                confTxt='alta' if conf >= 70 else 'média' if conf >= 50 else 'baixa', g=('townhouse' if subj_th else g),
                cons=cons or None, dropType=drop_type or None,
                comps=[[c['addr'], c['d'], c['p'], c['sz'], c['yb'], c['mi'], c['adj']] for c in L], ctx=ctx, nout=nout)

def backtest(d, zh_of, today, months=6, cap=400):
    """Leave-one-out validation on the state roll: each qualified sale of the last `months` months is valued by
    estimate() from the OTHER sales (the parcel itself is excluded). -> {g: dict(n, mae, bias, maeP25)} for land and sfr.
    mae = median |est/price − 1| (current rule: median of comps); maeP25 = same for the old rule (P25)."""
    if not d or not d.get('sales'): return {}
    ty, tm = int(today[:4]), int(today[5:7]); nowm = ty * 12 + tm
    out = {}
    for g in ('land', 'sfr'):
        rows = [r for r in d['sales'] if _group(r[4]) == g and nowm - (r[6] * 12 + r[7]) <= months
                and ((r[13] == 'V') if g == 'land' else (r[13] != 'V')) and r[14]]
        step = max(1, len(rows) // cap); rows = rows[::step][:cap]
        e1, e0 = [], []
        for r in rows:
            sub, nb, x, y, uc, prc, yr, mo, lvg, ayb, lsq, addr, zp, vi, rpid = r
            k = '__bt__'
            d['subj'][k] = dict(sub=sub, nb=nb, st=None, xy=(x, y) if x is not None else None, xk=None, uc=uc, lsq=lsq, lvg=lvg,
                                ayb=ayb, jv=None, leg='', pid=rpid)
            try: e = estimate(d, k, zh_of, today)
            finally: d['subj'].pop(k, None)
            if not e or not e.get('lvl'): continue
            e1.append(e['est'] / prc - 1); e0.append(e['lo'] / prc - 1)
        if len(e1) >= 10:
            out[g] = dict(n=len(e1), tried=len(rows), mae=round(statistics.median(abs(v) for v in e1), 3),
                          bias=round(statistics.median(e1), 3), maeP25=round(statistics.median(abs(v) for v in e0), 3),
                          biasP25=round(statistics.median(e0), 3))
    return out


def nearby_sales(d, pid, today, months=12, band=0.20, ty_hint=None):
    """PROPOSTA 7 (Fernando 16/11) + PROPOSTA 46 (aprovada 15/12): closed sales near the subject in the last `months` months
    of the roll, SAME TYPE (townhouse só com townhouse, casa só com casa), living area within ±band, year built ±10.
    Mediana com ≥ 5 comps; P25 (revenda conservadora) com < 5 comps. -> dict or None (houses/townhouses/condos)."""
    s = d['subj'].get(pid) if d else None
    if not s: return None
    g = _group(s['uc'])
    if not g or g == 'land': return None
    size = s['lvg']
    subj_th = is_townhouse(s['sub'], s['leg'], s['lsq'], ty_hint) if g == 'sfr' else False
    ay, am = anchor_ym(d, today); endm = ay * 12 + am
    ty, tm = int(today[:4]), int(today[5:7]); nowm = ty * 12 + tm
    a = d['area'].get('s:' + s['sub']) if s['sub'] else None
    big = bool(a and a[0] > 3000)
    cand = []
    drop_type = 0
    for r in d['sales']:
        sub, nb, x, y, uc, prc, yr, mo, lvg, ayb, lsq, addr, zp, vi, rpid = r
        if rpid == nal.npid(s['pid']) or _group(uc) != g or vi == 'V' or not prc or not lvg: continue
        m = yr * 12 + mo
        if m > nowm or endm - m >= months: continue
        if size and not ((1 - band) * size <= lvg <= (1 + band) * size): continue
        if s['ayb'] and ayb and abs(ayb - s['ayb']) > 10: continue   # PROPOSTA 46(c): ano ±10
        dist = math.hypot(x - s['xy'][0], y - s['xy'][1]) if (x is not None and s['xy']) else None
        same = bool(s['sub'] and sub == s['sub']) or bool(not s['sub'] and s['nb'] and nb == s['nb'])
        if g == 'sfr':
            sale_th = is_townhouse(sub, '', lsq, 'Townhouse' if (same and subj_th and (not lsq or lsq <= 5500)) else None)
            if sale_th != subj_th:
                if same or (dist is not None and dist <= 1.01): drop_type += 1
                continue
        ty_lbl = ('Townhouse' if (g == 'sfr' and subj_th) else {'sfr': 'Casa', 'condo': 'Condo', 'mob': 'Mobile', 'multi': 'Multi'}.get(g, 'Outro'))
        is_new = bool(ayb and yr and ayb >= yr - 1)
        cand.append(dict(addr=addr or '(sem endereço)', d=f'{yr}-{mo:02d}', p=prc, sz=lvg, mi=round(dist, 1) if dist is not None else None, same=same, m=m, yr=ayb, ty=ty_lbl, nw=is_new or None))
    pick = None
    for lv, txt, f in (('sub', 'mesmo condomínio/subdivisão' if (g != 'sfr' or subj_th) else 'mesma subdivisão', lambda c: c['same'] and (not big or (c['mi'] is not None and c['mi'] <= 1.01))),
                       ('r05', '≈0,5 mi (mesma seção)', lambda c: c['mi'] is not None and c['mi'] <= 0.01),
                       ('r1', '≈1 mi', lambda c: c['mi'] is not None and c['mi'] <= 1.01)):
        L = [c for c in cand if f(c)]
        if len(L) >= 3: pick = (lv, txt, L); break
        if L and (not pick or len(L) > len(pick[2])): pick = (lv, txt, L)
    to = f'{ay}-{am:02d}'   # PROPOSTA 14: mês em que termina o rol ("vendas até mm/aa")
    if not pick: return dict(n=0, win=f'{(endm - months + 1) // 12}-{((endm - months) % 12) + 1:02d}', to=to, size=size, dropType=drop_type or None)
    lv, txt, L = pick
    L.sort(key=lambda c: (-c['m'], c['mi'] if c['mi'] is not None else 9))
    L = L[:12]
    ps = sorted(c['p'] for c in L)
    q = lambda p: ps[min(len(ps) - 1, int(p * (len(ps) - 1) + 0.5))]
    lo, hi = q(0.25), q(0.75)
    cons = len(L) < 5
    med = round(lo) if cons else round(statistics.median(ps))
    conf = 'alta' if (len(L) >= 5 and lv in ('sub', 'r05')) else ('média' if len(L) >= 3 else 'baixa')
    return dict(lvl=lv, txt=txt, n=len(L), med=med, lo=lo, hi=hi, size=size, cons=cons or None, dropType=drop_type or None, conf=conf,
                win=f'{(endm - months + 1) // 12}-{((endm - months) % 12) + 1:02d}', to=to,
                l=[[c['addr'], c['d'], c['p'], c['sz'], c['mi'], c.get('yr'), c.get('ty'), 1 if c.get('nw') else 0] for c in L])
