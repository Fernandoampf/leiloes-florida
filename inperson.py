#!/usr/bin/env python3
"""Official IN-PERSON foreclosure sale lists (Lake, Osceola: sales at the courthouse, not on RealAuction).

Lake:    https://foreclosurecalendar.lakecountyclerkfl.gov/default.aspx  (HTML calendar: case, parties, time, Canceled)
Osceola: https://courts.osceolaclerk.com/reports/CivilMortgageForeclosuresWeb.pdf (PDF, weekdays before 8 AM)

fetch once a day (polite, single request per county) into AUC/statewide/inperson/<county>_<YYYY-MM-DD>.<ext>;
offline / network error -> newest cached copy.  merge() matches to items by case number, updates dates, drops
canceled sales, adds the cases we do not have, and tags every Lake/Osceola foreclosure with the in-person sale info.
"""
import json, time, datetime as dt, glob, html, os, re, subprocess, urllib.request, urllib.parse, urllib.error

DIR = os.path.join(os.environ.get('AUC', '/workspace/auc'), 'statewide', 'inperson')
UA = 'Mozilla/5.0 (ChallengeCapital daily refresh; 1 request/day)'
SRC = {
    'wakulla_td': ('https://wakullaclerk.org/official_records/tax_deed_sales.php', 'html'),
    'gulf_td': ('https://www.gulfclerk.com/courts/tax-deeds/', 'html'),
    'sumter_td': ('https://www.sumterclerk.com/public-records/tax-deeds/tax-deed-sales/', 'html'),
    'sumter_fc': ('https://www.sumterclerk.com/courts/foreclosures/foreclosure-sales/', 'html'),   # 22/12: pedido de dados do Claude 21/12 (aprovado) — FC presenciais de Sumter
    'lake': ('https://foreclosurecalendar.lakecountyclerkfl.gov/default.aspx', 'html'),
    'osceola': ('https://courts.osceolaclerk.com/reports/CivilMortgageForeclosuresWeb.pdf', 'pdf'),
    'hernando': ('https://hernandoclerk.com/court-services/foreclosure-information/foreclosure-sale-lists/', 'html'),   # page with the links to the scanned PDF lists
}
# clerks on the TaxSmart(Web) product (sale-date search + jqGrid JSON): county -> base URL
TAXSMART = {'levy': 'https://online.levyclerk.com/TaxSmartWeb/'}
# counties read from newspaper legal notices (floridapublicnotices.com) — the clerk has no online list
NOTICE_CO = ['hardee', 'desoto', 'bradford', 'glades', 'union', 'taylor', 'madison', 'dixie']
_NP = 'Lista montada pelos EDITAIS de jornal (floridapublicnotices.com) — o clerk não publica lista online. Resgates só aparecem como edital que parou de sair: CONFIRMAR com o clerk antes de ir.'
INFO = {
    'hardee': dict(where='Wauchula — Fórum de Hardee, 2º andar, 417 W. Main St.', time='11:00', city='Wauchula', pay='Tax deed PRESENCIAL (quartas, 11h). ' + _NP + ' Clerk: (863) 773-4174.',
                   docket='https://www.hardeeclerk.com/departments/tax-deeds/tax-deed-sales/', dname='Hardee Clerk — Tax Deed Sales', list='https://floridapublicnotices.com/'),
    'desoto': dict(where='Arcadia — Fórum de DeSoto, 1º andar, 115 E. Oak St. (entrar pelo lado leste)', time='11:00', city='Arcadia', pay='Tax deed PRESENCIAL, 11h (chegar 10h30 p/ inscrição levando 5% do lance máximo pretendido; preencher Bidder Information Sheet). ' + _NP + ' Clerk: (863) 993-4876.',
                   docket='https://www.desotoclerk.com/clerk-services/tax-deeds/', dname='DeSoto Clerk — Tax Deeds', list='https://floridapublicnotices.com/'),
    'bradford': dict(where='Starke — Fórum de Bradford, 945 N. Temple Ave.', time='11:00', city='Starke', pay='Tax deed PRESENCIAL, 11h. ' + _NP + ' Tax Deed Office: (904) 966-6280.',
                   docket='https://bradfordclerk.com/tax-deeds/', dname='Bradford Clerk — Tax Deeds', list='https://floridapublicnotices.com/'),
    'glades': dict(where='Moore Haven — Fórum de Glades, 500 Avenue J', time='11:00', city='Moore Haven', pay='Tax deed PRESENCIAL. ' + _NP + ' Clerk: (863) 946-6010.',
                   docket='https://gladesclerk.com/clerk-services/tax-deeds/', dname='Glades Clerk — Tax Deeds', list='https://floridapublicnotices.com/'),
    'taylor': dict(where='Perry — Fórum de Taylor, 108 N. Jefferson St.', time='11:00', city='Perry', pay='Tax deed PRESENCIAL. Depósito NÃO reembolsável de US$ 200 em DINHEIRO por imóvel arrematado; saldo até 11h do dia seguinte (dinheiro, cheque administrativo ou money order; sem cheque pessoal); lances de US$ 50+. ' + _NP,
                   docket='https://taylorclerk.com/tax-deeds/', dname='Taylor Clerk — Tax Deeds', list='https://floridapublicnotices.com/'),
    'madison': dict(where='Madison — escadaria oeste do Fórum, 125 SW Range Ave.', time='11:00', city='Madison', pay='Tax deed PRESENCIAL (escadaria do fórum). Depósito não reembolsável de 5% ou US$ 200 (o maior) se não pagar na hora; saldo em 24 horas. ' + _NP + ' Clerk: (850) 973-1500.',
                   docket='https://www.madisonclerk.com/departments-services/property-sales/tax-deed-sales/', dname='Madison Clerk — Tax Deed Sales', list='https://floridapublicnotices.com/'),
    'union': dict(where='Lake Butler — saguão do Fórum de Union, 55 W. Main St.', time='11:00', city='Lake Butler', pay='Tax deed PRESENCIAL, 11h. ' + _NP,
                   docket='https://unionclerk.com/tax-deed-sales/', dname='Union Clerk — Tax Deed Sales', list='https://floridapublicnotices.com/'),
    'dixie': dict(where='Cross City — sala do Board no Fórum de Dixie, 214 NE Hwy 351', time='11:00', city='Cross City', pay='Tax deed PRESENCIAL (terças, 11h). Inscrição 30 min antes com depósito de US$ 200; saldo em 24 horas só com cheque administrativo/certificado. ' + _NP,
                   docket='https://dixieclerk.com/departments-services/court-services/tax-deed-sales/', dname='Dixie Clerk — Tax Deed Sales', list='https://floridapublicnotices.com/'),
    'wakulla': dict(where='Crawfordville — saguão do Fórum de Wakulla, 3056 Crawfordville Hwy', time='10:00', city='Crawfordville',
                 pay='Tax deed PRESENCIAL (quartas, 10h). Inscrição no setor de Official Records até 9h45 (recebe paleta). Pagamento conforme regras do clerk (consultar a página). A lista do clerk mostra resgates — conferir no dia.',
                 docket='https://wakullaclerk.org/official_records/tax_deed_sales.php', dname='Wakulla Clerk — Tax Deed Sales (avisos em PDF)',
                 list='https://wakullaclerk.org/official_records/tax_deed_sales.php'),
    'levy': dict(where='Bronson — Levy County Government Center, sala do BoCC, 310 School St., Bronson', time='10:00', city='Bronson',
                 pay='Tax deed PRESENCIAL (segundas, 10h). Depósito não reembolsável de 5% do lance (mín. US$ 200) na hora, em dinheiro/cheque administrativo; saldo + doc stamps e registro em 24 horas. A lista do clerk é atualizada com resgates — conferir no dia.',
                 docket='https://online.levyclerk.com/TaxSmartWeb/', dname='Levy Clerk — TaxSmart (processos de tax deed)',
                 list='https://levyclerk.com/departments-services/administration/tax-deed-sales/'),
    'gulf': dict(where='Fórum de Port St. Joe — lobby do Gulf County Courthouse, 1000 Cecil G. Costin Sr. Blvd., Port St. Joe', time='11:00', city='Port St. Joe',
                 pay='Tax deed PRESENCIAL, 11h (inscrição na hora, 15 min antes; sem lance por internet/correio). Depósito não reembolsável de 5% do lance (mín. US$ 200) na hora, só dinheiro ou cheque administrativo/certified funds (sem cheque comum ou cartão; não pode sair para buscar). Saldo + doc stamps e registro em 24 horas.',
                 docket='https://www.gulfclerk.com/courts/tax-deeds/', dname='Gulf Clerk — Tax Deed Sales (lista e PDF do processo)',
                 list='https://www.gulfclerk.com/courts/tax-deeds/'),
    'sumter': dict(where='Fórum de Bushnell — 316 E. Anderson Ave., Bushnell (Sumter)', time='11:00', city='Bushnell',
                   pay='Tax deed PRESENCIAL (não é RealAuction). Depósito de 5% do lance (mín. US$ 200) na hora, em dinheiro/cheque administrativo; saldo conforme o clerk (em geral até o dia útil seguinte).',
                   docket='https://www.sumterclerk.com/public-records/tax-deeds/tax-deed-sales/', dname='Sumter Clerk — Tax Deed Sales',
                   list='https://www.sumterclerk.com/public-records/tax-deeds/tax-deed-sales/'),
    'collier': dict(where='Fórum de Naples — Collier County Courthouse, 1º andar, Multi-Purpose Room, 3315 Tamiami Trail E., Naples', time='13:00', city='Naples',
                    pay='Tax deed PRESENCIAL às segundas, 13h (chegar 15 min antes; sem lance por internet). Depósito de 5% do lance (mín. US$ 200) na hora, só dinheiro ou cheque administrativo; saldo + doc stamps e registro em 24 horas. O edital não mostra o opening bid nem resgates: conferir com o clerk (Tax Deeds, 239-252-2646) antes do leilão.',
                    docket='https://www.collierclerk.com/tax-deed-sales/', dname='Collier Clerk — Tax Deed Sales (lista e edital)',
                    list='https://notices.collierclerk.com/genre/tax-deeds/'),
    'lake': dict(city='Tavares', where='Fórum de Tavares — Lake County Courthouse (lobby), 550 W. Main St., Tavares', time='11:00',
                 pay='Leilão presencial seg–sex 11h. Depósito de 5% na hora do lance; saldo até 16h do mesmo dia.',
                 docket='https://courtrecords.lakecountyclerk.org/showcaseweb/', dname='Lake ShowCase',
                 list='https://foreclosurecalendar.lakecountyclerkfl.gov/default.aspx'),
    'osceola': dict(city='Kissimmee', where='Fórum de Kissimmee — 3 Courthouse Square, sala 204 (2º andar), Kissimmee', time='11:00',
                    pay='Leilão presencial 11h. Taxa do clerk US$ 70, depósito de 5% na hora; saldo até 16h. Cancelamentos até 10h30 do dia.',
                    docket='https://courts.osceolaclerk.com/BenchmarkWeb/Home.aspx/Search', dname='Osceola Benchmark',
                    list='https://courts.osceolaclerk.com/reports/CivilMortgageForeclosuresWeb.pdf'),
}
INFO['hernando'] = dict(city='Brooksville', where='Fórum de Hernando — Hernando County Courthouse, em frente à sala 245, 20 N. Main St., Brooksville', time='11:00 AM',
                        pay='Leilão presencial às terças e quintas, 11h (exceto feriados legais; cadastro até 10h30). Depósito de 5% na hora, em dinheiro ou cheque administrativo (certified funds); saldo até o fim do próximo dia útil. A lista do clerk pode mudar: os leilões não seguem a ordem da lista (ouvir o número do processo).',
                        docket='https://hernandoclerk.com/court-services/foreclosure-information/foreclosure-sale-lists/', dname='Hernando Clerk — Foreclosure Sale Lists (PDF)',
                        list='https://hernandoclerk.com/court-services/foreclosure-information/foreclosure-sale-lists/')
INFO['sumter_fc'] = dict(city='Bushnell', where='Fórum de Sumter — Sumter County Courthouse, Historic Wing, 3º andar, Courtroom F, Bushnell', time='10:00 AM',
                        pay='Leilão de foreclosure PRESENCIAL às 10h no fórum de Sumter (Courtroom F). Depósito e forma de pagamento: conferir com o clerk de Sumter antes do leilão.',
                        docket='https://www.sumterclerk.com/courts/foreclosures/foreclosure-sales/', dname='Sumter Clerk — Foreclosure Sales',
                        list='https://www.sumterclerk.com/courts/foreclosures/foreclosure-sales/')
HERNANDO_HORIZON = '2026-12-31'        # same HORIZON as the RealAuction lists (daily_refresh.py): Hernando items up to 31/12/2026 only
OCR_PY = '/workspace/ocr-venv/bin/python'   # venv with rapidocr-onnxruntime (the clerk PDFs are scans)
HOA_RE = re.compile(r'\b(H\.?O\.?A|HOMEOWNER\S*|HOMOWNERS?|ASSOCIAT\w*|OWNERS|CONDOMINIUM|CONDO|ASSOCIATION|ASSN|ASSOC|COMMUNITY|PROPERTY OWNERS|MASTER|CLUB|VILLAS?|ESTATES|TOWNHOMES)\b')
BANK_RE = re.compile(r'\b(BANK|MORTGAGE|LOANS?|LOANDEPOT\S*|ANNUITY|FINANCE OF AMERICA|LENDING|FUNDING|FINANCIAL|TRUST(EE)?|SERVICING|CREDIT UNION|FEDERAL|FANNIE|FREDDIE|HUD|SECRETARY|NATIONAL ASSOCIATION|N\.A\.|CAPITAL|SAVINGS|INVESTMENT|ACQUISITION|REVERSE|NEWREZ|LAKEVIEW|ROCKET|NATIONSTAR|FREEDOM|PENNYMAC|CARRINGTON|SPECIALIZED|SELENE|SHELLPOINT|MIDFIRST|WELLS FARGO|CITIMORTGAGE|U\.?S\.? BANK|DEUTSCHE|JPMORGAN|CHASE)\b')


def ptype(plaintiff):
    """'hoa' (association/condo: first mortgage SURVIVES), 'banco' (lender), or 'outro' (private/individual)."""
    p = (plaintiff or '').upper()
    if re.search(r'\bASSOCIATION\b', p) and re.search(r'\bNATIONAL ASSOCIATION\b|\bBANK\b|TRUST', p): return 'banco'
    if HOA_RE.search(p) and not BANK_RE.search(p): return 'hoa'
    if BANK_RE.search(p): return 'banco'
    return 'outro'


def ckey(s):
    """year + court type + sequence (no zeros/suffix): '2025 CA 002176 MF' / '2025CA002176' / '2025-CA-2176' -> '2025CA2176'."""
    s = re.sub(r'[^A-Z0-9]', '', (s or '').upper())
    m = re.match(r'^(?:\d{2})?(\d{2}|\d{4})?(CA|CC|DR|CP)0*(\d+)', s) or re.match(r'^(\d{4})(CA|CC)0*(\d+)', s)
    if m:
        y = m.group(1) or ''
        if len(y) == 2: y = '20' + y
        return f'{y}{m.group(2)}{int(m.group(3))}'
    m = re.match(r'^0*(\d+)(\d{4})$', s)       # PropertyOnion Lake style '00979-2024' -> seq + year
    if m: return f'{m.group(2)}?{int(m.group(1))}'
    return s


def fetch(county, offline=False, today=None):
    today = today or dt.date.today().isoformat()
    url, ext = SRC[county]
    os.makedirs(DIR, exist_ok=True)
    path = os.path.join(DIR, f'{county}_{today}.{ext}')
    if not offline and not os.path.exists(path):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            data = urllib.request.urlopen(req, timeout=40).read()
            if len(data) > 5000:
                open(path, 'wb').write(data)
        except Exception as e:
            print(f'inperson: {county} fetch failed ({type(e).__name__}); using cache')
    files = sorted(glob.glob(os.path.join(DIR, f'{county}_*.{ext}')))
    return files[-1] if files else None


def _year_for(mm, dd, ref):
    y = ref.year
    d = dt.date(y, mm, dd)
    if (ref - d).days > 120: d = dt.date(y + 1, mm, dd)
    return d


def parse_lake(path, ref):
    s = open(path, encoding='utf-8', errors='ignore').read()
    out = []
    for blk in re.split(r'<div class="event_item">', s)[1:]:
        if 'Foreclosure' not in blk: continue
        c = re.search(r"sale_details\.aspx\?id=(\d+)\">\s*<span class='pscalendar-(\w+)'>\s*([^:<]+):\s*(.*?)</span>", blk, re.S)
        if not c: continue
        # dated: Tue, 12/1<br>11:00 AM; on the sale day the clerk prints Today<br>11:00 AM (no weekday/MM-DD)
        m = re.search(r'event_time[^>]*>\s*\w+,\s*(\d{1,2})/(\d{1,2})<br\s*/?>\s*([\d:]+\s*[AP]M)', blk)
        if m:
            d = _year_for(int(m.group(1)), int(m.group(2)), ref)
            tm = m.group(3).strip()
        else:
            m2 = re.search(r'event_time[^>]*>\s*(Today|Tomorrow)<br\s*/?>\s*([\d:]+\s*[AP]M)', blk, re.I)
            if not m2: continue
            d = ref if m2.group(1).lower() == 'today' else (ref + dt.timedelta(days=1))
            tm = m2.group(2).strip()
        txt = html.unescape(re.sub(r'\s+', ' ', c.group(4))).strip()
        pl, _, df = txt.partition(' vs ')
        cx = re.search(r"pscalendar-red'>\s*([^<]+)<", blk)
        loc = re.search(r'<br\s*/?>\s*([^<]+?)\s*</div>', blk[c.end():])
        out.append(dict(county='lake', case=c.group(3).strip(), date=d.isoformat(), time=tm,
                        plaintiff=pl.strip(), defendant=df.strip(), canceled=bool(cx) or c.group(2) == 'cancelled',
                        cxwhy=html.unescape(cx.group(1)).strip() if cx else None,
                        room=(loc.group(1).strip() if loc else None),
                        detail=f'https://foreclosurecalendar.lakecountyclerkfl.gov/sale_details.aspx?id={c.group(1)}'))
    return out


def parse_osceola(path, ref):
    txt = subprocess.run(['pdftotext', '-layout', path, '-'], capture_output=True, text=True).stdout
    lines = [l.rstrip() for l in txt.split('\n')]
    upd = re.search(r'Last Updated:\s*\w+,\s*(\w+ \d+, \d{4})', txt)
    out, buf = [], []
    i = 0
    while i < len(lines):
        l = lines[i]
        m = re.match(r'^\s*(\d{2})/(\d{2})/(\d{4})\s+(\d{4}\s+[A-Z]{2}\s+\d+(?:\s+[A-Z]{1,3})?)\s*(.*)$', l)
        if m:
            pl = ' '.join(x.strip() for x in buf if x.strip())
            rest = [m.group(5)]
            j = i + 1
            while j < len(lines) and lines[j].strip() and not re.match(r'^\s*\d{2}/\d{2}/\d{4}', lines[j]) and 'Page ' not in lines[j]:
                rest.append(lines[j].strip()); j += 1
            df = re.sub(r'^\s*vs\.?\s*', '', ' '.join(x for x in rest if x).strip())
            out.append(dict(county='osceola', case=re.sub(r'\s+', ' ', m.group(4)).strip(),
                            date=f'{m.group(3)}-{m.group(1)}-{m.group(2)}', time='11:00 AM',
                            plaintiff=pl, defendant=df, canceled=False, cxwhy=None, room='Room 204', detail=None))
            buf = []; i = j; continue
        if not l.strip() or 'Page ' in l or 'Last Updated' in l or re.search(r'Sale Date\s+Case Number', l) or l.strip() == 'vs.':
            if not l.strip() or 'Page ' in l: buf = [] if 'Page ' in l else buf
            i += 1; continue
        buf.append(l.strip()); buf = buf[-3:]
        i += 1
    return out, (upd.group(1) if upd else None)


def parse_sumter_td(path):
    """Sumter clerk page embeds the sale list as JSON in <tax-deed-sales :taxdeeds="[...]">."""
    import json
    s = open(path, encoding='utf-8', errors='ignore').read()
    m = re.search(r':taxdeeds="(\[.*?\])"', s, re.S)
    if not m: return []
    rows = json.loads(html.unescape(m.group(1)))
    out = []
    for r in rows:
        try: d = dt.datetime.strptime(r.get('sale_date') or '', '%b %d, %Y').date()
        except Exception: continue
        ob = None
        try: ob = float(str(r.get('opening_bid') or '').replace(',', '').replace('$', ''))
        except Exception: pass
        out.append(dict(file=str(r.get('file') or ''), cert=str(r.get('cert') or ''), parcel=(r.get('parcel') or '').strip(), date=d.isoformat(),
                        ob=ob, holder=r.get('cert_holder'), owner=r.get('owner'), status=(r.get('status') or '').lower(),
                        notes=re.sub(r'\s+', ' ', r.get('notes') or '').strip(), link=r.get('link')))
    return out


def parse_gulf_td(path):
    """gulfclerk.com tax-deed page: one '<div class="shadow mb-2">' card per sale."""
    s = open(path, encoding='utf-8', errors='ignore').read(); out = []
    txt = lambda h: re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', h))).strip()
    for blk in s.split('<div class="shadow mb-2">')[1:]:
        t = txt(blk)
        d = re.search(r'Sale Date (\d\d)/(\d\d)/(\d\d)', t)
        if not d: continue
        g = lambda rx: (re.search(rx, t) or [None, None])[1]
        pdf = re.search(r'href="([^"]+\.pdf)"', blk)
        loc = re.search(r'<strong>Location</strong></p>(.*?)</div>', blk, re.S)
        lines = [txt(x) for x in re.findall(r'<p>(.*?)</p>', loc.group(1), re.S)] if loc else []
        street = re.sub(r'^VACANT,?\s*', '', lines[0]) if lines else ''
        out.append(dict(date=f'20{d.group(3)}-{d.group(1)}-{d.group(2)}', cert=g(r'Certificate No\. (\S+)'), case=g(r'Case No\. (\S+)'),
                        parcel=g(r'Parcel ID (\S+)'), status=(g(r'Parcel ID \S+ (\w+)') or '').lower(),
                        holder=g(r'Applicant (.+?) Owner'), owner=g(r'Owner (.+?) Location'), vacant=bool(lines and lines[0].upper().startswith('VACANT')),
                        street=street, city=(lines[1].title() if len(lines) > 1 else ''), ob=_m(g(r'\$([\d,]+\.\d\d)')), link=pdf.group(1) if pdf else None))
    return out


def _m(v):
    try: return float(v.replace(',', '')) if v else None
    except Exception: return None


def fetch_taxsmart(co, offline=False, today=None):
    """TaxSmartWeb: read the sale-date list, search today..last future sale, pull the grid JSON. Cached per day."""
    today = today or dt.date.today().isoformat()
    path = os.path.join(DIR, f'{co}_tsw_{today}.json')
    if os.path.exists(path) or offline:
        olds = sorted(f for f in os.listdir(DIR) if f.startswith(f'{co}_tsw_')) if os.path.isdir(DIR) else []
        return os.path.join(DIR, olds[-1]) if olds else None
    import requests
    base = TAXSMART[co]
    try:
        s = requests.Session(); s.headers['User-Agent'] = UA
        r0 = s.get(base, timeout=40); r0.raise_for_status(); h = r0.text   # 403/5xx = falha (usa cache), não 'sem datas'
        opts = re.findall(r"<OPTION value='([^']+)'", h[h.find('SearchSaleDateTo'):h.find('buttonSubmitSaleDate')])
        fut = []
        for o in opts:
            try: d = dt.datetime.strptime(re.sub(r'\s+\d+:\d+ [AP]M$', '', o), '%A, %B %d, %Y').date()
            except ValueError: continue
            if d.isoformat() >= today: fut.append((d, o))
        if not fut: json.dump(dict(rows=[]), open(path, 'w')); return path
        fut.sort(); time.sleep(1)
        s.post(base, data={'SearchSaleDateFrom': fut[0][1], 'SearchSaleDateTo': fut[-1][1], 'buttonSubmitSaleDate': ''}, timeout=40); time.sleep(1)
        g = s.get(base.rstrip('/') + '/Home/GridSearchData', params={'SearchType': 'Sale Date', '_search': 'false', 'rows': 1000, 'page': 1, 'sidx': '', 'sord': 'asc'},
                  headers={'X-Requested-With': 'XMLHttpRequest'}, timeout=60).json()
        g['base'] = base; json.dump(g, open(path, 'w')); return path
    except Exception as e:
        print('taxsmart', co, 'falhou:', type(e).__name__, flush=True)
        olds = sorted(f for f in os.listdir(DIR) if f.startswith(f'{co}_tsw_'))
        return os.path.join(DIR, olds[-1]) if olds else None


def wakulla_rows(offline=False, today=None):
    """Wakulla clerk table (deed #, status, PDF). Page cached daily; each notice PDF fetched once (immutable)."""
    base = 'https://wakullaclerk.org/official_records/'
    p = fetch('wakulla_td', offline, today)
    if not p: return None, []
    h = open(p, encoding='utf-8', errors='replace').read(); out = []; cur = None
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', h, re.S | re.I):
        cells = [html.unescape(re.sub(r'<[^>]+>', '', c)).strip() for c in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S | re.I)]
        if cells and re.match(r'[A-Z][a-z]+ \d{1,2}, \d{4}$', cells[0]): cur = dt.datetime.strptime(cells[0], '%B %d, %Y').date().isoformat()
        m = re.search(r'(\d{4}-TXD-\d+)', ' '.join(cells))
        a = re.search(r'href=\s*"([^"]+\.pdf[^"]*)"', tr)
        if m and cur:
            r = dict(case=m.group(1), status=(cells[2] if len(cells) > 2 else ''), date=cur, pdf=('https://www.wakullaclerk.org/' + a.group(1).lstrip('/').replace(' ', '%20')) if a else None, other=cells[4] if len(cells) > 4 else '')
            if r['pdf'] and r['status'].lower().startswith('for sale'):
                fp = os.path.join(DIR, 'wakulla_pdf', re.sub(r'\W+', '_', r['case']) + '.txt')
                if not os.path.exists(fp) and not offline:
                    try:
                        os.makedirs(os.path.dirname(fp), exist_ok=True); time.sleep(2)
                        req = urllib.request.Request(r['pdf'], headers={'User-Agent': UA}); b = urllib.request.urlopen(req, timeout=40).read()
                        tmp = fp + '.pdf'; open(tmp, 'wb').write(b)
                        t = subprocess.run(['pdftotext', '-layout', tmp, '-'], capture_output=True, text=True).stdout; os.remove(tmp)
                        if 'OPENING BID' in t.upper(): open(fp, 'w').write(t)
                    except Exception as e: print('wakulla pdf', r['case'], type(e).__name__, flush=True)
                if os.path.exists(fp):
                    t = open(fp).read()
                    g = lambda rx: (re.search(rx, t, re.I | re.S).group(1).strip() if re.search(rx, t, re.I | re.S) else None)
                    r.update(parcel=(g(r'Parcel #:\s*(\S+)') or '').replace('-', '').upper(), ob=_m((g(r'OPENING BID AMOUNT:\s*\$\s*([\d,\.]+)') or '').replace(',', '')),
                             holder=g(r'that\s+(.+?)\s*\n\s*the holder'), cert=g(r'Certificate #\s*(\S+)'), owner=g(r'Name in which assessed\s*(.+?)\n'),
                             legal=re.sub(r'\s+', ' ', g(r'Description of Property:\s*(.+?)Name in which') or '')[:200])
            out.append(r)
    return p, out


_ADDR_IDX = {}
def parcel_by_addr(county, street):
    """Unique DOR-roll parcel for a street address in the county (notices without parcel id). None if 0 or >1 hits."""
    import nal, zipfile, csv, io
    if county not in _ADDR_IDX:
        idx = {}; zp = nal.zips().get(county)
        if zp:
            z = zipfile.ZipFile(zp); n = [x for x in z.namelist() if x.lower().endswith('.csv')][0]
            for row in csv.DictReader(io.TextIOWrapper(z.open(n), encoding='latin-1', newline='')):
                a = nal.nstreet(row.get('PHY_ADDR1'))
                if a: idx.setdefault(a, []).append(row.get('PARCEL_ID'))
        _ADDR_IDX[county] = idx
    hits = _ADDR_IDX[county].get(nal.nstreet(street)) or []
    return hits[0] if len(hits) == 1 else None


def fetch_collier(offline=False, today=None, max_pages=12):
    """Collier legal notices RSS (genre tax-deeds), paged; 1 request/second, cached once a day as one JSON file."""
    import json, time
    today = today or dt.date.today().isoformat()
    os.makedirs(DIR, exist_ok=True)
    path = os.path.join(DIR, f'collier_td_{today}.json')
    if not offline and not os.path.exists(path):
        pages = []
        try:
            for pg in range(1, max_pages + 1):
                url = 'https://notices.collierclerk.com/genre/tax-deeds/feed/' + (f'?paged={pg}' if pg > 1 else '')
                req = urllib.request.Request(url, headers={'User-Agent': UA})
                try: data = urllib.request.urlopen(req, timeout=40).read().decode('utf-8', 'ignore')
                except Exception: break
                if '<item>' not in data: break
                pages.append(data)
                # stop once a whole page was published > 120 days ago (sales happen ~4-8 weeks after publication)
                dts = re.findall(r'<pubDate>[A-Za-z]{3}, (\d{1,2} [A-Za-z]{3} \d{4})', data)
                if dts and all((dt.date.fromisoformat(today) - dt.datetime.strptime(d, '%d %b %Y').date()).days > 120 for d in dts): break
                time.sleep(1)
            if pages: json.dump(pages, open(path, 'w'))
        except Exception as e:
            print(f'inperson: collier fetch failed ({type(e).__name__}); using cache')
    files = sorted(glob.glob(os.path.join(DIR, 'collier_td_*.json')))
    return files[-1] if files else None


def parse_collier(path):
    import json
    out, seen = [], set()
    for page in json.load(open(path)):
        for it in re.findall(r'<item>(.*?)</item>', page, re.S):
            t = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', html.unescape(it))))
            if 'APPLICATION FOR TAX DEED' not in t.upper(): continue
            app = re.search(r'Tax Deed Application #\s*(\d+)', t); pid = re.search(r'Parcel ID#?\s*([0-9A-Z-]+)', t)
            sd = re.search(r'on (?:Monday|Tuesday|Wednesday|Thursday|Friday),\s*([A-Za-z]+ \d{1,2}, \d{4})', t)
            if not (app and sd): continue
            if app.group(1) in seen: continue
            seen.add(app.group(1))
            try: d = dt.datetime.strptime(sd.group(1), '%B %d, %Y').date()
            except Exception: continue
            ad = re.search(r'Property Address:\s*(.*?)\s*Name in Which Assessed', t)
            cert = re.search(r'Certificate Number:\s*([0-9/]+)', t); desc = re.search(r'Description of Property:\s*(.*?)\s*Parcel ID', t)
            holder = re.search(r'given that:\s*(.*?)\s*the holder of', t); own = re.search(r'Name in Which Assessed:\s*(.*?)\s*(?:Name on Last|All of said)', t)
            link = re.search(r'(https://notices\.collierclerk\.com/notice/[^ ]+/)', t)
            a = (ad.group(1).strip() if ad else '')
            if a.upper() in ('N/A', 'NONE', 'UNASSIGNED', 'NO SITUS', ''): a = ''
            out.append(dict(app=app.group(1), cert=cert.group(1) if cert else None, parcel=pid.group(1) if pid else None, addr=a,
                            desc=(desc.group(1).strip() if desc else None), date=d.isoformat(), holder=holder.group(1).strip() if holder else None,
                            owner=own.group(1).strip() if own else None, link=link.group(1) if link else None))
    return out


def td_items(offline=False, today=None):
    """Clerk-run (in-person) TAX DEED sales -> list of ('TD', raw item) in the RealAuction item shape, plus stats."""
    today = today or dt.date.today().isoformat()
    items, st = [], {}
    p = fetch('sumter_td', offline, today)
    if p:
        rows = parse_sumter_td(p); i = INFO['sumter']; kept = 0
        for r in rows:
            if r['date'] < today or r['status'] not in ('scheduled', 'rescheduled', ''): continue
            ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
            x = dict(county='sumter', host=None, date=ds, aid='sumtd' + r['file'], case='TD ' + r['file'], parcel=r['parcel'] or None,
                     plink=None, street='', addr='', multi=None, av=None, url=i['list'], detail=r.get('link') or i['list'],
                     ob=r['ob'], cert=r['cert'], owner=r.get('owner'), time='11:00 AM')
            x['inperson'] = dict(co='sumter', city=i['city'], where=i['where'], time='11:00 AM', pay=i['pay'], docket=i['docket'], dname=i['dname'],
                                 list=i['list'], detail=x['detail'], plaintiff=r.get('holder'), defendant=r.get('owner'), ptype=None,
                                 room=None, case=x['case'], kind='TD')
            x['plaintiff'] = r.get('holder')
            items.append(('TD', x)); kept += 1
        st['sumter'] = dict(file=os.path.basename(p), listed=len(rows), upcoming=kept,
                            status={k: sum(1 for r in rows if r['status'] == k) for k in {r['status'] for r in rows}},
                            dates=sorted({r['date'] for r in rows if r['date'] >= today}))
    for co in TAXSMART:
        p = fetch_taxsmart(co, offline, today)
        if not p: continue
        g = json.load(open(p)); i = INFO[co]; kept = 0; stc = {}
        for row in g.get('rows', []):
            c = row['cell']; holder, case, cert, parcel, d, status, ob = c[:7]; owner = (c[9] if len(c) > 9 else '').strip()
            stc[status] = stc.get(status, 0) + 1
            m = re.match(r'(\d+)/(\d+)/(\d{4})', d or '')
            if not m: continue
            iso = f'{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}'
            if iso < today or status.upper() != 'SALE': continue
            ds = f'{iso[5:7]}/{iso[8:]}/{iso[:4]}'
            det = g.get('base', TAXSMART[co]).rstrip('/') + f"/Home/Details?id={row['id']}"
            x = dict(county=co, host=None, date=ds, aid=f'{co[:3]}tsw{row["id"]}', case=case, parcel=parcel, plink=None, street='',
                     addr=f'Processo {case} — endereço pela parcela {parcel}', multi=None, av=None, url=i['list'], detail=det,
                     ob=_m(re.sub(r'[$\s]', '', ob or '')), cert=cert, owner=owner, time=i['time'], clink=det)
            x['inperson'] = dict(co=co, city=i['city'], where=i['where'], time=i['time'], pay=i['pay'], docket=i['docket'], dname=i['dname'],
                                 list=i['list'], detail=det, plaintiff=holder, defendant=owner, ptype=None, room=None, case=case, kind='TD')
            x['plaintiff'] = holder
            items.append(('TD', x)); kept += 1
        st[co] = dict(file=os.path.basename(p), listed=len(g.get('rows', [])), upcoming=kept, status=stc)
    p, rows = wakulla_rows(offline, today)
    if p:
        i = INFO['wakulla']; kept = 0; stc = {}
        for r in rows:
            stc[r['status']] = stc.get(r['status'], 0) + 1
            if r['date'] < today or not r['status'].lower().startswith('for sale') or not r.get('parcel'): continue
            ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
            x = dict(county='wakulla', host=None, date=ds, aid='wak' + re.sub(r'\W', '', r['case']), case=r['case'], parcel=r['parcel'], plink=None, street='',
                     addr=f"Processo {r['case']} — endereço pela parcela {r['parcel']}", multi=None, av=None, url=i['list'], detail=r['pdf'],
                     ob=r.get('ob'), cert=r.get('cert'), owner=r.get('owner'), legal=r.get('legal'), time=i['time'], clink=r['pdf'])
            x['inperson'] = dict(co='wakulla', city=i['city'], where=i['where'], time=i['time'], pay=i['pay'] + ((' Obs. do clerk: ' + r['other']) if r.get('other') else ''),
                                 docket=i['docket'], dname=i['dname'], list=i['list'], detail=r['pdf'], plaintiff=r.get('holder'), defendant=r.get('owner'), ptype=None, room=None, case=r['case'], kind='TD')
            x['plaintiff'] = r.get('holder'); items.append(('TD', x)); kept += 1
        st['wakulla'] = dict(file=os.path.basename(p), listed=len(rows), upcoming=kept, status=stc)
    try:
        import notices
        nz, nst = notices.collect(NOTICE_CO, offline=offline, today=today)
    except Exception as e:
        nz, nst = {}, {'erro': type(e).__name__}
    for co, L in nz.items():
        i = INFO[co]
        for r in L:
            ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
            case = r.get('file') or (f"cert. {r['cert']}" if r.get('cert') else f"edital {r['nid']}")
            if not r.get('parcel') and r.get('paddr'):
                pp = parcel_by_addr(co, r['paddr'])
                if pp: r['parcel'] = re.sub(r'[^0-9A-Z]', '', pp.upper())
            if r.get('parcel'): addr = f"Processo {case} — endereço pela parcela {r['parcel']}"
            elif r.get('paddr'): addr = f"{r['paddr'].title()}, {co.title()} County, FL"
            else: addr = f"Processo {case} — sem parcela no edital: {(r.get('legal') or '')[:80]}"
            x = dict(county=co, host=None, date=ds, aid=f"{co[:3]}np{r['nid']}", case=case, parcel=r.get('parcel'), plink=None, street='',
                     addr=addr, multi=None, av=None, url=r['url'], detail=r['url'], ob=r.get('ob'), cert=r.get('cert'), owner=r.get('owner'),
                     legal=r.get('legal'), time=r.get('time') or i['time'], clink=r['url'])
            x['inperson'] = dict(co=co, city=i['city'], where=i['where'], time=r.get('time') or i['time'], pay=i['pay'] + f" Edital: {r.get('paper')} ({r.get('pub')}).",
                                 docket=i['docket'], dname=i['dname'], list=r['url'], detail=r['url'], plaintiff=r.get('holder'), defendant=r.get('owner'), ptype=None, room=None, case=case, kind='TD')
            x['plaintiff'] = r.get('holder'); items.append(('TD', x))
    for co, v in nst.items():
        if isinstance(v, dict): st[co] = dict(fonte='editais', **{k: v.get(k) for k in ('notices', 'td', 'upcoming', 'nopar', 'err')})
    p = fetch('gulf_td', offline, today)
    if p:
        rows = parse_gulf_td(p); i = INFO['gulf']; kept = 0
        for r in rows:
            if r['date'] < today or r['status'] not in ('active', 'scheduled', ''): continue
            ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
            addr = (f"{r['street']}, {r['city']}, FL" if r['street'] else '')
            x = dict(county='gulf', host=None, date=ds, aid='gultd' + re.sub(r'\W', '', r['case'] or r['cert'] or ''), case=r['case'], parcel=r['parcel'],
                     plink=None, street=r['street'], addr=addr, multi=None, av=None, url=i['list'], detail=r.get('link') or i['list'],
                     ob=r['ob'], cert=r['cert'], owner=r.get('owner'), time='11:00 AM')
            if not addr: x['addr'] = f"Processo {r['case']} — endereço pela parcela {r['parcel']}"
            x['inperson'] = dict(co='gulf', city=i['city'], where=i['where'], time='11:00 AM', pay=i['pay'], docket=i['docket'], dname=i['dname'],
                                 list=i['list'], detail=x['detail'], plaintiff=r.get('holder'), defendant=r.get('owner'), ptype=None,
                                 room=None, case=x['case'], kind='TD')
            x['plaintiff'] = r.get('holder')
            items.append(('TD', x)); kept += 1
        st['gulf'] = dict(file=os.path.basename(p), listed=len(rows), upcoming=kept,
                          status={k: sum(1 for r in rows if r['status'] == k) for k in {r['status'] for r in rows}},
                          dates=sorted({r['date'] for r in rows if r['date'] >= today}))
    p = fetch_collier(offline, today)
    if p:
        rows = parse_collier(p); i = INFO['collier']; kept = 0
        for r in rows:
            if r['date'] < today: continue
            ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
            a = r['addr']; street = re.sub(r',.*$', '', a) if a else ''
            x = dict(county='collier', host=None, date=ds, aid='coltd' + r['app'], case='TD ' + r['app'], parcel=r['parcel'],
                     plink=None, street=street, addr=(a.replace(', FL ', ', FL- ') if a else ''), multi=None, av=None, url=i['list'],
                     detail=r.get('link') or i['list'], ob=None, cert=r['cert'], owner=r.get('owner'), time='1:00 PM', desc=r.get('desc'))
            x['inperson'] = dict(co='collier', city=i['city'], where=i['where'], time='1:00 PM', pay=i['pay'], docket=i['docket'], dname=i['dname'],
                                 list=i['list'], detail=x['detail'], plaintiff=r.get('holder'), defendant=r.get('owner'), ptype=None, room=None,
                                 case=x['case'], kind='TD')
            x['plaintiff'] = r.get('holder')
            items.append(('TD', x)); kept += 1
        st['collier'] = dict(file=os.path.basename(p), notices=len(rows), upcoming=kept, dates=sorted({r['date'] for r in rows if r['date'] >= today}))
    return items, st


LIST_DATE = {}


# ---------------------------------------------------------------------------------------------------------------
# Hernando: foreclosure sales are IN PERSON (Brooksville). The clerk publishes one SCANNED PDF per sale day (no text layer):
# page https://hernandoclerk.com/court-services/foreclosure-information/foreclosure-sale-lists/ -> .../2026/12-December/December 15 2026 Sales List.pdf
# robots.txt asks for a 10 s crawl delay: 1 page + 1 PDF per upcoming sale day, once a day, 10 s apart; a 403/429/503 stops everything (cache).
# PDFs are OCR'd locally (ocr_boxes.py in the rapidocr venv); boxes are cached in inperson/hernando_<sale>_<fetch>.ocr.json.
HERNANDO_CITIES = ['HERNANDO BEACH', 'WEEKI WACHEE', 'SPRING HILL', 'BROOKSVILLE', 'RIDGE MANOR', 'NOBLETON', 'ISTACHATTA', 'MASARYKTOWN', 'ANDERSON', 'CENTRAL']
HERNANDO_CRAWL = 10
_HERN_VALID = {}      # sale date -> True when OCR rows == "Total Cases: N" printed on the list


def _hern_links(page_html):
    out = {}
    for m in re.finditer(r'href=["\']([^"\']+/Foreclosure(?:%20| )Sale(?:%20| )Lists/(20\d\d)/[^"\']+\.pdf)["\']', page_html, re.I):
        url, yr = html.unescape(m.group(1)), m.group(2)
        name = urllib.parse.unquote(url.rsplit('/', 1)[1])
        mm = re.match(r'([A-Za-z]+)\s+(\d{1,2})\s+(20\d\d)\s+Sales List', name)
        if not mm: continue
        try: d = dt.datetime.strptime(f'{mm.group(1)} {int(mm.group(2))} {mm.group(3)}', '%B %d %Y').date()
        except ValueError: continue
        out[d.isoformat()] = url
    return out


def _hern_ocr(pdf, tmp):
    """-> {'w': page width px, 'pages': [[ [x, y, w, h, text], ... ], ...]} or None when OCR is not available."""
    here = os.path.dirname(os.path.abspath(__file__))
    if not os.path.exists(OCR_PY): print('inperson: hernando OCR venv missing (' + OCR_PY + ')'); return None
    pref = os.path.join(tmp, 'pg')
    subprocess.run(['pdftoppm', '-r', '200', '-png', pdf, pref], check=True)
    pages = []
    for f in sorted(glob.glob(pref + '-*.png')):
        r = subprocess.run([OCR_PY, os.path.join(here, 'ocr_boxes.py'), f], capture_output=True, text=True, timeout=300)
        if r.returncode: print('inperson: hernando OCR failed:', r.stderr[-200:]); return None
        pages.append(json.loads(r.stdout.strip().splitlines()[-1]))
        os.remove(f)
    return dict(w=1700, pages=pages)


def fetch_hernando(offline=False, today=None):
    """Returns [(sale_iso, ocr_json_path, pdf_url)] for the lists of today..HERNANDO_HORIZON (newest cached copy per sale day)."""
    import tempfile
    today = today or dt.date.today().isoformat()
    os.makedirs(DIR, exist_ok=True)
    pagef = os.path.join(DIR, f'hernando_page_{today}.html')
    live = None
    def get(url):
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        return urllib.request.urlopen(req, timeout=60).read()
    try:
        if not offline:
            if not os.path.exists(pagef):
                b = get(SRC['hernando'][0])
                if len(b) > 5000: open(pagef, 'wb').write(b)
            if os.path.exists(pagef):
                links = _hern_links(open(pagef, encoding='utf-8', errors='ignore').read())
                live = {d: u for d, u in links.items() if today <= d <= HERNANDO_HORIZON}
                for d, u in sorted(live.items()):
                    base = os.path.join(DIR, f'hernando_{d}_{today}')
                    if os.path.exists(base + '.ocr.json'): continue
                    time.sleep(HERNANDO_CRAWL)
                    b = get(u)
                    if len(b) < 2000 or not b.startswith(b'%PDF'): continue
                    open(base + '.pdf', 'wb').write(b)
                    with tempfile.TemporaryDirectory() as tmp:
                        o = _hern_ocr(base + '.pdf', tmp)
                    if o: o['url'] = u; json.dump(o, open(base + '.ocr.json', 'w'))
    except urllib.error.HTTPError as e:
        print(f'inperson: hernando HTTP {e.code} — parando (sem tentar de novo, sem contornar); usando cache')
    except Exception as e:
        print(f'inperson: hernando fetch failed ({type(e).__name__}); using cache')
    best = {}
    for f in sorted(glob.glob(os.path.join(DIR, 'hernando_*_*.ocr.json'))):
        m = re.search(r'hernando_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.ocr\.json$', f)
        if not m or not (today <= m.group(1) <= HERNANDO_HORIZON): continue
        if live is not None and m.group(1) not in live: continue      # list removed from the clerk's page: sale no longer listed
        best[m.group(1)] = (f, m.group(2))
    return [(d, f, fd) for d, (f, fd) in sorted(best.items())]


def parse_hernando(o, sale):
    """OCR boxes of one list -> (rows, meta). Layout: case | amt of final judgment | legal + street address, then 'PLAINTIFF -vs- DEFENDANT'."""
    W = float(o.get('w') or 1700); rows = []; total = None; printed = None; status = None
    for pg in o['pages']:
        B = sorted(pg, key=lambda b: (b[1], b[0]))
        for b in B:
            t = b[4]
            m = re.search(r'Total\s*Cases:?\s*([\dOo]+)', t, re.I)
            if m: total = (total or 0) + int(m.group(1).upper().replace('O', '0'))      # OCR reads a zero as the letter O
            m = re.search(r'(\d{1,2}/\d{1,2}/20\d\d)\s*\d{1,2}:\d\d:\d\d', t)
            if m and (printed is None or dt.datetime.strptime(m.group(1), '%m/%d/%Y') < dt.datetime.strptime(printed, '%m/%d/%Y')): printed = m.group(1)
            if status is None and re.fullmatch(r'(Pending|Canceled|Cancelled|Completed|Postponed)', t.strip(), re.I): status = t.strip()
        cases = [b for b in B if b[0] < 0.14 * W and re.fullmatch(r'\d{2}\s?\d{6}\s?(CA|CC|DR|CP)', b[4].strip().upper())]
        endy = min([b[1] for b in B if re.search(r'Total\s*Cases', b[4], re.I)] or [10 ** 9])
        for i, cb in enumerate(cases):
            y0 = cb[1] - 25; y1 = (cases[i + 1][1] - 25) if i + 1 < len(cases) else endy
            blk = [b for b in B if y0 <= b[1] < y1]
            c = re.sub(r'\s', '', cb[4]).upper(); yy, seq, typ = c[:2], c[2:8], c[8:]
            jt = [b for b in blk if 0.14 * W <= b[0] < 0.5 * W and re.search(r'\$', b[4])]
            fj = None
            if jt:
                mm = re.search(r'\$\s*([\d,]+\.\d\d)', jt[0][4].replace(' ', ''))
                if mm: fj = float(mm.group(1).replace(',', ''))
            vs = [b for b in blk if b[0] < 0.5 * W and b[1] > cb[1] + 30 and re.search(r'\bvs\b', b[4], re.I)]
            pl = df = ''
            if vs:
                parts = re.split(r'\s*-?\s*\bvs\.?\s*-?\s*', vs[0][4], maxsplit=1, flags=re.I)
                pl = parts[0].strip(' -'); df = parts[1].strip(' -') if len(parts) > 1 else ''
            alines = [b[4].strip() for b in sorted([b for b in blk if b[0] >= 0.45 * W], key=lambda b: (b[1], b[0]))]
            addr = legal = ''
            for k in range(len(alines) - 1, -1, -1):
                if re.match(r'\d{1,6}\s*[A-Za-z]', alines[k]) and re.search(r'\b(FL|FLORIDA)\b\.?,?\s*\d{5}', ' '.join(alines[k:]).upper()):
                    legal = ' '.join(alines[:k]); addr = ' '.join(alines[k:]); break
            street = city = zipc = ''
            if addr:
                a = re.sub(r'^(\d+)([A-Z])', r'\1 \2', re.sub(r'\s+', ' ', addr.upper().replace('.,', ',')).strip())   # OCR glues '1215VENTIA'
                mz = re.search(r'^(.*?)[ ,]+(?:FL|FLORIDA)\.?,?\s*(\d{5})\b', a)
                if mz:
                    pre, zipc = mz.group(1).strip(' ,'), mz.group(2)
                    for cn in HERNANDO_CITIES:
                        if re.search(r'[ ,]' + cn + r'$', pre): city = cn; pre = pre[:-len(cn)].strip(' ,'); break
                    else:
                        if ',' in pre: pre, _, city = pre.rpartition(','); pre = pre.strip(); city = city.strip()
                    street = pre.rstrip('.,')
            txt = ' '.join(b[4] for b in blk)
            cx = re.search(r'CANCEL\w*|POSTPON\w*|RESCHEDUL\w*|\bRESET\b|BANKRUPT\w*', txt, re.I)
            rows.append(dict(county='hernando', case=f'20{yy} {typ} {seq}', date=sale, time='11:00 AM', plaintiff=pl, defendant=df,
                             canceled=bool(cx) or bool(status and re.match(r'cancel|postpon', status, re.I)), cxwhy=cx.group(0) if cx else (status if status and not re.match(r'pending', status, re.I) else None),
                             room='em frente à sala 245', fj=fj, street=street, city=city, zip=zipc, legal=legal, detail=o.get('url'), addr_raw=addr))
    meta = dict(total=total, parsed=len(rows), ok=(total == len(rows)), printed=printed, status=status)
    return rows, meta


_SUF = {'DRIVE': 'DR', 'AVENUE': 'AVE', 'PLACE': 'PL', 'CIRCLE': 'CIR', 'STREET': 'ST', 'ROAD': 'RD', 'LANE': 'LN', 'COURT': 'CT', 'BOULEVARD': 'BLVD',
        'TERRACE': 'TER', 'TRAIL': 'TRL', 'PARKWAY': 'PKWY', 'HIGHWAY': 'HWY', 'LOOP': 'LOOP', 'WAY': 'WAY', 'PATH': 'PATH', 'COVE': 'CV', 'CIRCUIT': 'CIR'}


def hernando_parcel(street):
    """DOR-roll parcel for a Hernando street address; the roll prints DR/AVE/PL while the clerk list prints DRIVE/AVENUE/PLACE."""
    st = re.sub(r'\s+', ' ', street.upper()).strip()
    cands = [st]
    w = st.split(' ')
    if len(w) > 2 and w[-1] in _SUF: cands.append(' '.join(w[:-1] + [_SUF[w[-1]]]))
    for c in cands:
        p = parcel_by_addr('hernando', c)
        if p: return p
    return None


def hernando_parcel_fuzzy(street, zipc, legal):
    """Fallback for a misspelt street on the clerk list (e.g. 'VENTIA' for 'VENETIA'): same house number + ZIP, street name >= 85% similar
    AND the subdivision of the list's legal description is inside the roll's legal text; accepted only when exactly one parcel passes."""
    import nal, zipfile, csv, io, difflib
    m = re.match(r'(\d+)\s+(.*)$', street.upper().strip())
    sub = re.sub(r'\b(LOT|BLOCK|BLK)\s*\d+[A-Z]?[,.]?', ' ', (legal or '').upper())
    sub = re.sub(r'\s+', ' ', sub).strip(' ,.')
    zp = nal.zips().get('hernando')
    if not (m and zp and zipc and len(sub) >= 8): return None, None
    hits = []
    z = zipfile.ZipFile(zp); n = [x for x in z.namelist() if x.lower().endswith('.csv')][0]
    nm = lambda t: re.sub(r'\s+(DR|AVE|PL|CIR|ST|RD|LN|CT|BLVD|TER|TRL|PKWY|HWY|CV|DRIVE|AVENUE|PLACE|CIRCLE|STREET|ROAD|LANE|COURT)$', '', t)
    for row in csv.DictReader(io.TextIOWrapper(z.open(n), encoding='latin-1', newline='')):
        a = (row.get('PHY_ADDR1') or '').upper().strip()
        if not a.startswith(m.group(1) + ' ') or (row.get('PHY_ZIPCD') or '')[:5] != zipc: continue
        if difflib.SequenceMatcher(None, nm(a[len(m.group(1)) + 1:]), nm(m.group(2))).ratio() >= 0.85 and sub in re.sub(r'\s+', ' ', (row.get('S_LEGAL') or '').upper()):
            hits.append((row.get('PARCEL_ID'), a))
    return hits[0] if len(hits) == 1 else (None, None)


def load_hernando(offline=False, today=None):
    today = today or dt.date.today().isoformat()
    rows, metas, fds = [], {}, []
    for sale, f, fd in fetch_hernando(offline, today):
        r, m = parse_hernando(json.load(open(f)), sale)
        # a row without a case / judgment / address means a bad OCR read: keep it only if the count still matches the list total
        rows += r; metas[sale] = m; fds.append(fd); _HERN_VALID[sale] = m['ok']
        if not m['ok']: print(f'inperson: hernando {sale}: OCR leu {m["parsed"]} processos, a lista diz {m["total"]} — NAO removo imoveis dessa data')
    printed = min((m['printed'] for m in metas.values() if m['printed']), key=lambda s: dt.datetime.strptime(s, '%m/%d/%Y'), default=None)
    LIST_DATE['hernando'] = dict(file=max(fds) if fds else None, upd=printed)
    return rows, metas


# Sumter: foreclosure sales are IN PERSON (Bushnell, 10:00 AM). The clerk publishes one HTML list with status, sale date,
# case, judgment, parties and address: https://www.sumterclerk.com/courts/foreclosures/foreclosure-sales/
SUMTER_FC_URL = 'https://www.sumterclerk.com/courts/foreclosures/foreclosure-sales/'
_SUMTER_DIR = {'NORTHEAST': 'NE', 'NORTHWEST': 'NW', 'SOUTHEAST': 'SE', 'SOUTHWEST': 'SW', 'NORTH': 'N', 'SOUTH': 'S', 'EAST': 'E', 'WEST': 'W', 'COUNTY ROAD': 'CR'}

def fetch_sumter_fc(offline=False, today=None):
    today = today or dt.date.today().isoformat()
    os.makedirs(DIR, exist_ok=True)
    path = os.path.join(DIR, f'sumter_fc_{today}.html')
    if not offline and not os.path.exists(path):
        try:
            req = urllib.request.Request(SUMTER_FC_URL, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36'})
            data = urllib.request.urlopen(req, timeout=40).read()
            if len(data) > 5000 and b'Case Number' in data: open(path, 'wb').write(data)
        except urllib.error.HTTPError as e:
            print(f'inperson: sumter FC HTTP {e.code} — usando cache')
        except Exception as e:
            print(f'inperson: sumter FC fetch failed ({type(e).__name__}); using cache')
    files = sorted(glob.glob(os.path.join(DIR, 'sumter_fc_*.html')))
    return files[-1] if files else None

def parse_sumter_fc(path):
    s = open(path, encoding='utf-8', errors='ignore').read()
    t = re.sub(r'<script.*?</script>|<style.*?</style>', '', s, flags=re.S)
    t = html.unescape(re.sub(r'<[^>]+>', ' | ', t)); t = re.sub(r'(\s*\|\s*)+', ' | ', t)
    rows = []
    for p in t.split('Status | ')[1:]:
        f = [x.strip() for x in p.split(' | ')]
        d = {}
        for i in range(len(f) - 1):
            if f[i] in ('Sale Date', 'Case Number', 'Judgement Amount', 'Parties', 'Address'): d.setdefault(f[i], f[i + 1])
        sd = d.get('Sale Date', ''); case = d.get('Case Number', '')
        if not re.match(r'\d{2}/\d{2}/\d{4}$', sd) or not case: continue
        status = f[0].lower()
        parties = d.get('Parties', '')
        pl, _, df = re.split(r'\s+(?:-VS-|VS\.?|V-)\s+', parties, maxsplit=1, flags=re.I)[0], None, None
        mm = re.split(r'\s+(?:-VS-|VS\.?|V-)\s+', parties, maxsplit=1, flags=re.I)
        pl = mm[0].strip(); df = mm[1].strip() if len(mm) > 1 else ''
        fj = None
        try: fj = float(re.sub(r'[^0-9.]', '', d.get('Judgement Amount', '')))
        except ValueError: pass
        addr = re.sub(r'\s+', ' ', d.get('Address') or '').strip()
        street = city = zipc = None
        if addr:
            mz = re.search(r'\b(\d{5})(?:-\d{4})?\s*$', addr)
            zipc = mz.group(1) if mz else None
            body = addr[:mz.start()] if mz else addr
            body = re.sub(r',?\s*FL\s*$', '', body.strip().rstrip(',')).strip()
            if ',' in body:
                street, _, city = body.rpartition(','); street = street.strip().rstrip('.,'); city = city.strip()
            else:
                street = body
                mu = re.match(r'^(.*\S)\s+(WILDWOOD|BUSHNELL|THE VILLAGES|LADY LAKE|WEBSTER|LAKE PANASOFFKEE|OXFORD|CENTER HILL|SUMTERVILLE|COLEMAN)$', body.upper())
                if mu: street = body[:mu.end(1)].rstrip('.,'); city = mu.group(2)
        rows.append(dict(county='sumter', case=case, date=f'{sd[6:]}-{sd[:2]}-{sd[3:5]}', time='10:00 AM', plaintiff=pl, defendant=df,
                         canceled=bool(re.match(r'cancel', status)), cxwhy=status if status != 'scheduled' else None,
                         fj=fj, street=street, city=city, zip=zipc, addr_raw=addr or None, status=status))
    return rows

def sumter_parcel(street):
    """Unique DOR-roll parcel for a Sumter street (roll prints ST/LN/TER/TRL/CR and NE/NW...). None if 0 or >1 hits."""
    if not street: return None
    st = re.sub(r'\s+', ' ', street.upper().replace('.', ' ')).strip()
    for k, v in _SUMTER_DIR.items(): st = re.sub(r'\b' + k + r'\b', v, st)
    st = re.sub(r'\bSAINT\b', 'ST', st)
    cands = [st]
    w = st.split(' ')
    for i, tok in enumerate(w):
        if tok in _SUF and _SUF[tok] != tok:
            c = list(w); c[i] = _SUF[tok]; cands.append(' '.join(c))
    for c in cands:
        p = parcel_by_addr('sumter', c)
        if p: return p
    return None

def load_sumter_fc(offline=False, today=None):
    p = fetch_sumter_fc(offline, today)
    if not p: return [], None
    rows = parse_sumter_fc(p)
    m = re.search(r'_(\d{4}-\d{2}-\d{2})\.', os.path.basename(p))
    LIST_DATE['sumter'] = dict(file=m.group(1) if m else None, upd=None)
    return rows, os.path.basename(p)

def load(offline=False, today=None):
    ref = dt.date.fromisoformat(today) if today else dt.date.today()
    res = {}
    for co in ('lake', 'osceola'):
        p = fetch(co, offline, ref.isoformat())
        if not p: res[co] = dict(rows=[], file=None); continue
        if co == 'lake': rows, upd = parse_lake(p, ref), None
        else: rows, upd = parse_osceola(p, ref)
        rows = [r for r in rows if 'TIMESHARE' not in r['plaintiff'].upper()]   # timeshares are excluded site-wide
        for r in rows: r['ptype'] = ptype(r['plaintiff'])
        res[co] = dict(rows=rows, file=os.path.basename(p), updated=upd)
        m_ = re.search(r'_(\d{4}-\d{2}-\d{2})\.', os.path.basename(p))
        LIST_DATE[co] = dict(file=m_.group(1) if m_ else None, upd=upd)   # PROPOSTA 3: idade da lista oficial (selo "lista com N dias")
    hrows, hmeta = load_hernando(offline, ref.isoformat())
    for r in hrows: r['ptype'] = ptype(r['plaintiff'])
    srows, sfile = load_sumter_fc(offline, ref.isoformat())
    srows = [r for r in srows if 'TIMESHARE' not in (r['plaintiff'] or '').upper()]
    for r in srows: r['ptype'] = ptype(r['plaintiff'])
    if srows: res['sumter'] = dict(rows=srows, file=sfile, updated=None)
    res['hernando'] = dict(rows=hrows, file=(f"{len(hmeta)} listas ({', '.join(sorted(hmeta))})" if hmeta else None), updated=LIST_DATE['hernando'].get('upd'), meta=hmeta)
    return res



_NAL_OWN_IDX = {}

def _load_nal_owner_idx(co):
    if co in _NAL_OWN_IDX:
        return _NAL_OWN_IDX[co]
    import csv, io, zipfile, glob
    zips = sorted(glob.glob('/workspace/auc/nal/*.zip'), key=lambda f: ('2026' in f, f))
    zp = None
    for f in zips:
        base = os.path.basename(f).lower()
        if base.startswith(co.lower() + '_'):
            zp = f
    by_exact, by_pair = {}, {}
    if zp:
        try:
            z = zipfile.ZipFile(zp)
            nm = [x for x in z.namelist() if x.lower().endswith('.csv')][0]
            rd = csv.DictReader(io.TextIOWrapper(z.open(nm), encoding='latin-1', newline=''))
            for row in rd:
                own = (row.get('OWN_NAME') or '').strip().upper()
                addr = (row.get('PHY_ADDR1') or '').strip()
                if not own or not addr: continue
                rec = (
                    (row.get('PARCEL_ID') or '').strip(),
                    addr,
                    (row.get('PHY_CITY') or '').strip(),
                    str(row.get('PHY_ZIPCD') or '')[:5],
                    str(row.get('DOR_UC') or '').zfill(3),
                )
                nn = re.sub(r'\s+', ' ', re.sub(r'[^A-Z0-9 ]', ' ', own)).strip()
                by_exact.setdefault(nn, []).append(rec)
                toks = [t for t in nn.split() if len(t) >= 2]
                if len(toks) >= 2:
                    by_pair.setdefault((toks[0], toks[1]), []).append(rec)
                    by_pair.setdefault((toks[1], toks[0]), []).append(rec)
        except Exception:
            pass
    _NAL_OWN_IDX[co] = (by_exact, by_pair)
    return _NAL_OWN_IDX[co]


def _resolve_inperson_nal(co, defendant):
    """P52 (17/12): resolve address & parcel for Lake/Osceola in-person cases via unique OWN_NAME match in local DOR NAL."""
    if co not in ('lake', 'osceola') or not defendant:
        return None
    by_exact, by_pair = _load_nal_owner_idx(co)
    if not by_exact:
        return None
    def norm_nm(s):
        s = re.sub(r'\b(ET\s*AL|A/K/A|AKA|F/K/A|FKA|UNKNOWN|SPOUSE|HEIRS|DECEASED|ESTATE OF|TRUSTEE|TR|TRUST|JR|SR|II|III|INC|LLC|CORP)\b.*', '', s.upper())
        s = re.sub(r'[^A-Z0-9 ]', ' ', s)
        return re.sub(r'\s+', ' ', s).strip()
    parts = re.split(r'\s*(?:;|/|\bAND\b|&)\s*', defendant, flags=re.I)
    for part in parts:
        toks = [t for t in norm_nm(part).split() if len(t) >= 2]
        if len(toks) < 2: continue
        nn = ' '.join(toks)
        cands = by_exact.get(nn)
        if not cands:
            cands = by_pair.get((toks[0], toks[1])) or by_pair.get((toks[-1], toks[0]))
        if cands:
            uniq = {c[0]: c for c in cands if c[0]}
            if len(uniq) == 1:
                return next(iter(uniq.values()))
            if len(uniq) <= 3:
                res_c = [c for c in uniq.values() if c[4] in ('001', '002', '004', '008')]
                if len(res_c) == 1:
                    return res_c[0]
    return None


def tag(x, row, co):
    i = INFO['sumter_fc'] if co == 'sumter' else INFO[co]
    x['host'] = None                          # in-person sale: never a RealAuction host
    x['url'] = i['list']; x['detail'] = row.get('detail') or i['list']
    if row.get('plaintiff') and not x.get('plaintiff'): x['plaintiff'] = row['plaintiff']
    x['inperson'] = dict(co=co, city=i.get('city'), kind='FC', where=i['where'], time=row.get('time') or i['time'], pay=i['pay'], docket=i['docket'],
                         dname=i['dname'], list=i['list'], detail=row.get('detail'), plaintiff=row.get('plaintiff'),
                         defendant=row.get('defendant'), ptype=row.get('ptype'), room=row.get('room'), case=row.get('case'),
                         listDate=(LIST_DATE.get(co) or {}).get('file'), listUpd=(LIST_DATE.get(co) or {}).get('upd'))


def merge(items, offline=False, today=None):
    """Apply official lists to Lake/Osceola foreclosure items. Returns stats per county."""
    today = today or dt.date.today().isoformat()
    data = load(offline, today)
    st = {}
    for co, d in data.items():
        rows = [r for r in d['rows'] if r['date'] >= today]
        if not d['file']: st[co] = dict(file=None); continue
        cur = [it for it in items if it['src'] == 'FC' and (it['raw'].get('county') or '').lower() == co]
        idx = {}
        for it in cur: idx.setdefault(ckey(it['raw'].get('case')), []).append(it)
        # PropertyOnion Lake-style 'seq-year' keys carry no court type: also index them loosely
        loose = {re.sub(r'(CA|CC|\?)', '?', k): v for k, v in idx.items()}
        seen, matched, added, canceled, moved, cx_ours = set(), 0, 0, 0, 0, 0
        drop = set()
        by_case = {}
        for r in rows:        # same case listed twice (reset / canceled + new date): keep the live one, latest list order
            k = ckey(r['case'])
            if k not in by_case or (by_case[k]['canceled'] and not r['canceled']): by_case[k] = r
        for k, r in by_case.items():
            hits = idx.get(k) or loose.get(re.sub(r'(CA|CC)', '?', k))
            if hits:
                matched += 1; seen.add(k)
                for it in hits:
                    if r['canceled']:
                        drop.add(id(it)); cx_ours += 1; continue
                    x = it['raw']
                    ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
                    if x.get('date') != ds: moved += 1; x['date'] = ds
                    if co == 'hernando' and not x.get('fj') and r.get('fj'): x['fj'] = r['fj']   # official judgment of the clerk list fills a missing one (never replaces)
                    tag(x, r, co)
                if r['canceled']: canceled += 1
                continue
            if r['canceled']: canceled += 1; continue
            ds = f"{r['date'][5:7]}/{r['date'][8:]}/{r['date'][:4]}"
            x = dict(county=co, host=None, date=ds, aid='ip' + co[:3] + re.sub(r'[^0-9A-Z]', '', r['case'].upper()),
                     case=r['case'], parcel=None, plink=None, street=None, addr='', av=None,
                     url=INFO[co]['list'], detail=r.get('detail') or INFO[co]['list'], owner=None, fj=None, pmax=None,
                     plaintiff=r['plaintiff'])
            if co in ('lake', 'osceola') and not x.get('addr'):
                hit_nal = _resolve_inperson_nal(co, r.get('defendant'))
                if hit_nal:
                    pid_, st_, ct_, zp_, _uc = hit_nal
                    x['parcel'] = pid_
                    x['street'] = st_
                    x['addr'] = f"{st_}, {ct_.title()}, FL {zp_}".replace(' ,', ',').strip() if ct_ else f"{st_}, FL {zp_}".strip()
                    x['addr_src'] = 'Endereço/parcela achado pelo nome do réu no roll oficial do DOR (parcela única — conferir no processo)'
            if r.get('addr_raw') or r.get('street'):      # Hernando: the clerk list prints the street address and the Final Judgment (official)
                x['fj'] = r.get('fj')
                if r.get('street') and r.get('zip'):
                    x['street'] = r['street']; x['addr'] = f"{r['street']}, {r['city']}, FL- {r['zip']}" if r.get('city') else f"{r['street']}, FL- {r['zip']}"
                    x['addr_src'] = 'Lista oficial do clerk de Hernando (PDF digitalizado, lido por OCR: conferir o endereço)'
                else: x['addr_src'] = 'Lista oficial do clerk de Hernando (OCR sem endereço legível)'
                if r.get('legal'): x['legal'] = r['legal']
                if co == 'hernando' and r.get('street'):       # parcel from the county's own DOR roll (only when the street matches ONE parcel); never an estimate
                    pp = hernando_parcel(r['street'])
                    if pp:
                        x['parcel'] = re.sub(r'[^0-9A-Z]', '', pp.upper())
                        x['addr_src'] += ' · parcela achada pelo endereço no roll do DOR (único): ' + pp
                    else:
                        pp, pa = hernando_parcel_fuzzy(r['street'], r.get('zip'), r.get('legal'))
                        if pp:
                            x['parcel'] = re.sub(r'[^0-9A-Z]', '', pp.upper())
                            x['addr_src'] += ' · a lista do clerk grafa "' + r['street'] + '", mas o roll do DOR tem "' + pa + '" (mesmo número, ZIP e subdivisão do legal; parcela única ' + pp + '): conferir'
            if co == 'sumter':      # Sumter clerk list prints the address and the judgment (official)
                x['url'] = x['detail'] = SUMTER_FC_URL
                if r.get('fj'): x['fj'] = r['fj']
                if r.get('street'):
                    x['street'] = r['street']
                    x['addr'] = ', '.join([r['street']] + ([r['city'].title()] if r.get('city') else [])) + ', FL' + (' ' + r['zip'] if r.get('zip') else '')
                    x['addr_src'] = 'Lista oficial do clerk de Sumter (Foreclosure Sales)'
                    pp = sumter_parcel(r['street'])
                    if pp:
                        x['parcel'] = re.sub(r'[^0-9A-Z]', '', pp.upper())
                        x['addr_src'] += ' · parcela achada pelo endereço no roll do DOR (único): ' + pp
                else: x['addr_src'] = 'Lista oficial do clerk de Sumter (sem endereço publicado)'
            tag(x, r, co)
            items.append(dict(src='FC', raw=x, known=None, avoid=None, po_only=True, inperson_only=True))
            added += 1; seen.add(k)
        # our items in these counties absent from the official list: not scheduled any more
        gone = 0
        for k, its in idx.items():
            if k in seen or re.sub(r'(CA|CC|\?)', '?', k) in {re.sub(r'(CA|CC)', '?', s) for s in seen}: continue
            for it in its:
                if co == 'hernando' and not _HERN_VALID.get(_iso(it['raw'].get('date') or '')): continue   # only dates whose OCR count matched the list total
                if (it['raw'].get('date') and _iso(it['raw']['date']) >= today and _iso(it['raw']['date']) <= max((r['date'] for r in rows), default=today)):
                    drop.add(id(it)); gone += 1
        items[:] = [it for it in items if id(it) not in drop]
        pt = {}
        for r in by_case.values():
            if not r['canceled']: pt[r['ptype']] = pt.get(r['ptype'], 0) + 1
        st[co] = dict(file=d['file'], updated=d.get('updated'), listed=len(by_case), ours=len(cur), matched=matched,
                      added=added, canceled=canceled, canceled_ours=cx_ours, moved=moved, not_listed_dropped=gone, ptype=pt)
    return st


def _iso(d):
    return f'{d[6:10]}-{d[0:2]}-{d[3:5]}' if re.match(r'\d{2}/\d{2}/\d{4}', d or '') else (d or '')


if __name__ == '__main__':
    import json, sys
    d = load(offline='--offline' in sys.argv)
    for co, v in d.items():
        rs = v['rows']
        print(co, v['file'], v.get('updated'), len(rs), 'canceled', sum(r['canceled'] for r in rs),
              {t: sum(1 for r in rs if r['ptype'] == t) for t in ('hoa', 'banco', 'outro')})
        for r in rs[:3]: print('  ', json.dumps(r, ensure_ascii=False)[:260])
