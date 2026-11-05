"""Part D: checksummed, resumable streaming downloads of VERIFIED_TS open datasets (one Job per lane).

    python3 download.py MANIFEST.jsonl LANE [--cap-tb N] [--floor-tb 20] [--threads 4]

MANIFEST rows: {cid, source, target_dir, total_bytes, files: [{name, url, size, checksum}]}; a Job takes rows whose
`lane` == LANE, smallest datasets first (largest last). Per file: stream to <path>.part (Range-resume when the server
supports it), hash while streaming (md5/sha256 from the repository; size-only when none is published), atomic rename on
match, mismatch -> <path>.bad-<stamp> kept aside and the file retried once. Per dataset: receipt.json (+ DONE when every
file verified). Global guards, checked before every dataset: free space on the group Ceph >= floor (default 20 TB,
PAUSED_FLOOR_<lane> written) and, only when --cap-tb is given, bytes claimed by all lanes <= cap (PAUSED_CAP_<lane>).
There is no default cap (the 2 TB default was lifted on 2026-11-03; it paused lanes on other lanes' claims).
"""
import concurrent.futures as cf
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from common import UA, log, R5, claim_key, dataset_identity, _ident_from_key  # noqa: E402,F401

MAN, LANE = (sys.argv[1], sys.argv[2]) if len(sys.argv) > 2 and not sys.argv[1].startswith('-') else (None, None)
args = sys.argv[3:] if MAN else []
CAP = float(args[args.index('--cap-tb') + 1]) * 1e12 if '--cap-tb' in args else float('inf')
FLOOR = float(args[args.index('--floor-tb') + 1]) * 1e12 if '--floor-tb' in args else 20e12
THREADS = int(args[args.index('--threads') + 1]) if '--threads' in args else 4
MAXDS = float(args[args.index('--max-dataset-gb') + 1]) * 1e9 if '--max-dataset-gb' in args else float('inf')
MINDS = float(args[args.index('--min-dataset-gb') + 1]) * 1e9 if '--min-dataset-gb' in args else 0
DATA = os.path.join(R5, 'data')
LEDGER = os.path.join(R5, 'download', 'ledger')
if MAN:
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(LEDGER, exist_ok=True)
host_lock = threading.Lock()
host_last = {}
HOST_IV = {'zenodo.org': 2.0, 'ndownloader.figshare.com': 1.0, 'files.osf.io': 1.5, 'datadryad.org': 3.0}


def claimed_identities(exclude_key=None):
    return {_ident_from_key(fn[:-6]) for fn in os.listdir(LEDGER) if fn.endswith('.claim') and fn[:-6] != exclude_key}


def committed_bytes():
    """Bytes claimed by every lane: sum of total_bytes of datasets with a claim file (started or done)."""
    tot = 0
    for fn in os.listdir(LEDGER):
        if fn.endswith('.claim'):
            try:
                tot += json.load(open(os.path.join(LEDGER, fn)))['total_bytes']
            except Exception:  # noqa: BLE001
                pass
    return tot


def free_bytes():
    s = os.statvfs(DATA)
    return s.f_bavail * s.f_frsize


def pace(url):
    h = urllib.parse.urlparse(url).netloc
    iv = HOST_IV.get(h, 0.2)
    with host_lock:
        w = host_last.get(h, 0) + iv - time.time()
        if w > 0:
            time.sleep(w)
        host_last[h] = time.time()


import urllib.parse  # noqa: E402


_UNSENDABLE = re.compile(r'[\s\x00-\x1f\x7f]|[^\x00-\x7f]')


def encode_url(u):
    """Percent-encode a manifest URL that carries raw repository paths (GitHub raw, Zenodo /files/<key>/content, OSF
    provider paths): spaces, control characters and non-ASCII make http.client raise InvalidURL / UnicodeEncodeError.
    URLs urllib can already send are returned unchanged (presigned/S3 URLs keep their exact form); existing %XX escapes
    are kept, so an already-encoded URL is never double-encoded."""
    if not _UNSENDABLE.search(u):
        return u
    u = u.replace('#', '%23')      # raw repository paths: '#' is part of a file name (download URLs carry no fragment)
    p = urllib.parse.urlsplit(u)
    return urllib.parse.urlunsplit(p._replace(path=urllib.parse.quote(p.path, safe="/%:@!$&'*+,;=-._~"),
                                              query=urllib.parse.quote(p.query, safe="=&%:/?@!$'*+,;-._~")))


RETRY_403_HOSTS = {'files.osf.io'}
RATE_LIMIT_MAX_WAIT = 1800          # s of 429 waiting per file before giving up (Dryad window was > 10 min)
RATE_LIMIT_PROBE = 120              # s between requests while rate-limited and no Retry-After is sent


def _retry_after(headers):
    """Retry-After in seconds (delta-seconds or HTTP-date), None when absent or unparsable."""
    v = headers.get('Retry-After') if headers else None
    if not v:
        return None
    try:
        return max(0, int(v))
    except ValueError:
        try:
            import email.utils
            return max(0, int(email.utils.parsedate_to_datetime(v).timestamp() - time.time()))
        except Exception:  # noqa: BLE001
            return None
CLIENT_ERRORS = (http.client.InvalidURL, UnicodeEncodeError, ValueError)


class BearerToken:
    """OAuth client_credentials token (Dryad API v2). Fetched on first use, refreshed after REFRESH_S or when the
    server answers 401. Values never appear in logs, results or repr()."""
    REFRESH_S = 9 * 3600

    def __init__(self, url, client_id, client_secret):
        self.url, self._cid, self._sec = url, client_id, client_secret
        self.value, self.t0 = None, 0.0
        self.lock = threading.Lock()

    def __repr__(self):
        return f'BearerToken({self.url}, fetched={bool(self.value)})'

    def get(self, force=False):
        with self.lock:
            if force or not self.value or time.time() - self.t0 > self.REFRESH_S:
                body = urllib.parse.urlencode({'grant_type': 'client_credentials', 'client_id': self._cid,
                                               'client_secret': self._sec}).encode()
                req = urllib.request.Request(self.url, data=body, headers={'User-Agent': UA})
                with urllib.request.urlopen(req, timeout=60) as r:
                    self.value = json.loads(r.read())['access_token']
                self.t0 = time.time()
                log('bearer token fetched for', urllib.parse.urlsplit(self.url).netloc)
            return self.value


def tokens_from_env(env=os.environ):
    """host -> BearerToken for repositories whose credentials are configured (Kubernetes Secret -> env)."""
    out = {}
    if env.get('DRYAD_CLIENT_ID') and env.get('DRYAD_SECRET_ID'):
        out['datadryad.org'] = BearerToken('https://datadryad.org/oauth/token', env['DRYAD_CLIENT_ID'], env['DRYAD_SECRET_ID'])
    return out


TOKENS = tokens_from_env()


class _DropAuthOnHostChange(urllib.request.HTTPRedirectHandler):
    """Dryad answers 302 to a presigned S3 URL; S3 rejects a second auth mechanism (400), and the token must not leave
    the API host anyway."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and urllib.parse.urlsplit(newurl).netloc != urllib.parse.urlsplit(req.full_url).netloc:
            new.headers.pop('Authorization', None)
            new.unredirected_hdrs.pop('Authorization', None)
        return new


_OPENER = urllib.request.build_opener(_DropAuthOnHostChange)


def algo(checksum):
    if not checksum:
        return None, None
    c = str(checksum)
    if ':' in c:
        a, v = c.split(':', 1)
        a = a.lower().replace('-', '')
        if a in ('md5', 'sha256', 'sha1'):
            return a, v.lower()
        return None, None
    if len(c) == 32:
        return 'md5', c.lower()
    if len(c) == 64:
        return 'sha256', c.lower()
    return None, None


def fetch_file(f, target):
    """Return dict(status, bytes, verified, algo, error)."""
    path = os.path.join(target, f['name'])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    a, want = algo(f.get('checksum'))
    size = f.get('size')
    if os.path.exists(path) and (size is None or os.path.getsize(path) == size):
        mk = path + '.verified'
        if os.path.exists(mk) or not a:
            return {'name': f['name'], 'status': 'skip_exists', 'bytes': os.path.getsize(path), 'verified': os.path.exists(mk)}
    part = path + '.part'
    last_err, n403, n401, rl_wait = '', 0, 0, 0
    attempt = -1
    while True:
        attempt += 1
        if attempt >= 6:
            break
        h = hashlib.new(a) if a else None
        start = os.path.getsize(part) if os.path.exists(part) else 0
        if size is not None and start > size:
            os.replace(part, part + '.oversize-%d' % int(time.time()))
            start = 0
        if h and start:
            with open(part, 'rb') as fh:
                for chunk in iter(lambda: fh.read(8 << 20), b''):
                    h.update(chunk)
        hdr = {'User-Agent': UA}
        if start:
            hdr['Range'] = f'bytes={start}-'
        pace(f['url'])
        tok = TOKENS.get(urllib.parse.urlsplit(f['url']).netloc)
        try:
            if tok:
                hdr['Authorization'] = 'Bearer ' + tok.get(force=n401 > 0)
            req = urllib.request.Request(encode_url(f['url']), headers=hdr)
            with _OPENER.open(req, timeout=300) as r:
                if start and r.status != 206:      # server ignored Range: restart from zero
                    start = 0
                    h = hashlib.new(a) if a else None
                    mode = 'wb'
                else:
                    mode = 'ab' if start else 'wb'
                with open(part, mode) as out:
                    while True:
                        chunk = r.read(8 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                        if h:
                            h.update(chunk)
        except urllib.error.HTTPError as e:
            if e.code == 401 and tok and n401 < 1:      # expired/revoked token: refresh once
                n401 += 1
                continue
            if e.code == 403 and urllib.parse.urlsplit(f['url']).netloc in RETRY_403_HOSTS and n403 < 2:
                n403 += 1                  # public OSF files: transient 403 at download time (16/16 recovered later)
                last_err = str(e)[:200]
                time.sleep(30 * n403)
                continue
            if e.code == 429 and rl_wait < RATE_LIMIT_MAX_WAIT:   # rate-limit window: wait, do not use up attempts
                ra = _retry_after(e.headers)
                w = ra if ra is not None else RATE_LIMIT_PROBE
                w = min(w, RATE_LIMIT_MAX_WAIT - rl_wait) or 1
                last_err = f'{str(e)[:120]} (Retry-After {ra})'
                log('rate limited', urllib.parse.urlsplit(f['url']).netloc, f['name'][:60], 'wait', w, 's')
                time.sleep(w)
                rl_wait += w
                attempt -= 1
                continue
            if e.code == 429:                                    # waited RATE_LIMIT_MAX_WAIT already: leave it for a later pass
                return {'name': f['name'], 'status': 'failed_retries', 'bytes': os.path.getsize(part) if os.path.exists(part) else 0,
                        'error': f'{str(e)[:120]} after {rl_wait} s of rate-limit waits'}
            if e.code in (400, 401, 403, 404, 410):          # client errors: retrying the same request cannot help
                return {'name': f['name'], 'status': f'http_{e.code}', 'bytes': 0, 'error': str(e)[:200]}
            last_err = str(e)[:200]
            time.sleep(max(_retry_after(e.headers) or 0, 10 * 2 ** attempt))
            continue
        except CLIENT_ERRORS as e:          # deterministic (bad URL form): retrying cannot help
            log('client error', f['name'], repr(e)[:160])
            return {'name': f['name'], 'status': 'client_error', 'bytes': 0, 'error': repr(e)[:200]}
        except Exception as e:  # noqa: BLE001
            last_err = repr(e)[:200]
            log('retry', f['name'], repr(e)[:120])
            time.sleep(10 * 2 ** attempt)
            continue
        got = os.path.getsize(part)
        if size is not None and got != size:
            log('size mismatch', f['name'], got, size)
            last_err = f'size mismatch: got {got} bytes, manifest {size}'
            if got < size:
                continue           # resume
            os.replace(part, part + '.bad-%d' % int(time.time()))
            continue
        if h and h.hexdigest() != want:
            os.replace(part, path + '.bad-%d' % int(time.time()))
            log('checksum mismatch', f['name'])
            if attempt >= 1:
                return {'name': f['name'], 'status': 'checksum_mismatch', 'bytes': got}
            continue
        os.replace(part, path)
        if h:
            open(path + '.verified', 'w').write(f'{a}:{want}\n')
        return {'name': f['name'], 'status': 'ok', 'bytes': got, 'verified': bool(h), 'algo': a}
    return {'name': f['name'], 'status': 'failed_retries', 'bytes': os.path.getsize(part) if os.path.exists(part) else 0,
            'error': last_err}


def main():
    rows = [json.loads(x) for x in open(MAN) if x.strip()]
    rows = [r for r in rows if r.get('lane') == LANE and MINDS < r['total_bytes'] <= MAXDS or (MINDS == 0 and r.get('lane') == LANE and r['total_bytes'] == 0)]
    rows.sort(key=lambda r: r['total_bytes'], reverse=bool(os.environ.get('LARGEST_FIRST')))   # helper lanes work from the other end
    log('lane', LANE, 'datasets', len(rows), 'bytes', sum(r['total_bytes'] for r in rows), 'cap', CAP, 'floor', FLOOR)
    for r in rows:
        key = claim_key(r['cid'])
        claim = os.path.join(LEDGER, key + '.claim')
        done = os.path.join(r['target_dir'], 'DONE')
        if os.path.exists(done):
            continue
        if os.path.exists(claim):
            try:
                owner = json.load(open(claim)).get('job')
            except Exception:  # noqa: BLE001
                owner = None
            pre = os.environ.get('TAKE_OVER_PREFIX')
            if owner and owner != os.environ.get('JOB_NAME') and not os.environ.get('TAKE_OVER_CLAIMS') and \
                    not (pre and owner.startswith(pre)):
                log('claimed by another Job, skip', r['cid'], owner)
                continue
        else:
            if dataset_identity(r['cid']) in claimed_identities(key) and not os.environ.get('TAKE_OVER_CLAIMS'):
                log('claimed under another cid spelling, skip', r['cid'])
                continue
            if CAP != float('inf') and committed_bytes() + r['total_bytes'] > CAP:
                open(os.path.join(R5, 'download', f'PAUSED_CAP_{LANE}'), 'w').write(
                    f"{time.strftime('%FT%TZ', time.gmtime())} cap {CAP} reached; next {r['cid']} {r['total_bytes']} bytes not started\n")
                log('CAP reached; stop before', r['cid'])
                break
            if free_bytes() - r['total_bytes'] < FLOOR:
                open(os.path.join(R5, 'download', f'PAUSED_FLOOR_{LANE}'), 'w').write(
                    f"{time.strftime('%FT%TZ', time.gmtime())} free {free_bytes()} - {r['total_bytes']} < floor {FLOOR}\n")
                log('FLOOR reached; stop before', r['cid'])
                break
            try:                          # exclusive create: two Jobs can never claim the same dataset
                fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o664)
            except FileExistsError:
                log('claimed concurrently by another Job, skip', r['cid'])
                continue
            with os.fdopen(fd, 'w') as fh:
                json.dump({'cid': r['cid'], 'total_bytes': r['total_bytes'], 'lane': LANE, 'job': os.environ.get('JOB_NAME'),
                           'time': time.strftime('%FT%TZ', time.gmtime())}, fh)
        os.makedirs(r['target_dir'], exist_ok=True)
        t0 = time.time()
        files = list({f['name']: f for f in r['files']}.values())     # listings can repeat a name: one writer per .part

        def safe_fetch(f):
            try:
                return fetch_file(f, r['target_dir'])
            except Exception as e:  # noqa: BLE001
                return {'name': f['name'], 'status': 'error', 'bytes': 0, 'error': repr(e)[:200]}
        with cf.ThreadPoolExecutor(THREADS) as ex:
            res = list(ex.map(safe_fetch, files))
        ok = all(x['status'] in ('ok', 'skip_exists') for x in res)
        rec = {'cid': r['cid'], 'target_dir': r['target_dir'], 'n_files': len(res), 'ok': ok,
               'bytes': sum(x.get('bytes') or 0 for x in res), 'verified_files': sum(1 for x in res if x.get('verified')),
               'failed': [x for x in res if x['status'] not in ('ok', 'skip_exists')][:50],
               'seconds': round(time.time() - t0), 'time': time.strftime('%FT%TZ', time.gmtime())}
        json.dump(rec, open(os.path.join(r['target_dir'], 'receipt.json'), 'w'), indent=1)
        with open(os.path.join(LEDGER, key + '.result.json'), 'w') as fh:
            json.dump(rec, fh)
        if ok:
            open(done, 'w').write(rec['time'] + '\n')
        log('dataset', r['cid'], 'ok' if ok else 'INCOMPLETE', rec['bytes'], 'bytes', rec['seconds'], 's')
    log('lane done', LANE)


if __name__ == '__main__':
    main()
