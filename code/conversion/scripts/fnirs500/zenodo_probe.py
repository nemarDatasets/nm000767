"""Part A: measure what the Zenodo REST API / OAI-PMH supports anonymously (real calls, one line per experiment).

    python3 zenodo_probe.py OUT_DIR

Writes OUT_DIR/probe.jsonl (one experiment per line) and OUT_DIR/probe_summary.json. No token is used.
"""
import json
import os
import re
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(__file__))
from common import http, jget, log, STATS  # noqa: E402

OUT = sys.argv[1]
os.makedirs(OUT, exist_ok=True)
GOLD = {'5529797', '15186569', '20560768'}
Z = 'https://zenodo.org/api/records'
rows = []


def rec(name, url, note='', **kw):
    st, j, d = jget(url, cache=False, **kw)
    hdr = {k: v for k, v in d['headers'].items() if k.lower().startswith(('x-ratelimit', 'retry-after', 'ratelimit'))}
    total, ids, gold, aggs = None, [], [], None
    if isinstance(j, dict):
        hits = j.get('hits')
        if isinstance(hits, dict):
            total = hits.get('total')
            if isinstance(total, dict):
                total = total.get('value')
            for h in hits.get('hits', []) or []:
                rid = str(h.get('id') or h.get('recid') or '')
                ids.append(rid)
            gold = sorted(GOLD & set(ids))
        aggs = list((j.get('aggregations') or {}).keys()) or None
    err = None if (st and st < 400) else (d['text'][:300] if d['text'] else None)
    row = {'name': name, 'url': url, 'status': st, 'total': total, 'n_page': len(ids), 'gold_on_page': gold,
           'ratelimit_headers': hdr, 'aggregations': aggs, 'error': err, 'note': note,
           'elapsed_s': None, 'first_ids': ids[:5]}
    rows.append(row)
    log(name, st, total, len(ids), gold, err[:120] if err else '')
    with open(os.path.join(OUT, 'probe.jsonl'), 'a') as f:
        f.write(json.dumps(row) + '\n')
    return st, j, d


def q(s, **params):
    p = {'q': s, 'size': params.pop('size', 25)}
    p.update(params)
    return Z + '?' + urllib.parse.urlencode(p)


# --- 1. page size, auth-less limits, headers
rec('size25', q('fNIRS'))
rec('size26', q('fNIRS', size=26), 'expect 400 anonymous')
rec('size100', q('fNIRS', size=100))
# --- 2. AND/OR traps
rec('bare_3words', q('functional near-infrared spectroscopy'), 'bare words default OR?')
rec('quoted_phrase', q('"functional near-infrared spectroscopy"'))
rec('AND_words', q('functional AND near-infrared AND spectroscopy'))
rec('phrase_OR_acronym', q('"functional near-infrared spectroscopy" OR fNIRS'))
rec('fnirs_human_bare', q('fNIRS human'), 'trap: fNIRS OR human')
rec('fnirs_AND_human', q('fNIRS AND human'))
rec('lowercase_or', q('fNIRS or NIRS'), 'lower-case or treated as a word?')
rec('hyphen_term', q('near-infrared'), 'hyphen tokenised')
rec('NIRS', q('NIRS'))
rec('fnirs_lower', q('fnirs'))
# --- 3. field queries
for name, s in [
    ('subjects_fnirs', 'metadata.subjects.subject:fNIRS'),
    ('subjects_phrase', 'metadata.subjects.subject:"functional near-infrared spectroscopy"'),
    ('keywords_fnirs', 'metadata.keywords:fNIRS'),
    ('keywords_legacy', 'keywords:fNIRS'),
    ('title_fnirs', 'metadata.title:fNIRS'),
    ('title_legacy', 'title:fNIRS'),
    ('description_fnirs', 'metadata.description:fNIRS'),
    ('title_wild_nirs', 'metadata.title:*nirs*'),
    ('title_wild_NIRS_suffix', 'metadata.title:*NIRS'),
    ('wild_hyperscan', 'hyperscan*'),
    ('restype_dataset_q', 'fNIRS AND metadata.resource_type.id:dataset'),
    ('restype_legacy_q', 'fNIRS AND resource_type.type:dataset'),
    ('pubdate_range', 'fNIRS AND metadata.publication_date:[2023-01-01 TO 2023-12-31]'),
    ('pubdate_legacy', 'fNIRS AND publication_date:[2023-01-01 TO 2023-12-31]'),
    ('created_range', 'fNIRS AND created:[2023-01-01 TO 2023-12-31]'),
    ('files_key_snirf', 'files.entries.key:*.snirf'),
    ('files_ext_snirf', 'files.entries.ext:snirf'),
    ('files_key_legacy', 'files.key:*.snirf'),
    ('files_type_legacy', 'files.type:snirf'),
    ('filetype_field', 'filetype:snirf'),
    ('bare_snirf', 'snirf'),
    ('bare_dotsnirf', '"*.snirf"'),
    ('files_ext_oxy3', 'files.entries.ext:oxy3'),
    ('files_ext_oxy4', 'files.entries.ext:oxy4'),
    ('files_ext_oxy5', 'files.entries.ext:oxy5'),
    ('files_ext_nirs', 'files.entries.ext:nirs'),
    ('files_ext_wl1', 'files.entries.ext:wl1'),
    ('files_ext_nirx', 'files.entries.ext:nirx'),
    ('creator_name', 'metadata.creators.person_or_org.name:"Luke, Robert"'),
    ('exists_subjects', 'fNIRS AND _exists_:metadata.subjects'),
    ('community_q', 'fNIRS AND parent.communities.ids:*'),
]:
    rec(name, q(s))
# --- 4. URL params / facets
rec('param_type_dataset', q('fNIRS', type='dataset'))
rec('param_resource_type', q('fNIRS', resource_type='dataset'))
rec('param_f_resource_type', Z + '?' + urllib.parse.urlencode([('q', 'fNIRS'), ('size', 25), ('f', 'resource_type:dataset')]))
rec('param_file_type', q('', file_type='snirf'))
rec('param_f_file_type', Z + '?' + urllib.parse.urlencode([('q', ''), ('size', 25), ('f', 'file_type:snirf')]))
rec('param_file_type_q', q('fNIRS', file_type='snirf'))
rec('param_subject_facet', Z + '?' + urllib.parse.urlencode([('q', ''), ('size', 25), ('f', 'subject:fNIRS')]))
rec('param_allversions', q('fNIRS', allversions='true'))
rec('param_all_versions', q('fNIRS', all_versions='true'))
rec('sort_newest', q('fNIRS', sort='newest'))
rec('sort_oldest', q('fNIRS', sort='oldest'))
rec('sort_mostrecent', q('fNIRS', sort='mostrecent'))
rec('sort_bestmatch', q('fNIRS', sort='bestmatch'))
rec('sort_pubdate', q('fNIRS', sort='-publication_date'))
rec('status_published', q('fNIRS', status='published'))
# --- 5. 10k window
rec('page400', q('data', page=400))
rec('page401', q('data', page=401), 'expect window error')
rec('page_big_size10', q('data', page=1001, size=10))
# --- 6. gold records directly
for g in sorted(GOLD):
    st, j, d = rec('record_' + g, f'{Z}/{g}')
    if isinstance(j, dict):
        m = j.get('metadata', {})
        with open(os.path.join(OUT, f'gold_{g}.json'), 'w') as f:
            json.dump(j, f, indent=1)
    rec('files_' + g, f'{Z}/{g}/files')
    rec('versions_' + g, f'{Z}/{g}/versions?size=25')
    rec('find_by_id_' + g, q(f'id:{g}'))
    rec('find_by_recid_' + g, q(f'recid:{g}'))
# --- 7. communities
for s in ['fnirs', 'nirs', 'near-infrared', 'neuroimaging', 'neuroscience', 'brain', 'optical', 'hyperscanning',
          'cognitive', 'psychology', 'bids', 'eeg']:
    st, j, d = rec('communities_' + s, 'https://zenodo.org/api/communities?' + urllib.parse.urlencode({'q': s, 'size': 25}))
    if isinstance(j, dict):
        with open(os.path.join(OUT, f'communities_{s}.json'), 'w') as f:
            json.dump([{'id': h.get('id'), 'slug': h.get('slug'), 'title': (h.get('metadata') or {}).get('title')}
                       for h in (j.get('hits') or {}).get('hits', [])], f, indent=1)
# community records endpoint, using first fnirs community if any
try:
    cs = json.load(open(os.path.join(OUT, 'communities_fnirs.json')))
except Exception:  # noqa: BLE001
    cs = []
for c in cs[:5]:
    rec('community_records_' + (c['slug'] or c['id']), f"https://zenodo.org/api/communities/{c['id']}/records?size=25")
    rec('community_q_' + (c['slug'] or c['id']), q(f'parent.communities.ids:{c["id"]}'))
    rec('community_q_slug_' + (c['slug'] or c['id']), q(f'communities:{c["slug"]}'))
# --- 8. OAI-PMH
O = 'https://zenodo.org/oai2d'
for name, params in [
    ('oai_identify', {'verb': 'Identify'}),
    ('oai_formats', {'verb': 'ListMetadataFormats'}),
    ('oai_sets', {'verb': 'ListSets'}),
    ('oai_get_dc', {'verb': 'GetRecord', 'identifier': 'oai:zenodo.org:5529797', 'metadataPrefix': 'oai_dc'}),
    ('oai_get_datacite', {'verb': 'GetRecord', 'identifier': 'oai:zenodo.org:5529797', 'metadataPrefix': 'oai_datacite'}),
    ('oai_get_datacite4', {'verb': 'GetRecord', 'identifier': 'oai:zenodo.org:5529797', 'metadataPrefix': 'datacite'}),
    ('oai_get_dcat', {'verb': 'GetRecord', 'identifier': 'oai:zenodo.org:5529797', 'metadataPrefix': 'dcat'}),
    ('oai_get_marc', {'verb': 'GetRecord', 'identifier': 'oai:zenodo.org:5529797', 'metadataPrefix': 'marcxml'}),
    ('oai_listrec_day', {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'from': '2025-06-02', 'until': '2025-06-02'}),
    ('oai_listrec_dc_day', {'verb': 'ListRecords', 'metadataPrefix': 'oai_dc', 'from': '2025-06-02', 'until': '2025-06-02'}),
    ('oai_set_openaire_data', {'verb': 'ListIdentifiers', 'metadataPrefix': 'oai_dc', 'set': 'openaire_data'}),
]:
    t0 = time.time()
    d = http(O + '?' + urllib.parse.urlencode(params), cache=False)
    txt = d['text'] or ''
    n_rec = len(re.findall(r'<header', txt))
    tok = re.search(r'<resumptionToken[^>]*completeListSize="(\d+)"', txt)
    tok2 = re.search(r'<resumptionToken([^>]*)>([^<]*)<', txt)
    err = re.search(r'<error code="([^"]+)">([^<]*)<', txt)
    sets = re.findall(r'<setSpec>([^<]+)</setSpec>', txt)
    fmts = re.findall(r'<metadataPrefix>([^<]+)</metadataPrefix>', txt)
    row = {'name': name, 'url': d['url'], 'status': d['status'], 'n_headers': n_rec,
           'completeListSize': tok.group(1) if tok else None, 'token_attrs': tok2.group(1) if tok2 else None,
           'has_token': bool(tok2 and tok2.group(2)), 'oai_error': err.groups() if err else None,
           'n_sets_page': len(sets), 'sets_sample': sets[:30], 'formats': fmts, 'bytes': len(txt),
           'elapsed_s': round(time.time() - t0, 2),
           'ratelimit_headers': {k: v for k, v in d['headers'].items() if k.lower().startswith(('x-ratelimit', 'retry-after'))}}
    rows.append(row)
    log(name, d['status'], row['n_headers'], row['completeListSize'], row['oai_error'], fmts[:8], sets[:5])
    with open(os.path.join(OUT, 'probe.jsonl'), 'a') as f:
        f.write(json.dumps(row) + '\n')
    if name in ('oai_get_datacite', 'oai_get_dc', 'oai_sets', 'oai_formats', 'oai_identify'):
        with open(os.path.join(OUT, f'{name}.xml'), 'w') as f:
            f.write(txt[:400000])
# OAI set per fnirs community
for c in cs[:5]:
    d = http(O + '?' + urllib.parse.urlencode({'verb': 'ListRecords', 'metadataPrefix': 'oai_dc', 'set': 'user-' + c['slug']}), cache=False)
    txt = d['text'] or ''
    row = {'name': 'oai_community_' + c['slug'], 'url': d['url'], 'status': d['status'],
           'n_headers': len(re.findall(r'<header', txt)),
           'oai_error': (re.search(r'<error code="([^"]+)">([^<]*)<', txt) or [None]) and
           (re.search(r'<error code="([^"]+)">([^<]*)<', txt).groups() if re.search(r'<error code="([^"]+)">([^<]*)<', txt) else None)}
    rows.append(row)
    log(row)
    with open(os.path.join(OUT, 'probe.jsonl'), 'a') as f:
        f.write(json.dumps(row) + '\n')
# --- 9. burst: 40 quick requests to read rate-limit headers decrease (cheap query), interval 0.3 s
burst = []
for i in range(40):
    d = http(q('fNIRS', page=1 + (i % 5)) + f'&_b={i}', cache=False, interval=0.3, retries=0)
    burst.append({'i': i, 'status': d['status'], 'remaining': d['headers'].get('X-RateLimit-Remaining'),
                  'limit': d['headers'].get('X-RateLimit-Limit'), 'reset': d['headers'].get('X-RateLimit-Reset'),
                  'retry_after': d['headers'].get('Retry-After')})
with open(os.path.join(OUT, 'burst.json'), 'w') as f:
    json.dump(burst, f, indent=1)
log('burst', burst[0], burst[-1])
json.dump({'stats': STATS, 'n': len(rows)}, open(os.path.join(OUT, 'probe_summary.json'), 'w'), indent=1)
log('DONE', STATS)
