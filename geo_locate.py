
#!/usr/bin/env python3
"""17/12 (LEI-14): candidatos extras de parcela para o centro da parcela no FDOR, só para itens que ficaram SEM coordenada.
Não inventa localização: cada candidato vem do próprio nº de parcela da lista (outro formato oficial) ou de uma parcela
ÚNICA do rol público do DOR (NAL) com o mesmo endereço. Usado apenas para mapa/satélite.
- Duval: a lista traz 037817-0000; o FDOR guarda 0378170000R (dígitos + sufixo R).
- Hendry: a lista traz a parcela com espaços (1 28 43 03 010 000I-010.0), igual ao FDOR.
- Brevard: a lista traz a ALT_KEY; o rol NAL dá o PARCEL_ID (só se a ALT_KEY apontar para uma parcela).
- Suwannee: a lista traz o nº curto; o PARCEL_ID do NAL termina nesse nº (só se for único).
- Miami-Dade: folio de unidade de condomínio; usa a parcela-base do mesmo condomínio (termina em 0001) = ponto do prédio.
- Sem parcela: endereço com nº da casa -> parcela única do NAL do condado com o mesmo nº, mesmo CEP e mesmo nome de rua
  (abreviações WEST/W, STREET/ST etc.; sufixo de unidade ignorado). Grafia diferente do nome da rua NÃO é aceita."""
import csv, io, json, os, re, zipfile, glob
HERE = os.path.dirname(os.path.abspath(__file__))
RAW = '/workspace/auc/nal'
C = os.path.join(HERE, 'cache', 'geoloc')
_IDX = {}

def _county_of_zip(name):
    base = re.split(r'_(Preliminary|Final)', os.path.basename(name))[0]
    toks = [t for t in base.split('_') if t and not t.isdigit()]
    c = ''.join(toks).lower().replace('.', '').replace('-', '')
    return {'dade': 'miamidade', 'saintlicie': 'stlucie', 'saintlucie': 'stlucie', 'saintjohns': 'stjohns'}.get(c, c)

def _zip_for(co):
    Z = {}
    for f in sorted(glob.glob(os.path.join(RAW, '*.zip')), key=lambda f: ('2026' in f, f)):
        Z[_county_of_zip(f)] = f
    return Z.get(co)

def _index(co):
    """dict(alt, addr, suf) do rol NAL do condado; cache em cache/geoloc/<co>.json (refeito se o zip mudar)."""
    if co in _IDX: return _IDX[co]
    zp = _zip_for(co)
    p = os.path.join(C, co + '.json')
    d = None
    if zp and os.path.exists(p) and os.path.getmtime(p) >= os.path.getmtime(zp):
        try: d = json.load(open(p))
        except Exception: d = None
    if d is None and zp:
        alt, addr, pids = {}, {}, []
        z = zipfile.ZipFile(zp); n = [x for x in z.namelist() if x.lower().endswith('.csv')][0]
        for row in csv.DictReader(io.TextIOWrapper(z.open(n), encoding='latin-1', newline='')):
            pid = (row.get('PARCEL_ID') or '').strip()
            if not pid: continue
            pn = re.sub(r'[^0-9A-Z]', '', pid.upper())
            pids.append(pn)
            a = re.sub(r'[^0-9A-Z]', '', (row.get('ALT_KEY') or '').upper()).lstrip('0')
            if a: alt.setdefault(a, set()).add(pid)
            an = _norm_addr(row.get('PHY_ADDR1'))
            if an: addr.setdefault(an + '|' + str(row.get('PHY_ZIPCD') or '')[:5], set()).add(pid)
        d = dict(alt={k: sorted(v) for k, v in alt.items()}, addr={k: sorted(v) for k, v in addr.items()}, pids=sorted(set(pids)),
                 raw={pn: None for pn in []})
        # pid normalizado -> pid original (formato do FDOR/NAL)
        orig = {}
        z = zipfile.ZipFile(zp)
        for row in csv.DictReader(io.TextIOWrapper(z.open(n), encoding='latin-1', newline='')):
            pid = (row.get('PARCEL_ID') or '').strip()
            if pid: orig[re.sub(r'[^0-9A-Z]', '', pid.upper())] = pid
        d['orig'] = orig
        os.makedirs(C, exist_ok=True)
        json.dump(d, open(p, 'w'))
    _IDX[co] = d
    return d

_ABBR = {'WEST': 'W', 'EAST': 'E', 'NORTH': 'N', 'SOUTH': 'S', 'STREET': 'ST', 'DRIVE': 'DR', 'AVENUE': 'AVE', 'CIRCLE': 'CIR',
         'COURT': 'CT', 'PLACE': 'PL', 'ROAD': 'RD', 'BOULEVARD': 'BLVD', 'LANE': 'LN', 'TERRACE': 'TER', 'PARKWAY': 'PKWY',
         'HIGHWAY': 'HWY', 'TRAIL': 'TRL', 'POINT': 'PT', 'SQUARE': 'SQ', 'COVE': 'CV'}

def _norm_addr(s):
    s = re.sub(r'[^A-Z0-9 ]', ' ', str(s or '').upper())
    s = re.sub(r'\s+', ' ', s).strip()
    s = re.sub(r'\s+(UNIT|APT|STE|#)\s*\S+$', '', s)
    return ' '.join(_ABBR.get(t, t) for t in s.split())

def _strip_unit(street):
    """tira cidade/UF/CEP grudados e unidade no fim: '5136 CYPRESS CREEK DR CON ORLANDO, 32811' -> '5136 CYPRESS CREEK DR'."""
    s = str(street or '').split(',')[0]
    s = re.sub(r'\s+\d{5}(-\d{4})?\s*$', '', s.strip())
    return s

def candidates(cs, parcel, street, zip5):
    """-> lista de (parcel_id_fdor, rótulo). Vazia se não houver fonte confiável."""
    out = []
    p = str(parcel or '').strip()
    pn = re.sub(r'[^0-9A-Z]', '', p.upper())
    try:
        if cs == 'duval' and re.fullmatch(r'\d{6}-\d{4}', p):
            out.append((pn + 'R', 'FDOR (centro da parcela, nº da lista + sufixo R de Duval)'))
        elif cs == 'hendry' and ' ' in p:
            out.append((p, 'FDOR (centro da parcela, pelo nº)'))
        elif cs == 'brevard' and re.fullmatch(r'\d{6,8}', p):
            d = _index(cs)
            hit = (d or {}).get('alt', {}).get(pn.lstrip('0')) or []
            if len(hit) == 1: out.append((hit[0], 'FDOR (centro da parcela; ALT_KEY da lista -> PARCEL_ID no rol do DOR)'))
        elif cs == 'suwannee' and re.fullmatch(r'\d{9,12}', p):
            d = _index(cs)
            hit = [k for k in (d or {}).get('pids', []) if k.endswith(pn) and k != pn]
            if len(hit) == 1: out.append((d['orig'].get(hit[0], hit[0]), 'FDOR (centro da parcela; nº curto da lista -> PARCEL_ID no rol do DOR)'))
        elif cs == 'miamidade' and len(pn) == 13 and not pn.endswith('0001'):
            out.append((pn[:9] + '0001', 'FDOR (centro da parcela-base do condomínio = ponto do prédio, não da unidade)'))
        if not out and not pn and re.match(r'\s*[1-9]', str(street or '')) and zip5:
            d = _index(cs)
            if d:
                st = _norm_addr(_strip_unit(street))
                z = str(zip5)[:5]
                found = set()
                # o endereço da lista costuma trazer a cidade colada no fim ('... DRIVE WINTER GARDEN'):
                # aceita o endereço do rol igual ao da lista ou prefixo dele seguido de espaço; só vale se sobrar UMA parcela.
                pre = st + '|'
                for k, v in d['addr'].items():
                    if not k.endswith('|' + z): continue
                    a = k[:-6]
                    if len(a.split()) < 2: continue
                    if st == a or st.startswith(a + ' '):
                        found |= set(v)
                    else:
                        t = a.split()
                        if t[-1] in _ABBR.values() and len(t) >= 3 and (st == ' '.join(t[:-1]) or st.startswith(' '.join(t[:-1]) + ' ')):
                            found |= set(v)          # rol sem o sufixo (ex.: '5341 WHITE OLEANDER')
                if len(found) == 1:
                    out.append((next(iter(found)), 'FDOR (centro da parcela; parcela única do rol do DOR com o mesmo endereço e CEP)'))
    except Exception:
        return out
    return out
