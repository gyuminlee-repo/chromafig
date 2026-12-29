# chromafig

chromafig turns an Agilent ChemStation sequence folder into publication figures and
tidy CSV tables. It reads the peak tables ChemStation already integrated, lets you
pick a retention time window for each compound, and writes overlaid chromatograms
and peak tables. You can compare individual injections without grouping them.
Assign conditions to calculate group means and draw quantification bars.

## Desktop app

Download the installer for your operating system from the GitHub Releases page:

- Windows: `.msi` or setup `.exe`
- macOS: `.dmg` for Apple silicon (M1 or later). On an Intel Mac, install the
  Python package as described under Install below.
- Linux: `.deb` or `.AppImage`

The desktop app does not need Python. Unsigned builds may show Windows SmartScreen.
Choose **More info > Run anyway** to start the installer. macOS Gatekeeper may also
block the app. Right-click the app and choose **Open** the first time.

### Updates

At start-up the desktop app checks the latest GitHub release. When a newer version
is out it asks whether to update now. **Update now** downloads the new version,
checks its signature against the key built into the app, installs it and starts
chromafig again; changes not saved yet stay in the autosave. **Later** asks again at
the next start. Without a network connection the check is skipped quietly.

- Windows updates with the same installer type it was installed from (`.msi` or
  setup `.exe`), so a second copy is never installed next to the first.
- macOS and the Linux `.AppImage` replace themselves in place.
- chromafig does not replace a Linux `.deb` install itself; it offers to open the
  release page so the new `.deb` can be downloaded.
- If an update fails after the download, chromafig says why and starts again with
  the version installed now.
- Version 0.2.0 and earlier have no updater: install the next version by hand once.

## Building the desktop app

Developers can build the desktop app from the repository root. Install Python,
Node.js and Rust first, then run:

```
pip install -e ".[build]"
python scripts/build_sidecar.py
npm install
npx tauri build
```

The installers are written under `src-tauri/target/release/bundle/`. Cut a release
by pushing a tag that starts with `v`, or run the release workflow from the Actions
tab on GitHub.

Updater bundles are signed during the build. The release workflow reads the private
key and its password from the repository secrets `TAURI_SIGNING_PRIVATE_KEY` and
`TAURI_SIGNING_PRIVATE_KEY_PASSWORD`, and its public half is `plugins.updater.pubkey`
in `src-tauri/tauri.conf.json`. The release job then writes `latest.json` with
`python scripts/gen_latest_json.py <tag> <artifacts dir> latest.json`, which refuses
a tag that differs from the version in `pyproject.toml`. Keep a copy of the private
key outside GitHub: without it no update can reach the copies already installed. A
local build needs the same two variables set, or `createUpdaterArtifacts` stops the
build.

## Install

Python 3.10 or newer is required. Install into a virtual environment inside the
repository folder:

```
python3 -m venv .venv
.venv/bin/pip install -e .
```

A venv is needed because recent Linux distributions block `pip install` on the
system Python (PEP 668). Run the tool as `.venv/bin/chromafig`, or activate the venv
first. On Windows the paths are `.venv\Scripts\pip` and `.venv\Scripts\chromafig`.

The runtime dependencies are numpy, scipy, matplotlib and rainbow-api. rainbow-api
reads the DAD `.UV` files inside each `.D` folder for the spectrum views.

## Run

```
chromafig
```

This starts a small server bound to `127.0.0.1` on a free port and opens it in your
browser. If no browser opens, the address is printed in the terminal. You can also
pass a sequence folder to open it on start:

```
chromafig path/to/sequence_folder
```

Press Ctrl+C in the terminal to stop. The command exits with code 0.
On shutdown the server stops taking new work and waits up to 10 minutes for
requests already in progress, including exports. Idle connections do not delay
shutdown. An export still running at that limit may be incomplete.
On desktop the server reports its address before loading the initial sequence,
so a large sequence can still be loading when the window opens.

## Six steps on screen

The menu bar stays at the top of the window. File opens a folder or a saved session and
saves, View jumps to a step, and Help opens this guide or the latest release page in
the browser and shows the version. Ctrl+S saves, Ctrl+O opens a folder and Ctrl+Z is
Undo last change outside text fields (Cmd on a Mac). Buttons that act on one table or
figure stay in their step. Save, Open and Restore finish the active cell edit
and wait for pending changes. If a pending edit fails, the operation stops
instead of using the previous value.

1. Choose the sequence folder: paste its path, or pick it in the Data folders panel on
   the left, as in the ChemStation navigation tree. Folders that hold .D injections are
   marked as sequences and open with one click; the open one stays highlighted. The
   drive menu at the top of the panel switches drives (C:, D:, network drives on
   Windows; home, / and mounted volumes on macOS and Linux), and Current goes back to
   the folder that holds the open sequence. Under each sequence the panel shows its
   number of injections, whether the `.aia` export is there and the date of its newest
   `.D` folder, so you can check it before opening it. Hide closes the panel and
   Show folders brings it back. The injection table appears.
2. Check sample names and tick the injections to include. **Condition is optional
   for overlays.** A fresh sequence starts with every Condition blank. The instrument
   Description appears under the injection name as read-only metadata. Neither it
   nor a shared sample name groups injections. Give replicates the same Condition
   in the table, with Set condition or through Import sample map (CSV).

   Import sample map (CSV) can replace names, conditions, roles, standard
   concentrations and include flags in one step when the ChemStation sequence names
   are out of date. Each CSV row names one injection by its .D name, its sequence
   number (the digits at the start of the .D name), its vial or its sample name in the
   sequence. Check **Condition from** in the preview: `condition` or `group` can
   be preselected. With no column selected, the preview warns that current groups
   stay unchanged. Ungrouped injections stay separate, even if you change their names.
   For a multi-column group, pick the first column under **Condition from**, then
   **+ Add another column**. The preview joins nonempty values with spaces in pick
   order. If all selected values are blank, applying the map clears the condition
   for that row. Sample name from works the same way. A blank mapped concentration
   clears the level. An unknown role (for example QC) keeps the current role.
   Before anything changes, the preview lists every CSV row with the injection it
   names and each cell before and after. Rows that name no injection and unknown roles
   are listed there and need Apply anyway; any other problem in a row stops the import
   and nothing is changed. Export sample map
   (CSV) writes the table as it is now to `sample_map.csv` in the output folder (seq,
   .D name, vial, sample name, condition, role, concentration, include, and one
   `concentration:<peak>` column per peak; UTF-8 with BOM for Excel). Edit it and
   import it again to get the edited table back. A `concentration:<peak>` cell sets
   the level of that peak only, `-` means no level of that peak and an empty cell
   leaves the peak on the Conc. value.
   To change many rows at once, select them (tick Overlay, Ctrl+click or Shift+click
   an injection name, or pick a condition in Select rows with condition) and set role,
   condition, Conc. or Include for all of them from the bar above the table. Fill Conc.
   from condition reads the 1st, 2nd or last number of each condition,
   shows the new values before anything changes, and can set the role too;
   it works on the selected rows, or every row when none is selected.
   A column copied from Excel together with its header cell is pasted without that
   line when the header names the column (Condition, Conc., `sample_name`, ...); the
   note above the table says so. A first line that only looks like a header (the name
   of another column, or text a Conc., Role or Include column refuses while the next line
   fits) is asked about first. In a narrow window (about half of a 1920 px screen) `#`
   and Injection stay at the left edge while the table scrolls sideways, and Vial
   gives way.
3. Look at the signals in the Signal viewer (see below): overlay or stack injections,
   zoom, read the ChemStation peak table and check DAD spectra.
4. Define one or more peaks: pick the Peak window tool in step 03 and drag across a
   peak on the chromatogram, click Use as peak in the peak table, or type the start and
   end times, and give each peak a name. The window shows as a band on the plot until
   it is added, and every defined peak keeps a labelled band there. Name, From and To of a defined
   peak can be edited in its row. Renaming a peak carries its calibration,
   per-peak levels and axis labels to the new name. Undoing table edits respects
   that rename. Reusing a deleted name does not restore the old settings.
   A window that starts after the end of the run is refused, with the reason under the
   form so the page stays at step 04. Under the peak table a
   warning lists windows that run past the end of the run, find no peak in any
   included injection, or overlap another window, with the ChemStation peaks that the
   two windows would both count in `peaks.csv` and, for grouped injections, `summary.csv`.
   Preview the figures and choose calibration settings in the same step. The
   Conditions list next to the preview sets the order, display name, colour and
   visibility of each condition, and Width sets the final width of saved figures. Font,
   Traces and Legend (chromatogram only) and the X and Y axis label fields are next to Width (see
   Figure conditions and width below).
5. Review the live Results tables for peaks, condition summaries and calibrated concentrations. Filter rows, sort columns or copy a table into Excel or Prism without saving files. Copy for Prism copies one peak as a Prism Column table in the order and with the display names of the Conditions list, hidden conditions left out; Prism values picks Area or Concentration for a calibrated peak and starts at what the figure preview draws.
   For a calibrated peak the note under Copy for Prism also says how many copied values
   are under the LOD or LOQ or outside the standard range, and when the fit is marked
   Check fit (`Of the 8 measured values copied, 8 are below the LOD and 6 above the top
   standard. The fit is marked Check fit (R² -2.37): ...`); Prism gets the numbers only.
   Untick Include on a Peaks row to leave an injection out, the same switch as in
   step 02, so it leaves every peak: with more than one peak a note under the table names
   the other peaks and the value there (`006 is also left out of IAA (438.3, not flagged).`), with
   Undo. If its condition still has included rows, Summary counts it in `n_excluded`.
   Summary rows whose CV is above 20 % or
   whose replicates hold a Grubbs outlier (two-sided, alpha 0.05, three or more
   values) are highlighted with the reason, and the Peaks row of the outlier is highlighted
   too. These are suggestions only: nothing is excluded until you untick it. With
   Statistics on, a stats tab per peak lists every tested pair.
6. Save the figures, CSV tables and session when the review is finished. Choose
   folder walks the Data folders panel to the output folder; Open folder under the
   written files (and under Save this view) shows that folder in Explorer, Finder or
   the file manager. Before any peak is defined, Save keeps the table in
   `chromafig.json` alone. Save writes calibration and concentration files for every
   fitted peak, so above Save a note lists each fit marked Check fit (R² and the first
   warning) and each peak whose standard levels all come from the shared Conc. column
   while another peak has levels of its own, with Open calibration to check it first.
   The app withholds the entire concentration Prism CSV when the visible values have
   a limit, range or fit warning or include substitutions. Copy for Prism asks before copying those numbers
   without flags. Review the individual concentrations CSV instead. The ordinary
   figures and summaries still use the selected fill policy. A confirmed overwrite
   clears a previously exported Prism table if it is now withheld. If a
   Prism CSV from an earlier grouped save already exists, a later save with all conditions
   hidden or removed includes it in the normal overwrite confirmation and replaces it with
   an empty table. A fresh ungrouped save does not create Prism CSVs.

The sample map preview treats `culture` as `sample` (case insensitive).
Unrecognized roles still require confirmation.

### Separate DAD analysis

In step 06, expand **Separate DAD analysis**. Select a peak defined in step 04,
enter the center wavelength and full bandwidth in nm, and choose **Save DAD CSV**.
This writes `<peak>_dad_window.csv` only, not a new set of figures. The file records
the window, wavelength, bandwidth and units. These separate settings are not session edits.

The DAD signal is the mean of the selected channels. The baseline connects the
median signals of two 0.14 min intervals separated from the peak by 0.06 min
on each side, at their mean times. Both intervals must be covered. Signals at
the exact window edges are linearly interpolated between scans before trapezoidal
integration in mAU seconds.
Only included injections contribute. Assign at least three appropriate matrix
blanks the `blank` role; their mean plus 3 or 10 sample SD defines the area LOD
or LOQ. Standard areas are averaged by level and must increase with concentration.
Provide at least two positive levels with mean areas at or above LOQ. Per-peak
levels override the shared concentration. Missing levels do not enter the curve.
Samples are interpolated between adjacent standards on log area and log concentration.
Excluded, below-LOQ and out-of-range samples have no reported concentration.
Use this only for methods where these blank and calibration assumptions apply.

Edits are stored in a session file. The original ChemStation files are only read,
never changed. Between Saves every accepted change is also kept in an autosave file
of the per-user config folder (`autosave/` next to `output_folders.json`), so closing
the app or restarting the PC loses nothing: the next start offers the changes not
saved yet when they are newer than the last Save. A change is kept the moment the app
accepts it, also right after a large sequence opens: the fingerprints of the input
files are taken in the background meanwhile. A note next to Save and above the table
counts the changes, says "Saving change ..." while one is still on its way, and the
browser asks before the page is closed while any is not saved. Opening another
sequence with changes not saved asks first and says they stay in the autosave and are
offered when you open this sequence again; after a Save it asks nothing. Cancel keeps
the open sequence in the path field.

Each sequence saves into its own folder, `chromafig_out/<sequence name>` next to the
sequence, so two sequences of one project never overwrite the files of the other. The
folder you last saved a sequence to is remembered for that sequence. When you open a
sequence again, chromafig looks for its saved `chromafig.json` and offers to restore
the names, conditions, roles, concentrations, include flags, colours, peak windows,
calibration choices, error bar choice, figure condition list, figure width and
statistics settings; it warns when an input file changed since the save. Open session
file (or Load on an output folder) does the same for a session saved elsewhere.
Clicking the open sequence again only scrolls to its table, and Load on the same
folder reloads it from disk after asking; the changes not saved are offered again right
after the reload. Opening a saved session of the open sequence asks first, because it
replaces the changes not saved and removes their autosave.
Even after a restart, opening a saved session file or its output folder asks
before discarding edits in an equally recent or newer autosave for that sequence.
If session validation fails, the current sequence, edits and Undo history stay in place.
Restoring a session keeps saved conditions. If an older session lacks the
`condition_source: "explicit"` marker and a saved condition matches the instrument
Description, chromafig warns you to review it rather than clearing it.

## Signal viewer

The chromatogram panel works like the ChemStation signal view.

- Click an injection name to focus it. Ctrl+click (Cmd+click on a Mac) adds or removes
  an injection from the overlay, and Shift+click adds every row since the last click,
  as in the ChemStation sequence table. The Overlay column does the same with ticks.
  Neither moves the focus: one focused injection is drawn bold and on top, listed in
  the peak table, labelled with its RTs and the source of spectra. Without a clicked
  one the first shown injection is focused.
- Every drawn trace gets its own default colour from its position among the shown
  traces in injection order, so the same set of traces always gets the same colours:
  the first ten use the matplotlib default palette and each further trace takes the
  colour farthest from those already used. Its ChemStation marks (RT labels, the
  integration baseline and drop lines at the peak start and end) use the same colour.
  A picked colour that is hard to tell from another shown trace marks both chips in
  amber with a note, and above 12 overlaid traces a note suggests Stack.
- The key above the plot shows the part of the ChemStation header that every trace
  shares once, for example `DAD1 A, Sig=280,4 Ref=off  ·  sequence`, then one chip per
  trace with its colour, the sequence number from its .D name and its label. Trace
  labels offers the condition, sample name or both. Ungrouped traces use the sample
  name, with the injection ID for missing or duplicate names, never a replicate
  number. For a shared condition, the default label adds distinct sample names in
  parentheses or uses `rep N` in sequence order. Hover a chip for the full header.
  When the chips do not fit on one
  line the key shows one line and Show all N traces opens the rest. Click the
  colour square of a chip to change the colour of that trace. Save this view uses
  the same colours, and so does the per-peak chromatogram figure when Traces in step
  04 is set to Each injection; the other modes colour grouped samples by condition. Reset colours
  clears only the colours you picked; the other traces keep theirs.
- The peak table lists the focused injection; picking another one in the menu above
  the table focuses it. It includes the ChemStation peak Type (BB, BV, VV, VB).
- Drag a box to zoom. A nearly flat drag zooms time only and keeps the y axis on the
  data; a box that sets y keeps that y range through the mouse wheel, panning and
  redraws. The mouse wheel zooms time. Shift+drag or a middle-button drag pans, and
  the Left and Right keys pan by a tenth of the window once the plot has been
  clicked. Previous zoom or Backspace steps back one zoom: each box zoom, each pan drag
  and each wheel or arrow-key gesture (turns or presses close together) is one step.
  Reset zoom or a double-click shows the whole run with y on the data again. A defined
  peak band that starts left of the view keeps its name at the left edge of the plot.
- The readout line above the plot shows the time under the pointer, the signal of
  the trace listed in the peak table and that of the trace nearest the pointer, in
  recorded mAU.
- Each plot lists its traces once, in the key above it (the trace chips here, the
  spectra list for spectra); no plot repeats the names in a legend under it. The
  spectra plot has its own readout line with the wavelength under the pointer and the
  value of the nearest spectrum.
- Switch between overlay (one axis) and stack (one trace per row). Each stacked lane
  carries its label at the left end of its baseline. Offset sets the lane spacing in
  mAU. It starts at 1.1 times the largest range (highest minus lowest point) of one
  trace in the shown time window, so no peak runs into the lanes above it, and follows
  the zoom, so a zoom on a small peak is not flattened by the solvent peak, until you
  type a value; Fit to view sets it from the window again. A stacked y axis has no
  values, since the lifted lanes are not mAU; one scale bar in mAU at the right of
  the bottom lane gives the scale. Normalize lanes instead scales each lane to its own
  maximum in the time window so small traces are not flat, with a scale bar in mAU at
  the right of each lane.
- Save this view writes the current range in the figure formats of step 06, with a
  CSV of the shown data, into the `views` subfolder of the output folder; the line
  next to the button shows that folder. Each CSV column names its injection after the
  label, for example `Trp2.5 [015-P2-B9-#9.D] (mAU)`, so injections with the same
  label stay apart; the figure legend keeps the label alone. Without a File name the name holds the time
  range, the layout, the number of traces and a short key of everything else drawn
  (y range, colours, offset, labels), so two different views never overwrite each
  other. The saved view keeps the RT labels chosen above the plot (focused trace,
  all traces or none) and the ChemStation baselines and drop lines of the recorded
  signal. Legend puts the overlay legend outside right, inside the plot or nowhere,
  and Width fixes the final width. The legend follows injection order and the
  focused trace is drawn on top. RT labels that would overlap at the saved width are
  left out, as on screen, where labels of different traces also keep a gap so two never
  read as one number; zoom in to keep more of them. A stack is saved with its lane
  labels and scale bars, with Normalize lanes on or off.
- Alt+click a time point (Option+click on a Mac), or click it with the Spectrum tool,
  to see the DAD spectrum there; a plain click does nothing, so focusing the plot
  adds no stray spectra. A dashed line in the colour of the spectrum marks its time on the
  chromatogram. Several spectra can be overlaid, optionally normalized. Spectra of one
  injection share its colour and differ in line style (purity up dashed, apex solid,
  down dotted). Normalize and the starting y range use only the channels purity
  compares, so solvent noise at low wavelengths does not flatten a small peak, and the
  wavelength axis starts at the first of those channels (a note under the plot says
  where), so the noisy short-wavelength channels are not drawn as a block of lines. Subtract takes
  a background off the spectra you add: the spectrum at the start of the peak that
  holds the time, the straight baseline from the start to the end of that peak (the one
  purity uses), or the spectrum at a time you enter. A spectrum outside every peak
  stays raw and its label says so. Save spectra writes the spectra as shown: their line
  styles, the zoomed wavelength and y range, and the Legend and Width of the save bar.
  Without a wavelength zoom the figure starts at the same channel as the plot and the
  CSV keeps every channel. What all saved spectra share, such as the injection and the
  subtracted baseline, is written once above the plot and each legend entry keeps the
  rest (`up 4.292 min`); the CSV columns keep the full label and the injection.
- DAD extract re-extracts the chromatogram at another wavelength. Center takes one
  wavelength or up to four separated by commas (`220, 280`): each injection gets one
  trace per wavelength in its own colour, and the wavelengths differ in line style
  (solid, dashed, dotted, dash-dot) on screen, in the chip and in the saved view. A
  wavelength outside the DAD range of the file, or a bandwidth of 0 or wider than that
  range, is refused and the inputs go back to the extract still drawn.
- The Purity column of the peak table compares the spectra of one peak (click Purity
  in its row) or of every peak of the listed injection (Purity for all peaks). A click
  on a value adds the up-slope, apex and down-slope spectra with the peak baseline
  subtracted, which are the spectra that were compared; a second click takes them out
  again, and a spectrum already in the list is never added twice. Purity for defined peaks in
  step 05 does the same for every detected defined peak; the Peaks table and
  `peaks.csv` then carry `purity_up`, `purity_down` and `purity_note`.

Peak areas, RTs and every other peak value in `peaks.csv` and `summary.csv` still come
from the ChemStation peak table in the AIA export; only the purity columns come from
the DAD file. Signals re-extracted from the DAD file are
for viewing and figures only. Peak purity is a match factor (cosine squared of two
spectra times 1000). The up-slope and down-slope spectra are taken where the
baseline-corrected total absorbance falls to half of the apex, and each is compared
with the apex spectrum. It is not claimed to equal the ChemStation Purify value.
No number is shown, only the reason, when the peak cannot be compared: fewer than
five DAD scans, a corrected apex that is not positive, an apex below 10 times the
noise (ICH Q2 quantitation convention; noise by the DER_SNR estimate), or a signal
that reaches half height only at the edge of the peak window.

## Figure conditions and width

- The Conditions list beside the figure preview holds every condition of the included
  sample injections. Drag a row or use its arrows to change the order; the order is used
  by every figure and by the rows of `summary.csv` and the concentration summaries.
- Type a display name to replace the lab shorthand in the figures, for example
  `Control` for `0`; an empty name shows the condition. Prism columns use display
  names. Peak and summary tables keep the condition itself.
- The colour square sets the colour of a condition in the chromatogram, quantification
  and concentration figures; the arrow-circle button returns it to the default.
- Hide leaves a condition out of the figures, so a group without the peak does not take
  axis space. Hidden conditions stay in peak and summary tables but are omitted
  from Prism tables and statistical comparisons. The default colour of a
  condition comes from its place in the whole list, hidden ones included, so hiding a
  group leaves the colours of the others as they were and two figures of one paper
  use the same colour for the same condition.
- Show n under labels adds the line `n=5 +1 n.d.` under each bar label, or leaves
  it out; an injection without a signal file counts as `no signal`. In the Concentration
  figure the line counts not detected injections and concentrations below 0 apart, for
  example `n=3 +6 n.d. +2 <0`.
- Not detected counts as, next to Error bars, sets what an included injection without
  the peak counts as: Left out (the default), 0, or LOD ÷ 2 of the calibration of that
  peak. The choice applies to the bars, points, error bars, statistics, summaries and
  Prism tables, is named above the plot (`Mean ± SD; n.d. = 0`) and under each bar
  (`n=5 +6 n.d.=0`), is written in the `not_detected_as` column of `summary.csv` and
  `<peak>_concentration_summary.csv`, and is saved in the session. LOD ÷ 2 is a
  concentration, so areas then stay left out. For concentrations 0 and LOD ÷ 2 stand in
  for every sample without a value to report: not detected, under the LOD of the fit
  and below 0 (`Mean ± SD; n.d., < LOD, < 0 = LOD/2`, `n=0 +11 <LOD=LOD/2`, counted in
  `n_filled`), so a substituted value never lies above a measured one. Left out leaves
  out not detected and below 0 and keeps the measured values under the LOD. Substituted
  points are drawn as a grey x with their own key above the plot.
- Below LOQ shown as, next to it, sets how a sample concentration under the LOD or LOQ
  of the fit is reported. Either way its Flag reads `< LOD` or `< LOQ` in the panel and
  in `<peak>_concentrations.csv`, and the Concentration figure draws it as an open
  down triangle. Value, flagged (the default) keeps the number; `< LOQ` text puts
  `< LOD` or `< LOQ` in place of it in the concentration table and
  `<peak>_concentrations.csv`. Means, statistics and Prism tables keep the value. The
  choice is saved in the session.
- Equation and R² in plot, shown with the Calibration kind, writes the model, the
  fitted equation, R² and n inside the calibration figure, in the preview and the
  saved files, and is saved in the session.
- A fitted peak without a unit gets a note next to the figure kinds and above Save:
  its figures and CSVs then say `concentration units`.
- Width fixes the final width of every saved figure: 85 mm (one column), 130 mm
  (1.5 column), 180 mm (two columns, the default) or a custom width of 40 to 260 mm.
  Text keeps the style size in points (9 pt tick labels), so a figure placed at that
  width in the journal layout is not scaled. Long labels wrap at spaces to the width of
  their bar instead of widening the figure, and a word is never cut. When a word is
  wider than its bar, as with four conditions at 40 mm, the labels stand upright (with
  the n line only when it fits beside them) and a note under the preview gives the
  width from which they lie level. A long y label wraps to the height of the axes.
  Significance brackets are spaced by the height of their labels; when there are more
  levels than the axes can hold at the text size, the bars keep a fifth of the height
  and the note says so. Auto (fit content) sizes each figure to its content.
- Font sets the font family of every figure: the default DejaVu Sans, Arial,
  Helvetica, Liberation Sans or Times New Roman. A font that is not installed is
  marked so; SVG and PDF still name it first, so they show it on a computer that has
  it, and the preview, PNG and TIFF are drawn in DejaVu Sans.
- Traces sets how the chromatogram figure draws the injections: one colour per
  condition (the default), each injection in its step 03 colour with its own legend
  entry, or the mean trace of each condition with its lowest to highest value shaded
  and `n` in the legend. The mean and shaded range use only times covered by
  every trace in the group. With no shared time interval, neither is drawn.
  In all three modes, included samples with a signal but
  no condition remain individual traces. Mean per condition never averages them.
  An explicitly picked injection colour overrides that individual trace in grouped
  and mean modes. Default per-injection colours are used only in Each injection mode
  and do not override condition or individual colour assignment.
- Legend (chromatogram only) puts the legend of `<peak>_chromatogram` outside right
  (the default), inside the plot or nowhere; inside or none gives the axes the whole
  width, which helps at 85 mm.
- X axis label and Y axis label replace the axis labels of the figure kind on show for
  that peak, for example `IAA (µM)` or `A280 (mAU)`; an empty field uses the default
  shown in it. Text between two `$` is read as math, so `A$_{280}$` gives a subscript.
- Figure formats in step 06 choose the files of every saved figure: SVG with editable
  text, PDF with the font embedded as TrueType, PNG at 300 dpi and TIFF at 600 dpi
  (LZW compressed). PNG and TIFF are RGB on white with no alpha channel, as journal
  production checks such as PLOS ask. SVG and PNG are on by default.
- Error bars is kept with the other figure options as soon as it changes, so a reload
  shows the choice and a later Save writes it.
- Font, Traces, Legend, axis labels and formats are saved in the session with the other
  settings.

## Statistics

The Statistics box under the Conditions list tests the conditions drawn in the
Quantification and Concentration figures and draws brackets over the bars. It is off
until you tick Test and mark significance.

- Test: Welch t-test (unequal variances, uncorrected for multiple pairs) or one-way
  ANOVA followed by Dunnett against the reference or Tukey HSD over all pairs (scipy).
- Compare: each condition against a reference or all pairs. An empty reference
  selects the first testable condition in figure order. If a reference you picked
  has fewer than two usable values, no other condition replaces it. The table
  explains why the comparison was skipped and the statistics CSV contains a
  `note` row with blank test measurements.
- The test uses the values the figure draws: detected areas of included samples in the
  Quantification figure, calibrated concentrations in the Concentration figure, and not
  detected injections when Not detected counts as is 0 or LOD ÷ 2. Hidden
  conditions and conditions with fewer than two values are not tested. When no pair of
  the figure on show is tested, a note under the Statistics box says why, for example
  `Not tested: Trp2.5wo has 1 value; a test needs two conditions with 2 or more values.`
- Marks: stars (`*` p < 0.05, `**` < 0.01, `***` < 0.001, `****` < 0.0001) or
  p values. Only pairs with p < 0.05 get a bracket unless Show ns pairs is ticked.

## Output files

With peak definitions but no conditions, `peaks.csv` keeps each injection with
blank `condition` and `replicate` fields. The chromatogram still shows individual
traces. Group summaries have headers only, bar charts have no bars, and there are
no statistical comparisons. Calibration and individual sample concentrations do
not require a condition.

Save writes Prism CSVs only if at least one non-hidden sample condition exists.
A condition with all its samples excluded still has an empty column.
When a save replaces existing files, `overwrite` must be the JSON boolean `true`;
text such as `"false"` never confirms replacement.

Save checks output names before writing. If two figure or statistics filenames
collide, even after case folding or Unicode normalization, rename a peak.
When outputs no longer apply (for example after turning off Statistics), Save
asks before moving them into a `previous-*` subfolder. Before moving old outputs
or clearing obsolete Prism tables, it checks the sequence and file hashes in
`chromafig.json`. If files have changed or an older session lacks those hashes,
choose a new output folder. Separate sample map, DAD and view exports are not
part of this cleanup.

For each peak definition `<peak>`:

| File | Content |
|---|---|
| `<peak>_chromatogram.svg`, `.png` | Overlaid chromatograms of the included injections around the window, coloured as set by Traces |
| `<peak>_quant.svg`, `.png` | Mean peak area per condition with individual injections and the error bars chosen next to the figure kind (SD, SEM or 95 % CI from the t distribution), named above the plot |
| `<peak>_calibration.svg`, `.png` | Standards and the fitted curve (only when the peak has a calibration) |
| `<peak>_concentration.svg`, `.png` | Mean calibrated concentration per condition with each sample, the chosen error bars and the unit on the axis; samples outside the standard range are open circles, samples under the LOD or LOQ open down triangles, values put in by Not detected counts as a grey x, and a dashed line marks the LOQ; when the LOQ lies more than 1.5 times above the data top, the axis keeps to the data and the key above the plot reads `LOQ = 48.8 µM (above the axis)` (only when the peak has a calibration) |
| `<peak>_concentration_summary.csv` | One row per condition: samples, how many have a concentration, how many were not detected (`n_not_detected`) or came out below 0 (`n_below_zero`), how many lie outside the standard range or below the LOQ, how many took the Not detected counts as value (`n_filled`), mean, SD, SEM and CV of the concentration, with the unit, model, weight, LOQ, fit status and `not_detected_as` (only when the peak has a calibration) |
| `<peak>_prism.csv` | The areas as a Prism Column table, the same as Copy for Prism: one column per condition in the order and with the display names of the Conditions list, hidden conditions left out, a condition whose injections are all excluded kept as an empty column, one row per replicate |
| `<peak>_concentration_prism.csv` | Calibrated concentrations without limit, range, fit or substitution warnings |
| `<peak>_calibration.csv` | One row per standard (`row_type` standard): concentration, area, whether it was used and why not, back-calculated concentration and error, and the fit (model, weight, coefficients, R², LOD, LOQ); then one row per level (`row_type` level) with the mean area, the number of standards in the fit in `used`, the mean back-calculated error, `level_n` and `level_rsd_percent` |
| `<peak>_concentrations.csv` | One row per included sample injection: area, concentration from the calibration, a flag for areas outside the standard range, below 0 or not detected and for concentrations under the LOD or LOQ (`< LOD`, `< LOQ`), and the fit status and warnings of the calibration |
| `<peak>_stats.csv` | One row per tested pair of conditions on the area: method, n and mean of each group, test statistic, p value and mark, and the ANOVA F and p (only with Statistics on) |
| `<peak>_concentration_stats.csv` | The same on the calibrated concentration (only with Statistics on and a calibration) |

Once per run:

| File | Content |
|---|---|
| `peaks.csv` | One row per injection and peak definition, including injections that were excluded or had no peak in the window |
| `summary.csv` | One row per condition and peak definition: counts (including `n_excluded`, the injections you left out), mean, SD, SEM and CV of the area, a `suggestion` when the CV is above 20 % or Grubbs finds a possible outlier, and `not_detected_as` (Not detected counts as) |
| `chromafig.json` | Session: edits, peak definitions, chosen peaks and settings |

Every figure is written in each chosen format (`.svg`, `.pdf`, `.png`, `.tiff`); the
tables list the default SVG and PNG. With `P` peak definitions and `F` formats a save
writes `2FP` figure files and two shared CSVs, plus `2F` figure files and three CSVs
for each calibrated peak. When Prism columns exist, add one area CSV per peak and
one concentration CSV per calibrated peak that passes the Prism checks. Save this view and Save spectra write into
`views/` in the same folder. With
Statistics on, each peak adds `<peak>_stats.csv`, and a calibrated peak also
`<peak>_concentration_stats.csv`. CSV files
are UTF-8 with BOM so that Excel opens non-ASCII sample names correctly. SVG text is
kept as text, not converted to paths, so it stays editable.

An injection with no peak in the window is reported as not detected, never as an
area of 0. Means and spreads use detected injections only unless Not detected counts
as is set to 0 or LOD ÷ 2, and `summary.csv` reports next to each mean how many
injections were not detected (`n_not_detected`, the `n.d.` of the figures) and how many
had no area at all (`n_missing`, which adds injections without a signal file).

## Calibration

Give the standard injections the role `standard` and a concentration (type it in the
Conc. column or import it with the sample map), set the unit, and define the peak.
The Calibration panel under the figure preview fits the standards that are included,
have a concentration and were detected:

- Conc. is the level of every peak. A mixed standard (for example Trp and IAA in one
  vial at different levels) gets a level per peak: type it in the Conc. cell of the
  Standards table in the Calibration panel, or press Paste levels and paste one
  column from Excel in the order of that table. Those levels apply to the previewed
  peak only; the Level from column says whether a level comes from the Conc. column
  of the table or was set for this peak, and Use Conc. goes back to the shared value. The unit is
  set per peak in the same panel.

- Models: straight line, straight line through the origin, and power (`area = a · c^b`,
  fitted on log-log axes). R² is computed on the area scale for all three so they
  can be compared.
- Weighting `1/x` or `1/x²` for the straight lines. Over a wide concentration range an
  unweighted line is set by the top standards and the low standards back-calculate
  badly; the panel lists the worst back-calculated error of each model so the
  difference is visible before you choose.
- A standard at concentration 0 cannot enter a `1/x`, `1/x²` or power fit. With
  Leave 0 levels out of weighted and power fits ticked (the default, shown when a 0
  level exists) those fits leave it out and its Note reads `not used: zero level`;
  the unweighted straight lines still use it.
- Untick Use in fit in the Standards table to leave one standard out of the fit of
  this peak, for example an outlier. This does not change Include or its condition.
  The calibration figure draws it as an open circle when the axes allow it, its Note reads
  `left out of fit` and the session keeps the choice.
- The Standards table groups the standards by level, lowest first, with a level row
  that gives n, the mean area, the %RSD of the areas and the mean back-calculated
  error of the standards in the fit.
- Calibration in the figure kind switch previews the calibration figure at the size
  Save writes it; it is enabled once the peak has a fit.
- LOD and LOQ are given for unweighted straight lines only, as 3.3 and 10 times the
  residual standard deviation over the slope (ICH Q2 calibration method). They are not
  the blank-based limits.
- A calibration needs at least three usable standards at two or more concentrations.
  When it cannot be fitted the panel names the levels without a point in the fit, for
  example `Only 1 level has the peak detected (10); 30, 60 and 100 have no detected
  standard.`, and the disabled Calibration and Concentration buttons repeat it.
- Each fit gets a status. It is marked Check fit when R² is below 0.99, when a
  non-zero standard back-calculates outside ±15 % of its concentration (±20 % for the
  lowest non-zero standard; FDA 2018 and EMA 2011 bioanalytical method validation),
  when a 0-level standard back-calculates at or above the LOD, or when LOD or LOQ lies
  above the top standard. A 0 level has no relative error, so it is not counted in the
  ±15 % check. The warnings are shown in the panel and
  repeated in `<peak>_concentrations.csv`. A negative computed concentration is
  reported as `< 0 (below range)` with no value.

## Supported ChemStation input

One sequence folder from OpenLab CDS ChemStation Edition containing:

| Path | Used for |
|---|---|
| `*.D/SAMPLE.XML` | Sample name and read-only instrument Description, not a grouping condition |
| `*.D/acq.txt` | Detection wavelength, flow, injection volume, column temperature |
| `*.aia/*.cdf` | Detector signal and the integrated peak table (AIA / ANDI export) |

Each `.cdf` file is matched to its `.D` folder through its `source_file_reference`
attribute, not by file name order. The `.D`, `.aia` and `.cdf` extensions and
injection references are matched without regard to case. Injection names keep
their spelling on disk and must be unique ignoring case. Brackets in folder
names are literal. Export the AIA files from ChemStation before opening the folder.

## Limitations

- Peak areas, heights, widths and symmetry come from the ChemStation integration in
  the AIA export. Only the separate DAD export re-integrates the signal.
- Version 1 supports a single detection wavelength per sequence. A sequence whose
  injections use different wavelengths is rejected.
- A command line interface for batch use is planned for a later version.

## Development

Tests use the standard library `unittest`. See [docs/rerun.md](docs/rerun.md) for
the exact commands, including the optional reference sequence regression run.

## License

MIT
