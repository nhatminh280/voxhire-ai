# STT benchmark on public Vietnamese data

Data preparation for choosing an STT for Vietnamese interview speech with English IT terms.
Sources checked on 2026-11-02. Separate venv, not shared with `ai-services/requirements*.txt`.

```bash
cd ai-services/evaluation/stt
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests -q
.venv/bin/python prepare.py   # ~6 min; downloads ~2 GB (ViMedCSS) + ~0.7 GB (MUSAN noise), writes ~150 MB
```

Needs `ffmpeg` in PATH. Output: `data/<set>/{clean,noisy,badmic}/*.wav` (16 kHz mono, gitignored),
`manifest.ids.jsonl` (committed, ids only: no transcripts or term lists), `manifest.jsonl` and
`manifest.gigaspeech2.jsonl` (full text, **local only**, gitignored). Rebuild the text manifests with `prepare.py`
(same seed gives the same ids).

## Sources

| Set | Source | Access | Licence | Notes |
|---|---|---|---|---|
| ViMedCSS (test) | `tensorxt/ViMedCSS` on Hugging Face (arXiv 2602.12911) | Open, not gated, no token | CC-BY-4.0 per the dataset card (card tells users to verify usage rights before redistribution or commercial use; audio comes from YouTube, "research purposes only") | Test = 1,614 utterances, 3.39 h. Every utterance has a code-switch term list (`cs_terms_list`); no per-span timestamps |
| GigaSpeech 2 (vi, test) | `speechcolab/gigaspeech2`, files `data/vi/test.tar.gz` (1.47 GB) + `data/vi/test.tsv` | **Gated (auto)**: HF account, form (name, email, organisation, address), two checkboxes, plus `HF_TOKEN` | Repo tag says `apache-2.0`, but the access terms say **non-commercial research and education only**; SpeechColab does not own the audio copyright; an employee of a for-profit company binds the employer too | **Not downloaded and not supported yet (chưa hỗ trợ)**: see "GigaSpeech 2: not supported yet" |
| MUSAN noise | OpenSLR 17 (`openslr.org/resources/17/musan.tar.gz`, 11 GB, open). Used the HF mirror `corypaik/musan`, config `noise` (930 files, ~700 MB, not gated) | Open | CC BY 4.0 (mirror card; MUSAN itself is CC BY 4.0; noise comes from Freesound and SoundBible, per-file licences are under `licenses/noise/` in the mirror) | The official tar.gz lists `music/` first, so the noise part cannot be fetched alone; the mirror avoids an 11 GB download |
| FLEURS vi (test) | `google/fleurs`, config `vi_vn`, split `test` on Hugging Face | Open, not gated, no token | CC-BY-4.0 | 300 utterances, seed 13, `clean` only. Read speech, no annotated English spans |
| vi-asr-tech-test | `g-group-ai-lab/vi-asr-tech-test` on Hugging Face | Open, not gated, no token | **CC BY-NC 4.0** (non-commercial, attribution required) | 508 utterances, ~0.49 h, MP3 16 kHz, `clean` only; IT vocabulary. Fine for the thesis; commercial use at the company needs legal review. Transcripts not verified |

Caveats:
- ViMedCSS `en_spans` are annotator-marked "code-switch terms", many of them loanwords, transliterations
  or proper names (e.g. `Warburg`), not strictly English. The domain is medical, not IT.
- ViMedCSS clips are cut at whole seconds (1-17 s in this sample).
- MUSAN noise has no per-file labels, so **keyboard typing cannot be picked out**; no-speech clips are
  silence plus random MUSAN noise. Some MUSAN noise files may contain voices; not listened to.
- GigaSpeech 2 source text is already normalised (uppercase, no punctuation, numerals spelled out).
- Transcripts are not committed: the ViMedCSS card says to verify usage rights before redistribution and the company is for-profit;
  GigaSpeech 2 terms are non-commercial. Only `manifest.ids.jsonl` is in git.
- The same holds for the new sets (FLEURS vi, vi-asr-tech-test): transcripts are never committed, only `manifest.ids.<set>.jsonl`.
  vi-asr-tech-test is **CC BY-NC 4.0**, so keep derived Kaggle Datasets and zips private.

## GigaSpeech 2: not supported yet (chưa hỗ trợ)

The data loader exists in `prepare.py` but the rest of the toolkit cannot run GigaSpeech 2 yet, so the report has no GigaSpeech numbers:

- `run_groq.build_items` runs only the `clean` condition for every set other than ViMedCSS (no `noisy`, no `badmic`).
- `run_groq.build_prompts` reads only ViMedCSS rows, and `run_groq.py` overwrites `runs/prompts.json` on every run from the manifest it was given.
- Each run reads a single manifest (`manifest.jsonl`); GigaSpeech 2 writes its own `manifest.gigaspeech2.jsonl`.
- The licence is **non-commercial research and education only** and the company is a for-profit company: confirm that an internal benchmark is allowed before downloading.
- The download path has never been run: it assumes `test.tsv` is `<id>\t<text>` and the tar holds `<id>.wav`.

To access the data (once the points above are fixed): accept the terms at https://huggingface.co/datasets/speechcolab/gigaspeech2, create a read token,
`export HF_TOKEN=...` (the script reads only this env var; the public ViMedCSS and MUSAN calls pass `token=False`; never write the token to the repo), then
`.venv/bin/python prepare.py --sets gigaspeech2` (downloads 1.47 GB).

## Sampling and degraded variants

- Seed 13, 100 utterances per set (candidates sorted by `source_id` before drawing). Full manifest fields (`manifest.ids.jsonl` keeps only the non-text ones): `id`, `set`,
  `source_id`, `text` (raw, not normalised), `duration_s` (measured from the wav), `en_spans`, plus `snr_db`,
  `noise_id`, `noise_offset`.
- `noisy`: MUSAN noise mixed at SNR 5 or 10 dB, alternating by utterance order (5, 10, 5, ...); SNR is over
  whole-utterance power. Noise file and cut position are fixed by seed; short noise is looped.
- `badmic`: from `clean`; band-pass 300-3400 Hz (ffmpeg highpass/lowpass), mp3 32 kbps (libmp3lame), decoded to 16 kHz wav.
  This is a **codec simulation**, not a real microphone and not WebRTC/Opus (no packet loss, AGC or browser noise suppression).
- `nonspeech`: 40 clips of 5-20 s, clean only: 5 digital silence, 5 hiss at -60 dBFS, 30 MUSAN noise.
- Degraded ids are `<id>__noisy` and `<id>__badmic`; `prepare.reference_id()` maps back to the reference id.
- Scoring normalisation: `normalize.normalize()` (NFC, lowercase, strip punctuation, keep tone marks, whitespace split).
  Apostrophes are dropped (`API's` becomes `apis`); `3.5` becomes `3 5`.

## Run Groq, score, report

Modes: `plain` (no prompt), `vocab` (prompt = comma **list** of terms), `vocabnat` (prompt = natural Vietnamese passage with the 24 most frequent terms, ending with a question; non-speech clips use the fixed IT prompt in both vocab modes).

```bash
.venv/bin/python run_groq.py --config groq-turbo --mode plain --dry-run   # cost estimate (10 s minimum per request)
.venv/bin/python run_groq.py --config groq-turbo --mode plain             # also groq-v3, and --mode vocab / vocabnat; resumes if interrupted
.venv/bin/python score.py                                                 # runs/scores.json
.venv/bin/python report.py --date 2026-11-02                              # ../__document__/stt-benchmark/ket-qua-<date>.md
```

`--date` only names the report (it is the report date). Each record stores its own `run_date`, and the report prints the run date per host (old records without one fall back to the file date, and the report says so).
`runs/` (raw outputs and prompts built from dataset terms) is gitignored. The key is read from the repo-root `.env` and never printed.
A run whose group sizes differ from the manifest (`--limit`, errors) is shown as CHƯA ĐỦ (incomplete) and is left out of "best", the headline summary and paired comparisons.

## Run Kaggle (faster-whisper) and Azure

- Kaggle: `.venv/bin/python pack_kaggle.py` builds `kaggle_bundle.zip` (gitignored; holds transcripts, keep the Kaggle Dataset **private**),
  then run `kaggle_faster_whisper.ipynb` on a T4 (three modes: plain, vocab, vocabnat; model loaded at the recorded revision). Step by step in Vietnamese: `KAGGLE.md`.
- Azure: `export AZURE_SPEECH_KEY=... AZURE_SPEECH_REGION=...`, then `run_azure.py --mode plain --dry-run` (also `--mode vocab`, `--mode vocabnat`) and without `--dry-run`
  (price 1.00 USD per audio hour, see the comment in `run_azure.py`; without both variables it exits with code 2 before any network call).
- `score.py` and `report.py` merge every `runs/<config>-<mode>.jsonl`, so new configs show up in all tables on their own.

## New sets: FLEURS vi and vi-asr-tech-test (`runs/bo-moi`)

Two extra sets, clean audio only, scored apart from ViMedCSS. They use their own manifests (`manifest.<set>.jsonl`, local only, plus the committed `manifest.ids.<set>.jsonl`)
and write to `runs/bo-moi/`, so `build_prompts`, `runs/prompts.json`, `score_all` and `report.py` stay ViMedCSS-only and `manifest.jsonl` is never touched.
Run in this order:

```bash
.venv/bin/python prepare.py --sets fleurs,techtest                      # clean only; downloads FLEURS vi test + vi-asr-tech-test
.venv/bin/python run_bo_moi.py --dry-run                                # table of 6 jobs + TOTAL; cap 3 USD for the whole plan
.venv/bin/python run_bo_moi.py                                          # or --config groq-turbo / groq-v3 (two parallel processes); resumes
.venv/bin/python pack_kaggle.py --sets fleurs,techtest --out kaggle_bundle_bo_moi.zip   # then kaggle_faster_whisper_bo_moi.ipynb, see KAGGLE.md
cp <kaggle output>/runs/fw-meta.json runs/bo-moi/                       # plus the fleurs/ and techtest/ result files, same folder
.venv/bin/python score_sets.py                                          # runs/bo-moi/scores.json
.venv/bin/python report_bo_moi.py --date 2026-11-03                     # ../__document__/stt-benchmark/ket-qua-<date>-bo-moi.md (--force to overwrite)
```

Jobs: Groq `fleurs` plain, `techtest` plain, `techtest` `it` (the fixed IT prompt) for `groq-turbo` and `groq-v3`, each to `runs/bo-moi/<set>/<config>-<mode>.jsonl`.
`run_bo_moi.py` aborts when the total of all 6 jobs exceeds the cap, even with `--config`.

ASCII-word accuracy (these sets have no annotated English spans): a reference word counts as a foreign term when it is only a-z0-9, has at least one letter, and either
contains a digit or one of f j w z, or is not a valid unaccented Vietnamese syllable. Limit: English words that look like a Vietnamese syllable (`in`, `net`, `mac`, `pin`, `ai`)
are dropped, so the scored count is lower than the real number of English words; the report prints kept and dropped counts and the 15 commonest of each.
