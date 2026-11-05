"""Shared helpers for the fNIRS dataset -> paper linking lane (papers.py). Stdlib only.

Identifier extraction from free text, name/title normalisation, author overlap, paper-version and data-paper
detection. No network here.
"""
import csv
import html
import json
import os
import re
import unicodedata
from difflib import SequenceMatcher

R5 = os.environ.get('R5', '/voyager/ceph/groups/sdp190/bpinto/fnirs500-20261103')
P = os.environ.get('PAPERS_OUT', os.path.join(R5, 'papers'))
CENSUS = os.path.join(R5, 'census')

# DOI prefixes of data repositories (never a paper); OSF preprint servers (10.31234 psyarxiv, 10.31219 osf
# preprints, 10.31730 ...) are NOT here.
DATA_PREFIXES = ('10.5281/', '10.6084/', '10.17605/', '10.17632/', '10.5061/', '10.18112/', '10.7910/', '10.57745/',
                 '10.57782/', '10.57760/', '10.13026/', '10.48324/', '10.12751/', '10.21979/', '10.5683/', '10.17026/',
                 '10.25919/', '10.34973/', '10.15131/', '10.17863/', '10.4121/', '10.11588/', '10.26037/', '10.18150/',
                 '10.60593/', '10.25452/', '10.35097/', '10.34810/', '10.5524/', '10.24433/', '10.25740/',
                 '10.17044/', '10.17882/', '10.13039/', '10.7303/', '10.18738/', '10.15468/', '10.70112/', '10.82410/')
PREPRINT_PREFIXES = ('10.1101/', '10.64898/', '10.31234/', '10.31219/', '10.48550/', '10.21203/', '10.20944/', '10.2139/',
                     '10.36227/', '10.22541/', '10.31730/', '10.32942/', '10.31235/', '10.35542/', '10.31222/',
                     '10.21428/', '10.14293/', '10.1002/essoar', '10.31237/', '10.31236/', '10.33774/')
DATA_JOURNALS = ('scientific data', 'data in brief', 'gigascience', 'gigabyte', 'data', 'dataset papers',
                 'journal of open psychology data', 'brain data bulletin', 'scientific data journal')

DOI_RE = re.compile(r'10\.\d{4,9}/[^\s"\'<>\]\[(){},;|]+', re.I)
PMCID_RE = re.compile(r'\bPMC\d{5,9}\b')
PMID_RE = re.compile(r'(?:PMID|PubMed(?: ID)?)\s*[:#]?\s*(\d{6,9})', re.I)
PUBMED_URL_RE = re.compile(r'(?:pubmed\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pubmed)/(\d{6,9})', re.I)
ARXIV_RE = re.compile(r'arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})', re.I)


def clean_doi(d):
    if not d:
        return ''
    d = str(d).strip()
    d = re.sub(r'^(https?://)?(dx\.)?doi\.org/', '', d, flags=re.I)
    d = re.sub(r'^doi:\s*', '', d, flags=re.I)
    d = html.unescape(d)
    d = d.rstrip('.,;:)]}>\'"')
    d = re.sub(r'(\.|/)?(full|abstract|pdf|epdf|html|meta)$', '', d, flags=re.I) if re.search(r'/(full|pdf|abstract)$', d, re.I) else d
    d = re.sub(r'(&|#).*$', '', d)
    return d.lower()


def is_data_doi(d):
    return d.startswith(DATA_PREFIXES)


def is_preprint_doi(d):
    return d.startswith(PREPRINT_PREFIXES)


def extract_ids(text):
    """[(kind, value, snippet)] for DOIs, PMCIDs, PMIDs, arXiv ids in free text."""
    out = []
    if not text:
        return out
    t = html.unescape(str(text))
    for m in DOI_RE.finditer(t):
        d = clean_doi(m.group(0))
        if len(d) > 9:
            out.append(('doi', d, t[max(0, m.start() - 120):m.end() + 40]))
    for m in PMCID_RE.finditer(t):
        out.append(('pmcid', m.group(0), t[max(0, m.start() - 120):m.end() + 20]))
    for rx in (PMID_RE, PUBMED_URL_RE):
        for m in rx.finditer(t):
            out.append(('pmid', m.group(1), t[max(0, m.start() - 120):m.end() + 20]))
    for m in ARXIV_RE.finditer(t):
        out.append(('doi', '10.48550/arxiv.' + m.group(1).lower(), t[max(0, m.start() - 120):m.end() + 20]))
    return out


CITE_CUE = re.compile(r'(please cite|if you use|cite (our|the following|this)|described in|published in|accompan|'
                      r'associated (paper|publication|article)|related (paper|publication|article)|corresponding (paper|article)|'
                      r'reference(s)?:|publication:|paper:|article:|preprint|how to acknowledge|data descriptor|'
                      r'details (can be|are) found|for more (details|information)|original (paper|publication|study))', re.I)


def fold(s):
    s = unicodedata.normalize('NFKD', s or '')
    return ''.join(c for c in s if not unicodedata.combining(c)).lower()


STOP = set('a an the of for and in on to with from by during at as using via data dataset datasets database raw '
           'supplementary material materials study analysis fnirs nirs near infrared spectroscopy functional '
           'is are be this that its into vs versus between'.split())


def norm_title(t):
    t = fold(html.unescape(t or ''))
    t = re.sub(r'<[^>]+>', ' ', t)
    t = re.sub(r'^(data|dataset|raw data|supplementary data|supporting data|code and data|data and code|replication data|'
               r'source data|data set|research data)\s*(for|from|of|to|accompanying|supporting)?\s*[:\-]?\s*', '', t)
    t = re.sub(r'[^a-z0-9 ]+', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


def title_tokens(t):
    return [w for w in norm_title(t).split() if w not in STOP and len(w) > 1]


def title_sim(a, b):
    """max(token-set Dice, sequence ratio) on normalised titles, 0..1."""
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return 0.0
    ta, tb = set(title_tokens(a)), set(title_tokens(b))
    dice = 2 * len(ta & tb) / (len(ta) + len(tb)) if ta and tb else 0.0
    seq = SequenceMatcher(None, na, nb).ratio()
    contain = 0.0
    if len(na) > 25 and len(nb) > 25 and (na in nb or nb in na):
        contain = 0.9
    return round(max(dice, seq, contain), 3)


def surname_of(name):
    """(surname, first initial) from 'Last, First', 'First Last', 'F. Last'."""
    n = fold(html.unescape(name or '')).strip()
    n = re.sub(r'\(.*?\)', ' ', n)
    if not n or n in ('unknown',):
        return None
    if ',' in n:
        last, first = n.split(',', 1)
    else:
        parts = n.split()
        if len(parts) == 1:
            last, first = parts[0], ''
        else:
            last, first = parts[-1], ' '.join(parts[:-1])
    last = re.sub(r'[^a-z\- ]', '', last).strip()
    first = re.sub(r'[^a-z ]', '', first).strip()
    if len(last) < 2:
        return None
    return last.split()[-1] if ' ' in last else last, (first[:1] if first else '')


def split_creators(s):
    if not s or s == 'unknown':
        return []
    s = str(s)
    parts = [p.strip() for p in re.split(r';|\band\b|\|', s) if p.strip()]
    if len(parts) == 1 and s.count(',') >= 2:      # 'A B, C D, E F'
        parts = [p.strip() for p in s.split(',')]
    return [p for p in parts if p and p.lower() not in ('unknown', 'et al', 'et al.')]


COMMON = {'li', 'wang', 'zhang', 'liu', 'chen', 'yang', 'huang', 'zhao', 'wu', 'zhou', 'xu', 'sun', 'ma', 'zhu', 'hu',
          'guo', 'he', 'lin', 'gao', 'luo', 'kim', 'lee', 'park', 'choi', 'jung', 'nguyen', 'tran', 'singh', 'kumar'}


def author_overlap(creators, authors):
    """(n_matching_people, matched_surnames). Common surnames need a matching first initial."""
    cs = [surname_of(c) for c in creators]
    as_ = [surname_of(a) for a in authors]
    cs = [c for c in cs if c]
    as_ = [a for a in as_ if a]
    hit = []
    for (cl, cf) in cs:
        for (al, af) in as_:
            if cl == al or (len(cl) > 4 and (cl.replace('-', '') == al.replace('-', ''))):
                if cl in COMMON and cf and af and cf != af:
                    continue
                if cl in COMMON and (not cf or not af):
                    continue
                hit.append(cl)
                break
    return len(set(hit)), sorted(set(hit))


def write_csv(path, rows, cols):
    tmp = path + '.part'
    with open(tmp, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            w.writerow({k: ('' if r.get(k) is None else r.get(k)) for k in cols})
    os.replace(tmp, path)


def read_rows():
    rows = list(csv.DictReader(open(os.path.join(CENSUS, 'fnirs_datasets_curated.csv'))))
    only = os.environ.get('ONLY')
    if only:
        rows = [r for r in rows if r['cid'] in only.split(',')]
    lim = int(os.environ.get('LIMIT') or 0)
    return rows[:lim] if lim else rows


def jl(path):
    out = []
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except Exception:  # noqa: BLE001
                    pass
    return out


def reconstruct_abstract(inv):
    if not inv:
        return ''
    pos = []
    for w, ps in inv.items():
        for p in ps:
            pos.append((p, w))
    return ' '.join(w for _, w in sorted(pos))
