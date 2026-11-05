"""fNIRS census: one row per VERIFIED_TS dataset with measured hours / subjects / channels / tasks and their provenance.

    python3 census.py targets  VERIFIED.tsv LEDGER_DIR DATA_DIR OUT.jsonl
    python3 census.py measure  TARGETS.jsonl OUT_DIR [--shard I/N] [--redo] [--cid CID ...] [--max-files N]
    python3 census.py meta     TARGETS.jsonl CACHE.jsonl [--sleep S]          (network: DataCite + OpenAlex, cached)
    python3 census.py build    TARGETS.jsonl MEASURE_DIR OUT_DIR [--gold GOLD.csv --gold-map GOLD.tsv]
                               [--decisions DECISIONS.tsv] [--candidates CANDIDATES.jsonl] [--meta CACHE.jsonl]

`targets` resolves each VERIFIED_TS row of the canonical verified.tsv to the directory download.py wrote (ledger
result.json, then data/<group>/<id> guesses). `measure` walks that directory (read-only), expands archives (zip, tar,
7z, rar, gz; nested to depth 3) and measures every recording file:

  SNIRF          h5py: /nirs*/data*/dataTimeSeries shape, time (fs, duration), measurementList(s) source-detector
                 pairs, probe sourcePos*/detectorPos* (or labels), wavelengths, stim names, metaDataTags
  Homer .nirs    MATLAB v5 (scipy whosmat + t/SD/s/CondNames) or v7.3 (h5py): d shape, fs from t, SD.MeasList pairs,
                 SD.nSrcs/nDets, condition count / names
  NIRx           .hdr (SamplingRate, Sources, Detectors, S-D-Mask, Markers, Device) + .wl1 line count = samples
  BIDS           participants.tsv, *_nirs.json (SamplingFrequency, RecordingDuration, NIRSChannelCount, optode counts,
                 Manufacturer), *_channels.tsv, task entity, *_events.tsv trial_type
  Artinis .oxy*  size only (vendor binary) -> counted as recording without duration
  other          .mat / .csv / .txt / .tsv / .xlsx / .edf / .xdf through open_containers.inspect_file (only when the
                 record has no SNIRF / .nirs / NIRx recording), DERIV_TOK names skipped

Hours = sum of recording durations of the format family with the largest total (SNIRF and .nirs copies of the same
sessions are therefore not added), identical files (basename + size) counted once. Every value carries a provenance:
measured / BIDS-sidecar / container-sample (decisions.tsv shape x file count) / paper (gold) / metadata (repository
text) / unknown. `build` writes fnirs_datasets.csv/.tsv, SUMMARY.md and QC.md. Pure functions are unit-tested offline
(tests/systematic_review/test_fnirs_census.py).
"""
import collections
import csv
import hashlib
import json
import math
import os
import re
import shutil
import signal
import statistics
import sys
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import open_containers as oc  # noqa: E402

np = oc.np
CODE_TAG = 'census-2026-11-04c'      # b: content fingerprints (fp) for SNIRF/.nirs/NIRx; derivative generic paths skipped
TMP = os.environ.get('OPEN_TMP') or tempfile.gettempdir()
FILE_TIMEOUT = int(os.environ.get('CENSUS_FILE_TIMEOUT', '300'))
MAX_FILES = int(os.environ.get('CENSUS_MAX_FILES', '20000'))      # measured recordings per record
MAX_GENERIC = int(os.environ.get('CENSUS_MAX_GENERIC', '3000'))   # generic tables/mat per record
MAX_MEMBER = 3_000_000_000

DERIV_PATH = re.compile(r'(?i)(^|[/!_ \-])(derivatives?|preprocessed|processed|proccessed|filtered|epochs?|epoched|averaged?|results?|figures?|stats?)([/!_ .\-]|$)')
CHROMO_TOK = re.compile(r'(?i)[_\-. ]?(oxy|deoxy|hbo2?|hhb|hbr|hbt|total|o2hb|hb|probe ?\d*|wl ?\d|\d{3} ?nm|raw|od|conc|ch(?:annel)? ?\d+)(?=[_\-. ]|$)')
SKIP_NAMES = re.compile(r'(?i)(^|/)(__macosx/|\._|\.git/|\.datalad/)')
BIDS_ENT = re.compile(r'(?:^|[/_!])(sub|ses|task|run|acq)-([A-Za-z0-9]+)')
SUBJ_RX = [
    re.compile(r'(?i)(?:^|[/_!\-. ])sub-([A-Za-z0-9]+)'),
    re.compile(r'(?i)(?:^|[/_!\-. ])(?:subject|subj|participant|proband|volunteer|patient|pat)[ _\-.]?0*(\d{1,4})(?![0-9])'),
    re.compile(r'(?i)(?:^|[/_!\-. ])(?:sub|sbj|part|pp|vp|ppt|id)[ _\-.]?0*(\d{1,4})(?![0-9])'),
    re.compile(r'(?i)(?:^|[/_!\-. ])(?:s|p)[ _\-]?0*(\d{1,3})(?![0-9])(?=[/_\-. ]|$)'),
]
TASK_FILE_RX = re.compile(r'(?i)(?:^|[/_!\-. ])task[-_ ]?([A-Za-z][A-Za-z0-9]*)')
PARADIGM_WORDS = [
    ('rest', r'rest(ing)?(?:[-_ ]?state)?|\brs\b|baseline'), ('finger tapping', r'finger[-_ ]?tap|tapping|\bft\b'),
    ('motor imagery', r'motor[-_ ]?imagery|\bmi\b|imagin'), ('mental arithmetic', r'mental[-_ ]?arith|arithmetic|\bma\b|subtraction'),
    ('n-back', r'n[-_ ]?back|\d[-_]?back'), ('stroop', r'stroop'), ('verbal fluency', r'verbal[-_ ]?fluency|\bvft\b'),
    ('walking/gait', r'walk|gait|treadmill'), ('speech/listening', r'speech|listen|auditory|audio|sound|music'),
    ('reading/language', r'read|language|word|sentence|semantic|lexical'), ('movie/naturalistic', r'movie|film|video|naturalistic'),
    ('visual checkerboard', r'checker|flicker|visual'), ('hyperscanning/interaction', r'hyperscan|dyad|cooperat|interaction|conversation'),
    ('emotion', r'emotion|affect|fear|reapprais'), ('pain', r'pain|nocicep|cold[-_ ]?press'), ('working memory', r'memory|\bwm\b'),
    ('decision making', r'decision|gambl|reward|iowa'), ('go/no-go', r'go[-_ ]?no[-_ ]?go|gng'), ('sleep/anesthesia', r'sleep|anesth|anaesth'),
    ('exercise', r'exercise|cycling|bicycle'), ('breath-hold/hypercapnia', r'breath|hypercap|valsalva'),
]
PARADIGM_RX = [(lab, re.compile(rx, re.I)) for lab, rx in PARADIGM_WORDS]
DEVICE_RX = [
    ('NIRx', r'nirx|nirscout|nirsport|nirstar|aurora'), ('Artinis', r'artinis|oxymon|octamon|portalite|brite\s?(?:23|24|mkii)?|oxysoft|\.oxy[345]'),
    ('Hitachi', r'hitachi|etg[- ]?\d{3,4}|wot[- ]?\d+'), ('Shimadzu', r'shimadzu|labnirs|foire[- ]?\d+|omm[- ]?\d+|lightnirs'),
    ('TechEn', r'techen|\bcw6\b|\bcw7\b'), ('ISS Imagent', r'imagent|\biss\b'), ('fNIR Devices', r'fnir\s?devices|fnir\s?(?:100|1100|2000)|biopac'),
    ('Kernel Flow', r'kernel\s?flow'), ('Gowerlabs LUMO', r'gowerlabs|\blumo\b'), ('OBELAB NIRSIT', r'nirsit|obelab'),
    ('Cortivision', r'cortivision|photon\s?cap'), ('Hamamatsu NIRO', r'hamamatsu|niro[- ]?\d+'), ('Spectratech OEG', r'spectratech|oeg[- ]?\d+'),
    ('Huichuang NirSmart', r'nirsmart|huichuang'), ('Mendelsohn/other', r'brainsight\s?nirs'), ('Medelopt/Somanetics', r'somanetics|invos'),
    ('Wearable/custom', r'custom[- ]built|in[- ]house\s+(?:fnirs|nirs)|wearable\s+fnirs'),
]
DEVICE_RXC = [(lab, re.compile(rx, re.I)) for lab, rx in DEVICE_RX]
MODALITY_RX = [('EEG', r'\beeg\b|electroencephalo'), ('fMRI', r'\bfmri\b|functional mri|\bbold\b'), ('MRI', r'\bmri\b|\bt1w\b|anat/'),
               ('ECG', r'\becg\b|\bekg\b|electrocardio|heart rate'), ('EMG', r'\bemg\b|electromyo'), ('eye-tracking', r'eye[- ]?track|gaze|pupil'),
               ('EDA', r'\beda\b|\bgsr\b|skin conductance|electrodermal'), ('motion/IMU', r'accelerom|\bimu\b|motion capture|kinematic'),
               ('respiration', r'respirat|breathing belt'), ('MEG', r'\bmeg\b'), ('TMS/tDCS', r'\btms\b|tdcs|transcranial')]
MODALITY_RXC = [(lab, re.compile(rx, re.I)) for lab, rx in MODALITY_RX]
EEG_EXT = {'set', 'fdt', 'vhdr', 'eeg', 'bdf', 'cnt', 'gdf', 'fif'}
MRI_EXT = {'nii', 'nii.gz', 'dcm', 'img'}
FAMILY = {'snirf': 'snirf', 'nirs': 'nirs', 'nirx': 'nirx', 'oxy': 'artinis', 'bids_sidecar': 'bids_sidecar'}
STRONG_FAMILIES = ('snirf', 'nirs', 'nirx', 'artinis')


# ------------------------------------------------------------------ small helpers
class _Timeout(Exception):
    pass


def _alarm(sig, frm):
    raise _Timeout()


def with_timeout(fn, *a, seconds=FILE_TIMEOUT):
    if seconds and hasattr(signal, 'SIGALRM'):
        old = signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(int(seconds))
        try:
            return fn(*a)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old)
    return fn(*a)


def norm_cid(c):
    return (c or '').lstrip(':').strip()


def median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _scalar(v):
    try:
        a = np.asarray(v).ravel()
        return a[0] if a.size else None
    except Exception:  # noqa: BLE001
        return None


def _str(v):
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    if np is not None and isinstance(v, np.ndarray):
        if v.dtype.kind in 'SO' and v.size:
            return _str(v.ravel()[0])
        if v.dtype.kind == 'U' and v.size:
            return str(v.ravel()[0])
    return str(v)


def bids_entities(path):
    """{'sub':..,'ses':..,'task':..,'run':..,'acq':..} from a (virtual) path; last occurrence wins for the file name."""
    out = {}
    for k, v in BIDS_ENT.findall(path):
        out[k] = v
    return out


def subject_from_path(path):
    """(subject id, rule) from a file path, BIDS first; None when the name carries no subject token."""
    p = path.replace('\\', '/')
    for i, rx in enumerate(SUBJ_RX):
        ms = list(rx.finditer(p))
        if ms:
            m = ms[-1] if i else ms[0]
            v = m.group(1)
            v = (v.lstrip('0') or '0') if v.isdigit() else v
            if i:
                # group prefix inside the same path segment: H_sub6 / L_sub9 -> 'h:6', 'l:9' (three groups of sub1..24)
                kw = m.start() + (1 if p[m.start()] in '/_!-. ' else 0)
                seg_start = max(p.rfind('/', 0, kw), p.rfind('!', 0, kw)) + 1
                pre = p[seg_start:kw].strip('_-. /!')
                if pre and re.fullmatch(r'[A-Za-z]{1,6}', pre):
                    v = pre.lower() + ':' + v
            return v, ('bids' if i == 0 else f'name{i}')
    return None, None


ROLE_RX = re.compile(r'(?i)^(child|children|kid|parent|mother|mom|father|dad|infant|baby|adult|caregiver|teacher|student|'
                     r'leader|follower|speaker|listener|sender|receiver|host|guest|partner[ _-]?[ab12]|p[12]|sub[12]|person[ _-]?[ab12]|'
                     r'subject[ _-]?[12ab]|participant[ _-]?[12ab])$')
NOT_ID_FOLDER = re.compile(r'(?i)^(block|run|session|ses|trial|task|cond|condition|part|phase|day|visit|wave|exp|experiment|v|version|round|level)[ _-]?\d+$')
FOLDER_ID_RX = re.compile(r'^[A-Za-z]{0,6}[_-]?0*(\d{1,4})[A-Za-z]?$')


def folder_ids(paths, min_files=3):
    """Subject ids from folders: the nearest ancestor named like an id (NSFD6, P01, 9, S12), combined with a role folder
    below it (child/parent, mother/father, ...) for hyperscanning layouts; None when < 60% of the files have one."""
    if len(paths) < min_files:
        return None
    ids, hit = set(), 0
    for p in paths:
        parts = [x for x in re.split(r'[/!]', p)[:-1] if x and x != '.']
        role = next((x.lower() for x in parts if ROLE_RX.match(x)), '')
        fid = next((x for x in reversed(parts) if FOLDER_ID_RX.match(x) and not NOT_ID_FOLDER.match(x) and not ROLE_RX.match(x)
                    and not re.match(r'^(19|20)\d\d$', x)), None)
        if fid is not None:
            hit += 1
            ids.add((fid.lower(), role))
    if hit < 0.6 * len(paths) or len(ids) < 2:
        return None
    return {f'{a}:{b}' if b else a for a, b in ids}


def prefix_ids(paths, min_files=3):
    """Subject ids from file stems sharing one letter prefix (BZZ003.nirs, BZZ009.nirs -> {'3', '9'}); None otherwise."""
    stems = [os.path.splitext(os.path.basename(p.split('!')[-1]))[0] for p in paths]
    if sum(bool(re.search(r'(19|20)\d\d[-_]?\d\d[-_]?\d\d', x)) for x in stems) > 0.5 * len(stems):
        return None                      # NIRS-2018-10-19_002: dates, not subjects
    hits = [re.match(r'^([A-Za-z]{1,6})[_-]?0*(\d{1,4})(?:[_-]|$)', s) for s in stems]
    good = [m for m in hits if m]
    if len(paths) < min_files or len(good) < 0.8 * len(paths):
        return None
    pref = collections.Counter(m.group(1).lower() for m in good).most_common(1)[0]
    if pref[1] < 0.8 * len(paths):
        return None
    return {m.group(2) for m in good if m.group(1).lower() == pref[0]}


def task_from_path(path):
    e = bids_entities(path)
    if e.get('task'):
        return e['task']
    m = TASK_FILE_RX.findall(os.path.basename(path))
    return m[-1] if m else None


def paradigm_labels(texts):
    s = ' '.join(t for t in texts if t)
    return [lab for lab, rx in PARADIGM_RXC_ORDER if rx.search(s)]


PARADIGM_RXC_ORDER = PARADIGM_RX


def detect_devices(texts):
    s = ' '.join(t for t in texts if t)
    return [lab for lab, rx in DEVICE_RXC if rx.search(s)]


def detect_modalities(texts):
    s = ' '.join(t for t in texts if t)
    return [lab for lab, rx in MODALITY_RXC if rx.search(s)]


# ------------------------------------------------------------------ format parsers (pure; unit-tested)
def parse_snirf(path):
    """List of recording dicts, one per /nirs*/data* block."""
    import h5py
    recs = []
    with h5py.File(path, 'r') as f:
        for gk in sorted(k for k in f.keys() if k.startswith('nirs')):
            g = f[gk]
            meta = {}
            if 'metaDataTags' in g:
                for k in g['metaDataTags'].keys():
                    try:
                        v = g['metaDataTags'][k][()]
                        meta[k] = _str(v)[:80]
                    except Exception:  # noqa: BLE001
                        pass
            probe = g.get('probe')
            n_src = n_det = None
            wl = []
            if probe is not None:
                for key in ('sourcePos3D', 'sourcePos2D', 'sourcePos'):
                    if key in probe:
                        sh = probe[key].shape
                        n_src = sh[0] if len(sh) == 2 and sh[1] in (2, 3) else (sh[1] if len(sh) == 2 else sh[0])
                        break
                if n_src is None and 'sourceLabels' in probe:
                    n_src = int(np.asarray(probe['sourceLabels']).size)
                for key in ('detectorPos3D', 'detectorPos2D', 'detectorPos'):
                    if key in probe:
                        sh = probe[key].shape
                        n_det = sh[0] if len(sh) == 2 and sh[1] in (2, 3) else (sh[1] if len(sh) == 2 else sh[0])
                        break
                if n_det is None and 'detectorLabels' in probe:
                    n_det = int(np.asarray(probe['detectorLabels']).size)
                if 'wavelengths' in probe:
                    wl = [float(x) for x in np.asarray(probe['wavelengths'][()]).ravel()[:8]]
            stims = []
            for sk in sorted(k for k in g.keys() if k.startswith('stim')):
                try:
                    nm = _str(g[sk]['name'][()]) if 'name' in g[sk] else sk
                    dd = g[sk]['data'][()] if 'data' in g[sk] else None
                    n_ev = int(np.asarray(dd).shape[0]) if dd is not None and np.asarray(dd).ndim >= 1 and np.asarray(dd).size > 1 else (1 if dd is not None and np.asarray(dd).size else 0)
                    stims.append((nm, n_ev))
                except Exception:  # noqa: BLE001
                    pass
            for dk in sorted(k for k in g.keys() if k.startswith('data')):
                d = g[dk]
                if 'dataTimeSeries' not in d:
                    continue
                ts = d['dataTimeSeries']
                shp = tuple(ts.shape)
                n = shp[0] if shp else 0
                fp = data_fp(ts, shp)
                n_ch = shp[1] if len(shp) > 1 else 1
                fs = None
                if 'time' in d:
                    t = np.asarray(d['time'][()], dtype=float).ravel()
                    if t.size == 2 and n > 2 and t[1] > 0:
                        fs = 1.0 / t[1]
                    elif t.size > 2:
                        fs = oc.fs_from_time(t)
                        if fs is None and t.size > 1 and t[-1] > t[0]:
                            fs = (t.size - 1) / (t[-1] - t[0])
                pairs, types = set(), set()
                mls = [k for k in d.keys() if k.startswith('measurementList') and k != 'measurementLists']
                for mk in mls:
                    m = d[mk]
                    try:
                        s_ = int(_scalar(m['sourceIndex'][()]))
                        d_ = int(_scalar(m['detectorIndex'][()]))
                        pairs.add((s_, d_))
                        if 'dataType' in m:
                            types.add(int(_scalar(m['dataType'][()])))
                    except Exception:  # noqa: BLE001
                        pass
                if 'measurementLists' in d:
                    m = d['measurementLists']
                    try:
                        si = np.asarray(m['sourceIndex'][()]).ravel()
                        di = np.asarray(m['detectorIndex'][()]).ravel()
                        pairs |= set(zip(si.tolist(), di.tolist()))
                        if 'dataType' in m:
                            types |= set(np.asarray(m['dataType'][()]).ravel().tolist())
                    except Exception:  # noqa: BLE001
                        pass
                if n_src is None and pairs:
                    n_src = len({p[0] for p in pairs})
                if n_det is None and pairs:
                    n_det = len({p[1] for p in pairs})
                recs.append({'format': 'snirf', 'block': f'{gk}/{dk}', 'n_samples': n, 'n_series': n_ch, 'fs': fs, 'fp': fp,
                             'duration_s': (n / fs) if fs else None, 'n_pairs': len(pairs) or None,
                             'n_sources': n_src, 'n_detectors': n_det, 'wavelengths': wl,
                             'data_types': sorted(int(x) for x in types)[:6],
                             'conditions': [s for s, _ in stims][:40], 'n_events': sum(e for _, e in stims),
                             'meta': {k: v for k, v in meta.items() if k in ('SubjectID', 'ManufacturerName', 'Model', 'MeasurementDate',
                                                                             'SessionID', 'TaskName', 'DeviceName')}})
    return recs


def data_fp(arr, shape):
    """Content fingerprint of a recording: shape + 32 samples at the start, middle and end (identical copies under other
    names collapse; recordings that start with the same zero/warm-up block do not)."""
    try:
        if not len(shape):
            parts = [np.asarray(arr)]
        else:
            n = shape[0]
            mid = max(0, n // 2 - 16)
            parts = [np.asarray(arr[:32]), np.asarray(arr[mid:mid + 32]), np.asarray(arr[max(0, n - 32):n])]
        h = hashlib.sha1(repr(tuple(shape)).encode())
        for a in parts:
            h.update(np.ascontiguousarray(a, dtype=float).tobytes())
        return h.hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return None


def _mat_field(sd, name):
    try:
        if name in (sd.dtype.names or ()):
            return sd[name][0, 0] if sd.ndim == 2 else sd[name]
    except Exception:  # noqa: BLE001
        pass
    return None


def parse_homer_nirs(path):
    """One recording dict for a Homer .nirs (MATLAB v5 or v7.3) file."""
    if oc._mat_is_v73(path):
        import h5py
        with h5py.File(path, 'r') as f:
            dshape = tuple(f['d'].shape) if 'd' in f else ()
            fp = None
            if dshape:
                dd = f['d']
                fp = data_fp(dd[:, :64].T if len(dshape) == 2 and dshape[0] < dshape[1] else dd, (max(dshape), min(dshape)) if len(dshape) == 2 else dshape)
            t = np.asarray(f['t'][()], dtype=float).ravel() if 't' in f else np.array([])
            ml = np.asarray(f['SD/MeasList'][()]) if 'SD' in f and 'MeasList' in f['SD'] else None
            if ml is not None and ml.shape[0] < ml.shape[1]:
                ml = ml.T
            nsrc = _f(_scalar(f['SD/nSrcs'][()])) if 'SD' in f and 'nSrcs' in f['SD'] else None
            ndet = _f(_scalar(f['SD/nDets'][()])) if 'SD' in f and 'nDets' in f['SD'] else None
            lam = np.asarray(f['SD/Lambda'][()]).ravel().tolist() if 'SD' in f and 'Lambda' in f['SD'] else []
            s_shape = tuple(f['s'].shape) if 's' in f else ()
        n = max(dshape) if dshape else t.size
        n_series = min(dshape) if len(dshape) == 2 else None
        cond = []
        n_cond = min(s_shape) if len(s_shape) == 2 else (1 if s_shape else 0)
    else:
        import scipy.io as sio
        who = {nm: (tuple(sh), cl) for nm, sh, cl in sio.whosmat(path)}
        want = [v for v in ('t', 'SD', 's', 'CondNames') if v in who]
        if 'd' in who and os.path.getsize(path) < 400_000_000:
            want.append('d')
        m = sio.loadmat(path, variable_names=want, squeeze_me=False, struct_as_record=True,
                        verify_compressed_data_integrity=False)
        dshape = who.get('d', ((), ''))[0]
        fp = None
        if 'd' in m:
            dd = np.asarray(m['d'])
            if dd.ndim == 2 and dd.shape[0] < dd.shape[1]:
                dd = dd.T
            fp = data_fp(dd, dd.shape)
        t = np.asarray(m['t'], dtype=float).ravel() if 't' in m else np.array([])
        n = t.size or (max(dshape) if dshape else 0)
        n_series = (dshape[1] if len(dshape) == 2 and dshape[0] == n else (dshape[0] if len(dshape) == 2 else None))
        ml = nsrc = ndet = None
        lam = []
        if 'SD' in m:
            sd = m['SD']
            v = _mat_field(sd, 'MeasList')
            ml = np.asarray(v) if v is not None else None
            nsrc = _f(_scalar(_mat_field(sd, 'nSrcs'))) if _mat_field(sd, 'nSrcs') is not None else None
            ndet = _f(_scalar(_mat_field(sd, 'nDets'))) if _mat_field(sd, 'nDets') is not None else None
            lv = _mat_field(sd, 'Lambda')
            lam = np.asarray(lv, dtype=float).ravel().tolist() if lv is not None else []
        s = np.asarray(m['s']) if 's' in m else None
        n_cond = (s.shape[1] if s is not None and s.ndim == 2 else 0)
        cond = []
        if 'CondNames' in m:
            try:
                cond = [_str(x) for x in np.asarray(m['CondNames']).ravel()][:40]
            except Exception:  # noqa: BLE001
                cond = []
    fs = None
    if t.size > 2:
        fs = oc.fs_from_time(t)
        if fs is None and t[-1] > t[0]:
            fs = (t.size - 1) / (t[-1] - t[0])
    pairs = None
    if ml is not None and np.asarray(ml).ndim == 2 and np.asarray(ml).shape[1] >= 2:
        ml = np.asarray(ml)
        pairs = len({(int(a), int(b)) for a, b in ml[:, :2].tolist()})
    return {'format': 'nirs', 'n_samples': int(n), 'n_series': n_series, 'fs': fs, 'fp': fp, 'duration_s': (n / fs) if fs and n else None,
            'n_pairs': pairs, 'n_sources': int(nsrc) if nsrc else None, 'n_detectors': int(ndet) if ndet else None,
            'wavelengths': [float(x) for x in lam][:8], 'conditions': cond, 'n_conditions': int(n_cond)}


def parse_nirx_hdr(text):
    """Fields of a NIRx .hdr (NIRStar/NIRScout/NIRSport 1)."""
    out = {}

    def grab(key, cast=float):
        m = re.search(r'(?im)^\s*' + key + r'\s*=\s*"?([^"\r\n]*)', text)
        if not m:
            return None
        try:
            return cast(m.group(1).strip())
        except ValueError:
            return None
    out['fs'] = grab('SamplingRate')
    out['n_sources'] = grab('Sources', int)
    out['n_detectors'] = grab('Detectors', int)
    out['device'] = grab('Device', str) or grab('NIRStar', str)
    out['subject'] = grab('Subject', str)
    wl = grab('Wavelengths', str)
    out['wavelengths'] = [float(x) for x in re.findall(r'\d+(?:\.\d+)?', wl or '')][:8]
    m = re.search(r'(?is)S-D-Mask\s*=\s*"?#?\s*\n(.*?)#', text)
    pairs = None
    if m:
        ones = re.findall(r'\b1\b', m.group(1))
        pairs = len(ones) or None
    if pairs is None:
        m = re.search(r'(?is)S-D-Key\s*=\s*"([^"]*)"', text)
        if m:
            pairs = len(re.findall(r'\d+-\d+:\d+', m.group(1))) or None
    out['n_pairs'] = pairs
    ev = re.search(r'(?is)Events\s*=\s*"?#?\s*\n(.*?)#', text)
    events = []
    if ev:
        for ln in ev.group(1).splitlines():
            parts = ln.split()
            if len(parts) >= 2:
                events.append(parts[1])
    out['n_events'] = len(events)
    out['conditions'] = sorted(set(events))[:40]
    return out


def count_lines(path, limit=20_000_000_000):
    n, last = 0, b'\n'
    with open(path, 'rb') as f:
        read = 0
        while True:
            b = f.read(16 << 20)
            if not b:
                break
            n += b.count(b'\n')
            last = b[-1:]
            read += len(b)
            if read > limit:
                return None
    return n + (0 if last == b'\n' else 1)


JSON_ALIASES = {'NIRSSamplingFrequency': 'SamplingFrequency', 'NIRSSourceChannelCount': 'NIRSSourceOptodeCount',
                'NIRSDetectorChannelCount': 'NIRSDetectorOptodeCount', 'NIRSManufacturersModelName': 'ManufacturersModelName',
                'NIRSManufacturer': 'Manufacturer', 'NIRSSourceOptodeCount': 'NIRSSourceOptodeCount'}


def parse_nirs_json(text):
    """BIDS *_nirs.json fields; tolerant of broken JSON (missing commas) and of pre-standard NIRS* key names."""
    try:
        d = json.loads(text)
        if not isinstance(d, dict):
            d = {}
    except Exception:  # noqa: BLE001
        d = {}
        for k, v in re.findall(r'"([A-Za-z]+)"\s*:\s*("(?:[^"\\]|\\.)*"|[-0-9.eE+]+)', text):
            d[k] = v.strip('"') if v.startswith('"') else _f(v)
    for a, k in JSON_ALIASES.items():
        if a in d and d.get(k) in (None, '', 'n/a'):
            d[k] = d[a]
    keep = ('SamplingFrequency', 'RecordingDuration', 'NIRSChannelCount', 'NIRSSourceOptodeCount', 'NIRSDetectorOptodeCount',
            'Manufacturer', 'ManufacturersModelName', 'TaskName', 'PowerLineFrequency', 'EEGChannelCount', 'ACCELChannelCount')
    return {k: d.get(k) for k in keep if d.get(k) not in (None, '', 'n/a')}


def parse_participants_tsv(text):
    """n rows, ages, groups from a BIDS participants.tsv."""
    rows = list(csv.DictReader(text.splitlines(), delimiter='\t'))
    ages, groups = [], collections.Counter()
    for r in rows:
        for k, v in r.items():
            kl = (k or '').lower()
            if kl in ('age', 'age_years', 'age (years)', 'age_at_scan') or kl.startswith('age'):
                a = _f(v)
                if a is not None:
                    ages.append(a)
            if kl in ('group', 'diagnosis', 'condition', 'population', 'cohort', 'status'):
                if v and v != 'n/a':
                    groups[v.strip()] += 1
    ids = {r.get('participant_id') for r in rows if r.get('participant_id')}
    return {'n': len(ids) or len(rows), 'ages': ages, 'groups': dict(groups)}


def parse_channels_tsv(text):
    rows = list(csv.DictReader(text.splitlines(), delimiter='\t'))
    pairs = set()
    for r in rows:
        if (r.get('type') or '').upper().startswith(('NIRS', 'FNIRS')) or r.get('source'):
            pairs.add((r.get('source'), r.get('detector')) if r.get('source') else r.get('name'))
    return {'n_rows': len(rows), 'n_pairs': len(pairs) or None}


def age_group(ages, text=''):
    if ages:
        lo, hi = min(ages), max(ages)
        md = statistics.median(ages)
        if hi < 2:
            return 'infants'
        if md < 18:
            return 'children' if hi < 18 else 'children+adults'
        if lo >= 60 or md >= 65:
            return 'older adults'
        return 'adults'
    s = (text or '').lower()
    if re.search(r'infant|newborn|neonat|preterm|baby|babies', s):
        return 'infants (stated)'
    if re.search(r'child|adolescen|kids|pediatric|paediatric|school[- ]age|toddler', s):
        return 'children (stated)'
    if re.search(r'older adult|elderly|aging|ageing|senior', s):
        return 'older adults (stated)'
    if re.search(r'adult|student|volunteer|healthy (?:participants|subjects)', s):
        return 'adults (stated)'
    return ''


CLINICAL_RX = re.compile(r'(?i)\b(stroke|parkinson|alzheimer|dementia|\bmci\b|mild cognitive|epilep|autism|\basd\b|adhd|'
                         r'schizophren|depress|bipolar|anxiety|ptsd|brain injur|\btbi\b|concussion|tinnitus|cochlear implant|'
                         r'\bci users?\b|hearing loss|patient|clinical|disorder|anesthes|anaesthes|coma|icu|intensive care|'
                         r'multiple sclerosis|cerebral palsy|dyslexi|migraine|chronic pain|fibromyalg|covid|hemorrhag|haemorrhag|'
                         r'neonatal|preterm|cancer|surgery)\b')


PATIENTS_WITH = re.compile(r"(?i)\b(?:patients|participants|individuals|people|children|adults|subjects|paticipants)[ \t]+(?:with|suffering from|diagnosed with)[ \t]+"
                           r"([a-z][a-z'\-]+(?:[ \t][a-z][a-z'\-]+){0,3}?)(?=[ \t]*(?:[,.;:()\n]|$)|[ \t]+(?:during|undergoing|who|and|in|while|multimodal)\b)")
NOT_CONDITION = re.compile(r"(?i)\b(values?|data|respect\w*|high|low|different|various|normal|typical|good|no|the|a|an|their|eeg|fnirs|nirs)\b")


def population_label(text, groups=None):
    s = text or ''
    allhits = sorted({m.group(1).lower() for m in CLINICAL_RX.finditer(s)})
    hits = [h for h in allhits if h not in ('clinical', 'patient', 'disorder', 'surgery')]
    if groups:
        g = ', '.join(f'{k} ({v})' for k, v in sorted(groups.items(), key=lambda kv: -kv[1])[:4])
        return ('clinical: ' if hits else '') + g
    if hits:
        return 'clinical: ' + ', '.join(hits[:4])
    for m in PATIENTS_WITH.finditer(s):
        cond = m.group(1).strip().lower()
        if not NOT_CONDITION.search(cond):
            return 'clinical: ' + cond
    if allhits:
        return 'possibly clinical (text mentions ' + '/'.join(allhits[:3]) + ')'
    return 'Healthy (assumed: no clinical terms in text)'


# ------------------------------------------------------------------ category mapping (gold vocabulary first)
CATEGORY_RULES = [
    ('Resting state', 'Sleep, anesthesia or bed rest', r'sleep|anesth|anaesth|sedation|bed rest|coma'),
    ('Social interaction', 'Family interaction', r'parent|mother|child[- ]?parent|infant[- ]?caregiver|family|spouse|couple'),
    ('Social interaction', 'Adult interaction', r'hyperscan|dyad|inter[- ]?brain|interpersonal|cooperat|joint action|conversation|social interaction|teaching'),
    ('Motor', 'Gait', r'\bgait|walking|treadmill|posture|balance'),
    ('Motor', 'Surgical skills', r'surg(ical|eon)|laparoscop|suturing'),
    ('Motor', 'Motor imagery and observation', r'motor imagery|imagined movement|kinesthetic imagery|\bmi\b|action observation|mirror'),
    ('Motor', 'Exercise and pain stimulation', r'exercise|cycling|pain|nocicep|cold pressor|thermal stim|yoga|force endurance'),
    ('Motor', 'Motor execution', r'finger[- ]?tapping|tapping|hand grasp|grip|motor task|movement|motor execution|reaching|hand clench|wrist|motor tempo|motor paradigm'),
    ('Speech', 'Language production', r'speech production|speaking|articulat|verbal fluency|overt naming|reading aloud|picture naming|singing'),
    ('Speech', 'Auditory perception', r'auditory|hearing|cochlear|tinnitus|listening|music|sound|tone|noise|vocoded'),
    ('Speech', 'Language processing', r'language|semantic|lexical|sentence|word|reading|speech|phonolog|phonem|bilingual|translation|metaphor|gesture|dyslex|sign language|\basl\b'),
    ('Emotion', 'Emotion regulation', r'emotion regulation|reapprais|suppress'),
    ('Emotion', 'Emotion induction', r'emotion|affective|fear|happy|sad|valence|arousal|iaps|mood'),
    ('Cognitive', 'Mental workload', r'workload|mental arithmetic|arithmetic|n[- ]?back|cognitive load|multitask|flight|driving|simulator|\bma\b|tetris|video game|gameplay|dual[- ]task'),
    ('Cognitive', 'Working memory', r'working memory|memory|recall|encoding'),
    ('Cognitive', 'Judgment and decision-making', r'decision|judg|gambl|reward|risk|moral|persuas|trust|economic'),
    ('Cognitive', 'Attention and executive control', r'attention|stroop|flanker|go/?no[- ]?go|inhibit|executive|vigilan|task switch|error|cognitive control|'
     r'flexibility|category learning|snarc|number processing|two-digit|luria|neuropsycholog|prospective memory|cognitive'),
    ('Visual', 'Movies and localizers', r'movie|film|naturalistic|video|localizer'),
    ('Visual', 'Visual stimulation', r'visual|checkerboard|flicker|face|retinotop|image|ssvep|optic flow|rivalry|colou?r|rubber hand|illusion|biological motion|website'),
    ('Sensory', 'Taste, smell and touch', r'taste|salt|food|olfact|odou?r|smell|touch|tactile|somatosens'),
    ('Resting state', 'Awake rest', r'resting[- ]state|\brest\b|resting|spontaneous|baseline recording'),
    ('BCI', 'Brain-computer interface', r'brain[- ]computer|\bbci\b|neurofeedback|classification|locked[- ]in|\bals\b'),
    ('Clinical', 'Brain stimulation (TMS/tDCS/ECT)', r'\btms\b|tdcs|tacs|itbs|theta burst|electroconvulsive|transcranial|stimulation'),
    ('Clinical', 'Patient recordings', r'depress|parkinson|\bpd\b|stroke|brain injur|\btbi\b|dementia|alzheimer|autism|adhd|intensive care|\bicu\b|patients?|anxiety'),
    ('Methods', 'Signal quality, reproducibility and tools', r'motion artifact|artefact|signal quality|short[- ]channel|phantom|benchmark|toolbox|denois|r package|'
     r'testing[- ]data|reproducib|reliability|methodolog|preprocessing|analysis scripts|diffuse optical tomography|\bdot\b|scos'),
]
CATEGORY_RXC = [(c, s, re.compile(rx, re.I)) for c, s, rx in CATEGORY_RULES]


ANIMAL_RX = re.compile(r'(?i)\b(seals?|rats?|mice|mouse|monkeys?|macaques?|piglets?|pigs?|sheep|dogs?|mammalian diving|rodents?|animal model)\b')
LICENCE_MAP = [(r'cc0|publicdomain/zero|public domain', 'CC0-1.0'), (r'by[- ]?nc[- ]?sa', 'CC-BY-NC-SA-4.0'), (r'by[- ]?nc[- ]?nd', 'CC-BY-NC-ND-4.0'),
               (r'by[- ]?nc', 'CC-BY-NC-4.0'), (r'by[- ]?sa', 'CC-BY-SA-4.0'), (r'by[- ]?nd', 'CC-BY-ND-4.0'), (r'cc[- ]?by|creativecommons.org/licenses/by/', 'CC-BY-4.0'),
               (r'\bmit\b', 'MIT'), (r'gpl', 'GPL'), (r'apache', 'Apache-2.0'), (r'bsd', 'BSD'), (r'odbl|open database', 'ODbL-1.0'), (r'pddl', 'PDDL-1.0'),
               (r'odc[- ]?by', 'ODC-By-1.0')]


def normalize_licence(x):
    """Repository licence strings -> SPDX-like ids (version kept when stated: CC BY 3.0 -> CC-BY-3.0)."""
    s = (x or '').strip()
    low = s.lower().replace('spdx:', '')
    if not low or low in ('unknown', 'none', 'n/a', 'other', 'notspecified'):
        return low and 'unknown'
    if low in ('custom',):
        return 'custom (repository terms)'
    ver = re.search(r'([1-4])\.0', low)
    for rx, lab in LICENCE_MAP:
        if re.search(rx, low):
            if lab.startswith('CC-BY') and ver:
                lab = lab[:-3] + ver.group(1) + '.0'
            return lab
    return s[:40]


def categorize(title, text='', tasks=()):
    """(category, subcategory, rule) using the gold vocabulary; title + task labels weigh first, then description."""
    for src, s in (('title', ' '.join([title or ''] + list(tasks))), ('description', text or '')):
        for c, sub, rx in CATEGORY_RXC:
            if rx.search(s):
                return c, sub, src
    return 'Other', '', ''


# ------------------------------------------------------------------ record measurement
def _walk(d):
    files = []
    for root, dirs, fns in os.walk(d):
        dirs[:] = [x for x in dirs if x not in ('.git', '.datalad', '__MACOSX')]
        for fn in fns:
            if fn in ('receipt.json', 'DONE') or fn.endswith(('.part', '.verified', '.claim')) or '.bad-' in fn or '.oversize-' in fn:
                continue
            p = os.path.join(root, fn)
            try:
                files.append((os.path.relpath(p, d), os.path.getsize(p), p))
            except OSError:
                pass
    return files


def expand(entries, work, errors, depth=0):
    """entries: (vpath, size, local_path|None, (arch_local, arch_name, member)|None) -> flat list incl. archive members."""
    out = []
    for vpath, size, path, src in entries:
        if SKIP_NAMES.search(vpath):
            continue
        if oc.is_archive(vpath) and depth < oc.MAX_DEPTH:
            lp = path
            tmp = None
            if lp is None:
                if size and size > MAX_MEMBER:
                    errors.append(f'nested archive too big {vpath}')
                    continue
                try:
                    lp = tmp = oc.extract_member(src[0], src[1], src[2], work)
                except Exception as ex:  # noqa: BLE001
                    errors.append(f'extract {vpath}: {ex!r}'[:200])
                    continue
            try:
                mem = oc.list_archive(lp, vpath.split('!')[-1])
            except Exception as ex:  # noqa: BLE001
                errors.append(f'list {vpath}: {ex!r}'[:200])
                continue
            sub = [(f'{vpath}!{m}', s, None, (lp, vpath.split('!')[-1], m)) for m, s, c in mem]
            if STREAM_ARCH.search(vpath.split('!')[-1]) and not zipfile.is_zipfile(lp):
                sub = bulk_extract(lp, vpath.split('!')[-1], sub, work, errors)
            out.extend(expand(sub, work, errors, depth + 1))
            if tmp:
                out.append(('__keep__', 0, tmp, None))      # nested archive kept until the record is done
        else:
            out.append((vpath, size, path, src))
    return out


STREAM_ARCH = re.compile(r'(?i)\.(tar|tgz|tar\.gz|tar\.bz2|tbz2|tar\.xz|txz|7z|rar)$')
BULK_LIMIT = int(os.environ.get('CENSUS_BULK_LIMIT', str(12 * 1024 ** 3)))


def bulk_extract(lp, name, sub, work, errors):
    """Tar/7z/rar members cannot be read at random: extracting them one by one re-decompresses the archive each time
    (hours for a .tgz with thousands of tables). Extract every member the census will read in one pass instead (when they
    fit in BULK_LIMIT bytes) and return the entries with local paths."""
    want = {e[3][2]: e for e in sub if (classify_entry(e[0]) or oc.is_archive(e[0])) and not SKIP_NAMES.search(e[0])}
    if not want or sum((e[1] or 0) for e in want.values()) > BULK_LIMIT:
        return sub
    dest = tempfile.mkdtemp(prefix='bulk_', dir=work)
    got = {}
    e = oc.ext_of(name)
    try:
        if e == '7z':
            import py7zr
            with py7zr.SevenZipFile(lp) as z:
                z.extract(path=dest, targets=list(want))
            for m in want:
                pth = os.path.join(dest, m)
                if os.path.isfile(pth):
                    got[m] = pth
        elif e == 'rar':
            import libarchive
            with libarchive.file_reader(lp) as arc:
                for en in arc:
                    if en.pathname in want and en.isfile:
                        pth = os.path.join(dest, '%06d_' % len(got) + re.sub(r'[^A-Za-z0-9._-]+', '_', en.pathname)[-120:])
                        with open(pth, 'wb') as f:
                            for blk in en.get_blocks():
                                f.write(blk)
                        got[en.pathname] = pth
        else:
            import tarfile
            with tarfile.open(lp) as t:
                for m in t:
                    if m.isfile() and m.name in want:
                        pth = os.path.join(dest, '%06d_' % len(got) + re.sub(r'[^A-Za-z0-9._-]+', '_', m.name)[-120:])
                        src = t.extractfile(m)
                        with open(pth, 'wb') as f:
                            shutil.copyfileobj(src, f, 8 << 20)
                        got[m.name] = pth
    except Exception as ex:  # noqa: BLE001
        errors.append(f'bulk extract {name}: {ex!r}'[:200])
    return [(v, s_, got[sv[2]], None) if sv and sv[2] in got else (v, s_, p_, sv) for v, s_, p_, sv in sub]


def classify_entry(vpath):
    b = os.path.basename(vpath.split('!')[-1]).lower()
    e = oc.ext_of(b)
    if e == 'snirf':
        return 'snirf'
    if e == 'nirs':
        return 'nirs'
    if e == 'hdr':
        return 'nirx_hdr'
    if e == 'wl1':
        return 'nirx_wl1'
    if e in ('oxy3', 'oxy4', 'oxy5', 'oxyproj'):
        return 'oxy'
    if b.endswith('_nirs.json'):
        return 'nirs_json'
    if b == 'participants.tsv':
        return 'participants'
    if b.endswith('_channels.tsv') and 'nirs' in b:
        return 'channels'
    if b.endswith('_events.tsv'):
        return 'events'
    if b in ('readme', 'readme.md', 'readme.txt', 'dataset_description.json'):
        return 'readme'
    if e in ('mat', 'csv', 'txt', 'tsv', 'dat', 'xlsx', 'xls', 'edf', 'bdf', 'xdf', 'h5', 'hdf5', 'nwb', 'npy', 'npz', 'omm', 'lufr'):
        return 'generic'
    return None


def _materialize(ent, work):
    vpath, size, path, src = ent
    if path is not None:
        return path, False
    if size and size > MAX_MEMBER:
        raise ValueError(f'member too big {size}')
    return oc.extract_member(src[0], src[1], src[2], work), True


def _read_small(ent, work, limit=4_000_000):
    p, tmp = _materialize(ent, work)
    try:
        with open(p, 'rb') as f:
            return f.read(limit).decode('utf-8', 'replace')
    finally:
        if tmp:
            os.remove(p)


def measure_record(row, tmp_root=TMP, max_files=MAX_FILES):
    d = row.get('target_dir')
    res = {'cid': row['cid'], 'code': CODE_TAG, 'target_dir': d, 'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
           'recordings': [], 'sidecars': [], 'participants': [], 'channels_tsv': [], 'events_types': {}, 'errors': [],
           'exts': {}, 'n_files': 0, 'bytes': 0, 'names_sample': [], 'readme': ''}
    if not d or not os.path.isdir(d):
        res['state'] = 'not_downloaded'
        return res
    t0 = time.time()
    files = _walk(d)
    res['n_files'] = len(files)
    res['bytes'] = sum(s for _, s, _ in files)
    work = tempfile.mkdtemp(prefix='census_', dir=tmp_root)
    try:
        ents = expand([(n, s, p, None) for n, s, p in files], work, res['errors'])
        ents = [e for e in ents if e[0] != '__keep__']
        res['n_entries'] = len(ents)
        ex = collections.Counter(oc.ext_of(e[0].split('!')[-1]) for e in ents)
        res['exts'] = dict(ex.most_common(40))
        res['names_sample'] = [e[0] for e in ents[:: max(1, len(ents) // 60)]][:60]
        res['bids_dirs'] = sorted({m for e in ents for m in re.findall(r'(?:^|/)(nirs|eeg|anat|func|beh|physio|motion|dwi|fmap)/', e[0])})
        seen = set()
        kinds = collections.defaultdict(list)
        for e in ents:
            k = classify_entry(e[0])
            if k is None:
                continue
            key = (os.path.basename(e[0].split('!')[-1]).lower(), e[1])
            if k in ('snirf', 'nirs', 'nirx_wl1', 'oxy', 'generic', 'nirs_json'):
                if key in seen:
                    res.setdefault('dup_skipped', 0)
                    res['dup_skipped'] += 1
                    continue
                seen.add(key)
            kinds[k].append(e)
        res['kind_counts'] = {k: len(v) for k, v in kinds.items()}
        # metadata files first (cheap)
        for e in kinds.get('readme', [])[:3]:
            try:
                res['readme'] += _read_small(e, work, 20000)[:6000] + '\n'
            except Exception as x:  # noqa: BLE001
                res['errors'].append(f'readme {e[0]}: {x!r}'[:160])
        for e in kinds.get('participants', [])[:5]:
            try:
                p = parse_participants_tsv(_read_small(e, work))
                p['path'] = e[0]
                res['participants'].append(p)
            except Exception as x:  # noqa: BLE001
                res['errors'].append(f'participants {e[0]}: {x!r}'[:160])
        for e in kinds.get('nirs_json', [])[:max_files]:
            try:
                j = parse_nirs_json(_read_small(e, work, 200000))
                j['path'] = e[0]
                res['sidecars'].append(j)
            except Exception as x:  # noqa: BLE001
                res['errors'].append(f'json {e[0]}: {x!r}'[:160])
        for e in kinds.get('channels', [])[:200]:
            try:
                c = parse_channels_tsv(_read_small(e, work))
                c['path'] = e[0]
                res['channels_tsv'].append(c)
            except Exception as x:  # noqa: BLE001
                res['errors'].append(f'channels {e[0]}: {x!r}'[:160])
        ev = collections.Counter()
        for e in kinds.get('events', [])[:300]:
            try:
                for r in csv.DictReader(_read_small(e, work).splitlines(), delimiter='\t'):
                    tt = r.get('trial_type') or r.get('value')
                    if tt and tt != 'n/a':
                        ev[tt.strip()[:40]] += 1
            except Exception:  # noqa: BLE001
                pass
        res['events_types'] = dict(ev.most_common(40))
        # recordings
        n_meas = 0
        for k in ('snirf', 'nirs'):
            for e in kinds.get(k, []):
                if n_meas >= max_files:
                    res['truncated'] = True
                    break
                n_meas += 1
                tmp = False
                try:
                    p, tmp = _materialize(e, work)
                    fn = parse_snirf if k == 'snirf' else parse_homer_nirs
                    out = with_timeout(fn, p)
                    out = out if isinstance(out, list) else [out]
                    for r in out:
                        r.update({'path': e[0], 'size': e[1]})
                        res['recordings'].append(r)
                    if not out:
                        res['recordings'].append({'format': k, 'path': e[0], 'size': e[1], 'error': 'no data block'})
                except BaseException as x:  # noqa: BLE001
                    if isinstance(x, KeyboardInterrupt):
                        raise
                    res['recordings'].append({'format': k, 'path': e[0], 'size': e[1], 'error': repr(x)[:160]})
                finally:
                    if tmp:
                        try:
                            os.remove(p)
                        except OSError:
                            pass
        # NIRx: pair each .wl1 with the .hdr of the same stem (same folder)
        hdrs = {}
        for e in kinds.get('nirx_hdr', []):
            stem = re.sub(r'(?i)\.hdr$', '', e[0])
            hdrs[stem] = e
        for e in kinds.get('nirx_wl1', []):
            if n_meas >= max_files:
                res['truncated'] = True
                break
            n_meas += 1
            stem = re.sub(r'(?i)\.wl1$', '', e[0])
            rec = {'format': 'nirx', 'path': e[0], 'size': e[1]}
            tmp = False
            try:
                p, tmp = _materialize(e, work)
                rec['n_samples'] = with_timeout(count_lines, p)
                with open(p, 'rb') as fh:
                    h = hashlib.sha1(fh.read(256 << 10))
                    sz = os.path.getsize(p)
                    fh.seek(max(0, sz - (256 << 10)))
                    h.update(fh.read() + str(sz).encode())
                    rec['fp'] = h.hexdigest()[:16]
            except BaseException as x:  # noqa: BLE001
                if isinstance(x, KeyboardInterrupt):
                    raise
                rec['error'] = repr(x)[:160]
            finally:
                if tmp:
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            h = hdrs.get(stem)
            if h is None:
                cands = [v for s, v in hdrs.items() if os.path.dirname(s) == os.path.dirname(stem)]
                h = cands[0] if len(cands) == 1 else None
            if h is not None:
                try:
                    hd = parse_nirx_hdr(_read_small(h, work, 2_000_000))
                    rec.update({k: hd.get(k) for k in ('fs', 'n_sources', 'n_detectors', 'n_pairs', 'wavelengths', 'conditions', 'n_events', 'device')})
                    rec['hdr_subject'] = hd.get('subject')
                except Exception as x:  # noqa: BLE001
                    rec['hdr_error'] = repr(x)[:120]
            if rec.get('fs') and rec.get('n_samples'):
                rec['duration_s'] = rec['n_samples'] / rec['fs']
            res['recordings'].append(rec)
        for e in kinds.get('oxy', []):
            res['recordings'].append({'format': 'artinis', 'path': e[0], 'size': e[1]})
        strong = any(r.get('duration_s') for r in res['recordings'])
        if not strong:
            gen = [e for e in kinds.get('generic', []) if not oc.DERIV_TOK.search(os.path.basename(e[0].split('!')[-1]))]
            gen = [e for e in gen if not re.search(r'(?i)(_events|_channels|_scans|_optodes|_electrodes|participants|_coordsystem)\.tsv$', e[0])]
            raw = [e for e in gen if not DERIV_PATH.search(e[0])]
            if raw:
                res['generic_derivative_skipped'] = len(gen) - len(raw)
                gen = raw
            res['generic_candidates'] = len(gen)
            for e in gen[:MAX_GENERIC]:
                if time.time() - t0 > float(os.environ.get('CENSUS_RECORD_BUDGET', '5400')):
                    res['truncated'] = True
                    break
                tmp = False
                try:
                    p, tmp = _materialize(e, work)
                    r = with_timeout(oc.inspect_file, p, os.path.basename(e[0].split('!')[-1]), os.path.getsize(p))
                    if r and r.get('verdict') in ('ts', 'ts_unloaded'):
                        n = r.get('n_samples') or r.get('n_rows_est')
                        res['recordings'].append({'format': 'generic:' + oc.ext_of(e[0].split('!')[-1]), 'path': e[0], 'size': e[1],
                                                  'n_samples': n, 'fs': r.get('fs'), 'fs_src': r.get('fs_src'),
                                                  'n_series': r.get('n_ch') or r.get('n_cols'),
                                                  'duration_s': (n / r['fs']) if r.get('fs') and n else None,
                                                  'why': (r.get('why') or '')[:160]})
                except BaseException as x:  # noqa: BLE001
                    if isinstance(x, KeyboardInterrupt):
                        raise
                    res['errors'].append(f'generic {e[0]}: {x!r}'[:160])
                finally:
                    if tmp:
                        try:
                            os.remove(p)
                        except OSError:
                            pass
        res['state'] = 'measured'
    finally:
        shutil.rmtree(work, ignore_errors=True)
    res['seconds'] = round(time.time() - t0, 1)
    return res


# ------------------------------------------------------------------ record summary (pure)
def recording_key(path):
    """Generic exports split one session over files (Probe1_Oxy.csv, Probe1_Deoxy.csv, ...): same folder + stem without
    chromophore / probe / wavelength tokens = one recording."""
    p = path.replace('!', '/')
    d, b = os.path.split(p)
    stem = os.path.splitext(b)[0]
    prev = None
    while prev != stem:
        prev = stem
        stem = CHROMO_TOK.sub('', stem)
    return d + '/' + stem.lower().strip('_-. ')


NON_FNIRS_PATH = re.compile(r'(?i)(^|[/!_ \-])(eeg|eye[-_ ]?track|gaze|pupil|ecg|ekg|emg|eda|gsr|behav|questionnaire|survey|physio|accel|imu|'
                            r'kinematic|audio|video|stimuli|openface|facereader|mri|fmri|anat)\w*([/!_ .\-]|$)')
NIRS_PATH = re.compile(r'(?i)f?nirs|hb[ort]\b|hbo2?|oxy|deoxy|optode')
MAX_REC_H = 24.0


def plausible(recs):
    """Drop generic tables that sit in another modality's folder (EEG / eye tracking / ...); blank durations whose own
    sampling rate is outside 0.5-200 Hz or that exceed 24 h (unit errors), keeping a count in 'implausible'."""
    out = []
    named = [r for r in recs if r['format'].startswith('generic') and NIRS_PATH.search(os.path.basename(r['path'].split('!')[-1]))]
    for r in recs:
        if r['format'].startswith('generic') and NON_FNIRS_PATH.search(r['path']) and not NIRS_PATH.search(r['path']):
            continue
        if named and r['format'].startswith('generic') and r not in named:
            continue                     # the record names its fNIRS tables (*_fnirs.csv): other tables are other modalities
        r = dict(r)
        fs = r.get('fs')
        if fs is not None and not (0.5 <= fs <= 200) and r['format'].startswith('generic'):
            r.update({'fs': None, 'duration_s': None, 'implausible': f'fs {fs}'})
        elif r.get('duration_s') and r['duration_s'] > MAX_REC_H * 3600:
            r.update({'duration_s': None, 'implausible': f"duration {r['duration_s'] / 3600:.0f} h"})
        out.append(r)
    return out


def dedupe_recordings(recs):
    """Drop content duplicates (same fingerprint), then copies with the same id-bearing basename and sample count (raw vs
    renamed/processed copy of the same session); collapse generic per-probe/per-chromophore files into one recording."""
    out, fps = [], set()
    for r in recs:
        fp = r.get('fp')
        if fp:
            if fp in fps:
                continue
            fps.add(fp)
        out.append(r)
    # processed copies: same basename + sample count where one copy sits in a processed/derivative path (Satori
    # 'Proccessed.zip'), or a filtered twin in the same folder (rec_002.snirf + rec_002_TLPBW0p3s_ZNORM.snirf)
    by_name = collections.defaultdict(list)
    for r in out:
        by_name[(r['format'], os.path.basename(r['path'].split('!')[-1]).lower(), r.get('n_samples'))].append(r)
    drop = set()
    for k, grp in by_name.items():
        if len(grp) > 1 and k[2]:
            raw = [r for r in grp if not DERIV_PATH.search(r['path'])]
            if raw and len(raw) < len(grp):
                drop |= {id(r) for r in grp if DERIV_PATH.search(r['path'])}
    stems = collections.defaultdict(list)
    for r in out:
        p = r['path'].replace('!', '/')
        stems[(r['format'], os.path.dirname(p), r.get('n_samples'))].append(os.path.splitext(os.path.basename(p))[0].lower())
    for r in out:
        p = r['path'].replace('!', '/')
        st = os.path.splitext(os.path.basename(p))[0].lower()
        sibs = stems[(r['format'], os.path.dirname(p), r.get('n_samples'))]
        if r.get('n_samples') and any(st != o and st.startswith(o + '_') for o in sibs):
            drop.add(id(r))
    out = [r for r in out if id(r) not in drop]
    gen = collections.OrderedDict()
    final = []
    for r in out:
        if r['format'].startswith('generic'):
            k = (r['format'], recording_key(r['path']))
            if k in gen:
                g = gen[k]
                g['n_files_merged'] = g.get('n_files_merged', 1) + 1
                if (r.get('duration_s') or 0) > (g.get('duration_s') or 0):
                    for f in ('duration_s', 'n_samples', 'fs'):
                        g[f] = r.get(f)
                g['n_series'] = max(g.get('n_series') or 0, r.get('n_series') or 0) or None
                continue
            gen[k] = dict(r)
            final.append(gen[k])
        else:
            final.append(r)
    return final


def summarize(res, fallback_fs=None):
    """Turn a measure result into census numbers with provenance. fallback_fs (decisions / stated) is used only for
    recordings whose own file carries no sampling rate; BIDS sidecar SamplingFrequency takes precedence over it."""
    sc_fs = [_f(s.get('SamplingFrequency')) for s in res.get('sidecars') or [] if _f(s.get('SamplingFrequency'))]
    if sc_fs:
        fallback_fs = statistics.median(sc_fs)
    if fallback_fs is not None and fallback_fs < 1.0:
        fallback_fs = None
    raw_recs = [r for r in res.get('recordings', []) if not r.get('error')]
    recs = dedupe_recordings(plausible(raw_recs))
    out_implaus = sum(1 for r in recs if r.get('implausible'))
    out = {'n_files': res.get('n_files'), 'bytes': res.get('bytes')}
    out['n_dedup_content'] = len(raw_recs) - len(recs)
    out['n_implausible'] = out_implaus
    fam_hours, fam_n = collections.defaultdict(float), collections.Counter()
    fam_recs = collections.defaultdict(list)
    for r in recs:
        fam = r['format']
        fam_n[fam] += 1
        fam_recs[fam].append(r)
        dur = r.get('duration_s')
        if dur is None and fallback_fs and r.get('n_samples') and not r.get('implausible') and (fam.startswith('generic') or fam == 'nirx'):
            dur = r['n_samples'] / fallback_fs
            r['duration_s'] = dur
            r['fs_assumed'] = fallback_fs
        if dur:
            fam_hours[fam] += dur / 3600.0
    out['family_hours'] = {k: round(v, 3) for k, v in fam_hours.items()}
    out['family_n'] = dict(fam_n)
    strong = [f for f in STRONG_FAMILIES if fam_n.get(f)]
    pool = strong if any(fam_hours.get(f) for f in strong) else list(fam_n)
    fam = max(pool, key=lambda f: (fam_hours.get(f, 0), fam_n[f])) if pool else None
    out['family'] = fam
    chosen = fam_recs.get(fam, [])
    durs = [r['duration_s'] for r in chosen if r.get('duration_s')]
    out['n_recordings'] = len(chosen) if chosen else None
    out['n_recordings_with_duration'] = len(durs)
    if durs:
        out['hours'] = round(sum(durs) / 3600.0, 3)
        out['hours_src'] = 'measured' + ('' if not any(r.get('fs_assumed') for r in chosen) else ' (fs from metadata)')
        if len(durs) < len(chosen):
            out['hours_note'] = f'{len(chosen) - len(durs)}/{len(chosen)} recordings without duration'
        out['max_recording_h'] = round(max(durs) / 3600.0, 3)
    sc = res.get('sidecars') or []
    sc_d = [_f(s.get('RecordingDuration')) for s in sc if _f(s.get('RecordingDuration'))]
    out['sidecar_hours'] = round(sum(sc_d) / 3600.0, 3) if sc_d else None
    if 'hours' not in out and sc_d:
        out['hours'] = out['sidecar_hours']
        out['hours_src'] = 'BIDS-sidecar'
        out['n_recordings'] = len(sc)
    # channels
    pairs = [r.get('n_pairs') for r in chosen if r.get('n_pairs')]
    src = 'measured (source-detector pairs)'
    if not pairs:
        pairs = [s.get('NIRSChannelCount') for s in sc if s.get('NIRSChannelCount')]
        src = 'BIDS-sidecar (NIRSChannelCount)'
        pairs = [int(p) for p in pairs if _f(p)]
    if not pairs:
        pairs = [r.get('n_series') for r in chosen if r.get('n_series')]
        src = 'measured (data columns; not pairs)'
    if pairs:
        out.update({'channels_median': median(pairs), 'channels_min': min(pairs), 'channels_max': max(pairs), 'channels_src': src})
    srcs = [r.get('n_sources') for r in chosen if r.get('n_sources')] or [int(_f(s['NIRSSourceOptodeCount'])) for s in sc if _f(s.get('NIRSSourceOptodeCount'))]
    dets = [r.get('n_detectors') for r in chosen if r.get('n_detectors')] or [int(_f(s['NIRSDetectorOptodeCount'])) for s in sc if _f(s.get('NIRSDetectorOptodeCount'))]
    out['sources'] = median(srcs)
    out['detectors'] = median(dets)
    fss = [round(r['fs'], 3) for r in chosen if r.get('fs')] or [_f(s.get('SamplingFrequency')) for s in sc if _f(s.get('SamplingFrequency'))]
    if fss:
        c = collections.Counter(round(x, 2) for x in fss)
        out['fs'] = c.most_common(1)[0][0]
        out['fs_min'], out['fs_max'] = min(fss), max(fss)
        out['fs_src'] = 'measured' if any(r.get('fs') for r in chosen) else 'BIDS-sidecar'
    wl = collections.Counter(tuple(int(round(w)) for w in r.get('wavelengths') or []) for r in chosen if r.get('wavelengths'))
    out['wavelengths'] = list(wl.most_common(1)[0][0]) if wl else []
    # subjects
    paths = [r['path'] for r in chosen] or [s['path'] for s in sc]
    ids, rules = set(), collections.Counter()
    for p in paths:
        sid, rule = subject_from_path(p)
        if sid is not None:
            ids.add(sid.lower())
            rules[rule] += 1
    fid = folder_ids(paths)
    if fid and not rules.get('bids') and len(fid) > len(ids):
        ids, rules = fid, collections.Counter({'folder': len(paths)})     # dyad folder x Subject1/2 beats Subject1/2 alone
    if not ids:
        pid = prefix_ids(paths)
        if pid:
            ids, rules = pid, collections.Counter({'prefix': len(paths)})
    meta_ids = {r.get('meta', {}).get('SubjectID') for r in chosen if r.get('meta', {}).get('SubjectID')}
    parts = res.get('participants') or []
    part_n = max((p['n'] for p in parts), default=0)
    if ids and rules.get('bids'):
        out['subjects'], out['subjects_src'] = len(ids), 'measured (BIDS sub- ids)'
    elif part_n:
        out['subjects'], out['subjects_src'] = part_n, 'BIDS participants.tsv'
    elif ids and len(ids) >= 2 and sum(rules.values()) >= 0.6 * len(paths):
        out['subjects'], out['subjects_src'] = len(ids), ('measured (file-name prefix ids)' if rules.get('prefix') else
                                                          'measured (id folders)' if rules.get('folder') else 'measured (file/folder names)')
    elif len(meta_ids) >= 2:
        out['subjects'], out['subjects_src'] = len(meta_ids), 'measured (SNIRF SubjectID)'
    if part_n:
        out['participants_tsv_n'] = part_n
    ages = [a for p in parts for a in p.get('ages', [])]
    out['ages'] = (round(min(ages), 1), round(statistics.median(ages), 1), round(max(ages), 1)) if ages else None
    groups = collections.Counter()
    for p in parts:
        groups.update(p.get('groups') or {})
    out['groups'] = dict(groups)
    # tasks
    tasks = collections.Counter()
    for p in paths:
        t = task_from_path(p)
        if t:
            tasks[t] += 1
    for s in sc:
        if s.get('TaskName') and not tasks:
            tasks[str(s['TaskName'])] += 1
    out['tasks'] = [t for t, _ in tasks.most_common(30)]
    out['tasks_src'] = 'BIDS task entity / file names' if tasks else ''
    conds = collections.Counter()
    for r in chosen:
        for c in r.get('conditions') or []:
            conds[str(c)[:40]] += 1
    for c, n in (res.get('events_types') or {}).items():
        conds[c] += n
    out['conditions'] = [c for c, _ in conds.most_common(20)]
    out['n_conditions_max'] = max([r.get('n_conditions') or 0 for r in chosen] + [len(set(r.get('conditions') or [])) for r in chosen] + [0])
    # device / modalities from files
    dev_txt = [str(r.get('device') or '') for r in chosen] + [str(r.get('meta', {}).get('ManufacturerName', '')) + ' ' + str(r.get('meta', {}).get('Model', '')) for r in chosen]
    dev_txt += [f"{s.get('Manufacturer', '')} {s.get('ManufacturersModelName', '')}" for s in sc]
    devs = detect_devices(dev_txt)
    ex = res.get('exts') or {}
    if ex.get('omm') and 'Shimadzu' not in devs:
        devs.append('Shimadzu')
    if any(ex.get(k) for k in ('oxy3', 'oxy4', 'oxy5', 'oxyproj')) and 'Artinis' not in devs:
        devs.append('Artinis')
    if (ex.get('wl1') or ex.get('nirx')) and 'NIRx' not in devs:
        devs.append('NIRx')
    if fam == 'nirx' and 'NIRx' not in devs:
        devs = ['NIRx'] + devs
    if fam_n.get('artinis') and 'Artinis' not in devs:
        devs.append('Artinis')
    out['device_files'] = devs
    exts = set(res.get('exts') or {})
    mods = set()
    if exts & EEG_EXT or 'eeg' in (res.get('bids_dirs') or []) or any(_f(s.get('EEGChannelCount')) for s in sc):
        mods.add('EEG')
    if exts & MRI_EXT or {'anat', 'func'} & set(res.get('bids_dirs') or []):
        mods.add('MRI')
    if 'physio' in (res.get('bids_dirs') or []):
        mods.add('physio')
    if 'motion' in (res.get('bids_dirs') or []) or any(_f(s.get('ACCELChannelCount')) for s in sc):
        mods.add('motion/IMU')
    out['modalities_files'] = sorted(mods)
    out['formats'] = sorted({r['format'] for r in res.get('recordings', [])})
    out['n_errors'] = len([r for r in res.get('recordings', []) if r.get('error')]) + len(res.get('errors') or [])
    return out


# ------------------------------------------------------------------ text extraction for stated values
NUM_WORD = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
            'eleven': 11, 'twelve': 12, 'fifteen': 15, 'twenty': 20, 'thirty': 30, 'forty': 40, 'fifty': 50}
PART_RX = re.compile(r'(?i)\b(?:n\s*=\s*)?(\d{1,4}|' + '|'.join(NUM_WORD) + r')\s+(?:healthy\s+|right[- ]handed\s+|young\s+|older\s+|adult\s+|typically[- ]developing\s+|human\s+|male\s+|female\s+|native\s+\w+\s+){0,3}'
                     r'(participants|subjects|volunteers|adults|children|infants|individuals|patients|students|dyads|pairs|couples|'
                     r'people|persons|neonates|newborns|toddlers|healthy controls|users)\b')


def stated_participants(text):
    """(n, phrase) from free text; dyads/pairs are doubled. Largest plausible mention wins."""
    best = None
    for m in PART_RX.finditer(text or ''):
        v = m.group(1).lower()
        n = NUM_WORD.get(v) if v in NUM_WORD else int(v)
        if not n or n > 1500:
            continue
        unit = m.group(2).lower()
        if unit in ('dyads', 'pairs', 'couples'):
            n *= 2
        if best is None or n > best[0]:
            best = (n, m.group(0)[:60])
    return best


FS_TXT = re.compile(r'(?i)(\d{1,3}(?:\.\d+)?)\s?hz')


def stated_fs(text):
    for m in oc.HZ_TXT.finditer(text or ''):
        v = _f(m.group(1) or m.group(2))
        if v and 1.0 <= v <= 1000:
            return v
    return None


# ------------------------------------------------------------------ commands
def load_ledger(ledger_dir):
    led = {}
    for fn in os.listdir(ledger_dir):
        if fn.endswith('.result.json'):
            try:
                d = json.load(open(os.path.join(ledger_dir, fn)))
                led[norm_cid(d.get('cid'))] = d
            except Exception:  # noqa: BLE001
                pass
    return led


def guess_dir(data_dir, cid, group):
    c = norm_cid(cid)
    src, _, ident = c.partition(':')
    cands = [os.path.join(data_dir, src, ident), os.path.join(data_dir, src, oc.safe_cid(ident)),
             os.path.join(data_dir, oc.safe_cid(c)), os.path.join(data_dir, group or src, oc.safe_cid(ident)),
             os.path.join(data_dir, src, ident.replace('/', '_')), os.path.join(data_dir, src, ident.split('/')[-1])]
    for p in cands:
        if os.path.isdir(p):
            return p
    return None


def cmd_targets(argv):
    verified, ledger_dir, data_dir, out = argv[:4]
    led = load_ledger(ledger_dir)
    rows = [r for r in csv.DictReader(open(verified), delimiter='\t') if r.get('class') == 'VERIFIED_TS']
    n_res = 0
    with open(out + '.tmp', 'w') as f:
        for r in rows:
            L = led.get(norm_cid(r['cid']))
            d = L.get('target_dir') if L else None
            how = 'ledger' if d and os.path.isdir(d) else ''
            if not how:
                d = guess_dir(data_dir, r['cid'], r.get('group'))
                how = 'guess' if d else 'missing'
            n_res += bool(d)
            f.write(json.dumps({**r, 'target_dir': d, 'target_how': how, 'ledger_bytes': (L or {}).get('bytes'),
                                'ledger_ok': (L or {}).get('ok'), 'ledger_n_files': (L or {}).get('n_files'),
                                'ledger_verified_files': (L or {}).get('verified_files'),
                                'ledger_failed': len((L or {}).get('failed') or [])}) + '\n')
    os.replace(out + '.tmp', out)
    print(f'targets: {len(rows)} VERIFIED_TS rows, {n_res} with a data directory -> {out}')


def shard_assign(rows, n):
    """Greedy longest-processing-time assignment by bytes; deterministic."""
    loads = [0] * n
    out = {}
    for r in sorted(rows, key=lambda r: (-(int(r.get('ledger_bytes') or r.get('size_bytes') or 0)), r['cid'])):
        i = min(range(n), key=lambda k: (loads[k], k))
        out[r['cid']] = i
        loads[i] += int(r.get('ledger_bytes') or r.get('size_bytes') or 0) + 50_000_000
    return out


def cmd_measure(argv):
    targets, outdir = argv[:2]
    shard = None
    redo = '--redo' in argv
    only = [argv[i + 1] for i, a in enumerate(argv) if a == '--cid']
    if '--shard' in argv:
        i, n = argv[argv.index('--shard') + 1].split('/')
        shard = (int(i), int(n))
    rows = [json.loads(ln) for ln in open(targets)]
    if only:
        rows = [r for r in rows if r['cid'] in only]
    if shard:
        asg = shard_assign(rows, shard[1])
        rows = [r for r in rows if asg[r['cid']] == shard[0]]
    os.makedirs(os.path.join(outdir, 'rec'), exist_ok=True)
    for r in rows:
        dst = os.path.join(outdir, 'rec', oc.safe_cid(r['cid']) + '.json')
        if os.path.exists(dst) and not redo:
            try:
                old = json.load(open(dst))
                if old.get('code') == CODE_TAG and old.get('state') == 'measured' and old.get('bytes') is not None:
                    cur = sum(s for _, s, _ in _walk(r['target_dir'])) if r.get('target_dir') and os.path.isdir(r['target_dir']) else None
                    if cur == old.get('bytes'):
                        print('skip', r['cid'], flush=True)
                        continue
            except Exception:  # noqa: BLE001
                pass
        t0 = time.time()
        try:
            res = measure_record(r)
        except Exception as ex:  # noqa: BLE001
            res = {'cid': r['cid'], 'code': CODE_TAG, 'state': 'error', 'error': repr(ex)[:300]}
        json.dump(res, open(dst + '.tmp', 'w'), default=str)
        os.replace(dst + '.tmp', dst)
        print(f"{r['cid']}\t{res.get('state')}\trec={len(res.get('recordings', []))}\t{time.time() - t0:.0f}s", flush=True)


def _http_json(url, timeout=30):
    import urllib.request
    req = urllib.request.Request(url, headers={'User-Agent': 'fnirs-census/1.0 (mailto:bruno.aristimunha@gmail.com)'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def cmd_meta(argv):
    """DataCite related identifiers (paper DOI) + OpenAlex abstract of that paper; cached per cid."""
    targets, cache = argv[:2]
    sleep = float(argv[argv.index('--sleep') + 1]) if '--sleep' in argv else 0.3
    done = {}
    if os.path.exists(cache):
        for ln in open(cache):
            try:
                d = json.loads(ln)
                done[d['cid']] = d
            except Exception:  # noqa: BLE001
                pass
    rows = [json.loads(ln) for ln in open(targets)]
    with open(cache, 'a') as f:
        for r in rows:
            if r['cid'] in done:
                continue
            doi = (r.get('doi') or '').strip().lower()
            m = {'cid': r['cid'], 'doi': doi, 'related': [], 'paper_doi': '', 'abstract': '', 'paper_title': ''}
            if doi:
                try:
                    j = _http_json('https://api.datacite.org/dois/' + doi)
                    att = j['data']['attributes']
                    for rel in att.get('relatedIdentifiers') or []:
                        if rel.get('relatedIdentifierType') == 'DOI':
                            m['related'].append((rel.get('relationType'), rel.get('relatedIdentifier', '').lower()))
                    m['dc_subjects'] = [s.get('subject') for s in att.get('subjects') or []][:15]
                    m['dc_description'] = ' '.join(d.get('description') or '' for d in att.get('descriptions') or [])[:4000]
                except Exception as ex:  # noqa: BLE001
                    m['datacite_error'] = repr(ex)[:120]
                time.sleep(sleep)
            pref = ('IsSupplementTo', 'IsReferencedBy', 'IsCitedBy', 'IsDescribedBy', 'IsDocumentedBy', 'References', 'Cites')
            cands = [d for t in pref for (rt, d) in m['related'] if rt == t and not re.search(r'zenodo|figshare|osf|dryad|17632|dataverse|datacite', d)]
            if cands:
                m['paper_doi'] = re.sub(r'^https?://(dx\.)?doi\.org/', '', cands[0])
                m['paper_doi_src'] = 'DataCite relatedIdentifiers'
            if m['paper_doi']:
                try:
                    w = _http_json('https://api.openalex.org/works/doi:' + m['paper_doi'])
                    inv = w.get('abstract_inverted_index') or {}
                    pos = sorted((p, word) for word, ps in inv.items() for p in ps)
                    m['abstract'] = ' '.join(wd for _, wd in pos)[:5000]
                    m['paper_title'] = w.get('title') or ''
                except Exception as ex:  # noqa: BLE001
                    m['openalex_error'] = repr(ex)[:120]
                time.sleep(sleep)
            f.write(json.dumps(m) + '\n')
            f.flush()
    if '--title-search' in argv:
        title_search(rows, cache, sleep)
    print('meta cache', cache)


def _norm_title(x):
    return re.sub(r'[^a-z0-9 ]+', ' ', (x or '').lower()).split()


def title_match(a, b):
    """Token-sequence similarity of two titles (0..1)."""
    import difflib
    ta, tb = _norm_title(a), _norm_title(b)
    if not ta or not tb:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb).ratio()


def title_search(rows, cache, sleep=0.3):
    """For cached rows without a paper DOI: OpenAlex title search; accept a non-dataset work whose title matches >= 0.9
    (dataset titles often repeat the article title, sometimes with a 'Data for' / 'Dataset:' prefix)."""
    import urllib.parse
    meta = {}
    for ln in open(cache):
        try:
            d = json.loads(ln)
            meta[d['cid']] = d
        except Exception:  # noqa: BLE001
            pass
    titles = {r['cid']: r.get('title') or '' for r in rows}
    for cid, m in meta.items():
        if m.get('paper_doi') or m.get('title_search_done'):
            continue
        t = re.sub(r'(?i)^(data(set)?\s+(for|from|of)\s*:?|dataset\s*:|supplementary (data|material) (for|of)\s*:?)\s*', '', titles.get(cid, ''))[:200]
        m['title_search_done'] = True
        if len(_norm_title(t)) < 5:
            continue
        try:
            j = _http_json('https://api.openalex.org/works?per-page=5&search=' + urllib.parse.quote(t))
        except Exception as ex:  # noqa: BLE001
            m['title_search_error'] = repr(ex)[:120]
            continue
        time.sleep(sleep)
        for w in j.get('results') or []:
            if (w.get('type') or '') in ('dataset', 'other', 'paratext') or not w.get('doi'):
                continue
            dd = w['doi'].lower().replace('https://doi.org/', '')
            if re.search(r'zenodo|figshare|osf\.io|dryad|17632|dataverse|\.v\d+$', dd) or dd == (m.get('doi') or ''):
                continue
            sim = title_match(t, w.get('title') or '')
            if sim >= 0.9:
                m.update({'paper_doi': dd, 'paper_doi_src': f'openalex title match {sim:.2f}', 'paper_title': w.get('title') or ''})
                inv = w.get('abstract_inverted_index') or {}
                pos = sorted((p_, word) for word, ps in inv.items() for p_ in ps)
                m['abstract'] = ' '.join(wd for _, wd in pos)[:5000]
                break
    with open(cache + '.tmp', 'w') as f:
        for m in meta.values():
            f.write(json.dumps(m) + '\n')
    os.replace(cache + '.tmp', cache)


def cmd_probe(argv):
    """Debug: run every parser on local files and print the results."""
    for p in argv:
        e = oc.ext_of(p)
        try:
            if e == 'snirf':
                r = parse_snirf(p)
            elif e == 'nirs':
                r = parse_homer_nirs(p)
            elif e == 'json':
                r = parse_nirs_json(open(p, errors='replace').read())
            elif e == 'hdr':
                r = parse_nirx_hdr(open(p, errors='replace').read())
            else:
                r = oc.inspect_file(p, os.path.basename(p), os.path.getsize(p))
        except Exception as ex:  # noqa: BLE001
            r = {'error': repr(ex)}
        print(p, json.dumps(r, default=str)[:3000])


if __name__ == '__main__':
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'probe':
        cmd_probe(sys.argv[2:])
        sys.exit(0)
    if cmd == 'targets':
        cmd_targets(sys.argv[2:])
    elif cmd == 'measure':
        cmd_measure(sys.argv[2:])
    elif cmd == 'meta':
        cmd_meta(sys.argv[2:])
    elif cmd == 'meta2':
        import census_meta
        census_meta.cmd_meta2(sys.argv[2:])
    elif cmd == 'build':
        import census_build
        census_build.cmd_build(sys.argv[2:])
    else:
        print(__doc__)
        sys.exit(2)
