"""Field extraction from open-access paper full text (JATS XML from Europe PMC, or plain text of an OA location).

extract(doc) -> {field: {'value': ..., 'src': 'paper: <section> [p<page>]', 'quote': '...'}}
doc = {'sections': [(section_title, text)], 'captions': [(kind, label, text)], 'license': str}
Conservative regex rules; every value keeps the sentence it came from.
"""
import re
import xml.etree.ElementTree as ET

NUMW = {w: i for i, w in enumerate('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen '
                                   'fifteen sixteen seventeen eighteen nineteen twenty'.split())}
NUMW.update({'thirty': 30, 'forty': 40, 'fifty': 50, 'sixty': 60, 'seventy': 70, 'eighty': 80, 'ninety': 90, 'hundred': 100})
_U = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine']
for _t in ('twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety'):
    for _i, _u in enumerate(_U):
        NUMW[f'{_t}-{_u}'] = NUMW[_t] + _i + 1
        NUMW[f'{_t} {_u}'] = NUMW[_t] + _i + 1
NUM = r'(?<![\w-])(\d{1,4}|' + '|'.join(sorted(NUMW, key=len, reverse=True)) + r')'


def num(s):
    s = s.lower()
    return int(s) if s.isdigit() else NUMW.get(s)


PEOPLE = r'(participants|subjects|volunteers|adults|children|infants|neonates|newborns|patients|students|individuals|' \
         r'healthy controls|controls|persons|people|toddlers|adolescents|men|women|dyads|pairs|families|mother-infant dyads|older adults)'


def sentences(text):
    return [s.strip() for s in re.split(r'(?<=[.;])\s+(?=[A-Z(])', text) if s.strip()]


# ---------------------------------------------------------------- JATS
def _txt(e):
    return re.sub(r'\s+', ' ', ''.join(e.itertext())).strip() if e is not None else ''


def parse_jats(xml):
    root = ET.fromstring(xml)
    doc = {'sections': [], 'captions': [], 'license': ''}
    front = root.find('front')
    if front is not None:
        ab = front.find('.//abstract')
        if ab is not None:
            doc['sections'].append(('Abstract', _txt(ab)))
        lic = front.find('.//permissions/license')
        if lic is not None:
            href = lic.get('{http://www.w3.org/1999/xlink}href') or ''
            doc['license'] = (href + ' ' + _txt(lic))[:400]

    def walk(sec, prefix):
        t = sec.find('title')
        title = (prefix + ' > ' if prefix else '') + (_txt(t) if t is not None else (sec.get('sec-type') or 'section'))
        paras = [_txt(p) for p in sec.findall('p')]
        if paras:
            doc['sections'].append((title, ' '.join(paras)))
        for s in sec.findall('sec'):
            walk(s, title)
    body = root.find('body')
    if body is not None:
        for s in body.findall('sec'):
            walk(s, '')
        loose = [_txt(p) for p in body.findall('p')]
        if loose:
            doc['sections'].append(('Body', ' '.join(loose)))
    back = root.find('back')
    if back is not None:
        for s in back.findall('.//sec'):
            t = s.find('title')
            doc['sections'].append(('Back > ' + (_txt(t) if t is not None else (s.get('sec-type') or 'section')),
                                    ' '.join(_txt(p) for p in s.findall('p'))))
        for n in back.findall('.//notes'):
            doc['sections'].append(('Back > notes', _txt(n)))
    for f in root.iter('fig'):
        doc['captions'].append(('figure', _txt(f.find('label')), _txt(f.find('caption'))))
    for t in root.iter('table-wrap'):
        doc['captions'].append(('table', _txt(t.find('label')), _txt(t.find('caption')) + ' || ' + _txt(t.find('table'))[:3000]))
    for s in root.iter('supplementary-material'):
        doc['captions'].append(('supplement', _txt(s.find('label')), _txt(s)))
    return doc


def text_doc(pages, kind):
    """pages: [str] (pdf pages) or [html_text]."""
    doc = {'sections': [], 'captions': [], 'license': ''}
    for i, t in enumerate(pages):
        doc['sections'].append((f'{kind} p{i + 1}' if kind == 'pdf' else kind, t))
    return doc


# ---------------------------------------------------------------- rules
METHODS = re.compile(r'method|participant|subject|sample|material|experiment|procedure|population|recruit|protocol|data (acquisition|collection|record)|'
                     r'design|setup|instrument|apparatus|measure|fnirs|nirs|recording|acquisition|abstract|data descriptor|dataset', re.I)
EXCL = re.compile(r'\b(exclud|remov|discard|dropp|reject|withdr|did not complete|incomplete|final (sample|dataset)|remaining|were retained|were included|'
                  r'included in (the )?(final|analys)|data (from|of) \d+)', re.I)


def _pick(field, out, value, sec, sent):
    if field not in out:
        out[field] = {'value': value, 'src': f'paper: {sec}', 'quote': sent[:240]}


def participants(doc, out):
    cands = []
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            for m in re.finditer(NUM + r'\s+(?:[A-Za-z\-]+\s+){0,3}?' + PEOPLE + r'\b', s, re.I):
                n = num(m.group(1))
                if not n or n > 5000 or (m.group(1).isdigit() and len(m.group(1)) == 4 and 1900 < n < 2100):
                    continue
                unit = m.group(2).lower()
                prio = 2
                pre, post = s[max(0, m.start() - 45):m.start()], s[m.end():m.end() + 45]
                if re.search(r'^\W*(were|was|had been|have been)?\s*(excluded|removed|discarded|rejected|dropped|withdr|did not|could not|failed|lost)', post, re.I) \
                        or re.search(r'(exclu\w+|remov\w+|discard\w+|reject\w+|withdr\w+|minimum of|at least|required|power analysis|between)\W+(\w+\W+){0,3}$', pre, re.I):
                    prio = 3
                elif re.search(r'(final|remaining|leaving|resulting|retained|left with|analy[sz]ed|included)\W+(\w+\W+){0,4}$', pre, re.I) \
                        or re.search(r'^\W*(were|was)?\s*(included|retained|remained|analy[sz]ed)', post, re.I):
                    prio = 1
                elif re.search(r'total of\W*$|^\W*(\w+\W+){0,3}(participated|took part|were recruited|were enrolled)', pre + ' ' + post, re.I):
                    prio = 1.8
                if sec == 'Abstract':
                    prio += 0.5
                if re.search(r'participant|subject|sample|population|recruit', sec, re.I):
                    prio -= 0.3
                cands.append((prio, n, unit, sec, s))
            for m in re.finditer(r'\bN\s*=\s*(\d{1,4})\b', s):
                pre = s[max(0, m.start() - 45):m.start()]
                cands.append((1 if re.search(r'leaving|final|remaining|resulting', pre, re.I) else 2.2, int(m.group(1)), 'N=', sec, s))
    if cands:
        cands.sort(key=lambda c: (c[0], -c[1]))
        best = cands[0]
        val = best[1]
        if best[2] in ('dyads', 'pairs', 'mother-infant dyads'):
            val = f'{best[1]} {best[2]}'
        _pick('participants_paper', out, val, best[3], best[4])
        stated = sorted({c[1] for c in cands if c[0] <= 2.5})
        out['participants_paper']['all_counts'] = stated[:8]


AGE_RANGE = re.compile(r'(?:aged|age[sd]?(?: range)?(?: between| from)?|ranging (?:in age )?from|between the ages of|years? of age|age:)\s*'
                       r'(?:from |of |between )?\(?(\d{1,2}(?:\.\d+)?)\s*(?:–|-|—|to|and)\s*(\d{1,3}(?:\.\d+)?)\s*(years|yrs|y|months|mo|weeks|days)?', re.I)
AGE_MEAN = [re.compile(r'(?:mean|average)\s*(?:\(?\s*±?\s*SD\s*\)?\s*)?age(?:\s*\(?\s*±?\s*SD\s*\)?)?\s*(?:of|was|=|:|,)?\s*(?:the participants\s*)?(?:was\s*)?(\d{1,2}(?:\.\d+)?)', re.I),
            re.compile(r'\bage[sd]?\b[^.;]{0,30}?\b(?:M|mean)\s*=\s*(\d{1,2}(?:\.\d+)?)', re.I),
            re.compile(r'(\d{1,2}\.\d{1,2})\s*(?:±|\+/-|\+-)\s*\d{1,2}(?:\.\d+)?\s*(?:years|yrs|y\b|months)', re.I),
            re.compile(r'aged\s*(\d{1,2}\.\d{1,2})\s*(?:±|\+/-)', re.I)]


def age(doc, out):
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            if 'age_range_paper' not in out:
                m = AGE_RANGE.search(s)
                if m:
                    a, b = float(m.group(1)), float(m.group(2))
                    unit_ok = bool(m.group(3)) or re.search(r'\bage|years? old|\byears\b', s, re.I)
                    if 0 <= a < b <= 110 and unit_ok and (a >= 1 or (m.group(3) or '').startswith(('mo', 'w', 'd'))):
                        _pick('age_range_paper', out, f'{m.group(1)}-{m.group(2)}' + (f' {m.group(3)}' if m.group(3) else ''), sec, s)
            if 'age_mean_paper' not in out:
                for rx in AGE_MEAN:
                    m = rx.search(s)
                    if m and re.search(r'\bage|year|\bold\b|month', s, re.I):
                        v = float(m.group(1))
                        if 0 < v < 100:
                            _pick('age_mean_paper', out, m.group(1), sec, s)
                            break


_SN = NUM[len('(?<![\\w-])'):] if NUM.startswith('(?<![\\w-])') else NUM
SEX_PAIR = [re.compile(r'\(?' + _SN + r'\s*(?:were\s*)?(females?|women|girls|F)\b[^.]{0,25}?' + _SN + r'\s*(males?|men|boys|M)\b', re.I),
            re.compile(r'\(?' + _SN + r'\s*(?:were\s*)?(males?|men|boys|M)\b[^.]{0,25}?' + _SN + r'\s*(females?|women|girls|F)\b', re.I),
            re.compile(r'(\d{1,4})\s*(F|M)\s*/\s*(\d{1,4})\s*(F|M)\b')]
SEX_N = re.compile(r'\b(males?|men|boys|females?|women|girls)\s*\(\s*n\s*=\s*(\d{1,4})\s*\)[^.]{0,30}?\b(males?|men|boys|females?|women|girls)\s*\(\s*n\s*=\s*(\d{1,4})\s*\)', re.I)
SEX_ONE = re.compile(r'\(?(\d{1,4})\s*(females?|women|girls|males?|men|boys)\b(?!\s*(dyads|pairs|couples))', re.I)


def sex(doc, out):
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            for rx in SEX_PAIR:
                m = rx.search(s)
                if m:
                    a, ua, b, ub = m.groups()
                    a, b = str(num(a)), str(num(b))
                    f = a if ua.lower().startswith(('f', 'w', 'g')) else b
                    mm = b if f == a else a
                    if ua.lower()[0] == ub.lower()[0]:
                        continue
                    _pick('sex_split_paper', out, f'{f}F/{mm}M', sec, s)
                    return
            m = SEX_N.search(s)
            if m:
                u1, n1, u2, n2 = m.groups()
                if u1.lower()[0] != u2.lower()[0]:
                    f, mm = (n1, n2) if u1.lower().startswith(('f', 'w', 'g')) else (n2, n1)
                    _pick('sex_split_paper', out, f'{f}F/{mm}M', sec, s)
                    return
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            m = SEX_ONE.search(s)
            if m and re.search(r'participant|subject|volunteer|aged|recruit|sample|adult|children|infant|patient', s, re.I):
                u = m.group(2).lower()
                _pick('sex_split_paper', out, f"{m.group(1)}{'F' if u.startswith(('f', 'w', 'g')) else 'M'} (one count stated)", sec, s)
                return


DEVICES = [('NIRx NIRSport2', r'NIRSport\s*2'), ('NIRx NIRSport', r'NIRSport(?!\s*2)'), ('NIRx NIRScout', r'NIRScout'),
           ('NIRx NIRScoutXP', r'NIRScoutX'), ('NIRx', r'\bNIRx\b'), ('Hitachi ETG-4000', r'ETG[- ]?4000'), ('Hitachi ETG-4100', r'ETG[- ]?4100'),
           ('Hitachi ETG-7100', r'ETG[- ]?7100'), ('Hitachi ETG-7000', r'ETG[- ]?7000'), ('Hitachi WOT', r'\bWOT[- ]?(100|200|220|HS)?\b'),
           ('Hitachi', r'\bHitachi\b'), ('Shimadzu LABNIRS', r'LABNIRS'), ('Shimadzu LIGHTNIRS', r'LIGHTNIRS|LightNIRS'),
           ('Shimadzu FOIRE-3000', r'FOIRE[- ]?3000'), ('Shimadzu OMM', r'OMM[- ]?(2001|3000)'), ('Shimadzu', r'\bShimadzu\b'),
           ('Artinis Brite', r'\bBrite\s*(23|24|MKII|Frontal)?\b'), ('Artinis OctaMon', r'OctaMon'), ('Artinis PortaLite', r'PortaLite'),
           ('Artinis OxyMon', r'OxyMon|Oxymon'), ('Artinis', r'\bArtinis\b'), ('Gowerlabs LUMO', r'\bLUMO\b'), ('Gowerlabs NTS', r'Gowerlabs\s*NTS|NTS optical'),
           ('Gowerlabs', r'Gowerlabs'), ('TechEn CW6', r'\bCW[- ]?6\b'), ('TechEn CW7', r'\bCW[- ]?7\b'), ('TechEn', r'TechEn'),
           ('ISS Imagent', r'Imagent'), ('Biopac fNIR', r'fNIR\s*(100|1000|1100|2000|Imager)|Biopac'), ('Kernel Flow', r'Kernel Flow'),
           ('OBELAB NIRSIT', r'NIRSIT'), ('Spectratech OEG', r'OEG[- ]?(16|SpO2|17)'), ('Cortivision Photon', r'Cortivision|PHOTON CAP'),
           ('Hamamatsu NIRO', r'NIRO[- ]?(200|300)'), ('Huichuang NirSmart', r'NirSmart|Huichuang'), ('Brainsight NIRS', r'Brainsight NIRS'),
           ('NIRSOptix/Brite', r'NIRSOptix'), ('Mendaera/others', r'$^')]


def device(doc, out):
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            if not re.search(r'nirs|near[- ]infrared|optical|optode|device|system|record|acquir|measur|instrument', s, re.I):
                continue
            for name, rx in DEVICES:
                if re.search(rx, s):
                    _pick('device_paper', out, name, sec, s)
                    return


def wavelengths(doc, out):
    rx3 = re.compile(r'\b(\d{3})\s*(?:nm)?\s*,\s*(\d{3})\s*(?:nm)?\s*,?\s*(?:and|&)\s*(\d{3})\s*nm')
    rx2 = re.compile(r'\b(\d{3})\s*(?:nm)?\s*(?:and|,|/|&|or)\s*(\d{3})\s*(?:-|\s)?nm')
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            for rx in (rx3, rx2):
                m = rx.search(s)
                if m:
                    v = [int(x) for x in m.groups()]
                    if all(600 <= x <= 1000 for x in v) and len(set(v)) == len(v):
                        _pick('wavelengths_paper', out, '; '.join(str(x) for x in sorted(v)), sec, s)
                        return


def fs(doc, out):
    rx = [re.compile(r'(?:sampl\w*\s*(?:rate|frequency)|sampling|acquired at|recorded at|sampled at|acquisition rate|frame rate)[^.;]{0,50}?(\d{1,4}(?:\.\d+)?)\s*(Hz|kHz)', re.I),
          re.compile(r'(\d{1,4}(?:\.\d+)?)\s*(Hz|kHz)\s*(?:sampling|sample rate|sampling rate|acquisition)', re.I)]
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            if not re.search(r'nirs|near[- ]infrared|optical|optode|hemodynamic|haemodynamic|NIRSport|ETG|channel|system|device', s, re.I):
                continue
            if re.search(r'\bEEG\b|electroenceph|ECG|EMG|eye[- ]track', s) and not re.search(r'nirs|optical', s, re.I):
                continue
            for r_ in rx:
                m = r_.search(s)
                if m:
                    v = float(m.group(1)) * (1000 if m.group(2).lower() == 'khz' else 1)
                    if v >= 100 and re.search(r'\b(EEG|ECG|EMG|EOG|electro\w+|eye[- ]track\w*|accelero\w+|audio)\b', s, re.I):
                        continue
                    if 0.5 <= v <= 1000:
                        _pick('fs_paper', out, f'{v:g}', sec, s)
                        return


def channels(doc, out):
    rxc = re.compile(r'(\d{1,3})\s*(?:measurement\s*|long[- ](?:separation|distance)\s*|source[- ]detector\s*|fNIRS\s*|NIRS\s*|optical\s*)?(?:channels|ch\b)', re.I)
    rxsd = [re.compile(r'(\d{1,3})\s*(?:light\s*)?(?:sources|emitters|transmitters|illuminators)\s*(?:and|,|&|/|×|x)\s*(\d{1,3})\s*(?:\w+\s*)?(?:detectors|receivers)', re.I),
            re.compile(r'(\d{1,3})\s*(?:\w+\s*)?(?:detectors|receivers)\s*(?:and|,|&|/|×|x)\s*(\d{1,3})\s*(?:light\s*)?(?:sources|emitters|transmitters)', re.I)]
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            if 'sources_detectors_paper' not in out:
                for i, r_ in enumerate(rxsd):
                    m = r_.search(s)
                    if m:
                        a, b = int(m.group(1)), int(m.group(2))
                        src, det = (a, b) if i == 0 else (b, a)
                        if 0 < src < 300 and 0 < det < 300:
                            _pick('sources_detectors_paper', out, f'{src}S/{det}D', sec, s)
                        break
            if 'channels_paper' not in out:
                m = rxc.search(s)
                if m and re.search(r'nirs|optode|source|detector|probe|cap|montage|channel', s, re.I) and not re.search(r'EEG channels|electrodes', s[max(0, m.start() - 30):m.end() + 10], re.I):
                    v = int(m.group(1))
                    if 1 < v < 1000:
                        _pick('channels_paper', out, v, sec, s)


def short_channels(doc, out):
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            if re.search(r'short[- ]?(separation|distance|channel|detector|SD)|\bSSCs?\b|\bSS channels?\b', s, re.I):
                if re.search(r'\b(no|without|not include|did not)\b[^.]{0,40}short', s, re.I):
                    _pick('short_channels_paper', out, 'no', sec, s)
                else:
                    m = re.search(r'(\d{1,2})\s*short', s, re.I)
                    _pick('short_channels_paper', out, 'yes' + (f' ({m.group(1)})' if m else ''), sec, s)
                return


def coords(doc, out):
    meth = []
    q = {}
    pats = [('digitizer', r'digiti[sz]\w*|Polhemus|Fastrak|FASTRAK|Patriot|Structure Sensor|photogrammetr|3D scan|neuronavigat|Zebris|Localite|ELPOS|Brainsight(?! NIRS)'),
            ('10-20/10-10 placement', r'\b10[-–/ ]?(20|10|5)\b\s*(international |EEG )?(system|positions?|coordinates|placement|landmarks)?|international 10'),
            ('template/registration', r'NIRS[_-]?SPM|\bNFRI\b|virtual registration|spatial registration|AtlasViewer|\bfOLD\b|Okamoto|Tsuzuki|probabilistic registration|Colin ?27|ICBM'),
            ('MNI', r'\bMNI\b|Montreal Neurological')]
    for sec, text in doc['sections']:
        if not METHODS.search(sec):
            continue
        for s in sentences(text):
            if not re.search(r'optode|probe|channel|position|coordinat|placed|cap|montage|landmark|register|localiz|digiti', s, re.I):
                continue
            for name, rx in pats:
                if name not in meth and re.search(rx, s):
                    meth.append(name)
                    q[name] = (sec, s)
    if meth:
        sec, s = q[meth[0]]
        out['coord_method_paper'] = {'value': '; '.join(meth), 'src': f'paper: {sec}', 'quote': s[:240]}
    rep = []
    for kind, label, cap in doc['captions']:
        if kind == 'table' and re.search(r'\bMNI\b|coordinates', cap, re.I) and re.search(r'channel|optode|source|detector', cap, re.I):
            rep.append(f'table ({label})')
        elif kind == 'figure' and re.search(r'(probe|optode|montage|channel|source|detector)s?\W+(\w+\W+){0,3}(layout|configuration|arrangement|placement|location|positions|map|setup|design)', cap, re.I):
            rep.append(f'figure ({label})')
        elif kind == 'supplement' and re.search(r'MNI|coordinates|optode|channel position', cap, re.I):
            rep.append(f'supplement ({label})')
    if rep:
        out['positions_reported_paper'] = {'value': '; '.join(dict.fromkeys(rep))[:200], 'src': 'paper: figure/table captions', 'quote': ''}


CLIN = [('stroke', r'\bstroke\b'), ('autism', r'autis|\bASD\b'), ('ADHD', r'\bADHD\b|attention[- ]deficit'), ('schizophrenia', r'schizophreni'),
        ('depression', r'\bdepress(ion|ive)\b|\bMDD\b'), ('bipolar disorder', r'bipolar'), ("Parkinson's disease", r'parkinson'),
        ("Alzheimer's disease/dementia", r'alzheimer|dementia'), ('mild cognitive impairment', r'mild cognitive impairment|\bMCI\b'),
        ('ALS/locked-in', r'amyotrophic|\bALS\b|locked[- ]in'), ('epilepsy', r'epilep'), ('traumatic brain injury', r'traumatic brain injur|\bTBI\b|concussion'),
        ('cerebral palsy', r'cerebral palsy'), ('multiple sclerosis', r'multiple sclerosis'), ('preterm', r'preterm|premature infant'),
        ('dyslexia', r'dyslexi'), ('anxiety', r'anxiety disorder|generali[sz]ed anxiety'), ('PTSD', r'\bPTSD\b|post-traumatic stress'),
        ('disorders of consciousness', r'disorders? of consciousness|vegetative|minimally conscious'), ('chronic pain', r'chronic pain|fibromyalg'),
        ('spinal cord injury', r'spinal cord injur'), ('hearing loss/cochlear implant', r'cochlear implant|hearing loss|deaf')]
TASKS = [('n-back', r'n-back|\b[0-3]-back'), ('finger tapping', r'finger[- ]tapping'), ('motor imagery', r'motor imagery'), ('motor execution', r'motor execution|hand grasp|hand-grip|handgrip|ball squeez'),
         ('Stroop', r'Stroop'), ('resting state', r'resting[- ]state|\bat rest\b'), ('verbal fluency', r'verbal fluency|\bVFT\b'),
         ('mental arithmetic', r'mental arithmetic|arithmetic task|serial subtraction'), ('walking/gait', r'walking|\bgait\b|treadmill'),
         ('hyperscanning', r'hyperscanning'), ('go/no-go', r'go/no-?go|go-nogo'), ('flanker', r'flanker'), ('oddball', r'oddball'),
         ('auditory stimulation', r'auditory (stimul|task)|speech perception|listening'), ('visual stimulation', r'checkerboard|visual stimul'),
         ('working memory', r'working memory'), ('emotion', r'emotion'), ('pain', r'\bpain\b'), ('driving', r'driving'), ('BCI', r'brain[- ]computer interface|\bBCI\b'),
         ('balance/posture', r'balance|postur'), ('naturalistic/video', r'naturalistic|movie|video watching'), ('reading', r'\breading\b'), ('sleep', r'\bsleep\b'),
         ('word-color', r'word[- ]colou?r'), ('breath holding', r'breath[- ]hold'), ('neurofeedback', r'neurofeedback')]


def clinical_tasks(doc, out, title=''):
    abstract = ' '.join(t for s, t in doc['sections'] if s == 'Abstract')[:6000]
    hay = (title or '') + ' ' + abstract
    cl = [n for n, rx in CLIN if re.search(rx, hay, re.I)]
    if cl:
        out['clinical_condition_paper'] = {'value': '; '.join(cl), 'src': 'paper: title/abstract', 'quote': ''}
    elif abstract and re.search(r'healthy|typical(ly)? develop|neurotypical', hay, re.I):
        out['clinical_condition_paper'] = {'value': 'healthy', 'src': 'paper: title/abstract', 'quote': ''}
    meth = ' '.join(t for s, t in doc['sections'] if METHODS.search(s))[:60000]
    tk = [n for n, rx in TASKS if re.search(rx, hay, re.I)] or [n for n, rx in TASKS if len(re.findall(rx, meth, re.I)) >= 2]
    if tk:
        out['tasks_paper'] = {'value': '; '.join(tk[:6]), 'src': 'paper: title/abstract' if re.search('|'.join(r for n, r in TASKS if n in tk), hay, re.I) else 'paper: methods', 'quote': ''}


def licence(doc, out):
    if doc.get('license'):
        t = doc['license']
        m = re.search(r'creativecommons\.org/licenses/([a-z\-]+)/(\d\.\d)', t, re.I)
        v = f'CC-{m.group(1).upper()}-{m.group(2)}' if m else t[:120]
        out['licence_paper'] = {'value': v, 'src': 'paper: JATS permissions/license (article licence)', 'quote': t[:200]}
    for sec, text in doc['sections']:
        if re.search(r'data availab|availability of data|data and code|data sharing|data records|code availab', sec, re.I):
            m = re.search(r'[^.]*(CC[- ]BY[^.\s,;)]*|CC0|Creative Commons[^.]*|public domain|ODbL|Open Data Commons[^.]*)[^.]*\.', text, re.I)
            if m:
                out['data_licence_paper'] = {'value': m.group(1)[:80], 'src': f'paper: {sec}', 'quote': m.group(0)[:240]}
            out['data_availability_paper'] = {'value': text[:300], 'src': f'paper: {sec}', 'quote': ''}
            break


def extract(doc, title=''):
    out = {}
    for fn in (participants, age, sex, device, wavelengths, fs, channels, short_channels, coords, licence):
        try:
            fn(doc, out)
        except Exception as e:  # noqa: BLE001
            out.setdefault('_errors', []).append(f'{fn.__name__}: {e!r}'[:120])
    clinical_tasks(doc, out, title)
    # cross-check: a complete sex split whose sum is one of the stated counts wins over a smaller count
    sx = (out.get('sex_split_paper') or {}).get('value', '')
    m = re.match(r'(\d+)F/(\d+)M$', str(sx))
    pp = out.get('participants_paper')
    if m and pp and isinstance(pp.get('value'), int):
        tot = int(m.group(1)) + int(m.group(2))
        if tot > pp['value'] and tot in (pp.get('all_counts') or []):   # only lifts a too-small count (excluded/subgroup)
            pp['value'] = tot
            pp['src'] += ' (= sex split total)'
    return out
