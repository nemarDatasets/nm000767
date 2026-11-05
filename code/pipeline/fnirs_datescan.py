#!/usr/bin/env python3
"""dep1024d date + header scan (read-only). For every text file of a tree (or of a file list) count date strings whose DAY is not 01
with the dep1024b_datescrub patterns (dd Mon yyyy, Mon dd yyyy, yyyy-mm-dd, dd/mm/yyyy, compact yyyymmdd) plus dd.mm.yy(yy);
read EDF headers (patient, recording, startdate) and BrainVision .vmrk 'New Segment' timestamps. Matched values are NEVER printed:
only file, pattern name and count.  Usage: dep1024d_datescan.py <tree> [--files listfile]
Prints DATESCAN hits=<n> files=<m> edf_bad=<k> and exits 0.
Allowlist (exact literal only, no pattern widening): the campaign directory name 'ieeg-nemar-20261005' (our packaging text in
nm000516/nm000470 provenance lines; not a recording or personal date) is blanked before matching (dep1024d restart, 24 Oct)."""
import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, "/voyager/ceph/groups/sdp190/bpinto/ieeg-nemar-20261005/harness")
from dep1024b_datescrub import PATS

T = sys.argv[1].rstrip("/")
files = None
if "--files" in sys.argv:
    files = [l.strip() for l in open(sys.argv[sys.argv.index("--files") + 1]) if l.strip()]
NAMES = ["dd_Mon_yyyy", "Mon_dd_yyyy", "iso", "dd/mm/yyyy", "compact_yyyymmdd"]
DOT = re.compile(r"(?<![\d.])(\d{2})\.(\d{2})\.(\d{2}|\d{4})(?![\d.])")
TEXT = (".json", ".tsv", ".txt", ".md", ".csv", ".vhdr", ".vmrk", ".py", ".m", ".log", ".xml", ".ccf", ".html", ".bidsignore")
BIN_SKIP = (".eeg", ".edf", ".nii", ".gz", ".mat", ".fif", ".dat", ".bdf", ".xdf", ".npy", ".npz", ".zip", ".png", ".jpg", ".pdf")


def is_text(p):
    b = os.path.basename(p)
    return b in ("README", "CHANGES", "LICENSE") or b.endswith(TEXT)


def walk():
    if files is not None:
        for f in files: yield os.path.join(T, f)
        return
    for dp, dn, fn in os.walk(T):
        dn[:] = [d for d in dn if d not in (".git", ".nemar")]
        for f in fn: yield os.path.join(dp, f)


hits = 0; hfiles = 0; edf_bad = 0; nedf = 0; ntext = 0
for p in walk():
    rel = os.path.relpath(p, T)
    if not os.path.isfile(p): continue
    if p.endswith(".edf"):
        nedf += 1
        h = open(p, "rb").read(256).decode("latin-1")
        pat, rec, sd = h[8:88].strip(), h[88:168].strip(), h[168:176]
        ok_pat = pat == "" or pat.split()[0:4] == ["X", "X", "X", "X"] or set(pat.replace(" ", "")) <= {"X"}
        ok_rec = rec == "" or rec.startswith("Startdate X") or set(rec.replace(" ", "")) <= {"X"}
        ok_sd = sd.startswith("01.")
        if not (ok_pat and ok_rec and ok_sd):
            edf_bad += 1; print(f"EDF_BAD {rel} patient_ok={ok_pat} recording_ok={ok_rec} startday01={ok_sd}")
        continue
    if p.endswith(BIN_SKIP) or not is_text(p): continue
    ntext += 1
    t = open(p, "rb").read().decode("utf-8", "replace")
    t = t.replace("ieeg-nemar-20261005", "ieeg-nemar-CAMPAIGN")
    # fNIRS lane (05 Nov): numeric TSV cells (onsets/durations like 58.20800931) are not dates; DOIs carry posting dates
    if p.endswith(".tsv"):
        t = "\n".join("\t".join("" if re.fullmatch(r"[-+]?\d+(\.\d+)?([eE][-+]?\d+)?", c.strip()) else c for c in l.split("\t")) for l in t.splitlines())
    t = re.sub(r"\b10\.\d{4,9}/[^\s\"'<>]+", " ", t)
    c = {}
    for (pat, _), nm in zip(PATS, NAMES):
        for m in pat.finditer(t):
            s = m.group(0)
            if not (s.endswith("01") or s.startswith("01") or " 01" in s or "-01" in s or "/01/" in s[:6]):
                c[nm] = c.get(nm, 0) + 1
    for m in DOT.finditer(t):
        dd, mm = int(m.group(1)), int(m.group(2))
        if 1 <= mm <= 12 and 2 <= dd <= 31: c["dd.mm.yy"] = c.get("dd.mm.yy", 0) + 1
    if p.endswith(".vmrk"):
        for l in t.splitlines():
            if "New Segment" in l:
                f = l.split(",")
                ts = f[-1].strip() if len(f) >= 6 else ""
                if re.fullmatch(r"\d{14,20}", ts) and ts[6:8] != "01": c["vmrk_new_segment"] = c.get("vmrk_new_segment", 0) + 1
    if c:
        hfiles += 1; hits += sum(c.values()); print(f"DATE_HIT {rel} " + " ".join(f"{k}={v}" for k, v in sorted(c.items())))
print(f"DATESCAN hits={hits} files={hfiles} text_files={ntext} edf={nedf} edf_bad={edf_bad}")
