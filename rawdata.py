#!/usr/bin/env python3
"""v4 raw auction collector: every pending item from the public RealAuction preview scans in /workspace/auc/statewide
(td/*.json tax deeds, fc/*.json foreclosures, area W = still scheduled) + Orange foreclosures (fc_all.json, scraped
separately) + extra land sources (extra_*.json). Returns normalized dicts (same shape as fc_all.json)."""
import time, glob, json, os, re

SW = '/workspace/auc/statewide'

def money(v):
    try: return float(str(v).replace('$', '').replace(',', '').strip())
    except Exception: return None

def norm(raw, county, host, date, kind):
    street = (raw.get('Property Address') or '').strip()
    a2 = (raw.get('addr2') or '').strip()
    if street and a2: addr = f'{street} {a2}'
    else: addr = street or a2
    case = re.sub(r'\s*\(\d+\)\s*$', '', raw.get('Case #') or '').strip()
    # Most counties use 'Parcel ID'; Hernando uses 'Parcel Key' and Citrus 'Alternate Key' (= DOR ALT_KEY).
    pkey = next((k for k in ('Parcel ID', 'Parcel Key', 'Alternate Key') if (raw.get(k) or '').strip()), 'Parcel ID')
    parcel = (raw.get(pkey) or '').strip()
    multi = bool(re.search(r'MULTIPLE', parcel, re.I))
    if not re.search(r'\d', parcel): parcel = None          # 'Property Appraiser' / 'PERSONAL PROPERTY' / 'MULTIPLE PARCELS'
    plink = raw.get(pkey + '_link')
    if plink and (re.search(r'[=/]$', plink) or re.search(r'MULTIPLE', plink, re.I)): plink = None    # link without the parcel id
    d = dict(county=county, host=host, date=date, aid=raw['AID'], case=case, parcel=parcel,
             plink=plink, street=street, addr=addr, multi=multi or None,
             av=money(raw.get('Assessed Value')) or money(raw.get('Property App. Market Value')),
             url=f'https://{host}/index.cfm?zaction=AUCTION&Zmethod=PREVIEW&AUCTIONDATE={date}',
             detail=f'https://{host}/index.cfm?zaction=auction&zmethod=details&AID={raw["AID"]}')
    if kind == 'TD':
        d['ob'] = money(raw.get('Opening Bid')); d['cert'] = raw.get('Certificate #')
    else:
        d['fj'] = money(raw.get('Final Judgment Amount')); d['pmax'] = raw.get('Plaintiff Max Bid') or raw.get('Plaintiff max bid')
        # P15 (20/11): o "Hidden" do HTML é fixo; só vale como oculto se a lista foi lida com o campo P do UPDATE
        if d['pmax'] == 'Hidden' and not raw.get('pmaxSrc'): d['pmax'] = None
        if raw.get('pmaxAt'): d['pmaxAt'] = raw['pmaxAt']
    return d

def collect():
    """-> list of (src, item)"""
    out, seen = [], set()
    for kind, sub, dom in (('TD', 'td', 'realtaxdeed'), ('FC', 'fc', 'realforeclose')):
        for f in sorted(glob.glob(os.path.join(SW, sub, '*.json'))):
            base = os.path.basename(f)[:-5]
            county, date = base.rsplit('_', 1)
            # P51/P53 (17/12): myorangeclerk previews now parse full fields; read them directly (fc_all.json remains fallback)
            date = date.replace('-', '/')
            # host: tax deeds may live on the combined realforeclose site
            host = None
            try: rows = json.load(open(f))
            except Exception: continue
            for r in rows:
                if r.get('area') != 'W' or 'Case #' not in r: continue
                if kind == 'TD' and (r.get('Auction Type') or 'TAXDEED').upper() != 'TAXDEED': continue
                if host is None:
                    lk = r.get('Parcel ID_link') or ''
                    host = f"{ {'stjohns': 'saintjohns'}.get(county, county) if kind == 'FC' else county}.{dom}.com"
                key = (kind, r['AID'])
                if key in seen: continue
                seen.add(key)
                d = norm(r, county, host, date, kind)
                d['scan'] = time.strftime('%Y-%m-%d', time.localtime(os.path.getmtime(f)))   # when this RealAuction list was read
                if r.get('Case #_link'): d['clink'] = r['Case #_link']
                out.append((kind, d))
    # tax deeds: real host from the RealAuction calendar (some counties run TD on the combined realforeclose site)
    evh = {}
    try:
        for h, d, k, n, t in json.load(open(os.path.join(SW, 'events.json'))):
            if k == 'Tax Deed': evh.setdefault((h.split('.')[0].replace('-', ''), d), h)
    except Exception: pass
    for k, x in out:
        if k != 'TD': continue
        h = evh.get((x['county'], x['date']))
        if h and h != x['host']:
            x['url'] = x['url'].replace(x['host'], h); x['detail'] = x['detail'].replace(x['host'], h); x['host'] = h
    try: OUPD = json.load(open(os.path.join(SW, 'fco_upd.json')))   # P15: lance do autor do Orange FC (orange_upd.py)
    except Exception: OUPD = {}
    for x in json.load(open(os.path.join(SW, 'fc_all.json'))):
        if x['county'] == 'myorangeclerk' and ('FC', x['aid']) not in seen:
            seen.add(('FC', x['aid'])); y = dict(x); u = OUPD.get(str(x['aid']))
            if y.get('pmax') == 'Hidden': y['pmax'] = None            # P15: leitura antiga (HTML), não é "oculto"
            if u: y['pmax'] = u['P'] if str(u['P']).startswith('$') else 'Hidden'; y['pmaxAt'] = u['at']
            out.append(('FC', y))
    for f in sorted(glob.glob(os.path.join(SW, 'extra_*.json'))):
        for x in json.load(open(f)):
            out.append((x.get('src', 'OT'), x))
    return out

def closed_cases():
    """(case_or_aid, ISO date) of RealAuction items no longer pending (area C: canceled, redeemed, sold) in the scanned
    preview lists – used to keep stale PropertyOnion export rows from re-adding them as PO-only items.
    PROPOSTA 44 (17/12, aprovada): em Orange (myorangeclerk), o preview vem só com AID (sem Case #) → casa também pelo AID
    e resolve o nº do processo via fc_all.json / results_history.json."""
    out = set()
    cxl_aids = {}   # (county, aid) -> set of iso dates
    for sub in ('td', 'fc'):
        for f in glob.glob(os.path.join(SW, sub, '*.json')):
            base = os.path.basename(f)[:-5]
            co, date = base.rsplit('_', 1)          # county, MM-DD-YYYY
            iso = date[6:] + '-' + date[:2] + '-' + date[3:5]
            try: rows = json.load(open(f))
            except Exception: continue
            for r in rows:
                if r.get('area') == 'C':
                    if r.get('Case #'):
                        out.add((re.sub(r'\s*\(\d+\)\s*$', '', r['Case #']).strip(), iso))
                    if r.get('AID'):
                        aid = str(r['AID']).strip()
                        out.add(('AID:' + aid, iso))
                        cxl_aids.setdefault(aid, set()).add(iso)
                    # P54 (17/12): also index canceled items by normalized street and parcel digits
                    st_raw = (r.get('Property Address') or '').strip()
                    if st_raw:
                        st_n = re.sub(r'\s+', ' ', re.sub(r'[^A-Z0-9 ]', ' ', st_raw.upper())).strip()
                        if st_n: out.add(('ADDR:' + st_n, iso))
                    p_raw = next((r.get(k) for k in ('Parcel ID', 'Parcel Key', 'Alternate Key') if (r.get(k) or '').strip()), '')
                    p_dig = re.sub(r'[^0-9]', '', p_raw or '').lstrip('0')
                    if len(p_dig) >= 6: out.add(('PARCEL:' + p_dig, iso))
    # resolve canceled Orange (and any other) AIDs to Case # via fc_all.json and results_history.json
    if cxl_aids:
        for fn in ('fc_all.json', 'results_history.json'):
            p = os.path.join(SW, fn)
            if not os.path.exists(p): continue
            try: data = json.load(open(p))
            except Exception: continue
            rows_ = data if isinstance(data, list) else (data.values() if isinstance(data, dict) else [])
            for x in rows_:
                if not isinstance(x, dict): continue
                aid = str(x.get('aid') or x.get('AID') or '').strip()
                if aid in cxl_aids:
                    cs = re.sub(r'\s*\(\d+\)\s*$', '', str(x.get('case') or x.get('Case #') or '')).strip()
                    if cs:
                        for iso_d in cxl_aids[aid]: out.add((cs, iso_d))
    return out

if __name__ == '__main__':
    import collections
    c = collect()
    print(len(c), collections.Counter(k for k, _ in c))
    print(collections.Counter((k, x['county']) for k, x in c).most_common(100))
