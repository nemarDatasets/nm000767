#!/usr/bin/env bash
# fnirs_deposit.sh = copy of ieeg-nemar-20261005/harness/dep1103finish_new.sh for lane fnirs-bids-1104 (Bruno 4 Nov 21:33 UTC:
# convert all fNIRS datasets, one code_review_expert per dataset, upload to NEMAR PRIVATE). Changes: work dir R6/work/<ID>
# (WID passed to the shared upload wrapper as ../../fnirs-bids-20261104/work/<ID>), no conversion step (the tree was converted,
# gated and reviewed before; requires R6/work/<ID>/REVIEW_PASS and conv/gate_report.json verdict GATE_OK), gate adds the fNIRS
# SNIRF/HDF5 privacy screen (fnirs_bids.privacy with forbidden tokens), dedupe terms from the plan row, VERIFY_OK markers go to
# R6/events (not the iEEG lane_events). Chain: re-gate -> dedupe -> live gate pre -> create -> mku1024 S3 upload with sha256
# read-back -> nemar-cli finish -> live gate post -> verify -> full sha256 read-back -> VERIFY_OK.
# Never files a publication request, never tags/releases/renames/changes visibility, deletes nothing. DRYRUN=1 stops after dedupe.
# Usage: fnirs_deposit.sh <ID> <snapdir>   Status: R6/work/<ID>/deposit/fnirs_deposit.status (last line DEP_DONE <nm> <sha> | DEP_HOLD | DEP_FAIL)
set -uo pipefail
ROOT=/voyager/ceph/groups/sdp190/bpinto/ieeg-nemar-20261005; cd $ROOT
R6=/voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104
ID=$1; SNAP=$2; WID=../../fnirs-bids-20261104/work/$ID; W=$R6/work/$ID; T=$W/bids; D=$W/deposit; mkdir -p $W $D; ST=$D/fnirs_deposit.status
# fb 05 Nov 03:15: own scratch dir for mku1024 per slot (slots of one deposit Job share /work; verify batches /work/mk_vb_<n> collided -> readfail)
export MK_WORK=/work/mkw_$ID; mkdir -p $MK_WORK
[ "$(readlink -f $ROOT/work/$WID)" = "$(readlink -f $W)" ] || { echo "WID does not resolve to W"; exit 2; }
PY=$ROOT/env/bin/python; H=$ROOT/harness
SHORT=fnirs-$ID
mapfile -t PL < <($PY - "$R6/plan/plan.tsv" "$ID" <<'PYP'
import csv,sys,re
for r in csv.DictReader(open(sys.argv[1]),delimiter='\t'):
    if r['id']==sys.argv[2]:
        c=list(csv.DictReader(open('/voyager/ceph/groups/sdp190/bpinto/fnirs500-20261103/census/fnirs_datasets_papers.csv')))
        row=[x for x in c if x['cid']==r['cid']][0]
        doi=row['doi'] if row['doi']!='unknown' else ''
        idp=r['cid'].split(':',1)[-1]
        t=re.sub(r'\s+',' ',row['dataset_title']).strip()
        try:
            import json as _j
            t=_j.load(open(f"/voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104/work/{sys.argv[2]}/bids/dataset_description.json"))['Name'].replace(' (fNIRS)','')
        except Exception: pass
        print((f"https://doi.org/{doi} " if doi else (row['url']+' '))+f"({row['repository']} {idp}, {t[:120]}; licence {row['licence']}: private copy, not for redistribution)")
        print(idp); print(doi or idp); print(t[:60])
PYP
)
UP=${PL[0]:-}; TERMS=("${PL[1]:-}" "${PL[2]:-}" "${PL[3]:-}")
[ -n "$UP" ] && [ -n "${TERMS[0]}" ] || { echo "plan row not found for $ID"; exit 2; }
LOCKD=$ROOT/work/_deposit1022_gates; mkdir -p $LOCKD
say(){ echo "$(date -u +%FT%TZ) ${JOB_NAME:-?} $*" | tee -a $ST; }
hold(){ say "DEP_HOLD $*"; exit 4; }
lock(){ # take one of max 4 shared live-gate slots
  local me=$LOCKD/fnirs1104-$ID-$1-$(date +%s%N)
  for i in $(seq 1 240); do
    n=$(ls -1 $LOCKD 2>/dev/null | grep -v -E '\.released|^README' | wc -l)
    if [ "$n" -lt 4 ] && mkdir $me 2>/dev/null; then
      echo "${JOB_NAME:-?} $ID $1 $(date -u +%FT%TZ)" > $me/owner
      n2=$(ls -1 $LOCKD | grep -v -E '\.released|^README' | wc -l)
      [ "$n2" -le 4 ] && { LOCKME=$me; return 0; }
      mv $me $me.released; fi
    sleep $((20 + RANDOM % 20)); done
  hold "no live-gate slot free after 2 h"; }
unlock(){ [ -n "${LOCKME:-}" ] && mv $LOCKME $LOCKME.released 2>/dev/null; LOCKME=""; }
trap unlock EXIT
say "START $ID (fnirs_deposit) up=$UP"
# dep1024d(from c): every git started by this Job (nemar-cli, git-annex, mku) runs with auto gc/maintenance off, also before .git exists
export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_0=gc.auto GIT_CONFIG_VALUE_0=0 GIT_CONFIG_KEY_1=maintenance.auto GIT_CONFIG_VALUE_1=false
# ---- markers / existing id
[ -e $ROOT/PUBLICATION_HOLD ] || hold "PUBLICATION_HOLD missing"
[ -e $W/NEVER_PUBLISH ] || echo "fnirs-bids-1104 $(date -u +%FT%TZ): private NEMAR deposit (Bruno 4 Nov 2026 fNIRS lane), never publish" > $W/NEVER_PUBLISH
[ -d $W/PUBLISH_ONCE.d ] || mkdir $W/PUBLISH_ONCE.d
[ -z "$(ls -A $W/PUBLISH_ONCE.d)" ] || hold "PUBLISH_ONCE.d not empty"
[ -e $W/PUBLISH_DISABLED ] || echo "fnirs-bids-1104 $(date -u +%FT%TZ): private deposit, never publish" > $W/PUBLISH_DISABLED
[ -e $W/UPLOADED_PRIVATE ] && [ -e $W/VERIFY_OK ] && { say "DEP_DONE already (UPLOADED_PRIVATE + VERIFY_OK) $(cat $W/NEMAR_ID)"; exit 0; }
RESUME=0
if [ -e $W/NEMAR_ID ] || [ -e $T/.nemar ]; then
  [ -e $D/UPLOAD_STARTED ] || hold "NEMAR_ID/.nemar exists but this chain never started an upload: $(cat $W/NEMAR_ID 2>/dev/null)"
  RESUME=1; say "resume: existing $(cat $W/NEMAR_ID 2>/dev/null)"
fi
source $H/laneM_env.sh >/dev/null 2>&1
laneM_setup_home
export PATH="/home/bpinto/bin:/home/bpinto/bin/bun/bin:$PATH"
clean(){ grep -v -E "Update available|bun update|Run: bun|^─|───"; }
# the pod mounts only .../sdp190/bpinto: group quota 219,902,325,555,200 B (login-node xattr of sdp190, 2026-10-22); bpinto rbytes = group rbytes
quota_free(){ $PY -c "import os;g='/voyager/ceph/groups/sdp190';b=g+'/bpinto'
try: q=int(os.getxattr(g,'ceph.quota.max_bytes')); u=int(os.getxattr(g,'ceph.dir.rbytes'))
except Exception: q=219902325555200; u=int(os.getxattr(b,'ceph.dir.rbytes'))
print(q-u)"; }
F0=$(quota_free); say "quota free bytes=$F0"
[ "$F0" -gt 3000000000000 ] || hold "quota free $F0 < 3 TB"
# ---- converted + gated + reviewed before this chain (no conversion here)
if [ $RESUME = 0 ]; then
  [ -e $W/REVIEW_PASS ] || hold "no REVIEW_PASS (code review verdict PASS required)"
  grep -q '"verdict": "GATE_OK"' $W/conv/gate_report.json || hold "conv/gate_report.json is not GATE_OK"
  [ $W/REVIEW_PASS -nt $W/conv/gate_report.json ] || hold "REVIEW_PASS older than the gate report (tree changed after the review)"
  [ -e $W/CONVERTED ] || date -u +%FT%TZ > $W/CONVERTED
fi
NL=$(find $T -path $T/.git -prune -o -type f -links +1 -print | wc -l)
say "tree multi-link files=$NL (expected 0: fresh conversion)"
# ---- gate (skipped when work/<ID>/GATE already says OK and is newer than CONVERTED: same tree, gate already passed in this chain)
if [ $RESUME = 0 ] && grep -q '^OK' $W/GATE 2>/dev/null && [ $W/GATE -nt $W/CONVERTED ]; then
  say "gate: already OK ($(cut -c1-80 $W/GATE)); tree unchanged since CONVERTED"
elif [ $RESUME = 0 ]; then
  RG=$D/gate; mkdir -p $RG
  "$ROOT/env/bin/bids-validator-deno" "$T" --json > $RG/validate.json 2>$RG/validate.log
  NERR=$($PY -c "import json;d=json.load(open('$RG/validate.json'));print(sum(1 for i in d['issues']['issues'] if i.get('severity')=='error'))" 2>/dev/null || echo PARSE_FAIL)
  $PY -c "import json,collections;d=json.load(open('$RG/validate.json'));c=collections.Counter((i.get('severity'),i.get('code')) for i in d['issues']['issues']);print(dict(c))" > $RG/codes.txt 2>&1
  "$WRAP" bash -c "export PATH=$TOOLS/gitshim:\$PATH; $NEMAR dataset validate '$T'" < /dev/null > $RG/nemar_validate.log 2>&1; NVRC=$?
  $PY $H/dabiconv_L4_privacy.py $T $RG > $RG/privacy.log 2>&1
  PF=$(grep -o "PRIVACY_FINDINGS [0-9]*" $RG/privacy.log | awk '{print $2}')
  $PY $H/ebrconv_privacy_bin.py $T $RG > $RG/privacy_bin.log 2>&1
  PB=$(grep -o "PRIVACY_BIN_FINDINGS [0-9]*" $RG/privacy_bin.log | awk '{print $2}')
  # dep1023e/dep1024b: strings inside MAT files (v5 + HDF5) are not read by the two privacy scanners (hoy cfg paths held recording dates)
  # dep1027herff: MAT strings over the WHOLE tree (no MAT expected in these drafts; the count of .mat files is logged)
  NMAT=$(find $T -path $T/.git -prune -o -iname '*.mat' -print | wc -l)
  $PY $H/dep1023e_matstrscan.py $T > $RG/matstr.log 2>&1
  MS=$(grep -o "DISTINCT [0-9]*" $RG/matstr.log 2>/dev/null | awk '{print $2}'); MS=${MS:-x}; say "matstr: mat_files=$NMAT $(tail -1 $RG/matstr.log | cut -c1-200)"
  RT=$($PY -c "import json;print(json.load(open('$T/code/summary.json'))['rt_all'])" 2>/dev/null)
  PSNAP=$R6/code/$($PY -c "import json;print(json.load(open('$T/code/summary.json'))['converter_commit'])" 2>/dev/null); [ -d "$PSNAP/scripts" ] || PSNAP=$SNAP   # privacy rules of the converter that wrote the tree
  ( cd $PSNAP/scripts && $PY -m fnirs_bids.privacy $T $RG/fnirs_privacy.json --tokens $W/conv/forbidden_tokens.txt ) > $RG/fnirs_privacy.log 2>&1
  FP=$(grep -o "FNIRS_PRIVACY_FINDINGS [0-9]*" $RG/fnirs_privacy.log | awk '{print $2}'); say "fnirs privacy: $(tail -1 $RG/fnirs_privacy.log | cut -c1-200)"
  $PY $R6/bin/fnirs_datescan.py $T > $RG/datescan.log 2>&1
  DS=$(grep -o "DATESCAN hits=[0-9]*" $RG/datescan.log | cut -d= -f2); EB=$(grep -o "edf_bad=[0-9]*" $RG/datescan.log | cut -d= -f2)
  say "datescan: $(tail -1 $RG/datescan.log)"
  say "gate: deno_errors=$NERR codes=$(cut -c1-300 $RG/codes.txt) nemar_validate_rc=$NVRC privacy=${PF:-none} privacy_bin=${PB:-none} matstr=$MS readback=$RT"
  [ "$NERR" = 0 ] && [ "$NVRC" = 0 ] && [ "${PF:-x}" = 0 ] && [ "${PB:-x}" = 0 ] && [ "$MS" = 0 ] && [ "$RT" = True ] && [ "${FP:-x}" = 0 ] && [ "${DS:-x}" = 0 ] && [ "${EB:-x}" = 0 ] || { echo "FAIL $(date -u +%FT%TZ) deno=$NERR nemar=$NVRC privacy=$PF privacy_bin=$PB rt=$RT fnirs_privacy=$FP datescan=$DS edf_bad=$EB" > $W/GATE; hold "gate failed"; }
  echo "OK $(date -u +%FT%TZ) deno=0 nemar_validate=0 privacy=0 privacy_bin=0 matstr=0 datescan=0 edf_bad=0 readback=True fnirs_privacy=0" > $W/GATE
fi
NF=$(find $T -path $T/.git -prune -o -path $T/.nemar -prune -o \( -type f -o -type l \) -print | wc -l); SZ=$(du -sbL --exclude=.git $T | awk '{print $1}')
say "tree files=$NF bytes=$SZ"
[ "$SZ" -lt 2000000000000 ] || hold "tree > 2 TB: tell Main first"
# ---- duplicate check
if [ $RESUME = 0 ]; then
DUP=$D/dupcheck.txt; : > $DUP
for f in $ROOT/work/*/NEMAR_ID $ROOT/work/*/*/NEMAR_ID $R6/work/*/NEMAR_ID; do dd=$(dirname $f); [ "$dd" = "$W" ] && continue
  for s in "${TERMS[@]:0:3}"; do grep -qs -F "$s" $dd/bids/README $dd/bids/dataset_description.json && echo "WORKDIR_HIT $dd $(cat $f) term=$s" >> $DUP; done; done
$PY - $D/nemar_api_datasets.json <<'PYX' || true
import json,sys,time,urllib.request
rows=[];off=0;tot=None
while tot is None or off<tot:
    for i in range(8):
        try: d=json.load(urllib.request.urlopen(f"https://api.nemar.org/datasets?limit=200&offset={off}",timeout=120)); break
        except Exception as e: time.sleep(15)
    else: sys.exit(1)
    rows+=d["datasets"];tot=d["total_count"];off+=200
    if not d["datasets"]: break
json.dump({"datasets":rows,"total_count":tot},open(sys.argv[1],"w"))
PYX
for s in "${TERMS[@]}"; do echo "=== nemar search: $s" >> $DUP; timeout 90 $NEMAR dataset search "$s" --limit 10 2>&1 | clean >> $DUP; done
$PY - $D/nemar_api_datasets.json "${TERMS[@]}" >> $DUP 2>&1 <<'PYX'
import json,sys
try: d=json.load(open(sys.argv[1]))
except Exception as e: print("API_LIST_ERR",e); sys.exit()
rows=d.get("datasets") or []
print("API_LIST_N",len(rows))
for r in rows:
    s=json.dumps(r).lower()
    for t in sys.argv[2:]:
        if t.lower() in s: print("API_HIT",t,r.get("dataset_id") or r.get("id"),str(r.get("name") or r.get("title"))[:120])
PYX
REV=$(grep -oE "^nm0[0-9]{5}" $D/dup_reviewed.txt 2>/dev/null | tr '\n' '|')
HITS=$(grep -E "^API_HIT" $DUP | grep -oE "nm0[0-9]{5}" | sort -u | grep -v -E "^(${REV}none)$" | tr '\n' ' ')
# nemar search is semantic (different unrelated ids on every call, 2026-10-22 s154 runs): a search hit blocks only when its
# listed name contains one of the search terms; all other search ids are logged as fuzzy. The full API listing match blocks.
TRE=$(printf '%s|' "${TERMS[@]}" | sed 's/|$//; s/[.[\*^$()+?{}]/\\&/g')
SHITS=$(grep -v -E "^(API_|===)" $DUP | grep -E "nm0[0-9]{5}" | grep -i -E "$TRE" | grep -oE "nm0[0-9]{5}" | sort -u | grep -v -E "^(${REV}none)$" | tr '\n' ' ')
FUZZ=$(grep -v -E "^(API_|===)" $DUP | grep -oE "nm0[0-9]{5}" | sort -u | tr '\n' ' ')
say "dupcheck fuzzy search ids (names do not contain the terms; not blocking): $FUZZ"
say "dupcheck: $(grep -o 'API_LIST_N [0-9]*' $DUP) workdir_hits=$(grep -c WORKDIR_HIT $DUP) api='${HITS}' search='${SHITS}' reviewed='${REV}'"
NLS=$(grep -o 'API_LIST_N [0-9]*' $DUP | awk '{print $2}'); [ "${NLS:-0}" -ge 300 ] || hold "NEMAR API listing failed or short (n=${NLS:-none})"
# dep1024d(from c): cached PRIVATE inventory (work/dep1023e/privinv: private_inventory.json + dd/<nm>.{json,README}); no GitHub calls
# dep1025a: + work/dep1025a/privinv_new = dataset_description/README of the 13 private repos created after that cache (nm000601-nm000614, fetched 25 Oct 03:4xZ)
PIV=$ROOT/work/dep1023e/privinv
for s in "${TERMS[@]}"; do grep -l -i -F "$s" $PIV/private_inventory.json $PIV/dd/* $ROOT/work/dep1025a/privinv_new/* $ROOT/work/dep1027lit/privinv_new/* $ROOT/work/dep1027herff/privinv_new/* 2>/dev/null | sed "s#^#PRIVINV_HIT term=$s file=#" >> $DUP; done
PIH=$(grep PRIVINV_HIT $DUP | grep -oE "nm0[0-9]{5}" | sort -u | grep -v -E "^(${REV}none)$" | tr '\n' ' ')
say "dupcheck private inventory (cached, $(ls $PIV/dd 2>/dev/null | wc -l) files): hits='${PIH}' $(grep -c PRIVINV_HIT $DUP) lines"
[ -z "$PIH" ] && ! grep PRIVINV_HIT $DUP | grep -q private_inventory.json || hold "private inventory mentions this dataset: $PIH (see $DUP)"
# dep1027herff: lane_events markers (another lane already verified this source?) - names + content
EV0=$ROOT/work/ieegorg_nemar/lane_events
for s in "${TERMS[@]}" "$SHORT"; do grep -l -i -F "$s" $EV0/* 2>/dev/null | sed "s#^#LANE_EVENT_HIT term=$s file=#" >> $DUP; done
ls $EV0 2>/dev/null | grep -i -F "$SHORT" | sed "s#^#LANE_EVENT_HIT name=#" >> $DUP
say "dupcheck lane_events ($(ls $EV0 | wc -l) markers): $(grep -c LANE_EVENT_HIT $DUP) hits"
grep -q LANE_EVENT_HIT $DUP && hold "lane_events mentions this dataset (see $DUP)"
WDH=$(grep WORKDIR_HIT $DUP | grep -oE "nm0[0-9]{5}" | sort -u | grep -v -E "^(${REV}none)$" | tr '\n' ' ')
[ -z "$WDH" ] || hold "another work dir mentions this dataset: $WDH (see $DUP; reviewed ids go to $D/dup_reviewed.txt)"
[ -z "$HITS$SHITS" ] || hold "dupcheck needs review: $HITS $SHITS (add reviewed ids to $D/dup_reviewed.txt)"
fi
[ "${DRYRUN:-0}" = 1 ] && { say "DRYRUN stop after gate + dedupe (nothing created)"; exit 0; }
# ---- live gate pre
lock pre
if [ $RESUME = 0 ]; then bash $H/ieegorg_nemar_livegate_v1103.sh $W NEW pre > $D/livegate_pre.log 2>&1 || { unlock; hold "livegate pre: $(tail -1 $D/livegate_pre.log)"; }
else bash $H/ieegorg_nemar_livegate_v1103.sh $W $(cat $W/NEMAR_ID) pre-resume > $D/livegate_pre.log 2>&1 || { unlock; hold "livegate pre-resume: $(tail -1 $D/livegate_pre.log)"; }; fi
unlock
say "livegate pre: $(tail -1 $D/livegate_pre.log)"
# ---- upload (create once; resumes the same id)
echo "fnirs-bids-1104 $(date -u +%FT%TZ) gate=$(cut -c1-60 $W/GATE) dup_clear=1" > $W/GATE_OK
DESCF=$D/desc.txt; $PY -c "import json;print(json.load(open('$T/dataset_description.json'))['Name'])" > $DESCF
date -u +%FT%TZ >> $D/UPLOAD_STARTED
if [ ! -e $W/NEMAR_ID ]; then
  say "create: dabiconv_L1_upload_job.sh $WID MAXTRY=1 (KEY=retained AFFIRM=1) upstream=$UP"
  KEY=retained AFFIRM=1 MAXTRY=1 bash $H/dabiconv_L1_upload_job.sh $WID $T 8 "$UP" $DESCF > $D/upload_create.log 2>&1; urc=$?
  say "create rc=$urc nm=$(cat $W/NEMAR_ID 2>/dev/null || echo none) $(grep -E 'DONE|INCOMPLETE|ABORT|WARNING|attempt 1: rc' $D/upload_create.log | tail -1)"
  [ -s $W/NEMAR_ID ] || { say "DEP_FAIL create: no NEMAR_ID after the first nemar-cli upload (see $D/upload_create.log)"; exit 5; }
fi
NM=$(cat $W/NEMAR_ID)
# dep1024d(from c): never let a detached git maintenance/gc/repack run in this repo (CephFS; Main lead 24 Oct)
say "git config: $("$WRAP" bash -c "export PATH=$TOOLS/gitshim:\$PATH; cd '$T' && git config gc.auto 0 && git config maintenance.auto false && echo gc.auto=\$(git config --get gc.auto) maintenance.auto=\$(git config --get maintenance.auto)" 2>&1 | tail -1)"
# fb 05 Nov: the first nemar-cli upload can stop before the nemar-s3 special remote exists (e.g. 'Could not get upload
# credentials: Internal Server Error'); mku1024 needs git-annex:remote.log, so resume nemar-cli once (same id) first
if ! "$WRAP" bash -c "export PATH=$TOOLS/gitshim:\$PATH; cd '$T' && git cat-file -e git-annex:remote.log" >/dev/null 2>&1; then
  say "no nemar-s3 remote yet (git-annex:remote.log missing): nemar-cli resume once before mku"
  KEY=retained AFFIRM=1 MAXTRY=1 bash $H/dabiconv_L1_upload_job.sh $WID $T 8 "$UP" $DESCF > $D/upload_resume0.log 2>&1
  say "resume0 rc=$? $(grep -E 'DONE|INCOMPLETE|ABORT|credentials' $D/upload_resume0.log | tail -1)"
fi
# ---- S3 upload of every missing / wrong-size key with the missing-keys uploader (sha256 read-back + setpresentkey)
say "mku: mku1024.sh $ID $NM $T $W/mku1024 (scan,upload,register,check)"
bash $H/mku1024.sh $ID $NM $T $W/mku1024 --phases scan,upload,register,check --up-par 2 --ver-par 2 --conc 16 --part 64 --numworkers 32 > $D/mku.log 2>&1; mrc=$?
say "mku rc=$mrc $(tail -1 $W/mku1024/MK_OK 2>/dev/null || tail -1 $W/mku1024/MK_HOLD 2>/dev/null)"
[ $mrc = 0 ] && [ -e $W/mku1024/MK_OK ] || hold "mku1024 did not finish OK (see $W/mku1024/mku.log)"
# ---- nemar-cli finish (resume the same id: commit/push, nothing left to copy, git-annex branch push, status read)
say "finish: dabiconv_L1_upload_job.sh $WID resume MAXTRY=3"
KEY=retained AFFIRM=1 MAXTRY=3 bash $H/dabiconv_L1_upload_job.sh $WID $T 8 "$UP" $DESCF > $D/upload.log 2>&1; urc=$?
say "finish rc=$urc nm=${NM:-none} $(grep -E 'DONE|INCOMPLETE|ABORT|WARNING' $D/upload.log | tail -1)"
[ $urc = 0 ] || { say "DEP_FAIL finish rc=$urc"; exit 5; }
# ---- live gate post
lock post
bash $H/ieegorg_nemar_livegate_v1103.sh $W $NM post > $D/livegate_post.log 2>&1; lrc=$?
unlock
say "livegate post: $(tail -1 $D/livegate_post.log)"
[ $lrc = 0 ] || { say "DEP_FAIL livegate post"; exit 6; }
# ---- verify
anx(){ "$WRAP" bash -c "export PATH=$TOOLS/gitshim:\$PATH; cd '$T' && $1" 2>&1; }
HEAD=$(anx "git rev-parse HEAD" | tail -1); RMAIN=$(anx "git ls-remote origin refs/heads/main" | awk '{print $1}' | tail -1)
MAINOK=0
if [ "$HEAD" = "$RMAIN" ]; then MAINOK=1; else
  anx "git fetch -q origin main" >/dev/null
  if anx "git merge-base --is-ancestor HEAD origin/main && echo ANC" | grep -q ANC; then
    AUTH=$(anx "git log --format=%an HEAD..origin/main" | sort -u | tr '\n' ' ')
    FILES=$(anx "git diff --name-only HEAD origin/main" | tr '\n' ' ')
    say "remote-only commits by: $AUTH files: $FILES"
    echo "$AUTH" | tr ' ' '\n' | grep -v -E '^(nemar-publish-bot|nemar-bot|nemarAdmin|)$' | grep -q . || \
      { echo "$FILES" | tr ' ' '\n' | grep -v -E '^(\.nemar/|\.bidsignore$|\.github/|)' | grep -q . || MAINOK=1; }
  fi
fi
anx "git annex find --include='*' --format='\${key}\t\${bytesize}\t\${file}\n'" > $D/annexed.tsv
NA=$(grep -c . $D/annexed.tsv)
python3 $H/b3w8_pennepi_s3check.py $NM $D/s3_objects.tsv /work/s3env > $D/s3check.log 2>&1; rm -f /work/s3env
S3R=$(python3 - $D <<'PYX'
import os,sys
D=sys.argv[1]; s3={}
for l in open(f"{D}/s3_objects.tsv"):
    k,sz=l.rstrip("\n").split("\t"); s3[os.path.basename(k)]=int(sz)
miss=wrong=n=0
for l in open(f"{D}/annexed.tsv"):
    key,sz,f=l.rstrip("\n").split("\t",2); n+=1
    if key not in s3: miss+=1
    elif s3[key]!=int(sz): wrong+=1
print(f"keys={n} exact={n-miss-wrong} missing={miss} wrong_size={wrong}")
PYX
)
# dep1024d(from c): private / tags / releases / publish status from the live gate post that just passed (no extra gh calls)
LGP=$(grep LIVEGATE_OK $D/livegate_post.log | tail -1)
PRIVG=$(echo "$LGP" | grep -o 'github_private=[a-z]*' | cut -d= -f2); TAGS=$(echo "$LGP" | grep -o 'tags=[0-9]*' | cut -d= -f2)
RELS=$(echo "$LGP" | grep -o 'releases=[0-9]*' | cut -d= -f2); PS=$(echo "$LGP" | grep -o "publish='[^']*'" | sed "s/publish='//; s/'$//")
say "verify nm=$NM head=$HEAD remote_main=$RMAIN main_ok=$MAINOK annexed=$NA s3: $S3R github_private=$PRIVG tags=$TAGS releases=$RELS publish='$PS' files=$NF bytes=$SZ"
echo "$S3R" | grep -q "missing=0 wrong_size=0" && [ "$MAINOK" = 1 ] && [ "$PRIVG" = true ] && [ "$TAGS" = 0 ] && [ "$RELS" = 0 ] && [ "$PS" = "Status: none" ] || { say "DEP_FAIL verify"; exit 7; }
# dep1024d: full S3 sha256 read-back of every annexed key + anonymous github.com page
bash $H/mku1024.sh $ID-rb $NM $T $W/mku1024rb --phases scan,upload,check --only-class OK,UP,REG --up-par 2 --ver-par 2 --conc 16 --part 64 --numworkers 32 > $D/mku_rb.log 2>&1; rbrc=$?
RBV=$(cat $W/mku1024rb/verified*.tsv 2>/dev/null | grep -c 'sha256=match'); RBM=$(cat $W/mku1024rb/mismatch*.tsv 2>/dev/null | grep -c .)
say "readback rc=$rbrc sha256_match_lines=$RBV mismatch=${RBM:-0} annexed=$NA :: $(tail -1 $W/mku1024rb/MK_OK 2>/dev/null || tail -1 $W/mku1024rb/MK_HOLD 2>/dev/null)"
[ $rbrc = 0 ] && [ -e $W/mku1024rb/MK_OK ] && [ "${RBM:-0}" = 0 ] && [ "$RBV" -ge "$NA" ] || { say "DEP_FAIL readback"; exit 7; }
GHA=$(curl -s -o /dev/null -w '%{http_code}' --max-time 60 https://github.com/nemarDatasets/$NM)
say "anonymous github.com/nemarDatasets/$NM http=$GHA"
[ "$GHA" = 404 ] || { say "DEP_FAIL anonymous github page http=$GHA"; exit 7; }
echo "$(date -u +%FT%TZ) $NM head=$HEAD remote_main=$RMAIN annexed=$NA $S3R sha256_readback=$RBV/$NA private=true tags=0 releases=0 publish=none anon_github=404" > $W/VERIFY_OK
say "DEP_DONE $NM $HEAD"
EV=$R6/events; mkdir -p $EV
[ -e $EV/$SHORT.VERIFY_OK ] || { echo "$ID $NM $HEAD VERIFY_OK $(date -u +%FT%TZ)" > $EV/$SHORT.VERIFY_OK.tmp && mv $EV/$SHORT.VERIFY_OK.tmp $EV/$SHORT.VERIFY_OK; }

# enrich lane (Bruno 5 Nov 2026 10:52 UTC): every NEW deposit also gets sourcedata/ (original release), code/ (conversion
# code, review, gate), sourcedata/paper/ (OA PDF when the licence allows it) and code/qc/ (unit + channel checks) as version
# 1.0.1, with all enrich gates (post_deposit_enrich.sh -> qc, paper, enrich_one.sh). NO_ENRICH=1 skips it.
if [ "${NO_ENRICH:-0}" != 1 ] && [ -s $R6/enrich/CURRENT_SNAP ]; then
  PE=$(cat $R6/enrich/CURRENT_SNAP)/scripts/fnirs_enrich_bin/post_deposit_enrich.sh
  if [ -e "$PE" ]; then bash "$PE" $ID > $D/post_enrich.log 2>&1; say "post-deposit enrich: $(tail -1 $D/post_enrich.log | cut -c1-240)"; fi
fi
