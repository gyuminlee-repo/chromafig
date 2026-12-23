# Re-running the checks

All commands run from the repository root.

## 0. Project venv

Recent Linux distributions block `pip install` on the system Python (PEP 668), so
the checks run in a venv inside the repository:

```
python3 -m venv .venv
.venv/bin/pip install -e .
```

This also installs rainbow-api, which reads the DAD `.UV` files that the spectrum
tests use. On Windows use
`.venv\Scripts\pip` and `.venv\Scripts\python`.

## 1. Unit tests without the reference sequence

```
.venv/bin/python -m unittest discover -s tests -t . -v
```

Every module runs on synthetic fixtures. The reference sequence tests in
`tests/test_reader.py` and `tests/test_integration.py` report as skipped.

A skipped reference run is acceptable only during local development. A release or a
completion report needs step 2.

## 2. Full suite with the reference sequence

The reference sequence is the raw data of the person who measured it and is not in
the repository. Point the environment variable `CHROMAFIG_REF_SEQUENCE` at the
sequence folder (the folder that holds the `*.D` folders and the `*.aia` folder).

Linux or WSL:

```
CHROMAFIG_REF_SEQUENCE="/path/to/reference_sequence" .venv/bin/python -m unittest discover -s tests -t . -v
```

Windows PowerShell:

```
$env:CHROMAFIG_REF_SEQUENCE = "C:\path\to\reference_sequence"
.venv\Scripts\python -m unittest discover -s tests -t . -v
```

The integration test also needs `CHROMAFIG_REF_WINDOW="lo,hi"`, a retention time
window in minutes for one compound of that sequence. Choose a window where some
injections of a condition have no peak, so the not-detected handling is exercised.
Optionally set `CHROMAFIG_REF_COUNTS="injections,peaks"` to pin the injection and
peak counts of your reference sequence as a regression check.

The run passes when the last line is `OK` and the integration tests are listed as
`ok`, not `skipped`. The folder is only read; the tests write into temporary
directories.

## 3. Only the end to end integration test

```
CHROMAFIG_REF_SEQUENCE="/path/to/reference_sequence" CHROMAFIG_REF_WINDOW="lo,hi" .venv/bin/python -m unittest tests.test_integration -v
```

It reads the sequence, selects a peak named `PeakA` over the window, writes
`peaks.csv` and `summary.csv`, and saves both figures as SVG and PNG.

The expected values are not hard coded. An independent oracle inside the test reads
the `*.D` folder names and the AIA peak tables directly with scipy, without
`chromafig.reader`, and the pipeline output is compared with it. The same test
therefore works on any sequence folder. It checks:

| Check | Expected |
|---|---|
| Injection ids and total peak count | equal to the oracle |
| Detection wavelengths | exactly 1 |
| Injections with no peak in the window | the same injection ids as the oracle, each `no_peak_in_window` |
| `peaks.csv` data rows | one per injection, in injection order, empty area when not detected |
| Figure files | `PeakA_chromatogram` and `PeakA_quant`, each `.svg` and `.png`, non-empty |
| `summary.csv`, every condition (at least one has both detected and missing injections) | mean equals the mean of detected areas in `peaks.csv`, and differs from the zero-filled mean when some injections are missing |

The optional fixed count regression lives in `tests/test_reader.py`
(`test_reference_counts`) and runs when `CHROMAFIG_REF_COUNTS` is set.

## 4. Install check

```
python3 -m venv /tmp/chromafig-venv
/tmp/chromafig-venv/bin/pip install .
/tmp/chromafig-venv/bin/chromafig --version
```

`chromafig` with no argument starts the local server and opens a browser; stop it
with Ctrl+C and confirm the exit code is 0 (`echo $?`).
