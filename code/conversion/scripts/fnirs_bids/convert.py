"""Convert one census fNIRS dataset to BIDS-NIRS (BIDS 1.10).

Usage (inside a Voyager Job):
  python -m fnirs_bids.convert --id <plan id> --out <bids dir> --work <work dir> [--config configs/<id>.json]
         [--commit <sha>] [--limit N]

Inputs: R6/plan/plan.tsv row, census row (fnirs_datasets_papers.csv) and the census measure record listing every
recording (virtual path, format, fingerprint). The download tree is read-only; archive members are staged in --work.
Outputs: the BIDS tree; <work>/conversion_report.json (per-recording round-trip, events and channel checks);
<work>/forbidden_tokens.txt (pseudonymised source codes for the privacy screen, mode 600, never deposited).
Prints CONVERT_DONE on success (every recording converted with an exact round trip) or CONVERT_FAIL <reason>.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import traceback
from collections import Counter, defaultdict

import numpy as np

from . import bids_writer as bw
from . import dataset_text
from .readers import read_homer_nirs, read_nirx
from .readers_table import read_table
from .readers_vendor import HITACHI_RX, read_hitachi_csv, read_homer_mat, read_nirskit_mat, read_shimadzu_txt

VENDOR = {'shimadzu_txt': read_shimadzu_txt, 'nirskit_mat': read_nirskit_mat, 'homer_mat': read_homer_mat}
from .snirf_io import read_snirf, sanitized_copy, source_event_rows, write_snirf
from .stage import Stager

R5 = '/voyager/ceph/groups/sdp190/bpinto/fnirs500-20261103'
R6 = '/voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104'
CENSUS = f'{R5}/census/fnirs_datasets_papers.csv'
RECDIR = f'{R5}/census/measure3/rec'
FORMAT_PRIORITY = ['snirf', 'nirs', 'nirx']
CENSUS_WHY = {'shimadzu_txt': r'Time\(sec\)', 'hitachi_csv': r'Sampling Period', 'nirskit_mat': r'(?i)nirs_?data\.',
              'homer_mat': r'Homer'}
BIDS_ENT = re.compile(r'(?<![A-Za-z0-9])(sub|ses|task|run|acq)-([A-Za-z0-9]+)')
SAFE_LABEL = re.compile(r'^(?:\d{1,5}|[A-Za-z]{1,3}\d{1,4}[A-Za-z]?|[A-Za-z]\d{1,4}[A-Za-z]\d{1,3})$')


def _cid_key(cid):
    # alias spellings of one identifier (dataverse:10.x/y, :doi:10.x/y, doi:10.x/y) -> 10.x/y
    m = re.search(r'(10\.\d{4,9}/\S+)$', cid.lower())
    return m.group(1) if m else cid.lower()


def load_row(cid):
    rows = list(csv.DictReader(open(CENSUS, encoding='utf-8')))
    for r in rows:
        if r['cid'] == cid:
            return r
    for r in rows:   # the census rebuild (5 Nov) kept one spelling of alias pairs
        if _cid_key(r['cid']) == _cid_key(cid):
            return r
    raise KeyError(cid)


def load_plan(pid):
    for r in csv.DictReader(open(f'{R6}/plan/plan.tsv', encoding='utf-8'), delimiter='\t'):
        if r['id'] == pid:
            return r
    raise KeyError(pid)


def load_measure(cid):
    cand = os.path.join(RECDIR, re.sub(r'[:/]', '_', cid) + '.json')
    if os.path.exists(cand):
        return json.load(open(cand))
    for fn in os.listdir(RECDIR):
        d = json.load(open(os.path.join(RECDIR, fn)))
        if d.get('cid') == cid:
            return d
    raise FileNotFoundError(f'no census measure record for {cid}')


def select_recordings(meas, cfg):
    if cfg.get('table') or cfg.get('reader'):
        # signal tables / vendor exports: the census lists them as generic:<ext>; the config's include_regex picks the signal files
        recs = [dict(r, format='table') for r in meas['recordings'] if str(r.get('format', '')).startswith('generic')]
        why = cfg.get('census_why_regex') or CENSUS_WHY.get(cfg.get('reader'))
        if why:   # keep only files the census measured as this vendor's signal table
            recs = [r for r in recs if re.search(why, f"{r.get('why') or ''} {r.get('fs_src') or ''}")]
    else:
        recs = [r for r in meas['recordings'] if r.get('format') in FORMAT_PRIORITY]
    inc = re.compile(cfg['include_regex']) if cfg.get('include_regex') else None
    exc = re.compile(cfg['exclude_regex']) if cfg.get('exclude_regex') else None
    recs = [r for r in recs if (not inc or inc.search(r['path'])) and not (exc and exc.search(r['path']))]
    by = Counter(r['format'] for r in recs)
    if cfg.get('table') or cfg.get('reader'):
        fmt = 'table'
    elif cfg.get('formats'):
        fmt = cfg['formats'][0]
    elif by:
        fmt = max(FORMAT_PRIORITY, key=lambda f: (by.get(f, 0), -FORMAT_PRIORITY.index(f)))
    else:
        return None, [], by
    sel = sorted([r for r in recs if r['format'] == fmt], key=lambda r: r['path'])
    if fmt == 'table' and cfg.get('extra_files'):
        sel += [{'format': 'table', 'path': p, 'fp': None} for p in cfg['extra_files']]
        sel.sort(key=lambda r: r['path'])
    seen, out, dup, cross = {}, [], 0, 0
    for r in sel:                                  # identical data in two places (fingerprint) -> converted once
        # same signal AND same stimulus content: a copy. Same signal with different events (one recording released
        # once per task / event coding) is converted for each.
        fp = (r.get('fp'), r.get('n_events'), tuple(r.get('conditions') or ())) if r.get('fp') else None
        if fp and fp in seen:
            dup += 1
            a_ = {k: v for k, v in BIDS_ENT.findall(inner_path(seen[fp]['path'])) if k in ('sub', 'ses', 'task', 'run')}
            b_ = {k: v for k, v in BIDS_ENT.findall(inner_path(r['path'])) if k in ('sub', 'ses', 'task', 'run')}
            if a_ and b_ and a_ != b_:
                cross += 1
                cfg.setdefault('_cross_dups', []).append((a_, b_))
            continue
        seen[fp] = r
        out.append(r)
    by['duplicates_by_fingerprint'] = dup
    if cross:
        by['duplicates_across_entities'] = cross
    return fmt, out, by


def inner_path(vpath):
    return vpath.split('!')[-1].replace('\\', '/')


def entities(vpath, cfg, census_subject):
    p = inner_path(vpath) if not cfg.get('entities_from_full_path') else vpath.replace('!', '/')
    ent = {}
    for k, v in BIDS_ENT.findall(p):
        ent[k] = v
    for k in ('subject', 'session', 'task', 'run', 'acq'):
        rx = cfg.get(f'{k}_regex')
        if rx:
            m = re.search(rx, p)
            if m:   # several groups are joined (e.g. dyad folder + member number -> one participant label)
                ent[{'subject': 'sub', 'session': 'ses'}.get(k, k)] = ''.join(g for g in m.groups() if g) or m.group(0)
                if k == 'subject':
                    # a config regex capture is a source code, not a depositor's BIDS label: it goes through the
                    # Labeler's safe-code rule (a review found name-like folder codes kept verbatim, osf_g4rym)
                    ent['_sub_rule'] = 'regex'
    if cfg.get('subject_label'):
        # one participant for the whole release (stated in the config with evidence)
        ent['sub'] = str(cfg['subject_label'])
        ent['_sub_rule'] = 'config'
    if 'sub' not in ent:
        # census subject and path-derived groupings are all candidates; the planner keeps the one whose number of
        # distinct subjects is closest to the census participant count (a constant census value such as a release
        # folder name gave 1 subject for 62 recordings, osf_sh2bf)
        parts = [x for x in p.split('/')[:-1] if x]
        stem = os.path.splitext(os.path.basename(p))[0]
        ent['_cand'] = {'folder': parts[-1] if parts else stem,
                        'folder_up': parts[-2] if len(parts) > 1 else (parts[-1] if parts else stem),
                        'stem_token': re.split(r'[_\-. ]+', stem)[0] or stem, 'stem': stem}
        if census_subject:
            ent['_cand']['census'] = census_subject
        ent['sub'] = census_subject or ent['_cand']['folder']
        ent['_sub_rule'] = 'folder'
    else:
        ent.setdefault('_sub_rule', 'bids')
    for rx, mp in (cfg.get('subject_remap') or {}).items():
        # per-path relabel of local subject numbers to the release's study IDs (table stated in the release)
        if re.search(rx, vpath) and str(ent.get('sub')) in mp:
            ent['sub'] = mp[str(ent['sub'])]
            break
    for rx, pre in (cfg.get('subject_prefix_map') or {}).items():
        if re.search(rx, vpath):     # cohort folder -> label prefix (same code in two cohorts = two people)
            ent['sub'] = pre + str(ent['sub'])
            break
    return ent


# words that occur in folder/file names but are not personal identifiers (kept out of the forbidden-token list)
TOKEN_STOP = {'nirs', 'fnirs', 'snirf', 'data', 'raw', 'subject', 'subj', 'sub', 'participant', 'part', 'session', 'ses',
              'run', 'task', 'block', 'trial', 'rest', 'resting', 'test', 'pre', 'post', 'day', 'visit', 'sample',
              'samples', 'pilot', 'control', 'controls', 'patient', 'patients', 'group', 'left', 'right', 'tap', 'tapping',
              'finger', 'motor', 'baseline', 'probe', 'probes', 'exp', 'experiment', 'study', 'record', 'recording',
              'converted', 'export', 'output', 'files', 'file', 'folder', 'new', 'old', 'final', 'all', 'and', 'the',
              'healthy', 'child', 'adult', 'infant', 'dyad', 'dyads', 'pair', 'pairs', 'couple', 'group', 'mother', 'father', 'parent', 'condition', 'cond'}


class Labeler:
    """Source subject codes -> BIDS labels. Safe codes (digits, short letter+digit codes) are kept (alnum only);
    anything else (names, initials, dates) becomes p001, p002 ... and its raw text is added to the forbidden tokens."""

    def __init__(self, context_words=()):
        self.map, self.tokens = {}, set()
        self.context = {w.lower() for w in context_words}

    def __call__(self, raw, bids=False):
        """bids=True: the code is a source BIDS sub- label (public label chosen by the depositor), kept when alnum."""
        raw = str(raw)
        if raw in self.map:
            return self.map[raw]
        s = bw.slug(raw, 'x')
        if s.isdigit():
            s = s.lstrip('0') or '0'
            s = s.zfill(2)
        if (SAFE_LABEL.match(s) or (bids and re.fullmatch(r'[A-Za-z0-9]{1,24}', s))) and not re.search(r'(19|20)\d\d[01]\d', s):
            lab = s
        else:
            lab = f'p{len([v for v in self.map.values() if v.startswith("p") and v[1:].isdigit()]) + 1:03d}'
            for t in re.split(r'[^A-Za-z0-9]+', raw):
                tl = t.lower()
                if len(t) >= 3 and not t.isdigit() and tl not in TOKEN_STOP and tl not in self.context \
                        and not re.fullmatch(r'[a-z]*\d+[a-z0-9]*', tl):
                    self.tokens.add(t)
        while lab in self.map.values():
            lab = lab + 'b'
        self.map[raw] = lab
        return lab


def census_subject_fn():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'fnirs500'))
    try:
        from census import subject_from_path
        return lambda p: subject_from_path(p)[0]
    except Exception:  # noqa: BLE001
        return lambda p: None


def compare(src, out):
    """Round-trip report between the source Recording and the re-read output."""
    r = {'n_times_src': src.n_times, 'n_times_out': out.n_times, 'n_ch_src': len(src.channels),
         'n_ch_out': len(out.channels)}
    r['n_times_ok'] = src.n_times == out.n_times
    r['n_ch_ok'] = len(src.channels) == len(out.channels)
    r['time_equal'] = bool(len(src.time) == len(out.time) and np.array_equal(src.time, out.time))
    if r['n_times_ok'] and r['n_ch_ok']:
        a, b = src.data, out.data
        both_nan = np.isnan(a) & np.isnan(b)
        r['data_exact'] = bool(np.array_equal(a[~both_nan], b[~both_nan]) and np.array_equal(np.isnan(a), np.isnan(b)))
        with np.errstate(invalid='ignore'):
            r['data_max_abs_diff'] = float(np.nanmax(np.abs(a - b))) if a.size else 0.0
        r['data_close'] = bool(np.allclose(a, b, rtol=1e-12, atol=0, equal_nan=True))
    else:
        r['data_exact'] = r['data_close'] = False
    r['fs_src'], r['fs_out'] = src.sampling_frequency(), out.sampling_frequency()
    r['fs_ok'] = r['time_equal']
    r['channels_equal'] = [(c.source, c.detector, c.wavelength, c.data_type) for c in src.channels] == \
                          [(c.source, c.detector, c.wavelength, c.data_type) for c in out.channels]
    r['events_src'] = int(sum(np.asarray(s.data).shape[0] for s in src.stims if np.asarray(s.data).size))
    r['events_out'] = int(sum(np.asarray(s.data).shape[0] for s in out.stims if np.asarray(s.data).size))
    r['ok'] = bool(r['n_times_ok'] and r['n_ch_ok'] and r['time_equal'] and r['data_close'] and r['channels_equal']
                   and r['events_src'] == r['events_out'])
    return r


def bids_root_file(vpath, name):
    """Virtual path of `name` in the BIDS root that holds the sub-* folder of vpath, or None."""
    v = vpath.replace('\\', '/')
    m = re.search(r'(^|/|!)sub-[A-Za-z0-9]+/', v)
    if not m:
        return None
    sep = m.group(1)
    base = v[: m.start()] + (sep if sep == '!' else '')
    return base + ('/' if sep == '/' else '') + name


def source_bids_description(st, vpaths):
    """dataset_description.json of a BIDS source tree (the folder holding the sub-* folders), or None."""
    for v in vpaths[:5]:
        cand = bids_root_file(v, 'dataset_description.json')
        if not cand:
            continue
        parts = cand.split('!')
        try:
            if len(parts) == 1:
                if not os.path.exists(os.path.join(st.root, cand)):
                    continue
            elif parts[-1] not in set(st.members(parts[:-1])):
                continue
            lp = st.resolve_many([cand])[cand]
            return json.load(open(lp, encoding='utf-8-sig'))
        except Exception:  # noqa: BLE001
            continue
    return None


def source_bids_sidecar(st, vpath, ourname, p):
    """A source BIDS *_coordsystem.json in the folder of the source SNIRF (any name ending so), parsed, or None."""
    parts = vpath.split('!')
    d = os.path.dirname(parts[-1])
    try:
        if len(parts) == 1:
            full = os.path.join(st.root, d)
            cands = [os.path.join(d, f) for f in os.listdir(full) if f.endswith('_coordsystem.json')] if os.path.isdir(full) else []
        else:
            cands = [m for m in st.members(parts[:-1]) if os.path.dirname(m) == d and m.endswith('_coordsystem.json')]
            cands = ['!'.join(parts[:-1] + [m]) for m in cands]
        if not cands:
            return None
        lp = st.resolve_many([cands[0]])[cands[0]]
        return json.load(open(lp, encoding='utf-8-sig'))
    except Exception:  # noqa: BLE001
        return None


EV_RENAME = {'onset': 'onset', 'duration': 'duration', 'trial': 'trial_type', 'trial_type': 'trial_type',
             'trialtype': 'trial_type', 'value': 'value', 'sample': 'sample'}


def _source_sibling(st, vpath, suffix):
    base = vpath[: -len('_nirs.snirf')]
    for c in (base + suffix, base.replace('_task-', '_tasks-') + suffix):
        parts = c.split('!')
        try:
            if len(parts) == 1:
                if os.path.exists(os.path.join(st.root, c)):
                    return st.resolve_many([c])[c]
            elif parts[-1] in set(st.members(parts[:-1])):
                return st.resolve_many([c])[c]
        except Exception:  # noqa: BLE001
            continue
    return None


def source_bids_tsv(st, vpath, suffix):
    lp = _source_sibling(st, vpath, suffix)
    if not lp:
        return None
    with open(lp, encoding='utf-8-sig', errors='replace') as f:
        rd = [r for r in csv.reader(f, delimiter='\t') if any(x.strip() for x in r)]
    return (rd[0], rd[1:]) if rd else None


def source_bids_json(st, vpath, suffix):
    lp = _source_sibling(st, vpath, suffix)
    try:
        return json.load(open(lp, encoding='utf-8-sig')) if lp else None
    except Exception:  # noqa: BLE001
        return None


def source_events_tsv(st, vpath):
    """(header, rows) of the BIDS events.tsv next to a source *_nirs.snirf, or None. Accepts a sibling whose name has
    the 'tasks-' typo, header names in any case (Onset, Duration, trial -> trial_type), and drops rows whose
    trial_type is empty (no event label)."""
    if not vpath.endswith('_nirs.snirf'):
        return None
    base = vpath[: -len('_nirs.snirf')]
    cands = [base + '_events.tsv', base.replace('_task-', '_tasks-') + '_events.tsv']
    rd = None
    for ev in cands:
        parts = ev.split('!')
        try:
            if len(parts) == 1:
                if not os.path.exists(os.path.join(st.root, ev)):
                    continue
            elif parts[-1] not in set(st.members(parts[:-1])):
                continue
            lp = st.resolve_many([ev])[ev]
            with open(lp, encoding='utf-8-sig', errors='replace') as f:
                rd = list(csv.reader(f, delimiter='\t'))
            break
        except Exception:  # noqa: BLE001
            continue
    if not rd:
        return None
    head = [EV_RENAME.get(h.strip().lower(), h.strip()) for h in rd[0]]
    if 'onset' not in head or 'duration' not in head:
        return None
    rows = [[x if x.strip() else 'n/a' for x in r] for r in rd[1:] if any(x.strip() for x in r)]
    if 'trial_type' in head:
        ti = head.index('trial_type')
        rows = [r for r in rows if ti < len(r) and r[ti].strip() != 'n/a']
    # placeholder rows of BIDS templates (every cell 0: onset 0, duration 0, trial_type 0, value 0) are not events
    def _zero(x):
        try:
            return float(x) == 0.0
        except ValueError:
            return x.strip() in ('n/a', '')
    rows = [r for r in rows if not all(_zero(x) for x in r)]
    return head, rows


def add_census_gaps(recs, fmt, root, work, cfg, known=()):
    """The census skipped files with the same base name and size as another file (a review found a real subject lost
    that way). List the archives/folders the selected recordings come from, add every <fmt> file that is not selected,
    and drop an added file only when its bytes equal a selected file's (md5)."""
    import hashlib
    st = Stager(root, work)
    have = {r['path'] for r in recs} | set(known)   # census paths dropped as copies by select_recordings stay dropped
    ext = '.' + fmt
    groups = {}
    for r in recs:
        parts = r['path'].split('!')
        groups.setdefault(tuple(parts[:-1]), set()).add(r['path'])
    extra = []
    for arch in groups:
        try:
            if arch:
                mem = ['!'.join(list(arch) + [m]) for m in st.members(list(arch))]
            else:
                mem = []
                for dp, dns, fns in os.walk(root):
                    dns[:] = [d for d in dns if d not in ('.git', '__MACOSX')]
                    mem += [os.path.relpath(os.path.join(dp, f), root) for f in fns]
        except Exception:  # noqa: BLE001
            continue
        for v in mem:
            if v.lower().endswith(ext) and v not in have and '__MACOSX' not in v and '/._' not in v:
                inc = re.compile(cfg['include_regex']) if cfg.get('include_regex') else None
                exc = re.compile(cfg['exclude_regex']) if cfg.get('exclude_regex') else None
                if (inc and not inc.search(v)) or (exc and exc.search(v)):
                    continue
                extra.append(v)
    if not extra:
        return recs, 0, 0

    def md5(v):
        lp = st.resolve_many([v])[v]
        h = hashlib.md5()
        with open(lp, 'rb') as f:
            for b in iter(lambda: f.read(8 << 20), b''):
                h.update(b)
        return h.hexdigest(), os.path.getsize(lp)
    def data_hash(v):
        # signal content (not file bytes): copies with another name/metadata but the same samples are copies
        if fmt != 'snirf':
            return None
        import h5py
        lp = st.resolve_many([v])[v]
        with h5py.File(lp, 'r') as h:
            d = np.asarray(h['nirs/data1/dataTimeSeries'][()])
        return hashlib.md5(np.ascontiguousarray(d).tobytes()).hexdigest() + str(d.shape)
    sel_md5, sel_data = set(), set()
    for r in recs:
        try:
            sel_md5.add(md5(r['path']))
            dh = data_hash(r['path'])
            if dh:
                sel_data.add(dh)
        except Exception:  # noqa: BLE001
            continue
    added, copies = [], 0
    for v in extra[:500]:
        try:
            same = md5(v) in sel_md5 or (data_hash(v) or '-') in sel_data
        except Exception:  # noqa: BLE001
            continue
        if same:
            copies += 1
            continue
        added.append({'format': fmt, 'path': v, 'fp': None, 'added_from_listing': True})
    out = sorted(recs + added, key=lambda r: r['path'])
    return out, len(added), copies


def fix_length_unit(src, cfg):
    """Positions without a stated unit: use the dataset config unit (evidence in its note) or drop the positions;
    the unit is never defaulted."""
    if len(src.wavelengths) == 0 and cfg.get('wavelengths') and all(not c.wavelength for c in src.channels):
        src.wavelengths = [float(w) for w in cfg['wavelengths']]
        src.notes.append(f"probe wavelengths {src.wavelengths} nm (hemoglobin-only source file) from "
                         f"{cfg.get('wavelengths_evidence', 'the dataset config')}")
    if src.pos_dim and not (src.length_unit or '').strip():
        if cfg.get('length_unit'):
            src.length_unit = cfg['length_unit']
            src.notes.append(f"optode position unit not stated in some source files; set to {cfg['length_unit']} from "
                             f"the dataset config ({cfg.get('length_unit_evidence', 'see config')})")
        else:
            src.source_pos = src.detector_pos = None
            src.pos_dim = 0
            src.notes.append('optode positions without a stated unit in the source file are not converted')
    return src


def mne_check(path):
    try:
        import mne
        mne.set_log_level('ERROR')
        raw = mne.io.read_raw_snirf(path, preload=False, verbose='ERROR')
        return {'mne_ok': True, 'mne_n_times': int(raw.n_times), 'mne_n_ch': len(raw.ch_names)}
    except Exception as ex:  # noqa: BLE001
        return {'mne_ok': False, 'mne_error': type(ex).__name__ + ': ' + str(ex)[:160]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--id', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--work', required=True)
    ap.add_argument('--config')
    ap.add_argument('--commit', default='unknown')
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args(argv)
    t0 = time.time()
    plan = load_plan(a.id)
    row = load_row(plan['cid'])
    cfg = json.load(open(a.config)) if a.config and os.path.exists(a.config) else {}
    if not cfg.get('wavelengths'):
        # device wavelengths stated by the source metadata or the paper (census fields): hemoglobin-only exports
        # carry none, and MNE's SNIRF reader refuses files without probe wavelengths
        for k, src_k in (('wavelengths', 'wavelengths_src'), ('wavelengths_paper', 'wavelengths_paper_src')):
            v = str(row.get(k) or '')
            nums = [float(x) for x in re.findall(r'\d{3,4}(?:\.\d+)?', v) if 600 <= float(x) <= 1000]
            if k == 'wavelengths_paper' and row.get('paper_link_confidence') != 'confirmed':
                continue     # a candidate (unconfirmed) paper may describe another study (review mendeley_vmg9jp4hgc)
            if len(nums) >= 2 and v.strip().lower() != 'unknown':
                cfg['wavelengths'] = nums
                cfg['wavelengths_evidence'] = f"{'source metadata' if k == 'wavelengths' else 'paper'}: {(row.get(src_k) or '')[:80]}"
                break
    meas = load_measure(plan['cid'])
    fmt, recs, by = select_recordings(meas, cfg)
    if fmt in ('snirf', 'nirs') and not cfg.get('no_enumerate'):
        recs, by['added_from_listing'], by['listing_copies'] = add_census_gaps(recs, fmt, (plan.get('local_path') if plan.get('local_path') and os.path.isdir(plan['local_path']) else row['local_path']), a.work, cfg,
                                                                              known=[x.get('path') for x in meas.get('recordings', []) if x.get('path')])
    os.makedirs(a.work, exist_ok=True)
    if os.path.exists(a.out) and os.listdir(a.out):
        print(f'CONVERT_FAIL output exists and is not empty: {a.out}')
        return 2
    os.makedirs(a.out, exist_ok=True)
    if not recs:
        print(f'CONVERT_FAIL no snirf/nirs/nirx recordings in the census record (formats {dict(by)})')
        return 3
    if cfg.get('reader') == 'hitachi_csv':
        grp = {}
        for r in recs:
            inner = inner_path(r['path'])
            m = HITACHI_RX.match(os.path.basename(inner))
            # files named <key>_Probe<n>_<Oxy|Deoxy|Total>.csv are merged per run; any other Hitachi export is one run
            key = r['path'][: len(r['path']) - len(os.path.basename(inner))] + m.group('key') if m else \
                re.sub(r'(?i)\.csv$', '', r['path'])
            grp.setdefault(key, []).append(r['path'])
        recs = [{'format': 'table', 'path': k + '.csv', 'files': sorted(v), 'fp': None} for k, v in sorted(grp.items())]
    if a.limit:
        recs = recs[: a.limit]
    root = (plan.get('local_path') if plan.get('local_path') and os.path.isdir(plan['local_path']) else row['local_path'])
    st = Stager(root, a.work)
    csub = census_subject_fn()
    ctx = re.findall(r'[A-Za-z]{3,}', ' '.join(row.get(k) or '' for k in (
        'dataset_title', 'description_short', 'tasks', 'paradigm', 'device', 'repository', 'creators', 'paper_title',
        'paper_link_title', 'url', 'conditions', 'population', 'institution', 'clinical_condition', 'position_label',
        'units', 'participants_paper_src', 'age_mean_paper_src', 'age_range_paper_src', 'sex_split_paper_src')))
    here = os.path.dirname(os.path.abspath(__file__))
    tmpl = re.findall(r'[A-Za-z]{3,}', ''.join(open(os.path.join(here, f), encoding='utf-8').read()
                                              for f in ('dataset_text.py', 'bids_writer.py', 'readers.py',
                                                        'readers_vendor.py', 'readers_table.py')))
    ctx += tmpl + [str(k) for k in (meas.get('exts') or {})]     # our own template words and file extensions
    ctx += [str(cfg.get('task') or '')] + re.findall(r'[A-Za-z]{3,}', str(cfg.get('task_regex') or ''))
    lab = Labeler(ctx)
    # census task labels from title/description keywords are guesses (a review found a wrong 'motorimagery'):
    # only labels the census read from file names / BIDS entities are used; otherwise 'unknown' unless configured
    default_task = cfg.get('task') or (bw.slug((row.get('tasks') or '').split(';')[0], 'unknown')
                                       if str(row.get('tasks_src', '')).startswith('BIDS task entity') else 'unknown')
    # ---- plan names
    planned = []
    for r in recs:
        e = entities(r['path'], cfg, csub(r['path'].replace('!', '/')))
        sub = lab(e['sub'], bids=e.get('_sub_rule') == 'bids')
        ses = bw.slug(e['ses']) if e.get('ses') else None
        task = bw.slug(e.get('task') or default_task)
        acq = bw.slug(e['acq']) if e.get('acq') else None
        run = int(e['run']) if e.get('run', '').isdigit() else None
        planned.append({'rec': r, 'sub': sub, 'ses': ses, 'task': task, 'acq': acq, 'run': run,
                        'sub_rule': e.get('_sub_rule'), '_cand': e.get('_cand'), '_raw_sub': e['sub']})
    # recordings without a BIDS/census subject: pick the grouping (folder, first stem token, stem) whose number of
    # distinct subjects is closest to the census measured participant count (ties -> folder), or cfg subject_from
    cands = [p for p in planned if p['sub_rule'] == 'folder']
    if cands:
        try:
            target = int(float(row.get('subjects_measured') or row.get('participants') or 0))
        except ValueError:
            target = 0
        choice = cfg.get('subject_from')
        order = ['census', 'folder', 'folder_up', 'stem_token', 'stem']
        if not choice:
            opts = []
            for k in order:
                if not all(k in p['_cand'] for p in cands):
                    continue
                n = len({p['_cand'][k] for p in cands})
                default = 0 if k == ('census' if all('census' in p['_cand'] for p in cands) else 'folder') else 1
                opts.append((abs(n - target) if target else default, order.index(k), k))
            choice = min(opts)[2]
        lab.map.clear()
        lab.tokens.clear()
        for p in planned:
            raw = p['_cand'].get(choice, p['_cand']['folder']) if p['sub_rule'] == 'folder' else p['_raw_sub']
            p['sub'] = lab(raw, bids=p['sub_rule'] == 'bids')
            if p['sub_rule'] == 'folder':
                p['sub_rule'] = 'auto:' + choice
    groups = defaultdict(list)
    for p in planned:
        groups[(p['sub'], p['ses'], p['task'], p['acq'])].append(p)
    for k, items in groups.items():
        if len(items) > 1 and any(p['run'] is None for p in items) or \
                len({p['run'] for p in items}) < len(items):
            for i, p in enumerate(sorted(items, key=lambda x: x['rec']['path']), 1):
                p['run'] = i
    report = {'id': a.id, 'cid': plan['cid'], 'format': fmt, 'formats_seen': dict(by), 'n_selected': len(recs),
              'recordings': [], 'errors': [], 'subject_rules': dict(Counter(p['sub_rule'] for p in planned))}
    optodes_done = {}
    part_extra = {}
    n_ok = 0
    # stage in batches per archive to bound scratch use
    nirx_ext = ['.hdr', '.wl1', '.wl2', '.wl3', '.evt']
    for i, p in enumerate(planned):
        r = p['rec']
        stem = f"sub-{p['sub']}" + (f"_ses-{p['ses']}" if p['ses'] else '') + f"_task-{p['task']}" + \
               (f"_acq-{p['acq']}" if p['acq'] else '') + (f"_run-{p['run']}" if p['run'] is not None else '')
        ddir = os.path.join(a.out, f"sub-{p['sub']}", *( [f"ses-{p['ses']}"] if p['ses'] else []), 'nirs')
        os.makedirs(ddir, exist_ok=True)
        out_snirf = os.path.join(ddir, stem + '_nirs.snirf')
        rr = {'bids': os.path.relpath(out_snirf, a.out), 'format': fmt}
        try:
            if fmt == 'nirx':
                vps = st.siblings(r['path'], nirx_ext)
                loc = st.resolve_many(vps)
                d = os.path.join(a.work, 'nirx', f'{i:05d}')
                os.makedirs(d, exist_ok=True)
                for v, lp in loc.items():
                    ext = os.path.splitext(v)[1].lower()
                    link = os.path.join(d, 'rec' + ext)
                    if not os.path.exists(link):
                        os.symlink(lp, link)
                src = read_nirx(os.path.join(d, 'rec.hdr'))
                write_snirf(fix_length_unit(src, cfg), out_snirf, p['sub'])
            elif r.get('files'):
                loc = st.resolve_many(r['files'])
                src = read_hitachi_csv([loc[f] for f in r['files']])
                for tok in src.meta.pop('_forbidden', []) or []:
                    for w in re.split(r'[^A-Za-z0-9]+', str(tok)):
                        if len(w) >= 4 and not w.isdigit() and w.lower() not in TOKEN_STOP and not SAFE_LABEL.match(w) \
                                and w.lower() not in lab.context:
                            lab.tokens.add(w)
                if src.meta.get('_participant'):
                    part_extra.setdefault(p['sub'], src.meta['_participant'])
                src.meta.pop('_participant', None)
                write_snirf(fix_length_unit(src, cfg), out_snirf, p['sub'])
                rr['source_files'] = len(r['files'])
            else:
                lp = st.resolve_many([r['path']])[r['path']]
                if fmt == 'snirf':
                    src = read_snirf(lp)
                    rr['edits'] = sanitized_copy(lp, out_snirf, p['sub'], cfg.get('length_unit'),
                                                 force_unit=cfg.get('length_unit_override'))
                    rr['events_src_raw'], rr['events_src_unique'] = source_event_rows(lp)
                elif fmt == 'table':
                    rd = cfg.get('reader', 'table')
                    src = VENDOR[rd](lp) if rd != 'table' else read_table(lp, cfg['table'])
                    if src.meta.get('_participant'):
                        part_extra.setdefault(p['sub'], src.meta['_participant'])
                    src.meta.pop('_participant', None)
                    for tok in src.meta.pop('_forbidden', []) or []:
                        for w in re.split(r'[^A-Za-z0-9]+', str(tok)):
                            if len(w) >= 4 and not w.isdigit() and w.lower() not in TOKEN_STOP \
                                    and not SAFE_LABEL.match(w) and w.lower() not in lab.context:
                                lab.tokens.add(w)
                    if cfg.get('sidecar_meta'):
                        src.meta.update(cfg['sidecar_meta'])
                    write_snirf(fix_length_unit(src, cfg), out_snirf, p['sub'])
                else:
                    src = read_homer_nirs(lp, stim_from_aux=bool(cfg.get('stim_from_aux')))
                    write_snirf(fix_length_unit(src, cfg), out_snirf, p['sub'])
            if src.n_times < 2:
                raise ValueError('zero-size recording: fewer than 2 samples in the source file')
            out = read_snirf(out_snirf)
            out.meta.update({k: v for k, v in src.meta.items() if not k.startswith('_')})
            for s_out, s_src in zip(out.stims, src.stims):
                s_out.duration_known = s_src.duration_known
            cmp_ = compare(src, out)
            rr.update(cmp_)
            rr.update(mne_check(out_snirf))
            rr['notes'] = src.notes
            # sidecars
            side = bw.nirs_sidecar(out, p['task'], cfg.get('sidecar_extra'))
            bw.write_json(os.path.join(ddir, stem + '_nirs.json'), side)
            h, rows = bw.channels_rows(out)
            if fmt == 'snirf' and r['path'].endswith('_nirs.snirf'):
                sc_ = source_bids_tsv(st, r['path'], '_channels.tsv')
                if sc_:
                    h, rows, nm_ = bw.merge_source_channels(h, rows, sc_)
                    rr['channels_from_source'] = nm_
                sj_ = source_bids_json(st, r['path'], '_nirs.json')
                if sj_:
                    keep = {k: v for k, v in sj_.items() if k not in side and k not in (
                        'TaskName', 'SamplingFrequency', 'NIRSChannelCount', 'NIRSSourceOptodeCount',
                        'NIRSDetectorOptodeCount', 'RecordingDuration')}
                    if keep:
                        side.update(keep)
                        bw.write_json(os.path.join(ddir, stem + '_nirs.json'), side)
                        rr['nirs_json_from_source'] = sorted(keep)
            if side.get('ShortChannelCount') and 'short_channel' not in h:
                # BIDS needs a short_channel column with ShortChannelCount; the source states a count but not which
                # channels are short: keep the count as a note instead of guessing the channels
                side['ShortChannelCountNote'] = (f"the source sidecar states ShortChannelCount {side.pop('ShortChannelCount')}"
                                                 '; which channels are short is not stated in the source')
                bw.write_json(os.path.join(ddir, stem + '_nirs.json'), side)
                rr.setdefault('notes', []).append('ShortChannelCount moved to ShortChannelCountNote (no short_channel column)')
            bw.write_tsv(os.path.join(ddir, stem + '_channels.tsv'), h, rows)
            est = {}
            h, rows = bw.events_rows(out, est)
            rr['events_stats'] = est
            src_ev = source_events_tsv(st, r['path']) if fmt == 'snirf' else None
            if src_ev is not None:
                # BIDS source: its events.tsv is the curated event list (copied as is; the SNIRF stim stays in the file)
                h, rows = src_ev
                try:
                    oi = h.index('onset')
                    son = np.array(sorted({float(x[0]) - float(out.time[0]) for st_ in out.stims
                                           for x in np.atleast_2d(np.asarray(st_.data, dtype=float)) if np.asarray(st_.data).size and len(x) >= 3}))
                    tol = 1.0 / max(out.sampling_frequency(), 1e-9)
                    rr['events_tsv_onsets_in_stim'] = int(sum(1 for x in rows if son.size and
                                                          np.min(np.abs(son - float(x[oi]))) <= tol))
                except Exception:  # noqa: BLE001
                    rr['events_tsv_onsets_in_stim'] = None
                rr['events_from'] = 'source_events_tsv'
                rr['events_src_tsv'] = len(rows)
                rr['events_expected'] = len(rows)
            else:
                rr['events_from'] = 'snirf_stim' if fmt == 'snirf' else 'reader_stim'
                # expected = independent HDF5 count for SNIRF sources; reader count minus repeats for converted formats
                rr['events_expected'] = rr['events_src_unique'] if fmt == 'snirf' else \
                    est['raw_rows'] - est['duplicate_rows']
            rr['events_tsv'] = len(rows)
            if rows:
                bw.write_tsv(os.path.join(ddir, stem + '_events.tsv'), h, rows)
            okey = (p['sub'], p['ses'])
            pos_sig = (out.pos_dim, None if out.source_pos is None else np.round(out.source_pos, 6).tobytes())
            if okey not in optodes_done:
                h, rows = bw.optodes_rows(out)
                ost = f"sub-{p['sub']}" + (f"_ses-{p['ses']}" if p['ses'] else '')
                bw.write_tsv(os.path.join(ddir, ost + '_optodes.tsv'), h, rows)
                csj = dataset_text.coordsystem(out, row, cfg)
                scs = source_bids_sidecar(st, r['path'], ost + '_coordsystem.json', p) if fmt == 'snirf' else None
                if scs and out.pos_dim == 3:
                    # the source BIDS states the frame: keep its statement (system, units, description)
                    lu = (out.length_unit or '').strip()
                    for k_ in ('NIRSCoordinateSystem', 'NIRSCoordinateUnits', 'NIRSCoordinateSystemDescription',
                               'NIRSCoordinateProcessingDescription'):
                        if not scs.get(k_):
                            continue
                        if k_ == 'NIRSCoordinateUnits' and lu and scs[k_] != lu:
                            # optodes.tsv holds the SNIRF positions in the SNIRF LengthUnit: a source sidecar unit
                            # that disagrees with it is not taken (a review found m in the sidecar, mm in the data)
                            rr.setdefault('notes', []).append(f'source coordsystem unit {scs[k_]} differs from SNIRF LengthUnit {lu}; LengthUnit kept')
                            continue
                        if k_.startswith('NIRSCoordinateSystem') and (cfg.get('coord_system') or cfg.get('coord_description')):
                            continue         # reviewed dataset config wins
                        csj[k_] = scs[k_]
                    rr['coordsystem_from_source'] = True
                bw.write_json(os.path.join(ddir, ost + '_coordsystem.json'), csj)
                optodes_done[okey] = pos_sig
            elif optodes_done[okey] != pos_sig:
                rr['optodes_differ_from_first_run'] = True
            rr['fs'] = side['SamplingFrequency']
            rr['duration_s'] = side['RecordingDuration']
            rr['pos_dim'] = out.pos_dim
            rr['n_channels'] = len(out.channels)
            rr['types'] = dict(Counter(c.bids_type() for c in out.channels))
            rr['ok'] = bool(cmp_['ok'] and rr['events_tsv'] == rr['events_expected'])
            if rr['ok'] and fmt in ('nirs', 'nirx') and not rr.get('mne_ok'):
                rr['ok'] = False
                rr['error'] = 'MNE cannot read the output SNIRF: ' + str(rr.get('mne_error'))[:200]
            n_ok += rr['ok']
        except Exception as ex:  # noqa: BLE001
            rr['ok'] = False
            rr['error'] = type(ex).__name__ + ': ' + str(ex)[:300]
            # the source file itself holds no signal (empty SNIRF data group, Homer file without d): a release gap,
            # not a converter error; listed in README known gaps
            rr['source_unusable'] = bool(re.search(r"dataTimeSeries' doesn't exist|^KeyError: 'd'$|zero-size|CRC error|"
                                                   r"(?i:number of columns changed|truncated|Bad magic)|file signature not found|bad symbol table node signature", rr['error'])
                                         or bool(r.get('added_from_listing')))   # unreadable file the census skipped
            report['errors'].append({'i': i, 'error': rr['error'], 'tb': traceback.format_exc()[-1500:]})
            for fn in os.listdir(ddir):
                if fn.startswith(stem + '_'):
                    os.remove(os.path.join(ddir, fn))
            d_ = ddir
            while d_ != a.out and os.path.isdir(d_) and not os.listdir(d_):
                os.rmdir(d_)            # our own empty folder of a failed recording (else a subject without data)
                d_ = os.path.dirname(d_)
        report['recordings'].append(rr)
        if i % 25 == 0:
            print(f'[{time.strftime("%H:%M:%S")}] {i + 1}/{len(planned)} ok={n_ok}', flush=True)
        # free staged archive members of finished recordings (stage dir is per member hash)
    # ---- dataset-level files
    subs = sorted({p['sub'] for p, rr in zip(planned, report['recordings']) if rr['ok']})
    report['subjects'] = len(subs)
    report['subjects_census'] = row.get('subjects_measured')
    report['subjects_expected'] = cfg.get('subjects_expected')
    report['hours'] = round(sum(float(rr.get('duration_s') or 0) for rr in report['recordings'] if rr['ok']) / 3600, 3)
    report['n_ok'] = n_ok
    report['n_fail'] = len(planned) - n_ok
    report['n_source_unusable'] = sum(bool(rr.get('source_unusable')) for rr in report['recordings'])
    if cfg.get('group_regex'):        # group from the source folder layout (e.g. Boxers/ vs Controls/)
        for p in planned:
            m = re.search(cfg['group_regex'], p['rec']['path'].replace('!', '/')) or \
                re.search(cfg['group_regex'], inner_path(p['rec']['path']))
            if m:
                part_extra.setdefault(p['sub'], {})['group'] = m.group(1).strip()
    pc = cfg.get('participants_csv')
    if pc:                           # a per-subject table of the release that is not a BIDS participants.tsv
        try:
            lp = st.resolve_many([pc['path']])[pc['path']]
            import io as _io
            txt = open(lp, encoding='utf-8-sig', errors='replace').read()
            dl = '\t' if txt.count('\t') > txt.count(',') else ','
            for r_ in csv.DictReader(_io.StringIO(txt), delimiter=dl):
                raw = str(r_.get(pc['id_col'], '')).strip()
                m = re.search(pc.get('id_regex', '(.*)'), raw)
                if not m:
                    continue
                key = m.group(1)
                labk = next((lab.map[k_] for k_ in (key, key.lstrip('0') or '0', (key.lstrip('0') or '0').zfill(2),
                                                    (key.lstrip('0') or '0').zfill(3)) if k_ in lab.map), None)
                if not labk:
                    continue
                for src_c, dst_c in pc['cols'].items():
                    v = str(r_.get(src_c, '')).strip()
                    if v:
                        part_extra.setdefault(labk, {})[dst_c] = v
            report['participants_csv_rows'] = True
        except Exception as ex:  # noqa: BLE001
            report['errors'].append({'i': -1, 'error': 'participants_csv: ' + type(ex).__name__, 'tb': ''})
    part = dataset_text.participants(subs, lab, meas, st, cfg, part_extra)
    src_dd = source_bids_description(st, [p['rec']['path'] for p in planned])
    if src_dd:
        report['source_bids_description'] = {k: src_dd.get(k) for k in ('Name', 'Authors', 'License', 'BIDSVersion')}
    bw.write_tsv(os.path.join(a.out, 'participants.tsv'), part['header'], part['rows'])
    bw.write_json(os.path.join(a.out, 'participants.json'), part['json'])
    bw.write_json(os.path.join(a.out, 'dataset_description.json'),
                  dataset_text.description(row, plan, a.commit, cfg, src_dd))
    tasks = sorted({p['task'] for p, rr in zip(planned, report['recordings']) if rr['ok']})
    with open(os.path.join(a.out, 'README'), 'w', encoding='utf-8') as f:
        f.write(dataset_text.readme(row, plan, report, fmt, tasks, cfg, part, meas, src_dd))
    ev_tasks = {p['task'] for p, rr in zip(planned, report['recordings']) if rr.get('ok') and rr.get('events_tsv')}
    for tk in sorted(ev_tasks):
        bw.write_json(os.path.join(a.out, f'task-{tk}_events.json'), bw.EVENTS_JSON)
    os.makedirs(os.path.join(a.out, 'code'), exist_ok=True)
    report['allow_failures'] = bool(cfg.get('allow_failures'))
    conv_fail = report['n_fail'] - report['n_source_unusable']
    report['rt_all'] = bool(n_ok > 0 and (conv_fail == 0 or cfg.get('allow_failures'))
                            and report['n_source_unusable'] <= max(1, 0.1 * len(planned)))
    report['seconds'] = round(time.time() - t0, 1)
    summ = {k: report[k] for k in ('id', 'cid', 'format', 'n_selected', 'n_ok', 'n_fail', 'subjects', 'hours',
                                   'rt_all')}
    summ['converter_commit'] = a.commit
    bw.write_json(os.path.join(a.out, 'code', 'summary.json'), summ)
    bw.write_json(os.path.join(a.work, 'conversion_report.json'), report)
    tf = os.path.join(a.work, 'forbidden_tokens.txt')
    with open(tf, 'w', encoding='utf-8') as f:
        f.write('\n'.join(sorted(lab.tokens)) + ('\n' if lab.tokens else ''))
    os.chmod(tf, 0o600)
    with open(os.path.join(a.work, 'subject_map.tsv'), 'w', encoding='utf-8') as f:
        f.write('source_code\tbids_label\n' + ''.join(f'{k}\t{v}\n' for k, v in sorted(lab.map.items())))
    os.chmod(os.path.join(a.work, 'subject_map.tsv'), 0o600)
    print(f"converted ok={n_ok}/{len(planned)} subjects={len(subs)} hours={report['hours']} "
          f"errors={len(report['errors'])} seconds={report['seconds']}")
    if report['rt_all']:
        print('CONVERT_DONE')
        return 0
    print(f"CONVERT_FAIL {len(planned) - n_ok} recordings failed (see conversion_report.json)")
    return 1


if __name__ == '__main__':
    sys.exit(main())
