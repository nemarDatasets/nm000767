"""Open downloaded container records and decide whether they hold a human fNIRS time series.

    python3 open_containers.py open MANIFEST.jsonl OUT_DIR [--shard I/N] [--redo] [--redo-kinds mat,mat73] [--cid CID ...]
    python3 open_containers.py index DATA_DIR OUT.jsonl [--exclude-manifest MANIFEST.jsonl]
    python3 open_containers.py decide OUT_DIR VERIFY_DIR DECISIONS.tsv OPENED.jsonl [--index INDEX.jsonl] [--precheck PRE.jsonl]
                                      [--tool-review TOOLS.tsv] [--manual MANUAL.tsv]

`open` walks every file of a record's target_dir (what download.py wrote), lists archive members (zip, tar*, gz, 7z, rar
when a backend exists; nested archives up to depth 3) and inspects up to MAX_PER_GROUP files per (extension) group:
  .snirf/.h5/.hdf5 and MATLAB v7.3 (h5py), .nirs/.mat v5 (scipy), .csv/.txt/.tsv/.dat (header + numeric table),
  .xlsx/.xls (openpyxl/xlrd), NIRx (.wl1/.wl2/.hdr), Artinis .oxy*, .xdf/.fif/.edf/.bdf/.vhdr headers, .npy/.npz headers,
  BIDS *_nirs.json sidecars.
Each inspected item gets {path, kind, shape, n_samples, n_ch, fs, fs_src, duration_s, tokens, signal, derived, why}; the
record result is OUT_DIR/rec/<safe cid>.json. `decide` turns results into one decision per record:
  VERIFIED_TS   human fNIRS time series: raw intensity / OD / HbO/HbR(/HbT) over time (>= ~60 s or >= 10 trials),
                sampling rate stated or inferable, fNIRS identity from format, channel/wavelength tokens or record text
  AMBIGUOUS     a time series exists but fNIRS identity, sampling rate or plausibility (fs > 100 Hz) is unresolved
  DERIVED_ONLY  only averages / betas / connectivity / per-channel values / short summary tables
  NO_TS         opened: no signal arrays at all (behaviour, documents, images, code)
  UNREADABLE    nothing downloaded (no public URL, HTTP 4xx) or every data file failed to open
  DUPLICATE     signal files identical (basename + size, or content CRC) to an already counted record
No network. Pure functions (`text_table`, `pick_signal_array`, `decide_record`) are unit-tested offline.
"""
import collections
import csv
import gzip
import io
import json
import math
import os
import re
import shutil
import sys
import tarfile
import tempfile
import zipfile
import zlib

try:
    import numpy as np
except Exception:  # noqa: BLE001
    np = None

CODE_TAG = 'oc-2026-11-04c'      # bump when inspectors change; --redo-kinds re-opens records written by older code
MAX_PER_GROUP = 6          # inspected files per extension group per record
MAX_MEMBER_READ = 1_500_000_000   # archive members above this are listed, not opened
MAX_MAT_FULL = 1_500_000_000      # load big MATLAB variables only below this file size
MAX_DEPTH = 3
TMP = os.environ.get('OPEN_TMP') or tempfile.gettempdir()

STRONG = {'snirf', 'nirs', 'oxy3', 'oxy4', 'oxy5', 'oxyproj', 'wl1', 'wl2', 'nirx', 'lufr', 'omm'}
ARCH = ('zip', 'tar', 'tgz', 'tar.gz', 'gz', '7z', 'rar', 'tar.bz2', 'tbz2', 'tar.xz', 'txz', 'bz2', 'xz')
TABLE = {'csv', 'txt', 'tsv', 'dat', 'asc', 'prn', 'log', 'evt'}
SHEET = {'xlsx', 'xls', 'xlsm'}
MATX = {'mat'}
HDF = {'h5', 'hdf5', 'hdf', 'snirf', 'nwb'}
HEADERS = {'xdf', 'fif', 'edf', 'bdf', 'vhdr', 'hdr', 'set', 'gdf'}
NPY = {'npy', 'npz'}
FRAME = {'parquet', 'feather', 'rdata', 'rda', 'rds'}
SKIP = {'pdf', 'doc', 'docx', 'png', 'jpg', 'jpeg', 'gif', 'tif', 'tiff', 'svg', 'md', 'py', 'm', 'r', 'ipynb', 'html', 'htm',
        'pptx', 'ppt', 'mp4', 'avi', 'mov', 'wav', 'mp3', 'bmp', 'eps', 'xml', 'js', 'css', 'rmd', 'sav', 'sps', 'spv', 'jasp',
        'omv', 'nii', 'dcm', 'stl', 'obj', 'exe', 'dll', 'jar', 'class', 'o', 'so', 'mlx', 'fig', 'p', 'mexa64', 'mexw64',
        'asv', 'json', 'yaml', 'yml', 'cfg', 'ini', 'rtf', 'odt', 'tex', 'bib', 'c', 'cpp', 'h', 'java', 'sh', 'bat', 'mdf'}

HB_TOK = re.compile(r'(?i)(\bhb[ort]\b|hbo2?|hhb|o2hb|deoxy|oxy[-_ ]?hb|\boxy\b|hbdiff|total[-_ ]?hb|\bhbt\b|\bod\b|optical density|'
                    r'\bs\d{1,2}[-_ ]?d\d{1,2}\b|\bd\d{1,2}[-_]s\d{1,2}\b|\b(?:69\d|7[0-9]\d|8[0-9]\d)\s?nm\b|wavelength|'
                    r'\bch\s?\d{1,3}\b|channel\s?\d+|\bcmd\b|\bintensity\b|\braw\s?nirs|fnirs|\bnirs\b)')
FNIRS_ID = re.compile(r'(?i)(hb[ort]\b|hbo2?|hhb|o2hb|deoxy|oxy[-_ ]?hb|oxyhb|\bhbt\b|s\d{1,2}[-_ ]?d\d{1,2}|'
                      r'wavelength|69\d\s?nm|7[0-9]\d\s?nm|8[0-9]\d\s?nm|fnirs|nirs|optical density|\bod\b|oxy|hemoglobin|haemoglobin)')
DERIV_TOK = re.compile(r'(?i)(\bavg\b|average|averaged|grand|\bmean\b|block[-_ ]?av|\bbeta|\bglm\b|t[-_]?stat|tvalue|t[-_]?map|'
                       r'contrast|connectiv|\bcorr|coherence|\bwtc\b|\bplv\b|\bfc\b|summary|\bstats?\b|anova|auc|peak|'
                       r'questionnaire|behav|rating|survey|demograph|accuracy|reaction[-_ ]?time|\brt\b|scores?\b)')
EEG_TOK = re.compile(r'(?i)\b(fp1|fp2|fz|cz|pz|oz|c3|c4|f3|f4|p3|p4|o1|o2|t7|t8|eog|ecg|emg|gsr|eda)\b')
NOT_SIGNAL = re.compile(r'(?i)(time(?!_?series)|label|onset|stim|marker|mark$|event|cond|names?$|index|idx|^chan|pos$|coord|xyz|mni|^ml$|'
                        r'^sd$|mask|design|regress|^x?beta|tstat|^spm|^xvol|^xx|^vox|weight|^w$|^s$|aux|geom|circle|^xy|layout|probe|mesh|'
                        r'^element|^node|^face|^vert|^edge|#refs#|^x0$|^xx$|kernel|bias|weights?$|model|optimi|embedding|'
                        r'^taus?$|dense|conv|filter_?bank)')
NOT_SIGNAL_PARENT = re.compile(r'(?i)^(spm|xx|xvol|xy2dcircle|probeinfo|geom|design|model_weights|optimizer_weights|#refs#)$')
TOOL_PATH = re.compile(r'(?i)(homer|toolbox|utilities|(^|/)src_|example|(^|/)sample|demo|tutorial|install|/extdata/|/inst/|'
                       r'smoke_test|/tests?/|/docs?/)')
FS_NAME = re.compile(r'(?i)^(fs|f_s|srate|sfreq|sf|samplingrate|sampling_rate|samplingfrequency|sampling_frequency|fsample|'
                     r'freq|frequency|samplerate|sample_rate|hz|sr|fs_nirs|nirs_fs|fsnirs|sampfreq)$')
TIME_NAME = re.compile(r'(?i)^(t|time|times|tvec|timestamps?|time_?s|time_?sec|time\(s(ec)?\)|sec|seconds|tt|timepoints?)$')


def ext_of(name):
    n = name.lower()
    for e in ('tar.gz', 'tar.bz2', 'tar.xz', 'nii.gz'):
        if n.endswith('.' + e):
            return e
    b = os.path.basename(n)
    return b.rsplit('.', 1)[-1] if '.' in b else ''


def safe_cid(cid):
    return re.sub(r'[^A-Za-z0-9._-]+', '_', cid)


# ------------------------------------------------------------------ numeric helpers
def fs_from_time(t):
    """Sampling rate from a monotonic time vector (seconds; ms when the step is >= 5 and the span looks like ms)."""
    if np is None:
        return None
    try:
        t = np.asarray(t, dtype=float).ravel()
    except Exception:  # noqa: BLE001
        return None
    t = t[np.isfinite(t)]
    if t.size < 20:
        return None
    d = np.diff(t[:5000])
    if d.size == 0 or not np.all(d > 0):
        return None
    step = float(np.median(d))
    if step <= 0:
        return None
    if np.std(d) > 0.2 * step and np.mean(np.abs(d - step) > 0.2 * step) > 0.1:
        return None              # irregular: event times, not a sampling clock
    fs = 1.0 / step
    if 5 <= step <= 1000 and fs < 0.25:      # milliseconds clock
        fs = 1000.0 / step
    return round(fs, 4)


def signal_stats(a):
    """Bounded look at a 2-D (samples x channels) numeric array: varies, not binary, not identical columns."""
    a = np.asarray(a)
    if a.ndim == 1:
        a = a[:, None]
    n = a.shape[0]
    idx = np.linspace(0, n - 1, num=min(n, 4000)).astype(int)
    s = np.asarray(a[idx, :min(a.shape[1], 64)], dtype=float)
    s = s[:, np.all(np.isfinite(s), axis=0)] if s.size else s
    if s.size == 0:
        return {'varies': False, 'binary': False, 'uniq_frac': 0.0}
    sd = np.nanstd(s, axis=0)
    uniq = np.mean([len(np.unique(s[:, j])) / s.shape[0] for j in range(min(s.shape[1], 16))])
    binary = all(len(np.unique(s[:, j])) <= 3 for j in range(min(s.shape[1], 16)))
    return {'varies': bool(np.any(sd > 0)), 'binary': bool(binary), 'uniq_frac': round(float(uniq), 4),
            'min': float(np.nanmin(s)), 'max': float(np.nanmax(s))}


def pick_signal_array(arrays, scalars=None, times=None):
    """Choose the best time-series candidate among {path: ndarray-like with .shape}.

    Returns dict(path, shape, n_samples, n_ch, n_trials, fs, fs_src) or None. Long axis >= 300 samples, channels 1..2000;
    square matrices (connectivity) and 1-D vectors that are themselves time vectors are skipped.
    """
    best = None
    scalars = scalars or {}
    times = times or {}
    for p, a in arrays.items():
        shp = tuple(int(x) for x in getattr(a, 'shape', ()) or ())
        if len(shp) == 0 or len(shp) > 3:
            continue
        leaf = p.split('/')[-1].split('.')[-1]
        if TIME_NAME.match(leaf) or FS_NAME.match(leaf) or NOT_SIGNAL.search(leaf) or any(
                NOT_SIGNAL_PARENT.match(c) for c in re.split(r'[./{}\[\]]+', p)[:-1]):
            continue
        dims = sorted(shp, reverse=True)
        L = dims[0]
        epochs = len(shp) == 3 and L >= 50 and dims[1] >= 10      # trials x time x channels (many short trials)
        if L < 300 and not epochs:
            continue
        rest = [d for d in shp]
        rest.remove(L)
        nch = rest[0] if len(rest) >= 1 else 1
        ntr = rest[1] if len(rest) == 2 else 1
        if len(shp) == 2 and shp[0] == shp[1]:
            continue
        if nch > 2000 or (len(shp) == 3 and min(shp) > 2000):
            continue
        if len(shp) == 1 and leaf.lower() not in ('d', 'data', 'hbo', 'hbr', 'hbt', 'signal', 'od', 'raw', 'x', 'y'):
            continue
        if len(shp) == 3:      # trials x time x channels in any order: time = longest, channels <= trials or the rest
            nch, ntr = (rest[0], rest[1]) if rest[0] <= rest[1] else (rest[1], rest[0])
        score = (1 if FNIRS_ID.search(leaf) or leaf in ('d', 'dc', 'dod') else 0, 1 if nch >= 2 else 0,
                 1 if FNIRS_ID.search(p) else 0, L * max(nch, 1))
        fs, fs_src = None, ''
        for tp, tv in times.items():
            if tv is not None and getattr(tv, 'size', 0) == L:
                f = fs_from_time(tv)
                if f:
                    fs, fs_src = f, 'time vector ' + tp
                    break
        if fs is None:
            for sp, sv in scalars.items():
                if FS_NAME.match(sp.split('/')[-1].split('.')[-1]):
                    try:
                        v = float(sv)
                    except Exception:  # noqa: BLE001
                        continue
                    if 0.05 < v < 100000:
                        fs, fs_src = v, 'variable ' + sp
                        break
        cand = {'path': p, 'shape': list(shp), 'n_samples': L, 'n_ch': nch, 'n_trials': ntr, 'fs': fs, 'fs_src': fs_src,
                '_score': score}
        if best is None or cand['_score'] > best['_score']:
            best = cand
    if best:
        best.pop('_score')
    return best


# ------------------------------------------------------------------ text tables
VENDOR_FS = [
    (re.compile(r'(?i)sampling\s*period\s*\[?s\]?\s*[,:\t ]\s*([0-9.]+)'), 'period'),           # Hitachi ETG
    (re.compile(r'(?i)sampling\s*(?:rate|frequency|freq)\s*(?:\[?hz\]?)?\s*[=,:\t ]\s*"?([0-9.]+)'), 'rate'),  # NIRx/Artinis/generic
    (re.compile(r'(?i)(?:datafile\s*)?sample\s*rate\s*[=,:\t ]\s*([0-9.]+)'), 'rate'),
    (re.compile(r'(?i)\bfs\s*[=:]\s*([0-9.]+)'), 'rate'),
]


def _split(line, delim):
    if delim == 'ws':
        return line.split()
    return [x.strip().strip('"') for x in line.split(delim)]


def _num(x):
    try:
        v = float(x.replace(',', '.') if x.count(',') == 1 and '.' not in x else x)
        return v if math.isfinite(v) else None
    except Exception:  # noqa: BLE001
        return None


def text_table(head, size=None):
    """Parse the first bytes of a text export: header tokens, numeric rows, columns, fs, estimated rows in the file."""
    txt = head.decode('utf-8', 'replace') if isinstance(head, (bytes, bytearray)) else head
    lines = txt.splitlines()
    if size and len(head) < size and lines:
        lines = lines[:-1]                       # last line may be cut
    out = {'kind': 'table', 'lines_read': len(lines)}
    if not lines:
        return out
    sample = [ln for ln in lines[:400] if ln.strip()]
    counts = {d: collections.Counter(ln.count(d) for ln in sample[-200:]).most_common(1)[0] for d in ('\t', ',', ';')}
    delim = max(counts, key=lambda d: (counts[d][0] > 0) * counts[d][1] * (1 + counts[d][0] / 100))
    if counts[delim][0] == 0:
        delim = 'ws'
    rows, header, hdr_idx = [], None, None
    meta = []
    for i, ln in enumerate(lines):
        cells = _split(ln, delim)
        cells = [c for c in cells if c != ''] if delim == 'ws' else cells
        vals = [_num(c) for c in cells]
        nn = sum(v is not None for v in vals)
        if cells and nn >= max(2, 0.8 * len([c for c in cells if c])):
            rows.append(vals)
        else:
            if rows and len(rows) < 3:
                rows = []                         # a few numeric lines inside the preamble
            if not rows:
                if any(re.search(r'[A-Za-z]', c) for c in cells):
                    header, hdr_idx = cells, i
                meta.append(ln)
    ncols = collections.Counter(len(r) for r in rows).most_common(1)[0][0] if rows else 0
    rows = [r for r in rows if len(r) == ncols]
    out.update({'delim': delim, 'header': (header or [])[:40], 'n_cols': ncols, 'numeric_rows_head': len(rows)})
    toks = sorted({m.group(0).lower() for c in (header or []) + meta[-30:] for m in [HB_TOK.search(str(c))] if m})
    out['tokens'] = toks[:20]
    out['eeg_tokens'] = sorted({m.group(0).lower() for c in (header or []) for m in [EEG_TOK.search(str(c))] if m})[:10]
    out['deriv_tokens'] = sorted({m.group(0).lower() for c in (header or []) + meta[-10:] for m in [DERIV_TOK.search(str(c))] if m})[:10]
    est = len(rows)
    if size and rows and len(head) < size:
        used = len('\n'.join(lines[-len(rows):]).encode()) or 1
        est = int(len(rows) + (size - len(head)) / (used / len(rows)))
    out['n_rows_est'] = est
    fs, src = None, ''
    pre = '\n'.join(meta[:200])
    for rx, kind in VENDOR_FS:
        m = rx.search(pre)
        if m:
            v = _num(m.group(1))
            if v and v > 0:
                fs, src = (1.0 / v if kind == 'period' else v), 'header: ' + m.group(0)[:60]
                break
    if fs is None and rows and np is not None:
        a = np.array([[x if x is not None else np.nan for x in r] for r in rows[:3000]], dtype=float)
        cand_cols = []
        if header and len(header) == ncols:
            cand_cols = [j for j, h in enumerate(header) if TIME_NAME.match(re.sub(r'\s+', '', h.lower())) or
                         re.match(r'(?i)^time', h.strip())]
        named = bool(cand_cols)
        if not cand_cols and (not header or len(header) != ncols):
            cand_cols = [0]                       # headerless export: first column is usually the clock
        for j in cand_cols:
            col = a[:, j]
            if not named and np.all(np.mod(col[np.isfinite(col)], 1) == 0) and np.nanmedian(np.diff(col)) == 1:
                out['index_column'] = j            # 1, 2, 3 ... is a sample counter, not seconds
                continue
            f = fs_from_time(col)
            if f:
                fs, src = f, f'time column {j}' + (f' ({header[j]})' if header and j < len(header) else '')
                break
    out['fs'], out['fs_src'] = (round(fs, 4) if fs else None), src
    if rows and np is not None:
        a = np.array([[x if x is not None else np.nan for x in r] for r in rows[:4000]], dtype=float)
        sig_cols = [j for j in range(ncols) if j not in (0,)] or [0]
        st = signal_stats(a[:, sig_cols[:64]])
        out.update({'varies': st['varies'], 'binary': st['binary'], 'uniq_frac': st['uniq_frac']})
    return out


def table_verdict(t, fname, record_fnirs=True):
    """('ts'|'deriv'|'none', why) for a parsed table."""
    n, c = t.get('n_rows_est') or 0, t.get('n_cols') or 0
    fs = t.get('fs')
    dur = n / fs if fs else None
    named_deriv = bool(DERIV_TOK.search(os.path.basename(fname))) or bool(t.get('deriv_tokens'))
    if c >= 2 and n >= 300 and t.get('varies') and not t.get('binary'):
        if named_deriv and not [x for x in t.get('tokens') or [] if FNIRS_ID.search(x)]:
            return 'deriv', f'{n} rows x {c} cols but derived names {t.get("deriv_tokens")}'
        return 'ts', f'{n} rows x {c} cols, fs={fs} ({t.get("fs_src")}), dur={round(dur) if dur else None}s, tokens={t.get("tokens", [])[:6]}'
    if c >= 1 and 0 < n < 300:
        return 'deriv', f'short table {n} rows x {c} cols'
    return 'none', f'{n} rows x {c} cols'


# ------------------------------------------------------------------ inspectors
def insp_text(path, name, size):
    with open(path, 'rb') as f:
        head = f.read(1 << 20)
    if b'\x00' in head[:4096]:
        return {'kind': 'binary', 'why': 'binary content'}
    t = text_table(head, size)
    v, why = table_verdict(t, name)
    t.update({'verdict': v, 'why': why})
    return t


def insp_sheet(path, name, size):
    out = {'kind': 'sheet', 'sheets': []}
    e = ext_of(name)
    try:
        if e in ('xlsx', 'xlsm'):
            import openpyxl
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            for ws in wb.worksheets[:12]:
                buf = io.StringIO()
                w = csv.writer(buf)
                nrow = 0
                for row in ws.iter_rows(values_only=True):
                    nrow += 1
                    if nrow <= 3000:
                        w.writerow(['' if v is None else v for v in row])
                    elif nrow > 2_000_000:
                        break
                t = text_table(buf.getvalue())
                t['n_rows_est'] = max(t.get('n_rows_est') or 0, nrow - (len(t.get('header') or []) and 1))
                v, why = table_verdict(t, name + ':' + ws.title)
                out['sheets'].append({'sheet': ws.title, 'max_row': nrow, 'verdict': v, 'why': why, 'fs': t.get('fs'),
                                      'tokens': t.get('tokens'), 'header': (t.get('header') or [])[:12], 'n_cols': t.get('n_cols'),
                                      'n_rows_est': t.get('n_rows_est'), 'eeg_tokens': t.get('eeg_tokens')})
            wb.close()
        else:
            import xlrd
            wb = xlrd.open_workbook(path, on_demand=True)
            for sh in wb.sheets()[:12]:
                buf = io.StringIO()
                w = csv.writer(buf)
                for i in range(min(sh.nrows, 3000)):
                    w.writerow(sh.row_values(i))
                t = text_table(buf.getvalue())
                t['n_rows_est'] = max(t.get('n_rows_est') or 0, sh.nrows - 1)
                v, why = table_verdict(t, name + ':' + sh.name)
                out['sheets'].append({'sheet': sh.name, 'max_row': sh.nrows, 'verdict': v, 'why': why, 'fs': t.get('fs'),
                                      'tokens': t.get('tokens'), 'header': (t.get('header') or [])[:12], 'n_cols': t.get('n_cols'),
                                      'n_rows_est': t.get('n_rows_est'), 'eeg_tokens': t.get('eeg_tokens')})
    except Exception as e:  # noqa: BLE001
        out['error'] = repr(e)[:200]
    vs = [s for s in out['sheets'] if s['verdict'] == 'ts']
    best = max(vs, key=lambda s: s['n_rows_est'] or 0) if vs else None
    if best:
        out.update({'verdict': 'ts', 'why': f"sheet {best['sheet']}: {best['why']}", 'fs': best['fs'], 'tokens': best['tokens'],
                    'n_rows_est': best['n_rows_est'], 'n_cols': best['n_cols'], 'header': best['header'],
                    'eeg_tokens': best['eeg_tokens']})
    elif any(s['verdict'] == 'deriv' for s in out['sheets']):
        out.update({'verdict': 'deriv', 'why': '; '.join(f"{s['sheet']}: {s['why']}" for s in out['sheets'][:4])})
    else:
        out.update({'verdict': 'none', 'why': out.get('error') or 'no numeric sheet'})
    return out


def _h5_walk(f, limit=4000):
    arrays, scalars, times, strings = {}, {}, {}, []
    n = [0]

    def visit(name, obj):
        n[0] += 1
        if n[0] > limit:
            return
        import h5py
        if isinstance(obj, h5py.Dataset):
            shp = obj.shape
            size = int(np.prod(shp)) if shp else 1
            leaf = name.split('/')[-1]
            if obj.dtype.kind in 'fiu':
                if size == 1:
                    try:
                        scalars[name] = float(np.asarray(obj[()]).ravel()[0])
                    except Exception:  # noqa: BLE001
                        pass
                elif TIME_NAME.match(leaf) and size <= 5_000_000:
                    times[name] = np.asarray(obj[()]).ravel()
                else:
                    sq = tuple(d for d in shp if d != 1) or (1,)
                    arrays[name] = _Shape(sq, obj)
            elif obj.dtype.kind in 'SOU' and size <= 50:
                try:
                    strings.append(f'{name}={obj[()]!r}'[:120])
                except Exception:  # noqa: BLE001
                    pass
    f.visititems(visit)
    return arrays, scalars, times, strings


class _Shape:
    def __init__(self, shape, ref=None):
        self.shape = shape
        self.ref = ref
        self.size = int(np.prod(shape)) if np is not None else 0


def insp_hdf(path, name, size):
    import h5py
    out = {'kind': 'snirf' if ext_of(name) == 'snirf' else 'hdf5'}
    with h5py.File(path, 'r') as f:
        keys = list(f.keys())[:30]
        out['keys'] = keys
        if 'nirs' in keys or any(k.startswith('nirs') for k in keys):        # SNIRF
            g = f[[k for k in keys if k.startswith('nirs')][0]]
            d = g.get('data1') or g.get('data')
            if d is not None and 'dataTimeSeries' in d:
                ts = d['dataTimeSeries']
                t = np.asarray(d['time'][()]).ravel() if 'time' in d else np.array([])
                fs = fs_from_time(t) if t.size > 2 else (1.0 / float(t[1]) if t.size == 2 and t[1] > 0 else None)
                nml = len([k for k in d.keys() if k.startswith('measurementList')])
                wl = []
                if 'probe' in g and 'wavelengths' in g['probe']:
                    wl = [float(x) for x in np.asarray(g['probe/wavelengths'][()]).ravel()[:4]]
                types = sorted({int(np.asarray(d[k]['dataType'][()]).ravel()[0]) for k in d.keys()
                                if k.startswith('measurementList') and 'dataType' in d[k]})[:5]
                n = ts.shape[0]
                st = signal_stats(ts[:min(n, 20000)]) if n else {}
                out.update({'shape': list(ts.shape), 'n_samples': n, 'n_ch': ts.shape[1] if ts.ndim > 1 else 1, 'fs': fs,
                            'fs_src': 'snirf time', 'wavelengths': wl, 'n_measurementList': nml, 'dataType': types,
                            'tokens': ['snirf'], 'varies': st.get('varies'), 'binary': st.get('binary')})
                out['verdict'] = 'ts' if n >= 50 and st.get('varies') else 'none'
                out['why'] = f"SNIRF dataTimeSeries {list(ts.shape)} fs={fs} wl={wl} types={types}"
                return out
        arrays, scalars, times, strings = _h5_walk(f)
        best = pick_signal_array(arrays, scalars, times)
        out['n_arrays'] = len(arrays)
        out['arrays'] = [(k, list(v.shape)) for k, v in sorted(arrays.items(), key=lambda kv: -kv[1].size)[:10]]
        out['scalars'] = {k: v for k, v in list(scalars.items())[:20]}
        if best:
            ref = arrays[best['path']].ref
            try:
                n = ref.shape[0]
                if ref.ndim == 2 and ref.shape[0] < ref.shape[1]:
                    samp = np.asarray(ref[:min(n, 256), :4000])
                else:
                    samp = np.asarray(ref[:min(n, 4000)] if ref.ndim <= 2 else ref[:min(n, 50)])
                samp = samp.reshape(samp.shape[0], -1) if samp.ndim > 2 else samp
                if samp.ndim == 2 and samp.shape[0] < samp.shape[1]:
                    samp = samp.T
                st = signal_stats(samp)
            except Exception as e:  # noqa: BLE001
                st = {'error': repr(e)[:100]}
            best.update({k: st.get(k) for k in ('varies', 'binary', 'uniq_frac')})
            out.update(best)
            out['tokens'] = sorted({m.group(0).lower() for k in list(arrays) + list(scalars) for m in [FNIRS_ID.search(k)] if m})[:10]
            out['verdict'] = 'ts' if best.get('varies') and not best.get('binary') else 'none'
            out['why'] = f"array {best['path']} {best['shape']} fs={best['fs']} ({best['fs_src']})"
        else:
            out['verdict'] = 'deriv' if arrays else 'none'
            out['why'] = f"no long array; largest {out['arrays'][:3]}"
    return out


def _mat_is_v73(path):
    with open(path, 'rb') as f:
        h = f.read(600)
    return b'MATLAB 7.3' in h[:128] or h[512:520].startswith(b'\x89HDF')


def _mat_walk(obj, prefix, arrays, scalars, times, depth=0, budget=None):
    budget = budget if budget is not None else [3000]
    if budget[0] <= 0 or depth > 5:
        return
    budget[0] -= 1
    if isinstance(obj, np.ndarray):
        if obj.dtype.names:                       # struct array
            for i, el in enumerate(obj.ravel()[:20]):
                for fn in obj.dtype.names:
                    _mat_walk(el[fn], f'{prefix}.{fn}' + (f'[{i}]' if obj.size > 1 else ''), arrays, scalars, times, depth + 1, budget)
            return
        if obj.dtype == object:                   # cell array
            for i, el in enumerate(obj.ravel()[:200]):
                _mat_walk(el, f'{prefix}{{{i}}}', arrays, scalars, times, depth + 1, budget)
            return
        if obj.dtype.kind in 'fiub' and obj.size:
            leaf = prefix.split('.')[-1].split('{')[0]
            if obj.size == 1:
                scalars[prefix] = float(obj.ravel()[0])
            elif TIME_NAME.match(leaf) and min(obj.shape) == 1:
                times[prefix] = obj.ravel()
            else:
                sq = np.squeeze(obj)
                arrays[prefix] = sq
        return
    if hasattr(obj, '_fieldnames'):               # mat_struct
        for fn in obj._fieldnames[:200]:
            _mat_walk(getattr(obj, fn), f'{prefix}.{fn}', arrays, scalars, times, depth + 1, budget)


def insp_mat(path, name, size):
    if _mat_is_v73(path):
        out = insp_hdf(path, name, size)
        out['kind'] = 'mat73'
        return out
    import scipy.io as sio
    out = {'kind': 'mat'}
    try:
        who = sio.whosmat(path)
    except Exception as e:  # noqa: BLE001
        return {'kind': 'mat', 'verdict': 'error', 'why': 'whosmat: ' + repr(e)[:150]}
    out['vars'] = [(n, list(s), c) for n, s, c in who[:40]]
    small = [n for n, s, c in who if int(np.prod(s) if s else 1) <= 2_000_000 or c in ('struct', 'cell')]
    big = [n for n, s, c in who if n not in small]
    load = small[:60]
    if size <= MAX_MAT_FULL:
        load += big[:3]
    if not load:
        out.update({'verdict': 'none', 'why': f'vars {out["vars"][:6]} not loaded (file {size} bytes)'})
        best = pick_signal_array({n: _Shape(tuple(s)) for n, s, c in who if c not in ('struct', 'cell', 'char')})
        if best:
            out.update(best)
            out['verdict'] = 'ts_unloaded'
            out['why'] = f'whosmat only: {best["path"]} {best["shape"]}'
        return out
    try:
        m = sio.loadmat(path, variable_names=load, squeeze_me=False, struct_as_record=True, verify_compressed_data_integrity=False)
    except Exception as e:  # noqa: BLE001
        return {**out, 'verdict': 'error', 'why': 'loadmat: ' + repr(e)[:150]}
    arrays, scalars, times = {}, {}, {}
    for k, v in m.items():
        if not k.startswith('__'):
            _mat_walk(v, k, arrays, scalars, times)
    for n, s, c in who:
        if n in big and n not in m:
            arrays[n] = _Shape(tuple(d for d in s if d != 1))
    homer = {'d', 't'} <= set(m) or {'d', 'SD'} <= set(m)
    best = pick_signal_array(arrays, scalars, times)
    out['n_arrays'] = len(arrays)
    out['arrays'] = [(k, list(np.shape(v)) if not isinstance(v, _Shape) else list(v.shape))
                     for k, v in sorted(arrays.items(), key=lambda kv: -int(np.prod(np.shape(kv[1]) if not isinstance(kv[1], _Shape) else kv[1].shape)))[:10]]
    out['scalars'] = {k: v for k, v in list(scalars.items())[:20]}
    out['tokens'] = sorted({mm.group(0).lower() for k in list(arrays) + list(scalars) + list(times) for mm in [FNIRS_ID.search(k)] if mm})[:10]
    if homer:
        out['tokens'] = sorted(set(out['tokens']) | {'homer d/t/SD'})
        if 'SD' in m:
            try:
                sd = m['SD']
                lam = sd['Lambda'][0, 0].ravel().tolist() if 'Lambda' in sd.dtype.names else []
                out['wavelengths'] = [float(x) for x in lam][:4]
            except Exception:  # noqa: BLE001
                pass
    if best:
        a = arrays[best['path']]
        if not isinstance(a, _Shape):
            x = np.asarray(a)
            L = best['n_samples']
            ax = list(x.shape).index(L)
            x = np.moveaxis(x, ax, 0).reshape(L, -1)
            st = signal_stats(x)
            best.update({k: st.get(k) for k in ('varies', 'binary', 'uniq_frac')})
            out['verdict'] = 'ts' if st['varies'] and not st['binary'] else 'none'
        else:
            out['verdict'] = 'ts_unloaded'
        out.update(best)
        out['why'] = f"{'Homer .nirs; ' if homer else ''}array {best['path']} {best['shape']} fs={best['fs']} ({best['fs_src']})"
    else:
        out['verdict'] = 'deriv' if arrays else 'none'
        out['why'] = f"no long array; largest {out['arrays'][:3]}"
    return out


def insp_header(path, name, size):
    e = ext_of(name)
    with open(path, 'rb') as f:
        head = f.read(1 << 20)
    low = head.lower()
    out = {'kind': e}
    if e == 'xdf':
        types = re.findall(rb'<type>([^<]{1,40})</type>', head)
        srates = re.findall(rb'<nominal_srate>([^<]{1,20})</nominal_srate>', head)
        names = re.findall(rb'<name>([^<]{1,60})</name>', head)
        out.update({'streams': [t.decode('latin1') for t in types][:10], 'srates': [s.decode('latin1') for s in srates][:10],
                    'names': [n.decode('latin1') for n in names][:10]})
        nirs = [i for i, t in enumerate(types) if re.search(rb'(?i)nirs|hb|oxy', t)] or \
               [i for i, n in enumerate(names) if re.search(rb'(?i)nirs|nirx|aurora|oxysoft|brite|octamon|hb', n)]
        if nirs:
            fs = _num(out['srates'][nirs[0]]) if nirs[0] < len(out['srates']) else None
            out.update({'verdict': 'ts', 'fs': fs, 'fs_src': 'xdf nominal_srate', 'tokens': ['xdf nirs stream'],
                        'why': f"XDF NIRS stream {out['streams'][:4]} {out['names'][:4]} srate {out['srates'][:4]}"})
        else:
            out.update({'verdict': 'none', 'why': f"XDF streams {out['streams'][:6]}"})
        return out
    if e in ('edf', 'bdf'):
        try:
            ns = int(head[252:256])
            labels = [head[256 + 16 * i:256 + 16 * (i + 1)].decode('latin1').strip() for i in range(ns)]
            nrec = int(head[236:244])
            dur = float(head[244:252])
            off = 256 + ns * 216
            nsamp = [int(head[off + 8 * i: off + 8 * (i + 1)]) for i in range(ns)]
            fs = nsamp[0] / dur if dur else None
            nirs = [lb for lb in labels if FNIRS_ID.search(lb) or re.search(r'(?i)S\d+[-_ ]?D\d+', lb)]
            out.update({'labels': labels[:20], 'n_ch': ns, 'fs': fs, 'duration_s': nrec * dur, 'fs_src': 'EDF header',
                        'tokens': nirs[:8], 'verdict': 'ts' if nirs else 'none',
                        'why': f"EDF {ns} ch fs={fs} dur={nrec * dur}s nirs-labels {nirs[:4]}"})
        except Exception as e2:  # noqa: BLE001
            out.update({'verdict': 'error', 'why': 'edf header ' + repr(e2)[:100]})
        return out
    if e == 'hdr':          # NIRx header
        m = re.search(rb'(?i)SamplingRate\s*=\s*([0-9.]+)', head)
        if m or b'nirstar' in low or b'nirx' in low or b'[gaininfo]' in low:
            out.update({'verdict': 'meta', 'fs': _num(m.group(1).decode()) if m else None, 'fs_src': 'NIRx .hdr',
                        'tokens': ['nirx hdr'], 'why': 'NIRx header'})
        else:
            out.update({'verdict': 'none', 'why': 'hdr (not NIRx)'})
        return out
    nirs = re.findall(rb'(?i)(fnirs_cw_amplitude|fnirs_od|hbo|hbr|nirs)', head[:1 << 20])
    out.update({'verdict': 'ts' if nirs else 'none', 'tokens': sorted({x.decode().lower() for x in nirs})[:6],
                'why': f'{e} header nirs tokens {sorted({x.decode().lower() for x in nirs})[:6]}'})
    return out


def _frame_verdict(df, name, n_rows=None):
    """Table verdict for a pandas DataFrame (parquet/feather/RData); list-valued cells = one trial/recording per row."""
    out = {'kind': 'frame', 'columns': [str(c) for c in df.columns[:40]], 'n_rows_est': int(n_rows or len(df))}
    lst = [c for c in df.columns if len(df) and hasattr(df[c].iloc[0], '__len__') and not isinstance(df[c].iloc[0], (str, bytes))]
    if lst:
        lens = {str(c): len(df[c].iloc[0]) for c in lst}
        c0 = max(lens, key=lens.get)
        L = lens[c0]
        first = np.asarray(df[c0].iloc[0])
        out.update({'list_columns': lens, 'n_samples': int(first.shape[0]) if first.ndim else L,
                    'n_ch': int(np.prod(first.shape[1:])) if first.ndim > 1 else len(lst), 'n_trials': out['n_rows_est']})
        toks = sorted({m.group(0).lower() for c in out['columns'] for m in [FNIRS_ID.search(c)] if m})
        out['tokens'] = toks[:10]
        fsc = [c for c in df.columns if FS_NAME.match(str(c))]
        if fsc:
            try:
                out['fs'], out['fs_src'] = float(df[fsc[0]].iloc[0]), 'column ' + str(fsc[0])
            except Exception:  # noqa: BLE001
                pass
        try:
            st = signal_stats(first.reshape(first.shape[0], -1) if first.ndim else first)
        except Exception:  # noqa: BLE001
            st = {'varies': True, 'binary': False}
        ok = L >= 50 and st.get('varies') and not st.get('binary')
        out['verdict'] = 'ts' if ok else 'deriv'
        out['why'] = f"{out['n_rows_est']} rows with list columns {dict(list(lens.items())[:4])}, fs={out.get('fs')}"
        return out
    buf = io.StringIO()
    df.head(3000).to_csv(buf, index=False)
    t = text_table(buf.getvalue())
    t['n_rows_est'] = out['n_rows_est']
    v, why = table_verdict(t, name)
    out.update({k: t.get(k) for k in ('fs', 'fs_src', 'tokens', 'eeg_tokens', 'n_cols', 'header', 'varies', 'binary')})
    out.update({'verdict': v, 'why': why})
    return out


def insp_frame(path, name, size):
    e = ext_of(name)
    try:
        if e == 'parquet':
            import pyarrow.parquet as pq
            pf = pq.ParquetFile(path)
            n = pf.metadata.num_rows
            df = pf.read_row_group(0).to_pandas().head(3000) if pf.num_row_groups else None
            if df is None:
                return {'kind': 'parquet', 'verdict': 'none', 'why': 'empty parquet'}
            out = _frame_verdict(df, name, n)
        elif e == 'feather':
            import pandas as pd
            df = pd.read_feather(path)
            out = _frame_verdict(df, name)
        else:
            import pyreadr
            res = pyreadr.read_r(path)
            best = None
            for k, df in list(res.items())[:10]:
                o = _frame_verdict(df, f'{name}:{k}')
                o['object'] = k
                if best is None or (o['verdict'] == 'ts') > (best['verdict'] == 'ts'):
                    best = o
            out = best or {'verdict': 'none', 'why': 'no R data frames'}
        out['kind'] = e
        return out
    except Exception as ex:  # noqa: BLE001
        return {'kind': e, 'verdict': 'error', 'why': repr(ex)[:200]}


def insp_npy(path, name, size):
    out = {'kind': 'npy'}
    try:
        if ext_of(name) == 'npy':
            arrs = {'arr': np.load(path, mmap_mode='r', allow_pickle=False)}
        else:
            z = np.load(path, allow_pickle=False)
            arrs = {k: z[k] for k in z.files[:20]}
        best = pick_signal_array(arrs)
        out['arrays'] = [(k, list(v.shape)) for k, v in arrs.items()][:10]
        if best:
            x = np.asarray(arrs[best['path']])
            L = best['n_samples']
            x = np.moveaxis(x, list(x.shape).index(L), 0).reshape(L, -1)
            st = signal_stats(x)
            out.update(best)
            out['verdict'] = 'ts' if st['varies'] and not st['binary'] else 'none'
            out['why'] = f"npy {best['path']} {best['shape']}"
        else:
            out.update({'verdict': 'deriv', 'why': f"no long array {out['arrays'][:3]}"})
    except Exception as e:  # noqa: BLE001
        out.update({'verdict': 'error', 'why': repr(e)[:150]})
    return out


def insp_strong(path, name, size):
    e = ext_of(name)
    if e == 'nirs':
        out = insp_mat(path, name, size)
        out['kind'] = 'nirs'
        if out.get('verdict') not in ('ts',):
            out['verdict'] = 'ts' if size > 20000 else out.get('verdict')
        return out
    if e == 'snirf':
        return insp_hdf(path, name, size)
    if e in ('wl1', 'wl2'):
        with open(path, 'rb') as f:
            head = f.read(1 << 20)
        t = text_table(head, size)
        out = {'kind': e, 'n_rows_est': t.get('n_rows_est'), 'n_cols': t.get('n_cols'), 'tokens': ['nirx ' + e],
               'varies': t.get('varies'), 'verdict': 'ts' if (t.get('n_rows_est') or 0) >= 50 else 'none',
               'why': f"NIRx {e}: {t.get('n_rows_est')} samples x {t.get('n_cols')} channels"}
        return out
    return {'kind': e, 'verdict': 'ts' if size > 50000 else 'none', 'tokens': [e],
            'why': f'{e} recording file ({size} bytes; vendor binary, not parsed)'}


def inspect_file(path, name, size):
    e = ext_of(name)
    try:
        if e in STRONG:
            r = insp_strong(path, name, size)
        elif e in MATX:
            r = insp_mat(path, name, size)
        elif e in HDF:
            r = insp_hdf(path, name, size)
        elif e in SHEET:
            r = insp_sheet(path, name, size)
        elif e in HEADERS:
            r = insp_header(path, name, size)
        elif e in NPY:
            r = insp_npy(path, name, size)
        elif e in FRAME:
            r = insp_frame(path, name, size)
        elif e in TABLE or e == '':
            r = insp_text(path, name, size)
        else:
            return None
    except MemoryError:
        r = {'kind': e, 'verdict': 'error', 'why': 'MemoryError'}
    except Exception as ex:  # noqa: BLE001
        r = {'kind': e, 'verdict': 'error', 'why': repr(ex)[:200]}
    r['file'] = name
    r['size'] = size
    if r.get('fs') and r.get('n_samples'):
        r['duration_s'] = round(r['n_samples'] / r['fs'], 1)
    elif r.get('fs') and r.get('n_rows_est'):
        r['duration_s'] = round(r['n_rows_est'] / r['fs'], 1)
    return r


def crc_file(path, limit=4_000_000_000):
    c = 0
    with open(path, 'rb') as f:
        n = 0
        while True:
            b = f.read(8 << 20)
            if not b:
                break
            c = zlib.crc32(b, c)
            n += len(b)
            if n > limit:
                return None
    return '%08x' % (c & 0xffffffff)


# ------------------------------------------------------------------ archives
def list_archive(path, name):
    """[(member_name, size, crc or None)] or raises."""
    e = ext_of(name)
    if e == 'zip' or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            return [(i.filename, i.file_size, '%08x' % i.CRC) for i in z.infolist() if not i.is_dir()]
    if e in ('tar', 'tgz', 'tar.gz', 'tar.bz2', 'tbz2', 'tar.xz', 'txz') or tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            return [(m.name, m.size, None) for m in t.getmembers() if m.isfile()]
    if e == '7z':
        import py7zr
        with py7zr.SevenZipFile(path) as z:
            return [(i.filename, i.uncompressed, '%08x' % i.crc32 if i.crc32 else None) for i in z.list() if not i.is_directory]
    if e == 'rar':
        import libarchive          # libarchive.so is in the image; rarfile would need an unrar binary
        with libarchive.file_reader(path) as arc:
            return [(en.pathname, en.size, None) for en in arc if en.isfile]
    if e in ('gz', 'bz2', 'xz'):
        inner = name[: -len(e) - 1]
        return [(os.path.basename(inner), None, None)]
    raise ValueError('not an archive')


def extract_member(path, name, member, dest):
    e = ext_of(name)
    out = os.path.join(dest, re.sub(r'[^A-Za-z0-9._-]+', '_', member)[-150:])
    if e == 'zip' or zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z, z.open(member) as src, open(out, 'wb') as dst:
            shutil.copyfileobj(src, dst, 8 << 20)
    elif e in ('tar', 'tgz', 'tar.gz', 'tar.bz2', 'tbz2', 'tar.xz', 'txz') or tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            src = t.extractfile(member)
            with open(out, 'wb') as dst:
                shutil.copyfileobj(src, dst, 8 << 20)
    elif e == '7z':
        import py7zr
        with py7zr.SevenZipFile(path) as z:
            z.extract(path=dest, targets=[member])
        p = os.path.join(dest, member)
        if os.path.exists(p):
            os.replace(p, out)
    elif e == 'rar':
        import libarchive
        with libarchive.file_reader(path) as arc:
            for en in arc:
                if en.pathname == member:
                    with open(out, 'wb') as dst:
                        for blk in en.get_blocks():
                            dst.write(blk)
                    break
    elif e in ('gz', 'bz2', 'xz'):
        import bz2
        import lzma
        op = {'gz': gzip.open, 'bz2': bz2.open, 'xz': lzma.open}[e]
        with op(path, 'rb') as src, open(out, 'wb') as dst:
            shutil.copyfileobj(src, dst, 8 << 20)
    return out


def is_archive(name):
    e = ext_of(name)
    return e in ARCH


def priority(name):
    n = name.lower()
    s = 0
    if re.search(r'nirs|hb|oxy|raw|signal|sub-|subj|participant|\bs\d+|p\d+|session|run', n):
        s -= 2
    if DERIV_TOK.search(os.path.basename(n)):
        s += 2
    if re.search(r'(?i)__macosx|/\._|^\._|toolbox|homer|code/|scripts?/', n):
        s += 5
    return s


def choose(items):
    """Pick up to MAX_PER_GROUP items per extension group: by priority, then spread over sizes."""
    groups = collections.defaultdict(list)
    for it in items:
        groups[ext_of(it[0])].append(it)
    picked = []
    for e, its in groups.items():
        if e in SKIP or e.startswith('nii'):
            continue
        its.sort(key=lambda x: (priority(x[0]), x[1] or 0))
        good = [x for x in its if priority(x[0]) < 5] or its
        sel = good[:2]
        rest = sorted(good[2:], key=lambda x: -(x[1] or 0))
        sel += rest[:1]                                          # largest
        mid = rest[1:]
        if mid:
            step = max(1, len(mid) // max(1, MAX_PER_GROUP - 3))
            sel += mid[::step][:MAX_PER_GROUP - 3]
        picked += sel[:MAX_PER_GROUP]
    return picked


def open_record(row, tmp_root=TMP):
    """Open every file of one downloaded record. Returns the record result dict."""
    d = row['target_dir']
    res = {'cid': row['cid'], 'target_dir': d, 'files': [], 'members': {}, 'items': [], 'errors': []}
    rec = os.path.join(d, 'receipt.json')
    if os.path.exists(rec):
        try:
            r = json.load(open(rec))
            res['download'] = {'ok': r.get('ok'), 'bytes': r.get('bytes'), 'n_files': r.get('n_files'),
                               'failed': [(x.get('name'), x.get('status')) for x in r.get('failed') or []][:20]}
        except Exception:  # noqa: BLE001
            pass
    res['done'] = os.path.exists(os.path.join(d, 'DONE'))
    if not os.path.isdir(d):
        res['state'] = 'not_downloaded'
        return res
    files = []
    for root, dirs, fns in os.walk(d):
        for fn in fns:
            if fn in ('receipt.json', 'DONE') or fn.endswith(('.part', '.verified')) or '.bad-' in fn or '.oversize-' in fn:
                continue
            p = os.path.join(root, fn)
            files.append((os.path.relpath(p, d), os.path.getsize(p), p))
    res['files'] = [(n, s) for n, s, _ in files][:2000]
    res['n_files'] = len(files)
    work = tempfile.mkdtemp(prefix='oc_', dir=tmp_root)
    try:
        _open_level([(n, s, p, None) for n, s, p in files], res, work, 0)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    res['state'] = 'opened'
    return res


def _open_level(entries, res, work, depth):
    """entries: (name, size, local_path or None, (archive_path, archive_name, member) or None)."""
    arch = [e for e in entries if is_archive(e[0])]
    plain = [e for e in entries if not is_archive(e[0])]
    for name, size, path, src in arch:
        if depth >= MAX_DEPTH:
            continue
        if path is None:
            if size and size > MAX_MEMBER_READ:
                res['errors'].append(f'nested archive too big {name} {size}')
                continue
            try:
                path = extract_member(src[0], src[1], src[2], work)
            except Exception as ex:  # noqa: BLE001
                res['errors'].append(f'extract {name}: {ex!r}'[:200])
                continue
        try:
            mem = list_archive(path, name)
        except Exception as ex:  # noqa: BLE001
            res['errors'].append(f'list {name}: {ex!r}'[:200])
            res['items'].append({'file': name, 'kind': ext_of(name), 'verdict': 'error', 'why': f'archive not readable: {ex!r}'[:160]})
            continue
        res['members'][name] = [(m, s, c) for m, s, c in mem[:3000]]
        res.setdefault('n_members', {})[name] = len(mem)
        sub = [(f'{name}!{m}', s, None, (path, name, m)) for m, s, c in mem
               if not re.search(r'(^|/)(__MACOSX/|\._)', m)]
        _open_level(sub, res, work, depth + 1)
    picked = choose([(n, s, p, src) for n, s, p, src in plain])
    for name, size, path, src in picked:
        tmp = None
        if path is None:
            if size and size > MAX_MEMBER_READ:
                res['items'].append({'file': name, 'kind': ext_of(name), 'size': size, 'verdict': 'skipped_big',
                                     'why': f'member {size} bytes not extracted'})
                continue
            try:
                path = tmp = extract_member(src[0], src[1], src[2], work)
                size = os.path.getsize(path)
            except Exception as ex:  # noqa: BLE001
                res['items'].append({'file': name, 'kind': ext_of(name), 'verdict': 'error', 'why': f'extract: {ex!r}'[:160]})
                continue
        r = inspect_file(path, name.split('!')[-1], size)
        if r is not None:
            r['file'] = name
            if r.get('verdict') in ('ts', 'ts_unloaded'):
                try:
                    r['crc'] = crc_file(path)
                except Exception:  # noqa: BLE001
                    pass
            res['items'].append(r)
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


# ------------------------------------------------------------------ decisions
SUPP_NAME = re.compile(r'(?i)((^|[/!_ ])(table[_ ]?s?\d|data[_ ]sheet[_ ]?\d|moesm|supplement|appendix|'
                       r's\d+[_ ]?(?:table|dataset|data|file)|results?|summary|statistic)|_sm\d|pone\.\d+\.s\d+|'
                       r'(^|[/!])s\d{1,2}[ _])')
OXIMETRY = re.compile(r'(?i)(rso2|sto2|\btsi\b|scto2|crso2|oximetr|\bbaby\s?\d|\bpatient\s?\d|\binfant\s?\d)')
HZ_TXT = re.compile(r'(?i)(?:sampl\w*|recorded|acquired|frequency|rate)[^.]{0,60}?(\d{1,3}(?:\.\d+)?)\s?hz|(\d{1,3}(?:\.\d+)?)\s?hz[^.]{0,40}?sampl')
OTHER_MOD = re.compile(r'(?i)\b(eeg|electroencephalogra|meg|ecg|emg|eye[- ]?track|pupil|fmri|mri|accelerometer|imu)\b')
DOT_TD = re.compile(r'(?i)diffuse optical tomography|\bdot\b|time[- ]domain|td[- ]nirs|frequency[- ]domain|\bdcs\b|diffuse correlation|hd-dot')


def signal_type(i):
    """Best-effort physical quantity of an opened signal item (units are rarely stored outside SNIRF)."""
    k, toks = i.get('kind'), ' '.join(str(t) for t in (i.get('tokens') or []) + [i.get('path') or '', i.get('file') or ''])
    if k == 'snirf':
        ty = i.get('dataType') or []
        return 'raw CW intensity (SNIRF dataType 1)' if ty == [1] else f'processed (SNIRF dataType {ty})'
    if k in ('nirs',) or 'homer d/t/SD' in toks:
        return 'raw intensity (Homer .nirs d)'
    if k in ('wl1', 'wl2', 'oxy3', 'oxy4', 'oxy5', 'nirx', 'lufr', 'omm'):
        return f'raw intensity ({k})'
    if re.search(r'(?i)red|infrared|intensity|wl1|wl2|7\d\d|8\d\d|raw', toks) and not re.search(r'(?i)hb|oxy', toks):
        return 'raw intensity / light levels'
    if re.search(r'(?i)\bod\b|optical density', toks):
        return 'optical density'
    if re.search(r'(?i)hb|oxy|deoxy|hemoglobin', toks):
        return 'HbO/HbR(/HbT) concentration changes (unit as exported)'
    return 'unlabelled channels'


def record_fs_from_text(text):
    for m in HZ_TXT.finditer(text or ''):
        v = _num(m.group(1) or m.group(2))
        if v and 0.5 <= v <= 1000:
            return v
    return None


def decide_record(res, text='', title=''):
    """One decision per opened record. Returns dict(decision, evidence, n_ts_items, fs, ...)."""
    items = res.get('items') or []
    if res.get('state') == 'open_failed':
        return {'decision': 'UNREADABLE', 'evidence': '; '.join(res.get('errors') or [])[:300], 'n_ts_items': 0}
    if res.get('state') == 'not_downloaded' or (not res.get('files') and not items):
        fail = (res.get('download') or {}).get('failed') or []
        return {'decision': 'UNREADABLE', 'evidence': 'nothing downloaded' + (f': {fail[:3]}' if fail else ''), 'n_ts_items': 0}
    fnirs_record = bool(re.search(r'(?i)fnirs|nirs|near[- ]infrared|optical topography|hemodynamic|haemodynamic|oxygenat|'
                                  r'hyperscanning|hbo|deoxy', f'{title} {text}'))
    multimodal = bool(OTHER_MOD.search(f'{title} {text}'))
    txt_fs = record_fs_from_text(text)
    dot = bool(DOT_TD.search(f'{title} {text}'))
    ts = [i for i in items if i.get('verdict') in ('ts', 'ts_unloaded')]
    good, amb, oxi = [], [], []
    deriv = [i for i in items if i.get('verdict') == 'deriv']
    for i in ts:
        toks = i.get('tokens') or []
        strong = (i.get('kind') in STRONG or 'snirf' in toks or 'homer d/t/SD' in toks or 'xdf nirs stream' in toks
                  or i.get('kind') == 'edf' and bool(toks))
        own = os.path.basename((i.get('file') or '').split('!')[-1]) + ' ' + (i.get('path') or '')
        ident = strong or any(FNIRS_ID.search(t) for t in toks) or bool(FNIRS_ID.search(own)) \
            or (bool(FNIRS_ID.search(i.get('file') or '')) and not re.search(r'(?i)eeg', own))
        if re.search(r'(?i)(^|[^a-z])eeg', own) and not FNIRS_ID.search(own) and not strong:
            ident = False                     # an EEG file inside an EEG+fNIRS release
        eeg_like = bool(i.get('eeg_tokens'))
        fs = i.get('fs')
        fs_src = i.get('fs_src') or ''
        tabular = i.get('kind') in ('table', 'sheet', 'frame', 'parquet', 'feather', 'rdata', 'rda', 'rds') and not i.get('list_columns')
        if tabular and not strong and not ident:
            ident = any(HB_TOK.search(t) for t in toks)     # tables need fNIRS/channel column names
        if not ident and fnirs_record and not multimodal and not eeg_like and not tabular:
            ident = True                     # fNIRS-only record, array structure (mat/h5)
        hdr = ' '.join(str(x) for x in (i.get('header') or []))
        if tabular and OXIMETRY.search(hdr) and not any(FNIRS_ID.search(t) for t in toks):
            oxi.append(i)                    # regional oximetry / one column per subject: not an fNIRS recording
            continue
        if not fs and txt_fs and (not multimodal or ident):
            fs, fs_src = txt_fs, 'record text'
        n = i.get('n_samples') or i.get('n_rows_est') or 0
        trials = i.get('n_trials') or 1
        long_enough = (fs and n / fs >= 55) or (trials >= 10 and n >= 50) or (not fs and n >= 3000) or strong
        reasons = []
        if not ident:
            reasons.append('no fNIRS identity in file (record mentions other modalities)' if multimodal else 'no fNIRS identity')
        if not fs and not strong:
            reasons.append('sampling rate not stated/inferable')
        if fs and fs > 100.5 and not strong and not dot:
            reasons.append(f'fs {fs} Hz suspicious for CW-fNIRS')
        if fs and fs < 0.2:
            reasons.append(f'fs {fs} Hz too low (per-block values?)')
        if not long_enough:
            reasons.append(f'short ({n} samples)')
        if tabular and SUPP_NAME.search(i.get('file') or '') and n < 5000 and not strong:
            reasons.append('supplementary/results table (may be averaged)')
        if tabular and not ident and not i.get('fs'):
            deriv.append(i)                  # no clock and no fNIRS columns: a data table, not a recording
            continue
        if i.get('verdict') == 'ts_unloaded' and not strong:
            reasons.append('array not loaded (file too big); shape only')
        ev = f"{i.get('file')}: {i.get('why')}" + (f' [fs from {fs_src}]' if fs_src == 'record text' else '')
        own_id = bool(FNIRS_ID.search(own)) or any(FNIRS_ID.search(t) for t in toks) or \
            (bool(FNIRS_ID.search(i.get('file') or '')) and not re.search(r'(?i)eeg', own)) or (tabular and any(HB_TOK.search(t) for t in toks))
        if reasons == ['sampling rate not stated/inferable'] and own_id and n >= 3000 and i.get('varies', True) is not False \
                and (i.get('n_ch') or i.get('n_cols') or 0) >= 2:
            reasons = []                     # long continuous fNIRS export whose rate is only in the paper/device
            ev += ' [fs not stated in the files: continuous export >= 3000 samples]'
            i['fs_unstated'] = True
        (amb if reasons else good).append((ev, reasons, fs, i))
    errors = [i for i in items if i.get('verdict') in ('error', 'skipped_big')]
    base = {'n_items': len(items), 'n_ts_items': len(good), 'n_amb_items': len(amb), 'n_deriv_items': len(deriv),
            'n_error_items': len(errors), 'fnirs_record': fnirs_record, 'multimodal_text': multimodal}
    if good and not all(TOOL_PATH.search(x[3].get('file') or '') for x in good):
        good = [x for x in good if not TOOL_PATH.search(x[3].get('file') or '')]
    if good and all(TOOL_PATH.search(x[3].get('file') or '') for x in good):
        return {**base, 'decision': 'TOOL_SAMPLE', 'evidence': 'signal files only inside toolbox/example/installer paths: '
                + '; '.join(x[0] for x in good[:2])[:500]}
    if good:
        g = good[0]
        kinds = collections.Counter(x[3].get('kind') for x in good)
        return {**base, 'decision': 'VERIFIED_TS', 'fs': g[2], 'evidence': '; '.join(x[0] for x in good[:3])[:600],
                'kinds': dict(kinds), 'fs_unstated': all(x[3].get('fs_unstated') for x in good), 'shape': g[3].get('shape') or [g[3].get('n_rows_est'), g[3].get('n_cols')],
                'duration_s': g[3].get('duration_s') or (round((g[3].get('n_samples') or g[3].get('n_rows_est') or 0) / g[2], 1) if g[2] else None),
                'n_ch': g[3].get('n_ch') or g[3].get('n_cols'), 'wavelengths': g[3].get('wavelengths'),
                'signal_type': '; '.join(sorted({signal_type(x[3]) for x in good}))[:160],
                'variable': g[3].get('path') or (g[3].get('header') or [''])[:6] and ','.join(str(h) for h in (g[3].get('header') or [])[:6]),
                'crcs': sorted({f"{os.path.basename(x[3]['file'].split('!')[-1])}:{x[3].get('size')}:{x[3].get('crc')}" for x in good})}
    if amb:
        return {**base, 'decision': 'AMBIGUOUS', 'evidence': '; '.join(f'{x[0]} -> {", ".join(x[1])}' for x in amb[:3])[:600],
                'fs': amb[0][2]}
    if oxi and not deriv:
        return {**base, 'decision': 'NO_TS', 'evidence': 'tissue/regional oximetry or one column per subject, not fNIRS HbO/HbR/OD: '
                + '; '.join(f"{i.get('file')}: {(i.get('header') or [])[:6]}" for i in oxi[:2])}
    if deriv:
        return {**base, 'decision': 'DERIVED_ONLY', 'evidence': '; '.join(f"{i.get('file')}: {i.get('why')}" for i in deriv[:3])[:600]}
    if errors and not [i for i in items if i.get('verdict') == 'none']:
        return {**base, 'decision': 'UNREADABLE', 'evidence': '; '.join(f"{i.get('file')}: {i.get('why')}" for i in errors[:3])[:600]}
    exts = collections.Counter(ext_of(n) for n, s in res.get('files') or [])
    mem = collections.Counter(ext_of(m[0]) for v in (res.get('members') or {}).values() for m in v)
    return {**base, 'decision': 'NO_TS', 'evidence': f'opened {len(items)} data files, no signal arrays; files {dict(exts.most_common(6))}'
            + (f'; members {dict(mem.most_common(6))}' if mem else '')
            + ('; ' + '; '.join(f"{i.get('file')}: {i.get('why')}" for i in items[:2]) if items else '')}


# ------------------------------------------------------------------ CLI
def _open_child(row, dst, mem_limit):
    import resource
    if mem_limit:
        resource.setrlimit(resource.RLIMIT_AS, (mem_limit, mem_limit))
    res = open_record(row)
    res['manifest'] = {'total_bytes': row.get('total_bytes'), 'n_files': row.get('n_files'), 'n_missing_url': row.get('n_missing_url')}
    res['code'] = CODE_TAG
    tmp = dst + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(res, f, default=str)
    os.replace(tmp, dst)


def open_isolated(row, dst, mem_limit=None, timeout=5400):
    """Open one record in a child process (address-space limit + timeout); a crash/OOM/timeout is recorded, not fatal."""
    import multiprocessing as mp
    p = mp.get_context('fork').Process(target=_open_child, args=(row, dst, mem_limit))
    p.start()
    p.join(timeout)
    if p.is_alive():
        p.kill()
        p.join()
        why = f'opener timeout after {timeout} s'
    elif p.exitcode != 0:
        why = f'opener child exit {p.exitcode} (memory limit or crash)'
    else:
        return True
    tdir = row.get('target_dir') or ''
    res = {'cid': row['cid'], 'target_dir': tdir, 'state': 'open_failed', 'errors': [why], 'files': [],
           'items': [{'file': '*', 'kind': 'record', 'verdict': 'error', 'why': why}],
           'done': bool(tdir) and os.path.exists(os.path.join(tdir, 'DONE')),
           'manifest': {'total_bytes': row.get('total_bytes'), 'n_files': row.get('n_files')}}
    with open(dst + '.tmp', 'w') as f:
        json.dump(res, f)
    os.replace(dst + '.tmp', dst)
    return False


def cmd_open(argv):
    man, out = argv[0], argv[1]
    shard = argv[argv.index('--shard') + 1] if '--shard' in argv else '0/1'
    si, sn = (int(x) for x in shard.split('/'))
    only = set(argv[argv.index('--cid') + 1:]) if '--cid' in argv else None
    redo = '--redo' in argv
    redo_kinds = set(argv[argv.index('--redo-kinds') + 1].split(',')) if '--redo-kinds' in argv else set()
    os.makedirs(os.path.join(out, 'rec'), exist_ok=True)
    rows = [json.loads(x) for x in open(man) if x.strip()]
    rows.sort(key=lambda r: r.get('total_bytes') or 0)
    n = 0
    for k, row in enumerate(rows):
        if only is not None and row['cid'] not in only:
            continue
        if only is None and k % sn != si:
            continue
        dst = os.path.join(out, 'rec', safe_cid(row['cid']) + '.json')
        if os.path.exists(dst) and not redo:
            old = json.load(open(dst))
            again = redo_kinds and (old.get('code') != CODE_TAG) and any(
                it.get('kind') in redo_kinds or it.get('verdict') in ('ts', 'ts_unloaded') for it in old.get('items') or [])
            if not again and (old.get('done') or not os.path.exists(os.path.join(row['target_dir'], 'DONE'))):
                continue
        d = row['target_dir']
        if not (os.path.exists(os.path.join(d, 'DONE')) or os.path.exists(os.path.join(d, 'receipt.json'))):
            continue                                    # still downloading / not started
        ok = open_isolated(row, dst, mem_limit=int(float(os.environ.get('OPEN_MEM_GB', '18')) * 2 ** 30))
        n += 1
        print('opened' if ok else 'FAILED', row['cid'], flush=True)
    print('OPEN_DONE', n, flush=True)


def cmd_index(argv):
    """(basename, size) of every file + zip member under DATA_DIR/<src>/<id>/ (signal-like extensions only)."""
    data, out = argv[0], argv[1]
    excl = set()
    if '--exclude-manifest' in argv:
        excl = {json.loads(x)['target_dir'] for x in open(argv[argv.index('--exclude-manifest') + 1]) if x.strip()}
    sig = STRONG | MATX | HDF | TABLE | SHEET | HEADERS | FRAME | NPY
    with open(out + '.tmp', 'w') as fo:
        for src in sorted(os.listdir(data)):
            for rid in sorted(os.listdir(os.path.join(data, src))):
                d = os.path.join(data, src, rid)
                if d in excl or not os.path.isdir(d):
                    continue
                ent = []
                for root, _, fns in os.walk(d):
                    for fn in fns:
                        p = os.path.join(root, fn)
                        if fn.endswith(('.part', '.verified')):
                            continue
                        e = ext_of(fn)
                        if e in sig:
                            ent.append((fn, os.path.getsize(p)))
                        elif e == 'zip':
                            try:
                                with zipfile.ZipFile(p) as z:
                                    ent += [(os.path.basename(i.filename), i.file_size) for i in z.infolist()
                                            if not i.is_dir() and ext_of(i.filename) in sig]
                            except Exception:  # noqa: BLE001
                                pass
                fo.write(json.dumps({'dir': d, 'cid_dir': f'{src}/{rid}', 'files': ent[:20000]}) + '\n')
    os.replace(out + '.tmp', out)
    print('INDEX_DONE', out)


def cmd_decide(argv):
    out, vdir, dec_tsv, opened = argv[0], argv[1], argv[2], argv[3]
    index = argv[argv.index('--index') + 1] if '--index' in argv else None
    pre = argv[argv.index('--precheck') + 1] if '--precheck' in argv else None
    trev, manual = {}, {}
    if '--manual' in argv and os.path.exists(argv[argv.index('--manual') + 1]):
        manual = {r['cid']: r for r in csv.DictReader((ln for ln in open(argv[argv.index('--manual') + 1]) if not ln.startswith('#')),
                                                       delimiter='\t')}
    if '--tool-review' in argv and os.path.exists(argv[argv.index('--tool-review') + 1]):
        trev = {r['cid']: r for r in csv.DictReader(open(argv[argv.index('--tool-review') + 1]), delimiter='\t')}
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    vt = {r['cid']: r for r in csv.DictReader(open(os.path.join(vdir, 'verified.tsv')), delimiter='\t')}
    cand = {}
    for ln in open(os.path.join(vdir, 'candidates.jsonl')):
        c = json.loads(ln)
        cand[c['cid']] = c
    recs = []
    for fn in sorted(os.listdir(os.path.join(out, 'rec'))):
        if fn.endswith('.json'):
            recs.append(json.load(open(os.path.join(out, 'rec', fn))))
    # (basename, size) -> dataset dir, for VERIFIED_TS data already downloaded (not containers)
    idx = collections.defaultdict(set)
    if index and os.path.exists(index):
        for ln in open(index):
            r = json.loads(ln)
            for n, s in r['files']:
                if s and s > 20000:
                    idx[(n, s)].add(r['cid_dir'])
    dir2cid = {}
    for cid, r in vt.items():
        src, rid = cid.split(':', 1)
        dir2cid[f"{src}/{re.sub(r'[^A-Za-z0-9._-]+', '_', rid)}"] = cid
    rows, seen_sig = [], {}
    recs.sort(key=lambda r: (0 if vt.get(r['cid'], {}).get('gold') else 1, r['cid']))
    for res in recs:
        cid = res['cid']
        v = vt.get(cid, {})
        c = cand.get(cid, {})
        text = re.sub(r'<[^>]+>', ' ', c.get('description') or '')
        d = decide_record(res, text, v.get('title') or c.get('title') or '')
        d['cid'] = cid
        mr = manual.get(cid)
        if mr and mr.get('decision'):
            d['auto_decision'] = d['decision']
            d['decision'] = mr['decision']
            if mr.get('fs'):
                d['fs'] = mr['fs']
            if mr.get('dup_of'):
                d['dup_of'] = mr['dup_of']
            d['evidence'] = f"manual review: {mr.get('reason', '')[:200]} | auto {d['auto_decision']}: " + d['evidence']
            d['stage'] = 'manual'
        if d['decision'] == 'VERIFIED_TS':
            sigs = [s.rsplit(':', 1)[0] for s in d.get('crcs') or []]
            hits = collections.Counter()
            for s in sigs:
                n, sz = s.rsplit(':', 1)
                for dd in idx.get((n, int(sz) if sz.isdigit() else -1), ()):
                    if dd != os.path.relpath(res['target_dir'], os.path.dirname(os.path.dirname(res['target_dir']))):
                        hits[dd] += 1
            if hits and sigs:
                dd, k = hits.most_common(1)[0]
                if k >= max(1, len(sigs) // 2) and dir2cid.get(dd) and vt[dir2cid[dd]]['class'] == 'VERIFIED_TS':
                    d['decision'], d['dup_of'] = 'DUPLICATE', dir2cid[dd]
                    d['evidence'] = f'{k}/{len(sigs)} opened signal files identical (name+size) to {dir2cid[dd]}; ' + d['evidence']
            key = tuple(sorted(d.get('crcs') or []))
            if d['decision'] == 'VERIFIED_TS' and key:
                if key in seen_sig:
                    d['decision'], d['dup_of'] = 'DUPLICATE', seen_sig[key]
                    d['evidence'] = f'same opened signal files (name+size+CRC) as {seen_sig[key]}; ' + d['evidence']
                else:
                    seen_sig[key] = cid
        tr = trev.get(cid)
        if tr and d['decision'] == 'VERIFIED_TS' and (tr['action'] == 'promote' or
                                                       (tr['action'] == 'promote_if_opened' and len(d.get('crcs') or []) >= 3)):
            d['not_tool'] = True
            d['evidence'] = 'study dataset, not a toolbox sample (' + tr['reason'][:120] + '); ' + d['evidence']
        d.update({'title': (v.get('title') or c.get('title') or '')[:160], 'group': v.get('group') or cid.split(':')[0],
                  'class_before': v.get('class', ''), 'license': v.get('license', ''), 'participants': v.get('participants', ''),
                  'size_bytes': (res.get('manifest') or {}).get('total_bytes'), 'n_files': res.get('n_files'),
                  'download_ok': (res.get('download') or {}).get('ok'), 'n_missing_url': (res.get('manifest') or {}).get('n_missing_url')})
        rows.append(d)
    done = {d['cid'] for d in rows}
    for cid, mr in manual.items():       # reviewed records that were never downloaded/opened (mirrors, tools, off-topic)
        if cid in done or not mr.get('decision'):
            continue
        v = vt.get(cid, {})
        rows.append({'cid': cid, 'decision': mr['decision'], 'dup_of': mr.get('dup_of', ''), 'fs': mr.get('fs', ''),
                     'evidence': 'manual review (no download): ' + mr.get('reason', '')[:300], 'stage': 'manual (no download)',
                     'title': (v.get('title') or '')[:160], 'group': v.get('group') or cid.split(':')[0],
                     'class_before': v.get('class', ''), 'license': v.get('license', ''), 'participants': v.get('participants', ''),
                     'size_bytes': v.get('size_bytes'), 'n_files': v.get('n_files')})
        done.add(cid)
    if pre and os.path.exists(pre):
        for ln in open(pre):
            p = json.loads(ln)
            if p['cid'] in done:
                continue
            v = vt.get(p['cid'], {})
            rows.append({**p, 'title': (v.get('title') or '')[:160], 'group': v.get('group') or p['cid'].split(':')[0],
                         'class_before': v.get('class', ''), 'license': v.get('license', ''), 'participants': v.get('participants', ''),
                         'size_bytes': v.get('size_bytes'), 'n_files': v.get('n_files'), 'stage': 'precheck (no download)'})
            done.add(p['cid'])
    cols = ['cid', 'decision', 'class_before', 'evidence', 'fs', 'fs_unstated', 'signal_type', 'variable', 'shape', 'n_ch',
            'duration_s', 'wavelengths', 'kinds', 'n_items',
            'n_ts_items', 'n_amb_items', 'n_deriv_items', 'n_error_items', 'dup_of', 'download_ok', 'n_files', 'n_missing_url',
            'size_bytes', 'license', 'participants', 'group', 'stage', 'not_tool', 'title']
    tmp = dec_tsv + '.tmp'
    with open(tmp, 'w', newline='') as f:
        w = csv.DictWriter(f, cols, delimiter='\t', extrasaction='ignore', lineterminator='\n')
        w.writeheader()
        order = {'VERIFIED_TS': 0, 'AMBIGUOUS': 1, 'DUPLICATE': 2, 'DERIVED_ONLY': 3, 'NO_TS': 4, 'NO_DATA_FILES': 5, 'UNREADABLE': 6,
                 'TOOL_SAMPLE': 7, 'NOT_FNIRS': 8}
        for d in sorted(rows, key=lambda x: (order.get(x['decision'], 9), x['cid'])):
            w.writerow({k: (json.dumps(d[k]) if isinstance(d.get(k), (list, dict)) else d.get(k, '')) for k in cols})
    os.replace(tmp, dec_tsv)
    with open(opened + '.tmp', 'w') as f:
        for d in rows:
            f.write(json.dumps({'cid': d['cid'], 'decision': d['decision'], 'evidence': d['evidence'][:400],
                                'dup_of': d.get('dup_of', ''), 'not_tool': bool(d.get('not_tool'))}) + '\n')
    os.replace(opened + '.tmp', opened)
    cnt = collections.Counter(d['decision'] for d in rows)
    print(json.dumps({'records': len(rows), 'decisions': dict(cnt)}, indent=1))


if __name__ == '__main__':
    cmd = sys.argv[1]
    {'open': cmd_open, 'index': cmd_index, 'decide': cmd_decide}[cmd](sys.argv[2:])
