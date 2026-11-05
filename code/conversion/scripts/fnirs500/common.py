"""Shared helpers for the fnirs500 lane (Voyager Jobs only; stdlib only).

- HTTP with per-host pacing, Retry-After / X-RateLimit handling, bounded retries, and a pod-local response cache
  (/work/cache, gzip JSON per request) that is published to Ceph as new tar files every few minutes.
- fNIRS profile prefilter (harness.systematic_review.modality profile 'fnirs').
- Append-only JSONL writers on pod-local disk, copied to Ceph by the same publisher.
"""
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = 'eegdash-fnirs500/0.1 (mailto:b.aristimunha@gmail.com)'
WORK = os.environ.get('WORK_LOCAL', '/work')
CACHE = os.path.join(WORK, 'cache')
R5 = os.environ.get('R5', '/voyager/ceph/groups/sdp190/bpinto/fnirs500-20261103')
JOB = os.environ.get('JOB_NAME', 'local')
os.makedirs(CACHE, exist_ok=True)

DEFAULT_INTERVAL = {
    'zenodo.org': 1.1, 'api.figshare.com': 2.0, 'api.osf.io': 2.0, 'api.datacite.org': 0.5,
    'datadryad.org': 2.0, 'data.mendeley.com': 2.0, 'api.github.com': 7.0, 'www.ebi.ac.uk': 0.4,
    'huggingface.co': 1.0, 'www.kaggle.com': 3.0, 'physionet.org': 1.0, 'api.dandiarchive.org': 0.5,
    'openneuro.org': 0.5, 's3.amazonaws.com': 0.2, 'www.scidb.cn': 1.5, 'dataverse.harvard.edu': 1.0,
}
_last = {}
_lock = threading.Lock()
STATS = {'requests': 0, 'cache_hits': 0, 'errors': 0, 'by_status': {}, 'retry_after_waits': 0, 'ratelimit_headers': {}}


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def _host(url):
    return urllib.parse.urlparse(url).netloc


def _key(method, url, body):
    return hashlib.sha1(f'{method} {url} {body or ""}'.encode()).hexdigest()


def http(url, method='GET', body=None, headers=None, interval=None, cache=True, max_bytes=60_000_000, retries=5,
         timeout=90, accept=None, max_wait=900):
    """Return dict(status, headers, text, url, cached). Never raises for HTTP errors."""
    if isinstance(body, (dict, list)):
        body = json.dumps(body)
    k = _key(method, url, body)
    p = os.path.join(CACHE, k[:2], k + '.json.gz')
    if cache and os.path.exists(p):
        try:
            with gzip.open(p, 'rt') as f:
                d = json.load(f)
            STATS['cache_hits'] += 1
            d['cached'] = True
            return d
        except Exception:  # noqa: BLE001
            pass
    h = _host(url)
    iv = interval if interval is not None else DEFAULT_INTERVAL.get(h, 1.0)
    hdr = {'User-Agent': UA}
    if accept:
        hdr['Accept'] = accept
    if body is not None:
        hdr['Content-Type'] = 'application/json'
    hdr.update(headers or {})
    d = None
    for attempt in range(retries + 1):
        with _lock:
            wait = _last.get(h, 0) + iv - time.time()
            if wait > 0:
                time.sleep(wait)
            _last[h] = time.time()
        STATS['requests'] += 1
        try:
            req = urllib.request.Request(url, data=body.encode() if body else None, headers=hdr, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                txt = r.read(max_bytes).decode('utf-8', 'replace')
                d = {'status': r.status, 'headers': dict(r.headers), 'text': txt, 'url': url, 'final_url': r.geturl()}
        except urllib.error.HTTPError as e:
            try:
                txt = e.read(2_000_000).decode('utf-8', 'replace')
            except Exception:  # noqa: BLE001
                txt = ''
            d = {'status': e.code, 'headers': dict(e.headers or {}), 'text': txt, 'url': url}
        except Exception as e:  # noqa: BLE001
            d = {'status': None, 'headers': {}, 'text': repr(e), 'url': url}
        st = d['status']
        STATS['by_status'][str(st)] = STATS['by_status'].get(str(st), 0) + 1
        rl = {kk: vv for kk, vv in d['headers'].items() if kk.lower().startswith(('x-ratelimit', 'retry-after', 'ratelimit'))}
        if rl:
            STATS['ratelimit_headers'][h] = rl
        rem = d['headers'].get('X-RateLimit-Remaining') or d['headers'].get('x-ratelimit-remaining')
        reset = d['headers'].get('X-RateLimit-Reset') or d['headers'].get('x-ratelimit-reset')
        if rem is not None and reset is not None:
            try:
                if int(rem) < 3:
                    r_ = float(reset)
                    w = r_ - time.time() if r_ > 1e9 else r_
                    w = min(max(w, 1), 900)
                    log('ratelimit low', h, rem, 'sleep', round(w))
                    time.sleep(w)
            except ValueError:
                pass
        if st in (429, 500, 502, 503, 504) or st is None:
            ra = d['headers'].get('Retry-After') or d['headers'].get('retry-after')
            try:
                w = float(ra) if ra else min(5 * 2 ** attempt, 300)
            except ValueError:
                w = min(5 * 2 ** attempt, 300)
            STATS['retry_after_waits'] += 1
            if attempt < retries:
                log('retry', st, url[:150], 'wait', w)
                if w > max_wait:
                    d['text'] = (d.get('text') or '') + f' [retry-after {w}s > max_wait {max_wait}s: not waited]'
                    break
                time.sleep(min(w, max_wait))
                continue
        break
    if d['status'] is None or d['status'] >= 400:
        STATS['errors'] += 1
    if cache and d['status'] is not None and d['status'] < 500 and d['status'] != 429:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp'
        with gzip.open(tmp, 'wt') as f:
            json.dump(d, f)
        os.replace(tmp, p)
    d['cached'] = False
    return d


def jget(url, **kw):
    d = http(url, **kw)
    try:
        return d['status'], json.loads(d['text']), d
    except Exception:  # noqa: BLE001
        return d['status'], None, d


class Publisher:
    """Copies pod-local outputs to Ceph every `every` seconds (new files only, atomic rename)."""

    def __init__(self, local_out, ceph_out, every=300):
        self.local_out, self.ceph_out, self.every = local_out, ceph_out, every
        self.last = time.time()
        self.n = 0
        self.cache_seen = set()
        os.makedirs(local_out, exist_ok=True)
        os.makedirs(ceph_out, exist_ok=True)

    def maybe(self, force=False):
        if not force and time.time() - self.last < self.every:
            return
        self.last = time.time()
        for fn in os.listdir(self.local_out):
            src = os.path.join(self.local_out, fn)
            if os.path.isfile(src):
                dst = os.path.join(self.ceph_out, fn)
                shutil.copyfile(src, dst + '.part')
                os.replace(dst + '.part', dst)
        new = []
        for root, _, files in os.walk(CACHE):
            for fn in files:
                if fn.endswith('.json.gz') and fn not in self.cache_seen:
                    new.append(os.path.join(root, fn))
        if new:
            cdir = os.path.join(R5, 'cache')
            os.makedirs(cdir, exist_ok=True)
            self.n += 1
            dst = os.path.join(cdir, f'{JOB}-{self.n:04d}.tar')
            with tarfile.open(dst + '.part', 'w') as t:
                for f in new:
                    t.add(f, arcname=os.path.relpath(f, CACHE))
            os.replace(dst + '.part', dst)
            self.cache_seen.update(os.path.basename(f) for f in new)
        with open(os.path.join(self.ceph_out, f'stats-{JOB}.json.part'), 'w') as f:
            json.dump({**STATS, 'time': time.strftime('%FT%TZ', time.gmtime())}, f, indent=1)
        os.replace(os.path.join(self.ceph_out, f'stats-{JOB}.json.part'), os.path.join(self.ceph_out, f'stats-{JOB}.json'))


def restore_cache(prefixes=()):
    """Unpack earlier published cache tars (optionally only those whose name starts with a prefix)."""
    cdir = os.path.join(R5, 'cache')
    if not os.path.isdir(cdir):
        return 0
    n = 0
    for fn in sorted(os.listdir(cdir)):
        if fn.endswith('.tar') and (not prefixes or fn.startswith(tuple(prefixes))):
            try:
                with tarfile.open(os.path.join(cdir, fn)) as t:
                    t.extractall(CACHE)
                n += 1
            except Exception as e:  # noqa: BLE001
                log('cache tar fail', fn, e)
    return n


_PROFILE = None


def fnirs_profile():
    global _PROFILE
    if _PROFILE is None:
        snap = os.environ.get('SNAP')
        if snap and snap not in sys.path:
            sys.path.insert(0, snap)
        from harness.systematic_review import modality  # noqa: E402
        _PROFILE = modality.load_profile('fnirs')
    return _PROFILE


def strip_html(t):
    return re.sub(r'\s+', ' ', re.sub('<[^>]*>', ' ', t or '')).strip()


def fnirs_match(title, description='', extra=''):
    """(match: bool, families: list, reason). Profile matcher on title+description(+keywords)."""
    p = fnirs_profile()
    text = f'{title or ""} {strip_html(description)} {extra or ""}'
    ok = bool(p.matcher.search(text))
    fam = []
    try:
        ex = p.matcher.explain(text)
        fam = sorted({h[0] for h in ex['hits']})
    except Exception:  # noqa: BLE001
        pass
    reason = None
    if ok and p.require_human and p.animal_re.search(text) and not p.human_re.search(text):
        reason = 'nonhuman_only_wording'
    elif not ok:
        reason = 'no_fnirs_wording'
    return ok and reason is None, fam, reason


SIGNAL_EXT = {'snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'oxyproj', 'wl1', 'wl2', 'hdr', 'tri', 'evt', 'dat', 'nirx',
              'lsl', 'xdf', 'nwb', 'fif', 'set', 'tdms'}
STRONG_SIGNAL_EXT = {'snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'wl1', 'wl2', 'nirx', 'xdf'}


def ext_of(name):
    n = name.lower()
    for multi in ('.nii.gz', '.tar.gz', '.tsv.gz', '.snirf.gz'):
        if n.endswith(multi):
            return multi[1:]
    return n.rsplit('.', 1)[-1] if '.' in n.rsplit('/', 1)[-1] else ''


def write_jsonl(path, rows, mode='a'):
    with open(path, mode) as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')


def read_jsonl(path):
    out = []
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except Exception:  # noqa: BLE001
                        pass
    return out


# ---- dataset identity across cid spellings (doi:/dataverse:/dryad:doi:/leading ":"; case-insensitive)
def _ident_from_key(k):
    k = k.lower().lstrip('_')
    while True:
        m = re.match(r'^(doi|dataverse|dryad)_(.*)$', k)
        if m and re.match(r'^(10\.|doi_|dataverse_|dryad_)', m.group(2)):
            k = m.group(2)
        else:
            return k


def claim_key(cid):
    return cid.replace(':', '_').replace('/', '_')


def dataset_identity(cid):
    """One identity per dataset whatever the cid spelling: DOI-based cids (doi:, dataverse:, dryad:, leading ':',
    nested 'dryad:doi:') reduce to the lower-cased DOI; other cids are compared case-insensitively."""
    return _ident_from_key(claim_key(cid))


def opened_lookup(opened):
    """Return get(cid) -> opener decision for cid, or for another spelling of the same dataset (by dataset_identity)."""
    by_id = {}
    for k, v in opened.items():
        by_id.setdefault(dataset_identity(k), v)

    def get(cid):
        if cid in opened:
            return opened[cid]
        v = by_id.get(dataset_identity(cid))
        if v and v.get('dup_of') and dataset_identity(v['dup_of']) == dataset_identity(cid):
            return None                     # 'duplicate of my own other spelling' says nothing about the content
        return v
    return get
