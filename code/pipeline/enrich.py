"""Enrich a BIDS-NIRS NEMAR deposit with sourcedata/, code/, the OA paper and QC (Bruno 5 Nov 2026 10:52 UTC).

prepare  builds a stage directory for one dataset, read-only on the originals and on the deposited tree:
         - sourcedata/<repository>_<id>/<relpath>: every original file of the release, exactly as downloaded (same relative
           paths). Payloads are NOT copied: annex.tsv lists (tree path, original path, git-annex SHA256E key, size, sha256,
           md5); the commit step hardlinks the original into the annex object store. Download receipts/markers of our own
           downloader (DONE, receipt.json, *.verified, *.part*) are not part of the release and are left out; their
           repository checksums are compared and listed in the manifest.
         - privacy screen of every original file (archives member by member): files with a direct identifier (e-mail address
           outside documentation, phone number, identifier keyword, a source code the conversion pseudonymised, EDF patient
           field with a name or birth date, camera photograph, audio/video) are excluded and listed by reason class only
           (never the matched text). Dates/times inside the released files are counted, not excluded (date-only results are
           not direct identifiers; the BIDS tree itself carries none).
         - sourcedata/README, sourcedata/<repository>_<id>/MANIFEST.tsv (path, bytes, sha256, md5, repository checksum,
           match), sourcedata/<repository>_<id>/EXCLUDED.tsv, sourcedata/LICENCE-source.txt, sourcedata/paper/ (when the
           paper licence allows it, see enrich_paper.py).
         - code/conversion/: converter snapshot of the commit that wrote the tree, the dataset config, the census/plan inputs
           of this dataset, gate/QC/deposit scripts, run.sh (reproduce from sourcedata/), requirements.txt;
           code/review/: review + verification files and the gate report; code/qc/: units.json, channels.json,
           recordings.tsv, PNGs.
         - README section, dataset_description.json ReferencesAndLinks (+paper DOI), CHANGES with version x.y.z+1.
commit   builds the new commit on top of origin/main with a temporary index (no checkout, the deposited work tree and its
         adjusted branch stay untouched), hardlinks originals into .git/annex/objects (verified inode/size), writes
         pointer files; prints the commit id. Pushing / S3 upload / verification are done by bin/enrich_one.sh.

usage: python -m fnirs_bids.enrich prepare --id ID --stage DIR [--tree T] [--workers 8]
       python -m fnirs_bids.enrich commit  --id ID --stage DIR --tree T --base <origin/main sha>
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import glob
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

R5 = '/voyager/ceph/groups/sdp190/bpinto/fnirs500-20261103'
R6 = '/voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104'
CENSUS = f'{R5}/census/fnirs_datasets_papers.csv'
RECDIR = f'{R5}/census/measure3/rec'
HERE = os.path.dirname(os.path.abspath(__file__))
ENRICH_VERSION = 'enrich-1'

# ---------------------------------------------------------------- source inventory
MARKER_NAMES = {'DONE', 'receipt.json', 'FAILED', 'LOCK'}
MARKER_RX = re.compile(r'(\.verified|\.part(\.[^/]*)?|\.part\.bad-\d+|\.bad-\d+|\.tmp|\.aria2|\.partial)$')


def is_marker(rel):
    b = os.path.basename(rel)
    return b in MARKER_NAMES or bool(MARKER_RX.search(b))


def inventory(src):
    """[(rel, size)] of original files (regular files, no symlinks, no markers); markers listed separately."""
    files, markers, odd = [], [], []
    for dp, dns, fns in os.walk(src):
        dns.sort()
        for f in sorted(fns):
            p = os.path.join(dp, f)
            rel = os.path.relpath(p, src)
            if '.git' in rel.split(os.sep):
                odd.append((rel, 'git_metadata_path'))
                continue
            if os.path.islink(p):
                odd.append((rel, 'symlink'))
                continue
            if not os.path.isfile(p):
                odd.append((rel, 'not_regular'))
                continue
            (markers if is_marker(rel) else files).append((rel, os.path.getsize(p)))
    return files, markers, odd


def repo_checksum(src, rel):
    """checksum recorded by our downloader from the repository listing: '<file>.verified' = 'md5:<hex>' / 'sha256:<hex>'."""
    v = os.path.join(src, rel + '.verified')
    try:
        t = open(v).read().strip()
    except OSError:
        return None
    m = re.match(r'^(md5|sha1|sha256|sha512)[:=]([0-9a-fA-F]+)$', t)
    return (m.group(1), m.group(2).lower()) if m else ('unparsed', '')


def hash_file(p, bs=8 << 20):
    s, m = hashlib.sha256(), hashlib.md5()
    with open(p, 'rb') as fh:
        while True:
            b = fh.read(bs)
            if not b:
                break
            s.update(b)
            m.update(b)
    return s.hexdigest(), m.hexdigest()


def annex_ext(name):
    """git-annex SHA256E extension (Backend/Utilities.hs selectExtension: leading dots dropped, takeExtensions split on '.',
    from the end while each part is <= 4 bytes, parts with ASCII non-alphanumerics dropped, at most 2 kept);
    checked against `git annex examinekey --migrate-to-backend=SHA256E` in tests."""
    b = os.path.basename(name).lstrip('.')
    i = b.find('.')
    if i < 0:
        return ''
    parts = b[i:].encode('utf-8', 'surrogateescape').split(b'.')
    tw = []
    for e in reversed(parts):
        if len(e) > 4:
            break
        tw.append(e)
    valid = [e for e in tw if all(c > 127 or chr(c).isalnum() or c == 46 for c in e)][:2]
    return ''.join('.' + e.decode('utf-8', 'surrogateescape') for e in reversed(valid) if e)


def annex_key(sha, size, name):
    return f'SHA256E-s{size}--{sha}{annex_ext(name)}'


# ---------------------------------------------------------------- privacy screen of originals
TEXT_EXT = {'.txt', '.csv', '.tsv', '.json', '.hdr', '.evt', '.inf', '.xml', '.m', '.py', '.r', '.rmd', '.ipynb', '.md',
            '.log', '.set_', '.vhdr', '.vmrk', '.ini', '.cfg', '.yaml', '.yml', '.html', '.htm', '.tex', '.wl1', '.wl2',
            '.dat_txt', '.tri', '.trg', '.mrk', '.probe', '.sd', '.lsl', '.nirx', '.tpl', '.prb', '.sh', '.bat', '.js',
            '.rtf', '.mtg', '.txt_', '.sav_txt', '.bidsignore', '.gitignore', '.gitattributes', '.cff', '.bib', '.ris'}
HDF_EXT = {'.snirf', '.h5', '.hdf5', '.nwb', '.he5'}
MAT_EXT = {'.mat', '.nirs', '.fig'}
ZIP_EXT = {'.zip', '.xlsx', '.docx', '.pptx', '.odt', '.ods', '.xlsm'}
EDF_EXT = {'.edf', '.bdf', '.rec'}
MEDIA_EXCLUDE = {'.mp4', '.avi', '.mov', '.mkv', '.wmv', '.webm', '.flv', '.m4v', '.mpg', '.mpeg', '.3gp', '.wav', '.mp3',
                 '.m4a', '.aac', '.flac', '.ogg', '.wma', '.aiff'}
PHOTO_EXT = {'.jpg', '.jpeg', '.heic', '.heif', '.tif', '.tiff', '.cr2', '.nef', '.dng'}
DOC_NAME = re.compile(r'(?i)(readme|licen[cs]e|citation|description|manual|codebook|dictionary|about|info|notice|changes|'
                      r'metadata|datacite|\.cff$|\.pdf$|\.md$|\.docx?$|\.rtf$|\.html?$)')
EMAIL = re.compile(r'[\w.+-]+@[\w-]+\.[A-Za-z][\w.]*')
ALLOW_EMAIL = re.compile(r'(?i)@(users\.noreply\.github\.com|example\.(com|org)|mathworks\.com|python\.org)$')
PHONE = re.compile(r'(?<![\d.,-])(?:\(\d{3}\)\s?\d{3}-\d{4}|\d{3}-\d{3}-\d{4}|\+\d{1,3}[ -]\d{2,4}[ -]\d{3,4}[ -]\d{3,4})(?![\d.,-])')
KEYWORD = re.compile(r'(?i)\b(MRN|medical record number|patient name|date of birth|birthdate|social security|DOB\s*[:=])')
DATE_RX = [re.compile(r'(?<!\d)(?:19|20)\d\d[-_/.](?:0[1-9]|1[0-2])[-_/.]\d\d(?!\d)'),
           re.compile(r'(?<!\d)\d{1,2}[./-](?:0?[1-9]|1[0-2])[./-](?:19|20)\d\d(?!\d)'),
           re.compile(r'(?i)\b\d{1,2}[- ](?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*[- ](?:19|20)?\d\d\b')]
# NIRx/Hitachi/Shimadzu header fields that hold a person's name (value non-empty -> direct identifier)
NAME_FIELD = re.compile(r'(?im)^[ \t]*(?:(?:subject|patient|participant|operator)[ _]?name|name[ _]of[ _]subject|first[ _]?name|'
                        r'last[ _]?name|surname|given[ _]?name)[ \t]*[=:,\t][ \t]*"?([^"\r\n,\t]{2,})|^[ \t]*name[ \t]*[=,][ \t]*"?([^"\r\n,\t]{2,})"?[ \t]*,?[ \t]*$')
NAME_EMPTY = re.compile(r'(?i)^(n/?a|none|unknown|anonymous|anon|x+|-+|\?+|0|default|subject|participant|test|\s*)$')
MAX_TEXT = 64 << 20
MAX_MEMBER = 512 << 20


CODE_EXT = {'.m', '.py', '.r', '.rmd', '.ipynb', '.js', '.sh', '.bat', '.psyexp', '.html', '.htm', '.c', '.cpp', '.h', '.java',
            '.jl', '.ps1', '.tex', '.bib', '.yaml', '.yml', '.cfg', '.ini', '.lua', '.pl', '.mlx', '.sql', '.css', '.ts', '.go',
            '.rs', '.cs', '.vb', '.osexp', '.opensesame', '.sce', '.pcl', '.ebs', '.ebs2', '.es', '.es2', '.exp', '.toml', '.qmd'}
NAME_EXT = {'.csv', '.tsv', '.txt', '.hdr', '.inf', '.evt', '.dat', '', '.log', '.set_'}


def doc_or_code(name):
    # version-control metadata of the authors' code (.git/config, .git/logs: developer names / e-mails) counts as code
    parts = name.replace('\\', '/').split('/')
    return (bool(DOC_NAME.search(os.path.basename(name))) or os.path.splitext(name.lower())[1] in CODE_EXT
            or any(p in ('.git', '.svn', '.hg') for p in parts[:-1]))


def scan_text_blob(txt, tokens, is_doc, names=False):
    """reason classes found in a text (never the values). In documentation / program code an e-mail address, phone number or
    identifier keyword is the authors' text (contact, variable names), counted as *_doc and not excluding; person-name header
    fields are only read in data/header text files (names=True)."""
    r = Counter()
    for m in EMAIL.finditer(txt):
        if not ALLOW_EMAIL.search(m.group(0)):
            r['email_doc' if is_doc else 'email'] += 1
    r['phone_doc' if is_doc else 'phone'] += len(PHONE.findall(txt))
    r['keyword_doc' if is_doc else 'keyword'] += len(KEYWORD.findall(txt))
    if names and not is_doc:
        for m in NAME_FIELD.finditer(txt[:1 << 20]):
            v = (m.group(1) or m.group(2) or '').strip()
            # codes with digits (Subject01, P003) are not names; pseudonymised codes are caught as forbidden tokens
            if not NAME_EMPTY.match(v) and not re.search(r'\d', v) and re.search(r'[A-Za-z]{2,}', v):
                r['name_field'] += 1
    low = txt.lower()
    for t in tokens:
        if t and re.search(r'(?<![a-z0-9])' + re.escape(t) + r'(?![a-z0-9])', low):
            r['forbidden_token'] += 1
    for rx in DATE_RX:
        r['date'] += len(rx.findall(txt))
    return +r


TLD = (r'(?:com|org|net|edu|gov|mil|int|info|io|eu|us|uk|de|fr|it|nl|es|ch|at|be|se|no|dk|fi|jp|cn|kr|au|ca|br|in|ru|pl|cz|pt|'
       r'ie|il|tw|hk|sg|nz|mx|ar|tr|gr|hu|ro|sk|si|hr|lt|lv|ee|is|lu|za)')
EMAIL_STRICT = re.compile(r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]{1,40}@(?:[A-Za-z0-9-]{2,30}\.){1,4}' + TLD + r'(?![A-Za-z0-9])')
KEYWORD_PHRASE = re.compile(r'(?i)\b(medical record number|patient name|date of birth|social security)\b')


def scan_binary_text(txt, tokens):
    """strings recovered from binary signal data: random byte runs look like e-mails / keywords, so only strict e-mail
    addresses (common TLDs), identifier phrases and forbidden tokens of >= 3 characters count; no dates / phones."""
    r = Counter()
    for m in EMAIL_STRICT.finditer(txt):
        if not ALLOW_EMAIL.search(m.group(0)):
            r['email'] += 1
    r['keyword'] += len(KEYWORD_PHRASE.findall(txt))
    low = txt.lower()
    for t in tokens:
        if t and len(t) >= 3 and re.search(r'(?<![a-z0-9])' + re.escape(t) + r'(?![a-z0-9])', low):
            r['forbidden_token'] += 1
    return +r


def ascii_strings(b, n=6):
    return ' '.join(x.decode('ascii', 'replace') for x in re.findall(rb'[\x20-\x7e]{%d,}' % n, b))


def mat_strings(b):
    """printable strings of a MAT v5 file including zlib-compressed elements (UTF-16 char arrays too)."""
    import zlib
    parts = [b[:116]]
    body = b[128:] if b[:6] == b'MATLAB' else b
    i = 0
    while i + 8 <= len(body):
        typ = int.from_bytes(body[i:i + 4], 'little')
        n = int.from_bytes(body[i + 4:i + 8], 'little')
        if typ >> 16:  # small data element
            i += 8
            continue
        chunk = body[i + 8:i + 8 + n]
        if typ == 15:
            try:
                chunk = zlib.decompress(chunk)
            except zlib.error:
                pass
        parts.append(chunk)
        i += 8 + n + ((8 - n % 8) % 8 if typ != 15 else 0)
        if n == 0:
            break
    asc, u16 = [], []
    for c in parts:
        asc.append(ascii_strings(c, 4))
        try:
            u = re.findall(rb'(?:[\x20-\x7e]\x00){3,}', c)
            u16.append('\n'.join(x.decode('utf-16le', 'replace') for x in u))
        except Exception:  # noqa: BLE001
            pass
    return ' '.join(asc), '\n'.join(u16)


def h5_strings(fobj):
    import h5py
    import numpy as np
    out = []
    with h5py.File(fobj, 'r') as h:
        def visit(name, obj):
            out.append(name)
            for k, v in obj.attrs.items():
                out.append(str(k))
                if isinstance(v, (bytes, str)) or (isinstance(v, np.ndarray) and v.dtype.kind in 'SUO'):
                    out.append(str(v))
            if isinstance(obj, h5py.Dataset) and obj.dtype.kind in 'SUO' and obj.size < 100000:
                v = obj[()]
                out.append(v.decode('utf-8', 'replace') if isinstance(v, bytes) else str(v))
        h.visititems(visit)
    return '\n'.join(out)


def edf_header(b):
    """EDF patient/recording fields -> reasons (name / birth date in the patient field)."""
    r = Counter()
    if len(b) < 256:
        return r
    pat = b[8:88].decode('latin-1', 'replace').strip()
    if re.search(r'\d{1,2}[-./ ](?:[A-Za-z]{3}|\d{1,2})[-./ ](?:19|20)?\d\d', pat):
        r['edf_birthdate'] += 1
    f = pat.split(' ')
    if len(f) >= 4 and f[0] and re.fullmatch(r'[MFX]', f[1] or 'X'):  # EDF+ code sex birthdate name
        if not NAME_EMPTY.match(f[3]) and f[3] not in ('X',):
            r['edf_name'] += 1
    elif re.search(r'[A-Za-z]{3,}\s+[A-Za-z]{3,}', pat) and not re.search(r'(?i)(anonym|patient|subject|unknown|x\s+x)', pat):
        r['edf_name'] += 1
    return r


def exif_camera(b):
    """True when a JPEG/TIFF carries camera EXIF tags (Make/Model) -> likely a photograph."""
    return b.find(b'Exif') >= 0 and (re.search(rb'(Canon|NIKON|SONY|Apple|iPhone|samsung|SAMSUNG|Google|Pixel|HUAWEI|Xiaomi|OLYMPUS|FUJIFILM|Panasonic|LG|motorola|OnePlus)', b[:65536]) is not None)


def screen_bytes(name, data, tokens, depth=0):
    """reasons for one file given its bytes (archives recurse one level, members screened by their own type)."""
    ext = os.path.splitext(name.lower())[1]
    is_doc = doc_or_code(name)
    r = Counter()
    r.update(scan_text_blob(name, tokens, True))  # the path itself (dates in names counted too)
    if ext in MEDIA_EXCLUDE:
        r['media_av'] += 1
        return r, 'media'
    if ext in PHOTO_EXT:
        if exif_camera(data[:200000]):
            r['photo_camera'] += 1
        return r, 'image'
    if ext in ZIP_EXT and depth < 2:
        try:
            z = zipfile.ZipFile(io.BytesIO(data)) if isinstance(data, (bytes, bytearray)) else zipfile.ZipFile(data)
        except zipfile.BadZipFile:
            r['bad_zip'] += 1
            return r, 'zip_bad'
        with z:
            for zi in z.infolist():
                if zi.is_dir():
                    continue
                try:
                    if zi.file_size > MAX_MEMBER:
                        with z.open(zi) as zf:
                            md = zf.read(MAX_TEXT)
                        r['member_partially_screened_large'] += 1
                    else:
                        md = z.read(zi)
                except Exception:  # noqa: BLE001
                    r['member_unreadable'] += 1
                    continue
                if ext in ('.xlsx', '.docx', '.pptx', '.odt', '.ods', '.xlsm'):
                    if zi.filename.endswith('.xml'):
                        txt = re.sub(r'<[^>]+>', ' ', md.decode('utf-8', 'replace'))
                        r.update(scan_text_blob(txt, tokens, is_doc))
                    continue
                mr, _ = screen_bytes(zi.filename, md, tokens, depth + 1)
                r.update(mr)
        return r, 'archive'
    if ext in HDF_EXT or data[:8] == b'\x89HDF\r\n\x1a\n':
        try:
            txt = h5_strings(io.BytesIO(data))
            r.update(scan_text_blob(txt, tokens, False))
            return r, 'hdf5'
        except Exception:  # noqa: BLE001
            pass
    if ext in MAT_EXT:
        asc, u16 = mat_strings(data)
        rb = scan_binary_text(asc, tokens)            # ascii runs of numeric arrays: noise-safe rules only
        if rb.get('email') and re.search(r'hmr[RS]_|procStream|fcall', asc):
            # Homer2/3 processing streams embed the function help text, with the developers' contact addresses
            rb['email_doc'] = rb.pop('email')
        r.update(rb)
        r.update(scan_binary_text(u16, tokens))       # UTF-16 runs: char arrays, but also byte pairs of numeric arrays
        return r, 'mat'
    if ext in EDF_EXT and (data[:8] == b'0       ' or data[:8] == b'\xffBIOSEMI'):   # European Data Format / BDF only
        r.update(edf_header(data[:256]))
        try:
            hl = int(data[184:192].decode('ascii').strip())
        except ValueError:
            hl = 256
        r.update(scan_binary_text(data[:max(256, min(hl, 256 * 1024))].decode('latin-1', 'replace'), tokens))
        return r, 'edf'
    if ext == '.pdf':
        txt = pdf_text(data)
        if txt is None:
            r['pdf_unscreened'] += 1
        else:
            r.update(scan_text_blob(txt, tokens, True))
        return r, 'pdf'
    head = data[:4096]
    textlike = ext in TEXT_EXT or (head and sum(1 for c in head if c < 9 or 13 < c < 32) < len(head) * 0.01)
    if textlike:
        try:
            txt = data[:MAX_TEXT].decode('utf-8')
        except UnicodeDecodeError:
            txt = data[:MAX_TEXT].decode('latin-1', 'replace')
        r.update(scan_text_blob(txt, tokens, is_doc, names=ext in NAME_EXT))
        return r, 'text'
    r.update(scan_binary_text(ascii_strings(data[:MAX_TEXT], 6), tokens))
    return r, 'binary'


def pdf_text(data):
    exe = shutil.which('pdftotext')
    if not exe:
        try:
            import pypdf
            rd = pypdf.PdfReader(io.BytesIO(data))
            return '\n'.join((pg.extract_text() or '') for pg in rd.pages[:200])
        except Exception:  # noqa: BLE001
            return None
    try:
        p = subprocess.run([exe, '-q', '-', '-'], input=data, capture_output=True, timeout=120)
        return p.stdout.decode('utf-8', 'replace') if p.returncode == 0 else None
    except Exception:  # noqa: BLE001
        return None


EXCLUDE_CLASSES = ('email', 'phone', 'keyword', 'name_field', 'forbidden_token', 'edf_name', 'edf_birthdate',
                   'photo_camera', 'media_av')


def screen_file(path, rel, tokens):
    size = os.path.getsize(path)
    ext = os.path.splitext(rel.lower())[1]
    if ext in ZIP_EXT:
        r, kind = screen_bytes(rel, path, tokens)  # zipfile on the path: members read one by one
    elif ext in HDF_EXT:
        r = Counter(scan_text_blob(rel, tokens, True))
        try:
            r.update(scan_text_blob(h5_strings(path), tokens, False))
            kind = 'hdf5'
        except Exception:  # noqa: BLE001
            with open(path, 'rb') as fh:
                r.update(scan_binary_text(ascii_strings(fh.read(MAX_TEXT), 6), tokens))
            kind = 'binary'
    else:
        cap = (1 << 30) if ext in MAT_EXT else MAX_TEXT
        with open(path, 'rb') as fh:
            data = fh.read(cap)
        r, kind = screen_bytes(rel, data, tokens)
        if size > cap:
            r['partially_screened_large'] += 1
    excl = sorted(k for k in r if k in EXCLUDE_CLASSES and r[k] > 0)
    return {'rel': rel, 'kind': kind, 'reasons': dict(r), 'exclude': excl}


# ---------------------------------------------------------------- helpers
def load_plan(pid):
    for r in csv.DictReader(open(f'{R6}/plan/plan.tsv', encoding='utf-8'), delimiter='\t'):
        if r['id'] == pid:
            return r
    raise KeyError(pid)


def load_row(cid):
    for r in csv.DictReader(open(CENSUS, encoding='utf-8')):
        if r['cid'] == cid:
            return r
    raise KeyError(cid)


def load_measure(cid):
    cand = os.path.join(RECDIR, re.sub(r'[:/]', '_', cid) + '.json')
    if os.path.exists(cand):
        return json.load(open(cand)), cand
    for fn in os.listdir(RECDIR):
        p = os.path.join(RECDIR, fn)
        try:
            d = json.load(open(p))
        except ValueError:
            continue
        if d.get('cid') == cid:
            return d, p
    return None, None


def read_tokens(w):
    p = os.path.join(w, 'conv', 'forbidden_tokens.txt')
    try:
        return [t.strip().lower() for t in open(p, encoding='utf-8') if t.strip() and len(t.strip()) >= 2]
    except OSError:
        return []


def bump(version):
    m = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)', version.strip())
    return f'{m.group(1)}.{m.group(2)}.{int(m.group(3)) + 1}' if m else '1.0.1'


def current_version(changes_text):
    for line in (changes_text or '').splitlines():
        m = re.match(r'^(\d+\.\d+\.\d+)\b', line.strip())
        if m:
            return m.group(1)
    return None


def git(tree, *args, inp=None, env=None):
    e = dict(os.environ, **(env or {}))
    p = subprocess.run(['git', '-C', tree, *args], input=inp, capture_output=True, env=e)
    if p.returncode:
        raise RuntimeError(f'git {" ".join(args[:3])}: rc={p.returncode} {p.stderr.decode()[:300]}')
    return p.stdout


def show(tree, rev, path):
    try:
        return git(tree, 'show', f'{rev}:{path}').decode('utf-8')
    except RuntimeError:
        return None


PROC_DATE = re.compile(r'(?i)(?<!\d)(?:2026[-_/.](?:1[01])[-_/.]\d\d|\d{1,2}[ -](?:oct|nov)[a-z]*[ -]2026|(?:oct|nov)[a-z]* +\d{1,2},? +2026)')


def screen_generated(text, tokens):
    """privacy screen of a text file we generate (code/, README, CHANGES): our own processing dates (Oct/Nov 2026) are
    blanked; any other date, e-mail, phone, keyword, name field or forbidden token fails it."""
    t = PROC_DATE.sub(' ', text)
    t = re.sub(r'\b10\.\d{4,9}/[^\s"\'<>]+', ' ', t)  # DOIs
    t = re.sub(r'https?://\S+', ' ', t)               # URLs (carry dates of papers / records)
    r = scan_text_blob(t, tokens, False)
    return dict(r)


def screen_code(text, tokens):
    """screen of program code we include (converter modules, scripts): forbidden tokens of this dataset, e-mail, phone.
    Identifier keywords / dates are not checked (the code holds the screen's own patterns)."""
    r = scan_text_blob(text, tokens, True)
    return {k: v for k, v in r.items() if k in ('forbidden_token', 'phone')}


# ---------------------------------------------------------------- prepare
def prepare(pid, stage, tree=None, workers=8, papers_dir=None, qc_dir=None, review_dir=None, files_tree=None, conv_dir=None):
    t0 = time.time()
    W = f'{R6}/work/{pid}'
    tree = tree or f'{W}/bids'
    plan = load_plan(pid)
    row = load_row(plan['cid'])
    src = plan['local_path'].rstrip('/')
    repo = (row.get('repository') or plan['cid'].split(':', 1)[0]).strip().lower().replace(' ', '')
    acc = plan['cid'].split(':', 1)[-1]
    srcname = re.sub(r'[^A-Za-z0-9._-]+', '_', f'{repo}_{acc}')
    files_dir = os.path.join(stage, 'files')
    if os.path.exists(stage):
        raise SystemExit(f'stage exists: {stage} (move it aside first)')
    os.makedirs(files_dir)
    tokens = read_tokens(W)              # originals: tokens of the deposited conversion (sourcedata keeps release names)
    ft = files_tree or tree              # BIDS files of the current main (another lane's corrected tree when given)
    cd = conv_dir or f'{W}/conv'
    ctokens = set(tokens) | (set(read_tokens(os.path.dirname(cd))) if conv_dir else set())   # our own texts
    # source participant codes that the conversion replaced by another label (subject_map.tsv) never appear outside
    # sourcedata/ (Bruno rule 4, 5 Nov: the mapping only in sourcedata context)
    for smp in {f'{cd}/subject_map.tsv', f'{W}/conv/subject_map.tsv'}:
        try:
            for r in csv.DictReader(open(smp, encoding='utf-8'), delimiter='\t'):
                sc, lb = (r.get('source_code') or '').strip(), (r.get('bids_label') or '').strip()
                if len(sc) >= 3 and sc.lower() != lb.lower():
                    ctokens.add(sc.lower())
        except (OSError, csv.Error):
            pass
    ctokens = sorted(ctokens)
    summary = json.load(open(os.path.join(ft, 'code', 'summary.json')))
    conv_commit = summary.get('converter_commit')
    rep = {'id': pid, 'cid': plan['cid'], 'enrich_version': ENRICH_VERSION, 'source_dir': src, 'sourcedata_name': srcname,
           'converter_commit': conv_commit, 'tokens': len(tokens)}
    # ---- originals
    files, markers, odd = inventory(src)
    rep['source_files'] = len(files)
    rep['source_bytes'] = sum(s for _, s in files)
    rep['markers_left_out'] = len(markers)
    rep['odd'] = odd

    def one(item):
        rel, size = item
        p = os.path.join(src, rel)
        sha, md5 = hash_file(p)
        if os.path.getsize(p) != size:
            raise RuntimeError(f'size changed during hashing: {rel}')
        scr = screen_file(p, rel, tokens)
        rc = repo_checksum(src, rel)
        match = None
        if rc and rc[0] in ('md5', 'sha256'):
            match = (rc[1] == (md5 if rc[0] == 'md5' else sha))
        return rel, size, sha, md5, rc, match, scr

    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, files))
    annex_rows, man_rows, excl_rows = [], [], []
    rc_counts = Counter()
    reason_tot = Counter()
    kinds = Counter()
    gitattr = []
    for rel, size, sha, md5, rc, match, scr in res:
        kinds[scr['kind']] += 1
        reason_tot.update(scr['reasons'])
        rc_counts['repo_checksum_' + ('none' if rc is None else (rc[0] + ('_match' if match else ('_MISMATCH' if match is False else '_unparsed'))))] += 1
        if match is False:
            excl_rows.append((rel, size, 'repository_checksum_mismatch'))
            continue
        if scr['exclude']:
            excl_rows.append((rel, size, ','.join(scr['exclude'])))
            continue
        tp = f'sourcedata/{srcname}/{rel}'
        if os.path.basename(rel) == '.gitattributes':
            gitattr.append((rel, size, sha, tp))
            continue
        annex_rows.append((tp, os.path.join(src, rel), annex_key(sha, size, rel), size, sha, md5))
        man_rows.append((rel, size, sha, md5, f'{rc[0]}:{rc[1]}' if rc else 'n/a', 'match' if match else ('n/a' if match is None else 'MISMATCH'),
                         scr['kind'], scr['reasons'].get('date', 0)))
    # release .gitattributes would change git behaviour of the deposit (LFS filters): kept inactive (every line commented)
    for rel, size, sha, tp in gitattr:
        txt = open(os.path.join(src, rel), encoding='utf-8', errors='replace').read()
        new = ''.join('# ' + ln if ln.strip() and not ln.lstrip().startswith('#') else ln for ln in txt.splitlines(True))
        hdr = ('# enrich: the release .gitattributes, kept INACTIVE (every rule commented) so that its LFS/filter rules do not\n'
               f'# apply to this deposit. Original sha256 {sha}, {size} bytes.\n')
        wfile(files_dir, tp, hdr + new)
        man_rows.append((rel, size, sha, '', 'n/a', 'transformed (rules commented, see file header)', 'text', 0))
    rep['transformed'] = [r[0] for r in gitattr]
    rep['sourcedata_files'] = len(annex_rows) + len(gitattr)
    rep['sourcedata_bytes'] = sum(r[3] for r in annex_rows)
    rep['excluded'] = len(excl_rows)
    rep['excluded_bytes'] = sum(r[1] for r in excl_rows)
    rep['excluded_reasons'] = dict(Counter(c for r in excl_rows for c in r[2].split(',')))
    rep['reason_counts_all_files'] = dict(reason_tot)
    rep['file_kinds'] = dict(kinds)
    rep['repository_checksums'] = dict(rc_counts)
    rep['files_with_dates'] = sum(1 for r in man_rows if r[7])
    with open(os.path.join(stage, 'annex.tsv'), 'w') as fh:
        for r in annex_rows:
            fh.write('\t'.join(map(str, r)) + '\n')
    man = io.StringIO()
    man.write('path\tbytes\tsha256\tmd5\trepository_checksum\trepository_checksum_check\tscreened_as\tdate_strings\n')
    for r in sorted(man_rows):
        man.write('\t'.join(map(str, r)) + '\n')
    wfile(files_dir, f'sourcedata/{srcname}/MANIFEST.tsv', man.getvalue())
    ex = io.StringIO()
    ex.write('path\tbytes\treason_classes\n')
    for r in sorted(excl_rows):
        ex.write(f'{r[0]}\t{r[1]}\t{r[2]}\n')
    # excluded file NAMES may themselves hold the identifier (e.g. a source code in the name): mask such names
    ex_txt = ex.getvalue()
    if screen_generated(ex_txt, tokens):
        ex = io.StringIO()
        ex.write('path\tbytes\treason_classes\n')
        for r in sorted(excl_rows):
            masked = r[0] if not screen_generated(r[0], tokens) else f'(name withheld: {hashlib.sha256(r[0].encode()).hexdigest()[:16]})'
            ex.write(f'{masked}\t{r[1]}\t{r[2]}\n')
        ex_txt = ex.getvalue()
    wfile(files_dir, f'sourcedata/{srcname}/EXCLUDED.tsv', ex_txt)
    # ---- licence of the source
    lic_name = row.get('licence') or plan.get('licence') or 'unknown'
    lic_url = row.get('licence_url') or ''
    lic = [f'Licence of the original release ({plan["cid"]}) as stated by the source: {lic_name}',
           f'Licence URL: {lic_url or "not stated"}', f'Licence statement source: {row.get("licence_src") or "census"}',
           f'Redistribution (census reading of the licence): {row.get("redistribution") or "unknown"}',
           'This private NEMAR copy of the original files was approved by Bruno Aristimunha (24 Oct 2026, private copy allowed). '
           'It is not a publication or redistribution of the release; obtain the data from the original repository.']
    wfile(files_dir, 'sourcedata/LICENCE-source.txt', '\n'.join(lic) + '\n')
    # ---- paper
    paper = {'decision': 'not_resolved'}
    pdir = os.path.join(papers_dir or f'{R6}/enrich/papers', pid)
    try:
        paper = json.load(open(os.path.join(pdir, 'decision.json')))
    except (OSError, ValueError):
        pass
    if paper.get('decision') == 'included':
        pdf = os.path.join(pdir, paper['pdf'])
        sha, md5 = hash_file(pdf)
        assert sha == paper['pdf_sha256'], 'paper pdf changed after download'
        size = os.path.getsize(pdf)
        annex_rows.append((f'sourcedata/paper/{paper["pdf"]}', pdf, annex_key(sha, size, paper['pdf']), size, sha, md5))
        with open(os.path.join(stage, 'annex.tsv'), 'a') as fh:
            fh.write('\t'.join(map(str, annex_rows[-1])) + '\n')
        wfile(files_dir, 'sourcedata/paper/LICENSE.txt', open(os.path.join(pdir, 'LICENSE.txt')).read())
    rep['paper'] = {k: paper.get(k) for k in ('decision', 'paper_doi', 'confidence', 'licence', 'licences_seen', 'pdf', 'non_commercial', 'title', 'journal', 'year')}
    # ---- sourcedata README
    url = row.get('url') or ''
    doi = row.get('doi') if row.get('doi') not in (None, '', 'unknown') else ''
    rec = None
    try:
        rec = json.load(open(os.path.join(src, 'receipt.json')))
    except (OSError, ValueError):
        pass
    retrieved = (rec or {}).get('time') or 'n/a'
    sr = [f'# sourcedata of this private NEMAR copy', '',
          f'## {srcname}/: the original release, exactly as downloaded', '',
          f'- Source: {row.get("repository") or repo} {plan["cid"]}' + (f', DOI https://doi.org/{doi}' if doi else '') + (f', URL {url}' if url else ''),
          '- Title (repository metadata): ' + re.sub(r'\s+', ' ', row.get('dataset_title') or plan.get('title') or '').strip()[:200],
          f'- Retrieved: {retrieved} by the fNIRS census downloader (files fetched from the repository API; the repository checksum of each file was checked at download where the repository publishes one).',
          f'- Licence stated by the source: {lic_name}' + (f' ({lic_url})' if lic_url else '') + '; see LICENCE-source.txt.',
          f'- Files: {rep["sourcedata_files"]} of {rep["source_files"]} original files ({rep["sourcedata_bytes"]:,} of {rep["source_bytes"]:,} bytes), same relative paths as released. Archives are kept as released (not unpacked).',
          f'- Checksums: {srcname}/MANIFEST.tsv lists path, bytes, sha256 and md5 of every included file and the repository checksum (match / n/a when the repository publishes none). Repository checksum checks: {json.dumps(dict(rc_counts))}.',
          f'- Download receipts of our downloader (DONE, receipt.json, *.verified checksum files: {len(markers)} files) are not part of the release and are not included.']
    if gitattr:
        sr.append(f'- {len(gitattr)} release .gitattributes file(s) are kept with every rule commented out (their Git LFS/filter rules would otherwise apply to this deposit); original sha256 in MANIFEST.tsv.')
    sr += ['', '## Privacy screen of the original files', '',
           'Every original file was screened (archives and office files member by member, HDF5/SNIRF and MAT strings, EDF '
           'headers, text). A file is left out when it holds a direct identifier: an e-mail address outside documentation files, '
           'a phone number, an identifier label (medical-record number, birth-date or patient-name labels), a filled person-name header field, a '
           'participant code that the BIDS conversion replaced by a pseudonym, an EDF patient field with a name or birth date, a '
           'camera photograph, or audio/video. Matched text is never recorded.',
           f'- Left out: {rep["excluded"]} files ({rep["excluded_bytes"]:,} bytes); reasons (files): {json.dumps(rep["excluded_reasons"]) if rep["excluded_reasons"] else "none"}. List: {srcname}/EXCLUDED.tsv.',
           f'- Dates and times: {rep["files_with_dates"]} included files contain date strings (acquisition dates/times as released by the authors). They are kept unchanged in sourcedata; the BIDS files of this copy carry no recording dates.',
           '- The BIDS validator does not read sourcedata/.', '']
    if paper.get('decision') == 'included':
        sr += ['## paper/', '', f'- {paper["pdf"]}: {paper.get("title") or ""} (https://doi.org/{paper["paper_doi"]}), '
               f'{paper.get("version")}, licence {paper["licence"]}; licence statement and source in paper/LICENSE.txt.'
               + (' Non-commercial licence: kept only because this copy is private and non-commercial.' if paper.get('non_commercial') else ''), '']
    elif paper.get('paper_doi'):
        sr += ['## Paper', '', f'- Not included as PDF ({paper.get("decision")}: '
               + ({'licence_not_allowed': 'the open-access licence does not allow redistribution (' + ', '.join(paper.get('licences_seen') or []) + ')',
                   'no_oa_pdf_location': 'no open-access PDF found', 'download_failed': 'PDF download failed',
                   'lookup_failed': 'licence lookup failed'}.get(paper.get('decision'), paper.get('decision'))) +
               f'). Citation: {paper.get("title") or ""}, {paper.get("journal") or ""} {paper.get("year") or ""}, https://doi.org/{paper["paper_doi"]}.', '']
    wfile(files_dir, 'sourcedata/README', '\n'.join(sr) + '\n')
    # ---- code/
    snap = f'{R6}/code/{conv_commit}/scripts'
    code_files = []
    if os.path.isdir(snap):
        for sub in ('fnirs_bids', 'fnirs500'):
            for p in sorted(glob.glob(os.path.join(snap, sub, '*.py'))):
                code_files.append((f'code/conversion/scripts/{sub}/{os.path.basename(p)}', p))
        cfgp = os.path.join(snap, 'fnirs_bids', 'configs', f'{pid}.json')
        if os.path.exists(cfgp):
            code_files.append((f'code/conversion/scripts/fnirs_bids/configs/{pid}.json', cfgp))
        rep['converter_snapshot'] = conv_commit
    else:
        rep['converter_snapshot'] = None
    for b in ('convert_gate.sh', 'runner.sh', 'fnirs_datescan.py', 'loadcheck.py', 'fnirs_deposit.sh'):
        if os.path.exists(f'{R6}/bin/{b}'):
            code_files.append((f'code/pipeline/{b}', f'{R6}/bin/{b}'))
    for b in ('qc.py', 'enrich.py', 'enrich_paper.py'):
        code_files.append((f'code/pipeline/{b}', os.path.join(HERE, b)))
    # review + verification + gate
    rv = review_dir or f'{R6}/reviews'
    for p in sorted(glob.glob(f'{rv}/{pid}.md') + glob.glob(f'{rv}/verify/*{pid}*') + glob.glob(f'{rv}/*/{pid}.md')):
        code_files.append((f'code/review/{os.path.relpath(p, rv).replace(os.sep, "__")}', p))
    for b in ('gate_report.json', 'conversion_report.json', 'validator.json'):
        if os.path.exists(f'{cd}/{b}'):
            code_files.append((f'code/review/conv_{b}', f'{cd}/{b}'))
    if os.path.exists(f'{cd}/subject_map.tsv'):   # source code -> BIDS label: sourcedata context only
        wfile(files_dir, 'sourcedata/subject_map.tsv', open(f'{cd}/subject_map.tsv', encoding='utf-8').read())
    for b in ('REVIEW_PASS', 'GATE', 'VERIFY_OK'):
        if os.path.exists(f'{W}/{b}'):
            code_files.append((f'code/review/{b}.txt', f'{W}/{b}'))
    lc = f'{R6}/loadcheck/{pid}.json' if not files_tree else ''   # a corrected tree: the gate's own load check is added by enrich_one
    if lc and os.path.exists(lc):
        code_files.append(('code/review/loadcheck.json', lc))
    # census + plan inputs of this dataset (for run.sh)
    meas, _ = load_measure(plan['cid'])
    if meas is not None:
        m2 = dict(meas)
        for k in ('names_sample', 'readme'):
            m2.pop(k, None)
        m2['recordings'] = [{k: v for k, v in r.items() if k != 'meta'} for r in meas.get('recordings', [])]
        m2['_enrich_note'] = 'fields names_sample/readme and per-recording meta (acquisition metadata) left out; not read by the converter'
        wfile(files_dir, 'code/conversion/inputs/census_measure.json', json.dumps(m2, indent=1))
    wfile(files_dir, 'code/conversion/inputs/plan_row.json', json.dumps(plan, indent=1))
    wfile(files_dir, 'code/conversion/inputs/census_row.json', json.dumps(row, indent=1))
    wfile(files_dir, 'code/conversion/run.sh', RUN_SH.format(pid=pid, commit=conv_commit, srcname=srcname, src=src))
    wfile(files_dir, 'code/conversion/reproduce.py', REPRODUCE_PY)
    req = f'{R6}/enrich/requirements.txt'
    if os.path.exists(req):
        code_files.append(('code/conversion/requirements.txt', req))
    # qc
    qd = qc_dir or f'{R6}/qc/ds/{pid}'
    for b in ('units.json', 'channels.json', 'recordings.tsv', 'channels_distribution.png', 'channels_quality.png', 'channels_sd_heatmap.png'):
        if os.path.exists(os.path.join(qd, b)):
            code_files.append((f'code/qc/{b}', os.path.join(qd, b)))
    rep['qc'] = os.path.exists(os.path.join(qd, 'units.json'))
    # one-command processing (MNE-BIDS-Pipeline has no fNIRS channel types: same-style config + fnirs_pipeline.py)
    proc = processing_config(pid, ft, qd)
    wfile(files_dir, 'code/processing/config.py', proc)
    wfile(files_dir, 'code/processing/fnirs_pipeline.py', open(os.path.join(HERE, 'fnirs_pipeline.py'), encoding='utf-8').read())
    wfile(files_dir, 'code/processing/README', PROC_README)
    rep['processing'] = True
    # privacy screen of every new file; failing files are left out (listed)
    left = []
    for tp, p in code_files:
        dst = os.path.join(files_dir, tp)
        if p.endswith('.png'):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(p, dst)
            continue
        txt = open(p, encoding='utf-8', errors='replace').read()
        is_code = tp.endswith(('.py', '.sh'))
        bad = screen_code(txt, ctokens) if is_code else screen_generated(txt, ctokens)
        if bad:
            left.append((tp, sorted(bad)))
            continue
        wfile(files_dir, tp, txt)
    for tp in ('code/conversion/inputs/census_measure.json', 'code/conversion/inputs/plan_row.json', 'code/conversion/inputs/census_row.json'):
        fp = os.path.join(files_dir, tp)
        if os.path.exists(fp):
            bad = screen_generated(open(fp, encoding='utf-8').read(), ctokens)
            if bad:
                os.remove(fp)
                left.append((tp, sorted(bad)))
    rep['code_left_out'] = left
    readme_code = ['# code/ of this private NEMAR copy', '',
                   f'- conversion/scripts/: the fnirs_bids converter exactly as it was at commit {conv_commit} (the commit that wrote this '
                   'tree; GeneratedBy in dataset_description.json), with this dataset\'s config (conversion/scripts/fnirs_bids/configs/'
                   f'{pid}.json when one was used).',
                   '- conversion/inputs/: the census/plan records the converter reads for this dataset (file list, formats, metadata).',
                   f'- conversion/run.sh: re-runs the conversion from sourcedata/{srcname}/ into a new directory (python + requirements.txt).',
                   '- pipeline/: gate, load-check, deposit, QC and enrich scripts used by the campaign.',
                   '- review/: the code review of this conversion, its fix verification, gate report, load check and deposit verification.',
                   '- qc/: unit check (units.json) and channel-distribution check (channels.json, recordings.tsv, PNG plots); see qc/README.',
                   '- processing/: config.py (MNE-BIDS-Pipeline-style settings) + fnirs_pipeline.py: one-command processing into derivatives/.',
                   '- summary.json: conversion summary written by the converter.']
    if left:
        readme_code.append(f'- Left out by the privacy screen ({len(left)} files): ' + '; '.join(f'{a} ({",".join(b)})' for a, b in left)[:1500])
    wfile(files_dir, 'code/README', '\n'.join(readme_code) + '\n')
    if rep['qc']:
        wfile(files_dir, 'code/qc/README', qc_readme(json.load(open(os.path.join(qd, 'units.json'))), json.load(open(os.path.join(qd, 'channels.json')))))
    # ---- top-level README / CHANGES / dataset_description
    base = 'origin/main'
    readme = show(tree, base, 'README') or open(os.path.join(tree, 'README'), encoding='utf-8').read()
    changes = show(tree, base, 'CHANGES')
    ddj = json.loads(show(tree, base, 'dataset_description.json') or open(os.path.join(tree, 'dataset_description.json')).read())
    new_name = lookup_name(pid)
    old_name = ddj.get('Name')
    if new_name and new_name != old_name:
        ddj['Name'] = new_name
        rep['name_changed'] = [old_name, new_name]
        if readme.startswith('# ' + (old_name or '') + '\n'):
            readme = '# ' + new_name + '\n' + readme[len('# ' + old_name + '\n'):]
    cur = current_version(changes) or '1.0.0'
    new = bump(cur)
    rep['version_from'], rep['version_to'] = cur, new
    qc_line = ''
    if rep['qc']:
        u = json.load(open(os.path.join(qd, 'units.json')))
        c = json.load(open(os.path.join(qd, 'channels.json')))
        qc_line = (f'unit check {u["verdict"]}' + (f' ({"; ".join(u["problems"])[:300]})' if u['problems'] else '') +
                   f'; channel layout {c["layout_verdict"]}, {c["n_outlier_recordings"]} outlier recordings')
    entry = [f'{new}', '  - sourcedata/ added: the original release files exactly as downloaded '
             f'({rep["sourcedata_files"]} files, {rep["sourcedata_bytes"]:,} bytes; {rep["excluded"]} left out by the privacy screen), '
             'with sha256/md5 manifest, repository checksum checks, licence and retrieval notes (sourcedata/README).',
             f'  - code/ added: converter snapshot {conv_commit}, dataset config, census inputs, run.sh, gate/QC scripts, review and gate reports.']
    if paper.get('decision') == 'included':
        entry.append(f'  - sourcedata/paper/ added: open-access PDF of the paper (licence {paper["licence"]}, see paper/LICENSE.txt).')
    if rep['qc']:
        entry.append(f'  - code/qc/ added: {qc_line}.')
    entry.append('  - code/processing/ added: config.py (MNE-BIDS-Pipeline-style settings for this dataset) and fnirs_pipeline.py: '
                 'one command (`python code/processing/fnirs_pipeline.py --config code/processing/config.py`) runs optical density, '
                 'scalp-coupling index, TDDR, Beer-Lambert law, band-pass, epochs and evoked responses into derivatives/.')
    if rep.get('name_changed'):
        entry.append(f'  - Name changed to "{rep["name_changed"][1]}" (was "{rep["name_changed"][0]}").')
    prev_man = show(tree, base, f'sourcedata/{srcname}/MANIFEST.tsv')
    if prev_man is not None:
        # amendment of an earlier enrich commit: list what changed in sourcedata/ instead of 'added'
        old = {l.split('\t', 1)[0] for l in prev_man.splitlines()[1:] if l.strip()}
        now = {r[0] for r in man_rows}
        rep['amend_readded'] = len(now - old)
        rep['amend_removed'] = len(old - now)
        entry = [f'{new}', f'  - sourcedata/{srcname}/: {len(now - old)} original files added that the first privacy screen had left out '
                 'by a false positive of its rules (no participant identifier: e.g. developer contacts in code or embedded help text, '
                 'table column headers, non-EDF .edf files; rules corrected); MANIFEST.tsv, EXCLUDED.tsv and sourcedata/README updated '
                 f'({rep["sourcedata_files"]} files, {rep["excluded"]} left out).']
        if len(old - now):
            entry.append(f'  - {len(old - now)} files no longer listed (see EXCLUDED.tsv).')
        if paper.get('decision') == 'included' and show(tree, base, f'sourcedata/paper/{paper["pdf"]}') is None:
            entry.append(f'  - sourcedata/paper/ added: open-access PDF of the paper (licence {paper["licence"]}, see paper/LICENSE.txt).')
        entry.append('  - code/, code/qc/ refreshed; code/processing/ (config.py + fnirs_pipeline.py, one-command fNIRS processing) added or refreshed.')
        if rep.get('name_changed'):
            entry.append(f'  - Name changed to "{rep["name_changed"][1]}" (was "{rep["name_changed"][0]}").')
        if show(tree, base, 'code/review/conv_subject_map.tsv') is not None and os.path.exists(f'{cd}/subject_map.tsv'):
            entry.append('  - code/review/conv_subject_map.tsv moved to sourcedata/subject_map.tsv (participant-code mapping only in sourcedata).')
        if files_tree:
            entry.append('  - code/review/ and code/qc/ rebuilt from the corrected tree; review/load-check files of the earlier tree that '
                         'named release participant codes removed from code/ (the source-code to label mapping is kept only in '
                         'sourcedata/subject_map.tsv).')
        if not rep.get('amend_readded') and not rep.get('amend_removed'):
            entry[1] = f'  - sourcedata/{srcname}/ unchanged ({rep["sourcedata_files"]} files).'
    if changes:
        ch_new = '\n'.join(entry) + '\n\n' + changes.lstrip('\n')
    else:
        ch_new = '\n'.join(entry) + '\n\n1.0.0\n  - Initial private NEMAR copy.\n'
    wfile(files_dir, 'CHANGES', ch_new)
    add = ['', '## Source data, code and quality checks (version ' + new + ')', '',
           f'- sourcedata/{srcname}/: the original release files exactly as downloaded (see sourcedata/README for origin, '
           'retrieval date, checksums, licence and the files left out by the privacy screen).',
           '- code/: the conversion code and inputs used for this copy, run.sh to reproduce it from sourcedata/, review and gate reports.',
           '- code/processing/: one-command fNIRS processing (`python code/processing/fnirs_pipeline.py --config code/processing/config.py`), see code/processing/README.',
           f'- code/qc/: {qc_line or "not available"}.']
    if paper.get('decision') == 'included':
        add.append(f'- sourcedata/paper/{paper["pdf"]}: open-access PDF of the paper ({paper["licence"]}).')
    elif paper.get('paper_doi'):
        add.append(f'- Paper (not included as PDF: licence/availability): https://doi.org/{paper["paper_doi"]}')
    marker = '## Source data, code and quality checks'
    readme_new = (readme.split('\n' + marker)[0].rstrip('\n') if marker in readme else readme.rstrip('\n')) + '\n' + '\n'.join(add) + '\n'
    wfile(files_dir, 'README', readme_new)
    if paper.get('paper_doi'):
        link = f'https://doi.org/{paper["paper_doi"]}'
        refs = ddj.get('ReferencesAndLinks') or []
        if not any(paper['paper_doi'].lower() in str(x).lower() for x in refs):
            ddj['ReferencesAndLinks'] = refs + [link]
            rep['dd_added_reference'] = link
    wfile(files_dir, 'dataset_description.json', json.dumps(ddj, indent=2, ensure_ascii=False) + '\n')
    for tp in ('README', 'CHANGES', 'sourcedata/README', 'code/README', 'code/qc/README', 'sourcedata/LICENCE-source.txt'):
        fp = os.path.join(files_dir, tp)
        if os.path.exists(fp):
            bad = screen_generated(open(fp, encoding='utf-8').read(), tokens)
            if bad and tp != 'README':
                raise SystemExit(f'PRIVACY_FAIL generated {tp}: {sorted(bad)}')
            if bad and tp == 'README':
                # the deposited README passed the deposit gate; only the new section must be clean
                if screen_generated('\n'.join(add), tokens):
                    raise SystemExit(f'PRIVACY_FAIL README section: {sorted(bad)}')
    rep['new_text_files'] = sum(1 for _ in walk_rel(files_dir))
    rep['seconds'] = round(time.time() - t0, 1)
    with open(os.path.join(stage, 'report.json'), 'w') as fh:
        json.dump(rep, fh, indent=1)
    return rep


NAMES = f'{R6}/names/names.tsv'


def lookup_name(pid):
    try:
        for r in csv.DictReader(open(NAMES, encoding='utf-8'), delimiter='\t'):
            if r['dataset_id'] == pid and r.get('new_name', '').strip():
                return r['new_name'].strip()
    except OSError:
        pass
    return None


PROC_README = '''# code/processing: one-command fNIRS processing

MNE-BIDS-Pipeline (https://mne.tools/mne-bids-pipeline) only processes MEG/EEG (ch_types meg, mag, grad, eeg), so this
copy carries a config file in the same style (config.py) and a small runner built on MNE / MNE-BIDS:

    pip install mne mne-bids h5py          # optional: mne-nirs for short-channel regression
    python code/processing/fnirs_pipeline.py --config code/processing/config.py

Steps per recording: read with mne_bids, raw intensity -> optical density, scalp-coupling index (channels below
sci_threshold marked bad), TDDR motion correction, modified Beer-Lambert law (ppf), optional short-channel regression,
band-pass l_freq..h_freq, events from events.tsv, epochs (epochs_tmin..epochs_tmax, baseline) and evoked responses.
Outputs go to derivatives/fnirs-pipeline/ (raw *_proc-haemo_raw.fif, *_epo.fif, *_ave.fif, *_qc.json, summary.json).
config.py lists this dataset's tasks and event types; edit it (conditions, windows, filters) for a given analysis.
'''


def processing_config(pid, tree, qd):
    tasks, ttypes, types = set(), Counter(), Counter()
    for fn in glob.glob(os.path.join(tree, 'sub-*', '**', '*_nirs.snirf'), recursive=True):
        m = re.search(r'_task-([A-Za-z0-9]+)', os.path.basename(fn))
        if m:
            tasks.add(m.group(1))
    for fn in glob.glob(os.path.join(tree, 'sub-*', '**', '*_events.tsv'), recursive=True)[:400]:
        try:
            for r in csv.DictReader(open(fn, encoding='utf-8'), delimiter='\t'):
                if r.get('trial_type') not in (None, '', 'n/a'):
                    ttypes[r['trial_type']] += 1
        except (OSError, csv.Error, UnicodeDecodeError):
            pass
    short = False
    hb = False
    try:
        c = json.load(open(os.path.join(qd, 'channels.json')))
        short = any(k not in ('0', 'None') for k in c.get('short_pairs', {}))
        tc = c.get('channel_types_total', {})
        hb = bool(tc) and not any(k in tc for k in ('raw', 'od'))
    except (OSError, ValueError):
        pass
    conds = [k for k, _ in ttypes.most_common(40)]
    rest = bool(tasks) and all(re.search(r'(?i)rest', t) for t in tasks)
    L = [f'# MNE-BIDS-Pipeline-style settings for {pid} (generated by the enrich lane; edit for your analysis).',
         '# Run: python code/processing/fnirs_pipeline.py --config code/processing/config.py', '',
         "bids_root = '../..'                 # this deposit's root, relative to this file",
         'deriv_root = None                   # default: <bids_root>/derivatives/fnirs-pipeline',
         "subjects = 'all'", "sessions = 'all'",
         f'task = {sorted(tasks)!r}' if len(tasks) != 1 else f'task = {sorted(tasks)[0]!r}',
         "runs = 'all'",
         f'conditions = {conds!r}' + ('   # trial_type values in events.tsv' if conds else '   # no trial_type values in events.tsv'),
         f'task_is_rest = {rest}',
         'epochs_tmin = -5.0', 'epochs_tmax = 15.0', 'baseline = (None, 0)',
         'l_freq = 0.01', 'h_freq = 0.5',
         'sci_threshold = 0.5                 # scalp-coupling index; only applied to raw intensity / OD data',
         'tddr = True', 'ppf = 6.0',
         f'short_channel_regression = {short}   # needs mne-nirs; {"short channels found by code/qc" if short else "no short channels found by code/qc"}',
         'reject = None',
         f'hb_already = {hb}                 # True: the files hold HbO/HbR already (OD / Beer-Lambert steps skipped)',
         'n_jobs = 1', '']
    return '\n'.join(L)


def qc_readme(u, c):
    L = ['# Quality checks of this copy (enrich lane, qc.py)', '',
         '## Units (units.json)', '',
         f'- Verdict: {u["verdict"]} ({u["n_read"]} of {u["n_recordings"]} recordings read).']
    for k, v in u['by_type'].items():
        L.append(f'- {k}: {v["verdict"]} in {v["recordings"]} recordings; declared units channels.tsv {json.dumps(v["units_channels_tsv"])}, '
                 f'SNIRF {json.dumps(v["units_snirf"])}; median channel SD {v["median_channel_sd_p50"]}'
                 + (f'; magnitudes suggest {json.dumps(v["magnitude_suggests"])}' if v.get('magnitude_suggests') else '')
                 + (f'; {"; ".join(list(v["reasons"])[:2])}' if v.get('reasons') else ''))
    s = u['sampling']
    L.append(f'- Sampling: sidecar SamplingFrequency {json.dumps(s["sfreq_sidecar"])[:200]}; {s["n_mismatch_gt1pct"]} recordings differ >1% from the SNIRF time vector; time unit {json.dumps(s["time_unit"])}.')
    e = u['events']
    L.append(f'- Events: {e["events_total"]} events in {e["recordings_with_events_tsv"]} events.tsv; {e["n_after_end"]} after the end, {e["n_before_start"]} before the start; onset units suspect: {json.dumps(e["recordings_units_suspect"]) or "none"}.')
    L.append('- Declared units are kept as released: a unit is only corrected when the source states it; otherwise "unit as released, not stated".')
    L += ['', '## Channels (channels.json, recordings.tsv, PNG)', '',
          f'- Channels per recording: {json.dumps(c["channels_per_recording"])[:300]}; subjects {c["n_subjects"]}; recordings per subject {json.dumps(c["recordings_per_subject"])[:200]}.',
          f'- Sources used {json.dumps(c["sources_used"])[:120]}, detectors used {json.dumps(c["detectors_used"])[:120]}, S-D pairs {json.dumps(c["sd_pairs"])[:120]}, wavelengths {json.dumps(c["wavelengths"])[:160]}.',
          f'- Channel types: {json.dumps(c["channel_types_total"])}; short channels (pairs per recording): {json.dumps(c["short_pairs"])[:160]} ({json.dumps(c["short_how"])[:120]}).',
          f'- Layout: {c["layout_verdict"]} ({c["layout_signatures"]} layouts, main layout in {c["layout_main_share"]} of recordings)' + (f': {"; ".join(c["layout_flags"])[:400]}' if c['layout_flags'] else '') + '.',
          f'- Signal: {json.dumps({k: v for k, v in c["channel_stats_overall"].items() if k != "note"})}.',
          f'- Outliers: {c["n_outlier_recordings"]} recordings, {len(c["outlier_subjects"])} subjects (robust z beyond 3.5 on SCI, cardiac power or signal SD; >20% flat/NaN/saturated channels).',
          f'- {c["channel_stats_overall"]["note"]}', '']
    return '\n'.join(L)


RUN_SH = r'''#!/usr/bin/env bash
# Re-run the BIDS conversion of {pid} from sourcedata/{srcname}/ (converter commit {commit}).
# usage: bash code/conversion/run.sh <deposit root (this dataset)> <new output dir> [work dir]
# Needs python 3.12 with code/conversion/requirements.txt. The converter reads the census record of the release
# (code/conversion/inputs/); reproduce.py points it at sourcedata/{srcname}/ instead of the campaign path
# ({src}). Archives are staged (extracted) into the work dir. Output is a new BIDS tree; compare with this one.
set -euo pipefail
ROOT=$(cd "$1" && pwd); OUT=$2; WORK=${{3:-$(mktemp -d)}}
HERE=$ROOT/code/conversion
cd "$HERE/scripts"
python "$HERE/reproduce.py" --id {pid} --source "$ROOT/sourcedata/{srcname}" --inputs "$HERE/inputs" \
  --out "$OUT" --work "$WORK" --config "fnirs_bids/configs/{pid}.json" --commit {commit}
'''

REPRODUCE_PY = r'''"""Run fnirs_bids.convert with the bundled census inputs and sourcedata/ as the release root (enrich lane)."""
import argparse, json, os, sys
ap = argparse.ArgumentParser()
for k in ('--id', '--source', '--inputs', '--out', '--work', '--config', '--commit'):
    ap.add_argument(k, required=k not in ('--config',))
a = ap.parse_args()
sys.path.insert(0, os.getcwd())
from fnirs_bids import convert as C
plan = json.load(open(os.path.join(a.inputs, 'plan_row.json')))
row = json.load(open(os.path.join(a.inputs, 'census_row.json')))
old = plan['local_path'].rstrip('/')
src = os.path.abspath(a.source)
def reroot(x):
    if isinstance(x, str):
        return x.replace(old, src)
    if isinstance(x, list):
        return [reroot(v) for v in x]
    if isinstance(x, dict):
        return {k: reroot(v) for k, v in x.items()}
    return x
plan = reroot(plan); row = reroot(row)
meas = reroot(json.load(open(os.path.join(a.inputs, 'census_measure.json'))))
C.load_plan = lambda pid: plan
C.load_row = lambda cid: row
C.load_measure = lambda cid: meas
argv = ['--id', a.id, '--out', a.out, '--work', a.work, '--commit', a.commit, '--limit', '0']
if a.config and os.path.exists(a.config):
    argv += ['--config', a.config]
sys.exit(C.main(argv))
'''


def wfile(root, rel, text):
    p = os.path.join(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(text)
    os.replace(tmp, p)


def walk_rel(root):
    for dp, _, fns in os.walk(root):
        for f in fns:
            yield os.path.relpath(os.path.join(dp, f), root)


# ---------------------------------------------------------------- commit
def hashdirmixed(key):
    HD = '0123456789zqjxkmvwgpfZQJXKMVWGPF'
    d = hashlib.md5(key.encode()).digest()
    out = ''
    for i in range(0, 16, 4):
        w = d[i] | (d[i + 1] << 8) | (d[i + 2] << 16) | (d[i + 3] << 24)
        cs = [HD[(w >> (6 * x)) & 31] for x in range(8)]
        out += ''.join(cs[j + 1] + cs[j] for j in range(0, 8, 2))[:6]
    return out[:2] + '/' + out[2:4]


def commit(pid, stage, tree, base, message):
    gd = os.path.join(tree, '.git')
    files_dir = os.path.join(stage, 'files')
    rows = [l.rstrip('\n').split('\t') for l in open(os.path.join(stage, 'annex.tsv')) if l.strip()]
    linked = reused = 0
    for tp, srcp, key, size, sha, md5 in rows:
        size = int(size)
        od = os.path.join(gd, 'annex', 'objects', hashdirmixed(key), key)
        obj = os.path.join(od, key)
        if os.path.exists(obj):
            if os.path.getsize(obj) != size:
                raise SystemExit(f'object exists with wrong size: {key}')
            reused += 1
            continue
        os.makedirs(od, exist_ok=True)
        os.link(srcp, obj)
        a, b = os.stat(srcp), os.stat(obj)
        if (a.st_dev, a.st_ino, a.st_size) != (b.st_dev, b.st_ino, b.st_size) or b.st_size != size:
            raise SystemExit(f'hardlink check failed: {key}')
        linked += 1
    env = {'GIT_INDEX_FILE': os.path.join(stage, 'index.tmp'), 'GIT_AUTHOR_NAME': 'Bruno Aristimunha',
           'GIT_AUTHOR_EMAIL': 'b.aristimunha@gmail.com', 'GIT_COMMITTER_NAME': 'Bruno Aristimunha',
           'GIT_COMMITTER_EMAIL': 'b.aristimunha@gmail.com'}
    if os.path.exists(env['GIT_INDEX_FILE']):
        os.remove(env['GIT_INDEX_FILE'])
    git(tree, 'read-tree', base, env=env)
    staged = set(walk_rel(files_dir))
    old = [x for x in git(tree, 'ls-files', '-z', '--', 'code/review', env=env).decode('utf-8', 'surrogateescape').split('\0') if x]
    drop = [x for x in old if x not in staged]
    if drop:
        git(tree, 'update-index', '-z', '--force-remove', '--stdin', inp=('\0'.join(drop) + '\0').encode('utf-8', 'surrogateescape'), env=env)
    pdir = os.path.join(stage, 'ptr')
    os.makedirs(pdir, exist_ok=True)
    paths, tps = [], []
    for n, (tp, srcp, key, *_x) in enumerate(rows):
        pp = os.path.join(pdir, str(n))
        with open(pp, 'w') as fh:
            fh.write(f'/annex/objects/{key}\n')
        paths.append(pp)
        tps.append(tp)
    for tp in sorted(walk_rel(files_dir)):
        if tp.endswith('.tmp'):
            continue
        paths.append(os.path.join(files_dir, tp))
        tps.append(tp)
    shas = git(tree, 'hash-object', '-w', '--no-filters', '--stdin-paths', inp=('\n'.join(paths) + '\n').encode()).decode().split()
    assert len(shas) == len(tps)
    entries = b''.join(f'100644 {h}\t{tp}'.encode('utf-8', 'surrogateescape') + b'\0' for h, tp in zip(shas, tps))
    git(tree, 'update-index', '-z', '--add', '--index-info', inp=entries, env=env)
    lines = tps
    t = git(tree, 'write-tree', env=env).decode().strip()
    c = git(tree, 'commit-tree', t, '-p', base, '-m', message, env=env).decode().strip()
    os.remove(env['GIT_INDEX_FILE'])
    return {'commit': c, 'tree': t, 'dropped_review_files': drop, 'linked': linked, 'reused_objects': reused, 'annexed_new': len(rows), 'paths_written': len(lines)}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['prepare', 'commit'])
    ap.add_argument('--id', required=True)
    ap.add_argument('--stage', required=True)
    ap.add_argument('--tree')
    ap.add_argument('--base')
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--message')
    ap.add_argument('--files-tree')
    ap.add_argument('--conv-dir')
    a = ap.parse_args(argv)
    if a.cmd == 'prepare':
        rep = prepare(a.id, a.stage, a.tree, a.workers, files_tree=a.files_tree, conv_dir=a.conv_dir)
        print('PREPARE_OK', a.id, json.dumps({k: rep[k] for k in ('source_files', 'sourcedata_files', 'sourcedata_bytes', 'excluded',
                                                                   'excluded_reasons', 'files_with_dates', 'version_to', 'qc')}),
              'paper=' + str(rep['paper'].get('decision')))
    else:
        rep = json.load(open(os.path.join(a.stage, 'report.json')))
        msg = a.message or (f'{rep["version_to"]}: add sourcedata/ (original release, {rep["sourcedata_files"]} files), code/ '
                            f'(conversion code {rep["converter_commit"]}, review, gate), code/qc/ (units, channels)'
                            + (', sourcedata/paper/ (OA PDF)' if rep['paper'].get('decision') == 'included' else ''))
        r = commit(a.id, a.stage, a.tree, a.base, msg)
        with open(os.path.join(a.stage, 'commit.json'), 'w') as fh:
            json.dump(r, fh, indent=1)
        print('COMMIT_OK', a.id, json.dumps(r))


if __name__ == '__main__':
    sys.exit(main())
