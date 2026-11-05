"""Part B: Zenodo deep harvest (anonymous). Field queries, file-extension queries, date slicing past the 10k window,
community record listings and OAI-PMH community sets.

    python3 zenodo_harvest.py OUT_DIR [COMMUNITIES_JSON ...]

OUT_DIR/records.jsonl  one row per record id (latest version as returned by search), with every query that hit it
OUT_DIR/queries.jsonl  one row per query: total, pages read, slices, new ids
"""
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))
from common import http, jget, log, Publisher, fnirs_match, ext_of, STATS, WORK  # noqa: E402

OUT = sys.argv[1]
LOCAL = os.path.join(WORK, 'out')
pub = Publisher(LOCAL, OUT, every=240)
Z = 'https://zenodo.org/api/records'
IV = 2.1   # anonymous limit measured: 30 requests/minute
GOLD = {'5529797', '15186569', '20560768'}

TERMS = [
    'fNIRS', 'fNIR', 'NIRS', 'fnirs*', '"functional near-infrared spectroscopy"', '"functional near infrared spectroscopy"',
    '"near-infrared spectroscopy"', '"near infrared spectroscopy"', '"diffuse optical tomography"', '"HD-DOT"',
    '"high-density diffuse optical"', '"optical topography"', '"diffuse optical imaging"', '"diffuse correlation spectroscopy"',
    'hyperscanning', 'SNIRF', 'snirf', 'NIRx', 'NIRScout', 'NIRSport', 'NIRSport2', 'Artinis', 'OxyMon', 'OctaMon',
    'PortaLite', 'Brite24', '"Brite MKII"', 'NIRSIT', 'OBELAB', '"ETG-4000"', '"ETG-7100"', '"ETG-7000"', '"WOT-100"',
    'LABNIRS', '"LIGHTNIRS"', '"FOIRE-3000"', '"OMM-3000"', '"Kernel Flow"', '"Kernel Flow2"', 'TD-fNIRS', 'TD-NIRS',
    '"time-domain NIRS"', 'Gowerlabs', 'LUMO AND (optical OR NIRS OR fNIRS)', '"Imagent"', '"NIRO-200"', 'NirSmart',
    'Homer2', 'Homer3', '"MNE-NIRS"', 'NIRSToolbox', 'NIRS-SPM', 'oxyhemoglobin', 'oxyhaemoglobin', '"oxy-hemoglobin"',
    '"oxygenated hemoglobin"', '"oxygenated haemoglobin"', 'deoxyhemoglobin', 'HbO AND HbR', 'HbO2 AND (brain OR cortex OR cortical)',
    '"EEG-fNIRS"', '"fNIRS-EEG"', '"EEG-NIRS"', '"NIRS-EEG"', '"hemodynamic response" AND (optical OR NIRS OR fNIRS)',
    '"cerebral oxygenation"', '"prefrontal oxygenation"', '"cortical oxygenation"', '"brain oxygenation"',
    '近红外', 'fNIRS AND dataset', '"optical brain imaging"', '"near-infrared" AND (brain OR cortex OR prefrontal)',
]
FIELD_TERMS = ['fNIRS', 'NIRS', '"near-infrared spectroscopy"', 'fnirs', 'hyperscanning', 'functional near-infrared spectroscopy']
EXT = ['snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'oxyproj', 'wl1', 'wl2', 'nirx', 'lsl', 'xdf', 'omm']
# generic NIRx companions (.hdr .evt .tri .inf) only together with a NIRx raw file: .hdr alone is mostly MRI/Analyze
EXTRA_EXT_Q = ['files.entries.key:*.hdr AND files.entries.key:*.wl1', 'files.entries.key:*.evt AND files.entries.key:*.wl1',
               'files.entries.key:*.tri AND files.entries.key:*.wl2']
PARTS = set((os.environ.get('PARTS') or 'terms,fields,allv,ext,comm').split(','))
EXT_QUERIES = []
for e in EXT:
    EXT_QUERIES += [f'files.entries.key:*.{e}', f'files.entries.ext:{e}']
for e in ['snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'wl1']:
    EXT_QUERIES += [f'"{e}"', f'"*.{e}"']
EXT_QUERIES += EXTRA_EXT_Q

records = {}
qrows = []


def fetch_page(qs, page, extra=None):
    p = {'q': qs, 'size': 25, 'page': page}
    p.update(extra or {})
    st, j, d = jget(Z + '?' + urllib.parse.urlencode(p), interval=IV)
    return st, j, d


def add_hit(h, qname):
    rid = str(h.get('id'))
    r = records.get(rid)
    if r is None:
        md = h.get('metadata') or {}
        files = [{'key': f.get('key'), 'size': f.get('size'), 'checksum': f.get('checksum')} for f in (h.get('files') or [])]
        kw = md.get('keywords') or []
        subj = [s.get('term') or s.get('subject') or '' for s in (md.get('subjects') or []) if isinstance(s, dict)]
        r = records[rid] = {
            'id': rid, 'conceptrecid': str(h.get('conceptrecid') or ''), 'doi': h.get('doi') or '',
            'conceptdoi': h.get('conceptdoi') or '', 'title': md.get('title') or h.get('title') or '',
            'description': (md.get('description') or '')[:6000], 'keywords': kw + subj,
            'resource_type': (md.get('resource_type') or {}).get('type'),
            'publication_date': md.get('publication_date'), 'license': (md.get('license') or {}).get('id'),
            'access_right': md.get('access_right'), 'creators': [c.get('name') for c in (md.get('creators') or [])][:20],
            'related': [x.get('identifier') for x in (md.get('related_identifiers') or [])][:50],
            'communities': [c.get('id') for c in (md.get('communities') or [])],
            'files': files, 'n_files': len(files), 'size': sum(f.get('size') or 0 for f in files),
            'exts': sorted({ext_of(f['key'] or '') for f in files}), 'queries': [],
            'version': (md.get('relations') or {}).get('version', [{}])[0].get('index') if md.get('relations') else None,
        }
    if qname not in r['queries']:
        r['queries'].append(qname)
    return rid


def run_query(qname, qs, extra=None, slice_ok=True):
    st, j, d = fetch_page(qs, 1, extra)
    total = None
    if isinstance(j, dict) and isinstance(j.get('hits'), dict):
        total = j['hits'].get('total')
        total = total.get('value') if isinstance(total, dict) else total
    row = {'query': qname, 'q': qs, 'extra': extra, 'status': st, 'total': total, 'pages': 1, 'ids': 0, 'slices': [],
           'error': None if st == 200 else (d['text'] or '')[:200]}
    if st != 200 or total is None:
        qrows.append(row)
        log('Q FAIL', qname, st, row['error'])
        return row
    ids = set()
    if total <= 9975:
        hits = j['hits']['hits']
        page = 1
        while True:
            for h in hits:
                ids.add(add_hit(h, qname))
            if page * 25 >= total or not hits:
                break
            page += 1
            st, j, d = fetch_page(qs, page, extra)
            row['pages'] += 1
            if st != 200 or not isinstance(j, dict):
                row['error'] = f'page {page} status {st}'
                break
            hits = j['hits']['hits']
            pub.maybe()
    elif slice_ok:
        # 10k window: slice by publication year, then by month when a year is still > 9,975
        for y in range(1980, 2027):
            sq = f'({qs}) AND metadata.publication_date:[{y}-01-01 TO {y}-12-31]'
            sub = run_query(f'{qname}|{y}', sq, extra, slice_ok=False)
            if sub.get('total') and sub['total'] > 9975:
                for m in range(1, 13):
                    end = f'{y}-{m:02d}-31' if m in (1, 3, 5, 7, 8, 10, 12) else (f'{y}-{m:02d}-30' if m != 2 else f'{y}-02-29')
                    run_query(f'{qname}|{y}-{m:02d}', f'({qs}) AND metadata.publication_date:[{y}-{m:02d}-01 TO {end}]', extra, slice_ok=False)
            row['slices'].append((y, sub.get('total')))
    row['ids'] = len(ids)
    row['gold'] = sorted(GOLD & ids)
    qrows.append(row)
    log('Q', qname, st, total, 'read', len(ids), 'gold', row['gold'], 'records', len(records), 'req', STATS['requests'])
    return row


def save():
    with open(os.path.join(LOCAL, os.environ.get('OUTNAME', 'records') + '.jsonl'), 'w') as f:
        for r in records.values():
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    with open(os.path.join(LOCAL, os.environ.get('OUTNAME', 'records').replace('records', 'queries') + '.jsonl'), 'w') as f:
        for r in qrows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


t0 = time.time()
for nm, params in [] if 'terms' not in PARTS else [('oai_day_datetime', {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'from': '2025-06-02T00:00:00Z', 'until': '2025-06-02T23:59:59Z'}),
                   ('oai_day_week', {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'from': '2025-06-01', 'until': '2025-06-08'}),
                   ('oai_day_dataset_set', {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'set': 'openaire_data', 'from': '2025-06-01', 'until': '2025-06-08'})]:
    d = http('https://zenodo.org/oai2d?' + urllib.parse.urlencode(params), interval=IV, cache=False)
    txt = d['text'] or ''
    m = re.search(r'completeListSize="(\d+)"', txt)
    e = re.search(r'<error code="([^"]+)"', txt)
    qrows.append({'query': nm, 'q': params, 'status': d['status'], 'total': int(m.group(1)) if m else len(re.findall('<header', txt)),
                  'error': e.group(1) if e else None})
    log(nm, qrows[-1])
for t in TERMS if 'terms' in PARTS else []:
    run_query('term:' + t, t)
    save(); pub.maybe()
for t in FIELD_TERMS if 'fields' in PARTS else []:
    for fld in ('metadata.subjects.subject', 'metadata.title', 'metadata.description'):
        qs = f'{fld}:({t})' if ' ' in t and not t.startswith('"') else f'{fld}:{t}'
        run_query(f'field:{fld}:{t}', qs)
    save(); pub.maybe()
for t in ['fNIRS', 'NIRS', '"near-infrared spectroscopy"', 'hyperscanning', 'snirf'] if 'allv' in PARTS else []:
    run_query('allversions:' + t, t, extra={'all_versions': 'true'})
for t in EXT_QUERIES if 'ext' in PARTS else []:
    run_query('ext:' + t, t)
    save(); pub.maybe()
# communities: given JSON lists [{id, slug, title}] from the probe (fNIRS/neuroimaging communities)
comms = []
for p in sys.argv[2:]:
    try:
        comms += json.load(open(p))
    except Exception as e:  # noqa: BLE001
        log('comm file', p, e)
COMM_RE = re.compile(r'fnirs|\bnirs\b|near.?infrared|hyperscan|diffuse optical|optical (?:brain|neuro|topograph)|'
                     r'\beeg\b|eegdash|menact|mind research|neuroinformatic|open neuroscience|neuroimaging data', re.I)
for s in (['fNIRS', 'NIRS', 'near-infrared spectroscopy', 'functional near-infrared', 'hyperscanning', 'optical imaging',
          'diffuse optical', 'hemodynamic', 'neuroimaging data', 'EEG', 'brain imaging', 'cognitive neuroscience'] if 'comm' in PARTS else []):
    for page in (1, 2):
        st, j, d = jget('https://zenodo.org/api/communities?' + urllib.parse.urlencode({'q': s, 'size': 25, 'page': page}), interval=IV)
        if st != 200 or not isinstance(j, dict):
            break
        for h in (j.get('hits') or {}).get('hits', []):
            md = h.get('metadata') or {}
            txt = f"{h.get('slug')} {md.get('title')} {md.get('description') or ''}"
            if COMM_RE.search(txt):
                comms.append({'id': h.get('id'), 'slug': h.get('slug'), 'title': md.get('title'), 'found_by': s})
log('communities selected', len({c['id'] for c in comms}))
seen_c = set()
crow = []
for c in comms:
    if not c.get('id') or c['id'] in seen_c:
        continue
    seen_c.add(c['id'])
    page, n = 1, 0
    while True:
        st, j, d = jget(f"https://zenodo.org/api/communities/{c['id']}/records?size=25&page={page}", interval=IV)
        if st != 200 or not isinstance(j, dict):
            break
        hits = j['hits']['hits']
        for h in hits:
            add_hit(h, 'community:' + (c.get('slug') or c['id']))
            n += 1
        tot = j['hits'].get('total')
        tot = tot.get('value') if isinstance(tot, dict) else tot
        if page * 25 >= (tot or 0) or not hits or page >= 80:
            break
        page += 1
    # OAI-PMH set for the same community (oai_dc), resumption tokens until exhausted
    n_oai, token, oai_ids, opages = 0, None, [], 0
    while opages < 40:
        opages += 1
        params = {'verb': 'ListIdentifiers', 'resumptionToken': token} if token else \
            {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'set': 'user-' + (c.get('slug') or '')}
        d = http('https://zenodo.org/oai2d?' + urllib.parse.urlencode(params), interval=IV)
        txt = d['text'] or ''
        ids = re.findall(r'<identifier>oai:zenodo\.org:(\d+)</identifier>', txt)
        oai_ids += ids
        n_oai += len(ids)
        m = re.search(r'<resumptionToken[^>]*>([^<]+)<', txt)
        if not m or d['status'] != 200:
            break
        token = m.group(1)
    crow.append({'community': c, 'api_records': n, 'oai_identifiers': n_oai, 'oai_status': d['status'],
                 'oai_only_ids': sorted(set(oai_ids) - set(records))[:500]})
    log('community', c.get('slug'), 'api', n, 'oai', n_oai)
    pub.maybe()
with open(os.path.join(LOCAL, os.environ.get('OUTNAME', 'records').replace('records', 'communities') + '.jsonl'), 'w') as f:
    for r in crow:
        f.write(json.dumps(r) + '\n')
# prefilter
nmatch = 0
for r in records.values():
    ok, fam, reason = fnirs_match(r['title'], r['description'], ' '.join(r['keywords']))
    r['fnirs_ok'], r['fnirs_families'], r['fnirs_reason'] = ok, fam, reason
    r['signal_files'] = [e for e in r['exts'] if e in ('snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'wl1', 'wl2', 'nirx', 'xdf')]
    nmatch += ok
save()
pub.maybe(force=True)
log('DONE records', len(records), 'fnirs_ok', nmatch, 'requests', STATS['requests'], 'elapsed', round(time.time() - t0))
