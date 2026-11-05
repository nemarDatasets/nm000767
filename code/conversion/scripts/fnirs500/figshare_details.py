"""Prioritised figshare detail calls (description, licence, files) for harvest hits whose title or query is fNIRS-specific.

    python3 figshare_details.py R5/harvest      -> R5/harvest/figshare_details.records.jsonl
The full harvest Job (f500-h-figshare-*) details all 17k hits in arrival order (~7 h); this Job does the ~3.6k
relevant ones first. Non-dataset item types (figure, journal contribution, media, preprint, thesis, poster) are skipped.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from common import jget, log, Publisher, fnirs_match, strip_html, read_jsonl, WORK  # noqa: E402

H = sys.argv[1]
LOCAL = os.path.join(WORK, 'out')
pub = Publisher(LOCAL, H, every=240)
SPEC = {'fNIRS', 'functional near-infrared spectroscopy', 'snirf', 'NIRx', 'NIRSport', 'hyperscanning', 'EEG-fNIRS', 'fNIRS-EEG',
        'oxy4', 'oxy3', 'Artinis', 'NIRScout', 'OxyMon', 'OctaMon', 'NIRSIT', 'ETG-4000', 'LABNIRS', 'Homer2', 'Homer3',
        'MNE-NIRS', 'Kernel Flow'}
L = re.compile(r'(?i)nirs|near.?infrared|hemodynam|haemodynam|oxygenat|hyperscan|optical (topograph|imaging|tomograph)|\bhbo|fnir|diffuse optical')
BAD = {'figure', 'journal contribution', 'media', 'preprint', 'thesis', 'conference contribution', 'poster', 'presentation'}


def specq(r):
    for q in r['queries']:
        t = q.split('|')[0]
        if t.startswith(':') or t.strip('"') in SPEC:
            return True
    return False


rs = read_jsonl(os.path.join(H, 'figshare.records.jsonl'))
sel = [r for r in rs if 'description' not in r and r.get('defined_type') not in BAD and (specq(r) or L.search(r.get('title') or ''))]
sel.sort(key=lambda r: (not specq(r), not L.search(r.get('title') or '')))
if os.environ.get('REVERSE'):
    sel = sel[::-1][:int(os.environ.get('REVERSE_N', '1800'))]
log('selected', len(sel), 'of', len(rs))
fn = os.path.join(LOCAL, os.environ.get('OUTNAME', 'figshare_details') + '.records.jsonl')
for i, r in enumerate(sel):
    coll = r['id'].startswith('figshare_collection:')
    aid = r['id'].split(':', 1)[1]
    st, j, d = jget(f'https://api.figshare.com/v2/{"collections" if coll else "articles"}/{aid}', interval=float(os.environ.get('IV', '1.2')))
    if st == 200 and isinstance(j, dict):
        r['description'] = strip_html(j.get('description'))[:6000]
        r['keywords'] = j.get('tags') or []
        r['license'] = (j.get('license') or {}).get('name')
        r['files'] = [{'name': f.get('name'), 'size': f.get('size'), 'md5': f.get('computed_md5') or f.get('supplied_md5'),
                       'url': f.get('download_url')} for f in (j.get('files') or [])]
        r['is_embargoed'] = j.get('is_embargoed')
        r['defined_type'] = j.get('defined_type_name') or r.get('defined_type')
        if coll:
            st2, j2, _ = jget(f'https://api.figshare.com/v2/collections/{aid}/articles?page_size=1000', interval=1.2)
            r['articles'] = [a.get('id') for a in (j2 or [])] if st2 == 200 and isinstance(j2, list) else None
    else:
        r['detail_status'] = st
    ok, fam, reason = fnirs_match(r.get('title', ''), r.get('description', ''), ' '.join(r.get('keywords') or []))
    r['fnirs_ok'], r['fnirs_families'], r['fnirs_reason'] = ok, fam, reason
    r['source'] = 'figshare'
    with open(fn, 'a') as f:
        f.write(json.dumps(r, ensure_ascii=False) + '\n')
    if i % 100 == 0:
        log('details', i, len(sel), sum(1 for x in sel[:i + 1] if x.get('fnirs_ok')))
    pub.maybe()
pub.maybe(force=True)
log('DONE', len(sel))
