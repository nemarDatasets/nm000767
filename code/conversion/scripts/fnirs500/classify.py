"""Part C (offline): merge candidates + file lists + peeks -> one class per candidate, dedupe, counts.

    python3 classify.py VERIFY_DIR

Writes VERIFY_DIR/verified.tsv, VERIFY_DIR/summary.json, VERIFY_DIR/gold_recall.tsv.
Classes: VERIFIED_TS, CONTAINER_TO_PEEK, DERIVED_ONLY, NO_DATA_FILES, UNLISTED, NOT_FNIRS, ANIMAL, GATED, DUPLICATE.
"""
import collections
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from common import fnirs_match, ext_of, read_jsonl, strip_html, opened_lookup  # noqa: E402
from verify import STRONG, CONTAINER, NONDATA, ARCHIVE, R  # noqa: E402

V = sys.argv[1]
cands = {c['cid']: c for c in read_jsonl(os.path.join(V, 'candidates.jsonl'))}
lists, peeks = {}, {}
for fn in sorted(os.listdir(os.path.join(V, 'lists'))):
    if fn.endswith('.jsonl'):
        for r in read_jsonl(os.path.join(V, 'lists', fn)):
            old = lists.get(r['cid'])
            if old and old.get('via') == 'c_resolve' and old.get('files'):
                continue          # resolved download URLs (resolve_urls.py) win over landing-page name scrapes
            if old and old.get('files') and not r.get('files'):
                continue          # never let an empty/failed re-listing hide an earlier file list
            if old and old.get('files') and r.get('files') and len(r['files']) < len(old['files']) and r.get('via') not in ('osf_children', 'c_resolve'):
                continue
            lists[r['cid']] = r
if os.path.isdir(os.path.join(V, 'peeks')):
    for fn in sorted(os.listdir(os.path.join(V, 'peeks'))):
        if fn.endswith('.jsonl'):
            for r in read_jsonl(os.path.join(V, 'peeks', fn)):
                if r['cid'] in peeks:
                    peeks[r['cid']] = {**peeks[r['cid']], 'peeks': (peeks[r['cid']].get('peeks') or []) + (r.get('peeks') or [])}
                else:
                    peeks[r['cid']] = r
# decisions of the container opener (open_containers.py decide -> VERIFY_DIR/opened/*.jsonl): files were downloaded and opened
OPENED = {}
if os.path.isdir(os.path.join(V, 'opened')):
    for fn in sorted(os.listdir(os.path.join(V, 'opened'))):
        if fn.endswith('.jsonl'):
            for r in read_jsonl(os.path.join(V, 'opened', fn)):
                OPENED[r['cid']] = r
OPENED_GET = opened_lookup(OPENED)     # also finds a decision recorded under another spelling of the same dataset
# landing pages that only mention file formats in prose (docs, forums, manuals, videos, tool projects): never signal evidence
DOC_LANDING = re.compile(r'(?i)mne\.tools|readthedocs|/forum/|/forums?\.|/community/|nitrc\.org/(?:projects|forum)|jove\.com|'
                         r'10\.3791/|easymanua\.ls|manualslib|nirx\.net|artinis\.com|cedalion|github\.io|/wiki/|/docs?/')

ANIMAL = re.compile(r'(?i)\b(rats?|mice|mouse|murine|piglets?|pigs?|swine|sheep|lambs?|ovine|monkeys?|macaques?|primates?|'
                    r'rabbits?|dogs?|canine|cats?|ferrets?|zebrafish|rodents?|marmosets?|neonatal lamb|bovine|horses?)\b')
HUMAN = re.compile(r'(?i)\b(human|participants?|subjects?|volunteers?|patients?|adults?|children|infants?|neonates?|'
                   r'newborns?|toddlers?|adolescents?|students?|men|women|healthy controls?|people|individuals|persons?)\b')
MUSCLE = re.compile(r'(?i)\b(muscle|muscular|vastus|gastrocnemius|forearm|biceps|quadriceps|tissue saturation index|'
                    r'skeletal|limb blood flow|flap|kidney|renal|splanchnic|tumou?r|breast|wound)\b')
BRAIN = re.compile(r'(?i)(brain|cortex|cortical|prefrontal|cerebral|neural|neuro|cognitive|cognition|hemodynamic response|'
                   r'haemodynamic response|fnirs|optical topography|hyperscanning|head|scalp|eeg)')
CHEMO = re.compile(r'(?i)\b(soil|wheat|grain|fruit|food|meat|milk|wood|plant|leaf|leaves|tea|coffee|seed|honey|olive|'
                   r'pharmaceutical tablets?|polymer|mineral|spectral library|chemometric|calibration transfer|corn|rice|'
                   r'tobacco|oil|beer|wine|fish fillet|hyperspectral|remote sensing|satellite|astronom|galax|asteroid|planet)\b')
DERIV_NAME = re.compile(r'(?i)(beta|glm|block[-_ ]?av|average|grand[-_ ]?mean|features?|connectivity|stats?|statistic|'
                        r'summary|results?|anova|t[-_]?map|contrast|activation|questionnaire|behaviou?r)')
PART = re.compile(r'(?i)(\d{1,4})\s+(?:\w+\s+){0,3}?(participants|subjects|volunteers|adults|children|infants|neonates|'
                  r'patients|individuals|students|dyads|pairs|healthy)')
GATED_TXT = re.compile(r'(?i)(available (?:up)?on (?:reasonable )?request|upon request|restricted access|data use agreement|'
                       r'controlled access|access request|embargo)')


def fnirs_text(c, l):
    t = ' '.join(x for x in [c.get('title') or '', l.get('title') or ''] if x)
    d = ' '.join(x for x in [strip_html(c.get('description') or ''), strip_html(l.get('description') or '')] if x)
    kw = ' '.join(str(k) for k in (c.get('keywords') or []) + (l.get('keywords') or []))
    if any(o in ('lit500', 'prevlit') for o in c.get('origins') or []):
        kw += ' ' + ' '.join(c.get('paper_titles') or [])     # cited as data source by an fNIRS paper
    return t, d, kw


def peek_verdict(p):
    """('ts'|'deriv'|'unknown', evidence) from peeks."""
    if not p:
        return None, ''
    ev = []
    deriv_hits = 0
    for x in p.get('peeks') or []:
        fname = x.get('file') or ''
        if re.search(r'(?i)toolbox|homer|install|nirs[-_ ]?kit|nirstorm|brainstorm|tutorial|example|demo|\bcode\b|scripts?\b|matlab|spm', fname):
            ev.append(f'ignored code/toolbox archive {fname[:60]}')
            continue
        if x.get('kind') not in ('zip', 'archhead', 'mat') and re.search(
                r'(?i)behav|questionnaire|survey|rating|pitch|spr_|reaction|accuracy|demograph|' + DERIV_NAME.pattern.replace('(?i)', ''), fname):
            ev.append(f'ignored table {fname[:60]}')
            deriv_hits += 1
            continue
        if x.get('deep') and x.get('kind') in ('csv', 'txt', 'tsv', 'dat', 'xlsx', 'hdr'):
            hb = [t for t in (x.get('hb_tokens') or []) + (x.get('nirs_in_head') or [])
                  if not re.match(r'^(channel|ch\s*\d+|source|detector|intensity|sampling period)$', t)]
            rows_ = x.get('total_lines') or x.get('n_rows') or 0
            if rows_ >= 1000 and (x.get('numeric_lines') or 0) >= 50 and hb:
                return 'ts', f"deep {x['kind']} {fname[:60]}: {rows_} rows, tokens {hb[:5]}"
            if x.get('status') == 200:
                ev.append(f"deep {x['kind']} {fname[:40]}: rows={rows_} tokens={hb[:3]}")
                if rows_ < 300:
                    deriv_hits += 1
            continue
        if x.get('kind') in ('zip', 'archhead'):
            mem = x.get('members') or []
            exts = collections.Counter(ext_of(m['name']) for m in mem)
            strong = [e for e in exts if e in STRONG]
            if strong or ({'wl1', 'wl2'} <= set(exts)):
                return 'ts', f"zip {x['file']}: members {dict((e, exts[e]) for e in strong or ['wl1', 'wl2'])}"
            if any(re.search(r'_nirs\.snirf$', m['name']) for m in mem):
                return 'ts', f"zip {x['file']}: BIDS nirs"
            if mem:
                ev.append(f"zip {x['file']}: {dict(exts.most_common(5))}")
        elif x.get('kind') == 'mat':
            vs = [v[0] for v in x.get('vars') or []]
            shapes = {v[0]: v[1] for v in x.get('vars') or []}
            big = any(isinstance(s, list) and s and max(s) >= 500 for s in shapes.values())
            if {'d', 'SD'} <= set(vs) or {'d', 't'} <= set(vs) or ('nirs' in ' '.join(vs).lower() and big):
                return 'ts', f"mat {x['file']}: Homer/.nirs variables {vs[:8]}"
            if big and re.search(r'(?i)hbo|hbr|oxy|deoxy|hb|data|signal|raw|od|intensity|conc|nirs|ts|timeseries', ' '.join(vs)):
                return 'ts', f"mat {x['file']}: vars {[(v, shapes[v]) for v in vs[:6]]}"
            if vs:
                ev.append(f"mat {x['file']}: vars {vs[:6]} big={big}")
                if not big:
                    deriv_hits += 1
        elif x.get('kind') in ('xdf', 'fif', 'edf', 'set', 'nwb', 'hdr', 'h5', 'hdf5') and (x.get('nirs_in_head') or
                any(re.match(r's\d+[-_]?d\d+|wavelength|optode', t) for t in x.get('hb_tokens') or [])):
            return 'ts', f"{x['kind']} {x['file']}: header {(x.get('nirs_in_head') or x.get('hb_tokens'))[:5]}"
        else:
            hb = [t for t in (x.get('hb_tokens') or []) if not re.match(r'^(channel|ch\s*\d+|source|detector|intensity|sampling period)$', t)]
            num = x.get('numeric_lines') or 0
            if (x.get('size') or 0) < 1_000_000:
                hb = []          # small tables (supplements, summaries) never count as recordings on their own
            if num >= 150 and hb:
                return 'ts', f"{x.get('kind')} {x['file']}: {num} numeric rows in 64 KB, header tokens {hb[:6]}"

            nl = x.get('n_lines_64k') or 0
            est = (x.get('size') or 0) * nl / 65536 if nl else 0
            if num >= 10 and est >= 1000 and hb:
                return 'ts', f"{x.get('kind')} {x['file']}: ~{int(est)} rows ({x.get('size')} bytes), header tokens {hb[:6]}"
            if x.get('status') in (200, 206):
                ev.append(f"{x.get('kind')} {x['file']}: rows={num} hb={hb[:4]} deriv={x.get('deriv_tokens')}")
                if num < 150 and (x.get('deriv_tokens') or not hb):
                    deriv_hits += 1
    if deriv_hits and not any('zip' in e for e in ev):
        return 'deriv', '; '.join(ev)[:400]
    return 'unknown', '; '.join(ev)[:400]


def is_tool(c, l, t, files, pev):
    if any(o.startswith(('gold:', 'rejected:')) for o in c.get('origins') or []):
        return False
    if re.search(r'(?i)example|demo\b|tutorial|toolbox|homer\d|nirs[-_ ]?toolbox|nirstorm|holohub|'
                 r'(^|/)spm/data', f"{t or ''} {c['cid']}"):
        return True                     # example/tutorial/toolbox releases, even when they say "data"
    if re.search(r'(?i)data(?:set|base)?s?(?![a-z])|recordings?|corpus|participants|subjects', t or ''):
        return False
    rt = (l.get('rtype') or c.get('rtype') or '')
    gh_release = bool(re.search(r'zip [^/\s]+/[^/\s]+-v?\d', pev or ''))
    n_sig = sum(1 for f in files or [] if ext_of(f.get('name') or '') in STRONG)
    m = re.search(r"members \{'(?:snirf|nirs|wl1|wl2|oxy\d)': (\d+)", pev or '')
    n_sig = max(n_sig, int(m.group(1)) if m else 0)
    toolish = re.search(r'(?i)toolbox|package|library|\bkit\b|pysnirf|snirf2bids|hypyp|fnirsr|preproc|interface|pipeline|software|'
                        r'\bv?\d+\.\d+(\.\d+)?\b|analysis|tutorial|simbox|assets', t or '')
    if c['cid'].startswith('github:') and n_sig < 40:
        return True
    if c['cid'].lstrip(':').startswith('url:') and re.search(r'(?i)github\.com|gitlab|tutorial|toolbox|homer|nirstorm|brainstorm|software|openfnirs\.org',
                                                            c['cid']):
        return True
    return bool((gh_release or rt == 'software' or toolish) and n_sig < 40)


rows = []
for cid, c in cands.items():
    l = lists.get(cid) or {}
    files = l.get('files') if l.get('files') is not None else c.get('files')
    t, d, kw = fnirs_text(c, l)
    ok, fam, reason = fnirs_match(t, d, kw)
    text = f'{t} {d} {kw}'
    exts = collections.Counter(ext_of(f.get('name') or '') for f in files or [])
    strong = sorted(e for e in exts if e in STRONG)
    nirx = {'wl1', 'wl2'} <= set(exts)
    bids = any(re.search(r'_nirs\.(snirf|json)$', f.get('name') or '') for f in files or [])
    data_ext = [e for e in exts if e not in NONDATA and e]
    size = sum((f.get('size') or 0) for f in files or [] if isinstance(f.get('size'), (int, float)))
    origins = c.get('origins') or []
    gold = [o for o in origins if o.startswith(('gold:', 'rejected:'))]
    access = (l.get('access') or c.get('access') or '')
    lic = l.get('license') or c.get('license') or ''
    st = l.get('status')
    pm = PART.findall(text)
    participants = max((int(n) for n, _ in pm if 1 < int(n) < 5000), default=None) if pm else None
    cls, why = None, ''
    pv, pev = peek_verdict(peeks.get(cid))
    if st == 'landing_html' and sum(n for e, n in exts.items() if e in STRONG) < 3 and not gold:
        strong, nirx = [], False
    if st == 'landing_html' and not gold and DOC_LANDING.search(f"{l.get('landing') or ''} {c.get('url') or ''} {cid}"):
        strong, nirx = [], False
        pv, pev = (None, '') if pv == 'ts' else (pv, pev)
    op = OPENED_GET(cid)
    if op:
        dec = op.get('decision')
        oev = f"opened {dec}: {op.get('evidence') or ''}"
        if dec == 'VERIFIED_TS' or (dec == 'DUPLICATE' and op.get('dup_of') in cands):
            pv, pev = 'ts', oev
        elif dec == 'DUPLICATE':
            pv, pev = 'unknown', oev + ' (duplicate target not among candidates)'
        elif dec == 'DERIVED_ONLY':
            pv, pev = 'deriv', oev
        elif dec == 'NO_TS':
            pv, pev = 'nots', oev
        elif dec == 'NO_DATA_FILES':
            pv, pev = 'nodata', oev
        elif dec == 'TOOL_SAMPLE':
            pv, pev = 'tool', oev
        elif dec == 'NOT_FNIRS':
            pv, pev = 'notfnirs', oev
        elif dec in ('AMBIGUOUS', 'UNREADABLE'):
            pv, pev = 'unknown', oev
        if dec in ('DERIVED_ONLY', 'NO_TS', 'NO_DATA_FILES', 'NOT_FNIRS', 'TOOL_SAMPLE') and not op.get('keep_strong'):
            strong, nirx, bids = [], False, False     # opened files / review overrule extension-only evidence
    nwb_dandi = c.get('group') == 'dandi' and 'nwb' in exts and ok
    if nwb_dandi and not pev:
        pv, pev = 'ts', 'NWB time-series files in an fNIRS dandiset'
    if pv == 'ts' and not ok and not gold and re.match(r'(csv|txt|dat|tsv|mat|xdf|fif|edf|set|nwb|hdr|h5|hdf5) ', pev or ''):
        pv, pev = 'unknown', 'table/container evidence without fNIRS wording: ' + (pev or '')
    signal = bool(strong or nirx or bids or pv == 'ts')
    species = ' '.join(c.get('species') or l.get('species') or [])
    if not ok and not signal and not gold:
        cls, why = 'NOT_FNIRS', reason or 'no_fnirs_wording'
        if re.search(r'nirs|near.?infrared', text, re.I) and CHEMO.search(text):
            why = 'chemometrics/remote-sensing NIR'
    elif reason == 'nonhuman_only_wording' or (ANIMAL.search(text) and not HUMAN.search(text) and not gold) or \
            (species and 'homo sapiens' not in species.lower() and 'human' not in species.lower()):
        cls, why = 'ANIMAL', (ANIMAL.search(text).group(0) if ANIMAL.search(text) else species)
    elif MUSCLE.search(text) and not BRAIN.search(re.sub(r'(?i)near.?infrared spectroscopy|nirs', '', text)) and not gold:
        cls, why = 'NOT_FNIRS', 'muscle/tissue oximetry: ' + MUSCLE.search(text).group(0)
    elif re.search(r'(?i)restricted|contributor review|credentialed', str(lic)):
        cls, why = 'GATED', 'licence/access: ' + str(lic)[:80]
    elif signal and not (op or {}).get('not_tool') and is_tool(c, l, t, files, pev):
        cls, why = 'TOOL_SAMPLE', 'software/toolbox release with example recordings: ' + (pev or str(strong))[:150]
    elif st == 'skipped_code_repo':
        cls, why = 'NO_DATA_FILES', 'code repository without dataset wording (not listed)'
    elif l.get('share_status') in ('RESTRICTED', 'EMBARGO') or l.get('can_view') is False:
        cls, why = 'GATED', f"ScienceDB shareStatus={l.get('share_status')} canView={l.get('can_view')}"   # every file 403
    elif st in (401, 403, 'gated_login') or re.search(r'(?i)restricted|embargo|private|gated|closed|controlled', str(access)) \
            or (files and all(f.get('restricted') for f in files)):
        cls, why = 'GATED', f'access={access or st}'
    elif signal and st == 'landing_html' and l.get('landing_gated_words') and not strong:
        cls, why = 'GATED', 'landing page lists files but asks for login/request'
    elif signal:
        cls = 'VERIFIED_TS'
        if st == 'landing_html':
            pev = 'landing page lists ' + ','.join(strong or ['wl1/wl2'])
        why = (f'signal files {strong}' if strong and st != 'landing_html' else (pev if st == 'landing_html' else
               ('NIRx wl1/wl2 set' if nirx else ('BIDS *_nirs' if bids else pev))))
    elif files is None or (st not in (200, 'from_prev_stage2', 'from_harvest') and not files):
        if GATED_TXT.search(text):
            cls, why = 'GATED', 'no public files; text: ' + GATED_TXT.search(text).group(0)
        else:
            cls, why = 'UNLISTED', f"no file list: {l.get('status')} {l.get('error') or ''}"[:200]
    elif not data_ext:
        cls, why = ('GATED', 'no files; ' + GATED_TXT.search(text).group(0)) if GATED_TXT.search(text) and not files else \
            ('NO_DATA_FILES', f'only {dict(exts.most_common(6))}' if files else 'empty file list')
    elif pv == 'notfnirs':
        cls, why = 'NOT_FNIRS', pev
    elif pv == 'tool':
        cls, why = 'TOOL_SAMPLE', pev
    elif pv == 'nots':
        cls, why = 'NO_TS', pev
    elif pv == 'nodata':
        cls, why = 'NO_DATA_FILES', pev
    elif pv == 'deriv':
        cls, why = 'DERIVED_ONLY', pev
    elif all(DERIV_NAME.search(f.get('name') or '') for f in files if ext_of(f.get('name') or '') in data_ext):
        cls, why = 'DERIVED_ONLY', 'file names: ' + '; '.join((f.get('name') or '') for f in files[:4])
    else:
        cls, why = 'CONTAINER_TO_PEEK', (pev or f'containers {sorted(data_ext)[:8]}')
    rows.append({'cid': cid, 'class': cls, 'why': why[:300], 'title': (t or '')[:200], 'fnirs_ok': ok, 'gold': ';'.join(gold),
                 'origins': ';'.join(sorted({o.split(':')[0] for o in origins})), 'group': c.get('group'),
                 'origins_all': ';'.join(sorted({':'.join(o.split(':')[:2]) if o.startswith(('h500', 'sat')) else o.split(':')[0]
                                                 for o in origins})),
                 'n_files': len(files or []), 'size_bytes': size, 'exts': ','.join(f'{e}:{n}' for e, n in exts.most_common(8)),
                 'license': str(lic)[:60], 'access': str(access)[:40], 'participants': participants or '',
                 'doi': c.get('doi') or '', 'conceptrecid': l.get('conceptrecid') or c.get('conceptrecid') or '',
                 'resolved_id': l.get('resolved_id') or '', 'related': ';'.join(str(x) for x in (l.get('related') or c.get('related') or []) if x)[:400],
                 'creators': ';'.join(str(x) for x in (l.get('creators') or c.get('creators') or []))[:200],
                 'articles': ';'.join(str(a) for a in (l.get('articles') or c.get('articles') or [])),
                 'landing': l.get('landing') or c.get('url') or '',
                 '_sig': (hash(tuple(sorted((os.path.basename(f.get('name') or ''), f.get('size')) for f in files or [] if f.get('size'))))
                          if files and sum(1 for f in files if f.get('size')) >= 2 and size > 1_000_000 else None)})

# ------------------------------------------------------------ dedupe
by = {r['cid']: r for r in rows}
rank = {'VERIFIED_TS': 0, 'CONTAINER_TO_PEEK': 1, 'GATED': 2, 'DERIVED_ONLY': 3, 'UNLISTED': 4, 'NO_DATA_FILES': 5,
        'NO_TS': 5, 'TOOL_SAMPLE': 6, 'ANIMAL': 7, 'NOT_FNIRS': 8, 'DUPLICATE': 9}


def mark_dup(r, of, why):
    if r['cid'] == of or by.get(of) is None:
        return
    r['dup_of'], r['dup_why'] = of, why
    r['class_before_dedupe'] = r['class']
    r['class'] = 'DUPLICATE'
    by[of]['origins_all'] = ';'.join(sorted(set(filter(None, (by[of].get('origins_all') or by[of]['origins']).split(';')))
                                           | set(filter(None, (r.get('origins_all') or r['origins']).split(';')))))
    if r['gold'] and r['gold'] not in by[of]['gold']:
        by[of]['gold'] = ';'.join(x for x in (by[of]['gold'], r['gold']) if x)


# zenodo: same concept -> keep newest record id
groups = collections.defaultdict(list)
for r in rows:
    if r['cid'].startswith('zenodo:'):
        key = r['conceptrecid'] or r['cid']
        groups[key].append(r)
        if r['resolved_id'] and r['resolved_id'] != r['cid'].split(':')[1]:
            groups[key].append(r)
for key, rs in groups.items():
    rs = sorted({id(x): x for x in rs}.values(), key=lambda x: (rank[x['class']], -int(x['cid'].split(':')[1] or 0)))
    for x in rs[1:]:
        mark_dup(x, rs[0]['cid'], 'zenodo concept ' + key)
# figshare collections vs their articles
for r in rows:
    if r['cid'].startswith('figshare_collection:') and r['articles']:
        for a in r['articles'].split(';'):
            if 'figshare:' + a in by and by['figshare:' + a]['class'] != 'DUPLICATE':
                mark_dup(by['figshare:' + a], r['cid'], 'member of collection')
# resolved DOI -> native identity present
for r in rows:
    if r['cid'].startswith('doi:') and r['landing']:
        m = re.search(r'zenodo\.org/(?:records?|doi)/?.*?(\d{5,})', r['landing']) or None
        for pat, pre in [(r'zenodo\.org/records?/(\d+)', 'zenodo:'), (r'figshare\.com/.*?/(\d{6,})(?:/\d+)?$', 'figshare:'),
                         (r'osf\.io/([a-z0-9]{5})', 'osf:'), (r'openneuro\.org/datasets/(ds\d+)', 'openneuro:')]:
            m = re.search(pat, r['landing'])
            if m and pre + m.group(1) in by:
                mark_dup(r, pre + m.group(1), 'DOI resolves to ' + pre + m.group(1))
# Dryad mirror on Zenodo
dry = {r['cid'].split(':', 1)[1]: r['cid'] for r in rows if r['cid'].startswith('dryad:')}
for r in rows:
    if r['cid'].startswith('zenodo:') and r['class'] != 'DUPLICATE':
        for rel in r['related'].split(';'):
            m = re.search(r'10\.5061/dryad\.[a-z0-9]+', rel.lower())
            if m and m.group(0) in dry:
                mark_dup(r, dry[m.group(0)], 'Dryad mirror')
# identical file signature (same file names + sizes) across records/repositories
sig = collections.defaultdict(list)
for r in rows:
    if r['class'] in ('NOT_FNIRS', 'DUPLICATE') or not r.get('_sig'):
        continue
    sig[r['_sig']].append(r)
for k, rs in sig.items():
    if len(rs) > 1:
        rs.sort(key=lambda x: (rank[x['class']], 0 if x['gold'] else 1, x['cid']))
        for x in rs[1:]:
            mark_dup(x, rs[0]['cid'], 'identical file names+sizes')
# NEMAR mirrors: on<6 digits> = OpenNeuro ds<6 digits>; nm ids with a known original (1103 lane, title-verified)
NEMAR_KNOWN = {'nm000175': 'zenodo:5529797', 'nm000156': 'figshare:28955456'}
for r in rows:
    m = re.search(r'nemar\.(on|nm)(\d{6})', r['cid'])
    if not m or r['class'] == 'DUPLICATE':
        continue
    orig = ('openneuro:ds' + m.group(2)) if m.group(1) == 'on' else NEMAR_KNOWN.get('nm' + m.group(2))
    if orig and orig in by:
        mark_dup(r, orig, 'NEMAR copy of ' + orig)
# GitHub mirrors of OpenNeuro (OpenNeuroDatasets/dsNNNNNN) and NEMAR (nemarDatasets/onNNNNNN) = the OpenNeuro dataset
for r in rows:
    m = re.match(r'github:(openneurodatasets/ds|nemardatasets/on)(\d{6})$', r['cid'])
    if not m or r['class'] == 'DUPLICATE':
        continue
    for orig in ('openneuro:ds' + m.group(2), 'github:openneurodatasets/ds' + m.group(2)):
        if orig in by and orig != r['cid']:
            mark_dup(r, orig, 'GitHub mirror of ' + orig)
            break
# a doi:-row whose DOI is carried by a native row (ScienceDB/Dataverse/... record) is the same dataset
by_doi = {}
for r in rows:
    if not r['cid'].startswith('doi:') and r['doi']:
        by_doi.setdefault('doi:' + re.sub(r'\.v\d+$', '', r['doi'].lower().replace('https://doi.org/', '')), r['cid'])
for r in rows:
    if r['cid'].startswith('doi:') and r['cid'] in by_doi and r['class'] != 'DUPLICATE':
        nat = by[by_doi[r['cid']]]
        keep, drop = (nat, r) if rank[nat['class']] <= rank[r['class']] else (r, nat)
        if drop['class'] != 'DUPLICATE':
            mark_dup(drop, keep['cid'], 'same DOI as ' + keep['cid'])
# exact same total bytes (> 10 MB, >= 5 files): copies / project vs component
szg = collections.defaultdict(list)
for r in rows:
    if r['class'] not in ('DUPLICATE', 'NOT_FNIRS') and int(r['size_bytes'] or 0) > 10_000_000 and int(r['n_files'] or 0) >= 5:
        szg[int(r['size_bytes'])].append(r)
for k, rs in szg.items():
    if len(rs) > 1:
        rs.sort(key=lambda x: (rank[x['class']], 0 if x['gold'] else 1, x['cid']))
        for x in rs[1:]:
            if x['class'] != 'DUPLICATE':
                mark_dup(x, rs[0]['cid'], 'identical total bytes')
# GitHub repo archived as a Zenodo release
for r in rows:
    m = re.search(r'zip ([^/\s]+)/([^/\s]+?)-v?\d', r['why'] or '')
    if r['cid'].startswith('zenodo:') and m:
        g = f'github:{m.group(1).lower()}/{m.group(2).lower()}'
        if g in by and by[g]['class'] != 'DUPLICATE':
            mark_dup(by[g], r['cid'], 'GitHub repo released on Zenodo')
# opened records whose signal files equal an already counted record's (decided by open_containers.py)
for cid, op in OPENED.items():
    if op.get('decision') == 'DUPLICATE' and cid in by and by[cid]['class'] != 'DUPLICATE' and op.get('dup_of') in by:
        mark_dup(by[cid], op['dup_of'], 'opened: identical signal files')
# normalized title (+ first creator when known)


def ntitle(t):
    t = re.sub(r'(?i)^(data from:|dataset:|supplementary (data|material) (for|of):?)', '', t or '')
    t = re.sub(r'[^a-z0-9]+', ' ', t.lower()).strip()
    return t


tg = collections.defaultdict(list)
for r in rows:
    if r['class'] in ('NOT_FNIRS', 'DUPLICATE'):
        continue
    nt = ntitle(r['title'])
    if len(nt.split()) >= 4:
        tg[nt].append(r)
for nt, rs in tg.items():
    if len(rs) < 2:
        continue
    rs.sort(key=lambda x: (rank[x['class']], 0 if x['gold'] else 1, -x['size_bytes']))
    for x in rs[1:]:
        if x['class'] != 'DUPLICATE':
            mark_dup(x, rs[0]['cid'], 'same normalized title')

# study groups (same first-creator surname + same participant count + shared title stem) -> report, not drop
for r in rows:
    fc = (r['creators'].split(';')[0].split(',')[0].split()[-1].lower() if r['creators'] else '')
    stem = ' '.join(ntitle(r['title']).split()[-4:])
    r['study_key'] = f"{fc}|{r['participants']}|{stem}" if fc and r['participants'] else r['cid']

cols = ['cid', 'class', 'why', 'title', 'fnirs_ok', 'gold', 'origins', 'origins_all', 'group', 'n_files', 'size_bytes', 'exts', 'license',
        'access', 'participants', 'doi', 'conceptrecid', 'creators', 'landing', 'dup_of', 'dup_why', 'class_before_dedupe',
        'study_key']
with open(os.path.join(V, 'verified.tsv') + '.tmp-' + str(os.getpid()), 'w', newline='') as f:
    w = csv.DictWriter(f, cols, delimiter='\t', extrasaction='ignore', lineterminator='\n')
    w.writeheader()
    for r in sorted(rows, key=lambda x: (rank[x['class']], x['group'], x['cid'])):
        w.writerow(r)
os.replace(os.path.join(V, 'verified.tsv') + '.tmp-' + str(os.getpid()), os.path.join(V, 'verified.tsv'))

# ------------------------------------------------------------ gold recall
gold_rows = [g for g in csv.DictReader((ln for ln in open(f'{R}/gold.tsv') if not ln.startswith('#')), delimiter='\t')]
from verify import norm_id  # noqa: E402
gr = []
for g in gold_rows:
    cid = norm_id('', g['identity'], g.get('doi', ''))
    r = by.get(cid)
    gr.append({'gold_n': g['gold_n'], 'name': g['name'], 'identity': g['identity'], 'cid': cid,
               'class': r['class'] if r else 'NOT_IN_CANDIDATES', 'why': r['why'] if r else '',
               'found_by_new_lanes': ';'.join(o for o in (cands.get(cid, {}).get('origins') or []) if not o.startswith(('gold:', 'rejected:')))})
with open(os.path.join(V, 'gold_recall.tsv') + '.tmp-' + str(os.getpid()), 'w', newline='') as f:
    w = csv.DictWriter(f, list(gr[0].keys()), delimiter='\t', lineterminator='\n')
    w.writeheader()
    w.writerows(gr)
os.replace(os.path.join(V, 'gold_recall.tsv') + '.tmp-' + str(os.getpid()), os.path.join(V, 'gold_recall.tsv'))

cnt = collections.Counter(r['class'] for r in rows)
by_src = collections.defaultdict(collections.Counter)
for r in rows:
    by_src[r['group']][r['class']] += 1
ver = [r for r in rows if r['class'] == 'VERIFIED_TS']
studies = {r['study_key'] for r in ver}
gold_names = collections.defaultdict(set)
for g in gr:
    gold_names[g['name']].add(g['class'])
summary = {'candidates': len(rows), 'by_class': dict(cnt), 'by_source': {k: dict(v) for k, v in by_src.items()},
           'verified_ts_unique_records': len(ver), 'verified_ts_study_groups': len(studies),
           'verified_ts_bytes': sum(r['size_bytes'] for r in ver),
           'verified_ts_open': sum(1 for r in ver if not re.search(r'(?i)restricted|embargo', r['access'])),
           'container_to_peek': cnt.get('CONTAINER_TO_PEEK', 0),
           'gold_datasets': len(gold_names),
           'gold_any_class': sum(1 for n, s in gold_names.items() if s - {'NOT_IN_CANDIDATES'}),
           'gold_verified_ts': sum(1 for n, s in gold_names.items() if 'VERIFIED_TS' in s),
           'gold_class': dict(collections.Counter(min(s, key=lambda x: rank.get(x, 9)) for s in gold_names.values())),
           'new_verified_ts': sum(1 for r in ver if not r['gold']),
           'lists': len(lists), 'peeks': len(peeks), 'opened': len(OPENED),
           'opened_verified_ts': sum(1 for r in ver if (r['why'] or '').startswith('opened VERIFIED_TS'))}
json.dump(summary, open(os.path.join(V, 'summary.json'), 'w'), indent=1)
print(json.dumps(summary, indent=1))
