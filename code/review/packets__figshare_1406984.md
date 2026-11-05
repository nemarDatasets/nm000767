# Review packet: figshare_1406984

- cid: figshare:1406984 | family: table | census format: generic:csv | device: unknown | licence: CC-BY-4.0 | census hours 5.92 | census participants unknown
- BIDS tree: /voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104/work/figshare_1406984/bids
- converter snapshot: /voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104/code/855021f909/scripts/fnirs_bids (commit 855021f909)
- dataset config: /voyager/ceph/groups/sdp190/bpinto/fnirs-bids-20261104/code/855021f909/scripts/fnirs_bids/configs/figshare_1406984.json

## Gate report
```json
{
 "id": "figshare_1406984",
 "validator": {
  "rc": 0,
  "errors": 0,
  "warnings": 721,
  "codes": {
   "warning:SIDECAR_KEY_RECOMMENDED": 504,
   "warning:JSON_KEY_RECOMMENDED": 217
  },
  "schema": "1.2.7",
  "validator": null
 },
 "roundtrip": {
  "n": 24,
  "ok": 24,
  "data_exact": 24,
  "n_times_ok": 24,
  "time_equal": 24,
  "mne_ok": 24
 },
 "events": {
  "expected": 6912,
  "tsv": 6912,
  "src_stim_rows": 6912,
  "duplicate_rows": 0,
  "placeholder_rows": 0,
  "from_source_events_tsv": 0
 },
 "warnings": [],
 "privacy": {
  "n_files": 150,
  "findings": 0,
  "kinds": {},
  "tokens_checked": 0
 },
 "files": 150,
 "bytes": 87429813,
 "subjects": 24,
 "hours": 5.919,
 "verdict": "GATE_OK",
 "reasons": []
}
```
## Conversion report summary
- selected format table; formats seen {'table': 24, 'duplicates_by_fingerprint': 0}; selected 24; ok 24; fail 0; subjects 24 (census measured unknown); hours 5.919; subject rules {'regex': 24}
- errors: 0
- first and last recordings (of 24):
  - {"bids": "sub-p001/nirs/sub-p001_task-abbabc_nirs.snirf", "n_times_src": 8882, "n_times_out": 8882, "n_ch_src": 48, "data_exact": true, "time_equal": true, "events_src": 288, "events_tsv": 288, "events_from": "reader_stim", "fs": 10.0, "duration_s": 888.2, "pos_dim": 0, "mne_ok": true, "notes": ["signal table without a probe layout: source/detector indices are the table channel numbers", "time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s)"], "types": {"NIRSCWAMPLITUDE": 48}}
  - {"bids": "sub-p002/nirs/sub-p002_task-abbabc_nirs.snirf", "n_times_src": 8908, "n_times_out": 8908, "n_ch_src": 48, "data_exact": true, "time_equal": true, "events_src": 288, "events_tsv": 288, "events_from": "reader_stim", "fs": 10.0, "duration_s": 890.8, "pos_dim": 0, "mne_ok": true, "notes": ["signal table without a probe layout: source/detector indices are the table channel numbers", "time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s)"], "types": {"NIRSCWAMPLITUDE": 48}}
  - {"bids": "sub-p003/nirs/sub-p003_task-abbabc_nirs.snirf", "n_times_src": 8910, "n_times_out": 8910, "n_ch_src": 48, "data_exact": true, "time_equal": true, "events_src": 288, "events_tsv": 288, "events_from": "reader_stim", "fs": 10.0, "duration_s": 891.0, "pos_dim": 0, "mne_ok": true, "notes": ["signal table without a probe layout: source/detector indices are the table channel numbers", "time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s)"], "types": {"NIRSCWAMPLITUDE": 48}}
  - {"bids": "sub-p023/nirs/sub-p023_task-abbabc_nirs.snirf", "n_times_src": 8715, "n_times_out": 8715, "n_ch_src": 48, "data_exact": true, "time_equal": true, "events_src": 288, "events_tsv": 288, "events_from": "reader_stim", "fs": 10.0, "duration_s": 871.5, "pos_dim": 0, "mne_ok": true, "notes": ["signal table without a probe layout: source/detector indices are the table channel numbers", "time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s)"], "types": {"NIRSCWAMPLITUDE": 48}}
  - {"bids": "sub-p024/nirs/sub-p024_task-abbabc_nirs.snirf", "n_times_src": 8835, "n_times_out": 8835, "n_ch_src": 48, "data_exact": true, "time_equal": true, "events_src": 288, "events_tsv": 288, "events_from": "reader_stim", "fs": 10.0, "duration_s": 883.5, "pos_dim": 0, "mne_ok": true, "notes": ["signal table without a probe layout: source/detector indices are the table channel numbers", "time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s)"], "types": {"NIRSCWAMPLITUDE": 48}}
- aggregates over recordings: {'data_exact': 24, 'time_equal': 24, 'mne_ok': 24, 'optodes_differ_from_first_run': 0, 'pos_dim_0': 24, 'events_from_reader_stim': 24}

## Tree (top level + first subject; tree total 150 files)
- README
- code
- dataset_description.json
- participants.json
- participants.tsv
- sub-p001
- sub-p002
- sub-p003
- sub-p004
- sub-p005
- sub-p006
- sub-p007
- sub-p008
- sub-p009
- sub-p010
- sub-p011
- sub-p012
- sub-p013
- sub-p014
- sub-p015
- sub-p016
- sub-p017
- sub-p018
- sub-p019
- sub-p020

## dataset_description.json
```
{
  "Name": "Hemispheric asymmetries in repetition enhancement and suppression effects in the newborn brain (fNIRS)",
  "BIDSVersion": "1.10.0",
  "DatasetType": "raw",
  "License": "CC-BY-4.0",
  "Authors": [
    "Bouchon, Camillia",
    "Nazzi, Thierry",
    "Gervain, Judit"
  ],
  "ReferencesAndLinks": [
    "https://doi.org/10.6084/m9.figshare.1406984.v2",
    "https://figshare.com/articles/dataset/Raw_data_for_PONE_D_14_28355R1/1406984",
    "https://doi.org/10.1371/journal.pone.0140160"
  ],
  "GeneratedBy": [
    {
      "Name": "fnirs_bids converter (ieeg-discovery-agent, scripts/fnirs_bids)",
      "Version": "855021f909",
      "CodeURL": "https://github.com/bruAristimunha/ieeg-discovery-agent/tree/fnirs-bids/scripts/fnirs_bids",
      "Description": "Conversion of the public release to BIDS-NIRS for a private NEMAR copy"
    }
  ],
  "SourceDatasets": [
    {
      "DOI": "doi:10.6084/m9.figshare.1406984.v2",
      "URL": "https://figshare.com/articles/dataset/Raw_data_for_PONE_D_14_28355R1/1406984"
    }
  ],
  "HowToAcknowledge": "Please cite the original data release and the associated paper (doi:10.1371/journal.pone.0140160)."
}

```
## participants.tsv
```
participant_id
sub-p001
sub-p002
sub-p003
sub-p004
sub-p005
sub-p006
sub-p007
sub-p008
sub-p009
sub-p010
sub-p011
sub-p012
sub-p013
sub-p014
sub-p015
sub-p016
sub-p017
sub-p018
sub-p019
sub-p020
sub-p021
sub-p022
sub-p023
sub-p024

```
## participants.json
```
{
  "participant_id": {
    "Description": "BIDS subject label (source code kept when it is a plain code; otherwise replaced by p### to avoid identifying names)"
  }
}

```
## README
```
# Hemispheric asymmetries in repetition enhancement and suppression effects in the newborn brain (fNIRS)

Private NEMAR copy of a public fNIRS data release, converted to BIDS-NIRS (BIDS 1.10, SNIRF). It is not for publication by this deposit; please obtain and cite the original release.

## Original description (repository metadata, shortened)

Raw data for PONE-D-14-28355R1 This figshare file contains the raw data underlying the study in the manuscript entitled "Hemispheric asymmetries in repetition enhancement and suppression effects in the newborn brain" sumitted to PlosOne by Bouchon, Nazzi and Gervain. Please find enclosed NIRS*.csv [...]

## Source

- Repository: figshare (figshare:1406984)
- Dataset DOI: https://doi.org/10.6084/m9.figshare.1406984.v2
- URL: https://figshare.com/articles/dataset/Raw_data_for_PONE_D_14_28355R1/1406984
- Authors (from the source dataset description; the repository account list differs): Bouchon, Camillia; Nazzi, Thierry; Gervain, Judit
- Publication year: 2015
- Licence stated by the source: CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/legalcode)
- Associated paper: doi:10.1371/journal.pone.0140160 (Hemispheric Asymmetries in Repetition Enhancement and Suppression Effects in the Newborn Brain) [paper link (confirmed, reverse;title)]

## Contents of this copy

- Recordings converted: 24 of 24 selected (table files in the release); subjects: 24; total duration: 5.919 h.
- fNIRS recording files found by the census, by format: {'table': 24}. Only the table files were converted.
- Other files in the release, not converted (file type: count, from the census inventory): {'csv': 24}. They stay available from the source repository.
- All 24 csv files of the release are converted; the release holds no other files.
- Tasks (BIDS task labels): abbabc.
- BIDS channel types in the converted files (channel count over all runs): {'NIRSCWAMPLITUDE': 1152}. channels.tsv units are n/a unless the SNIRF file states a dataUnit.

## Participants

- participants.tsv lists the 24 converted subjects. No per-subject demographic table was found in the release, so only participant_id is given.
- Paper text on participants (scope as stated in the paper, which may cover a subgroup or a larger sample than this release): "An additional 23 infants were tested, but their data were excluded due to the infant becoming awake or fussy and failing to complete the procedure (11) includin"
- Paper text on age range (scope as stated in the paper, which may cover a subgroup or a larger sample than this release): "Twenty-four full-term, healthy neonates (ranging in age from 1 to 3 days, mean age: 1.8 days;"
- Paper text on mean age (scope as stated in the paper, which may cover a subgroup or a larger sample than this release): "Twenty-four full-term, healthy neonates (ranging in age from 1 to 3 days, mean age: 1.8 days;"

## Conversion

- signal tables were written to SNIRF 1.1. Hemoglobin columns became processed channels (SNIRF dataType 99999 with dataTypeLabel HbO/HbR/HbT; BIDS types NIRSCWHBO/NIRSCWHBR, HbT as MISC); values are unchanged. The tables carry no probe pair list, so source/detector indices are the channel numbers of the export (S<k>_D<k>), not optode identities; no positions are stored (optodes n/a). Event codes from the marker (or Task) column became stim groups.
- NIRx NIRScout 816 recordings exported in a Hitachi ETG-style csv template: 40 header lines ending with 'Data', then a header row 'Probe1,CH1(760.0),CH1(850.0),...,CH24(850.0),Mark,Time,BodyMovement,RemovalMark,PreScan' and one row per sample. Columns CH<k>(<wavelength>) are raw light intensities (unit not stated) for 24 channels x 2 wavelengths. The Hitachi probe layout fields of the template (Mode 3x3, Wave[nm] 695,830, Age, Date) do not describe this NIRScout montage and are not used, so source/detector indices are the channel numbers.
- Subject labels: plain source codes are kept; other source codes (names, initials, dates in folder names) are replaced by p###. The source-file -> BIDS mapping is kept by the depositor and not included.
- No signal was filtered, resampled, cropped or rescaled. The conversion was checked by re-reading every output SNIRF and comparing samples, time vector and channel list with the source file (all equal), and by counting events independently in the source.
- 24 of 24 converted files open with mne.io.read_raw_snirf (MNE-Python).
- Original files are not included under sourcedata/ in this copy (they keep acquisition dates and source folder names that this copy removes); they remain available from the source repository.
- Notes from the readers: signal table without a probe layout: source/detector indices are the table channel numbers; time = sample index / 10 Hz (file header 'Sampling Period[s],0.1' (all 24 files); the Time column steps 0.1 s).

## Optode positions

- The converted recording files carry no optode positions. Probe layouts or positions kept in other files of the release (for example probeInfo.mat or layout files) are not converted; optodes.tsv lists the optodes with n/a coordinates.
- Census position class: (e) none.

## Events

- 6912 events over all runs, one events.tsv per run with events; trial_type is the stimulus name in the source file.
- Events come from the Mark column. Per the figshare description, each word (CVCVCV stimulus) is marked twice, at its onset and at its offset, with the same code: ABC blocks: 4 = 1st word (block onset), 1 = words 2-5, 5 = 6th word (block end); ABB blocks: 6 = 1st word (block onset), 2 = words 2-5, 7 = 6th word (block end). trial_type is the raw Mark code; onset and offset marks are both kept as separate rows (duration n/a), so each word appears as two consecutive rows with the same code (24 blocks x 6 words x 2 marks = 288 rows per recording). Onsets are relative to the first data row, which the source Time column labels 0:00.1.

## Known gaps

- sampling: the export header states 0.1 s (10 Hz) and the Time column steps 0.1 s; the paper states acquisition at 10.417 Hz. The converted files use the exported 10 Hz.
- no source/detector pairs or optode positions in the release (the Hitachi template's 3x3 layout is not the NIRScout montage): S<k>_D<k> = channel k; the paper states 4 sources and 5 detectors per hemisphere (8 sources, 10 detectors), so the optode counts in nirs.json (24/24) are channel placeholders.
- intensity unit not stated.
- the Hitachi template header fields (patient Age 'Xd', Date 2009-03, Wave[nm] 695,830) are placeholders and are not converted.
- BodyMovement, RemovalMark and PreScan columns are not converted.
- word onset and offset marks are not paired into events with durations (both kept as rows).
- 5 of 24 source files carry a 'modif' suffix (depositor-modified; the nature of the change is not stated); they are converted as released.


```
## sample sub-p001/nirs/sub-p001_task-abbabc_nirs.json
```
{
  "TaskName": "abbabc",
  "SamplingFrequency": 10.0,
  "NIRSChannelCount": 48,
  "NIRSSourceOptodeCount": 24,
  "NIRSDetectorOptodeCount": 24,
  "RecordingDuration": 888.2,
  "RecordingType": "continuous"
}

```
## sample sub-p001/nirs/sub-p001_task-abbabc_channels.tsv
```
name	type	source	detector	wavelength_nominal	units	status
S1_D1 760	NIRSCWAMPLITUDE	S1	D1	760.0	n/a	good
S1_D1 850	NIRSCWAMPLITUDE	S1	D1	850.0	n/a	good
S2_D2 760	NIRSCWAMPLITUDE	S2	D2	760.0	n/a	good
S2_D2 850	NIRSCWAMPLITUDE	S2	D2	850.0	n/a	good
S3_D3 760	NIRSCWAMPLITUDE	S3	D3	760.0	n/a	good
S3_D3 850	NIRSCWAMPLITUDE	S3	D3	850.0	n/a	good
S4_D4 760	NIRSCWAMPLITUDE	S4	D4	760.0	n/a	good
S4_D4 850	NIRSCWAMPLITUDE	S4	D4	850.0	n/a	good
S5_D5 760	NIRSCWAMPLITUDE	S5	D5	760.0	n/a	good
S5_D5 850	NIRSCWAMPLITUDE	S5	D5	850.0	n/a	good
S6_D6 760	NIRSCWAMPLITUDE	S6	D6	760.0	n/a	good
S6_D6 850	NIRSCWAMPLITUDE	S6	D6	850.0	n/a	good
S7_D7 760	NIRSCWAMPLITUDE	S7	D7	760.0	n/a	good
S7_D7 850	NIRSCWAMPLITUDE	S7	D7	850.0	n/a	good
S8_D8 760	NIRSCWAMPLITUDE	S8	D8	760.0	n/a	good
S8_D8 850	NIRSCWAMPLITUDE	S8	D8	850.0	n/a	good
S9_D9 760	NIRSCWAMPLITUDE	S9	D9	760.0	n/a	good
S9_D9 850	NIRSCWAMPLITUDE	S9	D9	850.0	n/a	good
S10_D10 760	NIRSCWAMPLITUDE	S10	D10	760.0	n/a	good
S10_D10 850	NIRSCWAMPLITUDE	S10	D10	850.0	n/a	good
S11_D11 760	NIRSCWAMPLITUDE	S11	D11	760.0	n/a	good
S11_D11 850	NIRSCWAMPLITUDE	S11	D11	850.0	n/a	good
S12_D12 760	NIRSCWAMPLITUDE	S12	D12	760.0	n/a	good
S12_D12 850	NIRSCWAMPLITUDE	S12	D12	850.0	n/a	good
S13_D13 760	NIRSCWAMPLITUDE	S13	D13	760.0	n/a	good
S13_D13 850	NIRSCWAMPLITUDE	S13	D13	850.0	n/a	good
S14_D14 760	NIRSCWAMPLITUDE	S14	D14	760.0	n/a	good
S14_D14 850	NIRSCWAMPLITUDE	S14	D14	850.0	n/a	good
S15_D15 760	NIRSCWAMPLITUDE	S15	D15	760.0	n/a	good
S15_D15 850	NIRSCWAMPLITUDE	S15	D15
```
## sample sub-p001/nirs/sub-p001_task-abbabc_events.tsv
```
onset	duration	trial_type	value
9.0	n/a	4	1.0
9.9	n/a	4	1.0
11.4	n/a	1	1.0
12.4	n/a	1	1.0
12.9	n/a	1	1.0
13.8	n/a	1	1.0
15.4	n/a	1	1.0
16.4	n/a	1	1.0
17.9	n/a	1	1.0
18.9	n/a	1	1.0
19.4	n/a	5	1.0
20.3	n/a	5	1.0
46.0	n/a	4	1.0
47.0	n/a	4	1.0
48.5	n/a	1	1.0
49.5	n/a	1	1.0
51.0	n/a	1	1.0
52.0	n/a	1	1.0
52.5	n/a	1	1.0
53.5	n/a	1	1.0
54.0	n/a	1	1.0
54.9	n/a	1	1.0
56.5	n/a	5	1.0
57.5	n/a	5	1.0
83.4	n/a	4	1.0
84.4	n/a	4	1.0
85.9	n/a	1	1.0
86.9	n/a	1	1.0
88.4	n/a	1	1.0
89.4	n/a	1	1.0
89.9	n/a	1	1.0
90.9	n/a	1	1.0
91.4	n/a	1	1.0
92.3	n/a	1	1.0
93.9	n/a	5	1.0
94.9	n/a	5	1.0
120.9	n/a	4	1.0
121.9	n/a	4	1.0
123.4	n/a	1	1.0
124.4	n/a	1	1.0
125.9	n/a	1	1.0
126.9	n/a	1	1.0
127.4	n/a	1	1.0
128.4	n/a	1	1.0
128.9	n/a	1	1.0
129.8	n/a	1	1.0
131.4	n/a	5	1.0
132.4	n/a	5	1.0
158.4	n/a	4	1.0
159.4	n/a	4	1.0
159.9	n/a	1	1.0
160.8	n/a	1	1.0
162.4	n/a	1	1.0
163.3	n/a	1	1.0
163.9	n/a	1	1.0
164.8	n/a	1	1.0
166.4	n/a	1	1.0
167.3	n/a	1	1.0
167.8	n/a	5	1.0
168.8	n/a	5	1.0
189.7	n/a	4	1.0
190.6	n/a	4	1.0
191.1	n/a	1	1.0
192.1	n/a	1	1.0
193.6	n/a	1	1.0
194.6	n/a	1	1.0
195.1	n/a	1	1.0
196.1	n/a	1	1.0
197.6	n/a	1	1.0
198.6	n/a	1	1.0
199.1	n/a	5	1.0
200.0	n/a	5	1.0
220.9	n/a	4	1.0
221.9	n/a	4	1.0
222.4	n/a	1	1.0
223.3	n/a	1	1.0
224.9	n/a	1	1.0
225.8	n/a	1	1.0
226.4	n/a	1	1.0
227.3	n/a	1	1.0
228.9	n/a	1	1.0
229.8	n/a	1	1.0
230.3	n/a	5	1.0
231.3	n/a	5	1.0
252.2	n/a	4	1.0
253.1	n/a	4	1.0
253.6	n/a	1	1.0
254.6	n/a	1	1.0
255.1	n/a	1	1.0
256.1	n/a	1	1.0
257.6	n/a	1	1.0
258.6	n/a	1	1.0
260.1	n/a	1	1.0
261.1	n/a	1	1.0
26
```
## sample sub-p001/nirs/sub-p001_optodes.tsv
```
name	type	x	y	z	template_x	template_y	template_z
S1	source	n/a	n/a	n/a	n/a	n/a	n/a
S2	source	n/a	n/a	n/a	n/a	n/a	n/a
S3	source	n/a	n/a	n/a	n/a	n/a	n/a
S4	source	n/a	n/a	n/a	n/a	n/a	n/a
S5	source	n/a	n/a	n/a	n/a	n/a	n/a
S6	source	n/a	n/a	n/a	n/a	n/a	n/a
S7	source	n/a	n/a	n/a	n/a	n/a	n/a
S8	source	n/a	n/a	n/a	n/a	n/a	n/a
S9	source	n/a	n/a	n/a	n/a	n/a	n/a
S10	source	n/a	n/a	n/a	n/a	n/a	n/a
S11	source	n/a	n/a	n/a	n/a	n/a	n/a
S12	source	n/a	n/a	n/a	n/a	n/a	n/a
S13	source	n/a	n/a	n/a	n/a	n/a	n/a
S14	source	n/a	n/a	n/a	n/a	n/a	n/a
S15	source	n/a	n/a	n/a	n/a	n/a	n/a
S16	source	n/a	n/a	n/a	n/a	n/a	n/a
S17	source	n/a	n/a	n/a	n/a	n/a	n/a
S18	source	n/a	n/a	n/a	n/a	n/a	n/a
S19	source	n/a	n/a	n/a	n/a	n/a	n/a
S20	source	n/a	n/a	n/a	n/a	n/a	n/a
S21	source	n/a	n/a	n/a	n/a	n/a	n/a
S22	source	n/a	n/a	n/a	n/a	n/a	n/a
S23	source	n/a	n/a	n/a	n/a	n/a	n/a
S24	source	n/a	n/a	n/a	n/a	n/a	n/a
D1	detector	n/a	n/a	n/a	n/a	n/a	n/a
D2	detector	n/a	n/a	n/a	n/a	n/a	n/a
D3	detector	n/a	n/a	n/a	n/a	n/a	n/a
D4	detector	n/a	n/a	n/a	n/a	n/a	n/a
D5	detector	n/a	n/a	n/a	n/a	n/a	n/a
D6	detector	n/a	n/a	n/a	n/a	n/a	n/a
D7	detector	n/a	n/a	n/a	n/a	n/a	n/a
D8	detector	n/a	n/a	n/a	n/a	n/a	n/a
D9	detector	n/a	n/a	n/a	n/a	n/a	n/a
D10	detector	n/a	n/a	n/a	n/a	n/a	n/a
D11	detector	n/a	n/a	n/a	n/a	n/a	n/a
D12	detector	n/a	n/a	n/a	n/a	n/a	n/a
D13	detector	n/a	n/a	n/a	n/a	n/a	n/a
D14	detector	n/a	n/a	n/a	n/a	n/a	n/a
D15	detector	n/a	n/a	n/a	n/a	n/a	n/a
D16	detector	n/a	n/a	n/a	n/a	n/a	n/a
D17	detector	n/a	n/a	n/a	n/a	n/a	n/a

```
## sample sub-p001/nirs/sub-p001_coordsystem.json
```
{
  "NIRSCoordinateSystem": "Other",
  "NIRSCoordinateUnits": "n/a",
  "NIRSCoordinateSystemDescription": "The source file stores no optode positions; optodes.tsv coordinates are n/a."
}

```
