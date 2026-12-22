#!/usr/bin/env python3
"""
CHALLENGE CAPITAL – Leilões Flórida :: dashboard builder (v4)
==============================================================
Builds the single-file dashboard from the public auction scans in /workspace/auc/statewide plus free public data:
  - RealAuction (county clerk auction sites) previews: tax deeds (td/), foreclosures (fc/), past results (results/)
  - Tranzon / U.S. Treasury land & property auctions (extra_*.json, extra_sources.py)
  - PropertyOnion public property pages (details, AVM, rent, occupancy, mortgages, FEMA, photos)   -> po_fetch.py
  - PropertyOnion Premium CSV exports (POV, liens, occupancy) in /workspace/auc/statewide/po_exports/ -> po_export.py
  - Florida DOR tax roll (NAL 2026P): use code, values, last sales, homestead + qualified sales for comps -> nal.py
  - Florida Dept. of Health FLWMI: water (public/well) and wastewater (sewer/septic) per parcel     -> flwmi.py
  - Redfin Data Center ZIP tracker, Zillow ZHVI and ZORI by ZIP (market, days on market, rents)

Usage
  python3 build.py                     # offline rebuild from data + ./cache  -> leiloes-florida.html
  python3 build.py --fetch             # also fetch missing PropertyOnion pages, FLWMI utilities (polite, cached)
  python3 build.py --data-date 2026-10-15
  python3 build.py --site              # GitHub Pages: encrypted index.html + manifest.webmanifest + icons/ + robots.txt
                                       # (password read from --password-file OUTSIDE the repo; plaintext -> .plain/)
  python3 build.py --site --no-encrypt --out .plain/index.html   # local test copy (never commit)
  python3 build.py --fetch-market      # refresh Redfin / Zillow ZIP files

Refresh of the raw auction lists (weekly): in /workspace/auc/statewide run cal.py, fetch_more.py (or fetch.py per day),
results.py (past results), extra_sources.py; NAL files: /workspace/auc/nal/dl.py. Then build.py --fetch.

Nothing is invented: every number comes from the sources above; missing values are '—' and alerts say 'não verificado'.
Repairs, holding, comps value and expected auction price are explicit, labelled estimates.
"""
import argparse, ast, base64, csv, datetime as dt, gzip, io, json, math, os, re, statistics, sys, time, html

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rawdata, po_fetch, nal, flwmi, po_export, po_bids
import local_comps
import plaintiff_hist
import backtest
import inperson
import clerk_verify
import geo_risk, radius
import census_geo
import parcel_geo
import geo_locate
_GLAB = {}

AUC = '/workspace/auc'
SW = os.path.join(AUC, 'statewide')
CACHE = os.path.join(HERE, 'cache')
ORLANDO = (28.5383, -81.3792)

# ----------------------------------------------------------------------------- parameters (defaults of the editable "Premissas")
P = dict(
    ret=17.0,               # minimum target return on cash invested (%)  -> "lance máx." (Fernando)
    tdxp=1,                 # tax deed: NET/ROI at the expected auction price (1) or at the opening bid (0)
    flip=25.0,              # ROI at the reference bid for verdict FLIP (%); CONSIDERAR between ret and flip
    lownet=25000,           # BidToFlip-style category 'lucro baixo' when NET below this (US$)
    # ---- deductions: BidToFlip structure, realistic defaults (all editable in the page) ----
    clerk1=3.0, clerk2=1.5,  # clerk fee: 3% of the first US$500 of the bid + 1.5% of the remainder
    docb=0.70,              # FL documentary stamp tax on the deed (% of bid)
    fee=0,                  # extra flat auction fees (US$)
    qt=2500,                # quiet title (US$) – built tax deeds
    qtm=2,                  # extra holding months for quiet title / title certification (tax deeds and lots) – out/2026:
                            # without it lots showed 2–3 months of holding and annualized returns of 500%+
    ev=2500,                # eviction / cash-for-keys (US$) when occupied/tenant likely
    evm=2,                  # extra months when eviction likely (out/2026: FL writ of possession + cash-for-keys ≈ 1–3 months)
    # PROPOSTA 47 (aprovada 15/12 — OBRA v3, decisão Fernando 13/12): faixas fixas por idade + telhado (<2008) + >2500 sqft + piscina; cont=0
    rhb20=8000, rhb15=12000, rhb05=18000, rhb95=22000, rhb80=30000, rhbOld=40000,
    rhbMin=0, rhbUnk=25000, rhbSqft=1500, rhbSq25=5000, rhbPool=5000,
    cont=0,                 # OBRA v3: contingência 0 (margem nos degraus 17/15/13 e estresse −10%)
    months=7,               # holding months (built): certificate of title + rehab + listing + closing
    monthsLot=3,            # holding months (land)
    usedom=0,               # 1 = exit time from Redfin ZIP days on market instead of fixed months
    closem=1,               # closing months after an accepted offer (only when usedom=1)
    htax=1.8,               # property tax %/yr of value; built: floor even when the owner's bill is known (homestead is lost after the sale)
    hins=2.0,               # insurance %/yr of value while holding (built) – vacant dwelling policies in FL are expensive
    hutil=350,              # utilities / maintenance US$/month while holding (built)
    hutilLot=50,            # US$/month for land (mowing)
    clear=500,              # land: mowing / clean-up (US$); survey is normally the buyer's cost on a lot sale
    qtLot=1200,             # land: title certification for resale (US$) instead of a US$ 2.5k quiet-title suit
    list=2.5, buyc=2.5, docs=0.70, misc=1000, wra=399,   # sell side: brokers % of ARV, seller doc stamps, closing/misc US$, flat sale fee (BidToFlip; built only)
    titleP=100,             # owner's title policy on resale: % of the FL promulgated rate (seller pays; buyer-pays counties = 0)
    conc=2.0,               # seller concessions on resale (% of ARV, built only)
    commLot=8.0,            # land: total broker commission on resale (% of ARV) instead of list + buyer
    capc=8.0,               # cost of capital (% per year) on acquisition + rehab during the holding months (cash opportunity or hard money)
    stress=10,              # stress test: FLIP/CONSIDER only if NET stays ≥ 0 with the ARV this % lower
    # return ladder (Fernando, out/2026): cheap lots need a higher % because fixed costs weigh more
    lotS=15000, lotSroi=40, lotSnet=3000,   # land, all-in up to US$ 15k: ROI ≥ 40% and NET ≥ US$ 3k
    lotM=60000, lotMroi=25,                 # land, all-in up to US$ 60k: ROI ≥ 25% (above: the general minimum)
    supAdd=0,               # land in a high-supply subdivision: extra ROI points on the ladder – 0 since out/2026: the
                            # supply discount on the resale value and the longer holding already price that risk (no double count)
    netHouse=25000,         # built: NET ≥ US$ 25k besides the ROI minimum
    # 01/12 (Fernando): teto em 3 degraus – 17% (ret, padrão), 15% e 13%; a TRIAGEM (FLIP/CONSIDERAR/DISPUTADO/PASSAR) usa o de 13%.
    # NET ≥ netHouse e estresse −stress% sem prejuízo valem em cada degrau.
    ret15=15.0, ret13=13.0,
    fedm=2,                 # 01/12 (item 2): EUA/HUD réu -> +2 meses de posse (pedir renúncia ao HUD; Fernando: "somar 2–3 meses")
    # 01/12 (item 12): casa antes de 2000 entra na conta (sem PASSAR automático da P18) com custo extra – PREMISSAS A CONFIRMAR:
    roofOld=15000,          #   PROPOSTA 47 (OBRA v3): +US$ 15k telhado se casa < 2008 sem licença de telhado nos últimos 15 anos
    hinsOld=1.0,            #   seguro +1,0 ponto %/ano do valor (2,0% -> 3,0%) em casa antes de 2000
    bkPct=60,               # 01/12 (item 14): julgamento < este % do valor -> sinal "conferir na véspera (risco de falência)"
    minN=5,                 # 01/12 (itens 9/10): amostra mínima de resultados reais para mostrar frase por autor/condado
    floorLo=105, floorHi=110,   # 01/12 (item 10, regra do Fernando): com lance publicado do autor, sala ~105–110% do lance
    # Pacotes view (Fernando, out/2026): several lots of one area on the same auction day, sold together to a builder
    pkg=85, pkgM=4, pkgMin=3,  # bundle sale at 85% of the per-lot resale value, 4 months of holding, at least 3 lots
    dep=5.0,                # deposit due at the auction (% of the bid) – RealAuction standard; confirm per county
    yld=9.0,                # gross yield considered 'aluguel forte' (%)
    rebuild=175, depr=1.0,  # replacement cost: US$/sqft, depreciation %/year of age (max 60%)
    refi=7.0, ltv=75, tax=1.8, ins=1.5, vac=10, mgmt=8,   # BRRRR
)
# PROPOSTA 47 (OBRA v3 — decisão Fernando 13/12, aprovada 15/12): faixas fixas + telhado (<2008) + >2500 sqft + piscina
REHAB_TIERS = [(2020, 8000), (2015, 12000), (2005, 18000), (1995, 22000), (1980, 30000), (0, 40000)]
REHAB_UNKNOWN = 25000
REHAB_POOL = 5000
REHAB_SQ25 = 5000
REHAB_ROOF = 15000

AVOID = {
    '15531 CITRUS HARVEST': 'Revisão anterior: lance/julgamento ~US$193k e risco de hipoteca sênior.',
    '897 TARAMUNDI': 'Revisão anterior: execução de valor baixo (provável HOA/2ª hipoteca) – hipoteca sênior sobrevive.',
    '2294 ALOHA BAY': 'Revisão anterior: execução de hipoteca júnior – 1ª hipoteca (~US$184k, 2019) sobrevive ao leilão.',
    '81 JAKE CT': 'Revisão anterior: execução de hipoteca júnior (Capital One) – 1ª hipoteca (~US$298k, 2019) sobrevive.',
}
COUNTY_NAMES = {'palmbeach': 'Palm Beach', 'miamidade': 'Miami-Dade', 'stlucie': 'St. Lucie', 'stjohns': 'St. Johns',
                'indianriver': 'Indian River', 'santarosa': 'Santa Rosa', 'myorangeclerk': 'Orange', 'desoto': 'DeSoto'}

# approximate county centres (used only when the property has no coordinates; distance then marked "~")
COUNTY_LL = {
 'alachua': (29.67, -82.36), 'baker': (30.33, -82.28), 'bay': (30.24, -85.63), 'bradford': (29.95, -82.17),
 'brevard': (28.26, -80.73), 'broward': (26.15, -80.45), 'calhoun': (30.41, -85.20), 'charlotte': (26.90, -81.94),
 'citrus': (28.85, -82.52), 'clay': (29.98, -81.86), 'collier': (26.11, -81.40), 'columbia': (30.22, -82.62),
 'desoto': (27.19, -81.81), 'dixie': (29.58, -83.19), 'duval': (30.33, -81.66), 'escambia': (30.61, -87.34),
 'flagler': (29.47, -81.28), 'franklin': (29.81, -84.80), 'gadsden': (30.58, -84.61), 'gilchrist': (29.72, -82.80),
 'glades': (26.95, -81.19), 'gulf': (29.90, -85.24), 'hamilton': (30.49, -82.95), 'hardee': (27.49, -81.81),
 'hendry': (26.55, -81.17), 'hernando': (28.55, -82.43), 'highlands': (27.34, -81.34), 'hillsborough': (27.90, -82.35),
 'holmes': (30.87, -85.81), 'indianriver': (27.70, -80.57), 'jackson': (30.80, -85.21), 'jefferson': (30.42, -83.89),
 'lafayette': (29.99, -83.18), 'lake': (28.76, -81.71), 'lee': (26.56, -81.85), 'leon': (30.46, -84.28),
 'levy': (29.28, -82.78), 'liberty': (30.24, -84.88), 'madison': (30.45, -83.47), 'manatee': (27.47, -82.32),
 'marion': (29.21, -82.06), 'martin': (27.08, -80.40), 'miamidade': (25.61, -80.50), 'monroe': (24.70, -81.20),
 'nassau': (30.61, -81.77), 'okaloosa': (30.66, -86.59), 'okeechobee': (27.39, -80.89), 'orange': (28.51, -81.32),
 'osceola': (28.06, -81.15), 'palmbeach': (26.65, -80.45), 'pasco': (28.30, -82.44), 'pinellas': (27.90, -82.74),
 'polk': (27.95, -81.70), 'putnam': (29.61, -81.74), 'santarosa': (30.69, -86.98), 'sarasota': (27.18, -82.37),
 'seminole': (28.71, -81.24), 'stjohns': (29.91, -81.41), 'stlucie': (27.38, -80.44), 'sumter': (28.70, -82.08),
 'suwannee': (30.19, -82.99), 'taylor': (30.02, -83.62), 'union': (30.04, -82.37), 'volusia': (29.06, -81.16),
 'wakulla': (30.15, -84.38), 'walton': (30.63, -86.18), 'washington': (30.61, -85.67)}

JUNK_RE = re.compile(r'RETENTION|DETENTION|DRAINAGE|STORM ?WATER|\bPOND\b|COMMON AREA|COMMON ELEMENT|LIFT STATION|'
                     r'CONSERVATION|\bBUFFER\b|INGRESS|EGRESS|\bEASEMENT\b|OPEN SPACE|LANDSCAPE', re.I)
HOA_RE = re.compile(r'HOMEOWNER|HOME OWNERS|CONDOMINIUM|PROPERTY OWNERS|COMMUNITY ASSOC|OWNERS ASSOC|MASTER ASSOC|'
                    r'\bHOA\b|\bPOA\b|\bCOA\b|COMMUNITY DEVELOPMENT|CLUB ASSOC|VILLAS? ASSOC|ESTATES ASSOC', re.I)
DECEASED_RE = re.compile(r'(?<!REAL )\bESTATE\b(?! (LLC|INC|HOLD|GROUP|INVEST|TRUST|PARTNER|CORP|CO\b))|\bEST OF\b|\bHEIRS?\b|DECEASED|\bDEC\'?D\b', re.I)
CODE_RE = re.compile(r'CODE ENFORCEMENT|\bCITY OF\b|\bTOWN OF\b|\bVILLAGE OF\b', re.I)

# ----------------------------------------------------------------------------- helpers
def jload(p, default=None):
    try:
        with open(p) as f: return json.load(f)
    except Exception: return default

def num(v):
    """Number or None. PropertyOnion uses -2147483648 / 0 for 'unknown'."""
    try:
        if isinstance(v, str): v = v.replace('$', '').replace(',', '').strip()
        v = float(v)
        if v != v or v <= 0 or v > 1e9: return None
        return v
    except Exception: return None

def dictval(v):
    if isinstance(v, dict): return v.get('value')
    return v

def hav(a, b):
    R = 3958.8
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * R * math.asin(math.sqrt(h))

def iso(mdY):
    m, d, y = mdY.split('/'); return f'{y}-{m}-{d}'

def county_name(slug):
    return COUNTY_NAMES.get(slug, slug.replace('-', ' ').title())

def norm_street(s):
    s = (s or '').upper()
    s = re.sub(r'[^A-Z0-9 ]', ' ', s); return re.sub(r'\s+', ' ', s).strip()

# ----------------------------------------------------------------------------- calendar (auction time)
def load_calendar():
    cal = jload(os.path.join(SW, 'calendars.json'), {})
    out = {}
    for host, days in cal.items():
        for d, txt in days:
            for kind, active, total, tm, tz in re.findall(r'(Foreclosure|Tax Deed)\s+(\d+)\s*/\s*(\d+)\s*(?:FC|TD)\s+(\d{1,2}:\d{2} [AP]M) (ET|CT)', txt):
                out[(host, d, 'FC' if kind == 'Foreclosure' else 'TD')] = dict(active=int(active), total=int(total), time=tm, tz=tz)
    return out

def et_time(c):
    if not c: return None
    t = dt.datetime.strptime(c['time'], '%I:%M %p')
    if c['tz'] == 'CT':
        t2 = t + dt.timedelta(hours=1)
        return f"{t2.strftime('%H:%M')} ET ({t.strftime('%H:%M')} CT)"
    return f"{t.strftime('%H:%M')} ET"

# ----------------------------------------------------------------------------- DOR use codes (Florida DOR, Rule 12D-8.008)
DOR_DESC = {'000': 'Terreno vago residencial', '001': 'Casa unifamiliar', '002': 'Mobile home', '003': 'Multifamiliar (10+ unid.)', '004': 'Condomínio',
 '005': 'Cooperativa', '006': 'Residência p/ aposentados', '007': 'Residencial diverso', '008': 'Multifamiliar (<10 unid.)', '009': 'Área comum residencial',
 '010': 'Terreno vago comercial', '011': 'Loja', '012': 'Loja/escritório/residência', '013': 'Loja de departamento', '014': 'Supermercado', '015': 'Shopping regional',
 '016': 'Centro comercial', '017': 'Escritório (1 andar)', '018': 'Escritório (vários andares)', '019': 'Consultórios/clínica', '020': 'Terminal (aeroporto/marina/ônibus)',
 '021': 'Restaurante', '022': 'Fast food / drive-in', '023': 'Banco', '024': 'Seguradora', '025': 'Serviços / reparos', '026': 'Posto de gasolina', '027': 'Concessionária / oficina',
 '028': 'Estacionamento / parque de mobile homes', '029': 'Atacado / distribuição', '030': 'Floricultura / estufa', '031': 'Cinema drive-in', '032': 'Teatro / auditório',
 '033': 'Bar / casa noturna', '034': 'Boliche / arena', '035': 'Atração turística', '036': 'Camping', '037': 'Hipódromo / pista', '038': 'Golfe', '039': 'Hotel / motel',
 '040': 'Terreno vago industrial', '041': 'Indústria leve', '042': 'Indústria pesada', '043': 'Madeireira', '044': 'Processamento de alimentos', '045': 'Engarrafadora',
 '046': 'Outros alimentos', '047': 'Mineração', '048': 'Armazém / depósito', '049': 'Pátio aberto / sucata', '050': 'Agrícola melhorado', '051': 'Lavoura', '052': 'Lavoura',
 '053': 'Lavoura', '054': 'Silvicultura', '055': 'Silvicultura', '056': 'Silvicultura', '057': 'Silvicultura', '058': 'Silvicultura', '059': 'Silvicultura', '060': 'Pastagem',
 '061': 'Pastagem', '062': 'Pastagem', '063': 'Pastagem', '064': 'Pastagem', '065': 'Pastagem', '066': 'Pomar / citros', '067': 'Aves / abelhas / peixes', '068': 'Laticínio',
 '069': 'Plantas ornamentais', '070': 'Terreno vago institucional', '071': 'Igreja', '072': 'Escola privada', '073': 'Hospital privado', '074': 'Asilo', '075': 'Beneficente',
 '076': 'Funerária / cemitério', '077': 'Clube / associação', '078': 'Sanatório', '079': 'Cultural', '080': 'Governo – vago', '081': 'Militar', '082': 'Floresta / parque público',
 '083': 'Escola pública', '084': 'Faculdade', '085': 'Hospital público', '086': 'Condado', '087': 'Estado', '088': 'Federal', '089': 'Municipal', '090': 'Arrendamento de terra pública',
 '091': 'Utilidade pública', '092': 'Mineração / petróleo', '093': 'Direitos de subsolo', '094': 'Faixa de domínio (rua/via)', '095': 'Rio / lago / submerso',
 '096': 'Esgoto / aterro / brejo', '097': 'Recreação / parque', '098': 'Avaliação central (ferrovia/utilidade)', '099': 'Gleba não agrícola'}
TYPES = ['Lote', 'Terreno', 'Casa', 'Townhouse', 'Condo', 'Mobile', 'Multifamily', 'Comercial', 'Outro']
JUNK_UC = {'009', '094', '095', '096'}

def type_from_dor(uc, acres, po_lu):
    u = int(uc) if uc and uc.isdigit() else -1
    if u < 0: return None
    if u == 0: return 'Lote' if (acres is None or acres < 1) else 'Terreno'
    if u == 1: return 'Townhouse' if po_lu == 'Townhouse' else 'Casa'
    if u == 2: return 'Mobile'
    if u in (3, 8): return 'Multifamily'
    if u in (4, 5): return 'Townhouse' if po_lu == 'Townhouse' else 'Condo'
    if u in (10, 40, 70, 80, 99) or 50 <= u <= 69: return 'Terreno'
    if 11 <= u <= 39 or 41 <= u <= 49: return 'Comercial'
    return 'Outro'

def type_from_po(lu, acres, sqft, addr):
    if not lu: return None
    l = lu.lower()
    if 'single' in l: return 'Casa'
    if 'town' in l: return 'Townhouse'
    if 'condo' in l: return 'Condo'
    if 'mobile' in l or 'manufactured' in l: return 'Mobile'
    if 'multi' in l or 'duplex' in l or 'apartment' in l: return 'Multifamily'
    if l == 'land' or 'vacant' in l:
        if sqft: return 'Condo' if re.search(r'#|\bUNIT\b|\bAPT\b', addr.upper()) else 'Outro'
        return 'Lote' if (acres is None or acres < 1) else 'Terreno'
    if 'agri' in l or 'farm' in l or 'timber' in l: return 'Terreno'
    if any(k in l for k in ('commercial', 'retail', 'office', 'industrial', 'hotel', 'warehouse', 'business')): return 'Comercial'
    return 'Outro'

def type_fallback(it, po, sqft, acres):
    o = it.get('ocpa')
    if o and o.get('dor'): return type_from_dor(o['dor'][:2].zfill(3), acres, None)
    lk = it.get('lake')
    if lk and isinstance(lk.get('land'), str) and 'VACANT' in lk['land'].upper(): return 'Lote' if (acres is None or acres < 1) else 'Terreno'
    pc = (po or {}).get('propertyClassID')
    if pc == 'V': return 'Lote' if (acres is None or acres < 1) else 'Terreno'
    if pc in ('C', 'I', 'O'): return 'Comercial'
    if pc in ('E', 'F', 'A'): return 'Terreno' if pc == 'A' else 'Outro'
    if sqft: return 'Casa'
    if re.search(r'#|\bUNIT\b|\bAPT\b', it['raw'].get('addr', '').upper()): return 'Condo'
    return 'Outro'

def rehab_for(ty, yr, pool, units, sqft=None, roof_ok=False):
    if ty in ('Lote', 'Terreno'): return 0, 'terreno – sem obra (limpeza/levantamento topográfico não incluídos)'
    base = next(v for y, v in REHAB_TIERS if yr and yr >= y) if yr else REHAB_UNKNOWN
    why = (f'OBRA v3 (constr. {yr})' if yr else 'OBRA v3 (ano desconhecido)') + f': US${base:,}'
    mult = 1
    if ty == 'Multifamily' and units and units > 1: mult = min(int(units), 4); why += f' × {mult} unid.'
    if ty == 'Comercial': why += ' (comercial: estimativa fraca – vistoriar)'
    est = base * mult
    if yr and yr < 2008 and not roof_ok: est += REHAB_ROOF; why += f' + telhado (<2008) US${REHAB_ROOF:,}'
    if sqft and sqft > 2500: est += REHAB_SQ25; why += f' + >2.500 pé² US${REHAB_SQ25:,}'
    if pool: est += REHAB_POOL; why += f' + piscina US${REHAB_POOL:,}'
    return est, why

def use_group(uc):
    return {'001': 'sfr', '004': 'condo', '005': 'condo', '002': 'mob', '003': 'multi', '008': 'multi', '000': 'land'}.get(uc, 'other' if uc else None)

def comps_for(sales_by_zip, zp, uc, sqft, yr, lsq, addr_norm, ty):
    """comparable qualified sales (DOR NAL) in the same ZIP + use group; PROPOSTA 46: townhouse só com townhouse, ano ±10, P25 se <5."""
    g = use_group(uc) if uc else {'Casa': 'sfr', 'Townhouse': 'sfr', 'Condo': 'condo', 'Mobile': 'mob', 'Multifamily': 'multi', 'Lote': 'land', 'Terreno': 'land'}.get(ty)
    if not zp or not g or g == 'other': return None
    rows = [s for s in sales_by_zip.get(zp, []) if use_group(s[1]) == g and nal.nstreet(s[8]) != addr_norm]
    land = g == 'land'
    drop_type = 0
    if land:
        rows = [s for s in rows if (s[10] == 'V') and s[7]]
        if lsq: rows = [s for s in rows if 0.4 * lsq <= s[7] <= 2.5 * lsq]
        rows.sort(key=lambda s: (abs(math.log((s[7] or 1) / (lsq or s[7] or 1))), -(s[3] * 12 + (s[4] or 0))))
    else:
        rows = [s for s in rows if s[5] and s[5] > 300 and s[10] != 'V']
        if sqft: rows = [s for s in rows if 0.7 * sqft <= s[5] <= 1.4 * sqft]
        if yr: rows = [s for s in rows if not s[6] or abs(s[6] - yr) <= 10]   # PROPOSTA 46(c): ano ±10
        if g == 'sfr':
            subj_th = local_comps.is_townhouse('', '', lsq, ty)
            kept = []
            for s in rows:
                s_th = local_comps.is_townhouse('', '', s[7])
                if s_th != subj_th: drop_type += 1
                else: kept.append(s)
            rows = kept
        rows.sort(key=lambda s: (abs((s[5] or 0) - (sqft or s[5] or 0)) / 100 + (abs((s[6] or yr or 0) - (yr or s[6] or 0)) / 10), -(s[3] * 12 + (s[4] or 0))))
    sel = rows[:8]
    if not sel: return None
    cons = (not land) and len(sel) < 5
    cp_conf = 'alta' if len(sel) >= 5 else ('média' if len(sel) >= 3 else 'baixa')
    out = dict(n=len(rows), g=('townhouse' if (g == 'sfr' and local_comps.is_townhouse('', '', lsq, ty)) else g),
               cons=cons or None, dropType=drop_type or None, conf=cp_conf,
               l=[[s[8].title(), s[2], f'{s[3]}-{(s[4] or 0):02d}', s[5], s[6], s[7]] for s in sel])
    if len(sel) >= 3:
        if land:
            pps = [s[2] / s[7] for s in sel if s[7]]
            out['ppsf'] = statistics.median(pps); out['est'] = round(out['ppsf'] * lsq) if lsq else round(statistics.median([s[2] for s in sel]))
        else:
            pps = sorted(s[2] / s[5] for s in sel)
            q25 = pps[min(len(pps) - 1, int(0.25 * (len(pps) - 1) + 0.5))]
            out['ppsf'] = q25 if cons else statistics.median(pps)
            if sqft: out['est'] = round(out['ppsf'] * sqft)
            else:
                ps_ = sorted(s[2] for s in sel)
                out['est'] = round(ps_[min(len(ps_) - 1, int(0.25 * (len(ps_) - 1) + 0.5))]) if cons else round(statistics.median(ps_))
    return out

# ----------------------------------------------------------------------------- auction results (RealAuction past dates)
def merge_fav_changes(arch, runs=None):
    """Junta ao arquivo 'Já passaram' o campo `exited` do favoritos_changes_<data>.json mais recente (favtrack.write_changes).
    O que veio do favtrack ao vivo prevalece; o arquivo cobre favtrack falhando ou ids fora de favoritos.json."""
    import glob
    fs = sorted(glob.glob(os.path.join(runs or os.path.join(SW, 'runs'), 'favoritos_changes_*.json')))
    out = list(arch or []); seen = {a.get('id') for a in out}
    if not fs: return out
    try: ex = json.load(open(fs[-1])).get('exited') or []
    except Exception as e: print('favoritos_changes ilegível:', fs[-1], e, flush=True); return out
    for a in ex:
        if a.get('id') and a['id'] not in seen:
            seen.add(a['id']); out.append({k: v for k, v in a.items() if k != 'new'})
    return out

# Juros de julgamento da Flórida (s. 55.03 F.S., CFO; myfloridacfo.com/division/aa/audits-reports/judgment-interest-rates): início do trimestre -> % a.a.
JINT = [['2024-01-01', 9.09], ['2024-04-01', 9.34], ['2024-07-01', 9.46], ['2024-10-01', 9.50], ['2025-01-01', 9.38], ['2025-04-01', 9.15],
        ['2025-07-01', 8.90], ['2025-10-01', 8.65], ['2026-01-01', 8.44], ['2026-04-01', 8.25], ['2026-07-01', 8.06], ['2026-10-01', 7.87]]

# Fernando t318u (16/11): abrir o processo de cada foreclosure no clerk. Só automatizar onde o acesso é público SEM captcha/formulário.
# Sondagem de 16/11 (1 GET por clerk, 2 s entre pedidos; nada contornado). Resultado: nenhum clerk dos condados com foreclosure
# permite abrir o processo só com GET -> todos "processo não aberto" até Fernando/Claude abrirem à mão e lançarem em
# /workspace/auc/statewide/cases/cases_manual.json (fora do git): {"orange|2025-CA-001234-O": {"opened": "2026-11-17", "by": "...",
#   "plaintiff": "...", "attorney": "...", "defendants": [...], "fed": false, "hoa": false, "creditors": [...], "fjDate": "...",
#   "fjAmount": 123456.78, "bankruptcy": [{"case": "...", "date": "..."}], "resched": [...], "cancelMotion": false, "firstMtg": true, "notes": "..."}}
CLERK_BLOCK = {
    'orange': 'myeClerk legível pelo navegador (busca de visitante + reCAPTCHA resolvido à mão) – processo ainda não aberto (não sondado)', 'polk': 'termos de uso do clerk proíbem acesso automatizado (só manual)', 'lee': 'matrix recusa conexão automática',
    'hillsborough': 'HOVER barra o navegador como robô (PerimeterX)', 'brevard': 'exige aceitar termos; sem proibição de automação – abrir pelo navegador (não sondado)', 'seminole': 'bloqueio de robô (403)',
    'osceola': 'site do tribunal fora do ar/inalcançável pelo navegador', 'lake': 'ShowCase legível pelo navegador – processo ainda não aberto (não sondado)', 'duval': 'CORE exige cadastro/login', 'pinellas': '403 Cloudflare',
    'broward': 'legível pelo navegador (Turnstile resolvido à mão) – processo ainda não aberto (não sondado)', 'volusia': 'CCMS legível pelo navegador – processo ainda não aberto (não sondado)', 'palmbeach': 'eCaseView (endereço mudou; não sondado)',
    'miamidade': 'exige cadastro/login', }
# 20/11: termos e testes por condado em /workspace/auc/statewide/dossie_browser/clerk_terms.json (Polk proíbe automação nos termos; Hillsborough/Seminole barram robô;
# Duval/Miami-Dade exigem cadastro; Lake/Volusia legíveis pelo navegador). "não sondado" no texto = falta (a rotina ainda abre); o resto = fila "abrir com o Fernando".
CASES_MANUAL = os.path.join('/workspace/auc', 'statewide', 'cases', 'cases_manual.json')
FED_RE = re.compile(r'UNITED STATES|SECRETARY OF (HOUSING|VETERANS)|\bHUD\b|SMALL BUSINESS ADMIN|INTERNAL REVENUE|DEPARTMENT OF (HOUSING|VETERANS|THE TREASURY|TREASURY|AGRICULTURE)|\bU\.?S\.?A\b|RURAL (HOUSING|DEVELOPMENT)', re.I)
HOA_RE = re.compile(r'ASSOCIATION|\bHOA\b|CONDOMINIUM|HOMEOWNERS|COMMUNITY DEVELOPMENT DISTRICT', re.I)
BANKISH_RE = re.compile(r'\bBANK\b|MORTGAGE|\bLOANS?\b|LENDING|FUNDING|FINANCIAL|SERVICING|\bTRUST\b|TRUSTEE|SAVINGS|CREDIT UNION|FEDERAL|FANNIE|FREDDIE|\bN\.?\s?A\.?(?=$|[\s,;])|CAPITAL|NEWREZ|LAKEVIEW|NATIONSTAR|PENNYMAC|CARRINGTON|SHELLPOINT|MIDFIRST|ROCKET|WELLS FARGO|CHASE|CITI|DEUTSCHE|WILMINGTON|BANKERS', re.I)
def is_hoa_plaintiff(txt):
    """01/12: autor é associação (HOA/condomínio/CDD)? 'NATIONAL ASSOCIATION' e nomes de banco/servicer não contam."""
    t = re.sub(r'(FEDERAL )?NATIONAL (MORTGAGE )?ASSOCIATION|NATIONAL ASSN', ' ', str(txt or '').upper())
    parts = [q for q in re.split(r'[;|]', t) if q.strip()]
    return any(HOA_RE.search(q) and not BANKISH_RE.search(q) for q in parts)
CRED_RE = re.compile(r'BANK|MORTGAGE|CREDIT UNION|FINANCIAL|LENDING|CAPITAL ONE|DISCOVER|PORTFOLIO|MIDLAND|LVNV|CAVALRY|FUNDING|ACCEPTANCE', re.I)

def case_norm(co, case):
    k = plaintiff_hist.case_key(case)
    if not k:   # ano com 2 dígitos (Lee: '25-CA-005628') -> ('2025', 5628)
        m = re.match(r'\s*(\d{2})\D{1,3}[A-Z]{2}\D{1,3}0*(\d{2,7})\b', str(case or '').upper())
        if m: k = ('20' + m.group(1), int(m.group(2)))
    if not k:   # Broward: 'CACE-25-019324' / 'CONO-26-021199' (tipo + ano 2 dígitos + número)
        m = re.match(r'\s*(CA|CO)([A-Z]{2})[\s\-]*(\d{2})[\s\-]*0*(\d{1,7})\b', str(case or '').upper())
        if m: k = (m.group(1) + m.group(2) + '20' + m.group(3), int(m.group(4)))
    return f"{co}|{k[0]}-{k[1]}" if k else None

def load_cases_manual():
    try: raw = json.load(open(CASES_MANUAL))
    except Exception: return {}
    out = {}
    for k, v in raw.items():
        if k.startswith('_') or '|' not in k or not isinstance(v, dict): continue
        co, cs = k.split('|', 1); nk = case_norm(co.strip().lower(), cs)
        if nk: out[nk] = v
    return out

# PROPOSTA 13 (16/11, aprovada): processo aberto também DENTRO do git, só campos sem nome de pessoa – o Claude destrava com commit
CASES_GIT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'cases_open.json')
CASES_GIT_KEYS = ('opened', 'firstMortgage', 'fed', 'hoa', 'fjAmount', 'fjDate', 'cancelMotion', 'bankruptcy', 'rejected', 'titleOk',
                  'firstMtgAmt', 'firstMtgAmtDate', 'firstMtgAmtSrc', 'fedDays', 'problem', 'checkFirstMtg')   # 01/12 (Fernando item 1): saldo da 1ª hipoteca que sobrevive, lido no processo

def zw_contaminated(zv, mz, prices):
    """01/12 (item 11): motivo do Zestimate contaminado ou None. Fontes: campo manual zillowListed/zillowNote (Auction.com,
    Xome, Federa, Hubzu, RealtyBid) ou Zestimate a ±1,5% de um preço de leilão/anúncio conhecido (lance inicial, julgamento, lance do autor)."""
    if not zv: return None
    tag = ' '.join(str(mz.get(k) or '') for k in ('zillowListed', 'zillowNote', 'listedOn'))
    m = re.search(r'auction\.com|xome|federa|hubzu|realtybid', tag, re.I)
    if m: return f"anunciada em {m.group(0)}"
    for p in prices:
        if p and p > 1000 and abs(zv - p) <= 0.015 * p: return f"Zestimate {zv:,.0f} ≈ preço de leilão/anúncio {p:,.0f}"
    return None

def dor_commercial_hint(ocpa, P0, poe):
    """01/12 (item 4): indício de uso comercial pelo código do condado, ou None."""
    d = (ocpa or {}).get('dor')
    if d and str(d)[:2].isdigit():
        u = int(str(d)[:2])
        if 11 <= u <= 39 or 41 <= u <= 49: return f"DOR {d}"
    pc = (P0 or {}).get('propertyClassID')
    if pc in ('C', 'I'): return f"classe PO {pc}"
    lu = str(dictval((P0 or {}).get('landUseCode')) or '') + ' ' + str((poe or {}).get('prop_type') or '')
    if re.search(r'commercial|retail|office|industrial|warehouse|store', lu, re.I) and not re.search(r'single|residential|condo|town', lu, re.I): return lu.strip()[:40]
    return None

CC_RE = re.compile(r'(^|[\d\s\-])CC([\d\s\-]|[A-Z]*$)|^CO(NO|CE)[\s\-]')
def junior_evidence(cf, case, plaint_raw=''):
    """01/12 (item 1): texto da evidência de que a executada NÃO é a 1ª hipoteca (HOA / 2ª hipoteca), ou None."""
    c = cf if (cf and cf.get('opened')) else {}
    if c.get('survMtg'): return 'Processo: ação da associação (HOA/condomínio)'
    if c.get('firstMtg') is False or c.get('firstMortgage') is False: return 'Processo: a hipoteca executada não é a 1ª (2ª hipoteca/associação)'
    if c and is_hoa_plaintiff(c.get('plaintiff') or ''): return 'Processo: autor é associação (HOA/condomínio)'
    if case and CC_RE.search(str(case).upper()): return 'Processo de vara do condado (CC/CONO/COCE = ação de associação)'
    return None

def load_cases_git():
    """data/cases_open.json {items:[{county, case, <CASES_GIT_KEYS>}]} -> {case_norm: campos}. Qualquer outro campo é ignorado (sem nomes no git)."""
    try: raw = json.load(open(CASES_GIT))
    except Exception: return {}
    out = {}
    for e in raw.get('items', []):
        nk = case_norm(str(e.get('county', '')).strip().lower().replace(' ', '').replace('-', '').replace('.', ''), e.get('case'))
        if not nk: continue
        extra = sorted(k for k in e if k not in CASES_GIT_KEYS + ('county', 'case'))
        if extra: print(f'cases_open.json: campos ignorados em {nk}: {extra} (só campos sem nome de pessoa)', flush=True)
        out[nk] = {k: e[k] for k in CASES_GIT_KEYS if k in e and e[k] is not None}
    return out

# PROPOSTA 21 (20/11, Fernando autorizou abrir os processos pelo navegador): leituras do clerk feitas pelo navegador em
# /workspace/auc/statewide/dossie_browser/batch*.json (fora do git; um item por processo com case, county, source_url, read_at,
# plaintiff, status, fj_date, fj_amount, loan_type, defendant_types[], bankruptcy, cancel_motion, sale_date_docket, occupancy,
# surviving_liens_notes). Daqui só saem campos sem nome de pessoa (autor = empresa/órgão) e selos derivados, com fonte e data.
DOSSIE_DIR = os.path.join(SW, 'dossie_browser')
def _DT(s):
    """1ª data do texto (MM/DD/AAAA ou AAAA-MM-DD) -> AAAA-MM-DD"""
    s = str(s or ''); a = re.search(r'(\d{1,2})/(\d{1,2})/(\d{4})', s); b = re.search(r'(\d{4})-(\d{2})-(\d{2})', s)
    if b and (not a or b.start() < a.start()): return f"{b.group(1)}-{b.group(2)}-{b.group(3)}"
    return f"{a.group(3)}-{int(a.group(1)):02d}-{int(a.group(2)):02d}" if a else None

def browser_case(x):
    """item de batch*.json -> campos do processo aberto (sem nomes de pessoas)."""
    T = lambda k: str(x.get(k) or '')
    dfs = [str(d) for d in (x.get('defendant_types') or [])]; D = ' | '.join(dfs)
    allt = re.sub(r'contested then consented', 'consented', ' | '.join([D, T('status'), T('bankruptcy'), T('cancel_motion'), T('occupancy'), T('surviving_liens_notes'), T('loan_type'), T('fj_amount')]), flags=re.I)
    at = (re.match(r'\d{4}-\d{2}-\d{2}', T('read_at')) or [None])[0]
    o = dict(opened=at, by='navegador (clerk de ' + T('county') + ')', src=x.get('source_url'), at=T('read_at') or None)
    m = re.search(r'\$\s*([\d,]+\.\d{2})', T('fj_amount')) or re.match(r'\s*([\d,]+\.\d{2})\b', T('fj_amount'))   # "$1,234.56" ou número puro
    # 21/11: valor parcial ("at least", "about", só a página 1, soma própria, comentário do docket sem abrir o FJ) nunca vira o total oficial
    part = re.search(r'^\s*(at least|about|approx|~)|\bon page \d|page \d+ itemized|itemized (sum|on page)|pages? [\d\-]+ not|my sum|docket comment|FJ image not opened|amended FJs? not rea', T('fj_amount'), re.I)
    if m and (part or x.get('fj_amount_partial') is True): o['fjPartial'] = float(m.group(1).replace(',', ''))
    elif m: o['fjAmount'] = float(m.group(1).replace(',', ''))
    if _DT(T('fj_date')): o['fjDate'] = _DT(T('fj_date'))
    am = re.search(r'(?:per|latest) Amended FJ (\d{1,2}/\d{1,2}/\d{4})', T('fj_amount'), re.I)
    if am: o['fjDate'] = _DT(am.group(1))   # valor do FJ emendado (já inclui juros até ele)
    pl = re.sub(r'\s*\(.*?\)\s*', ' ', T('plaintiff')).strip()
    if pl: o['plaintiff'] = pl[:120]      # autor = banco/empresa (nunca pessoa física nos lotes lidos)
    lt = T('loan_type').lower()
    if '1st mortgage' in lt: o['firstMtg'] = True
    elif re.search(r'2nd|second|junior', lt): o['firstMtg'] = False
    Dl = ' | '.join(d_ for d_ in dfs if not re.search(r'\bdropped\b', d_, re.I))   # réu excluído do processo não conta
    hud = re.search(r'\bHUD\b|Housing and Urban', Dl, re.I); fedo = re.search(r'\bIRS\b|Internal Revenue|\bSBA\b|Small Business|Veterans|\bVA\b|Rural (Housing|Development)|Treasury', Dl, re.I)
    usa = re.search(r'\bUSA\b|United States|\bUS\b on behalf', Dl, re.I)
    if hud or fedo or usa:
        # 01/12 (Fernando, item 2 / PROPOSTAS 25 e 29): EUA/HUD réu = resgate de 1 ano (28 USC 2410(c)); 120 dias só para lien do IRS sozinho
        irs_only = bool(re.search(r'\bIRS\b|Internal Revenue', Dl, re.I)) and not (hud or usa or re.search(r'\bSBA\b|Small Business|Veterans|\bVA\b|Rural (Housing|Development)', Dl, re.I))
        o['fed'] = True; o['fedDays'] = 120 if irs_only else 365
        if hud: o['fedHud'] = True
        if re.search(r'(HUD|USA|United States)[^.;|]{0,60}disclaim|disclaim[^.;|]{0,40}(HUD|USA|United States)', D + ' ' + T('surviving_liens_notes'), re.I):
            o['fedDisclaimer'] = True   # renúncia do HUD costuma ser CONDICIONAL e a sentença reserva o resgate: o selo de 1 ano fica (PROPOSTA 25)
    if re.search(r'\bHOA\b|Association|Homeowners|Condominium', D, re.I):
        o['hoa'] = True
        if re.search(r'(HOA|Association)[^|]*answer', D, re.I): o['hoaAns'] = True
    if any(re.search(r'City of|Town of|Village of|County Commission|Board of County|code enforcement', d_, re.I) and not re.search(r'clerk', d_, re.I) for d_ in dfs): o['muni'] = True
    if re.search(r'Dep(artmen)?t\.? of Revenue|\bDOR\b', D, re.I): o['dor'] = True
    if re.search(r'GoodLeap|solar|Aqua Finance|Dividend Solar|PACE|Ygrene|Renew Financial', D, re.I): o['solar'] = True
    bk = T('bankruptcy')
    if re.match(r'\s*yes', bk, re.I):
        cs = re.findall(r'\d:\d{2}-bk-\d{4,6}', bk)
        o['bankruptcy'] = [{'case': c, 'date': None} for c in cs] or True
        o['bkSerial'] = len(cs) >= 3 or bool(re.search(r'serial|repeated|multiple', bk, re.I))
        o['bkActive'] = bool(re.search(r'no order lifting|(?<!current )stay status|verify stay|stay (is )?active', bk + ' ' + T('surviving_liens_notes'), re.I))   # só quando o processo mostra suspensão sem ordem de levantamento
    elif re.search(r'none', bk, re.I): o['bankruptcy'] = False
    cm, sd = T('cancel_motion'), T('sale_date_docket')
    if re.match(r'\s*yes', cm, re.I): o['cancelMotion'] = True
    elif re.search(r'none seen|no motion to cancel|^\s*no\b', cm, re.I): o['cancelMotion'] = False
    cd_ = _DT(re.split(r'cancel', sd, flags=re.I)[0]) or _DT(sd)
    if (re.search(r'\bCANCEL+ED\b', sd) or re.search(r'sale[^.;]*cancel+ed', T('status'), re.I)) and not (cd_ and at and cd_ < at):   # cancelamento de leilão já passado não conta
        o['saleCancelled'] = True; g = re.search(r'granted\s+(\d{1,2}/\d{1,2}/\d{4})', cm, re.I); o['saleCancelledAt'] = _DT(g.group(1)) if g else None
    MO = {m: i + 1 for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}
    ap = re.search(r"appears to be '?([A-Za-z]{3})[a-z]*\.? (\d{1,2}), (\d{4})", sd)
    hw = re.search(r'handwritten:?\s*([A-Z][a-z]+)\.? (\d{1,2}), (\d{4})', sd)
    lead = re.match(r'\s*(\d{1,2}/\d{1,2}/\d{4})', sd)
    if lead and not re.search(r'not legible|illegible|verify|\?', sd, re.I): o['saleDate'] = _DT(lead.group(1))
    elif hw and hw.group(1)[:3].lower() in MO: o['saleDateQ'] = f"{hw.group(3)}-{MO[hw.group(1)[:3].lower()]:02d}-{int(hw.group(2)):02d}"
    elif ap and ap.group(1).lower() in MO: o['saleDateQ'] = f"{ap.group(3)}-{MO[ap.group(1).lower()]:02d}-{int(ap.group(2)):02d}"
    elif re.search(r'on/after|no sooner', sd, re.I) and _DT(sd): o['saleDateQ'] = _DT(sd)
    if re.search(r'REOPEN', T('status')) and re.search(r'PENDING', T('status')): o['reopen'] = True
    if re.search(r'(motion|petition)( to reopen|/petition to reopen)', cm, re.I): o['reopen'] = True
    if re.search(r'\bpending\b', cm, re.I) and re.search(r'cancel', cm, re.I): o['cancelPending'] = True
    if re.search(r'Amended FJ|multiple FJs|two FJ', T('fj_date') + ' ' + T('surviving_liens_notes'), re.I): o['fjMulti'] = True
    if re.search(r'PTFA|Protecting Tenants|court registry|registry', T('occupancy'), re.I): o['tenantRights'] = True
    # risco alto de cancelamento: falência do devedor, remarcações/cancelamentos repetidos ou pedido de cancelamento pendente
    if o.get('bankruptcy') not in (None, False) or o.get('cancelPending') or re.search(r'repeated|\bmany\b|serial|multiple', cm, re.I) or len(re.findall(r'resched|reset', cm, re.I)) >= 3 or len(re.findall(r'cancel', cm, re.I)) >= 2:
        o['cancelRisk'] = True
    if o.get('fjDate') and at and o['fjDate'] < f"{int(at[:4]) - 1}{at[4:]}": o['fjOld'] = o['fjDate'][:4]   # julgamento com mais de 1 ano
    # ação de associação (condomínio/HOA) sem banco entre os réus: a 1ª hipoteca sobrevive
    if re.match(r'\s*(HOA|condo)', T('loan_type'), re.I) or re.search(r'FIRST MORTGAGE[^.]*SURVIVES', T('surviving_liens_notes')):
        o['survMtg'] = True; o['firstMtg'] = False
    if re.search(r'deceased|suggestion of death|\bestate\b|personal representative|unknown heirs', D + ' ' + T('surviving_liens_notes'), re.I): o['heirs'] = True
    pp = re.search(r'prepayment penalty\s*\$?\s*([\d,]+\.\d{2})', T('fj_amount'), re.I)
    if pp: o['prepay'] = float(pp.group(1).replace(',', ''))
    if re.search(r'forgery', allt, re.I): o['forgery'] = True
    if re.search(r'counterclaim|contested|motion to strike|appeal', allt, re.I): o['contested'] = True
    if re.search(r'HECM|reverse mortgage', T('loan_type'), re.I): o['reverse'] = True
    oc = T('occupancy').lower()
    o['occ'] = ('ocupado (inquilino no processo)' if re.search(r'occupied by tenant|tenant filed', oc) else
                'possivelmente vago (cartas devolvidas)' if 'vacant' in oc else
                'provável dono/herdeiro no imóvel' if re.search(r'owner-occupant|borrower-occupied|family occupant', oc) else
                'possível inquilino' if re.search(r'occupancy possible|in possession apparently|not dropped', oc) else 'desconhecida')
    o['docs'] = ', '.join(str(d).split(' saved')[0] for d in (x.get('docs_seen') or []))[:160] or None
    return {k: v for k, v in o.items() if v is not None}

def load_cases_browser():
    """-> {case_norm: campos} de todos os dossie_browser/batch*.json (+ caso-teste do clerk_terms.json). Leitura mais recente vence."""
    import glob as _g
    rows = []
    for f in sorted(_g.glob(os.path.join(DOSSIE_DIR, 'batch*.json'))):
        try: rows += [x for x in json.load(open(f)) if isinstance(x, dict)]
        except Exception as e: print('dossie_browser: falhou', f, e, flush=True)
    try:
        for t in json.load(open(os.path.join(DOSSIE_DIR, 'clerk_terms.json'))):
            tc = t.get('test_case_result')
            if not isinstance(tc, dict) or not tc.get('case'): continue
            fjt = str(tc.get('final_judgment') or '')
            rows.append(dict(case=tc['case'], county=t['county'], source_url=t.get('search_url'), read_at='2026-11-20 (teste de termos)',
                             plaintiff=tc.get('plaintiff'), status=tc.get('status'), fj_date=fjt, fj_amount=fjt if '$' in fjt else None,
                             loan_type=tc.get('loan_type'), defendant_types=tc.get('defendant_types'), bankruptcy=tc.get('bankruptcy'),
                             cancel_motion=tc.get('motion_cancel_reschedule'), sale_date_docket=tc.get('status'), occupancy=tc.get('occupancy'),
                             docs_seen=[tc.get('docs_seen')], _test=1))
    except Exception: pass
    out = {}
    for x in rows:
        if x.get('blocked_reason') and not (x.get('fj_amount') or x.get('status')): continue
        nk = case_norm(str(x.get('county', '')).strip().lower().replace(' ', '').replace('-', ''), x.get('case'))
        if not nk: continue
        c = browser_case(x)
        if not c.get('opened'): continue
        if nk in out and (out[nk].get('at') or '') > (c.get('at') or '') and not x.get('_test'): continue
        if nk in out and x.get('_test'): continue
        out[nk] = c
    return out

def load_results():
    """-> (stats dict, recent 3rd-party sales list). Basis: RealAuction 'Assessed Value' shown on the auction listing."""
    import glob
    rows = []
    for f in glob.glob(os.path.join(SW, 'results', '*.json')):
        host, date = os.path.basename(f)[:-5].rsplit('_', 1)
        co = host.split('.')[0].replace('-', '').replace('myorangeclerk', 'orange')
        try: data = json.load(open(f))
        except Exception: continue
        for r in data:
            res = r.get('res') or {}
            at = (r.get('Auction Type') or '').upper()
            if not at: continue
            t = 'TD' if 'TAX' in at else 'FC'
            if 'realtaxdeed' in host and t != 'TD': continue
            m = lambda k: rawdata.money(r.get(k))
            ref = m('Opening Bid') if t == 'TD' else m('Final Judgment Amount')
            av = m('Assessed Value') or m('Property App. Market Value')
            st = 'sold' if res.get('A') == 'Auction Sold' else ('cxl' if re.search(r'cancel|bankrupt|redeem|postpon|reset|stay', str(res.get('B') or ''), re.I) else 'other')
            sold = rawdata.money(res.get('D')) if st == 'sold' else None
            to = res.get('ST') or ''
            rows.append(dict(case=str(r.get('Case #') or ''), co=co, t=t, aid=r.get('AID'), d=date.replace('-', '/'), addr=((r.get('Property Address') or '') + ' ' + (r.get('addr2') or '')).strip(),
                             ref=ref, av=av, sold=sold, to=('3P' if '3rd' in to else 'PL' if 'Plaintiff' in to else ''), st=st, why=str(res.get('B') or '')[:60] if st != 'sold' else ''))
    stats = {}
    def add(key, r):
        s = stats.setdefault(key, dict(n=0, sold=0, p3=0, pl=0, cxl=0, rav=[], rref=[]))
        s['n'] += 1
        if r['st'] == 'cxl': s['cxl'] += 1
        if r['st'] == 'sold':
            s['sold'] += 1
            if r['to'] == '3P':
                s['p3'] += 1
                if r['av'] and r['sold']: s['rav'].append(r['sold'] / r['av'])
                if r['ref'] and r['sold']: s['rref'].append(r['sold'] / r['ref'])
            elif r['to'] == 'PL': s['pl'] += 1
    # 02/11 (aprovado Fernando): índice vendido÷avaliação também por lote(L)/construído(B); tipo = último snapshot runs/run_*.json
    tymap = {}
    for f in sorted(glob.glob(os.path.join(SW, 'runs', 'run_2026-*.json'))):
        if not re.search(r'run_\d{4}-\d{2}-\d{2}\.json$', f): continue
        try:
            for it in json.load(open(f))['items']:
                if it.get('ty'): tymap[it['id']] = it['ty']
        except Exception: continue
    for r in rows:
        add(r['co'] + '|' + r['t'], r); add('*|' + r['t'], r)
        ty = tymap.get(r['t'] + str(r.get('aid') or ''))
        if ty: kk = 'L' if ty in ('Lote', 'Terreno') else 'B'; add(r['co'] + '|' + r['t'] + '|' + kk, r); add('*|' + r['t'] + '|' + kk, r)
    def q(v, p):
        v = sorted(v); return v[min(len(v) - 1, int(p * (len(v) - 1) + 0.5))] if v else None
    def trim(v):   # 02/11: corta extremos (abaixo do P10 e acima do P90) antes das medianas/faixas
        if len(v) < 10: return v
        lo, hi = q(v, .10), q(v, .90); return [x for x in v if lo <= x <= hi]
    for k, s in stats.items():
        s['nrav_all'] = len(s['rav']); s['rav'] = trim(s['rav'])
        s['rav_med'], s['rav_p25'], s['rav_p75'] = q(s['rav'], .5), q(s['rav'], .25), q(s['rav'], .75)
        s['rref_med'] = q(s['rref'], .5)
        s['nrav'] = s['nrav_all']; s['nrref'] = len(s['rref']); del s['rav']; del s['rref']
        for kk in ('rav_med', 'rav_p25', 'rav_p75', 'rref_med'):
            if s[kk] is not None: s[kk] = round(s[kk], 3)
    dates = sorted({r['d'] for r in rows}, key=lambda d: (d[6:], d[:5]))
    recent = sorted([r for r in rows if r['st'] == 'sold'], key=lambda r: (r['d'][6:], r['d'][:5]), reverse=True)
    recent = [[r['co'], r['t'], iso(r['d']), r['addr'].title()[:60], r['ref'], r['av'], r['sold'], r['to']] for r in recent[:3000]]
    # 01/12 (PROPOSTA 23): índice por condado+AID e por condado+processo -> resultado no cartão (vendido/cancelado, valor, comprador)
    idx = {}
    for r in rows:
        e = dict(d=iso(r['d']), st=r['st'], v=r['sold'], to=r['to'], why=r['why'] or None, aid=r['aid'])
        idx.setdefault(('aid', r['co'], str(r['aid'])), []).append(e)
        ck = case_norm(r['co'], r['case']) if r.get('case') else None
        if ck: idx.setdefault(('case', ck), []).append(e)
    load_results._idx = idx
    return stats, recent, dict(rows=len(rows), first=iso(dates[0]) if dates else None, last=iso(dates[-1]) if dates else None)

# ----------------------------------------------------------------------------- collection + enrichment
ADDR_SUF = {'STREET': 'ST', 'AVENUE': 'AVE', 'ROAD': 'RD', 'DRIVE': 'DR', 'LANE': 'LN', 'COURT': 'CT', 'CIRCLE': 'CIR', 'TERRACE': 'TER', 'PLACE': 'PL',
            'BOULEVARD': 'BLVD', 'TRAIL': 'TRL', 'HIGHWAY': 'HWY', 'PARKWAY': 'PKWY', 'NORTH': 'N', 'SOUTH': 'S', 'EAST': 'E', 'WEST': 'W'}

def zoning_min(cs, zon, city):
    """(district, min lot area sq ft, min width ft) when the zoning minimum is determinable, else None.
    City of Tampa RS-xx single-family districts: min width xx ft and min area xx*100 sq ft (Tampa Code ch. 27, table 4-2)."""
    z = re.sub(r'\s+', '', str(zon or '').upper())
    m = re.fullmatch(r'RS-?(50|60|75|100)', z)
    if m and cs == 'hillsborough' and re.search(r'TAMPA', str(city or ''), re.I):
        w = int(m.group(1)); return (f'RS-{w} (Tampa)', w * 100, w)
    return None

def collect_items(fetch_bids=False, offline=True, clerk_offline=None):
    # clerk sites (never RealAuction) refresh once a day even under --offline; --no-clerk / LEILOES_NO_CLERK=1 turns them off
    if clerk_offline is None: clerk_offline = offline
    known = {}
    for f in ('td_po.json', 'fc_po.json'):
        for k, v in (jload(os.path.join(SW, f), {}) or {}).items():
            if v and v.get('id'): known[k] = v
    ocpa = jload(os.path.join(SW, 'ocpa_td.json'), {})
    orange_en = jload(os.path.join(AUC, 'orange_enriched.json'), {})
    lake_en = jload(os.path.join(AUC, 'lake_enriched.json'), {})
    items = []
    raw_items, cv_st = clerk_verify.refresh(rawdata.collect(), offline=clerk_offline)
    print('clerk (status/opening bid):', json.dumps(cv_st, ensure_ascii=False), flush=True)
    collect_items._cv = cv_st
    for src, x in raw_items:
        it = dict(src=src, raw=x, known=known.get(x['aid']))
        if src == 'TD':
            it['ocpa'] = ocpa.get(x['aid']) or orange_en.get(x['aid']); it['lake'] = lake_en.get(x['aid'])
        a = x.get('addr', '').upper()
        it['avoid'] = next((k for k in AVOID if k in a), None)
        items.append(it)
    items, po_st = po_export.enrich(items, closed=rawdata.closed_cases())
    # Lake / Osceola foreclosures are sold IN PERSON at the courthouse: official clerk lists (cached daily) set the dates,
    # drop canceled sales and add the cases PropertyOnion does not have.
    ip_st = inperson.merge(items, offline=clerk_offline)
    # clerk-run (in-person) TAX DEED sales: counties that do not use RealTaxDeed (Sumter, ...)
    tdx, tdx_st = inperson.td_items(offline=clerk_offline)
    tdx, _cv2 = clerk_verify.refresh(tdx, offline=True)   # manual statuses (redeemed/OB) also apply to clerk-list tax deeds
    if _cv2['dropped']: print('clerk lists — removidos por status manual:', _cv2['by_county'], flush=True)
    have = {(x['county'], re.sub(r'[^0-9A-Z]', '', str(x.get('parcel') or '').upper())) for _, x in ((it['src'], it['raw']) for it in items)}
    for src, x in tdx:
        if (x['county'], re.sub(r'[^0-9A-Z]', '', str(x.get('parcel') or '').upper())) in have: continue
        items.append(dict(src=src, raw=x, known=known.get(x['aid']), avoid=None))
    ip_st = dict(ip_st, td=tdx_st)
    print('tax deed presencial:', json.dumps(tdx_st, ensure_ascii=False), flush=True)
    print('presencial:', json.dumps(ip_st, ensure_ascii=False), flush=True)
    # RealAuction is often blocked (HTTP 403). Default is cache/local files only.
    # Pass fetch_bids=True (--fetch-bids or --fetch, and not --offline) to hit the network.
    bid_st = po_bids.fill_po_bids(items, fetch=bool(fetch_bids))
    po_st = dict(po_st, bids=bid_st, inperson=ip_st)
    collect_items._po_stats = po_st
    return items

def zips_of(x): return re.findall(r'\b(3\d{4})\b', x.get('addr', ''))
def street_of(x): return x.get('street') or re.sub(r'\s+3\d{4}\b.*$', '', x.get('addr', ''))

def prefetch_all(items, args):
    print(f'PropertyOnion: {len(items)} itens (somente os que faltam no cache são baixados)…', flush=True)
    po_fetch.prefetch([dict(street=street_of(it['raw']), zips=zips_of(it['raw']), known=it['known']) for it in items], threads=args.threads)

# DOR county numbers (11 Alachua … 77 Washington) – fallback when the NAL file name has no number (Broward_Preliminary_NAL…)
DOR_CO_NO = {c: str(11 + i) for i, c in enumerate(['alachua', 'baker', 'bay', 'bradford', 'brevard', 'broward', 'calhoun', 'charlotte', 'citrus', 'clay', 'collier', 'columbia', 'miamidade', 'desoto', 'dixie', 'duval', 'escambia', 'flagler', 'franklin', 'gadsden', 'gilchrist', 'glades', 'gulf', 'hamilton', 'hardee', 'hendry', 'hernando', 'highlands', 'hillsborough', 'holmes', 'indianriver', 'jackson', 'jefferson', 'lafayette', 'lake', 'lee', 'leon', 'levy', 'liberty', 'madison', 'manatee', 'marion', 'martin', 'monroe', 'nassau', 'okaloosa', 'okeechobee', 'orange', 'osceola', 'palmbeach', 'pasco', 'pinellas', 'polk', 'putnam', 'stjohns', 'stlucie', 'santarosa', 'sarasota', 'seminole', 'sumter', 'suwannee', 'taylor', 'union', 'volusia', 'wakulla', 'walton', 'washington'])}

def county_slug(c): return (c or '').lower().replace('myorangeclerk', 'orange').replace('-', '')

def geofill(out, args, today):
    """17/11: itens que saíram do laço sem coordenada -> Censo em LOTE (endereço) e FDOR centro da parcela (nº), no MESMO
    build (antes os downloads de coordenada iam para depois do build e só entravam no dia seguinte; o Censo era 1 a 1,
    máx. 150). Tempo limitado (GEOFILL_BUDGET s, padrão 300) para não travar a rotina. GEOFILL_OFF=1 = só cache."""
    need = [r for r in out if r.get('_gneed')]
    off = os.environ.get('GEOFILL_OFF', '').strip().lower() in ('1', 'true', 'yes', 'on')   # Censo/FDOR são públicos (não é clerk): roda mesmo com LEILOES_NO_CLERK
    budget = float(os.environ.get('GEOFILL_BUDGET', '300'))
    st = dict(need=len(need), census=None, parcel=None, filled=0, off=off)
    if need and not off:
        t0 = time.time()
        rows = [(a, c, g[4]) for g in (r['_gneed'] for r in need) if g[2] for a, c in census_geo.variants(g[2], g[3])]   # + prédio do condo, cidade grudada
        try: st['census'] = census_geo.batch(rows, budget=budget * 0.5)
        except Exception as ex: st['census'] = dict(err=type(ex).__name__)
        jobs = {}
        for r in need:
            co_no, gids = r['_gneed'][0], r['_gneed'][1]
            if co_no:
                for p in parcel_geo.pending(co_no, gids, today): jobs.setdefault(co_no, set()).add(p)
        try: st['parcel'] = parcel_geo.fetch(jobs, budget=max(30, budget - (time.time() - t0)))
        except Exception as ex: st['parcel'] = dict(err=type(ex).__name__)
    pj = {}
    for r in need:
        if r['_gneed'][0]:
            for p in parcel_geo.pending(r['_gneed'][0], r['_gneed'][1], today): pj.setdefault(r['_gneed'][0], set()).add(p)
    try: parcel_geo.save_pending(pj)        # o que sobrou: `python3 parcel_geo.py` (rotina, antes do build) busca com mais tempo
    except Exception: pass
    for r in out:
        g = r.pop('_gneed', None)
        if not g: continue
        co_no, gids, street, city, zip5 = g
        lat = lon = None; src = None
        for a, c in (census_geo.variants(street, city) if street else []):
            cg = census_geo.get(a, c, zip5)
            if cg and cg.get('lat') and 24 < cg['lat'] < 31.2:
                lat, lon = cg['lat'], cg['lon']
                src = 'Censo EUA (endereço do prédio, aproximado)' if a == census_geo.no_unit(street) else 'Censo EUA (endereço, aproximado)'
                break
        if lat is None and co_no:
            ll = parcel_geo.get(co_no, gids)
            if ll:
                (lat, lon), src = ll, 'FDOR (centro da parcela, pelo nº)'
                for _p in gids:      # rótulo específico (ex.: ponto do prédio do condomínio) quando o acerto veio de geo_locate
                    if parcel_geo.get(co_no, [_p]) == ll and (str(co_no), parcel_geo.clean(_p).upper()) in _GLAB:
                        src = _GLAB[(str(co_no), parcel_geo.clean(_p).upper())]; break
        if lat is None: continue
        r['lat'], r['lon'], r['gsrc'] = lat, lon, src
        _gx_hit = any(parcel_geo.get(co_no, [_p]) == (lat, lon) for _p in (r.get('_gxids') or []))
        r.pop('_gxids', None)
        if _gx_hit:
            pass    # 17/12: coordenada nova (geo_locate) só para mapa/satélite; dist/dap ficam como antes (distância entra na nota)
        else:
            r['dist'] = round(hav(ORLANDO, (lat, lon))); r.pop('dap', None)
        st['filled'] += 1
    st['semCoord'] = sum(1 for r in out if r.get('lat') is None)
    print('coordenadas (Censo lote + FDOR centro da parcela):', json.dumps(st), flush=True)
    build_items._geofill = st

def pid_variants(parcel):
    """normalised parcel ids to try against the DOR roll. Pinellas lists SS-TT-RR-… (section first) on RealAuction
    while the DOR roll stores RR TT SS …; without the swap those lots fell back to a street-name match (wrong parcel)."""
    out = []
    p = nal.npid(parcel)
    if p: out.append(p)
    m = re.match(r'\s*(\d{2})-(\d{2})-(\d{2})-(.+)$', str(parcel or ''))
    if m:
        q = nal.npid(m.group(3) + m.group(2) + m.group(1) + m.group(4))
        if q and q not in out: out.append(q)
    return out

MTG_RATE = [(2025, 6.6), (2023, 6.8), (2022, 5.3), (2020, 3.0), (2013, 4.1), (2011, 4.2), (2008, 5.2), (2001, 6.3), (0, 7.5)]   # avg 30-yr fixed, %/yr

def mtg_balance(orig, rec_date, today):
    """estimated balance of a 30-year fixed loan today -> (balance, explanation). No date: the original amount (conservative)."""
    if not orig: return None, ''
    m = re.match(r'(\d{4})-(\d{2})', str(rec_date or ''))
    if not m: return orig, f'Saldo: sem data de registro, usando o valor original US$ {orig:,.0f} (conservador).'
    y, mo = int(m.group(1)), int(m.group(2))
    ty, tm = int(today[:4]), int(today[5:7])
    k = max(0, (ty - y) * 12 + (tm - mo))
    rate = next(r for yy, r in MTG_RATE if y >= yy) / 100 / 12
    n = 360
    if k >= n: return 0.0, f'Saldo: hipoteca de {y} já quitada pelo prazo de 30 anos.'
    bal = orig * ((1 + rate) ** n - (1 + rate) ** k) / ((1 + rate) ** n - 1)
    return bal, f'Saldo estimado US$ {bal:,.0f}: original US$ {orig:,.0f} de {y}, amortizado 30 anos a {rate * 1200:.1f}% a.a. ({k} meses).'

def nal_index(items, today):
    """match every item to the DOR roll of its county; returns (parcel facts by aid, sales by zip, county numbers)"""
    by_c = {}
    for it in items:
        x = it['raw']; c = county_slug(x.get('county') or '')
        if not c: continue
        d = by_c.setdefault(c, dict(p=set(), a=set(), its=[]))
        for pid in pid_variants(x.get('parcel')): d['p'].add(pid)
        zs = zips_of(x)
        st = nal.nstreet(re.sub(r'\s+(UNIT|APT|#)\s*\S+$', '', street_of(x)))
        # street name without a house number matches an arbitrary parcel on that street: parcel only
        if st and zs and re.match(r'\d', st): d['a'].add(st + '|' + zs[-1])
        d['its'].append(it)
    facts, sales, cono, lcd = {}, {}, {}, {}
    zfiles = nal.zips()
    for c, d in sorted(by_c.items()):
        if c not in zfiles: continue
        m = re.search(r'_(\d{2})_', os.path.basename(zfiles[c])); cono[c] = m.group(1) if m else None
        cd = nal.load(c, d['p'], d['a'])
        if not cd: continue
        P_ = cd['parcels']
        for it in d['its']:
            x = it['raw']; zs = zips_of(x)
            st = nal.nstreet(re.sub(r'\s+(UNIT|APT|#)\s*\S+$', '', street_of(x)))
            f = next((P_['p:' + p] for p in pid_variants(x.get('parcel')) if ('p:' + p) in P_), None)
            how = 'parcela'
            if not f and st and zs and re.match(r'\d', st): f = P_.get('a:' + st + '|' + zs[-1]); how = 'endereço'
            if f: f = dict(f); f['how'] = how; facts[x['aid']] = f
        for s in cd['sales']: sales.setdefault(s[0], []).append(s)
        tg = {nal.npid(facts[it['raw']['aid']]['pid']) for it in d['its'] if it['raw']['aid'] in facts and facts[it['raw']['aid']].get('pid')}
        if tg: lcd[c] = local_comps.load(c, tg, today)
    return facts, sales, cono, lcd

def load_favs(items):
    """data/favoritos.json (plano de lances do Fernando) -> default favourites: match by county + parcel / case / address,
    attach r['plan'] (priority, plan max bid, note) and return the seed list for the browser (★ + Meus candidatos)."""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'favoritos.json')
    if not os.path.exists(p): return None
    d = json.load(open(p)); n = lambda v: re.sub(r'[^0-9A-Z]', '', str(v or '').upper()).lstrip('0')
    out, miss = [], []
    byid = {r['id']: r for r in items}
    for iid, c in (d.get('cand') or {}).items():          # site export format ("Meus candidatos" → Exportar JSON)
        r = byid.get(iid)
        if not r: miss.append(iid); continue
        nt = c.get('notes') or ''
        prio = 'principal' if 'PRINCIPAL' in nt.upper() else ('reserva' if 'RESERVA' in nt.upper() else None)
        r['plan'] = dict(name=d.get('plan'), prio=prio, mb=c.get('maxBid'), note=nt or None)
        out.append(dict(id=iid, prio=prio, mb=c.get('maxBid'), note=nt, label=r.get('addr') or iid))
    for f in d.get('items', []):
        cs = re.sub(r'[^a-z]', '', f['county'].lower())
        hits = [r for r in items if (r.get('cs') or '').lower() == cs and (
                (f.get('parcel') and n(r.get('parcel')) == n(f['parcel'])) or (f.get('case') and n(r.get('case')) == n(f['case'])) or
                (f.get('addr') and f['addr'] in (r.get('addr') or '').upper()))]
        if not hits: miss.append(f['label']); continue
        r = hits[0]
        r['plan'] = dict(name=d.get('plan'), prio=f.get('prio'), mb=f.get('mb'), open=f.get('open'), exp=f.get('exp'), profit=f.get('profit'), note=f.get('note') or None)
        out.append(dict(id=r['id'], prio=f.get('prio'), mb=f.get('mb'), note=f.get('note') or '', label=f['label']))
    print(f'favoritos: {len(out)} casados, não achados: {miss}', flush=True)
    return dict(plan=d.get('plan'), items=out, miss=miss)

def load_manual():
    """data/valuations_manual.json -> {(county slug, normalised parcel): entry}"""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'valuations_manual.json')
    if not os.path.exists(p): return {}
    out = {}
    for e in json.load(open(p)).get('items', []):
        for pid in [e['parcel']] + list(e.get('parcelAlt') or []):   # parcelAlt: same lot in another format (Lake: RealAuction S-T-R vs PO R-T-S)
            out[(e['county'], nal.npid(pid))] = e
    return out

def load_manual_subs():
    """subdivision-level market notes (asking prices / days on market) -> {(county, SUBDIVISION NAME): entry}"""
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'valuations_manual.json')
    if not os.path.exists(p): return {}
    return {(e['county'], e['sub'].upper()): e for e in json.load(open(p)).get('subdivisions', [])}

LIST_SHARE = 0.05   # without listing data, assume ~5% of the vacant lots are on the market at any time (estimate)
def supply_adjust(lce, val, msub):
    """Land oversupply / slow absorption: months of supply = lots for sale ÷ lot sales per month (NAL, last 12 months).
    -> (new value or None, supply dict or None)"""
    x = (lce or {}).get('ctx') or {}
    ab = x.get('abs') or {}
    pct, nvac, ntot = x.get('pctBuilt'), x.get('nVac') or 0, x.get('nTot') or 0
    if pct is None or ntot < 50 or not nvac: return None, None
    s12 = ab.get('lots') or 0
    forsale = round(nvac * LIST_SHARE); est_fs = True
    if msub and msub.get('listings'): forsale = msub['listings']; est_fs = False
    mos = (forsale / (s12 / 12)) if s12 else None          # None = no sale in 12 months
    sup = dict(pct=pct, nVac=nvac, nTot=ntot, s12=s12, rate=round(s12 / nvac, 4), forsale=forsale, estFs=est_fs,
               mos=round(mos, 1) if mos is not None else None, sBuilt=ab.get('built'), nBuilt=ab.get('nBuilt'))
    if msub: sup.update(ask=msub.get('asking_low'), dom=msub.get('dom_days'), src=msub.get('source'), date=msub.get('date'), notes=msub.get('notes'))
    if pct > 80: sup.update(sev='normal'); return None, sup          # built-out: infill lot, no discount
    # ≈0.5 mi rule (Claude 12/10, approved 16/10): discount only if the lot's own PLSS section (~1 sq mi) ALSO has high stock
    # AND builders bought < 5 lots there in 12 months — giant subdivisions (Port Malabar, Cape Coral) are judged locally
    r5 = x.get('r05')
    if r5 and r5.get('nTot', 0) >= 20:
        fs5 = round((r5.get('nVac') or 0) * LIST_SHARE); s5 = r5.get('s12') or 0
        mos5 = (fs5 / (s5 / 12)) if s5 else None
        sup.update(r05=dict(nVac=r5.get('nVac'), nTot=r5.get('nTot'), s12=s5, bld=r5.get('bld') or 0, mos=round(mos5, 1) if mos5 is not None else None))
        if (r5.get('bld') or 0) >= 5 or (mos5 is not None and mos5 <= 12) or (r5.get('pctBuilt') or 0) > 80:
            sup.update(sev='normal', r05why=('construtoras compraram %d lotes no raio de ~0,5 mi' % r5['bld']) if (r5.get('bld') or 0) >= 5 else
                       ('raio de ~0,5 mi %s' % ('quase todo construído' if (r5.get('pctBuilt') or 0) > 80 else 'com estoque normal (%.0f meses)' % mos5)))
            return None, sup
    if mos is None or mos > 24: sev, disc, months = 'alta', (0.60 if pct <= 15 or mos is None or mos > 48 else 0.65), 12
    elif mos > 12: sev, disc, months = 'alta', 0.70, 9
    elif mos > 6: sev, disc, months = 'moderada', 0.85, 6
    else: sup.update(sev='normal'); return None, sup
    domf = (math.ceil(msub['dom_days'] / 30) + 3) if (msub and msub.get('dom_days')) else 0   # observed days on market + buy/list/close
    if domf > months: months = domf
    sup['domFloor'] = domf or None
    basev = (lce.get('est') or val) if lce.get('lvl') else val      # item 1 (16/10): time-adjusted MEDIAN of recent sales, not min(median, P25)
    if not basev: return None, None
    newv = round(basev * disc)
    if msub and msub.get('asking_low'): newv = min(newv, round(msub['asking_low']))
    sup.update(sev=sev, disc=disc, months=months, base=round(basev))
    return newv, sup

def build_items(args):
    cal = load_calendar()
    offline = bool(getattr(args, 'offline', False)) or os.environ.get('LEILOES_OFFLINE', '').strip().lower() in ('1', 'true', 'yes', 'on')
    if offline and args.fetch:
        print('offline: sem rede (PropertyOnion/FLWMI/RealAuction) — usando só cache local', flush=True)
        args.fetch = False
    fetch_bids = (not offline) and bool(getattr(args, 'fetch_bids', False) or args.fetch)
    clerk_off = bool(getattr(args, 'no_clerk', False)) or os.environ.get('LEILOES_NO_CLERK', '').strip().lower() in ('1', 'true', 'yes', 'on')
    print('clerk sites:', 'cache only' if clerk_off else 'refresh once/day (not RealAuction)', flush=True)
    items = collect_items(fetch_bids=fetch_bids, offline=offline, clerk_offline=clerk_off)
    if args.fetch: prefetch_all(items, args)
    today = args.data_date
    facts, sales_by_zip, cono, lcd = nal_index(items, today)
    manual = load_manual(); msubs = load_manual_subs()
    manual_v = {k: v for k, v in manual.items() if v.get('mid') is not None}   # só avaliações com valor (zillow/titleOk sozinhos não bloqueiam comps)
    ares, _, _ = load_results()
    seen = jload(os.path.join(CACHE, 'seen_v4.json'), {})
    # 16/11 PROPOSTA 9: histórico das conferências do lance publicado (fora do git: cache/)
    bidh = jload(os.path.join(CACHE, 'bid_checks.json'), {})
    # 17/11 PROPOSTA 20: leituras do lance do banco + resultado por item (fora do git) -> leitura do dia (bd) e estatística por autor
    global BBH, bankbid_log   # usados também em render() (estatística por autor)
    try: import bankbid_log; BBH = bankbid_log.update()
    except Exception as ex: print('bankbid_log falhou:', ex, flush=True); BBH = {}
    casesM = load_cases_manual()
    try: CB_ = load_cases_browser()
    except Exception as ex: print('dossie_browser falhou:', ex, flush=True); CB_ = {}
    for k_, v_ in CB_.items():                        # navegador (fora do git) por cima do manual; o git (abaixo) ainda vence
        m_ = dict(casesM.get(k_) or {}); m_.update(v_); m_['fjBrowser'] = v_.get('fjAmount'); casesM[k_] = m_
    print(f'dossie_browser: {len(CB_)} processos abertos pelo navegador', flush=True)
    for k_, v_ in load_cases_git().items():          # git (sem nomes) por cima do manual de fora do git, campo a campo
        m_ = dict(casesM.get(k_) or {}); m_.update(v_)
        if m_.get('firstMortgage') is not None and m_.get('firstMtg') is None: m_['firstMtg'] = m_['firstMortgage']
        casesM[k_] = m_
    if not bidh:      # 1ª vez: semeia com os snapshots diários runs/run_<data>.json (ref = opening bid / julgamento publicado naquele dia)
        import glob as _g
        for f in sorted(_g.glob(os.path.join(SW, 'runs', 'run_2026-*.json'))):
            m = re.search(r'run_(\d{4}-\d{2}-\d{2})\.json$', f)
            if not m: continue
            try: its = json.load(open(f))['items']
            except Exception: continue
            for i in its:
                v = num(i.get('ref'))
                if not v or not i.get('id'): continue
                h = bidh.setdefault(i['id'], [])
                if not h or h[-1][0] < m.group(1): h.append([m.group(1), v])
        for h in bidh.values(): del h[:-12]
    baseline = not seen                      # first v4 run: nothing is 'new'
    mk = load_market()
    zcounty = zip_county_map()
    out, dropped, done, fw_jobs = [], {}, set(), []
    def drop(reason): dropped[reason] = dropped.get(reason, 0) + 1
    for it in items:
        x, src = it['raw'], it['src']
        key = src + x['aid']
        if key in done: continue
        done.add(key)
        d_iso = iso(x['date'])
        if d_iso < today: drop('leilão já passou'); continue
        c = cal.get((x.get('host'), x['date'], src)) if src in ('TD', 'FC') else None
        if d_iso == today and c and c['active'] == 0: drop('leilão de hoje já encerrado'); continue
        poe0 = it.get('poe') or {}
        if not x.get('parcel') and poe0.get('parcel'):
            x['parcel'] = poe0.get('parcel_raw') or poe0['parcel']
        if not x.get('addr', '').strip() and poe0.get('addr'):
            x['addr'] = poe0['addr']; x['street'] = poe0.get('street') or ''
            x['addr_src'] = 'PropertyOnion (o RealAuction ainda não publicou o endereço)'
        addr0 = x.get('addr', '').strip()
        if re.search(r'TIMESHARE', str(x.get('parcel') or ''), re.I) or re.search(r'\(ct\s', x.get('case') or ''):
            drop('timeshare'); continue
        if x.get('multi') and not addr0:
            drop('múltiplas parcelas (sem endereço)'); continue
        if not addr0 and not x.get('parcel') and x.get('inperson'):
            x['addr'] = 'Processo ' + str(x.get('case')) + ' — endereço não publicado (' + county_name(county_slug(x.get('county') or '')) + ')'
            x['street'] = ''; x['addr_src'] = 'Lista oficial do clerk (leilão presencial) sem endereço — ver edital / Final Judgment no processo'
            addr0 = x['addr']
        elif not addr0 and not x.get('parcel'):
            # 22/12: pedido de dados do Claude 21/12 item 4 (autorização permanente de dados) — entra com processo, data e julgamento + selo "sem endereço"
            x['addr'] = 'Processo ' + str(x.get('case') or x.get('aid')) + ' — endereço não publicado (' + county_name(county_slug(x.get('county') or '')) + ')'
            x['street'] = ''; x['addr_src'] = 'RealAuction ainda sem endereço e sem parcela (só o processo) — selo "sem endereço"; conferir o endereço no processo/clerk'
            x['noaddr'] = True
            addr0 = x['addr']
        if not addr0:
            x['addr'] = 'Parcela ' + str(x['parcel']) + ' (' + county_name(county_slug(x.get('county') or '')) + ')'
            x['street'] = ''; x['addr_src'] = 'RealAuction sem endereço — identificado pela parcela'
        elif not re.search(r'\d', x['addr']) and not x.get('parcel'):
            drop('rua sem número e sem parcela'); continue
        st0 = street_of(x)
        known0 = it['known'] if (it['known'] and it['known'].get('id')) else None
        if re.match(r'\s*\d', st0 or '') or known0:
            pid, slug, full = po_fetch.resolve(st0, zips_of(x), None, it['known'], fetch=False)
        else:
            pid = slug = full = None      # street name only: PO search would pick a random parcel on the street
        P0 = full or it['known'] or {}
        has_po = bool(pid and P0) or bool(it.get('poe'))
        nf = facts.get(x['aid'])
        cs = county_slug(x.get('county') or '') or zcounty.get((zips_of(x) or [''])[-1], '')
        if not cs: drop('condado desconhecido'); continue
        if county_zip_mismatch(cs, zcounty.get((zips_of(x) or [''])[-1], '')):
            drop('cidade/ZIP de outro condado (dado inconsistente)'); continue
        # ---- values
        av = num(x.get('av')); mkt = num(P0.get('marketTotalValue'))
        o = it.get('ocpa'); ocpa_mkt = num(o['vals'][0].get('marketValue')) if (o and o.get('vals')) else None
        lk = it.get('lake'); lake_mv = num(lk.get('mv')) if lk else None
        jv = num(nf.get('jv')) if nf else None
        avm = num(P0.get('currentAVMValue'))
        acres = num(P0.get('lotSizeAcres'))
        if acres is None and num(P0.get('lotSizeSqFt')): acres = num(P0.get('lotSizeSqFt')) / 43560
        if acres is None and nf and nf.get('lsq'): acres = nf['lsq'] / 43560
        _sq_po = num(P0.get('sumLivingAreaSqFt'))
        _sq_nal = num(nf.get('lvg')) if nf else None
        sqft = _sq_po or _sq_nal
        sqft_src = ('PropertyOnion (área informada)' if _sq_po else ('DOR NAL (área informada; em alguns condados inclui garagem/total — conferir no Property Appraiser)' if _sq_nal else None))
        sqft_tot = None
        if _sq_po and _sq_nal and abs(_sq_po - _sq_nal) / max(_sq_po, _sq_nal) > 0.05:
            sqft_tot = max(_sq_po, _sq_nal)
        yr = num(P0.get('yearBuilt')) or (num(nf.get('ayb')) if nf else None)
        if yr and yr < 1800: yr = None
        lu = dictval(P0.get('landUseCode'))
        uc = (nf or {}).get('uc')
        ty = type_from_dor(uc, acres, lu) if uc else None
        tsrc = 'DOR (código de uso do condado)' if ty else None
        if not ty:
            ty = type_from_po(lu, acres, sqft, x.get('addr', ''))
            tsrc = 'PropertyOnion' if ty else None
        if not ty:
            ty = type_fallback(dict(it, raw=x), P0, sqft, acres); tsrc = 'inferido (dados incompletos)'
        if src == 'PV' and x.get('desc'):
            dsc = x['desc'].upper()
            if re.search(r'WAREHOUSE|COMMERCIAL|LAUNDRY|OFFICE|RETAIL', dsc): ty = 'Comercial'
            elif re.search(r'\bAC\b.*(DEVELOPMENT|PARCEL|SITE)|ACRE (WATERFRONT )?PARCEL|LAND', dsc) and not re.search(r'\d\s*BR', dsc): ty = 'Terreno' if (acres or 0) >= 1 or re.search(r'(\d+\.?\d*)\s*(\+/-|±)?\s*AC', dsc) else 'Lote'
            elif re.search(r'\d\s*BR', dsc): ty = ty if ty in ('Casa', 'Mobile', 'Condo', 'Townhouse') else 'Casa'
            tsrc = tsrc or 'descrição do leilão'
        land = ty in ('Lote', 'Terreno')
        poe = it.get('poe') or {}
        if not ty and poe.get('prop_type'):
            ty = po_export.type_from_prop(poe.get('prop_type'), num(poe.get('sqft')), num(poe.get('lot')))
            if ty: tsrc = 'PropertyOnion (export)'; land = ty in ('Lote', 'Terreno')
        # 01/12 (Fernando, item 4 / PROPOSTA 26c): tipo vindo do PropertyOnion/inferido como casa, mas o código de uso do condado
        # (OCPA DOR, classe PO C/I/O ou uso PO comercial) diz comercial -> Comercial (sai da categoria de casas)
        if ty in ('Casa', 'Townhouse', 'Condo', 'Mobile', 'Multifamily') and tsrc != 'DOR (código de uso do condado)':
            dc = dor_commercial_hint(it.get('ocpa'), P0, poe)
            if dc: ty = 'Comercial'; tsrc = f"{tsrc or 'inferido'} → Comercial pelo código de uso ({dc})"; land = False
        if not acres and poe.get('lot'):
            acres = num(poe.get('lot')) / 43560
        beds = num(P0.get('bedrooms')) or num(poe.get('beds'))
        baths = num(P0.get('bathTotalCalc')) or num(poe.get('baths'))
        if not sqft and poe.get('sqft'): sqft = num(poe.get('sqft')); sqft_src = 'PropertyOnion (export)'
        raw_sqft, raw_yr = sqft, yr
        if land: beds = baths = sqft = yr = None
        if poe.get('cmv') and not mkt: mkt = num(poe.get('cmv'))
        mvals = [v for v in [av, mkt, ocpa_mkt, lake_mv, jv] if v]
        base = max(mvals) if mvals else None
        legal = (P0.get('legalDescription') or x.get('legal') or (nf or {}).get('leg') or '')
        lbcs = ' '.join(str(P0.get(k) or '') for k in ('lbcs_site_desc', 'lbcs_function_desc'))
        junk = bool((uc in JUNK_UC) or (land and JUNK_RE.search(legal + ' ' + lbcs)) or (land and acres is not None and acres < 0.05))
        # comps (DOR qualified sales)
        zip5 = str(P0.get('situsZIP5') or '') or (nf or {}).get('zip') or (zips_of(x) or [''])[-1] or None
        lsq = (nf or {}).get('lsq') or (acres * 43560 if acres else None)
        if ty == 'Casa' and uc == '001' and local_comps.is_townhouse((nf or {}).get('sub') or '', legal, lsq):
            ty = 'Townhouse'
        cp = comps_for(sales_by_zip, zip5, uc, sqft, int(yr) if yr else None, lsq, nal.nstreet((nf or {}).get('addr') or street_of(x)), ty) if zip5 else None
        cest = cp.get('est') if cp else None
        def _usd(v):
            return f"US$ {v:,.0f}"
        named = []
        if av: named.append(('avaliação no leilão', av))
        if mkt: named.append(('mercado (condado/PO)', mkt))
        if ocpa_mkt: named.append(('mercado OCPA', ocpa_mkt))
        if lake_mv: named.append(('mercado Lake', lake_mv))
        if jv: named.append(('just value DOR', jv))
        base_lbl = None
        if named:
            topn = max(named, key=lambda kv: kv[1])
            bits = ', '.join(f"{n} {_usd(v)}" for n, v in named)
            base_lbl = (f"{topn[0]} {_usd(topn[1])}" if len(named) == 1 else f"maior valor oficial = {topn[0]} {_usd(topn[1])} [{bits}]")
        pov = num(poe.get('pov')); pov_conf = num(poe.get('pov_conf'))
        est_v = False
        if land:
            if base:
                val, vsrc = base, f"maior valor oficial do condado — {base_lbl}"
            elif avm:
                val, vsrc = avm, f"AVM PropertyOnion {_usd(avm)} (terreno, sem valor de condado)"
            else:
                val, vsrc = None, None
        elif pov or avm:
            # casa sem comps locais: POV/AVM do PropertyOnion como estimativa — nunca o "menor entre" valores oficiais
            v_ = pov or avm; est_v = True
            val, vsrc = v_, f"{'POV' if pov else 'AVM'} PropertyOnion {_usd(v_)} — estimativa (sem comps locais suficientes)"
        elif cest:
            val, vsrc = cest, 'comps DOR do ZIP (estimativa)'; est_v = True
        elif base:
            val, vsrc = base, f"valor do condado, sem AVM/POV — {base_lbl}"
        else:
            val, vsrc = None, None
        if not val and cest:
            est_v = True
            val = cest; vsrc = 'comps DOR (estimativa)'
        county_for_pov = next((v for v in [mkt, ocpa_mkt, lake_mv, jv, av] if v), None)
        pov_as_arv = False
        if po_export.pov_ok_for_arv(pov, pov_conf, county_for_pov):
            val = pov
            vsrc = f"POV PropertyOnion {_usd(pov)} (confiança {int(pov_conf)}; dentro de ~35% do condado {_usd(county_for_pov)}) — usado como ARV"
            pov_as_arv = True; est_v = not land
        elif not val and pov:
            val = pov
            vsrc = f"POV PropertyOnion {_usd(pov)} (sem valor de condado para comparar) — usado como ARV"
            pov_as_arv = True; est_v = not land
        # ---- local comps (same subdivision -> ~0.5/1/3 mi rings): primary ARV when confidence is good
        lce = None
        if nf and nf.get('pid') and lcd.get(cs):
            lce = local_comps.estimate(lcd[cs], nal.npid(nf['pid']), lambda z: (mk.get(z) or {}).get('zh'), today, ty_hint=ty)
            if lce and lce.get('lvl') and ((lce.get('g') == 'land') != land or ty == 'Comercial'): lce = dict(ctx=lce.get('ctx'), n=0, lvl=None, why='tipo diferente do DOR')
        if lce and lce.get('lvl'):
            if jv: lce['gapJv'] = round(lce['est'] / (jv / 0.85) - 1, 2)
            if pov: lce['gapPov'] = round(lce['est'] / pov - 1, 2)
            # ring comps (not the same plat) that disagree >40% with the county's own value are a weak signal: lower confidence
            if lce['lvl'] != 'sub' and lce.get('gapJv') is not None and abs(lce['gapJv']) > 0.4:
                lce['conf'] = max(0, lce['conf'] - 15); lce['pen'] = 'diverge mais de 40% do just value ÷ 0,85 (−15 na confiança)'
                lce['confTxt'] = 'alta' if lce['conf'] >= 70 else 'média' if lce['conf'] >= 50 else 'baixa'
            if lce['conf'] >= 60 and (cs, nal.npid(x.get('parcel') or '')) not in manual_v:
                lce['cp0'] = cp; lce['vsrc0'] = vsrc
                lce['prev'] = round(val) if val else None; lce['prevSrc'] = vsrc; lce['used'] = True
                val = lce['est']; pov_as_arv = False
                _stat = "P25 (revenda conservadora, <5 comps)" if lce.get('cons') else "mediana"
                _dt = f"; {lce['dropType']} comps descartados por tipo" if lce.get('dropType') else ""
                vsrc = (f"comps locais — {lce['lvlTxt']}: {_stat} de {lce['n']} vendas qualificadas (últimos 18 meses, mesmo tipo, ano ±10, ajustadas no tempo) = {_usd(val)}; "
                        f"confiança {lce['conf']}/100 ({lce['confTxt']}){_dt}")
                sz = [c[3] for c in lce['comps'] if c[3]]
                cp = dict(n=lce['n'], est=lce['est'], g=lce['g'], local=lce['lvlTxt'],
                          ppsf=statistics.median([c[6] / c[3] for c in lce['comps'] if c[3]]) if sz else None,
                          l=[[c[0], c[2], c[1], None if land else c[3], c[4], c[3] if land else None] for c in lce['comps'][:8]])
                cest = lce['est']
            elif not land and lce['lvl'] in ('r1', 'r2') and lce['conf'] >= 35 and not pov and not avm and (cs, nal.npid(x.get('parcel') or '')) not in manual_v:
                lce['prev'] = round(val) if val else None; lce['prevSrc'] = vsrc; lce['used'] = True; est_v = True
                val = lce['est']; cest = lce['est']
                vsrc = f"comps ampliados — {lce['lvlTxt']}: mediana de {lce['n']} vendas por US$/pé² = {_usd(val)}; confiança {lce['conf']}/100 — estimativa"
            if lce.get('used') and lce['conf'] >= 60: est_v = False
            lce['comps'] = lce['comps'][:10]
        # substandard lot: area/frontage below the zoning district minimum (only where the minimum is determinable)
        subst = None
        zmin = zoning_min(cs, (P0 or {}).get('zoning'), (nf or {}).get('city') or x.get('addr'))
        if zmin and land:
            lsq = num((nf or {}).get('lsq')) or (num((P0 or {}).get('lotSizeAcres')) or 0) * 43560 or None
            fr = num((P0 or {}).get('lotSizeFrontageFeet'))
            short = []
            if lsq and lsq < zmin[1] * 0.98: short.append(f'área {lsq:,.0f} pés² < mínimo {zmin[1]:,} pés²')
            if fr and fr > 5 and fr < zmin[2] - 0.5: short.append(f'frente {fr:g} pés < mínimo {zmin[2]} pés')
            if short:
                subst = dict(zone=zmin[0], why='; '.join(short), min=zmin[1], minw=zmin[2], lsq=lsq, fr=fr)
                # comps are conforming (buildable) lots: they don't price a substandard one -> cap ARV at the county's own value
                off = max([v for v in (mkt, ocpa_mkt, lake_mv, jv) if v] or [0])
                if lce and lce.get('used') and off and val and off < val:
                    subst['arv0'] = val; val = off; cest = None
                    vsrc = (f"lote abaixo do mínimo do zoneamento {zmin[0]} ({subst['why']}) — comps de lotes regulares não valem; "
                            f"usado o maior valor oficial {_usd(val)} (comps locais davam {_usd(subst['arv0'])})")
                    if cp: cp['est'] = None
        jv85 = None
        if (val and base and val == base and not (subst and subst.get('arv0')) and not pov_as_arv and not avm and not (cp and (cp.get('n') or 0) >= 3 and cest)):
            # Florida just value is set ~15% under market (cost-of-sale deduction, F.S. 193.011(8)); with nothing better, gross it up
            jv85 = val; val = base / 0.85
            vsrc = f"{vsrc} ÷ 0,85 = {_usd(val)} (só valor do condado: o just value fica ~15% abaixo do mercado, F.S. 193.011(8))"
        if val and val < 1000: val = None
        # ---- PROPOSTA 7 (aprovada 16/11): ARV de casa = Zillow manual; sem Zillow = mediana de ≥ 3 vendas fechadas vizinhas
        # (12 meses, ±20% pé²); senão o valor de antes, marcado ESTIMATIVA FRACA (nunca FLIP). Avaliação manual (mid) continua por cima.
        arv_src = nsal = zw = None
        if ty in ('Casa', 'Townhouse', 'Condo', 'Mobile', 'Multifamily'):
            mz = manual.get((cs, nal.npid(x.get('parcel') or ''))) or {}
            if num(mz.get('zillow')): zw = dict(v=round(num(mz['zillow'])), d=mz.get('zillowDate'), by=mz.get('zillowBy'), ok=(True if mz.get('zillowOk') is True else None))   # PROPOSTA 19: zillowOk = Fernando confirmou o Zillow
            if nf and nf.get('pid') and lcd.get(cs):
                try: nsal = local_comps.nearby_sales(lcd[cs], nal.npid(nf['pid']), today, ty_hint=ty)
                except Exception: nsal = None
            # 01/12 (Fernando, item 11 / PROPOSTA 30): Zestimate de casa anunciada em plataforma de leilão (Auction.com/Xome/Federa)
            # gruda no preço anunciado/lance -> 'Zestimate contaminado': não vira ARV; usa as vendas fechadas qualificadas (DOR cód. 01)
            if zw:
                zc = zw_contaminated(zw['v'], mz, [num(x.get('ob')), num(x.get('fj')), num(x.get('ref')),
                                                     num(x.get('pmax')) if x.get('pmax') not in (None, 'Hidden') else None, num(poe.get('list_price')) if poe else None])
                if zc: zw['bad'] = zc
            if mz.get('mid') is not None: arv_src = 'manual'
            elif zw and zw.get('bad') and nsal and nsal.get('n', 0) >= 3 and nsal.get('size'):
                val, arv_src = nsal['med'], 'vendas'
                vsrc = (f"Zestimate contaminado ({zw['bad']}) – descartado; vendas fechadas vizinhas — {nsal['txt']}: mediana de {nsal['n']} vendas qualificadas "
                        f"de 12 meses (desde {nsal['win']}), pé² ±20% = {_usd(val)} (faixa {_usd(nsal['lo'])}–{_usd(nsal['hi'])})")
            elif zw and zw.get('bad'):
                arv_src = 'fraca'
                vsrc = f"{vsrc} · Zestimate contaminado ({zw['bad']}) – descartado; sem 3 vendas vizinhas de 12 meses → ESTIMATIVA FRACA – nunca FLIP"
            elif zw:
                val, arv_src = zw['v'], 'zillow'
                vsrc = f"Zillow (Zestimate) {_usd(zw['v'])} em {zw['d'] or 'data não informada'} — campo manual; ARV = Zillow (regra do Fernando, 16/11)"
            elif nsal and nsal.get('n', 0) >= 3 and nsal.get('size'):  # sem pé² do imóvel não dá para comparar ±20% -> fraca
                val, arv_src = nsal['med'], 'vendas'
                _stat = "P25 (revenda conservadora, <5 comps)" if nsal.get('cons') else "mediana"
                _dt = f" · {nsal['dropType']} comps descartados por tipo" if nsal.get('dropType') else ""
                vsrc = (f"vendas fechadas vizinhas — {nsal['txt']}: {_stat} de {nsal['n']} vendas de 12 meses (desde {nsal['win']}), "
                        f"mesmo tipo, ano ±10, pé² ±20% = {_usd(val)} (faixa {_usd(nsal['lo'])}–{_usd(nsal['hi'])}){_dt}")
            elif val:
                arv_src = 'fraca'
                vsrc = f"{vsrc} · ESTIMATIVA FRACA: sem Zillow e sem 3 vendas vizinhas de 12 meses (±20% pé²) – nunca FLIP"
        ref = num(x.get('ob')) if src == 'TD' else num(x.get('fj')) if src == 'FC' else num(x.get('ref'))
        cf0 = casesM.get(case_norm(cs, x.get('case')) or '') if src == 'FC' else None     # processo aberto à mão: julgamento OFICIAL substitui
        cf_note = None
        if cf0 and cf0.get('opened') and cf0.get('fjBrowser') is not None and num(cf0.get('fjAmount')) == num(cf0.get('fjBrowser')) and ref and abs(num(cf0['fjAmount']) - ref) > 1:
            # 21/11: FJ lido pelo navegador nunca substitui o número oficial do RealAuction quando ele existe e é diferente – só registra a diferença
            cf0 = dict(cf0); cf0['fjDiff'] = [num(cf0['fjAmount']), ref]; cf0['fjAmount'] = None
            cf_note = f"FJ no processo {_usd(cf0['fjDiff'][0])} ≠ julgamento da lista do RealAuction {_usd(ref)} (vale o da lista)."
        elif cf0 and cf0.get('opened') and num(cf0.get('fjAmount')) and num(cf0['fjAmount']) > 0:
            if ref and abs(num(cf0['fjAmount']) - ref) > 1: cf_note = f"Julgamento do processo {_usd(num(cf0['fjAmount']))} (lista dizia {_usd(ref)})."
            ref = num(cf0['fjAmount'])
        nobid = bool((it.get('po_only') or x.get('inperson')) and not ref)
        if it.get('bid_fill') and ref:
            notes.append(f"Julgamento/lance obtido no RealAuction ({it['bid_fill'].get('how')}).")
        pool = bool(dictval(P0.get('poolCode')) or P0.get('pool') or re.search(r'\b(POOL|PL2|SWIMMING\s+POOL)\b', str(P0.get('extraFeatures') or '') + ' ' + str(x.get('desc') or ''), re.I))
        units = (nf or {}).get('nu') or num(P0.get('sumResidentialUnits'))
        _man0 = manual.get((cs, nal.npid(x.get('parcel') or ''))) or {}
        _roof_ok = bool(_man0.get('roofOk') or (_man0.get('roofYr') and int(_man0['roofYr']) >= int(today[:4]) - 15))
        repairs, rwhy = rehab_for(ty, int(yr) if yr else None, pool, units, sqft=sqft, roof_ok=_roof_ok)
        # ---- location
        lat, lon = num(P0.get('situsLatitude')), P0.get('situsLongitude')
        try: lon = float(lon) if lon is not None else None
        except Exception: lon = None
        util = None; gsrc = 'PropertyOnion'
        co_no = cono.get(cs) or DOR_CO_NO.get(cs)
        if nf and co_no:
            util = flwmi.get_by_parcel(co_no, nf.get('pid'))
            if util is not None and not util.get('_n'): util = None
            if args.fetch and util is None: fw_jobs.append(('p', co_no, nf.get('pid')))
        if not (lat and lon and 24 < lat < 31.2 and -88 < lon < -79.8):
            lat = lon = None
        # DOR parcel polygon (by parcel id) beats the PropertyOnion situs point: PO points sometimes sit on the neighbouring
        # lot (32727 Wolfs Trl -> 32739, 1305 Roosevelt -> 1313), which sent Maps/Street View/satellite to the wrong house.
        # Condos keep the PO point (the parcel polygon is the whole complex). Also fills items that had no coordinates.
        pc = util if (util and util.get('_lat')) else None
        if pc is None and co_no and x.get('parcel'):
            pvs = pid_variants(x.get('parcel'))
            q0 = nal.npid(x.get('parcel'))
            if re.fullmatch(r'\d{18}', q0 or '') and q0[4:6] + q0[2:4] + q0[0:2] + q0[6:] not in pvs:
                pvs.append(q0[4:6] + q0[2:4] + q0[0:2] + q0[6:])    # PO/appraiser order RRTTSS vs DOR SSTTRR (Lake 27-19-23 -> 23-19-27)
            for v in pvs:
                g = flwmi.get_by_parcel(co_no, v)
                if g and g.get('_lat'): pc = g; break
                if args.fetch and g is None: fw_jobs.append(('p', co_no, v))
        if pc is None and (lat is None or ty != 'Condo') and co_no and re.match(r'\s*[1-9]', st0 or ''):
            g = flwmi.get_by_addr(co_no, st0)
            if g and g.get('_lat'): pc = g
            if args.fetch and g is None: fw_jobs.append(('a', co_no, st0))
        if pc and (lat is None or ty != 'Condo'):
            lat, lon = round(pc['_lat'], 6), round(pc['_lon'], 6); gsrc = 'FDOH/DOR (centro da parcela)'
        if util is None and pc is not None and pc.get('_n'): util = pc      # same FLWMI record, matched by parcel id
        if util is None and lat and lon:
            util = flwmi.get(lat, lon)
            if util is not None and not util.get('_n'): util = None
            if util is not None: util['_pt'] = 1
            if args.fetch and util is None: fw_jobs.append(('g', lat, lon))
        if lat is None and re.match(r'\s*[1-9]', st0 or ''):
            # no parcel polygon: validated Census address point (approximate; map/satellite only, not used for utilities)
            cg = census_geo.get(st0, (nf or {}).get('city') or x.get('city') or '', zip5, fetch=args.fetch)
            if cg and cg.get('lat') and 24 < cg['lat'] < 31.2: lat, lon = cg['lat'], cg['lon']; gsrc = 'Censo EUA (endereço, aproximado)'
        gneed = None
        _gxids = []
        _gx_early = False
        if lat is None:
            # 17/11: sem ponto PO, sem polígono FLWMI e sem Censo -> centro da parcela pelo nº (FDOR Cadastral Centroids).
            # Usa o PARCEL_ID do rol DOR (formato com traços, que a FLWMI/npid não casavam) e o nº da lista.
            gids = [v for v in [(nf or {}).get('pid'), x.get('parcel')] + pid_variants(x.get('parcel')) if v and re.search(r'\d{4}', str(v))]
            # 17/12: outros formatos oficiais do mesmo nº de parcela / parcela única do rol DOR pelo endereço (geo_locate)
            try:
                _gx = geo_locate.candidates(cs, x.get('parcel'), (nf or {}).get('addr') or st0 or x.get('addr'), zip5)
            except Exception: _gx = []
            _gxids = []
            for _p, _lab in _gx:
                if _p not in gids: _gxids.append(_p); _GLAB[(str(co_no), parcel_geo.clean(_p).upper())] = _lab
            _gids_old = [v for v in gids if '*' not in str(v)]      # ids com '*' (Brevard) só passaram a ser achados com a correção de 17/12
            ll = parcel_geo.get(co_no, _gids_old) if co_no else None
            if not ll and co_no and len(_gids_old) < len(gids):
                # 17/12: candidato extra (geo_locate) já em cache -> coordenada nova só para mapa/satélite; dist/dap ficam como antes
                ll = parcel_geo.get(co_no, [v for v in gids if '*' in str(v)])
                if ll: _gx_early = True
            if ll:
                lat, lon = ll; gsrc = 'FDOR (centro da parcela, pelo nº)'
                for _p in gids:
                    if parcel_geo.get(co_no, [_p]) == ll and (str(co_no), parcel_geo.clean(_p).upper()) in _GLAB:
                        gsrc = _GLAB[(str(co_no), parcel_geo.clean(_p).upper())]; break
            else: gneed = (co_no, gids + _gxids, st0 if re.match(r'\s*[1-9]', st0 or '') else None, (nf or {}).get('city') or x.get('city') or '', zip5)
        if lat and lon and _gx_early:
            cc = COUNTY_LL.get(cs); dist = hav(ORLANDO, cc) if cc else None; dapprox = True
        elif lat and lon:
            dist = hav(ORLANDO, (lat, lon)); dapprox = False
        else:
            cc = COUNTY_LL.get(cs); dist = hav(ORLANDO, cc) if cc else None; dapprox = True
        # ---- PO auctions for same date
        same = [a for a in (P0.get('auctions') or []) if (a.get('auction_date') or '').startswith(d_iso)]
        plaint_raw = ' '.join(str(a.get('auction_plaintiffs') or '') for a in same) + ' ' + str((x.get('inperson') or {}).get('plaintiff') or '') + ' ' + str(x.get('plaint') or x.get('plaintiff') or '')
        defend = ' '.join(str(a.get('auction_defend') or '') for a in same)
        status = [a.get('auction_status') for a in same]
        # ---- flags
        flags, notes = [], []
        if cf_note: notes.append(cf_note)
        ml = it.get('mlot')
        if ml:
            flags.append('mlot')
            notes.append(f"Processo com vários lotes ({ml['n']}): o julgamento {_usd(ml['fj']) if ml.get('fj') else '—'} vale para o processo inteiro "
                         f"({'; '.join(ml['lots'][:4])}), não para este lote sozinho.")
        occ_v = str(dictval(P0.get('ownerOccupied')) or '').lower()
        owner = (P0.get('ownerNAME1FULL') or (nf or {}).get('own') or (o or {}).get('owner') or (lk or {}).get('owner') or (poe.get('owner') if poe else None) or x.get('owner') or '').strip()
        owner2 = P0.get('ownerNAME2FULL') or ''
        mail = norm_street(P0.get('mailingFullStreetAddress') or (nf or {}).get('oa')); situs = norm_street(P0.get('situsFullStreetAddress') or (nf or {}).get('addr'))
        homestead = P0.get('homesteadInd') is True or bool((nf or {}).get('hm'))
        occupied = occ_v in ('yes', 'owner occupied') or homestead or (bool(mail) and mail == situs)
        absentee = occ_v == 'absentee' or (bool(mail) and bool(situs) and mail != situs)
        if poe.get('owner_occ'): occupied, absentee = True, False
        if poe.get('vacant') and not land: occupied, absentee = False, False
        if land: occupied = absentee = False
        if est_v and val and not land: flags.append('estv')
        if occupied: flags.append('occ')
        if DECEASED_RE.search(owner + ' ' + owner2) or (src == 'FC' and re.search(r'DECEASED|ESTATE OF|UNKNOWN HEIRS', defend, re.I)): flags.append('dec')
        usps_vac = P0.get('usps_vacancy') == 'Y' or str(dictval(P0.get('vacantFlag')) or '').upper() in ('Y', 'YES') or bool(poe.get('vacant'))
        if absentee and not occupied and not land and not usps_vac: flags.append('ten')
        if src == 'FC' and CODE_RE.search(defend): flags.append('code')
        hoa_pl = bool(src == 'FC' and is_hoa_plaintiff(plaint_raw))
        m1 = num(P0.get('mtg1LoanAmt')); m1d = (P0.get('mtg1RecordingDate') or '')[:4]
        mtg_surv = False
        if src == 'FC':
            if it.get('avoid'): mtg_surv = True
            elif hoa_pl and (m1 or 0) > 0: mtg_surv = True
            elif m1 and ref and m1d and m1d >= '2012' and m1 > 1.3 * ref:
                lender_tok = set(re.findall(r'[A-Z]{4,}', (P0.get('mtg1Lender') or '').upper())) - {'BANK', 'MORTGAGE', 'NATIONAL', 'ASSOCIATION', 'TRUST', 'FINANCIAL', 'LOAN', 'CORP', 'CORPORATION', 'COMPANY', 'SERVICES', 'HOME', 'FUNDING'}
                if not (lender_tok & set(re.findall(r'[A-Z]{4,}', plaint_raw.upper()))): mtg_surv = True
            if mtg_surv: flags.append('mtg')
            if hoa_pl: flags.append('hoa')
            if ref and val and ref < 0.5 * val: flags.append('jr')
            # 01/12 (Fernando, item 14): dívida bem menor que o valor (julgamento < 60% do valor estimado) -> devedor tem equity
            # para pedir falência/acordo na véspera (3833 Villamore, 30/11) -> 'conferir na véspera'. Só aviso: não muda conta nem veredito.
            # (calculado no fim do item, com o valor FINAL – ver 'bkchk' abaixo)
        if 'hoa' not in flags and ty in ('Condo', 'Townhouse'): flags.append('hoa')
        # Florida: on HOMESTEAD property the tax-deed opening bid must include 1/2 of the assessed value (s. 197.502(6)(c));
        # RealAuction previews often show only the certificate amount until the clerk updates it.
        if src == 'TD' and homestead and ref and (av or jv) and ref < 0.5 * (av or jv) and not x.get('cver'):
            flags.append('hmob')
        if subst: flags.append('subst')
        ipx = x.get('inperson')
        if ipx:
            flags.append('ipres')
            if src == 'FC' and ipx.get('ptype') == 'hoa' and 'mtg' not in flags: flags.append('mtg')   # HOA/condo plaintiff: 1st mortgage survives
        # Surviving-lien estimate (PropertyOnion + plaintiff heuristics). Deducts the ESTIMATED CURRENT BALANCE of the 1st
        # mortgage (original amount amortised over 30 years from its recording date); without a date, the original amount.
        # 'Judgment < 50% of value' alone no longer implies a surviving 1st (old, mostly paid loans look the same): it stays a warning.
        surv_amt = None; surv_why = None; surv_orig = None
        olA_v = num(P0.get('totalOpenLienAmt')) or (num(poe.get('liens_amt')) if poe else None)
        m1_bal, m1_how = mtg_balance(m1, P0.get('mtg1RecordingDate'), today)
        if src == 'FC':
            if hoa_pl and (m1 or olA_v):
                surv_amt = m1_bal if m1 else olA_v; surv_orig = m1 if m1 else None
                surv_why = 'Execução de HOA/condomínio: a 1ª hipoteca (ou liens PO) provavelmente SOBREVIVE ao leilão. ' + (m1_how if m1 else 'Valor: liens em aberto do PropertyOnion.')
                if 'mtg' not in flags: flags.append('mtg')
                if 'surv' not in flags: flags.append('surv')
            elif mtg_surv and m1:
                surv_amt = m1_bal; surv_orig = m1
                surv_why = 'Indício de execução júnior: 1ª hipoteca recente (PO) maior que o julgamento e autor ≠ credor da 1ª. ' + m1_how
                if 'surv' not in flags: flags.append('surv')
        elif src == 'TD':
            if CODE_RE.search(defend or '') or (olA_v and not m1 and 'code' in flags):
                surv_why = 'Tax deed: hipotecas privadas costumam ser extintas, mas liens municipais/code enforcement podem sobreviver – confirmar title search.'
                if 'surv' not in flags: flags.append('surv')
                surv_amt = None
        # ---- 01/12 (Fernando, item 1): execução de HOA ou de 2ª hipoteca -> a 1ª hipoteca SOBREVIVE e sai do lance máx.
        # Evidência: processo aberto (firstMtg false / ação da associação / autor associação) ou vara do condado (CC).
        # Valor: saldo lido no processo (firstMtgAmt, oficial) > saldo estimado da 1ª do PropertyOnion (amortizado) > desconhecido
        # (selo 'survUnk', sem inventar número). Processo dizendo que a executada É a 1ª (banco autor) desliga a heurística do PO.
        surv_src = None
        if src == 'FC':
            jr_ev = junior_evidence(cf0, x.get('case'), plaint_raw)
            if jr_ev:
                fm_amt = num((cf0 or {}).get('firstMtgAmt'))
                if fm_amt and fm_amt > 0:
                    surv_amt = fm_amt; surv_orig = None; surv_src = 'processo'
                    surv_why = (f"{jr_ev}: a 1ª hipoteca SOBREVIVE e fica com o arrematante. Saldo lido no processo {_usd(fm_amt)}"
                                + (f" em {cf0.get('firstMtgAmtDate')}" if cf0.get('firstMtgAmtDate') else '') + (f" ({cf0.get('firstMtgAmtSrc')})" if cf0.get('firstMtgAmtSrc') else '') + '.')
                elif m1:
                    if surv_amt is None or not surv_why or not surv_why.startswith('Execução de HOA'):
                        surv_amt = m1_bal; surv_orig = m1
                    surv_src = 'po'
                    surv_why = f"{jr_ev}: a 1ª hipoteca SOBREVIVE e fica com o arrematante. " + m1_how
                elif surv_amt and hoa_pl:
                    surv_src = 'po'
                else:
                    surv_amt = None; surv_orig = None; surv_src = 'desconhecido'
                    surv_why = f"{jr_ev}: a 1ª hipoteca SOBREVIVE, mas o saldo não está na base (sem PropertyOnion e sem valor no processo) – o lance máx. NÃO desconta; conferir no title search / processo."
                    if 'survUnk' not in flags: flags.append('survUnk')
                for f_ in ('mtg', 'surv'):
                    if f_ not in flags: flags.append(f_)
            elif cf0 and cf0.get('opened') and cf0.get('firstMtg') is True and not hoa_pl and 'surv' in flags and not it.get('avoid'):
                # processo confirma que a hipoteca executada é a 1ª: a heurística do PO (1ª recente > 1,3× julgamento) não vale
                flags[:] = [f_ for f_ in flags if f_ not in ('surv', 'mtg')]
                notes.append(f"Processo: a hipoteca executada é a 1ª – reserva de 'hipoteca sobrevive' do PropertyOnion ({_usd(surv_amt) if surv_amt else '—'}) retirada.")
                surv_amt = surv_orig = surv_why = None
        fz = (P0.get('fema_flood_zone') or '').upper().strip()
        if fz and re.match(r'^(A|V)', fz): flags.append('flood')
        if occupied and ref and val and ref < (0.10 if src == 'TD' else 0.25) * val: flags.append('red')
        if not has_po and not nf and not poe: flags.append('unv')
        if any(s and s.lower().startswith('cancel') for s in status): flags.append('cxl')
        if nobid: flags.append('nobid'); notes.append('Sem julgamento/lance inicial (fonte PropertyOnion export) – ROI no preço esperado do condado quando houver histórico.')
        if usps_vac and not land: flags.append('vac')
        if junk: flags.append('junk')
        if homestead and src == 'TD': flags.append('hmtd')
        if it.get('avoid'): flags.insert(0, 'avoid'); notes.insert(0, AVOID[it['avoid']])
        if d_iso == today: notes.insert(0, 'Leilão HOJE – provavelmente já encerrado; confirme no site.')
        # ---- photos (remote URLs, lazy-loaded; nothing embedded)
        imgs = []
        for k in ('images', 'manual_img', 'prop_cntypicurl', 'googlestreet_pic', 'googlemap_pic', 'prop_hudpicurl', 'wholesaler_pic1', 'wholesaler_pic2', 'wholesaler_pic3'):
            v = P0.get(k)
            for u in (v if isinstance(v, list) else [v]):
                if isinstance(u, str) and u.startswith('http') and u not in imgs and not re.search(r'maps\.googleapis\.com', u): imgs.append(u)
        if x.get('img'): imgs.insert(0, x['img'])
        # ---- links
        po_url = f'https://propertyonion.com/property_search/properties/{slug}/{pid}' if (pid and slug) else None
        if not po_url and poe.get('po_url'): po_url = poe['po_url']
        pa = P0.get('prop_appraiserlink') or x.get('plink') or (poe.get('appraiser') if poe else None)
        if pa and ('key=&' in pa or pa.endswith('/parcel/') or 'MULTIPLE' in pa): pa = None
        if x['addr'].startswith('Parcela ') and nf and nf.get('addr') and re.match(r'\s*\d', nf['addr']) and 'UNASSIGNED' not in nf['addr'].upper():
            x['addr'] = f"{nf['addr'].strip()}, {(nf.get('city') or '').strip().title()}, FL {nf.get('zip') or ''}".replace(' ,', ',').strip()
            x['addr_src'] = 'Endereço do cadastro DOR (NAL) — a lista do leilão só traz a parcela'
        # display address must match the parcel: when DOR (matched BY PARCEL) has a numbered situs that disagrees with the
        # auction list (glued house number '409742ND SQ', missing SW/NE quadrant, missing unit, placeholder '0 ...'), show DOR's.
        if nf and nf.get('how') == 'parcela' and nf.get('addr') and re.match(r'\s*[1-9]', nf['addr']) and 'UNASSIGNED' not in nf['addr'].upper() and not x.get('addr_src'):
            def _tk(v):
                v = re.sub(r'(\d+)(ST|ND|RD|TH)\b', r'\1', v.upper())
                return [ADDR_SUF.get(t, t) for t in re.findall(r'[A-Z0-9]+', v)]
            na = re.sub(r'\s+', ' ', nf['addr']).strip(); tn = _tk(na); ta = _tk(x['addr'])
            if not (ta and tn[0] == ta[0] and all(t in ta for t in tn[1:])):
                tail = re.search(r'\b([A-Z][A-Z .]+),?\s*(?:FL-?\s*)?(3\d{4})', x['addr'].upper()[len(street_of(x)):] or '')
                city = (nf.get('city') or (tail.group(1) if tail else '') or '').strip().title(); z = nf.get('zip') or (tail.group(2) if tail else '')
                x['addr0'] = x['addr']; x['addr'] = f"{na}, {city}, FL {z}".replace(' ,', ',').replace(', ,', ',').strip()
                x['addr_src'] = 'Endereço do cadastro DOR pela parcela (a lista do leilão trazia: ' + x['addr0'][:60] + ')'
        addr = re.sub(r',\s*FL-?\s*', ', FL ', x['addr']).replace(' ,', ',').strip()
        def plist(sv):
            try:
                v = ast.literal_eval(sv) if sv.strip().startswith('[') else [sv]
                return ', '.join(str(i).strip() for i in v if str(i).strip())
            except Exception: return sv.strip()
        plaintiff = ' | '.join(plist(str(a.get('auction_plaintiffs'))) for a in same if a.get('auction_plaintiffs')) or (x.get('inperson') or {}).get('plaintiff') or x.get('plaint') or x.get('plaintiff') or ((cf0 or {}).get('plaintiff') if isinstance(cf0, dict) else None) or None
        hist = sorted([dict(d=(a.get('auction_date') or '')[:10], t=a.get('listing_type'), s=a.get('auction_status'),
                            b=num(a.get('auction_openingbid')) or num(a.get('auction_fj')))
                       for a in (P0.get('auctions') or []) if (a.get('auction_date') or '')[:10] and not (a.get('auction_date') or '').startswith(d_iso)],
                      key=lambda h: h['d'], reverse=True)
        # 16/11 PROPOSTA 9: data do julgamento ~ 1ª data de leilão deste processo − 30 dias (até abrir o processo); autor normalizado
        ck = plaintiff_hist.case_key(x.get('case')) if src == 'FC' else None
        # só datas do MESMO processo com o MESMO julgamento (±1%): julgamento alterado (amended) já traz os juros anteriores
        dts = [d_iso] + [(a.get('auction_date') or '')[:10] for a in (P0.get('auctions') or []) if ck and plaintiff_hist.case_key(a.get('auction_caseno')) == ck
                         and ref and num(a.get('auction_fj')) and abs(num(a.get('auction_fj')) - ref) <= 0.01 * ref]
        fjd = None
        if src == 'FC' and ref:
            try: fjd = (dt.date.fromisoformat(min(d for d in dts if d)) - dt.timedelta(days=30)).isoformat()
            except Exception: fjd = None
        pk = plaintiff_hist.norm_plaintiff(plaintiff) if src == 'FC' else None
        # PO Auction Equity: POV − equity = julgamento implícito. Só quando NÃO há julgamento oficial; só piora a avaliação.
        fj_po = None
        if src == 'FC' and not ref and poe.get('pov') and poe.get('equity') is not None:
            fj_po = round(num(poe['pov']) - num(poe['equity']))
            if not fj_po or fj_po <= 0: fj_po = None
        # Fernando t318u: processo do foreclosure. Manual (aberto à mão) substitui estimativas; senão "processo não aberto" + pistas das listas públicas
        cf = cf_why = cf_p = None
        if src == 'FC':
            cf = cf0
            if cf and cf.get('opened'):
                if num(cf.get('fjAmount')): fj_po = None
                if cf.get('fjDate'): fjd = cf['fjDate']
            elif cf and (cf.get('problem') or cf.get('checkFirstMtg')):
                cf = {k: cf[k] for k in ('problem', 'checkFirstMtg') if cf.get(k)}
                cf_why = CLERK_BLOCK.get(cs, 'clerk não sondado – abrir à mão')
            else:
                cf = None; cf_why = CLERK_BLOCK.get(cs, 'clerk não sondado – abrir à mão')
            dtxt = defend + ' ' + str((x.get('inperson') or {}).get('defendant') or '')
            fed = sorted({m.group(0).upper() for m in FED_RE.finditer(dtxt)}); hoa = bool(HOA_RE.search(dtxt)); cred = bool(CRED_RE.search(dtxt))
            if dtxt.strip(): cf_p = dict(d=dtxt.strip()[:240], fed=fed or None, hoa=hoa or None, cred=cred or None)
        # histórico das conferências: valor publicado (opening bid / julgamento / lance máx. do autor) por data da leitura do RealAuction
        pubv = num(x.get('pmax')) if src == 'FC' and x.get('pmax') not in (None, 'Hidden') else ref
        bh = bidh.setdefault(key, [])
        if pubv and x.get('scan') and (not bh or bh[-1][0] < x['scan']):
            bh.append([x['scan'], pubv]); del bh[:-12]
        city = dictval(P0.get('situsCity')) or (nf or {}).get('city')
        tdy = num(P0.get('taxDeliquentYear')); tdy = int(tdy) if tdy and 1990 < tdy <= int(today[:4]) else None
        lsp = num(P0.get('currentSalesPrice')); lsd = (P0.get('currentSaleRecordingDate') or '')[:10] or None
        if not lsp and nf and nf.get('s1') and nf['s1'][0] and nf['s1'][1]:
            lsp = nf['s1'][0]; lsd = f"{nf['s1'][1]}-{(nf['s1'][2] or 1):02d}"
        taxamt = num(P0.get('taxAmt')); taxamt = taxamt if taxamt and taxamt > 10 else None
        front = num(P0.get('lotSizeFrontageFeet')); front = front if front and front > 5 else None
        sewer = dictval(P0.get('sewerCode'))
        # ---- expected auction price from county history (3rd-party sales, sold / assessed value)
        # 02/11 (aprovado Fernando): índice por condado × lote/construído com ≥ 10 vendas; senão Flórida × lote/construído com ≥ 10; senão sem preço histórico
        kk = 'L' if land else 'B'
        st_c = ares.get(cs + '|' + src + '|' + kk) if src in ('TD', 'FC') else None
        st_s = ares.get('*|' + src + '|' + kk) if src in ('TD', 'FC') else None
        # PROPOSTA 49(a) (aprovada 15/12): TD de casa usa histórico do próprio condado com ≥ 5 resultados; < 5 marca lowHist ("pouco histórico")
        min_c = 5 if (src == 'TD' and not land) else 10
        rs = st_c if (st_c and st_c.get('nrav', 0) >= min_c) else (st_s if (st_s and st_s.get('nrav', 0) >= 10) else None)
        st_cc = ares.get(cs + '|' + src) if src in ('TD', 'FC') else None
        xpweak = not (st_cc and st_cc.get('nrav', 0) >= 5)
        td_low_hist = bool(src == 'TD' and not land and not (st_c and st_c.get('nrav', 0) >= 5))
        xp = None
        if rs and rs.get('rav_med') and av:
            xp = dict(v=round(max(ref or 0, rs['rav_med'] * av)), va=round(rs['rav_med'] * av), r=rs['rav_med'], n=rs['nrav'], lvl='condado' if rs is st_c else 'estado', weak=xpweak, lowHist=td_low_hist or None, kk=kk,
                      lo=round(max(ref or 0, (rs.get('rav_p25') or rs['rav_med']) * av)), hi=round(max(ref or 0, (rs.get('rav_p75') or rs['rav_med']) * av)))
        # foreclosures: 3rd parties often win BELOW the judgment (the bank accepts less) -> sold/judgment ratio
        rj = None
        if src == 'FC':
            rj_c = st_cc if (st_cc and st_cc.get('nrref', 0) >= 5 and st_cc.get('rref_med')) else None
            st_ss = ares.get('*|' + src)
            rj_s = rj_c or (st_ss if (st_ss and st_ss.get('rref_med')) else None)
            if rj_s: rj = dict(r=rj_s['rref_med'], n=rj_s.get('nrref'), lvl='condado' if rj_s is rj_c else 'estado')
        zm = mk.get(zip5) if zip5 else None
        dom = None
        if zm and zm.get('rf') and zm['rf'][-1].get('dom') is not None and (zm['rf'][-1].get('sold') or 0) >= 3: dom = zm['rf'][-1]['dom']
        zori = (zm or {}).get('zr')
        rent = num(P0.get('estimatedRentalValue')); rsrc = 'PropertyOnion' if rent else None
        if not rent and poe.get('pov_rent'): rent = num(poe.get('pov_rent')); rsrc = 'PropertyOnion (export)'
        if not rent and zori and not land and ty != 'Comercial': rent = zori; rsrc = 'Zillow ZORI (mediana do ZIP)'
        first = seen.get(key) or ('0000-00-00' if baseline else today)
        seen[key] = first
        rec = dict(
            id=key, t=src, ty=ty, tsrc=tsrc, uc=uc, ucd=DOR_DESC.get(uc) if uc else None, co=county_name(cs), cs=cs,
            date=d_iso, time=et_time(c) if c else (x.get('time') or (x.get('inperson') or {}).get('time')), addr=addr, owner=owner or None, case=x.get('case'), parcel=x.get('parcel'),
            ref=ref, av=av, mkt=mkt or ocpa_mkt or lake_mv, jv=jv, avm=avm, avmLo=num(P0.get('vlowValue')), avmHi=num(P0.get('vhighValue')),
            rent=rent, rsrc=rsrc, val=round(val) if val else None, vsrc=vsrc,
            pov=round(pov) if pov else None, povConf=int(pov_conf) if pov_conf else None,
            povAsArv=pov_as_arv or None, clv=num(poe.get('clv')) if poe else None,
            prevSale=poe.get('prev_sale_type') if poe else None,
            mlot=it.get('mlot') or None, nobid=nobid or None, poeHow=(poe.get('how') if poe else None),
            survAmt=round(surv_amt) if surv_amt else None, survWhy=surv_why, survOrig=round(surv_orig) if surv_orig else None,
            rj=rj, jv85=round(jv85) if jv85 else None,
            survDeduct=True if (surv_amt and src == 'FC' and (hoa_pl or surv_src in ('processo', 'po'))) else None, survSrc=surv_src,
            beds=beds, baths=baths, sqft=sqft, sqftSrc=sqft_src, sqftTot=sqft_tot, yr=int(yr) if yr else None, ac=round(acres, 3) if acres else None,
            zon=P0.get('zoning') or None, subst=subst, fz=fz or None, lat=lat, lon=lon, gsrc=gsrc if lat else None,
            dist=round(dist) if dist is not None else None, dap=dapprox, rep=repairs, repw=rwhy,
            fl=flags, note=' '.join(notes[:3]) or None, links=dict(auc=x.get('detail'), po=po_url, pa=pa, list=x.get('url')),
            imgs=imgs[:8], zip=zip5, city=str(city).title() if city else None, plaint=plaintiff, hist=hist[:8], tdy=tdy, lsp=lsp, lsd=lsd,
            m1=m1, m1d=(P0.get('mtg1RecordingDate') or '')[:10] or None, m1l=P0.get('mtg1Lender') or None,
            m2=num(P0.get('mtg2LoanAmt')), m2d=(P0.get('mtg2RecordingDate') or '')[:10] or None,
            olA=num(P0.get('totalOpenLienAmt')) or num(poe.get('liens_amt')),
            olN=num(P0.get('totalOpenLienNbr')) or num(poe.get('liens_n')),
            olSrc=('PropertyOnion' if (num(P0.get('totalOpenLienAmt')) or num(poe.get('liens_amt'))) else None),
            hoaPl=hoa_pl, hm=homestead,
            pool=pool, eyb=int(num(P0.get('effectiveYearBuilt'))) if num(P0.get('effectiveYearBuilt')) and num(P0.get('effectiveYearBuilt')) > 1800 else None,
            hasPO=has_po, nalm=(nf or {}).get('how'), tax=taxamt, front=front, sewer=sewer, units=units,
            util=({k: util.get(k) for k in ('WW', 'WW_UPD', 'WW_SRC_TYP', 'DW', 'DW_UPD', 'DW_SRC_TYP', 'PARCELNO', 'LANDUSE', 'BLT_STATUS', 'GIS_ACRE')} | {'pt': util.get('_pt', 0)}) if util else None,
            comps=cp, xp=xp, lc=lce or None, zw=zw, ns=nsal, arvSrc=arv_src, dom=dom, desc=x.get('desc'),
            plat=('Presencial' if x.get('inperson') else 'PropertyOnion' if it.get('po_only') else x.get('platform')),
            ip=x.get('inperson'), addrSrc=x.get('addr_src'), addr0=x.get('addr0'), scan=x.get('scan'), cver=x.get('cver'),
            pmax=x.get('pmax') if x.get('pmax') not in (None, 'Hidden') else None,
            pmaxH=(src == 'FC' and x.get('pmax') == 'Hidden') or None, fjd=fjd, pk=pk, bd=(bankbid_log.day_read(BBH, x.get('aid'), today) if src == 'FC' and BBH else None), fjPO=fj_po, cf=cf, cfWhy=cf_why, cfP=cf_p, bh=([e for i, e in enumerate(bh) if i == 0 or abs(e[1] - bh[i - 1][1]) > 0.5][-6:] if bh else None), bhl=(bh[-1][0] if bh else ((x.get('pmaxAt') or '')[:10] or x.get('scan'))), bhn=(len(bh) if bh else None),
            new=first == today, first=first if first != '0000-00-00' else None, muni=dictval(P0.get('municipality')),
        )
        # ---- type conflict: DOR says vacant land, other sources say something is built there
        if land:
            why = []
            if util and str(util.get('BLT_STATUS') or '').upper() == 'BLT': why.append('FDOH (inventário de água/esgoto) marca a parcela como CONSTRUÍDA (BLT)' + (f", esgoto: {util.get('WW')}" if util.get('WW') else ''))
            eyb_v = num(P0.get('effectiveYearBuilt'))
            if eyb_v and eyb_v > 1800: why.append(f'PropertyOnion: ano efetivo de construção {int(eyb_v)}')
            if raw_yr and raw_yr > 1800: why.append(f'ano de construção informado: {int(raw_yr)}')
            if raw_sqft and raw_sqft > 200: why.append(f'área construída informada: {int(raw_sqft)} sqft')
            if re.search(r'\b(HOMES?|BUILDERS?|CONSTRUCTION|CONTRACTING|HOMEBUILDERS?)\b', (owner or '').upper()): why.append(f'dono é construtora: {owner}')
            _ctext = ' '.join(str(v or '') for v in (x.get('desc'), P0.get('propertyDescription'), (poe or {}).get('prop_type'), (poe or {}).get('notes')))
            if re.search(r'under\s+construction|em\s+constru|new\s+construction', _ctext, re.I): why.append('anúncio/descrição indica imóvel em construção')
            if why:
                rec['tconf'] = [f"DOR: código de uso {uc or '—'} ({DOR_DESC.get(uc, 'terreno') if uc else 'terreno'}) → classificado como {ty}"] + why
                rec['fl'] = list(rec.get('fl') or []) + ['tconf', 'ucstr']
                if lce and lce.get('used'):      # lot-only comps are not reliable when there may be a house on it
                    rec['val'] = lce.get('prev'); rec['vsrc'] = lce.get('vsrc0'); rec['comps'] = lce.get('cp0')
                    lce['used'] = False; lce['why'] = 'conflito de tipo: comps de lote não usados'
        if lce: lce.pop('cp0', None); lce.pop('vsrc0', None)
        # ---- land supply (oversupplied subdivisions sell slowly and under closed-sale medians)
        if land and lce and not rec.get('tconf') and rec.get('val') and (cs, nal.npid(x.get('parcel') or '')) not in manual_v:
            sub_nm = ((lce.get('ctx') or {}).get('sub') or '').upper()
            msub = msubs.get((cs, sub_nm))
            rpid = (nf or {}).get('pid')
            if rpid:
                if not hasattr(build_items, '_rad'): build_items._rad = radius.load(); build_items._radq = []
                re5 = build_items._rad.get(f'{cs}|{rpid}')
                aw = '%04d-%02d' % local_comps.anchor_ym(lcd.get(cs), today)
                if re5 and re5.get('found') and re5.get('win') == aw: lce.setdefault('ctx', {})['r05'] = re5   # same sales window as the roll
                else: build_items._radq.append((cs, rpid))
            nv, sup = supply_adjust(lce, rec['val'], msub)
            if sup: rec['sup'] = sup
            if nv:
                sup['prev'] = rec['val']; rec['val'] = nv; rec['holdM'] = sup['months']
                rec['vsrc'] = (f"oferta {sup['sev']} na subdivisão ({sup['pct']}% construída, {sup['nVac']:,} lotes vagos, {sup['s12']} vendas de lote em 12 meses ≈ {sup['mos'] if sup['mos'] is not None else '∞'} meses de estoque): "
                               f"{'mediana dos comps locais (ajustada no tempo)' if lce.get('lvl') else 'valor'} {_usd(sup['base'])} × {sup['disc']:.2f}"
                               + (f"; anúncios a partir de {_usd(sup['ask'])}, {sup['dom']}+ dias no mercado" if sup.get('ask') else '')
                               + f" = {_usd(nv)}; posse {sup['months']} meses")
                rec['fl'] = list(rec.get('fl') or []) + (['supH'] if sup['sev'] == 'alta' else ['supM'])
            if sup and sup.get('rate') is not None and sup['rate'] < 0.03 and sup['nVac'] > 100 and sup['pct'] <= 80:
                rec['fl'] = list(rec.get('fl') or []) + ['absL']
        # ---- loteamento de papel: absorção < 3%/ano E mediana de lote < US$ 15 mil, salvo ≥ 5 compras de construtora na subdivisão
        if land and lce and lce.get('ctx'):
            ab_ = lce['ctx'].get('abs') or {}; bs_ = ((lce['ctx'].get('bld') or {}).get('sub') or [0])[0]
            med_ = lce.get('est') if lce.get('lvl') else val
            if ab_.get('rLots') is not None and (ab_.get('nVac') or 0) >= 50 and ab_['rLots'] < 0.03 and med_ and med_ < 15000 and bs_ < 5:
                rec['paper'] = dict(rate=ab_['rLots'], med=round(med_), bld=bs_, nVac=ab_.get('nVac'), sub=lce['ctx'].get('sub'))
                rec['fl'] = list(rec.get('fl') or []) + ['paper']
        # ---- builders buying lots in this subdivision / ZIP (NAL: vacant-lot sales in 12 months to builder-owned companies)
        bx = ((lce or {}).get('ctx') or {}).get('bld') if land else None
        if bx and not rec.get('tconf'):
            bsub = (bx.get('sub') or [0, 0, []]); bzip = (bx.get('zip') or [0, 0, []])
            if bsub[0] >= 5:                       # selo pela contagem DA SUBDIVISÃO (o ZIP acendia até em Sunny Hills)
                n_, where = bsub[0], 'subdivisão'
                rec['bld'] = dict(n=n_, where=where, sub=bsub, zip=bzip, zk=bx.get('zk'))
                rec['fl'] = list(rec.get('fl') or []) + ['bldA']
                sup = rec.get('sup')
                if (cs, nal.npid(x.get('parcel') or '')) not in manual_v:
                    if sup and sup.get('disc'):        # builders absorb lots: soften the oversupply discount and holding
                        sup['discB'] = min(1.0, sup['disc'] + 0.10); sup['monthsB'] = max(3, sup['months'] - 3, sup.get('domFloor') or 0)
                        nv = round(sup['base'] * sup['discB'])
                        if sup.get('ask'): nv = min(nv, round(sup['ask']))
                        rec['val'] = nv; rec['holdM'] = sup['monthsB']
                        rec['vsrc'] += f" · construtoras ativas ({n_} compras de lote em 12 meses na {where}): fator {sup['discB']:.2f} e posse {sup['monthsB']} meses → {_usd(nv)}"
                    else:
                        rec['holdM'] = 2
                        if lce and lce.get('used') and rec.get('val'):
                            rec['val'] = round(rec['val'] * 1.05)
                            rec['vsrc'] += f" · +5% e posse de 2 meses: construtoras ativas ({n_} compras de lote em 12 meses na {where})"
                        else: rec['vsrc'] = (rec.get('vsrc') or '') + f" · posse de 2 meses: construtoras ativas ({n_} compras de lote em 12 meses na {where})"
        man = manual.get((cs, nal.npid(x.get('parcel') or '')))
        if man and man.get('titleOk') is True:
            rec['tok'] = dict(date=man.get('titleDate') or man.get('date'), by=man.get('titleBy'), notes=man.get('titleNotes'))   # PROPOSTA 8: título conferido à mão
        elif (rec.get('cf') or {}).get('titleOk') is True:   # PROPOSTA 13: titleOk vindo do processo aberto (data/cases_open.json)
            rec['tok'] = dict(date=rec['cf'].get('opened') if isinstance(rec['cf'].get('opened'), str) else None, by='processo aberto (cases_open.json)', notes=None)
        cfine = (man or {}).get('codeFine')
        if cfine:   # 16/11 PROPOSTA 4 (14/11): multa de Code Enforcement do condado – sobrevive ao tax deed; projetada até a data do leilão
            amt = num(cfine.get('amount')) or 0
            if cfine.get('daily') and cfine.get('since'):
                try: amt = max(amt, num(cfine['daily']) * (dt.date.fromisoformat(d_iso) - dt.date.fromisoformat(cfine['since'])).days + (num(cfine.get('base')) or 0))
                except Exception: pass
            if amt > 0:
                rec['ce'] = dict(case=cfine.get('case'), daily=cfine.get('daily'), since=cfine.get('since'), orders=cfine.get('orders'), src=cfine.get('src'), amt=round(amt), asOf=d_iso)
        if man and man.get('mid') is not None:
            m = {k: man.get(k) for k in ('low', 'mid', 'high', 'ceiling', 'pass', 'date', 'sources', 'notes', 'holdYr', 'qt', 'legal')}
            m['prev'] = rec.get('val'); rec['man'] = m
            rec['addr0'] = rec['addr']; rec['addr'] = man.get('addr') or rec['addr']
            rec['val'] = man['mid']; rec['povAsArv'] = None
            rec['vsrc'] = f"Avaliação manual ({man.get('date')}; fontes: {'; '.join(man.get('sources') or [])}) — faixa {_usd(man['low'])}–{_usd(man['high'])}"
        # 01/12 (PROPOSTA 23): resultado oficial deste leilão (FNC=UPDATE do results.py) e leilões anteriores do mesmo processo
        RI = getattr(load_results, '_idx', {}) or {}
        mine = [e for e in RI.get(('aid', cs, str(x.get('aid'))), []) if e['d'] == d_iso]
        if mine: rec['res'] = mine[-1]
        ckr = case_norm(cs, x.get('case')) if x.get('case') else None
        prev = sorted({(e['d'], e['st'], e['v'], e['to'], e['why']) for e in (RI.get(('case', ckr), []) if ckr else []) if e['d'] < d_iso}, reverse=True)[:4]
        if prev: rec['resPrev'] = [dict(d=a, st=b, v=c, to=d_ or None, why=w) for a, b, c, d_, w in prev]
        if src == 'FC' and rec.get('ref') and rec.get('val') and rec['ref'] < P['bkPct'] / 100 * rec['val'] and 'bkchk' not in (rec.get('fl') or []):
            rec['fl'] = list(rec.get('fl') or []) + ['bkchk']   # 01/12 item 14: com o valor final (manual/oferta/ajustes já aplicados)
        rec = {k: v for k, v in rec.items() if v not in (None, '', [], {})}
        rec.setdefault('fl', []); rec.setdefault('links', {})
        if nf and nf.get('pid') and rec.get('ty') in ('Lote', 'Terreno'): rec['_pid'] = nf['pid']
        if gneed: rec['_gneed'] = gneed
        if gneed and _gxids: rec['_gxids'] = list(_gxids)
        # ---- P57a / P57b / P38 (17/12): selos informativos (EXIBIÇÃO APENAS — não alteram conta, nota nem veredito)
        _rfl = list(rec.get('fl') or [])
        if rec.get('val') and rec.get('jv') and rec['jv'] > 0:
            _ratio = rec['val'] / rec['jv']
            if _ratio > 2.0 or _ratio < 0.6:
                rec['valJvRatio'] = round(_ratio, 2)
                if 'valmis' not in _rfl: _rfl.append('valmis')
                if land and _ratio > 2.0 and 'lotsusp' not in _rfl: _rfl.append('lotsusp')
        if src == 'FC':
            _MORT_RE = re.compile(
                r'\b(BANK|MORTGAGE|LOAN|SERVIC|TRUST|CREDIT UNION|FINANCIAL|FUNDING|LENDING|FANNIE|FREDDIE|'
                r'FEDERAL NATIONAL|FEDERAL HOME|HUD|HOUSING|SECRETARY OF|VETERANS|WELLS FARGO|CHASE|CITIMORTGAGE|'
                r'NATIONSTAR|PENNYMAC|LAKEVIEW|CARRINGTON|NEWREZ|SHELLPOINT|FREEDOM|ROCKET|MIDFIRST|PHH|'
                r'SELECT PORTFOLIO|SPECIALIZED|DEUTSCHE|HSBC|TRUIST|REGIONS|PNC|FIFTH THIRD|FLAGSTAR|GUILD|'
                r'LOANCARE|COOPER|CALIBER|OCWEN|FAY|RUSHMORE|SELENE|BAYVIEW|WILMINGTON|CAPITAL ONE|USAA|'
                r'SUNCOAST|VYSTAR|SPACE COAST|FAIRWINDS|AMERIS|SEACOAST|SYNOVUS|CENTENNIAL|SOUTHSTATE|'
                r'SANTANDER|CROSSCOUNTRY|MOVEMENT|CMG|UNITED WHOLESALE|PLANET HOME|ONITY|M&T|BMO|CITIBANK|'
                r'KEYBANK|CAPITAL|FINANCE|CREDIT|SAVINGS|NATIONAL ASSOC|MTG|EVERBANK|LOANDEPOT|CLICK N CLOSE|'
                r'GROUNDFLOOR|HABITAT FOR HUMANITY)\b', re.I
            )
            _pl_txt = (rec.get('plaint') or '').strip()
            _cf_prob = str((cf or {}).get('problem') or '') + ' ' + str((cf or {}).get('checkFirstMtg') or '')
            _lien_ev = bool(re.search(r'judgment\s+lien|lien\s+foreclosure|code\s+enforcement|mechanic|second\s+mortgage|junior\s+lien', _pl_txt + ' ' + _cf_prob + ' ' + str(x.get('desc') or ''), re.I))
            if hoa_pl or _lien_ev or (_pl_txt and not _MORT_RE.search(_pl_txt)):
                if 'non1st' not in _rfl: _rfl.append('non1st')
        # ---- Correções manuais de dados oficiais (property_facts_manual.json — P56, P57b, ce5fafb)
        if not hasattr(build_items, '_pfm'):
            _pfm_p = os.path.join(HERE, 'data', 'property_facts_manual.json')
            build_items._pfm = (json.load(open(_pfm_p, encoding='utf-8')).get('by_parcel') or {}) if os.path.exists(_pfm_p) else {}
        _pfm_k = f"{cs}|{nal.npid(rec.get('parcel') or '')}" if rec.get('parcel') else ''
        _pfm = build_items._pfm.get(_pfm_k)
        if _pfm:
            if 'pool' in _pfm: rec['pool'] = bool(_pfm['pool'])
            if _pfm.get('sqft'): rec['sqft'] = _pfm['sqft']
            if _pfm.get('sqftTot'): rec['sqftTot'] = _pfm['sqftTot']
            if _pfm.get('sqftSrc'): rec['sqftSrc'] = _pfm['sqftSrc']
            if _pfm.get('ty'): rec['ty'] = _pfm['ty']
            for _fl_a in (_pfm.get('fl_add') or []):
                if _fl_a not in _rfl: _rfl.append(_fl_a)
            if _pfm.get('note_add'):
                rec['note'] = ((rec.get('note') or '') + (' · ' if rec.get('note') else '') + _pfm['note_add']).strip()
        rec['fl'] = _rfl
        out.append(rec)
    geofill(out, args, today)
    # ---- ≈0.5 mi radius (FDOR cadastral) for lots the supply rule would discount; applied from the cache, refreshed incrementally
    rq = [k for k in getattr(build_items, '_radq', []) if any(r.get('cs') == k[0] and (r.get('sup') or {}).get('disc') for r in out if r.get('_pid') == k[1])]
    rst = radius.refresh(rq, offline=bool(getattr(args, 'no_clerk', False)) or os.environ.get('LEILOES_NO_CLERK', '').strip().lower() in ('1', 'true', 'yes', 'on'),
                         limit=int(os.environ.get('RADIUS_LIMIT', '700')), today=today,
                         anchors={c_: local_comps.anchor_ym(d_, today) for c_, d_ in lcd.items() if d_})
    print('raio 0,5 mi (pendentes p/ próximo build):', json.dumps(rst), flush=True)
    # validação leave-one-out (rol estadual): erro mediano do valor por comps, por condado
    ve = {}
    for c_, d_ in lcd.items():
        try:
            bt = local_comps.backtest(d_, lambda z: (mk.get(z) or {}).get('zh'), today)
            if bt: ve[c_] = bt
        except Exception as ex: print('backtest', c_, ex)
    build_items._valerr = ve
    print('backtest:', {k: (v.get('land') or {}).get('mae') for k, v in sorted(ve.items())}, flush=True)
    # ---- lots: wetland (USFWS NWI) and flood (FEMA NFHL) share of the PARCEL POLYGON (FDOR cadastral); cached, incremental
    geo_off = bool(getattr(args, 'no_clerk', False)) or os.environ.get('LEILOES_NO_CLERK', '').strip().lower() in ('1', 'true', 'yes', 'on')
    gkeys = sorted({(r['cs'], r['_pid']) for r in out if r.get('_pid')}, key=lambda k: min((r['date'] for r in out if r.get('_pid') == k[1]), default='9'))
    gst = geo_risk.refresh(gkeys, offline=geo_off, limit=int(os.environ.get('GEO_LIMIT', '600')))
    gc = geo_risk.load(); gl = dict(lots=0, poly=0, wet20=0, sfha=0)
    for r in out:
        pid = r.pop('_pid', None)
        if not pid: continue
        gl['lots'] += 1
        e = gc.get(f"{r['cs']}|{pid}")
        if not e or 'err' in e: continue
        if not e.get('poly'): r['geo'] = dict(poly=False, at=e.get('at')); continue
        gl['poly'] += 1
        r['geo'] = {k: e.get(k) for k in ('ac', 'wet', 'wetPct', 'fz', 'sfhaPct', 'fzErr', 'at')}
        if (e.get('wetPct') or 0) >= 10: gl['wet20'] += 1
        if (e.get('sfhaPct') or 0) >= 10: gl['sfha'] += 1
        if (e.get('wetPct') or 0) > 0: r['fl'].append('wet')
        if (e.get('sfhaPct') or 0) > 0: r['fl'].append('sfha')
    print('áreas úmidas/inundação (polígono):', json.dumps(dict(gst, **gl)), flush=True)
    build_items._geo = dict(gst, **gl)
    if args.fetch and fw_jobs:
        import requests
        from concurrent.futures import ThreadPoolExecutor
        print(f'FLWMI (água/esgoto): {len(fw_jobs)} consultas…', flush=True)
        def job(j):
            s = requests.Session(); s.headers['User-Agent'] = 'Mozilla/5.0 (X11; Linux x86_64) leiloes-florida dashboard (personal research)'
            if j[0] == 'p': flwmi.get_by_parcel(j[1], j[2], fetch=True, sess=s)
            elif j[0] == 'a': flwmi.get_by_addr(j[1], j[2], fetch=True, sess=s)
            else: flwmi.get(j[1], j[2], fetch=True, sess=s)
        with ThreadPoolExecutor(3) as ex: list(ex.map(job, fw_jobs))
        print('  (utilidades baixadas – rode o build de novo sem --fetch para incorporá-las, ou elas entram na próxima execução)', flush=True)
    json.dump(seen, open(os.path.join(CACHE, 'seen_v4.json'), 'w'))
    json.dump(bidh, open(os.path.join(CACHE, 'bid_checks.json'), 'w'))
    # ---- builders view: statewide top builders and top areas (subdivision / ZIP) with an approximate distance to Orlando
    btop, areas = {}, []
    zll, sll = {}, {}
    for r in out:
        if r.get('lat') and r.get('lon'):
            if r.get('zip'): zll.setdefault(r['zip'], []).append((r['lat'], r['lon']))
            sb = ((r.get('lc') or {}).get('ctx') or {}).get('sub')
            if sb: sll.setdefault((r['cs'], sb), []).append((r['lat'], r['lon']))
    med = lambda L: (statistics.median(a for a, _ in L), statistics.median(b for _, b in L))
    for c, d in lcd.items():
        if not d: continue
        for n, k in d.get('btop') or []:
            b = btop.setdefault(n, [0, set()]); b[0] += k; b[1].add(county_name(c))
        for key, v in (d.get('bld') or {}).items():
            if v[0] < 3 and v[1] < 10: continue
            kind, nm = key[0], key[2:]
            ll = (sll.get((c, nm)) if kind == 's' else zll.get(nm)); ap = False
            pt = med(ll) if ll else COUNTY_LL.get(c)
            if not ll: ap = True
            dist = round(hav(ORLANDO, pt)) if pt else None
            areas.append([('Subdivisão' if kind == 's' else 'ZIP'), nm.title() if kind == 's' else nm, county_name(c), v[0], v[1], [[a, b] for a, b in v[2][:3]], dist, ap])
    areas.sort(key=lambda a: (-a[3], -a[4]))
    build_items._bld = dict(top=sorted(([n, v[0], sorted(v[1])] for n, v in btop.items()), key=lambda t: -t[1])[:40], areas=areas[:400])
    # 17/12 (LEI-14): FC sem autor -> só o NOME do autor da PropertyOnion (cache, busca sem diferenciar maiúsculas),
    # depois de todos os cálculos e selos. Não traz pk, hoaPl, ônus, fotos nem outros dados da PO.
    _pl_fill = 0
    for r in out:
        if r.get('t') != 'FC' or r.get('plaint'): continue
        head = str(r.get('addr') or '').split(',')[0].strip()
        cands = [head]
        city = str(r.get('city') or '').strip()
        if city and head.upper().endswith(' ' + city.upper()): cands.append(head[:-(len(city) + 1)].strip())
        got = None
        for c in cands:
            if not re.match(r'\s*\d', c): continue
            try: got = po_fetch.plaintiff_only(c, [r['zip']] if r.get('zip') else [], r.get('date') or '', r.get('case'))
            except Exception: got = None
            if got: break
        if got:
            try:
                v = ast.literal_eval(got) if got.strip().startswith('[') else [got]
                got = ', '.join(str(i).strip() for i in v if str(i).strip())
            except Exception: got = got.strip()
            if got: r['plaint'] = got; _pl_fill += 1
    print('autor preenchido só com o nome (PropertyOnion, cache):', _pl_fill, flush=True)
    po_st = getattr(collect_items, '_po_stats', {}) or {}
    stats = dict(total=len(items), kept=len(out), nal=sum(1 for r in out if r.get('nalm')), po=sum(1 for r in out if r.get('hasPO')),
                 poExport=po_st, pov=sum(1 for r in out if r.get('pov')), povArv=sum(1 for r in out if r.get('povAsArv')),
                 poOnly=sum(1 for r in out if r.get('plat') == 'PropertyOnion'))
    return out, stats, dropped

def county_zip_mismatch(cs, zc, max_mi=110):
    """True when the address ZIP belongs to a county far from the auction county (e.g. Crestview/Okaloosa listed
    under Seminole). Border ZIPs of neighbouring counties are normal and kept (centroids < max_mi apart)."""
    norm = lambda c: re.sub(r'^saint', 'st', c or '')
    cs, zc = norm(cs), norm(zc)
    if not cs or not zc or cs == zc: return False
    a, b = COUNTY_LL.get(cs), COUNTY_LL.get(zc)
    return bool(a and b and hav(a, b) > max_mi)


def zip_county_map():
    """ZIP -> county slug from the Zillow files (CountyName column)."""
    out = {}
    for fn in ('zillow_zori_zip.csv', 'zillow_zhvi_zip.csv'):
        p = os.path.join(CACHE, 'market', fn)
        if not os.path.exists(p): continue
        with open(p, encoding='utf-8') as f:
            rd = csv.reader(f); h = next(rd)
            try: iz, ist, ic = h.index('RegionName'), h.index('State'), h.index('CountyName')
            except ValueError: continue
            for row in rd:
                if row[ist] != 'FL': continue
                out.setdefault(row[iz].zfill(5), re.sub(r'[^a-z]', '', row[ic].lower().replace(' county', '')))
    return out

# ----------------------------------------------------------------------------- ZIP market data (free public bulk files)
MKT = os.path.join(CACHE, 'market')
REDFIN_URL = 'https://redfin-public-data.s3.us-west-2.amazonaws.com/redfin_market_tracker/zip_code_market_tracker.tsv000.gz'
ZORI_URL = 'https://files.zillowstatic.com/research/public_csvs/zori/Zip_zori_uc_sfrcondomfr_sm_month.csv'
ZHVI_URL = 'https://files.zillowstatic.com/research/public_csvs/zhvi/Zip_zhvi_uc_sfrcondo_tier_0.33_0.67_sm_sa_month.csv'

def fetch_market():
    """Download Redfin Data Center ZIP tracker (~1.5 GB gz, streamed, FL rows kept) and Zillow ZHVI by ZIP."""
    import requests
    os.makedirs(MKT, exist_ok=True)
    with requests.get(REDFIN_URL, stream=True, timeout=120) as r, open(os.path.join(MKT, 'redfin_zip_fl.tsv'), 'w') as out:
        r.raise_for_status(); first = True
        for line in io.TextIOWrapper(gzip.GzipFile(fileobj=r.raw), encoding='utf-8'):
            if first or ('\tFL\t' in line or '\t"FL"\t' in line) and 'All Residential' in line: out.write(line)
            first = False
    with requests.get(ZHVI_URL, timeout=120) as r:
        open(os.path.join(MKT, 'zillow_zhvi_zip.csv'), 'wb').write(r.content)
    with requests.get(ZORI_URL, timeout=120) as r:
        open(os.path.join(MKT, 'zillow_zori_zip.csv'), 'wb').write(r.content)

def _f(v):
    try:
        v = float(str(v).replace('"', '')); return None if v != v else v
    except Exception: return None

def load_market():
    """Compact FL ZIP market dict {zip: {rf:{...}, zh:{...}}} (cached in cache/market/market_fl.json)."""
    comp = os.path.join(MKT, 'market_fl.json')
    rf_raw, zh_raw = os.path.join(MKT, 'redfin_zip_fl.tsv'), os.path.join(MKT, 'zillow_zhvi_zip.csv')
    zr_raw = os.path.join(MKT, 'zillow_zori_zip.csv')
    raws = [p for p in (rf_raw, zh_raw, zr_raw) if os.path.exists(p)]
    if os.path.exists(comp) and all(os.path.getmtime(comp) >= os.path.getmtime(p) for p in raws):
        return jload(comp, {})
    out, src = {}, {}
    if os.path.exists(rf_raw):
        series = {}
        with open(rf_raw, encoding='utf-8') as f:
            rd = csv.reader(f, delimiter='\t'); h = [c.strip('"').upper() for c in next(rd)]; ix = {k: i for i, k in enumerate(h)}
            for row in rd:
                g = lambda k: row[ix[k]].strip('"') if k in ix and ix[k] < len(row) else ''
                if g('PERIOD_DURATION') != '90' or g('PROPERTY_TYPE') != 'All Residential' or g('IS_SEASONALLY_ADJUSTED').lower() == 'true': continue
                z = re.sub(r'\D', '', g('REGION'))[-5:]
                if len(z) != 5: continue
                series.setdefault(z, []).append(dict(end=g('PERIOD_END'), price=_f(g('MEDIAN_SALE_PRICE')), price_yoy=_f(g('MEDIAN_SALE_PRICE_YOY')),
                    ppsf=_f(g('MEDIAN_PPSF')), ppsf_yoy=_f(g('MEDIAN_PPSF_YOY')), sold=_f(g('HOMES_SOLD')), sold_yoy=_f(g('HOMES_SOLD_YOY')),
                    dom=_f(g('MEDIAN_DOM')), dom_yoy=_f(g('MEDIAN_DOM_YOY')), stl=_f(g('AVG_SALE_TO_LIST')), above=_f(g('SOLD_ABOVE_LIST')),
                    off2w=_f(g('OFF_MARKET_IN_TWO_WEEKS')), mos=_f(g('MONTHS_OF_SUPPLY')), inv=_f(g('INVENTORY')), upd=g('LAST_UPDATED')[:10]))
        last_end = ''
        for z, rows in series.items():
            rows.sort(key=lambda r: r['end']); rows = rows[-13:]
            last_end = max(last_end, rows[-1]['end'])
            out.setdefault(z, {})['rf'] = rows
        src['redfin'] = dict(end=last_end, name='Redfin Data Center – ZIP market tracker (janelas de 90 dias, todos residenciais)', url='https://www.redfin.com/news/data-center/')
    if os.path.exists(zh_raw):
        with open(zh_raw, encoding='utf-8') as f:
            rd = csv.reader(f); h = next(rd); months = [c for c in h if re.match(r'\d{4}-\d{2}-\d{2}$', c)]
            mi = [h.index(c) for c in months[-13:]]
            for row in rd:
                if row[h.index('State')] != 'FL': continue
                z = row[h.index('RegionName')].zfill(5)
                out.setdefault(z, {})['zh'] = dict(end=months[-13:], v=[_f(row[i]) for i in mi])
        src['zillow'] = dict(end=months[-1], name='Zillow Research – ZHVI por ZIP (casas+condos, faixa média, ajustado sazonalmente)', url='https://www.zillow.com/research/data/')
    if os.path.exists(zr_raw):
        with open(zr_raw, encoding='utf-8') as f:
            rd = csv.reader(f); h = next(rd); months = [c for c in h if re.match(r'\d{4}-\d{2}-\d{2}$', c)]
            for row in rd:
                if row[h.index('State')] != 'FL': continue
                z = row[h.index('RegionName')].zfill(5)
                v = next((_f(row[h.index(c)]) for c in reversed(months[-6:]) if _f(row[h.index(c)])), None)
                if v: out.setdefault(z, {})['zr'] = round(v)
        src['zori'] = dict(end=months[-1], name='Zillow Research – ZORI (aluguel típico observado por ZIP)', url='https://www.zillow.com/research/data/')
    out['_src'] = src
    if out: json.dump(out, open(comp, 'w'))
    return out

def resale_temp(rf):
    """Resale temperature 0-100 from the latest Redfin ZIP window (rule documented in the page)."""
    if not rf: return None
    r = rf[-1]
    if r.get('dom') is None and r.get('stl') is None: return None
    cl = lambda v: max(0.0, min(1.0, v))
    pts = 0.0
    pts += 40 * cl((120 - (r['dom'] if r.get('dom') is not None else 120)) / 100)
    pts += 25 * cl(((r['stl'] or 0.93) - 0.93) / 0.07)
    pts += 20 * cl((r['off2w'] or 0) / 0.5)
    pts += 15 * cl(((r['price_yoy'] if r.get('price_yoy') is not None else -0.10) + 0.10) / 0.20)
    sc = round(pts)
    lab = 'HOT' if sc >= 70 else 'WARM' if sc >= 50 else 'COOL' if sc >= 30 else 'COLD'
    return dict(sc=sc, lab=lab, dom=r.get('dom'), sold=r.get('sold'), end=r.get('end'), thin=(r.get('sold') or 0) < 5)


# ----------------------------------------------------------------------------- HTML
def load_events(today):
    ev = jload(os.path.join(SW, 'events.json'), [])
    seen, out = set(), []
    for h, d, k, n, t in ev:
        c = h.split('.')[0].replace('-', '').replace('myorangeclerk', 'orange')
        di = iso(d); kk = 'TD' if k == 'Tax Deed' else 'FC'
        if di < today or (c, di, kk) in seen: continue
        seen.add((c, di, kk)); out.append([di, county_name(c), kk, n, t])
    return sorted(out)

def render(items, stats, dropped, args):
    tpl = open(os.path.join(HERE, 'template.html'), encoding='utf-8').read()
    mk = load_market()
    zips = {}
    for it in items:
        z = it.get('zip')
        if z and z in mk and z not in zips and mk[z].get('rf'):
            zips[z] = dict(rf=mk[z]['rf'], zh=mk[z].get('zh'), zr=mk[z].get('zr')); zips[z]['rt'] = resale_temp(mk[z].get('rf'))
    favs = load_favs(items)
    try:                                            # resultados + arquivo dos favoritos que saíram + histórico de lance máx.
        import favtrack
        fh = favtrack.update_history()
        farch = favtrack.archive({r['id'] for r in items}, args.data_date, fh)
        fmbh = favtrack.mbhist([i for i in favtrack.fav_ids() if any(r['id'] == i for r in items)])
        fcal = favtrack.calib(fh)
        print('favoritos: arquivo', len(farch), '| histórico lance', len(fmbh), '| resultados', len(fh), '| calibração', len(fcal), flush=True)
    except Exception as ex:
        print('favtrack falhou:', ex, flush=True); farch, fmbh, fcal = [], {}, {}
    farch = merge_fav_changes(farch)              # + lista acumulada 'exited' do favoritos_changes_<data>.json mais recente
    ares, recent, rmeta = load_results()
    # 16/11 PROPOSTAS 6/9: histórico por autor (resultados RealAuction × autor do processo no PropertyOnion)
    try:
        pho = plaintiff_hist.outcomes(); plh = plaintiff_hist.summarize(pho)
        used = {r.get('pk') for r in items if r.get('pk')}
        plh = {k: v for k, v in plh.items() if k in used}
        print('histórico por autor:', len(pho), 'resultados com autor,', len(plh), 'autores com casa na lista', flush=True)
    except Exception as ex:
        print('histórico por autor falhou:', ex, flush=True); plh = {}
    try:
        bbs = bankbid_log.plaintiff_stats(BBH, bankbid_log.pk_map(BBH)) if BBH else {}
        bbs = {k: v for k, v in bbs.items() if k in {r.get('pk') for r in items if r.get('pk')}}
        print('lance do banco por autor:', len(bbs), 'autores', flush=True)
    except Exception as ex:
        print('lance do banco por autor falhou:', ex, flush=True); bbs = {}
    # 16/11 PROPOSTA 10: backtest (resultados × snapshot do painel) -> tabela em ⚙ Premissas + recalibra o preço esperado
    bt = None
    try:
        bto = backtest.outcomes(); bt = backtest.summarize(bto)
        for t in bt['tab']:
            if t[0] != '*': t[0] = county_name(t[0])
        bcal = backtest.calib(bto, county_name); nrep = 0
        for k, v in bcal.items():
            o = fcal.get(k) or {}
            if v['nxp'] > (o.get('nxp') or 0):
                fcal[k] = {**o, 'nxp': v['nxp'], 'rxp': v['rxp'], 'nval': v['nval'], 'rval': v['rval'], 'src': 'backtest', 'n': max(o.get('n') or 0, v['n'])}; nrep += 1
        bt.pop('ratio', None)
        print('backtest:', bt['n'], 'resultados ligados ao painel |', nrep, 'grupos de calibração substituídos', flush=True)
    except Exception as ex:
        print('backtest falhou:', ex, flush=True)
    meta = dict(clerkBlock=CLERK_BLOCK, plh=plh, bbs=bbs, jint=JINT, bt=bt, dataDate=args.data_date, built=time.strftime('%Y-%m-%d %H:%M'), builtTs=int(time.time() * 1000), params=P, zips=zips, mktSrc=mk.get('_src', {}),
                rehabTiers=REHAB_TIERS, rehabUnknown=REHAB_UNKNOWN, rehabPool=REHAB_POOL, stats=stats, dropped=dropped, orlando=ORLANDO,
                events=load_events(args.data_date), ares=ares, recent=recent, rmeta=rmeta, types=TYPES, version='v4',
                builders=getattr(build_items, '_bld', None), favs=favs, valerr=getattr(build_items, '_valerr', None), arch=farch, mbh=fmbh, calib=fcal)
    data = json.dumps(dict(meta=meta, items=items), ensure_ascii=False, separators=(',', ':'))
    if args.no_compress:
        blob = 'J:' + data.replace('</', '<\\/')
    else:
        blob = 'G:' + base64.b64encode(gzip.compress(data.encode('utf-8'), 9)).decode()
    return tpl.replace('/*__DATA__*/null', blob), len(data)

# ----------------------------------------------------------------------------- site / PWA assets (GitHub Pages)
THEME = '#0d1b2a'          # header navy (template.html --navy); keep in sync with <meta name="theme-color">
NAVY2, GOLD = '#1b2d45', '#c9a227'
BG = '#343b47'             # cinza2 page background (template.html --bg): PWA splash / background_color + password screen
MANIFEST = {
    'name': 'LEILÃO – Leilões Flórida', 'short_name': 'LEILÃO',
    'description': 'Leilões de tax deed e foreclosure na Flórida – CHALLENGE CAPITAL',
    'lang': 'pt-BR', 'start_url': './', 'scope': './', 'display': 'standalone',
    'background_color': BG, 'theme_color': THEME,
    'icons': [
        {'src': 'icons/icon-192.png', 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
        {'src': 'icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
        {'src': 'icons/icon-512.png', 'sizes': '512x512', 'type': 'image/png', 'purpose': 'maskable'},
    ],
}

def make_icon(size, path):
    """Gold 'CC' badge on dark navy (same look as the header logo). Badge stays inside the maskable safe zone."""
    from PIL import Image, ImageDraw, ImageFont
    S = size * 4                                     # supersample then downscale for smooth edges
    hx = lambda c: tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))
    a, b = hx(THEME), hx(NAVY2)
    im = Image.new('RGB', (S, S), a); d = ImageDraw.Draw(im)
    for y in range(S):                               # subtle diagonal-ish vertical gradient like the header
        t = y / (S - 1); d.line([(0, y), (S, y)], fill=tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3)))
    m = int(S * 0.20); r = int(S * 0.11)
    d.rounded_rectangle([m, m, S - m, S - m], radius=r, fill=hx(GOLD))
    font = None
    for f in ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf'):
        if os.path.exists(f): font = ImageFont.truetype(f, int(S * 0.30)); break
    font = font or ImageFont.load_default()
    d.text((S / 2, S / 2), 'CC', font=font, fill=a, anchor='mm')
    im.resize((size, size), Image.LANCZOS).save(path, 'PNG', optimize=True)

def write_site_assets(outdir):
    os.makedirs(os.path.join(outdir, 'icons'), exist_ok=True)
    for size, name in ((192, 'icon-192.png'), (512, 'icon-512.png'), (180, 'apple-touch-icon.png')):
        make_icon(size, os.path.join(outdir, 'icons', name))
    with open(os.path.join(outdir, 'manifest.webmanifest'), 'w', encoding='utf-8') as f:
        json.dump(MANIFEST, f, ensure_ascii=False, indent=2); f.write('\n')
    with open(os.path.join(outdir, 'robots.txt'), 'w') as f:
        f.write('User-agent: *\nDisallow: /\n')
    open(os.path.join(outdir, '.nojekyll'), 'w').close()

PASSWORD_FILE = '/workspace/challenge-capital-secrets/site_password.txt'
STATICRYPT_LOCAL = '/workspace/tools/staticrypt/node_modules/.bin/staticrypt'

def encrypt_page(plain, outdir, password_file):
    """StaticCrypt (AES-256 + PBKDF2, decrypted in the browser). Password via env var, never on the command line."""
    import subprocess
    pw = open(password_file, encoding='utf-8').read().strip()
    if not pw: sys.exit(f'empty password file: {password_file}')
    cmd = [STATICRYPT_LOCAL] if os.path.exists(STATICRYPT_LOCAL) else ['npx', '--yes', 'staticrypt@3.5.4']
    cmd += [plain, '-d', outdir, '-c', '.staticrypt.json', '-t', 'password_template.html',
            '--short', '--remember', '365',
            '--template-title', 'LEILÃO – Leilões Flórida', '--template-instructions', 'Acesso restrito. Digite a senha para abrir o painel.',
            '--template-placeholder', 'Senha', '--template-button', 'Entrar', '--template-remember', 'Lembrar neste aparelho',
            '--template-error', 'Senha incorreta.', '--template-toggle-show', 'Mostrar senha', '--template-toggle-hide', 'Ocultar senha',
            '--template-color-primary', '#0d1b2a', '--template-color-secondary', BG]
    env = dict(os.environ, STATICRYPT_PASSWORD=pw)
    r = subprocess.run(cmd, env=env, cwd=HERE, capture_output=True, text=True)
    if r.returncode != 0: sys.exit('staticrypt failed: ' + (r.stderr or r.stdout)[-2000:])

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fetch', action='store_true', help='fetch missing PropertyOnion pages + FLWMI utilities into ./cache (polite)')
    ap.add_argument('--fetch-bids', action='store_true', help='also query RealAuction for missing PO-only opening bids (skipped when --offline or LEILOES_OFFLINE=1)')
    ap.add_argument('--no-clerk', action='store_true', help='do not contact clerk sites either (Lake/Osceola/Sumter/Collier lists, TaxSmart checks); cache only')
    ap.add_argument('--offline', action='store_true', help='never contact RealAuction/PropertyOnion/FLWMI; local files + cache only (or set LEILOES_OFFLINE=1)')
    ap.add_argument('--threads', type=int, default=4, help='PropertyOnion fetch threads (each pauses between requests)')
    ap.add_argument('--no-images', action='store_true', help='(v3 compat; v4 never embeds images – photos are remote, lazy-loaded)')
    ap.add_argument('--fetch-market', action='store_true', help='download Redfin + Zillow ZIP files into ./cache/market')
    ap.add_argument('--data-date', default=dt.date.today().isoformat())
    ap.add_argument('--budget', type=float, default=None, help='(v3 compat, ignored: no budget cap in v4)')
    ap.add_argument('--out', default=None, help='output HTML (default leiloes-florida.html, or index.html with --site)')
    ap.add_argument('--site', action='store_true', help='GitHub Pages build: encrypted index.html + manifest/icons/robots.txt next to build.py')
    ap.add_argument('--password-file', default=PASSWORD_FILE, help='StaticCrypt password file (keep outside the repo)')
    ap.add_argument('--no-encrypt', action='store_true', help='with --site: write plaintext index.html (NOT for publishing)')
    ap.add_argument('--no-compress', action='store_true', help='embed plain JSON instead of gzip+base64 (debug)')
    args = ap.parse_args()
    encrypt = args.site and not args.no_encrypt
    if encrypt and not os.path.exists(args.password_file):
        sys.exit(f'password file not found: {args.password_file} (refusing to build an unprotected site; use --no-encrypt for local tests)')
    if args.out is None:
        args.out = os.path.join(HERE, '.plain', 'index.html') if encrypt else os.path.join(HERE, 'index.html' if args.site else 'leiloes-florida.html')
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    for d in ('po_full', 'search', 'market', 'nal', 'flwmi'): os.makedirs(os.path.join(CACHE, d), exist_ok=True)
    if args.fetch_market: fetch_market()
    items, stats, dropped = build_items(args)
    items.sort(key=lambda r: (r['date'], r['id']))
    html_s, raw_len = render(items, stats, dropped, args)
    open(args.out, 'w', encoding='utf-8').write(html_s)
    if args.site:
        write_site_assets(HERE)
        if encrypt:
            encrypt_page(args.out, HERE, args.password_file)
            print(f"encrypted -> {os.path.join(HERE, 'index.html')}  {os.path.getsize(os.path.join(HERE, 'index.html'))/1e6:.2f} MB (StaticCrypt)")
    from collections import Counter
    print(f"wrote {args.out}  {os.path.getsize(args.out)/1e6:.2f} MB (JSON {raw_len/1e6:.1f} MB before gzip)  items={len(items)}")
    print('por tipo:', dict(Counter(r['ty'] for r in items).most_common()))
    print('por leilão:', dict(Counter(r['t'] for r in items)), ' condados:', len({r['cs'] for r in items}))
    print('com foto:', sum(1 for r in items if r.get('imgs')), ' NAL:', stats['nal'], ' PO:', stats['po'], ' água/esgoto:', sum(1 for r in items if r.get('util')),
          ' comps:', sum(1 for r in items if (r.get('comps') or {}).get('est')), ' coords:', sum(1 for r in items if r.get('lat')))
    if stats.get('poExport'):
        pe = stats['poExport']
        print('PO export: matched', pe.get('matched'), 'added', pe.get('added'), pe.get('by_how'),
              '| POV', stats.get('pov'), 'como ARV', stats.get('povArv'), 'só-PO', stats.get('poOnly'))
        if pe.get('bids'):
            print('PO bids fill:', pe['bids'])
    print('removidos:', json.dumps(dropped, ensure_ascii=False))

if __name__ == '__main__':
    main()
