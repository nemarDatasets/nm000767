#!/usr/bin/env python3
"""fNIRS census, curation pass: optode/channel POSITION evidence, short channels and data units per record.

Read-only on R5/data. Runs inside Voyager Jobs (census_run.sh positions N). One JSON per record in <out>/rec/.

For every downloaded record the scanner lists all files (archives included, nested up to depth 3) and:
  * classifies file NAMES that carry positions: BIDS *_optodes.tsv / *_coordsystem.json, NIRx *_probeInfo.mat / *.tpl /
    *_config.txt|json, digpts.txt (AtlasViewer/Homer), Polhemus/digitiser files (.elp .sfp .pos, *polhemus*, *digitiz*),
    Homer .SD probe files, *MNI* coordinate tables, AtlasViewer outputs, montage/probe/layout images;
  * opens a small sample: up to 3 SNIRF (probe group: sourcePos3D/2D, landmarkPos3D, coordinateSystem, labels,
    LengthUnit, dataType/dataTypeLabel, source-detector distances), up to 3 Homer .nirs / .SD (SD.SrcPos/DetPos,
    SpatialUnit, MeasList), up to 3 optodes.tsv + coordsystem.json, up to 2 probeInfo.mat (coords_s3/d3/c3 = NIRx template
    MNI-like head), up to 2 NIRx .hdr / config (ShortBundles / ShortDetIndex), up to 3 *_nirs.json (ShortChannelCount),
    digpts.txt, and *MNI* tables (header only);
  * reads README / dataset_description text for stated position information (MNI, 10-20/10-10, digitiser).
The build step (census_curation.py) turns these facts into position_class / mni_available / recovery_route.
"""
import collections
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import open_containers as oc  # noqa: E402
import census as C  # noqa: E402

np = oc.np
CODE_TAG = 'positions-2026-11-04a'
TMP = os.environ.get('OPEN_TMP') or tempfile.gettempdir()
RECORD_BUDGET = int(os.environ.get('POS_RECORD_BUDGET', '1500'))   # seconds per record before we stop opening files
MAX_EXTRACT = 2_000_000_000                                         # do not extract members above this to sample them
NESTED_MAX = 6_000_000_000

SKIP = re.compile(r'(?i)(^|/|!)(__macosx/|\._|\.git/|\.datalad/)')
TOOL = re.compile(r'(?i)(^|/|!)(homer\d?|atlasviewer|toolbox|nirs-?toolbox|spm_fnirs|mne|brainstorm|node_modules|site-packages|'
                  r'utilities|example_?data|demo|tutorial)(/|$)')
IMG_EXT = {'png', 'jpg', 'jpeg', 'gif', 'tif', 'tiff', 'bmp', 'svg', 'pdf', 'eps'}
POS_IMG = re.compile(r'(?i)(montage|probe|layout|optode|cap|channel[_ -]?(map|loc|pos|config|layout|arrang)|arrangement|'
                     r'placement|positions?|setup|headgear|topo|array|holder)')
TEN20 = re.compile(r'(?i)\b(10[-–/ ]?(?:20|10|5)\b(?:[- ]?(?:system|positions?|eeg|international|montage|layout))?|international 10|'
                   r'(?:fp[z12]|af[3478z]|f[3478z]|fc[1-6z]|c[3-6z]|cp[1-6z]|p[3-8z]|po[3478z]|o[12z]|t[78])\b.{0,40}\b(?:position|landmark|reference|centred|centered|placed|aligned)|'
                   r'(?:position|landmark|reference|centred|centered|placed|aligned)\b.{0,40}\b(?:fp[z12]|f[3478z]|c[34z]|p[34z]|o[12z]|t[78])\b)')
MNI_TXT = re.compile(r'(?i)\b(mni|montreal neurological|talairach|colin ?27|icbm|brodmann|aal atlas|spatial registration|'
                     r'nirs_?spm|atlasviewer|nirsite|fold toolbox|probabilistic registration)\b')
DIG_TXT = re.compile(r'(?i)(polhemus|fastrak|patriot|digiti[sz](?:ed|er|ation)|3d magnetic|structure sensor|photogrammetr|'
                     r'captrak|optical tracking|neuronavigat|brainsight|localite|3d scan)')
MONT_TXT = re.compile(r'(?i)(nirscap|easycap|standard cap|nirx (?:standard|cap)|montage|probe (?:set|layout|arrangement|holder)|'
                      r'(?:3x5|3x11|4x4|3x3|2x4|4x8|8x8|16x16) (?:probe|array|holder|grid)|optode (?:layout|arrangement|array|holder|cap)|'
                      r'channel (?:layout|arrangement|map))')
LABEL_1010 = re.compile(r'(?i)^(n[z]|i[z]|fp[z12]|af[z3478]|f[z1-8]|ft[78]|fc[z1-6]|t[3-8]|c[z1-6]|tp[78]|cp[z1-6]|p[z1-8]|po[z3478]|'
                        r'o[z12]|a[12]|lpa|rpa|t9|t10|f9|f10|p9|p10|ft9|ft10|tp9|tp10|afp\d+h?|aff\d+h|ffc\d+h|fcc\d+h|ccp\d+h|cpp\d+h|ppo\d+h|poo\d+h|'
                        r'ftt\d+h|ttp\d+h|tpp\d+h|af\d+h|fc\d+h|cp\d+h|po\d+h|f\d+h|c\d+h|p\d+h)$')


def name_kind(vpath):
    """Position-related role of a file from its name, or None."""
    b = os.path.basename(vpath.split('!')[-1])
    bl = b.lower()
    e = oc.ext_of(bl)
    if bl.endswith('_optodes.tsv'):
        return 'bids_optodes'
    if bl.endswith('_coordsystem.json'):
        return 'bids_coordsystem'
    if bl.endswith('_electrodes.tsv'):
        return 'bids_electrodes'
    if bl.endswith('probeinfo.mat'):
        return 'nirx_probeinfo'
    if e == 'tpl':
        return 'nirx_tpl'
    if bl.endswith(('_config.txt', '_config.json')) or bl in ('nirs_config.txt', 'config.json') and 'nirs' in vpath.lower():
        return 'nirx_config'
    if e == 'hdr' and not bl.endswith(('_config.hdr',)):
        return 'nirx_hdr'
    if bl.endswith('_config.hdr'):
        return 'nirx_hdr'
    if bl.startswith('digpts') or 'digpts' in bl:
        return 'digpts'
    if e in ('elp', 'sfp', 'hsp', 'bvct') or re.search(r'(?i)polhemus|digiti[sz]|fastrak|headshape|head_?points|captrak', bl):
        return 'digitiser'
    if e == 'pos' and not bl.endswith('.pos.txt'):
        return 'digitiser_pos'
    if e == 'sd':
        return 'homer_sd'
    if e == 'nirs':
        return 'homer_nirs'
    if e == 'snirf':
        return 'snirf'
    if bl.endswith('_nirs.json'):
        return 'bids_nirs_json'
    if bl.endswith('_channels.tsv'):
        return 'bids_channels'
    if re.search(r'(?i)atlasviewer|fwmodel|probe_reg|probereg|headvol|refpts|anatomical_?label', bl):
        return 'atlasviewer'
    if re.search(r'(?i)(^|[^a-z])mni([^a-z]|$)|talairach|brodmann|(ch|channel|optode|probe)[_ -]?(pos|position|coord|loc)|'
                 r'positions?[_ .]|coordinates?', bl) and e in ('csv', 'txt', 'tsv', 'xlsx', 'xls', 'mat', 'json', 'dat'):
        return 'coord_table'
    if e in IMG_EXT and POS_IMG.search(bl):
        return 'layout_image'
    if e in ('oxy3', 'oxy4', 'oxy5', 'oxyproj'):
        return 'artinis'
    if e in ('omm',) or re.search(r'(?i)_mes_probe\d|_hba_probe\d', bl):
        return 'shimadzu_hitachi'
    if bl in ('readme', 'readme.md', 'readme.txt', 'readme.rst', 'dataset_description.json') or bl.startswith('readme'):
        return 'readme'
    if e in ('tri',):
        return 'artinis_tri'
    return None


SAMPLE_LIMIT = {'snirf': 3, 'homer_nirs': 3, 'homer_sd': 3, 'bids_optodes': 3, 'bids_coordsystem': 3, 'nirx_probeinfo': 2,
                'nirx_hdr': 2, 'nirx_config': 2, 'bids_nirs_json': 3, 'bids_channels': 2, 'digpts': 2, 'coord_table': 3,
                'digitiser': 2, 'digitiser_pos': 2, 'readme': 4, 'bids_electrodes': 1, 'atlasviewer': 0, 'layout_image': 0,
                'artinis': 0, 'shimadzu_hitachi': 0, 'nirx_tpl': 1, 'artinis_tri': 0}


def _walk(d):
    return C._walk(d)


class Lister:
    """Lists every entry (archives expanded) and extracts a chosen sample in as few passes as possible."""

    def __init__(self, work, errors, deadline):
        self.work, self.errors, self.deadline = work, errors, deadline

    def entries(self, files):
        out = []
        for rel, size, p in files:
            if SKIP.search(rel):
                continue
            if oc.is_archive(rel):
                out.extend(self._archive(rel, p, 1))
            else:
                out.append({'v': rel, 'size': size, 'path': p})
        return out

    def _archive(self, vname, lp, depth):
        name = vname.split('!')[-1]
        try:
            mem = oc.list_archive(lp, name)
        except Exception as ex:  # noqa: BLE001
            self.errors.append(f'list {vname}: {ex!r}'[:200])
            return [{'v': vname, 'size': None, 'path': lp, 'unlisted': True}]
        out = []
        for m, s, _ in mem:
            v = f'{vname}!{m}'
            if SKIP.search(v):
                continue
            if oc.is_archive(m) and depth < oc.MAX_DEPTH:
                if s and s > NESTED_MAX or time.time() > self.deadline:
                    out.append({'v': v, 'size': s, 'path': None, 'unlisted': True})
                    continue
                try:
                    tp = oc.extract_member(lp, name, m, self.work)
                    out.extend(self._archive(v, tp, depth + 1))
                except Exception as ex:  # noqa: BLE001
                    self.errors.append(f'nested {v}: {ex!r}'[:200])
                continue
            out.append({'v': v, 'size': s, 'path': None, 'arch': (lp, name, m)})
        return out

    def materialize(self, ents):
        """Extract the chosen members (grouped per archive; tar/7z/rar in one pass)."""
        by_arch = collections.defaultdict(list)
        for e in ents:
            if e.get('path') is None and e.get('arch'):
                by_arch[(e['arch'][0], e['arch'][1])].append(e)
        for (lp, name), es in by_arch.items():
            if time.time() > self.deadline:
                break
            ext = oc.ext_of(name)
            want = {e['arch'][2]: e for e in es if (e['size'] or 0) <= MAX_EXTRACT}
            try:
                if ext == 'zip' or zipfile.is_zipfile(lp):
                    for m, e in want.items():
                        e['path'] = oc.extract_member(lp, name, m, self.work)
                elif ext == '7z':
                    import py7zr
                    dest = tempfile.mkdtemp(dir=self.work)
                    with py7zr.SevenZipFile(lp) as z:
                        z.extract(path=dest, targets=list(want))
                    for m, e in want.items():
                        p = os.path.join(dest, m)
                        if os.path.isfile(p):
                            e['path'] = p
                elif ext == 'rar':
                    import libarchive
                    with libarchive.file_reader(lp) as arc:
                        for en in arc:
                            if en.pathname in want and en.isfile:
                                p = os.path.join(self.work, '%06d_' % len(os.listdir(self.work)) + re.sub(r'[^A-Za-z0-9._-]+', '_', en.pathname)[-100:])
                                with open(p, 'wb') as f:
                                    for blk in en.get_blocks():
                                        f.write(blk)
                                want[en.pathname]['path'] = p
                else:
                    with tarfile.open(lp) as t:
                        left = set(want)
                        for m in t:
                            if m.name in left and m.isfile():
                                p = os.path.join(self.work, '%06d_' % len(os.listdir(self.work)) + re.sub(r'[^A-Za-z0-9._-]+', '_', m.name)[-100:])
                                with open(p, 'wb') as f:
                                    shutil.copyfileobj(t.extractfile(m), f, 8 << 20)
                                want[m.name]['path'] = p
                                left.discard(m.name)
                                if not left:
                                    break
            except Exception as ex:  # noqa: BLE001
                self.errors.append(f'extract {name}: {ex!r}'[:200])


def _s(v):
    return C._str(v)


def _arr(x):
    try:
        return np.asarray(x, dtype=float)
    except Exception:  # noqa: BLE001
        return None


def pos_summary(a):
    """Shape/degeneracy summary of an Nx2/Nx3 array."""
    a = _arr(a)
    if a is None or a.size == 0:
        return None
    if a.ndim == 1:
        a = a.reshape(1, -1)
    if a.ndim == 2 and a.shape[0] in (2, 3) and a.shape[1] not in (2, 3):
        a = a.T
    if a.ndim != 2:
        return None
    a = a[np.all(np.isfinite(a), axis=1)] if a.size else a
    if a.size == 0:
        return {'n': 0, 'dim': 0}
    dim = a.shape[1]
    nonzero_cols = [bool(np.ptp(a[:, i]) > 1e-9) for i in range(min(dim, 3))]
    eff = sum(nonzero_cols)
    ext = float(np.max(np.ptp(a[:, :3], axis=0))) if a.shape[0] > 1 else 0.0
    return {'n': int(a.shape[0]), 'dim': int(dim), 'eff_dim': int(eff), 'extent': round(ext, 4),
            'center': [round(float(x), 3) for x in a[:, :3].mean(axis=0)]}


def sd_distances(src, det, pairs, unit_scale):
    """Source-detector distances in mm for the measured pairs (1-based indices)."""
    src, det = _arr(src), _arr(det)
    if src is None or det is None or src.ndim != 2 or det.ndim != 2 or not pairs:
        return []
    if src.shape[0] in (2, 3) and src.shape[1] not in (2, 3):
        src = src.T
    if det.shape[0] in (2, 3) and det.shape[1] not in (2, 3):
        det = det.T
    k = min(src.shape[1], det.shape[1], 3)
    out = []
    for s, d in pairs:
        try:
            v = src[int(s) - 1, :k] - det[int(d) - 1, :k]
            out.append(float(np.sqrt((v ** 2).sum())) * unit_scale)
        except Exception:  # noqa: BLE001
            pass
    return out


UNIT = {'mm': 1.0, 'cm': 10.0, 'm': 1000.0, 'meter': 1000.0, 'meters': 1000.0, 'millimeter': 1.0, 'centimeter': 10.0}


def guess_scale(unit, dists):
    if unit and unit.lower().strip() in UNIT:
        return UNIT[unit.lower().strip()], unit
    if not dists:
        return 1.0, None
    med = float(np.median(dists))
    if med < 0.2:
        return 1000.0, 'm (guessed)'
    if med < 8:
        return 10.0, 'cm (guessed)'
    return 1.0, 'mm (guessed)'


def short_from_dists(dists_raw, unit):
    if not dists_raw:
        return None
    sc, u = guess_scale(unit, dists_raw)
    mm = [x * sc for x in dists_raw]
    nz = [x for x in mm if x > 0]
    if not nz:
        return None
    return {'n_pairs': len(mm), 'n_short_lt15mm': sum(1 for x in nz if x < 15), 'median_mm': round(float(np.median(nz)), 1),
            'min_mm': round(min(nz), 1), 'unit': u}


def read_snirf(p):
    import h5py
    out = {}
    with h5py.File(p, 'r') as f:
        g = f.get('nirs') or f.get('nirs1') or next((f[k] for k in f if k.startswith('nirs')), None)
        if g is None:
            return {'error': 'no nirs group'}
        unit = None
        if 'metaDataTags' in g and 'LengthUnit' in g['metaDataTags']:
            unit = _s(g['metaDataTags']['LengthUnit'][()])
        out['length_unit'] = unit
        pr = g.get('probe')
        if pr is not None:
            for k in ('sourcePos3D', 'detectorPos3D', 'sourcePos2D', 'detectorPos2D', 'landmarkPos3D', 'landmarkPos2D',
                      'sourcePos', 'detectorPos'):
                if k in pr:
                    out[k] = pos_summary(pr[k][()])
            for k in ('coordinateSystem', 'coordinateSystemDescription'):
                if k in pr:
                    out[k] = _s(pr[k][()])[:120]
            for k in ('landmarkLabels', 'sourceLabels', 'detectorLabels'):
                if k in pr:
                    try:
                        labs = [_s(x) for x in np.asarray(pr[k][()]).ravel()][:200]
                        out[k] = labs[:40]
                        out[k + '_1010'] = sum(1 for x in labs if LABEL_1010.match(x.strip()))
                        out[k + '_n'] = len(labs)
                    except Exception:  # noqa: BLE001
                        pass
        types, labels, pairs = set(), set(), set()
        for dk in [k for k in g.keys() if k.startswith('data')][:1]:
            d = g[dk]
            for mk in [k for k in d.keys() if k.startswith('measurementList')][:400]:
                m = d[mk]
                try:
                    if mk == 'measurementLists':
                        si = np.asarray(m['sourceIndex'][()]).ravel()
                        di = np.asarray(m['detectorIndex'][()]).ravel()
                        pairs |= set(zip(si.tolist(), di.tolist()))
                        if 'dataType' in m:
                            types |= set(int(x) for x in np.asarray(m['dataType'][()]).ravel())
                        if 'dataTypeLabel' in m:
                            labels |= {_s(x) for x in np.asarray(m['dataTypeLabel'][()]).ravel()}
                        continue
                    pairs.add((int(C._scalar(m['sourceIndex'][()])), int(C._scalar(m['detectorIndex'][()]))))
                    if 'dataType' in m:
                        types.add(int(C._scalar(m['dataType'][()])))
                    if 'dataTypeLabel' in m:
                        labels.add(_s(m['dataTypeLabel'][()]))
                except Exception:  # noqa: BLE001
                    pass
        out['data_types'] = sorted(types)
        out['data_type_labels'] = sorted(labels)[:10]
        if pr is not None:
            for sk, dk in (('sourcePos3D', 'detectorPos3D'), ('sourcePos2D', 'detectorPos2D'), ('sourcePos', 'detectorPos')):
                if sk in pr and dk in pr:
                    dist = sd_distances(pr[sk][()], pr[dk][()], sorted(pairs), 1.0)
                    sh = short_from_dists(dist, unit)
                    if sh:
                        sh['from'] = sk[:-2] if sk.endswith('D') else sk
                        out['short'] = sh
                        break
    return out


def read_homer(p):
    import scipy.io as sio
    out = {}
    if oc._mat_is_v73(p):
        import h5py
        with h5py.File(p, 'r') as f:
            sd = f.get('SD')
            if sd is None:
                return {'sd': False}
            out['sd'] = True
            for k in ('SrcPos', 'DetPos', 'SrcPos3D', 'DetPos3D'):
                if k in sd:
                    out[k] = pos_summary(np.asarray(sd[k][()]).T)
            if 'SpatialUnit' in sd:
                try:
                    out['SpatialUnit'] = ''.join(chr(int(c)) for c in np.asarray(sd['SpatialUnit'][()]).ravel())
                except Exception:  # noqa: BLE001
                    pass
            ml = np.asarray(sd['MeasList'][()]).T if 'MeasList' in sd else None
            src = np.asarray(sd['SrcPos'][()]).T if 'SrcPos' in sd else None
            det = np.asarray(sd['DetPos'][()]).T if 'DetPos' in sd else None
            out['vars'] = list(f.keys())[:30]
    else:
        who = {nm for nm, _, _ in sio.whosmat(p)}
        out['vars'] = sorted(who)[:30]
        if 'SD' not in who:
            return dict(out, sd=False)
        m = sio.loadmat(p, variable_names=['SD'] + (['procResult'] if False else []), squeeze_me=False,
                        struct_as_record=True, verify_compressed_data_integrity=False)
        sd = m['SD']
        out['sd'] = True
        src = C._mat_field(sd, 'SrcPos')
        det = C._mat_field(sd, 'DetPos')
        for k in ('SrcPos', 'DetPos', 'SrcPos3D', 'DetPos3D'):
            v = C._mat_field(sd, k)
            if v is not None:
                out[k] = pos_summary(v)
        u = C._mat_field(sd, 'SpatialUnit')
        if u is not None:
            out['SpatialUnit'] = _s(u)
        ml = C._mat_field(sd, 'MeasList')
        for k in ('Landmarks', 'refpts', 'DummyPos'):
            if C._mat_field(sd, k) is not None:
                out['has_' + k] = True
    try:
        if ml is not None and src is not None and det is not None:
            ml = np.asarray(ml)
            if ml.ndim == 2 and ml.shape[0] < ml.shape[1]:
                ml = ml.T
            pairs = sorted({(int(a), int(b)) for a, b in ml[:, :2].tolist()})
            dist = sd_distances(src, det, pairs, 1.0)
            sh = short_from_dists(dist, out.get('SpatialUnit'))
            if sh:
                out['short'] = sh
    except Exception as ex:  # noqa: BLE001
        out['short_err'] = repr(ex)[:80]
    return out


def read_probeinfo(p):
    import scipy.io as sio
    out = {}
    if oc._mat_is_v73(p):
        return {'v73': True}
    m = sio.loadmat(p, squeeze_me=True, struct_as_record=False, verify_compressed_data_integrity=False)
    pi = m.get('probeInfo')
    if pi is None:
        return {'vars': [k for k in m if not k.startswith('__')][:20]}
    probes = getattr(pi, 'probes', None)
    if probes is not None:
        for k in ('coords_s3', 'coords_d3', 'coords_c3', 'coords_s2', 'coords_d2', 'coords_c2'):
            v = getattr(probes, k, None)
            if v is not None:
                out[k] = pos_summary(v)
        for k in ('labels_s', 'labels_d', 'index_c'):
            v = getattr(probes, k, None)
            if v is not None and k.startswith('labels'):
                labs = [str(x) for x in np.atleast_1d(v)][:200]
                out[k] = labs[:30]
                out[k + '_1010'] = sum(1 for x in labs if LABEL_1010.match(x.strip()))
    for k in ('geom', 'headmodel'):
        v = getattr(pi, k, None)
        if v is not None:
            out['has_' + k] = True
            if k == 'headmodel':
                out['headmodel'] = str(v)[:60]
    return out


def read_text(p, limit=300_000):
    with open(p, 'rb') as f:
        return f.read(limit).decode('utf-8', 'replace')


def read_optodes(p):
    t = read_text(p, 2_000_000)
    lines = [ln.split('\t') for ln in t.splitlines() if ln.strip()]
    if not lines:
        return {}
    head = [h.strip().lower() for h in lines[0]]
    out = {'columns': head[:12], 'n': len(lines) - 1}
    idx = [head.index(c) for c in ('x', 'y', 'z') if c in head]
    vals = []
    for ln in lines[1:]:
        try:
            vals.append([float(ln[i]) for i in idx])
        except Exception:  # noqa: BLE001
            pass
    out['n_numeric'] = len(vals)
    if vals:
        out['pos'] = pos_summary(vals)
    if 'name' in head:
        names = [ln[head.index('name')].strip() for ln in lines[1:] if len(ln) > head.index('name')]
        out['names_1010'] = sum(1 for x in names if LABEL_1010.match(x))
    if 'template_x' in head:
        out['template_cols'] = True
    return out


def read_coordsystem(p):
    try:
        j = json.loads(read_text(p))
    except Exception as ex:  # noqa: BLE001
        return {'error': repr(ex)[:80]}
    keep = {}
    for k, v in j.items():
        if re.search(r'(?i)coordinate|units|landmark|description|fiducial', k):
            keep[k] = str(v)[:160]
    return keep


def read_nirs_json(p):
    try:
        j = json.loads(read_text(p))
    except Exception:  # noqa: BLE001
        return {}
    return {k: j.get(k) for k in ('ShortChannelCount', 'NIRSChannelCount', 'NIRSSourceOptodeCount', 'NIRSDetectorOptodeCount',
                                  'CapManufacturer', 'CapManufacturersModelName', 'NIRSPlacementScheme', 'Manufacturer',
                                  'ManufacturersModelName', 'SamplingFrequency', 'DCOffsetCorrection') if k in j}


def read_channels(p):
    t = read_text(p, 2_000_000)
    lines = [ln.split('\t') for ln in t.splitlines() if ln.strip()]
    if not lines:
        return {}
    head = [h.strip().lower() for h in lines[0]]
    out = {'columns': head[:14], 'n': len(lines) - 1}
    if 'type' in head:
        out['types'] = dict(collections.Counter(ln[head.index('type')].strip() for ln in lines[1:] if len(ln) > head.index('type')).most_common(6))
    if 'short_channel' in head:
        i = head.index('short_channel')
        out['short_true'] = sum(1 for ln in lines[1:] if len(ln) > i and ln[i].strip().lower() in ('true', '1', 'yes'))
    if 'units' in head:
        out['units'] = sorted({ln[head.index('units')].strip() for ln in lines[1:] if len(ln) > head.index('units')})[:6]
    return out


def read_nirx_hdr(p):
    t = read_text(p, 400_000)
    out = {}
    for k in ('ShortBundles', 'ShortDetIndex', 'ShortDetectors', 'Sources', 'Detectors', 'SamplingRate', 'Mod',
              'NIRStar', 'Device'):
        m = re.search(r'(?im)^\s*' + k + r'\s*=\s*"?([^"\r\n]*)', t)
        if m:
            out[k] = m.group(1).strip()[:80]
    if re.search(r'(?i)montage|probeset|probe_set', t):
        out['mentions_montage'] = True
    m = re.search(r'(?i)(?:montage|probeset)[^\n]{0,80}', t)
    if m:
        out['montage_line'] = m.group(0)[:100]
    return out


def read_nirx_config(p):
    t = read_text(p, 400_000)
    out = {}
    if p.lower().endswith('.json'):
        try:
            j = json.loads(t)
            flat = json.dumps(j)[:200000]
        except Exception:  # noqa: BLE001
            flat = t
    else:
        flat = t
    for k in ('ShortBundles', 'ShortDetIndex', 'short', 'montage', 'probeset', 'probe_set', 'cap', 'Montage'):
        m = re.search(r'(?i)"?' + k + r'[a-z_]*"?\s*[=:]\s*"?([^",\r\n}]{0,80})', flat)
        if m:
            out[k.lower()] = m.group(1).strip()[:80]
    return out


def read_digpts(p):
    t = read_text(p, 400_000)
    rows = [ln for ln in t.splitlines() if re.match(r'\s*[A-Za-z0-9_\-]+\s*[:,\t ]\s*[-\d.eE+]+[ ,\t]+[-\d.eE+]+[ ,\t]+[-\d.eE+]+', ln)]
    labs = [re.split(r'[:,\t ]', ln.strip())[0] for ln in rows]
    return {'n_points': len(rows), 'labels_sample': labs[:12],
            'has_landmarks': any(x.lower() in ('nz', 'lpa', 'rpa', 'ar', 'al', 'cz', 'iz') for x in labs),
            'n_s': sum(1 for x in labs if re.match(r'(?i)^s\d', x)), 'n_d': sum(1 for x in labs if re.match(r'(?i)^d\d', x))}


def read_coord_table(p):
    e = oc.ext_of(p)
    if e in ('csv', 'txt', 'tsv', 'dat'):
        t = read_text(p, 100_000)
        head = '\n'.join(t.splitlines()[:5])[:400]
        return {'head': head, 'mni_word': bool(re.search(r'(?i)mni|talairach', t[:20000])),
                'xyz_cols': bool(re.search(r'(?i)\bx\b.*\by\b.*\bz\b', head))}
    if e == 'mat':
        try:
            import scipy.io as sio
            if oc._mat_is_v73(p):
                return {'v73': True}
            return {'vars': [f'{n}{list(s)}' for n, s, _ in sio.whosmat(p)][:12]}
        except Exception as ex:  # noqa: BLE001
            return {'error': repr(ex)[:80]}
    return {}


READERS = {'snirf': read_snirf, 'homer_nirs': read_homer, 'homer_sd': read_homer, 'nirx_probeinfo': read_probeinfo,
           'bids_optodes': read_optodes, 'bids_coordsystem': read_coordsystem, 'bids_nirs_json': read_nirs_json,
           'bids_channels': read_channels, 'nirx_hdr': read_nirx_hdr, 'nirx_config': read_nirx_config,
           'digpts': read_digpts, 'coord_table': read_coord_table, 'digitiser': lambda p: {'head': read_text(p, 600)[:300]},
           'digitiser_pos': lambda p: {'head': read_text(p, 600)[:300]}, 'bids_electrodes': read_optodes,
           'readme': lambda p: {'text': read_text(p, 60_000)}, 'nirx_tpl': lambda p: {'head': read_text(p, 400)[:200]}}


def pick(ents, kind, k):
    xs = [e for e in ents if e['kind'] == kind and not TOOL.search(e['v'])] or [e for e in ents if e['kind'] == kind]
    if k <= 0 or not xs:
        return []
    xs.sort(key=lambda e: (e['size'] or 0))
    nz = [e for e in xs if (e['size'] or 0) > 0] or xs
    if len(nz) <= k:
        return nz
    return [nz[0], nz[len(nz) // 2], nz[-1] if (nz[-1]['size'] or 0) <= MAX_EXTRACT else nz[1]][:k]


def scan_record(row):
    d = row.get('target_dir')
    res = {'cid': row['cid'], 'code': CODE_TAG, 'time': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
           'kinds': {}, 'examples': {}, 'samples': [], 'errors': [], 'texts': {}}
    if not d or d == 'None' or not os.path.isdir(d):
        res['state'] = 'not_downloaded'
        return res
    t0 = time.time()
    work = tempfile.mkdtemp(prefix='pos_', dir=TMP)
    try:
        L = Lister(work, res['errors'], t0 + RECORD_BUDGET)
        ents = L.entries(_walk(d))
        res['n_entries'] = len(ents)
        res['unlisted'] = [e['v'][-160:] for e in ents if e.get('unlisted')][:10]
        for e in ents:
            e['kind'] = name_kind(e['v'])
        cnt = collections.Counter(e['kind'] for e in ents if e['kind'])
        res['kinds'] = dict(cnt)
        for kd in cnt:
            ex = [e['v'] for e in ents if e['kind'] == kd and not TOOL.search(e['v'])][:3] or [e['v'] for e in ents if e['kind'] == kd][:2]
            res['examples'][kd] = [x[-180:] for x in ex]
        res['tool_paths'] = sum(1 for e in ents if e['kind'] and TOOL.search(e['v']))
        chosen = []
        for kd, k in SAMPLE_LIMIT.items():
            chosen += pick(ents, kd, k)
        L.materialize(chosen)
        for e in chosen:
            if time.time() > t0 + RECORD_BUDGET:
                res['errors'].append('record budget reached')
                break
            if not e.get('path') or e['kind'] not in READERS:
                continue
            try:
                r = C.with_timeout(READERS[e['kind']], e['path'], seconds=240)
            except Exception as ex:  # noqa: BLE001
                r = {'error': repr(ex)[:160]}
            if e['kind'] == 'readme':
                res['texts'][e['v'][-120:]] = (r or {}).get('text', '')[:60_000]
                continue
            res['samples'].append({'kind': e['kind'], 'v': e['v'][-200:], 'size': e['size'], 'r': r})
        res['state'] = 'scanned'
    except Exception as ex:  # noqa: BLE001
        res['state'] = 'error'
        res['errors'].append(repr(ex)[:300])
    finally:
        shutil.rmtree(work, ignore_errors=True)
    res['seconds'] = round(time.time() - t0, 1)
    return res


def main(argv):
    targets, outdir = argv[:2]
    shard = None
    if '--shard' in argv:
        i, n = argv[argv.index('--shard') + 1].split('/')
        shard = (int(i), int(n))
    only = [argv[i + 1] for i, a in enumerate(argv) if a == '--cid']
    rows = [json.loads(ln) for ln in open(targets)]
    if only:
        rows = [r for r in rows if r['cid'] in only]
    if shard:
        asg = C.shard_assign(rows, shard[1])
        rows = [r for r in rows if asg[r['cid']] == shard[0]]
    os.makedirs(os.path.join(outdir, 'rec'), exist_ok=True)
    for r in rows:
        dst = os.path.join(outdir, 'rec', oc.safe_cid(r['cid']) + '.json')
        if os.path.exists(dst) and '--redo' not in argv:
            try:
                if json.load(open(dst)).get('code') == CODE_TAG:
                    print('skip', r['cid'], flush=True)
                    continue
            except Exception:  # noqa: BLE001
                pass
        t0 = time.time()
        res = scan_record(r)
        json.dump(res, open(dst + '.tmp', 'w'), default=str)
        os.replace(dst + '.tmp', dst)
        print(f"{r['cid']}\t{res.get('state')}\tkinds={res.get('kinds')}\t{time.time() - t0:.0f}s", flush=True)


if __name__ == '__main__':
    main(sys.argv[1:])
