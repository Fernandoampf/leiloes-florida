#!/usr/bin/env python3
"""PropertyOnion Premium CSV exports → left-enrich RealAuction items (+ PO-only upcoming).

Drop zone (outside the public repo): /workspace/auc/statewide/po_exports/
  Files: po_<county>_<YYYY-MM-DD>.csv   e.g. po_orange_2026-10-08.csv
  All files per county are merged, newer rows win by key (case+parcel → parcel → address); rows only in
  older files are kept (partial exports, e.g. 21-day window, don't wipe later auctions). County also read
  from the CSV "County" column when present.

build.py calls enrich() after rawdata.collect(). Raw CSVs are NEVER committed to the site repo.
"""
from __future__ import annotations
import csv, datetime as dt, glob, hashlib, os, re

SW = '/workspace/auc/statewide'
EXPORT_DIR = os.path.join(SW, 'po_exports')

# RealAuction hosts (clerk auction preview) by county slug + kind
HOST = {
    ('orange', 'FC'): 'myorangeclerk.realforeclose.com',
    ('orange', 'TD'): 'orange.realtaxdeed.com',
    ('seminole', 'FC'): 'seminole.realforeclose.com',
    ('seminole', 'TD'): 'seminole.realtaxdeed.com',
    ('osceola', 'FC'): 'osceola.realforeclose.com',
    ('osceola', 'TD'): 'osceola.realtaxdeed.com',
    ('lake', 'FC'): 'lake.realforeclose.com',
    ('lake', 'TD'): 'lake.realtaxdeed.com',
    ('volusia', 'FC'): 'volusia.realforeclose.com',
    ('volusia', 'TD'): 'volusia.realtaxdeed.com',
    ('brevard', 'FC'): 'brevard.realforeclose.com',
    ('brevard', 'TD'): 'brevard.realtaxdeed.com',
    ('polk', 'FC'): 'polk.realforeclose.com',
    ('polk', 'TD'): 'polk.realtaxdeed.com',
}

POV_CONF_MIN = 70
POV_COUNTY_BAND = 0.35  # |POV / county - 1| <= 35%


def money(v):
    try:
        if v is None or v == '' or v == '-': return None
        if isinstance(v, str): v = v.replace('$', '').replace(',', '').strip()
        v = float(v)
        if v != v or v <= 0 or v > 1e9: return None
        return v
    except Exception:
        return None


def ncase(s):
    s = (s or '').upper().strip()
    s = re.sub(r'\s*\([^)]*\)\s*$', '', s)
    s = re.sub(r'[.\s-]*MLTI\d*$', '', s, flags=re.I)
    s = re.sub(r'[^A-Z0-9]', '', s)
    s = re.sub(r'MLTI\d*$', '', s)
    return s


def digits(s):
    return re.sub(r'[^0-9]', '', s or '')


def nstreet(s):
    s = (s or '').upper()
    s = re.sub(r'[^A-Z0-9 ]', ' ', s)
    s = re.sub(r'\b(UNIT|APT|SUITE|STE|#)\s*[A-Z0-9-]+\b', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    s = re.sub(r'\b(ORLANDO|WINTER GARDEN|WINDERMERE|APOPKA|OCOEE|MAITLAND|WINTER PARK|'
               r'SANFORD|KISSIMMEE|CLERMONT|DAYTONA|MELBOURNE|LAKELAND|FL|FLORIDA)\b.*$', '', s).strip()
    return s


def nzip(s):
    m = re.search(r'\b(3\d{4})\b', s or '')
    return m.group(1) if m else ''


def county_slug(name):
    s = re.sub(r'[^a-z]', '', (name or '').lower().replace('county', ''))
    return {'myorangeclerk': 'orange', 'stlucie': 'stlucie', 'stjohns': 'stjohns',
            'miamidade': 'miamidade', 'palmbeach': 'palmbeach'}.get(s, s)


def parse_date(d):
    d = (d or '').strip()
    if re.match(r'\d{4}-\d{2}-\d{2}$', d):
        y, m, dd = d.split('-'); return f'{y}-{m}-{dd}', f'{m}/{dd}/{y}'
    if re.match(r'\d{1,2}/\d{1,2}/\d{4}$', d):
        m, dd, y = d.split('/'); return f'{y}-{int(m):02d}-{int(dd):02d}', f'{int(m):02d}/{int(dd):02d}/{y}'
    return None, None


def ocpa_parcel(row):
    """Normalize parcel to OCPA-style digit id when possible."""
    link = (row.get('Appraiser Link') or row.get('appraiser') or '').replace('%20', ' ')
    m = re.search(r'/([0-9]{10,})\s*$', link.rstrip('/'), re.I)
    if m: return m.group(1).zfill(15)
    p = row.get('Parcel Number') or row.get('parcel') or ''
    parts = re.findall(r'\d+', p)
    if len(parts) >= 6:
        sec, twp, rng, sub, blk, lot = (parts[0].zfill(2), parts[1].zfill(2), parts[2].zfill(2),
                                        parts[3].zfill(4), parts[4].zfill(2), parts[5].zfill(3))
        # Orange (and many FL) appraiser links use Range-Township-Section-…
        return f'{rng}{twp}{sec}{sub}{blk}{lot}'
    d = digits(p)
    return d.zfill(15) if d else ''


def _file_county_date(path):
    base = os.path.basename(path)
    m = re.match(r'po_([a-z0-9]+)_(\d{4}-\d{2}-\d{2})\.csv$', base, re.I)
    if m: return county_slug(m.group(1)), m.group(2)
    return None, None


def list_export_files(directory=None):
    """Newest file per county (by date in filename, then mtime)."""
    directory = directory or EXPORT_DIR
    if not os.path.isdir(directory): return []
    by = {}
    for path in sorted(glob.glob(os.path.join(directory, 'po_*.csv'))):
        co, date = _file_county_date(path)
        if not co or not date: continue
        prev = by.get(co)
        if not prev or date > prev[0] or (date == prev[0] and os.path.getmtime(path) >= os.path.getmtime(prev[1])):
            by[co] = (date, path)
    return [(co, d, p) for co, (d, p) in sorted(by.items())]


def _truthy_yes(v):
    return str(v or '').strip().lower() in ('yes', 'y', 'true', 'owner occupied', '1')


def _truthy_vacant(v):
    return str(v or '').strip().upper() in ('Y', 'YES', 'VACANT', 'TRUE', '1')


def normalize_row(row, file_county=None):
    lt = (row.get('Listing Type') or '').strip()
    kind = 'FC' if 'Foreclos' in lt else 'TD' if 'Tax' in lt else None
    if not kind: return None
    status = (row.get('Auction Status') or '').strip().lower()
    if status and status not in ('upcoming', 'scheduled', 'active', ''):
        return None
    iso, mdY = parse_date(row.get('Auction Date'))
    if not iso: return None
    street = (row.get('Street Address') or '').strip()
    city = (row.get('City') or '').strip()
    zip5 = (row.get('Zip') or '').strip()[:5]
    co = county_slug(row.get('County') or file_county or '')
    if not co: return None
    case = (row.get('Case Number') or '').strip()
    parcel = ocpa_parcel(row)
    parcel_raw = (row.get('Parcel Number') or '').strip()
    addr = f'{street} {city}, FL {zip5}'.strip() if street else (city + f', FL {zip5}').strip()
    rent = money(row.get('POV Rent') or row.get('Estimated Rent') or row.get('Estimated Rental Value')
                 or row.get('Rent') or row.get('POV rent'))
    return dict(
        kind=kind, county=co, case=case, case_n=ncase(case),
        parcel=parcel, parcel_raw=parcel_raw,
        street=street, city=city, zip=zip5, addr=addr,
        street_n=nstreet(street),
        date_iso=iso, date_mdY=mdY.replace('-', '/') if mdY and '-' in mdY else (mdY or ''),
        # date_mdY for RealAuction URLs: MM/DD/YYYY
        date_ra=f"{iso[5:7]}/{iso[8:10]}/{iso[:4]}",
        pov=money(row.get('POV')),
        pov_conf=money(row.get('Confidence Rating')),
        equity=money(row.get('Auction Equity')),   # 16/11: POV − equity = julgamento implícito do PO (só para piorar a avaliação)
        pov_rent=rent,
        cmv=money(row.get('County Market Value')),
        clv=money(row.get('County Land Value')),
        last_sale=money(row.get('Last Sale')),
        last_sale_date=(row.get('Last Sale Date') or '').strip(),
        prev_sale_type=(row.get('Previous Sale Type') or '').strip() or None,
        vacant=_truthy_vacant(row.get('Vacant Flag')),
        owner_occ=_truthy_yes(row.get('Owner Occupied')),
        liens_n=money(row.get('Total Liens')),
        liens_amt=money(row.get('Total Lien Amount')),
        owner=(row.get('Owner 1 Name') or '').strip() or None,
        prop_type=(row.get('Property Type') or '').strip() or None,
        beds=money(row.get('Bedrooms')), baths=money(row.get('Total Baths')),
        sqft=money(row.get('Area SQFT')), lot=money(row.get('Lot Size')),
        po_url=(row.get('Property Details Link') or '').strip() or None,
        appraiser=(row.get('Appraiser Link') or '').strip() or None,
        listing_type=lt,
    )


def list_all_export_files(directory=None):
    """Every export file, oldest → newest (by date in filename, then mtime)."""
    directory = directory or EXPORT_DIR
    if not os.path.isdir(directory): return []
    out = []
    for path in glob.glob(os.path.join(directory, 'po_*.csv')):
        co, date = _file_county_date(path)
        if co and date: out.append((date, os.path.getmtime(path), co, path))
    return [(co, d, p) for d, _, co, p in sorted(out)]


def row_key(n):
    """Merge key across export files: case (+parcel for MLTI) → parcel → street+zip."""
    if n['case_n']: return (n['county'], n['kind'], 'c', n['case_n'], n['parcel'] or '')
    if n['parcel']: return (n['county'], n['kind'], 'p', n['parcel'])
    return (n['county'], n['kind'], 'a', n['street_n'], n['zip'])


def load_exports(directory=None):
    """Merge ALL exports per county → list of normalized rows (Upcoming only).

    Files are read oldest → newest; a row in a newer file replaces the older row with the same key,
    rows only in older files are kept (a 21-day export must not wipe later auctions from a full export).
    Past-dated rows are dropped later by enrich()/build."""
    merged = {}
    for co, date, path in list_all_export_files(directory):
        with open(path, newline='', encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                n = normalize_row(row, file_county=co)
                if n:
                    k = row_key(n)
                    merged.pop(k, None)          # newer wins (re-insert keeps newest order)
                    merged[k] = n
    return list(merged.values())


def _index_items(items):
    by_case, by_parcel, by_addr = {}, {}, {}
    for it in items:
        x = it['raw']
        c = ncase(x.get('case'))
        if c: by_case.setdefault(c, []).append(it)
        p = digits(x.get('parcel') or '')
        if p:
            by_parcel.setdefault(p.zfill(15), []).append(it)
            by_parcel.setdefault(p.lstrip('0') or '0', []).append(it)
        st = nstreet(x.get('street') or x.get('addr') or '')
        z = nzip(x.get('addr') or '') or ''
        if st: by_addr.setdefault((st, z), []).append(it)
    return by_case, by_parcel, by_addr


def match_export_to_item(row, by_case, by_parcel, by_addr, used):
    """Primary case → parcel → address. Returns (item, how) or (None, None)."""
    def take(cands, how):
        for it in cands:
            if id(it) in used: continue
            return it, how
        return None, None

    if row['case_n'] and row['case_n'] in by_case:
        cands = by_case[row['case_n']]
        # prefer same parcel / street among case matches (MLTI)
        if row['parcel']:
            for it in cands:
                if id(it) in used: continue
                p = digits(it['raw'].get('parcel') or '')
                if p and (p.zfill(15) == row['parcel'] or p.lstrip('0') == row['parcel'].lstrip('0')):
                    return it, 'case+parcel'
        if row['street_n']:
            for it in cands:
                if id(it) in used: continue
                st = nstreet(it['raw'].get('street') or it['raw'].get('addr') or '')
                if st and st == row['street_n']:
                    return it, 'case+address'
        hit, how = take(cands, 'case')
        if hit: return hit, how
    if row['parcel']:
        for key in (row['parcel'], row['parcel'].lstrip('0') or '0'):
            if key in by_parcel:
                hit, how = take(by_parcel[key], 'parcel')
                if hit: return hit, how
    if row['street_n']:
        for z in (row['zip'], ''):
            hit, how = take(by_addr.get((row['street_n'], z), []), 'address')
            if hit: return hit, how
    return None, None


def pov_ok_for_arv(pov, conf, county_val):
    """True when POV may replace ARV: conf >= 70 and within 35% of county value."""
    if not pov or conf is None or conf < POV_CONF_MIN: return False
    if not county_val or county_val <= 0: return False
    return abs(pov / county_val - 1) <= POV_COUNTY_BAND


def apply_fields(it, row, how):
    """Attach export fields onto collected item (does not set ARV — build.py decides)."""
    it['poe'] = dict(
        how=how,
        pov=row['pov'], pov_conf=row['pov_conf'], pov_rent=row['pov_rent'],
        equity=row.get('equity'),
        cmv=row['cmv'], clv=row['clv'],
        liens_n=row['liens_n'], liens_amt=row['liens_amt'],
        owner_occ=row['owner_occ'], vacant=row['vacant'],
        prev_sale_type=row['prev_sale_type'],
        po_url=row['po_url'], appraiser=row['appraiser'],
        beds=row['beds'], baths=row['baths'], sqft=row['sqft'], lot=row['lot'],
        owner=row['owner'], prop_type=row['prop_type'],
        case=row['case'], parcel_raw=row['parcel_raw'], parcel=row.get('parcel'),
        addr=row.get('addr'), street=row.get('street'), zip=row.get('zip'), city=row.get('city'),
    )


def _po_aid(row):
    raw = '|'.join([row['county'], row['kind'], row['case_n'] or '', row['parcel'] or '', row['date_iso'], row['street_n'] or ''])
    return 'pox' + hashlib.sha1(raw.encode()).hexdigest()[:12]


def po_only_item(row):
    """Build a collect_items()-shaped dict for an unmatched upcoming PO listing (no RealAuction AID)."""
    aid = _po_aid(row)
    host = HOST.get((row['county'], row['kind']))
    date = row['date_ra']
    detail = list_url = None
    if host and date:
        list_url = f'https://{host}/index.cfm?zaction=AUCTION&Zmethod=PREVIEW&AUCTIONDATE={date}'
        detail = list_url  # no AID — clerk calendar for the day
    x = dict(
        county=row['county'], host=host, date=date, aid=aid,
        case=row['case'], parcel=row['parcel'] or row['parcel_raw'] or None,
        plink=row['appraiser'], street=row['street'],
        addr=row['addr'], av=row['cmv'],
        url=list_url, detail=detail,
        owner=row['owner'],
    )
    if row['kind'] == 'TD':
        x['ob'] = None
    else:
        x['fj'] = None; x['pmax'] = None
    it = dict(src=row['kind'], raw=x, known=None, avoid=None, po_only=True)
    apply_fields(it, row, 'po_only')
    return it


def enrich(items, directory=None, today=None, closed=None):
    """Left-join newest PO exports onto items; append unmatched upcoming as po_only items.

    Returns (items, stats) where stats = {files, rows, matched, added, by_how}.
    Mutates `items` in place (adds it['poe']) and extends with PO-only entries.
    """
    today = today or dt.date.today().isoformat()
    files = list_export_files(directory)
    rows = load_exports(directory)
    by_case, by_parcel, by_addr = _index_items(items)
    used, how_c = set(), {}
    matched = 0
    unmatched = []
    for row in rows:
        if row['date_iso'] < today: continue
        hit, how = match_export_to_item(row, by_case, by_parcel, by_addr, used)
        if hit:
            used.add(id(hit))
            apply_fields(hit, row, how)
            how_c[how] = how_c.get(how, 0) + 1
            matched += 1
        else:
            unmatched.append(row)
    added = 0
    # multi-parcel cases (PO 'case.mlti1', '.mlti2' …): one judgment covers ALL lots — never split or pair it to one lot
    groups = {}
    for row in rows:
        if row['date_iso'] < today or not row['case_n']: continue
        g = groups.setdefault((row['county'], row['kind'], row['case_n'], row['date_iso']), {})
        g[row['parcel'] or row['street_n'] or row['addr']] = row
    multi = {k: g for k, g in groups.items() if len(g) > 1}
    closed_n = {(ncase(c), d) for c, d in (closed or ()) if not str(c).startswith(('AID:', 'ADDR:', 'PARCEL:'))}
    closed_aid = {(str(c)[4:], d) for c, d in (closed or ()) if str(c).startswith('AID:')}
    closed_addr = {(nstreet(str(c)[5:]), d) for c, d in (closed or ()) if str(c).startswith('ADDR:')}
    closed_parcel = {(str(c)[7:], d) for c, d in (closed or ()) if str(c).startswith('PARCEL:')}
    for row in unmatched:
        row_aid = None
        m_aid = re.search(r'[?&]AID=(\d+)', str(row.get('url') or row.get('detail') or ''), re.I)
        if m_aid: row_aid = m_aid.group(1)
        row_pd = digits(row.get('parcel') or row.get('parcel_raw') or '').lstrip('0')
        if ((row['case_n'] and (row['case_n'], row['date_iso']) in closed_n)
                or (row_aid and (row_aid, row['date_iso']) in closed_aid)
                or (row.get('street_n') and (row['street_n'], row['date_iso']) in closed_addr)
                or (len(row_pd) >= 6 and (row_pd, row['date_iso']) in closed_parcel)):   # P44+P54: canceled/redeemed on clerk site (case, AID, addr ou parcel)
            how_c['closed_skip'] = how_c.get('closed_skip', 0) + 1
            continue
        items.append(po_only_item(row))
        added += 1
        how_c['po_only'] = how_c.get('po_only', 0) + 1
    mstat = mark_multi_lots(items, multi)
    how_c.update(mstat)
    stats = dict(files=[{'county': c, 'date': d, 'path': p} for c, d, p in files],
                 rows=len(rows), matched=matched, added=added, by_how=how_c)
    return items, stats


def mark_multi_lots(items, multi):
    """Tag every item of a multi-parcel case with it['mlot'] and give PO-only lots the case judgment.

    The RealAuction item carries the judgment of the WHOLE case; PO lists one row per lot. Without this, the
    judgment sat on whichever lot was paired first and the other lot looked like a cheap FLIP."""
    if not multi: return {}
    by_key = {}
    for it in items:
        x = it['raw']
        k = (it['src'], ncase(x.get('case')), parse_date(x.get('date'))[0])
        by_key.setdefault(k, []).append(it)
    n_items = 0
    for k, g in multi.items():
        lots = sorted({(r['addr'] or r['parcel_raw'] or '').strip() for r in g.values()})
        its = by_key.get(k[1:], []) if k[2] else []
        fj = max([v for v in (it['raw'].get('fj') for it in its if not it.get('po_only')) if isinstance(v, (int, float)) and v == v and v > 0] or [0]) or None
        for it in its:
            it['mlot'] = dict(case=k[2], n=max(len(g), len(its)), lots=lots, fj=fj)
            if fj and it['src'] == 'FC' and not it['raw'].get('fj'):
                it['raw']['fj'] = fj; it['raw']['fj_case'] = True
            n_items += 1
    return dict(multi_cases=len(multi), multi_items=n_items)


def type_from_prop(prop_type, sqft, lot):
    if not prop_type: return None
    l = prop_type.lower()
    if 'single' in l or l == 'sfr': return 'Casa'
    if 'town' in l: return 'Townhouse'
    if 'condo' in l: return 'Condo'
    if 'mobile' in l or 'manufactured' in l: return 'Mobile'
    if 'multi' in l or 'duplex' in l or 'apartment' in l: return 'Multifamily'
    if 'vacant' in l or l == 'land' or 'lot' in l:
        acres = (lot / 43560) if lot else None
        return 'Lote' if acres is None or acres < 1 else 'Terreno'
    if any(k in l for k in ('commercial', 'retail', 'office', 'industrial')): return 'Comercial'
    return 'Outro' if sqft else None


if __name__ == '__main__':
    import collections, sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import rawdata
    items = [dict(src=k, raw=x, known=None) for k, x in rawdata.collect()]
    items, st = enrich(items)
    print(st)
    print('poe on items', sum(1 for it in items if it.get('poe')), 'po_only', sum(1 for it in items if it.get('po_only')))
    print(collections.Counter(it['src'] for it in items if it.get('po_only')))
