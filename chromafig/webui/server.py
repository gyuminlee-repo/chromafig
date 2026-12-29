"""Local browser app: a standard library HTTP server, one page, a small JSON API.

The server binds to 127.0.0.1 only and keeps every edit in memory, with a copy of the
session after each accepted change in a per-sequence autosave file of the per-user config
folder, so a closed app or a restarted PC keeps the work not saved yet. Source files are
only read. Figures and CSVs are written on save, into the output folder the user picks.

Endpoints:
    GET  /                      the page
    POST /api/open              {path, discard?, session?}  a sequence folder, a saved
                                chromafig.json or the output folder that holds one
    POST /api/restore           {path}  re-apply a saved session to the open sequence
    GET  /api/injections
    GET  /api/results
    POST /api/edit              {injection_id, field, value} or {edits: [{injection_id,
                                field, value}, ...]}; a batch applies all or none
    POST /api/peaks             {definitions: [{name, lo, hi, was?}]}; was is the old name
                                of a renamed peak, whose calibration choice moves along
    GET  /api/figure?kind=chromatogram|quant|calibration|concentration&peak=<name>
                                image/svg+xml
    POST /api/unit              {unit, peak?}  unit of one peak, or the default unit
    POST /api/levels            {peak, levels: [{injection_id, value} or {injection_id,
                                reset: true}]}  concentrations of one peak, all or none
    POST /api/figure-options    {order?, labels?, colors?, hidden?, show_n?, size?,
                                custom_mm?, formats?, font?, overlay?, axis_labels?,
                                not_detected?, error_bar?}
                                condition list, width, file formats, font, chromatogram
                                overlay, axis labels of the figures, what a not
                                detected injection counts as (omit, zero, lod_half) and
                                the error bar of the bar figures (sd, sem, ci95)
    POST /api/save              {output_dir, overwrite?, discard?}  without peak definitions
                                only the session (chromafig.json) is written; while an
                                autosave is on offer and not restored it answers 409
                                (confirm: discard) unless discard is set
    POST /api/reveal            {path}  open a folder this run wrote into in Explorer, Finder
                                or the desktop file manager
    POST /api/open-link         {target}  open the user guide or the latest release page
                                (one of HELP_LINKS) in the default browser
    GET  /api/signal?ids=<a,b>&source=aia|dad&center=<nm[,nm...]>&bw=<nm>
                                a DAD extract draws one trace per injection and wavelength
    GET  /api/peaks-of?id=<injection>
    GET  /api/spectrum?id=<injection>&t=<min>&ref=none|start|baseline|<min>&index=<peak>
                                ref subtracts the spectrum at the start of the peak that
                                holds t (or peak index), the start-to-end baseline purity
                                uses, or the spectrum at a time
    GET  /api/purity?id=<injection>&index=<peak index>
    GET  /api/purity-all?id=<injection>  purity of every peak of one injection
    POST /api/purity-defined    {}  purity of every detected defined peak (step 05 column)
    POST /api/view-figure       {ids, source, center?, bw?, x_range, y_range?, mode,
                                 offset, normalize_lanes?, output_dir, overwrite?, name?,
                                 rt_labels?, focus?, legend?, width_mm?}  into <output_dir>/views
    POST /api/spectra-figure    {items: [{id, t, label, ref?, index?}], normalize, output_dir,
                                 overwrite?, name?}  into <output_dir>/views
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime
import hashlib
import io
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import warnings
import webbrowser
from collections import Counter
from collections.abc import Sequence
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import parse_qs, urlparse

import matplotlib
import numpy as np

from chromafig import (
    __version__,
    calibration,
    export,
    figure,
    peaks,
    reader,
    samplemap,
    session,
    spectra,
    stats,
    window,
)
from chromafig.models import NO_SIGNAL_FILE, Injection, Peak, PeakDefinition, PeakHit

HOST = "127.0.0.1"
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/vendor/uplot/uPlot.iife.min.js": (
        "vendor/uplot/uPlot.iife.min.js",
        "text/javascript; charset=utf-8",
    ),
    "/vendor/uplot/uPlot.min.css": (
        "vendor/uplot/uPlot.min.css",
        "text/css; charset=utf-8",
    ),
}
TEXT_FIELDS = ("sample_name", "condition")
ROLES = samplemap.ROLES
# Column names of the step 02 table, for the Undo button's label.
FIELD_LABELS = {
    "sample_name": "Sample name",
    "condition": "Condition",
    "role": "Role",
    "include": "Include",
    "concentration": "Conc.",
    "color": "Colour",
}
# Table changes Undo can step back through.
UNDO_DEPTH = 50
FIGURE_KINDS = ("chromatogram", "quant")
# Figures that need a fitted calibration of their peak.
CALIBRATED_KINDS = ("calibration", "concentration")
# Reason on a standard the user left out of one peak's fit in the Calibration panel.
LEFT_OUT_REASON = "left out of fit"
# Final width of saved figures: journal column presets in mm, a custom width or "auto",
# which sizes each figure to its content as before.
FIGURE_WIDTHS_MM = {"85": 85.0, "130": 130.0, "180": 180.0}
FIGURE_SIZES = (*FIGURE_WIDTHS_MM, "custom", "auto")
MAX_DISPLAY_NAME_CHARS = 60
MAX_AXIS_LABEL_CHARS = 80
# Font families offered for figures; "" keeps the style font (DejaVu Sans).
FONT_CHOICES = ("", "Arial", "Helvetica", "Liberation Sans", "Times New Roman")
# Save this view and Save spectra write into this subfolder of the output folder.
VIEWS_DIR = "views"
RT_LABEL_CHOICES = ("focused", "all", "none")
# Characters of the content key in a saved view's default file name.
_VIEW_KEY_CHARS = 6
SOURCES = ("aia", "dad")
# Extract wavelengths drawn at once; the wavelengths of one injection differ in line style.
MAX_WAVELENGTHS = 4
WAVELENGTH_STYLES = ("solid", "dashed", "dotted", "dashdot")
VIEW_MODES = ("overlay", "stack")
LABEL_SOURCES = ("condition", "sample", "both")
MAX_BODY_BYTES = 1_000_000
SESSION_FILE = "chromafig.json"
SAMPLE_MAP_FILE = "sample_map.csv"
# Remembered output folder per sequence, in the per-user config folder.
OUTPUT_FOLDERS_FILE = "output_folders.json"
# Subfolder of the per-user config folder with one autosave file per sequence.
AUTOSAVE_DIR = "autosave"
# Requests that change what a session holds (app.js CHANGE_URLS); each is autosaved.
CHANGE_PATHS = frozenset(
    {
        "/api/edit",
        "/api/undo",
        "/api/peaks",
        "/api/calibration",
        "/api/figure-options",
        "/api/statistics",
        "/api/unit",
        "/api/levels",
        "/api/map-apply",
    }
)
# Peak names become file names, so keep them portable across Windows and Linux.
_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

# matplotlib rcParams are process global; one render at a time keeps styles apart.
_RENDER_LOCK = threading.Lock()


class ApiError(Exception):
    def __init__(self, message: str, status: int = HTTPStatus.BAD_REQUEST, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


@dataclasses.dataclass
class Edit:
    sample_name: str
    condition: str
    role: str = "sample"
    include: bool = True
    concentration: float | None = None
    # Concentration of one peak in this injection, set in the Calibration panel; it
    # overrides `concentration` for that peak only, so a mixed standard holds a level
    # per analyte. None means the injection has no level for that peak. The dict is
    # replaced, never changed in place, so dataclasses.replace() copies stay apart.
    peak_concentrations: dict = dataclasses.field(default_factory=dict)
    # Trace colour the user picked in the signal view, "#rrggbb"; None means the default palette.
    color: str | None = None


class AppState:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.seq_dir: str | None = None
        self.injections: list[Injection] = []
        self.edits: dict[str, Edit] = {}
        self.definitions: list[PeakDefinition] = []
        self.warnings: list[str] = []
        self.acquisition: dict = {}
        self.condition_source = "explicit"
        self.dad_default: dict = {"center": None, "bandwidth": None}
        self.has_dad: set[str] = set()
        self.error: str | None = None
        # 피크 정의 이름마다 고른 검량선 (모델, 가중치)
        self.calibrations: dict[str, tuple[str, str]] = {}
        # Peaks whose weighted and power fits keep standards at concentration 0; every other
        # peak leaves them out of those fits, which cannot take a 0 level.
        self.zero_kept: set[str] = set()
        # Standards left out of the fit of a peak, by peak name; Include still holds them.
        self.left_out: dict[str, set[str]] = {}
        self.concentration_unit = ""
        # Unit per peak name; a peak without one uses concentration_unit.
        self.peak_units: dict[str, str] = {}
        # Error bar of the quantification figure: one of figure.ERROR_BARS.
        self.error_bar = "sd"
        self.figure_options = _default_figure_options()
        # Significance test and brackets of the quantification figures.
        self.statistics = _default_statistics()
        # A saved session that matches the open sequence and has not been restored yet.
        self.session_offer: dict | None = None
        # What the last restore applied, shown once on the page.
        self.restored: dict | None = None
        # (label, edits before the change), newest last: what "Undo last change" puts back.
        self.undo_stack: list[tuple[str, dict[str, Edit]]] = []
        # Output folder per sequence (normcase path), read from the config folder.
        self.output_dirs: dict[str, str] = _read_output_dirs()
        # DAD cubes load lazily on first use; None marks a .D folder without .UV.
        self.cube_lock = threading.Lock()
        self.cubes: dict[str, spectra.DadCube | None] = {}
        # Purity per (injection, peak index). It depends only on the cube and ChemStation's
        # peak, so it lasts until a sequence is loaded again.
        self.purities: dict[tuple[str, int], dict] = {}
        # Accepted changes since the last Save or the restore of a saved session.
        self.unsaved_changes = 0
        # Raised under the lock by every POST and sent with each snapshot, so the page can
        # tell which of two overlapping replies the server answered last (requests run on
        # parallel threads and their replies can arrive in either order). It starts from
        # the clock in ms (JSON numbers stay exact) so a restarted server never answers
        # below the last snapshot an open page holds.
        self.revision = int(time.time() * 1000)
        # When the open sequence was last saved to an output folder (UTC ISO), if known.
        self.last_saved_at: str | None = None
        # What the autosave file holds, as JSON text, so a request that changes nothing
        # is not counted and writes nothing.
        self._autosaved: str | None = None
        # Unlike the change baseline, only a successful write owns an autosave.
        self._written_autosave: str | None = None
        # The offered session as read at open: a restore applies it even after later edits
        # have replaced the autosave file it came from.
        self._offer_data: dict | None = None
        # Set once the user has let a change replace the autosave on offer: later changes
        # in this run are not asked about again.
        self._offer_replaced = False
        # Input fingerprints of the loaded sequence for the autosave. A thread takes them
        # when the sequence opens (seconds for a large folder on a slow disk), so the first
        # change is kept at once; the event is set once they are in.
        self._inputs: list[dict] | None = None
        self.inputs_ready = threading.Event()
        self.inputs_ready.set()
        # The autosave file was written before the fingerprints were in: the scan thread
        # writes it again with them.
        self._autosave_needs_inputs = False
        # Folders written into in this run (normcase paths); Open folder opens only these.
        self.written_dirs: set[str] = set()
        self._archive_offer: tuple[str, tuple[Path, ...], tuple[Path, ...]] | None = None

    def browse(self, path: object) -> dict:
        """폴더 하나의 하위 폴더 목록. .D 폴더를 담은 폴더는 시퀀스로 표시한다.

        path 가 비면 열린 시퀀스의 상위 폴더, 없으면 홈 폴더에서 시작한다.
        """
        if isinstance(path, str) and path.strip():
            where = _user_path(path)
        elif self.seq_dir:
            where = os.path.dirname(self.seq_dir)
        else:
            where = os.path.expanduser("~")
        roots = _places()
        drive = next((r for r in roots if _same_path(r["path"], where)), None)
        if drive and drive.get("connected") is False:
            raise ApiError(
                f"{drive['label']} is not connected: nothing is mounted at {where}."
            )
        try:
            children = sorted(
                (e for e in os.scandir(where) if e.is_dir() and _listed_folder(e)),
                key=lambda e: e.name.lower(),
            )
        except FileNotFoundError as exc:
            raise ApiError(f"No such folder: {where}") from exc
        except NotADirectoryError as exc:
            raise ApiError(f"Not a folder: {where}") from exc
        except PermissionError as exc:
            raise ApiError(f"Cannot read {where}: permission denied.") from exc
        except OSError as exc:
            # 빈 CD 드라이브, 끊긴 네트워크 드라이브
            if drive:
                raise ApiError(
                    f"{drive['label']} is not connected or holds no disc "
                    f"({exc.strerror or exc})."
                ) from exc
            raise ApiError(f"Cannot read {where}: {exc.strerror or exc}") from exc
        entries = []
        for entry in children:
            if entry.name.upper().endswith(".D"):
                continue
            details = _sequence_details(entry.path)
            entries.append(
                {
                    "name": entry.name,
                    "path": entry.path,
                    "sequence": details is not None,
                    "details": details,
                    "session": os.path.isfile(os.path.join(entry.path, SESSION_FILE)),
                }
            )
        # Up stops at a drive or volume: the drive menu moves between them.
        parent = os.path.dirname(where)
        at_top = parent == where or (drive is not None and drive.get("drive", True))
        return {
            "path": where,
            "parent": None if at_top else parent,
            "sequence": _holds_injections(where),
            "details": _sequence_details(where),
            "session": os.path.isfile(os.path.join(where, SESSION_FILE)),
            "entries": entries,
            "roots": [{"name": r["name"], "path": r["path"]} for r in roots],
        }

    def open(
        self, path: object, discard: bool = False, as_session: bool = False
    ) -> None:
        """Open a sequence folder, or a saved session (its chromafig.json or the folder
        that holds it). Leaving a sequence with changes not saved needs discard=True;
        without it the reply is HTTP 409 with confirm='discard' and the change count."""
        if not isinstance(path, str) or not path.strip():
            raise ApiError("Enter the path of a ChemStation sequence folder.")
        target = _user_path(path)
        session_file = _session_file_at(target)
        if as_session or session_file:
            if not session_file:
                raise ApiError(
                    f"{target} is not a session file. Pick a saved {SESSION_FILE} "
                    "or the output folder that holds one."
                )
            self.open_session(session_file, discard)
            return
        reload = bool(self.seq_dir) and _same_path(target, self.seq_dir)
        action = f"Reload {target} from disk" if reload else f"Open {target}"
        self._confirm_discard(discard, action, "reload" if reload else "leave")
        self._load(target)
        self.session_offer, self._offer_data = self._find_session(target)

    def _confirm_discard(self, discard: bool, action: str, kind: str) -> None:
        """Ask before leaving the open sequence with changes not saved yet. They stay in
        its autosave and are offered when it is opened again (kind 'leave') or right after
        a reload ('reload'); a Save of the same sequence replaces them and removes the
        autosave ('replace'). Nothing is asked when every change is saved."""
        count = self.unsaved_changes
        if not count or not self.edit_count() or discard:
            return
        changes = f"{count} change{'s' if count != 1 else ''} not saved"
        if kind == "replace":
            question = (
                f"{action}? It replaces your {changes} and removes their autosave."
            )
        elif kind == "reload":
            question = (
                f"{action}? Your {changes} stay in the autosave and are offered "
                "again right after the reload."
            )
        else:
            question = (
                f"{action}? Your {changes} stay in the autosave and are offered when "
                f"you open {os.path.basename(self.seq_dir or '')} again."
            )
        raise ApiError(question, HTTPStatus.CONFLICT, confirm="discard", edits=count)

    def open_session(self, path: str, discard: bool = False) -> None:
        """Open the sequence a session file was saved from and re-apply its edits."""
        data = _read_session(path)
        source = data.get("source_path")
        if not isinstance(source, str) or not source:
            raise ApiError(f"{path} does not name the sequence it was saved from.")
        if not os.path.isdir(source):
            raise ApiError(
                f"The session {path} was saved from {source}, which is not found. "
                "Open the moved sequence folder first, then restore the session."
            )
        # A Save of the open sequence replaces its autosave; any other keeps it.
        replaces = (
            not data.get("autosave")
            and bool(self.seq_dir)
            and _same_path(source, self.seq_dir)
        )
        action = f"Open the session {path}"
        if replaces:
            self._confirm_discard(discard, action, "replace")
        self._apply_session(path, data, source=source, discard=discard)

    def restore(self, path: object, discard: bool = False) -> None:
        """Re-apply a saved session to the open sequence, replacing current edits."""
        seq_dir = self.require_open()
        if not isinstance(path, str) or not path.strip():
            raise ApiError("Enter the path of a saved session file.")
        offer = self.session_offer
        if offer and self._offer_data is not None and path == offer["path"]:
            # The offer as read at open: edits since then may have replaced its autosave file.
            session_file, data = path, self._offer_data
        else:
            session_file = _session_file_at(_user_path(path))
            if not session_file:
                raise ApiError(f"No {SESSION_FILE} at {path}.")
            data = _read_session(session_file)
        if not _same_path(data.get("source_path"), seq_dir):
            raise ApiError(
                f"{session_file} was saved from {data.get('source_path')!r}, "
                f"not from the open sequence {seq_dir}."
            )
        self._apply_session(session_file, data, discard=discard)

    def edit_count(self) -> int:
        """Edits that a reload would lose: changed fields, peaks, calibrations, unit and
        figure options."""
        return (
            _count_edits(
                self.injections,
                self.edits,
                len(self.definitions),
                len(self.fit_choice_names()),
                self.concentration_unit,
                len(self.peak_units),
            )
            + _figure_option_edits(self.figure_options)
            + _statistics_edits(self.statistics)
        )

    def _find_session(self, seq_dir: str) -> tuple[dict | None, dict | None]:
        """The newest session for seq_dir and its data: the autosave of changes not saved
        yet, or the last Save in its remembered or default output folder, or in the shared
        folder older versions wrote to."""
        parent = os.path.dirname(seq_dir)
        folders = [
            self.output_dir_for(seq_dir),
            default_output_dir(seq_dir),
            os.path.join(parent, "chromafig_out"),
        ]
        candidates = [
            (os.path.join(folder, SESSION_FILE), False)
            for folder in dict.fromkeys(folders)
        ] + [(str(autosave_path(seq_dir)), True)]
        best: dict | None = None
        best_data: dict | None = None
        for path, auto in candidates:
            if not os.path.isfile(path):
                continue
            try:
                data = session.load(path)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if not _same_path(data.get("source_path"), seq_dir):
                continue
            offer = {
                "path": path,
                "saved_at": data["saved_at"],
                "edits": self._session_edit_count(data),
                "stale_inputs": data["stale_inputs"],
                "autosave": auto,
                "changes": int(data.get("unsaved_changes") or 0) if auto else 0,
            }
            # An autosave written in the second of a Save is still the later state.
            if best is None or (offer["saved_at"], auto) > (
                best["saved_at"],
                best["autosave"],
            ):
                best, best_data = offer, data
        # Changes undone back to the untouched table leave nothing to restore.
        if best is not None and best["autosave"] and best["edits"] == 0:
            return None, None
        return best, best_data

    def _session_edit_count(self, data: dict) -> int:
        records = {}
        saved = data.get("injections") or {}
        for inj in self.injections:
            rec = saved.get(inj.injection_id)
            base = Edit(inj.sample_name, "")
            if isinstance(rec, dict):
                for field in dataclasses.fields(Edit):
                    if field.name in rec:
                        setattr(base, field.name, rec[field.name])
            records[inj.injection_id] = base
        return (
            _count_edits(
                self.injections,
                records,
                len(data.get("peak_definitions") or []),
                len(data.get("calibration") or {}),
                data.get("concentration_unit") or "",
                len(data.get("concentration_units") or {}),
            )
            + _figure_option_edits(data.get("figure") or {})
            + _statistics_edits(data.get("statistics") or {})
        )

    def _apply_session(
        self, path: str, data: dict, *, source: str | None = None, discard: bool = False
    ) -> None:
        """Commit the sequence and its edits together, after validation and recovery."""
        with self.lock:
            candidate = copy.copy(self)
            if source is not None:
                candidate._load(source, scan_owner=self)
            action = f"Open the session {path}" if source else "Restore this session"
            if not discard and (not data.get("autosave") or candidate._offer_replaced):
                seq_dir = candidate.require_open()
                target = autosave_path(seq_dir)
                if target.is_file():
                    auto = _read_session(str(target))
                    # Restore confirms the edits on screen, not another writer's file.
                    # Direct Open must still ask even for our own changes.
                    own = source is None and self._written_autosave == self._autosave_key(auto)
                    if (
                        not own
                        and _same_path(auto.get("source_path"), seq_dir)
                        and (candidate._offer_replaced or auto["saved_at"] >= data["saved_at"])
                        and (edits := candidate._session_edit_count(auto))
                    ):
                        offer = {
                            "saved_at": auto["saved_at"],
                            "edits": edits,
                            "changes": auto.get("unsaved_changes") or 0,
                        }
                        if source and self.unsaved_changes and self.edit_count():
                            action += " (your current changes stay in their autosave)"
                        raise _offer_conflict(offer, seq_dir, f"{action}? It removes")
            if source is not None:
                self._confirm_discard(discard, action, "leave")
            candidate._restore_edits(path, data)
            self.__dict__.update(vars(candidate))

    def _restore_edits(self, path: str, data: dict) -> None:
        # The candidate shares read-only sequence data with the live state. Detach
        # containers updated in place before running any of the editing methods.
        self.output_dirs = dict(self.output_dirs)
        self.warnings = list(self.warnings)
        self.calibrations = {}
        unknown: list[str] = []
        try:
            self.edits = {
                inj.injection_id: Edit(inj.sample_name, "")
                for inj in self.injections
            }
            for injection_id, rec in (data.get("injections") or {}).items():
                if injection_id not in self.edits:
                    unknown.append(injection_id)
                    continue
                if not isinstance(rec, dict):
                    raise ApiError(f"injection {injection_id} is not an object")
                for field in (
                    *TEXT_FIELDS,
                    "role",
                    "include",
                    "concentration",
                    "color",
                ):
                    if field in rec:
                        self.edit(injection_id, field, rec[field])
            # A saved window outside the run is restored and warned about, not refused.
            self.set_definitions(
                data.get("peak_definitions") or [], check_run=False, restoring=True
            )
            names = {d.name for d in self.definitions}
            self.zero_kept = set()
            self.left_out = {}
            for name, choice in (data.get("calibration") or {}).items():
                if name not in names or not isinstance(choice, dict):
                    continue
                model, weight = choice.get("model"), choice.get("weight")
                if model in calibration.MODELS and weight in calibration.WEIGHTS:
                    self.calibrations[name] = (str(model), str(weight))
                if choice.get("skip_zero") is False:
                    self.zero_kept.add(name)
                left_out = choice.get("left_out") or []
                if not isinstance(left_out, list):
                    raise ApiError(f"calibration of {name}: left_out is not a list")
                kept = {i for i in left_out if i in self.edits}
                if kept:
                    self.left_out[name] = kept
            self.set_unit(data.get("concentration_unit") or "")
            self.peak_units = {}
            units = data.get("concentration_units") or {}
            if not isinstance(units, dict):
                raise ApiError("concentration_units is not an object")
            for name, unit in units.items():
                if name in names:
                    self.set_unit(unit, name)
            for injection_id, rec in (data.get("injections") or {}).items():
                levels = rec.get("peak_concentrations") or {}
                if injection_id not in self.edits or not levels:
                    continue
                if not isinstance(levels, dict):
                    raise ApiError(
                        f"injection {injection_id}: peak_concentrations is not an object"
                    )
                for name, value in levels.items():
                    if name in names:
                        self.set_peak_levels(
                            name, [{"injection_id": injection_id, "value": value}]
                        )
            saved_bar = (data.get("figure") or {}).get("error_bar")
            self.error_bar = saved_bar if saved_bar in figure.ERROR_BARS else "sd"
            saved_figure = data.get("figure") or {}
            self.figure_options = _default_figure_options()
            self.set_figure_options(
                {k: saved_figure[k] for k in self.figure_options if k in saved_figure}
            )
            saved_stats = data.get("statistics") or {}
            self.statistics = _default_statistics()
            if isinstance(saved_stats, dict):
                self.set_statistics(
                    {k: saved_stats[k] for k in self.statistics if k in saved_stats}
                )
            auto = bool(data.get("autosave"))
            changes = int(data.get("unsaved_changes") or 0) if auto else 0
        except (ApiError, AttributeError, TypeError, ValueError, OverflowError) as exc:
            raise ApiError(f"Cannot restore {path}: {exc}") from exc
        seq_dir = self.require_open()
        saved_out = data.get("output_dir")
        if isinstance(saved_out, str) and saved_out:
            self.output_dirs[_path_key(seq_dir)] = saved_out
        stale = [str(p) for p in data.get("stale_inputs", [])]
        if stale:
            names = ", ".join(os.path.basename(p) for p in stale[:5])
            more = f" and {len(stale) - 5} more" if len(stale) > 5 else ""
            self.warnings.append(
                f"{len(stale)} input file(s) changed or went missing since the session "
                f"was saved: {names}{more}. Peaks and areas now come from the current "
                "files; check the restored peak windows."
            )
        if unknown:
            self.warnings.append(
                f"The session names {len(unknown)} injection(s) this sequence does not "
                f"have: {', '.join(unknown[:5])}. Their edits were skipped."
            )
        self.condition_source = (
            "explicit" if data.get("condition_source") == "explicit" else "legacy"
        )
        ambiguous = self._ambiguous_legacy_conditions()
        if self.condition_source == "legacy" and ambiguous:
            self.warnings.append(
                f"{len(ambiguous)} restored condition(s) match the instrument "
                "Description and may be legacy imports; review them before "
                "grouping."
            )
        self.session_offer = None
        self._offer_data = None
        # The restored session replaces the table, so earlier changes are no longer undone.
        self.undo_stack = []
        self.restored = {
            "path": path,
            "saved_at": data.get("saved_at"),
            "edits": self.edit_count(),
            "stale_inputs": stale,
            "unknown_ids": unknown,
            "autosave": auto,
            "changes": changes,
        }
        # An autosave brings back its count of changes not saved yet; a Save has none, and
        # an autosave that differs from it would be offered again on the next start.
        self.unsaved_changes = changes
        saved = data.get("last_saved_at") if auto else data.get("saved_at")
        self.last_saved_at = saved if isinstance(saved, str) else None
        payload = self._autosave_payload()
        self._autosaved = self._change_key(payload)
        if not auto:
            self._drop_autosave()
        elif self._offer_replaced:
            self._autosave_needs_inputs = self._inputs is None
            self._write_autosave(payload, required=True)
        self._offer_replaced = False

    def output_dir_for(self, seq_dir: str) -> str:
        """The folder the user last saved this sequence to, else its own default."""
        return self.output_dirs.get(_path_key(seq_dir)) or default_output_dir(seq_dir)

    def _remember_output_dir(self, seq_dir: str, out: str) -> None:
        self.output_dirs[_path_key(seq_dir)] = out
        try:
            _write_output_dirs(self.output_dirs)
        except OSError as exc:
            note = f"Could not remember the output folder for next time: {exc}"
            if note not in self.warnings:
                self.warnings.append(note)

    def _load(self, seq_dir: str, *, scan_owner: AppState | None = None) -> None:
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                injections = reader.read_sequence(seq_dir)
                acquisition = reader.acquisition_summary(seq_dir)
            has_dad = {
                i.injection_id for i in injections if _has_uv(seq_dir, i.injection_id)
            }
            dad_default = {
                "center": next(
                    (
                        i.wavelength_nm
                        for i in injections
                        if i.wavelength_nm is not None
                    ),
                    None,
                ),
                "bandwidth": _acq_bandwidth(seq_dir, injections),
            }
        except PermissionError as exc:
            raise ApiError(
                f"Cannot read {exc.filename or seq_dir}: permission denied. "
                "Check that the folder is readable and try again."
            ) from exc
        except (FileNotFoundError, ValueError) as exc:
            raise ApiError(str(exc)) from exc
        except OSError as exc:
            raise ApiError(f"Cannot read {seq_dir}: {exc}") from exc

        notes = [str(w.message) for w in caught]
        notes += [n for n in acquisition.pop("warnings", []) if n not in notes]
        with self.lock:
            self.seq_dir = seq_dir
            self.injections = injections
            self.has_dad = has_dad
            self.dad_default = dad_default
            with self.cube_lock:
                self.cubes = {}
                self.purities = {}
            self.edits = {
                inj.injection_id: Edit(inj.sample_name, "")
                for inj in injections
            }
            self.condition_source = "explicit"
            self.definitions = []
            self.calibrations = {}
            self.zero_kept = set()
            self.left_out = {}
            self.concentration_unit = ""
            self.peak_units = {}
            self.error_bar = "sd"
            self.figure_options = _default_figure_options()
            self.statistics = _default_statistics()
            self.warnings = notes
            self.acquisition = acquisition
            self.error = None
            self.session_offer = None
            self.restored = None
            self.undo_stack = []
            self.unsaved_changes = 0
            self.last_saved_at = None
            self._offer_data = None
            self._offer_replaced = False
            self._inputs = None
            self._written_autosave = None
            self._autosave_needs_inputs = False
            ready = threading.Event()
            self.inputs_ready = ready
            threading.Thread(
                # Only the live state can accept the scan. Its event changes
                # under the lock only if this candidate is committed.
                target=(scan_owner or self)._scan_inputs,
                args=(seq_dir, ready),
                name="chromafig-inputs",
                daemon=True,
            ).start()
            # The table as read is the baseline: only a change from it is autosaved, so
            # opening a sequence never replaces an autosave that is offered for restore.
            self._autosaved = self._change_key(self._autosave_payload())

    def _autosave_payload(self) -> dict:
        """The session as Save would write it, without the chosen peaks and inputs."""
        seq_dir = self.require_open()
        return self._session_payload(
            seq_dir, [], self.output_dir_for(seq_dir), self.error_bar, inputs=[]
        )

    @staticmethod
    def _change_key(payload: dict) -> str:
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)

    def _change_fields(self) -> tuple:
        return (
            self.edits,
            self.definitions,
            self.calibrations,
            self.zero_kept,
            self.left_out,
            self.concentration_unit,
            self.peak_units,
            self.error_bar,
            self.figure_options,
            self.statistics,
            self.undo_stack,
        )

    def hold_offer(self, discard: bool) -> tuple | None:
        """Before a request that may change the session: a copy of what it may change,
        while an autosave is on offer and not restored and the user has not said its
        changes may go (discard). note_change puts it back and asks instead of writing
        the new state over that autosave."""
        offer = self.session_offer
        if discard or not offer or not offer["autosave"] or self._offer_replaced:
            return None
        return copy.deepcopy(self._change_fields())

    def note_change(self, held: tuple | None = None) -> None:
        """After an accepted request: if it changed what a session holds, count it as a
        change not saved yet and write the session to the sequence's autosave file. With
        held (see hold_offer) the change is undone and the user is asked first, so the
        changes on offer are not replaced without a yes."""
        if self.seq_dir is None:
            return
        payload = self._autosave_payload()
        key = self._change_key(payload)
        if key == self._autosaved:
            return
        offer = self.session_offer
        if held is not None and offer is not None:
            (
                self.edits,
                self.definitions,
                self.calibrations,
                self.zero_kept,
                self.left_out,
                self.concentration_unit,
                self.peak_units,
                self.error_bar,
                self.figure_options,
                self.statistics,
                self.undo_stack,
            ) = held
            raise _offer_conflict(offer, self.seq_dir, "Make this change? It replaces")
        if offer is not None and offer["autosave"]:
            self._offer_replaced = True
        self._autosaved = key
        self.unsaved_changes += 1
        # Until the fingerprints are in, the change is kept without them and the scan
        # thread writes the file again.
        self._autosave_needs_inputs = self._inputs is None
        self._write_autosave(payload)

    def _scan_inputs(self, seq_dir: str, ready: threading.Event) -> None:
        """Thread body: fingerprint the inputs of seq_dir as opened, then complete an
        autosave that was written before they were in. A newer open wins."""
        try:
            try:
                inputs = session.scan_inputs(seq_dir)
            except OSError:
                inputs = []
            with self.lock:
                if self.inputs_ready is not ready:
                    return
                self._inputs = inputs
                if self._autosave_needs_inputs:
                    self._autosave_needs_inputs = False
                    self._write_autosave(self._autosave_payload())
        finally:
            ready.set()

    @classmethod
    def _autosave_key(cls, data: dict) -> str:
        # session.save stamps these fields and session.load computes stale_inputs.
        metadata = {"schema_version", "tool_version", "saved_at", "stale_inputs"}
        return cls._change_key({k: v for k, v in data.items() if k not in metadata})

    def _write_autosave(self, payload: dict, *, required: bool = False) -> None:
        target = autosave_path(self.require_open())
        try:
            payload["inputs"] = self._inputs or []
            payload["autosave"] = True
            payload["unsaved_changes"] = self.unsaved_changes
            payload["last_saved_at"] = self.last_saved_at
            target.parent.mkdir(parents=True, exist_ok=True)
            session.save(target, payload)
            self._written_autosave = self._autosave_key(payload)
        except OSError as exc:
            if required:
                raise ApiError(f"Cannot restore the autosave at {target}: {exc}") from exc
            note = (
                f"Could not keep the changes not saved yet in {target}: {exc}. "
                "Save in step 06 to keep them."
            )
            if note not in self.warnings:
                self.warnings.append(note)

    def _drop_autosave(self) -> None:
        """Remove the autosave once a Save or a restored Save holds the same edits."""
        target = autosave_path(self.require_open())
        self._autosave_needs_inputs = False
        self._written_autosave = None
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            note = f"Could not remove the autosave {target}: {exc}"
            if note not in self.warnings:
                self.warnings.append(note)

    def fit_choice_names(self) -> set[str]:
        """Peaks with a calibration choice of their own: model, zero levels or left-out standards."""
        return set(self.calibrations) | self.zero_kept | set(self.left_out)

    def run_range(self) -> tuple[float, float] | None:
        """First and last signal time over the injections, in minutes; None without a signal."""
        spans = [
            (float(inj.time[0]), float(inj.time[-1]))
            for inj in self.injections
            if len(inj.time)
        ]
        if not spans:
            return None
        return min(s for s, _ in spans), max(e for _, e in spans)

    def require_open(self) -> str:
        if self.seq_dir is None:
            raise ApiError("No sequence is open. Load a sequence folder first.")
        return self.seq_dir

    def edit(self, injection_id: object, field: object, value: object) -> None:
        self.require_open()
        if not isinstance(injection_id, str) or injection_id not in self.edits:
            raise ApiError(f"Unknown injection_id: {injection_id!r}")
        record = self.edits[injection_id]
        try:
            self._set_field(record, field, value)
        except ApiError as exc:
            # The banner names the row, so a refused value in a long table can be found.
            raise ApiError(
                f"{injection_id} ({record.sample_name or 'no sample name'}): {exc}",
                injection_id=injection_id,
                field=field,
            ) from None

    @staticmethod
    def _set_field(record: Edit, field: object, value: object) -> None:
        if isinstance(field, str) and field in TEXT_FIELDS:
            if not isinstance(value, str):
                raise ApiError(f"{field} must be text.")
            setattr(record, field, value.strip())
        elif field == "role":
            if not isinstance(value, str) or value not in ROLES:
                raise ApiError(f"role must be one of {', '.join(ROLES)}.")
            record.role = value
        elif field == "include":
            if not isinstance(value, bool):
                raise ApiError("include must be true or false.")
            record.include = value
        elif field == "concentration":
            record.concentration = _concentration(value)
        elif field == "color":
            record.color = None if value is None or value == "" else _hex_color(value)
        else:
            raise ApiError(
                f"Field {field!r} is not editable. Editable fields: "
                f"{', '.join((*TEXT_FIELDS, 'role', 'include', 'concentration', 'color'))}."
            )

    def edit_many(self, items: object) -> None:
        """Apply every {injection_id, field, value}, or none when one of them is refused."""
        self.require_open()
        if not isinstance(items, list) or not items:
            raise ApiError(
                "edits must be a non-empty list of {injection_id, field, value}."
            )
        before = {k: dataclasses.replace(v) for k, v in self.edits.items()}
        try:
            for i, item in enumerate(items, start=1):
                if not isinstance(item, dict):
                    raise ApiError(
                        f"Edit {i} must be an object with injection_id, field, value."
                    )
                self.edit(
                    item.get("injection_id"), item.get("field"), item.get("value")
                )
        except ApiError as exc:
            self.edits = before
            raise ApiError(f"No row was changed. {exc}", **exc.extra) from None

    def copy_edits(self) -> dict[str, Edit]:
        return {k: dataclasses.replace(v) for k, v in self.edits.items()}

    def remember(self, what: str, before: dict[str, Edit]) -> None:
        """Keep the edits from before a change so Undo can put them back. A change that left
        every row as it was is not kept, so Undo never steps over a no-op."""
        changed = sum(1 for k, v in before.items() if self.edits.get(k) != v)
        if not changed:
            return
        label = f"{what} ({changed} row{'s' if changed != 1 else ''})"
        self.undo_stack = [*self.undo_stack, (label, before)][-UNDO_DEPTH:]

    def undo(self) -> str:
        """Put the table back as it was before the last edit, paste or sample map."""
        self.require_open()
        if not self.undo_stack:
            raise ApiError("There is no table change to undo.")
        label, before = self.undo_stack[-1]
        self.undo_stack = self.undo_stack[:-1]
        self.edits = before
        return label

    def set_unit(self, unit: object, peak: object = None) -> None:
        """Set the unit of one peak, or the default unit when peak is empty. An empty unit
        of a peak makes it use the default again."""
        self.require_open()
        if not isinstance(unit, str) or len(unit.strip()) > 20:
            raise ApiError(
                "The concentration unit must be text of at most 20 characters."
            )
        if peak is None or peak == "":
            self.concentration_unit = unit.strip()
            return
        name = self.definition(str(peak)).name
        units = {k: v for k, v in self.peak_units.items() if k != name}
        if unit.strip():
            units[name] = unit.strip()
        self.peak_units = units

    def unit_of(self, peak_name: str) -> str:
        return self.peak_units.get(peak_name, self.concentration_unit)

    @staticmethod
    def level_of(record: Edit, peak_name: str) -> float | None:
        """Concentration of one peak in an injection: its own level, else the row's Conc."""
        if peak_name in record.peak_concentrations:
            return record.peak_concentrations[peak_name]
        return record.concentration

    def set_peak_levels(self, peak: object, levels: object) -> None:
        """Set concentrations of one peak: every {injection_id, value} or none of them.

        value is a number, or null for no level of this peak; {injection_id, reset: true}
        drops the peak's own level so the row's Conc. applies again."""
        self.require_open()
        name = self.definition(str(peak)).name
        if not isinstance(levels, list) or not levels:
            raise ApiError("levels must be a non-empty list of {injection_id, value}.")
        changes: dict[str, tuple[bool, float | None]] = {}
        for i, item in enumerate(levels, start=1):
            if not isinstance(item, dict):
                raise ApiError(f"Level {i} must be an object with injection_id, value.")
            injection_id = item.get("injection_id")
            if not isinstance(injection_id, str) or injection_id not in self.edits:
                raise ApiError(f"Level {i}: unknown injection_id {injection_id!r}.")
            if injection_id in changes:
                raise ApiError(f"Level {i}: {injection_id} is listed twice.")
            if item.get("reset") is True:
                changes[injection_id] = (True, None)
                continue
            try:
                changes[injection_id] = (False, _concentration(item.get("value")))
            except ApiError as exc:
                raise ApiError(
                    f"No level was changed. Level {i} ({injection_id}): {exc}"
                ) from None
        for injection_id, (reset, value) in changes.items():
            record = self.edits[injection_id]
            own = {k: v for k, v in record.peak_concentrations.items() if k != name}
            if not reset:
                own[name] = value
            record.peak_concentrations = own

    def _standard_points(
        self, peak_name: str
    ) -> tuple[list[dict], list[tuple[float, float]], list[dict]]:
        """표준 주입 행, 회귀에 쓸 (농도, 면적), 시료 행."""
        views = self.views()
        hit_of = {
            h.injection_id: h for h in self.hits(views) if h.peak_name == peak_name
        }
        left_out = self.left_out.get(peak_name, set())
        standards: list[dict] = []
        points: list[tuple[float, float]] = []
        samples: list[dict] = []
        for inj in views:
            record = self.edits[inj.injection_id]
            level = self.level_of(record, peak_name)
            hit = hit_of.get(inj.injection_id)
            area = hit.peak.area if hit and hit.detected and hit.peak else None
            row = {
                "injection_id": inj.injection_id,
                "sample_name": record.sample_name,
                "condition": record.condition,
                "area": area,
            }
            if record.role != "standard":
                if record.role == "sample" and record.include:
                    if hit is not None and hit.missing_reason == NO_SIGNAL_FILE:
                        # Never measured: Not detected counts as leaves it out.
                        row["flag"] = peaks.NO_SIGNAL_FLAG
                    samples.append(row)
                continue
            if not record.include:
                reason = "excluded"
            elif level is None:
                reason = "no concentration"
            elif area is None:
                reason = "not detected"
            elif inj.injection_id in left_out:
                reason = LEFT_OUT_REASON
            else:
                reason = ""
                points.append((level, area))
            standards.append(
                row
                | {
                    "concentration": level,
                    "row_concentration": record.concentration,
                    # "peak": set for this peak in Calibration; "row": the table's Conc.
                    "source": (
                        "peak" if peak_name in record.peak_concentrations else "row"
                    ),
                    "used": not reason,
                    "reason": reason,
                    # The Calibration panel's "use in fit" tick; Include is separate.
                    "use_in_fit": inj.injection_id not in left_out,
                }
            )
        return standards, points, samples

    def calibration_of(
        self,
        peak_name: object,
        model: object = None,
        weight: object = None,
        skip_zero: object = None,
        use_in_fit: object = None,
    ) -> dict:
        """한 피크의 검량선. model, weight, skip_zero, use_in_fit 를 주면 그 선택을 기억한다.

        skip_zero True(기본)는 가중 맞춤과 거듭제곱 맞춤에서 농도 0 인 표준을 뺀다.
        use_in_fit 은 {injection_id, use} 로 표준 하나를 이 피크의 맞춤에서 빼거나 되돌린다.
        """
        self.require_open()
        name = self.definition(str(peak_name)).name
        if model is not None or weight is not None:
            current = self.calibrations.get(name, ("linear", "none"))
            chosen = (model or current[0], weight or current[1])
            if chosen[0] not in calibration.MODELS:
                raise ApiError(f"model must be one of {', '.join(calibration.MODELS)}.")
            if chosen[1] not in calibration.WEIGHTS:
                raise ApiError(
                    f"weight must be one of {', '.join(calibration.WEIGHTS)}."
                )
            self.calibrations[name] = (str(chosen[0]), str(chosen[1]))
        if skip_zero is not None:
            if not isinstance(skip_zero, bool):
                raise ApiError("skip_zero must be true or false.")
            self.zero_kept = (
                self.zero_kept - {name} if skip_zero else self.zero_kept | {name}
            )
        if use_in_fit is not None:
            self._set_use_in_fit(name, use_in_fit)
        model_name, weight_name = self.calibrations.get(name, ("linear", "none"))
        skip = name not in self.zero_kept
        standards, points, samples = self._standard_points(name)

        def fit_points(m: str) -> list[tuple[float, float]]:
            if skip and calibration.needs_positive_levels(m, weight_name):
                return calibration.without_zero_levels(points)
            return points

        payload: dict = {
            "peak": name,
            "unit": self.unit_of(name),
            "default_unit": self.concentration_unit,
            # Peaks that read the same Conc. column when a standard has no level of its own.
            "other_peaks": [d.name for d in self.definitions if d.name != name],
            "model": model_name,
            "weight": weight_name,
            "models": list(calibration.MODELS),
            "weights": list(calibration.WEIGHTS),
            "skip_zero": skip,
            "has_zero_level": any(c == 0 for c, _ in points),
            "standards": standards,
            "levels": [],
            "samples": samples,
            "compare": [],
            "fit": None,
            "curve": None,
            "error": None,
        }
        for m in calibration.MODELS:
            try:
                other = calibration.fit(fit_points(m), m, weight_name)
            except calibration.CalibrationError as exc:
                payload["compare"].append({"model": m, "error": str(exc)})
                continue
            errors = [
                abs(r["error_pct"])
                for r in calibration.back_calculated(other, fit_points(m))
                if r["error_pct"] is not None
            ]
            payload["compare"].append(
                {
                    "model": m,
                    "weight": other.weight,
                    "r2": _finite(other.r2),
                    "max_error_pct": max(errors) if errors else None,
                    "error": None,
                }
            )
        chosen_points = fit_points(model_name)
        if chosen_points is not points:
            for row in standards:
                if row["used"] and row["concentration"] == 0:
                    row["used"] = False
                    row["reason"] = calibration.ZERO_LEVEL_REASON
        try:
            fitted = calibration.fit(chosen_points, model_name, weight_name)
        except calibration.CalibrationError as exc:
            payload["error"] = str(exc)
            note = calibration.level_note(
                [
                    s
                    for s in standards
                    if s["concentration"] is not None and s["reason"] != "excluded"
                ],
                chosen_points,
            )
            if note and len({c for c, _ in chosen_points}) < 2:
                payload["error"] = (
                    f"{note} A calibration needs standards with the peak detected at "
                    "two or more concentrations."
                )
            elif note:
                payload["error"] += f" {note}"
            # Models that fail for the same reason say it the same way, so the panel shows it once.
            for row in payload["compare"]:
                if row["error"] == str(exc):
                    row["error"] = payload["error"]
            if (
                not skip
                and payload["has_zero_level"]
                and calibration.needs_positive_levels(model_name, weight_name)
            ):
                payload["error"] += (
                    " Tick Leave 0 levels out of weighted and power fits to fit"
                    " without the 0 level."
                )
            payload["levels"] = _level_rows(standards)
            return payload
        back_rows = calibration.back_calculated(fitted, chosen_points)
        back = iter(back_rows)
        for row in standards:
            if row["used"]:
                b = next(back)
                row["back"], row["error_pct"] = b["back"], b["error_pct"]
            elif row["reason"] in (LEFT_OUT_REASON, calibration.ZERO_LEVEL_REASON):
                # A standard left out still shows how far the fit puts it from its level.
                (b,) = calibration.back_calculated(
                    fitted, [(row["concentration"], row["area"])]
                )
                row["back"], row["error_pct"] = b["back"], b["error_pct"]
        payload["levels"] = _level_rows(standards)
        for row in samples:
            conc = fitted.invert(row["area"]) if row["area"] is not None else None
            row["flag"] = (
                fitted.flag(conc)
                if row["area"] is not None
                else row.get("flag", "not detected")
            )
            # A negative concentration is not a value to report; the flag says why.
            row["concentration"] = None if conc is not None and conc < 0 else conc
            row["limit"] = fitted.limit(row["concentration"])
        fit_warnings = calibration.assess(fitted, back_rows)
        xs = (
            np.geomspace(fitted.lo, fitted.hi, 80)
            if fitted.lo > 0
            else np.linspace(fitted.lo, fitted.hi, 80)
        )
        payload["fit"] = {
            "model": fitted.model,
            "weight": fitted.weight,
            "params": fitted.params,
            "r2": _finite(fitted.r2),
            "n": fitted.n,
            "lod": fitted.lod,
            "loq": fitted.loq,
            "lo": fitted.lo,
            "hi": fitted.hi,
            "status": "check" if fit_warnings else "ok",
            "warnings": fit_warnings,
        }
        payload["curve"] = {
            "x": _floats(xs),
            "y": _floats(fitted.predict(float(x)) for x in xs),
        }
        return payload

    def _set_use_in_fit(self, name: str, change: object) -> None:
        if not isinstance(change, dict) or not isinstance(change.get("use"), bool):
            raise ApiError("use_in_fit must be {injection_id, use: true or false}.")
        injection_id = change.get("injection_id")
        if not isinstance(injection_id, str) or injection_id not in self.edits:
            raise ApiError(f"use_in_fit: unknown injection_id {injection_id!r}.")
        if self.edits[injection_id].role != "standard":
            raise ApiError(
                f"use_in_fit: {injection_id} is not a standard; set its Role to standard first."
            )
        ids = set(self.left_out.get(name, set()))
        if change["use"]:
            ids.discard(injection_id)
        else:
            ids.add(injection_id)
        others = {k: v for k, v in self.left_out.items() if k != name}
        self.left_out = others | ({name: ids} if ids else {})

    def set_figure_options(self, body: object) -> None:
        """Change the condition list or width of the figures. Keys left out keep their
        value; a bad value changes nothing."""
        self.require_open()
        if not isinstance(body, dict):
            raise ApiError("Figure options must be a JSON object.")
        unknown = sorted(set(body) - set(self.figure_options) - {"error_bar"})
        if unknown:
            raise ApiError(f"Unknown figure option(s): {', '.join(unknown)}.")
        error_bar = self.error_bar_of(body.get("error_bar"))
        new = copy.deepcopy(self.figure_options)
        for key in ("order", "hidden"):
            if key in body:
                new[key] = _condition_list(body[key], key)
        if "labels" in body:
            new["labels"] = {
                c: label
                for c, label in _condition_map(body["labels"], "labels").items()
                if label
            }
            for c, label in new["labels"].items():
                if len(label) > MAX_DISPLAY_NAME_CHARS:
                    raise ApiError(
                        f"The display name of {c} is longer than "
                        f"{MAX_DISPLAY_NAME_CHARS} characters."
                    )
        if "colors" in body:
            new["colors"] = {
                c: _hex_color(color)
                for c, color in _condition_map(body["colors"], "colors").items()
                if color
            }
        if "show_n" in body:
            if not isinstance(body["show_n"], bool):
                raise ApiError("show_n must be true or false.")
            new["show_n"] = body["show_n"]
        if "size" in body:
            if body["size"] not in FIGURE_SIZES:
                raise ApiError(f"size must be one of {', '.join(FIGURE_SIZES)}.")
            new["size"] = body["size"]
        if "custom_mm" in body:
            new["custom_mm"] = _width_mm(body["custom_mm"], "The custom width")
        if "formats" in body:
            formats = body["formats"]
            if (
                not isinstance(formats, list)
                or not formats
                or any(f not in figure.FORMATS for f in formats)
            ):
                raise ApiError(
                    f"formats must be a non-empty list of {', '.join(figure.FORMATS)}."
                )
            new["formats"] = [f for f in figure.FORMATS if f in formats]
        if "font" in body:
            if body["font"] not in FONT_CHOICES:
                raise ApiError(
                    f"font must be one of {', '.join(f for f in FONT_CHOICES if f)}, "
                    "or empty for the default."
                )
            new["font"] = body["font"]
        if "overlay" in body:
            if body["overlay"] not in figure.OVERLAY_MODES:
                raise ApiError(
                    f"overlay must be one of {', '.join(figure.OVERLAY_MODES)}."
                )
            new["overlay"] = body["overlay"]
        if "chromatogram_legend" in body:
            if body["chromatogram_legend"] not in figure.LEGEND_POSITIONS:
                raise ApiError(
                    "chromatogram_legend must be one of "
                    f"{', '.join(figure.LEGEND_POSITIONS)}."
                )
            new["chromatogram_legend"] = body["chromatogram_legend"]
        if "axis_labels" in body:
            new["axis_labels"] = _axis_labels(body["axis_labels"])
        if "annotate" in body:
            if not isinstance(body["annotate"], bool):
                raise ApiError("annotate must be true or false.")
            new["annotate"] = body["annotate"]
        if "below_loq" in body:
            if body["below_loq"] not in BELOW_LOQ_CHOICES:
                raise ApiError(
                    f"below_loq must be one of {', '.join(BELOW_LOQ_CHOICES)}."
                )
            new["below_loq"] = body["below_loq"]
        if "not_detected" in body:
            if body["not_detected"] not in NOT_DETECTED_CHOICES:
                raise ApiError(
                    f"not_detected must be one of {', '.join(NOT_DETECTED_CHOICES)}."
                )
            new["not_detected"] = body["not_detected"]
        self.figure_options = new
        self.error_bar = error_bar

    def fill_of(self, payload: dict | None = None) -> tuple[float | None, str, str]:
        """What a not detected injection counts as: the value (None leaves it out), the
        short text of the figure note and the not_detected_as text of the CSV files.
        payload is the calibration of a fitted peak for concentrations, None for areas;
        LOD/2 needs the LOD of a fit, so areas and fits without one leave it out."""
        choice = self.figure_options["not_detected"]
        if choice == "zero":
            return 0.0, "0", "0"
        left_out = export.NOT_DETECTED_LEFT_OUT
        if choice == "lod_half":
            if payload is None:
                return None, "", f"{left_out} (LOD/2 is for concentrations)"
            lod = (payload.get("fit") or {}).get("lod")
            if lod is None or not lod > 0:
                return None, "", f"{left_out} (the fit has no LOD)"
            unit = f" {payload['unit']}" if payload.get("unit") else ""
            return (
                lod / 2,
                "LOD/2",
                f"LOD/2 = {lod / 2:.4g}{unit} (n.d., < LOD and < 0)",
            )
        return None, "", left_out

    def set_statistics(self, body: object) -> None:
        """Change the significance test of the quantification figures. Keys left out keep
        their value; a bad value changes nothing. Only an empty reference selects
        the first testable condition automatically."""
        self.require_open()
        if not isinstance(body, dict):
            raise ApiError("Statistics options must be a JSON object.")
        unknown = sorted(set(body) - set(self.statistics))
        if unknown:
            raise ApiError(f"Unknown statistics option(s): {', '.join(unknown)}.")
        new = dict(self.statistics)
        for key in ("enabled", "show_ns"):
            if key in body:
                if not isinstance(body[key], bool):
                    raise ApiError(f"{key} must be true or false.")
                new[key] = body[key]
        for key, allowed in (
            ("test", stats.TESTS),
            ("comparison", stats.COMPARISONS),
            ("marks", stats.MARKS),
        ):
            if key in body:
                if body[key] not in allowed:
                    raise ApiError(f"{key} must be one of {', '.join(allowed)}.")
                new[key] = body[key]
        if "reference" in body:
            if not isinstance(body["reference"], str):
                raise ApiError("reference must be a condition.")
            new["reference"] = body["reference"]
        self.statistics = new

    def significance(self, groups: dict[str, list[float]]) -> dict:
        options = self.statistics
        reference = options["reference"]
        if options["comparison"] == "reference" and reference:
            count = len(groups.get(reference, []))
            if count < 2:
                # Do not let compare substitute another condition for an explicit choice.
                result = stats.compare({}, options["test"], "reference")
                result["skipped"] = list(groups)
                result["reason"] = (
                    f"Not tested: reference {reference} has {count} usable "
                    f"{'value' if count == 1 else 'values'}; at least 2 are required."
                )
                return result
        return stats.compare(groups, options["test"], options["comparison"], reference)

    def untested_note(self, groups: dict[str, list[float]], result: dict) -> str:
        """Why a figure has no bracket at all: the conditions with too few values. Empty when
        some pair was tested."""
        if result["rows"]:
            return ""
        if result.get("reason"):
            return result["reason"]
        if not groups:
            return "Not tested: no condition with a value is drawn."
        labels = self.figure_options["labels"]
        few = [
            f"{labels.get(c) or c} has "
            + ("no value" if not groups[c] else f"{len(groups[c])} value")
            for c in result["skipped"]
        ]
        reason = "; ".join(few)
        return (
            f"Not tested: {reason + '; ' if reason else ''}a test needs two conditions "
            "with 2 or more values."
        )

    def brackets_for(self, groups: dict[str, list[float]]) -> list[dict]:
        if not self.statistics["enabled"]:
            return []
        return stats.brackets(
            self.significance(groups),
            self.statistics["marks"],
            self.statistics["show_ns"],
        )

    def area_groups(
        self, views: list[Injection], definition: PeakDefinition
    ) -> dict[str, list[float]]:
        """Detected areas of the included samples per condition the figures draw, in
        figure order. These are the values the significance test compares. A condition
        takes its place at its first injection, detected or not, as in the figure."""
        wanted = set(self.figure_set(False)[0])
        fill = self.fill_of()[0]
        groups: dict[str, list[float]] = {}
        for hit in peaks.select(views, [definition]):
            condition = self.edits[hit.injection_id].condition
            if hit.injection_id not in wanted or not condition:
                continue
            values = groups.setdefault(condition, [])
            if hit.detected and hit.peak is not None:
                values.append(hit.peak.area)
            elif fill is not None and peaks.fillable(hit):
                values.append(fill)
        return dict(sorted(groups.items(), key=lambda kv: self.figure_rank(kv[0])))

    def concentration_groups(self, payload: dict) -> dict[str, list[float]]:
        hidden = set(self.figure_options["hidden"])
        fill = self.fill_of(payload)[0]
        groups: dict[str, list[float]] = {}
        for s in payload["samples"]:
            if not s["condition"] or s["condition"] in hidden:
                continue
            values = groups.setdefault(s["condition"], [])
            if fill is not None and peaks.unquantified(s):
                values.append(fill)
            elif s.get("concentration") is not None:
                values.append(s["concentration"])
        return dict(sorted(groups.items(), key=lambda kv: self.figure_rank(kv[0])))

    def prism_tables(self) -> dict[str, dict]:
        """Per peak the values of a Prism Column table: area, and concentration for a fitted
        peak. Columns follow the figure condition list: its order, display names and hidden
        conditions left out; a condition whose injections are all excluded keeps an empty
        column, so a paste into an existing Prism table lands under the same headings.
        Values are those the figure and the significance test use."""
        hidden = set(self.figure_options["hidden"])
        samples = [r for r in self.edits.values() if r.role == "sample"]
        conditions = sorted(
            dict.fromkeys(r.condition for r in samples if r.condition),
            key=self.figure_rank,
        )
        shown = [c for c in conditions if c not in hidden]
        names = [self.figure_options["labels"].get(c) or c for c in shown]
        drawn = [r for r in samples if r.condition in shown]
        left_base = {
            "excluded": sum(1 for r in drawn if not r.include),
            "unassigned": sum(1 for r in samples if r.include and not r.condition),
            "other_roles": sum(
                1 for r in self.edits.values() if r.role != "sample" and r.include
            ),
            "hidden": [
                self.figure_options["labels"].get(c) or c
                for c in conditions
                if c in hidden
            ],
        }
        views = self.views()
        included = set(self.included())
        out: dict[str, dict] = {}
        for d in self.definitions:
            groups = self.area_groups(views, d)
            fill_text = self.fill_of()[1]
            drawn_hits = [
                h
                for h in peaks.select(views, [d])
                if h.injection_id in included
                and self.edits[h.injection_id].role == "sample"
                and self.edits[h.injection_id].condition in shown
            ]
            not_detected = sum(1 for h in drawn_hits if peaks.fillable(h))
            no_signal = sum(1 for h in drawn_hits if h.missing_reason == NO_SIGNAL_FILE)
            filled = bool(fill_text)
            tables = {
                "area": self._prism_table(
                    shown,
                    names,
                    groups,
                    {
                        **left_base,
                        "filled": not_detected if filled else 0,
                        "not_detected": 0 if filled else not_detected,
                        "no_signal": no_signal,
                        "below_zero": 0,
                    },
                    fill_text,
                    "",
                )
            }
            payload = self.calibration_of(d.name)
            if payload["fit"] is not None:
                fill_text = self.fill_of(payload)[1]
                filled = bool(fill_text)
                mine = [s for s in payload["samples"] if s["condition"] in shown]
                table = self._prism_table(
                    shown,
                    names,
                    self.concentration_groups(payload),
                    {
                        **left_base,
                        "filled": (
                            sum(1 for s in mine if peaks.unquantified(s))
                            if filled
                            else 0
                        ),
                        "not_detected": (
                            0
                            if filled
                            else sum(1 for s in mine if peaks.not_detected(s))
                        ),
                        "no_signal": sum(
                            1 for s in mine if s.get("flag") == peaks.NO_SIGNAL_FLAG
                        ),
                        "below_zero": (
                            0
                            if filled
                            else sum(
                                1
                                for s in mine
                                if s.get("flag") == calibration.NEGATIVE_FLAG
                            )
                        ),
                    },
                    fill_text,
                    payload["unit"],
                )
                # The measured values copied, not those put in by Not detected counts as.
                measured = [
                    s
                    for s in mine
                    if s.get("concentration") is not None
                    and not (filled and peaks.unquantified(s))
                ]
                table["flag_note"] = _prism_flag_note(
                    measured,
                    payload["fit"],
                    self.figure_options["below_loq"] == "text",
                )
                if table["left"]["filled"]:
                    note = f"{table['left']['filled']} substituted value(s): {fill_text}."
                    table["flag_note"] = f"{table['flag_note']} {note}".strip()
                table["review"] = table["flag_note"].replace(" copied,", ",")
                tables["concentration"] = table
            out[d.name] = tables
        return out

    @staticmethod
    def _prism_table(
        shown: list[str],
        names: list[str],
        groups: dict[str, list[float]],
        left: dict,
        fill_text: str,
        unit: str,
    ) -> dict:
        return {
            "conditions": shown,
            "names": names,
            "values": [groups.get(c, []) for c in shown],
            "unit": unit,
            "fill_text": fill_text,
            "left": left,
            # Concentrations: what the numbers alone do not show (limits, range, fit).
            "flag_note": "",
        }

    def prism_file_notes(self, files: list[str]) -> dict[str, str]:
        """The flag note of each written <peak>_concentration_prism.csv, by path; the CSV
        itself stays a pure Prism table."""
        notes = {
            f"{name}_concentration_prism.csv": tables["concentration"]["flag_note"]
            for name, tables in self.prism_tables().items()
            if tables.get("concentration", {}).get("flag_note")
        }
        return {
            f: notes[os.path.basename(f)] for f in files if os.path.basename(f) in notes
        }

    def statistics_tables(
        self, *, for_csv: bool = False
    ) -> tuple[dict[str, dict], dict[str, dict]]:
        """Stats tables of every peak by area and, for fitted peaks, by concentration.
        Both are empty while statistics are off."""
        by_area: dict[str, dict] = {}
        by_concentration: dict[str, dict] = {}
        if not self.statistics["enabled"]:
            return by_area, by_concentration
        def table(name: str, quantity: str, groups: dict[str, list[float]]) -> dict:
            result = self.significance(groups)
            columns, rows = export.build_stats_rows(name, quantity, result)
            note = self.untested_note(groups, result)
            if for_csv and result.get("reason"):
                # CSV has no separate note field. Keep all test measurements blank.
                columns.append("note")
                fields = {"peak_name": name, "quantity": quantity, "note": note}
                rows.append([fields.get(key) for key in columns])
            return {"columns": columns, "rows": rows, "note": note}

        views = self.views()
        for d in self.definitions:
            by_area[d.name] = table(d.name, AREA_QUANTITY, self.area_groups(views, d))
            payload = self.calibration_of(d.name)
            if payload["fit"] is None:
                continue
            by_concentration[d.name] = table(
                d.name, _concentration_quantity(payload), self.concentration_groups(payload)
            )
        return by_area, by_concentration

    def excluded(self) -> list[str]:
        return [i for i, record in self.edits.items() if not record.include]

    def figure_width_mm(self) -> float | None:
        size = self.figure_options["size"]
        if size == "auto":
            return None
        if size == "custom":
            return float(self.figure_options["custom_mm"])
        return FIGURE_WIDTHS_MM[size]

    def figure_rank(self, condition: str) -> int:
        """Place of a condition in the figure order; conditions the user has not placed
        follow in the order they first appear."""
        order = self.figure_options["order"]
        return order.index(condition) if condition in order else len(order)

    def in_figure_order(self, rows: list[dict]) -> list[dict]:
        return sorted(rows, key=lambda r: self.figure_rank(r["condition"]))

    def figure_conditions(self) -> list[dict]:
        """Sample conditions the figures draw, in figure order, with display name, colour
        and hidden flag. The default colour comes from the place in the whole list, hidden
        conditions included, so hiding one leaves the colours of the others alone."""
        seen = dict.fromkeys(
            self.edits[i].condition
            for i in self.included()
            if self.edits[i].role == "sample" and self.edits[i].condition
        )
        options = self.figure_options
        hidden = set(options["hidden"])
        colors = figure.palette()
        out = []
        for slot, condition in enumerate(sorted(seen, key=self.figure_rank)):
            custom = options["colors"].get(condition)
            default = colors[slot % len(colors)]
            out.append(
                {
                    "condition": condition,
                    "label": options["labels"].get(condition, ""),
                    "color": custom or default,
                    "custom_color": custom is not None,
                    "hidden": condition in hidden,
                }
            )
        return out

    def figure_style(self) -> dict:
        """Display names, colours, n line and width every condition figure uses."""
        return {
            "labels": dict(self.figure_options["labels"]),
            "colors": {
                c["condition"]: c["color"]
                for c in self.figure_conditions()
                if not c["hidden"]
            },
            "show_n": self.figure_options["show_n"],
            "width_mm": self.figure_width_mm(),
        }

    def axis_labels_of(self, peak_name: str, kind: str) -> dict:
        """x_label and y_label the user typed for this figure; empty ones are left out."""
        typed = self.figure_options["axis_labels"].get(peak_name, {}).get(kind, {})
        return {f"{axis}_label": text for axis, text in typed.items() if text}

    def styled(self) -> "_styled":
        """Style context with the figure font the user chose."""
        return _styled(self.figure_options["font"])

    def concentration_summary(self, payload: dict) -> list[dict]:
        """Concentration per condition of a fitted calibration payload, in figure order."""
        return self.in_figure_order(
            peaks.summarize_concentrations(
                payload["samples"],
                payload["peak"],
                payload["fit"]["loq"],
                self.fill_of(payload)[0],
            )
        )

    def area_summary(self, hits: list[PeakHit], views: list[Injection]) -> list[dict]:
        """summary.csv rows: every included injection with a condition, in figure order,
        with not detected injections counted as the Not detected counts as choice."""
        return self.in_figure_order(
            peaks.summarize(
                hits, views, self.included(), self.excluded(), self.fill_of()[0]
            )
        )

    def concentration_figure(self, payload: dict, error_bar: str):
        hidden = set(self.figure_options["hidden"])
        fill, fill_text, _ = self.fill_of(payload)
        return figure.concentration_bar(
            [
                r
                for r in self.concentration_summary(payload)
                if r["condition"] not in hidden
            ],
            [s for s in payload["samples"] if s["condition"] not in hidden],
            payload["fit"],
            payload["peak"],
            payload["unit"],
            {
                **self.figure_style(),
                **self.axis_labels_of(payload["peak"], "concentration"),
                "error": error_bar,
                "fill": fill,
                "fill_text": fill_text,
                "brackets": self.brackets_for(self.concentration_groups(payload)),
            },
        )

    def calibration_figure(self, payload: dict, annotate: bool):
        return figure.calibration_curve(
            payload,
            {
                "annotate": annotate,
                "width_mm": self.figure_width_mm(),
                **self.axis_labels_of(payload["peak"], "calibration"),
            },
        )

    def map_preview(self, text: object) -> dict:
        """대응표의 열 이름, 행 수와 추정한 열 선택. 행마다의 효과는 map_check 가 보인다."""
        self.require_open()
        columns, rows = self._map_table(text)
        return {
            "columns": columns,
            "rows": len(rows),
            "guess": samplemap.guess_mapping(columns),
        }

    def map_check(self, text: object, mapping: object) -> dict:
        """고른 열로 적용하면 어떻게 되는지 바꾸지 않고 보인다. 대응표 행마다 맞은 주입과
        칸마다 지금 값과 적용 뒤 값을 글로 내고 확인이 필요한지(needs_confirm)를 알린다."""
        updates, report = self._map_plan(text, mapping)
        mapped = set(report["peak_columns"])
        fields = report["fields"] + [
            samplemap.PEAK_PREFIX + p for p in report["peak_columns"]
        ]
        rows = []
        for target in report["row_targets"]:
            injection_id = target["injection_id"]
            cells = {}
            if injection_id is not None:
                record = self.edits[injection_id]
                update = updates[injection_id]
                for field in fields:
                    if field.startswith(samplemap.PEAK_PREFIX):
                        peak = field[len(samplemap.PEAK_PREFIX) :]
                        own = record.peak_concentrations
                        after = {k: v for k, v in own.items() if k not in mapped}
                        after |= update.get("peak_concentrations", {})
                        before_text = _map_level(own, peak)
                        after_text = _map_level(after, peak)
                    else:
                        value = getattr(record, field)
                        before_text = _map_text(value)
                        after_text = _map_text(update.get(field, value))
                    cells[field] = {"before": before_text, "after": after_text}
            rows.append({**target, "cells": cells})
        return {
            "fields": fields,
            "rows": rows,
            "report": {k: v for k, v in report.items() if k != "row_targets"},
            "needs_confirm": bool(report["unmatched_rows"] or report["unknown_roles"]),
        }

    def map_apply(self, text: object, mapping: object, anyway: bool = False) -> dict:
        """대응표를 편집 값에 적용한다. 문제가 있으면 아무것도 바꾸지 않는다. 주입에 맞지 않는
        행이나 알 수 없는 role 값이 있으면 anyway 가 참일 때만 나머지 행을 적용한다."""
        updates, report = self._map_plan(text, mapping)
        if (report["unmatched_rows"] or report["unknown_roles"]) and not anyway:
            problems = []
            if report["unmatched_rows"]:
                problems.append(
                    f"no injection for {', '.join(report['unmatched_rows'])}"
                )
            if report["unknown_roles"]:
                problems.append(f"unknown role {', '.join(report['unknown_roles'])}")
            raise ApiError(
                f"Nothing was changed: {'; '.join(problems)}. "
                "Fix the file, or choose Apply anyway to apply the other rows "
                "and keep the current role where it is unknown."
            )
        mapped = set(report["peak_columns"])
        for injection_id, update in updates.items():
            record = self.edits[injection_id]
            for field, value in update.items():
                if field == "peak_concentrations":
                    # A peak column replaces that peak's levels; a blank cell drops one.
                    own = {
                        k: v
                        for k, v in record.peak_concentrations.items()
                        if k not in mapped
                    }
                    record.peak_concentrations = own | value
                else:
                    setattr(record, field, value)
        return {k: v for k, v in report.items() if k != "row_targets"}

    def _map_plan(self, text: object, mapping: object) -> tuple[dict, dict]:
        self.require_open()
        if not isinstance(mapping, dict):
            raise ApiError("mapping must be an object.")
        columns, rows = self._map_table(text)
        ids = [inj.injection_id for inj in self.injections]
        vials = {inj.injection_id: inj.vial for inj in self.injections}
        # Sample names as the sequence table has them, not as edited since.
        names = {inj.injection_id: inj.sample_name for inj in self.injections}
        try:
            updates, report = samplemap.plan(
                columns,
                rows,
                mapping,
                ids,
                vials,
                names,
                [d.name for d in self.definitions],
                role_aliases={**samplemap.ROLE_ALIASES, "culture": "sample"},
            )
        except samplemap.MapError as exc:
            raise ApiError(str(exc)) from exc
        return updates, report

    def window_export(self, body: dict) -> str:
        self.require_open()
        peak = self.definition(str(body.get("peak", "")))
        center = _number(body.get("center"), "Wavelength")
        width = _number(body.get("width"), "Bandwidth")
        if center <= 0 or width <= 0:
            raise ApiError("Wavelength and bandwidth must be positive.")
        out = self._output_dir(body.get("output_dir"))
        path = out / f"{peak.name}_dad_window.csv"
        _check_overwrite([path], out, body.get("overwrite") is True)
        rows = []
        for key, edit in self.edits.items():
            area = rt = height = None
            if edit.include:
                cube = self.cube(key)
                if center - width / 2 < cube.wavelengths.min() or center + width / 2 > cube.wavelengths.max():
                    raise ApiError(f"{key}: requested band extends beyond the DAD range.")
                try:
                    signal = spectra.extract(cube, center, width)
                    area, rt, height = window.integrate(cube.time, signal, peak)
                except ValueError as exc:
                    raise ApiError(f"{key}: {exc}") from exc
            rows.append({
                "injection_id": key, "sample_name": edit.sample_name, "condition": edit.condition,
                "role": edit.role, "include": edit.include, "peak": peak.name,
                "lo_min": peak.lo, "hi_min": peak.hi, "wavelength_nm": center,
                "bandwidth_nm": width, "area": area, "rt_min": rt, "height": height,
                "level": self.level_of(edit, peak.name) if edit.role == "standard" else None,
                "unit": self.unit_of(peak.name),
            })
        try:
            window.quantify(rows)
        except ValueError as exc:
            raise ApiError(str(exc)) from exc
        with _writing(out):
            export.write_rows_csv(str(path), list(rows[0]), [list(row.values()) for row in rows])
        self.written_dirs.add(_path_key(str(out)))
        return str(path)

    def map_export(self, output_dir: object, overwrite: bool) -> str:
        """Write the table as it is now to <output>/sample_map.csv. Importing that file
        gives the same table back, so a corrected map can be kept and reused."""
        self.require_open()
        out = self._output_dir(output_dir)
        path = out / SAMPLE_MAP_FILE
        _check_overwrite([path], out, overwrite)
        rows = []
        for order, inj in enumerate(self.injections, start=1):
            record = self.edits[inj.injection_id]
            rows.append(
                {
                    "seq": order,
                    "injection_id": inj.injection_id,
                    "vial": inj.vial,
                    "sample_name": record.sample_name,
                    "condition": record.condition,
                    "role": record.role,
                    "concentration": record.concentration,
                    "peak_concentrations": record.peak_concentrations,
                    "include": record.include,
                }
            )
        peak_names = [d.name for d in self.definitions]
        with _writing(out):
            out.mkdir(parents=True, exist_ok=True)
            path.write_text(
                samplemap.export_csv(rows, peak_names), encoding="utf-8", newline=""
            )
        self.written_dirs.add(_path_key(str(out)))
        return str(path)

    @staticmethod
    def _map_table(text: object) -> tuple[list[str], list[dict[str, str]]]:
        if not isinstance(text, str) or not text.strip():
            raise ApiError("The sample map file is empty.")
        try:
            return samplemap.read_table(text)
        except samplemap.MapError as exc:
            raise ApiError(str(exc)) from exc

    def set_definitions(
        self, raw: object, check_run: bool = True, *, restoring: bool = False
    ) -> None:
        """Replace the peak windows. check_run refuses a window that lies wholly outside the
        recorded signal, where it can never find a peak."""
        self.require_open()
        span = self.run_range() if check_run else None
        if not isinstance(raw, list):
            raise ApiError("definitions must be a list of {name, lo, hi}.")
        parsed: list[PeakDefinition] = []
        seen: set[str] = set()
        # Old name -> new name of renamed peaks; their calibration choice moves along.
        renames: dict[str, str] = {}
        for i, item in enumerate(raw, start=1):
            if not isinstance(item, dict):
                raise ApiError(
                    f"Peak definition {i} must be an object with name, lo, hi."
                )
            name = str(item.get("name", "")).strip()
            if not name:
                raise ApiError(f"Peak definition {i} needs a name.")
            if _BAD_NAME_CHARS.search(name):
                raise ApiError(
                    f'Peak name {name!r} cannot contain \\ / : * ? " < > | '
                    "because it becomes a file name."
                )
            if name in seen:
                raise ApiError(
                    f"Peak name {name!r} is used twice. Names must be unique."
                )
            try:
                lo, hi = float(item["lo"]), float(item["hi"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ApiError(
                    f"Peak {name!r}: lo and hi must be numbers in minutes."
                ) from exc
            if hi <= lo:
                raise ApiError(
                    f"Peak {name!r}: the window must have hi > lo, got lo={lo:g}, hi={hi:g}."
                )
            if span and lo >= span[1]:
                raise ApiError(
                    f"Peak {name!r}: the window {lo:g} to {hi:g} min is outside the run; "
                    f"the run ends at {span[1]:.2f} min."
                )
            if span and hi <= span[0]:
                raise ApiError(
                    f"Peak {name!r}: the window {lo:g} to {hi:g} min is outside the run; "
                    f"the signal starts at {span[0]:.2f} min."
                )
            seen.add(name)
            parsed.append(PeakDefinition(name=name, lo=lo, hi=hi))
            was = item.get("was")
            if isinstance(was, str) and was.strip() and was.strip() != name:
                renames[was.strip()] = name
        self.definitions = parsed
        # Restore loads its own settings and discards history only after success.
        if restoring:
            return
        # An explicit rename takes precedence over a removed peak of the same name.
        destinations = {k: k for k in seen.difference(renames.values())}
        destinations.update(renames)

        def carried(by_peak: dict) -> dict:
            return {destinations[k]: v for k, v in by_peak.items() if k in destinations}

        self.calibrations = carried(self.calibrations)
        self.figure_options["axis_labels"] = carried(self.figure_options["axis_labels"])
        self.peak_units = carried(self.peak_units)
        self.left_out = carried(self.left_out)
        self.zero_kept = {destinations[k] for k in self.zero_kept if k in destinations}
        for edits in [self.edits, *(before for _, before in self.undo_stack)]:
            for record in edits.values():
                if record.peak_concentrations:
                    record.peak_concentrations = carried(record.peak_concentrations)

    def injection(self, injection_id: object) -> Injection:
        self.require_open()
        for inj in self.injections:
            if inj.injection_id == injection_id:
                return inj
        raise ApiError(f"Unknown injection_id: {injection_id!r}")

    def labels(self, ids: list[str], source: object = "condition") -> dict[str, str]:
        """Trace label from source: 'condition' (else the sample name), 'sample' or
        'both'. Shown traces that would share a label are told apart by sample name
        when that differs, else by ' rep <n>', the replicate index within that label
        over the whole sequence. The run order is never used: '#13' read like the
        sample named '#13'."""
        if source not in LABEL_SOURCES:
            raise ApiError(f"label must be one of {', '.join(LABEL_SOURCES)}.")

        def base_of(injection_id: str) -> str:
            record = self.edits[injection_id]
            name, condition = record.sample_name, record.condition
            if source == "sample":
                return name or injection_id
            if source == "both" and condition and name and name != condition:
                return f"{condition} · {name}"
            return condition or name or injection_id

        base = {i: base_of(i) for i in ids if self.edits[i].condition}
        counts = Counter(base.values())
        replicate: dict[str, int] = {}
        seen: Counter = Counter()
        for inj in self.injections:
            if not self.edits[inj.injection_id].condition:
                continue
            label = base_of(inj.injection_id)
            seen[label] += 1
            replicate[inj.injection_id] = seen[label]
        out = {}
        for label in counts:
            group = [i for i in base if base[i] == label]
            names = [self.edits[i].sample_name for i in group]
            by_name = (
                source == "condition"
                and len(group) > 1
                and all(n and n != label for n in names)
                and len(set(names)) == len(names)
            )
            for i, name in zip(group, names):
                if len(group) == 1:
                    out[i] = label
                elif by_name:
                    out[i] = f"{label} ({name})"
                else:
                    out[i] = f"{label} rep {replicate[i]}"
        singles = {i: self.edits[i].sample_name for i in ids if i not in base}
        out.update(figure.individual_labels(singles, out.values()))
        return {i: out[i] for i in ids}

    def cube(self, injection_id: str) -> spectra.DadCube:
        seq_dir = self.require_open()
        with self.cube_lock:
            if injection_id not in self.cubes:
                try:
                    loaded = spectra.load_cube(os.path.join(seq_dir, injection_id))
                except ValueError as exc:
                    raise ApiError(str(exc)) from exc
                self.cubes[injection_id] = loaded
            cube = self.cubes[injection_id]
        if cube is None:
            raise ApiError(
                f"{injection_id} has no DAD .UV file, so DAD extraction, spectra "
                "and purity are not available for it."
            )
        return cube

    def signal_series(
        self,
        ids: list[str],
        source: object,
        center: object,
        bandwidth: object,
        label_source: object = "condition",
    ) -> list[dict]:
        """Series in the order of ids. source 'dad' re-extracts from the DAD cube."""
        if source not in SOURCES:
            raise ApiError(f"source must be one of {', '.join(SOURCES)}.")
        injections = [self.injection(i) for i in ids]
        labels = self.labels(ids, label_source)
        centers: list[float] = []
        width = 0.0
        if source == "dad":
            centers = _wavelengths(center)
            width = _number(bandwidth, "bw")
            if width <= 0:
                raise ApiError("bw must be greater than 0 nm.")
        seq_name = os.path.basename(os.path.normpath(self.require_open()))
        series = []
        for inj in injections:
            # ChemStation 신호 머리줄: DAD1 A, Sig=280,4 Ref=off (시퀀스\001-INJ-1.D)
            where = f"({seq_name}\\{inj.injection_id})"
            label = labels[inj.injection_id]
            if not centers:
                series.append(
                    {
                        "id": inj.injection_id,
                        "label": label,
                        "header": f"{inj.detector or 'Signal'} {where}",
                        "t": _floats(inj.time),
                        "y": _floats(inj.signal),
                    }
                )
                continue
            cube = self.cube(inj.injection_id)
            lo, hi = float(cube.wavelengths.min()), float(cube.wavelengths.max())
            # 큐브 범위 밖 값은 화면이 마지막 정상값으로 되돌릴 수 있도록 범위를 함께 알린다.
            if width > hi - lo:
                raise ApiError(
                    f"bw {width:g} nm is wider than the DAD range of "
                    f"{inj.injection_id}, {lo:g} to {hi:g} nm.",
                    wl_range=[lo, hi],
                )
            for c in centers:
                if not lo <= c <= hi:
                    raise ApiError(
                        f"{c:g} nm is outside the DAD range of {inj.injection_id}, "
                        f"{lo:g} to {hi:g} nm.",
                        wl_range=[lo, hi],
                    )
                try:
                    y = spectra.extract(cube, c, width)
                except ValueError as exc:
                    raise ApiError(f"{inj.injection_id}: {exc}") from exc
                series.append(
                    {
                        "id": inj.injection_id,
                        "label": label if len(centers) == 1 else f"{label} {c:g} nm",
                        # The injection's label without the wavelength, for spectra and menus.
                        "name": label,
                        "header": f"DAD extract, Sig={c:g},{width:g} {where}",
                        "wl": c,
                        "wl_range": [lo, hi],
                        "t": _floats(cube.time),
                        "y": _floats(y),
                    }
                )
        return series

    def peaks_of(self, injection_id: object) -> dict:
        inj = self.injection(injection_id)
        total = sum(p.area for p in inj.peaks if math.isfinite(p.area))
        rows = []
        for p in inj.peaks:
            row = {k: _finite(v) for k, v in dataclasses.asdict(p).items()}
            row["area_pct"] = _finite(100.0 * p.area / total) if total else None
            rows.append(row)
        return {
            "id": inj.injection_id,
            "label": self.labels([inj.injection_id])[inj.injection_id],
            "has_dad": inj.injection_id in self.has_dad,
            "peaks": rows,
        }

    def spectrum(
        self,
        injection_id: object,
        t: object,
        ref: object = None,
        index: object = None,
    ) -> dict:
        """Spectrum at t. ref 'start' or 'baseline' subtracts the spectrum at the start of
        the peak that holds t (index picks the peak), or the start-to-end baseline that
        purity subtracts; a number subtracts the spectrum at that time. A spectrum outside
        every peak stays raw and says so in ref_note."""
        inj = self.injection(injection_id)
        cube = self.cube(inj.injection_id)
        actual, absorbance = spectra.spectrum_at(cube, _number(t, "t"))
        quiet = spectra.quiet_range(cube)
        out = {
            "id": inj.injection_id,
            "t": actual,
            "wl": _floats(cube.wavelengths),
            # The channels purity compares: Normalize and the plot's y range use only these,
            # so solvent noise at low wavelengths does not set the scale.
            "wl_quiet": list(quiet) if quiet else None,
            "ref": None,
            "ref_note": None,
        }
        if ref in (None, "", "none"):
            out["a"] = _floats(absorbance)
            return out
        if ref in ("start", "baseline"):
            peak = _peak_holding(inj, actual, index)
            if peak is None:
                out["ref_note"] = f"no ChemStation peak holds {actual:.3f} min"
                out["a"] = _floats(absorbance)
                return out
            end = peak.end if ref == "baseline" else None
            background = spectra.background_at(cube, actual, peak.start, end)
            text = (
                f"minus baseline {peak.start:.3f} to {peak.end:.3f} min"
                if end is not None
                else f"minus peak start {peak.start:.3f} min"
            )
            out["ref"] = {"kind": ref, "start": peak.start, "end": end, "text": text}
        else:
            at, background = spectra.spectrum_at(cube, _number(ref, "ref"))
            out["ref"] = {
                "kind": "time",
                "start": at,
                "end": None,
                "text": f"minus {at:.3f} min",
            }
        out["a"] = _floats(absorbance - background)
        return out

    def _peak_purity(self, inj: Injection, peak: Peak) -> dict:
        key = (inj.injection_id, peak.index)
        if key not in self.purities:
            result = spectra.purity(
                self.cube(inj.injection_id), peak.start, peak.rt, peak.end
            )
            self.purities[key] = {
                "index": peak.index,
                "rt": peak.rt,
                "start": peak.start,
                "end": peak.end,
                **{
                    k: _finite(v)
                    for k, v in result.items()
                    if k not in ("wl_range", "wl_used")
                },
                "wl_range": list(result["wl_range"]),
                "wl_used": list(result["wl_used"]) if result["wl_used"] else None,
            }
        return self.purities[key]

    def purity(self, injection_id: object, index: object) -> dict:
        inj = self.injection(injection_id)
        peak = _peak_by_index(inj, index)
        if peak is None:
            raise ApiError(
                f"{inj.injection_id} has no peak with index {index}.",
                HTTPStatus.NOT_FOUND,
            )
        return {"id": inj.injection_id, **self._peak_purity(inj, peak)}

    def purity_all(self, injection_id: object) -> dict:
        """Purity of every ChemStation peak of one injection, in peak table order."""
        inj = self.injection(injection_id)
        return {
            "id": inj.injection_id,
            "peaks": [self._peak_purity(inj, p) for p in inj.peaks],
        }

    def purity_defined(self) -> dict:
        """Purity of every detected defined peak in an injection with a .UV file; the
        step 05 Peaks table and peaks.csv show it from then on."""
        self.require_open()
        if not self.definitions:
            raise ApiError("Define a peak in step 04 first.")
        computed = 0
        without: set[str] = set()
        for hit in self.hits(self.views()):
            if not hit.detected or hit.peak is None:
                continue
            if hit.injection_id not in self.has_dad:
                without.add(hit.injection_id)
                continue
            self._peak_purity(self.injection(hit.injection_id), hit.peak)
            computed += 1
        return {"computed": computed, "without_dad": sorted(without)}

    def purity_of_hits(self, hits: list[PeakHit]) -> dict | None:
        """Purity per (injection, peak name) for the step 05 table; None until any purity
        was computed, so the table and peaks.csv keep their columns until then."""
        if not self.purities:
            return None
        found: dict[tuple[str, str], dict] = {}
        for hit in hits:
            if not hit.detected or hit.peak is None:
                continue
            if hit.injection_id not in self.has_dad:
                found[(hit.injection_id, hit.peak_name)] = {
                    "up_match": None,
                    "down_match": None,
                    "reason": "no DAD .UV file",
                }
                continue
            result = self.purities.get((hit.injection_id, hit.peak.index))
            if result is not None:
                found[(hit.injection_id, hit.peak_name)] = result
        return found

    def view_figure(self, body: dict) -> list[str]:
        ids = _id_list(body.get("ids"))
        if not ids:
            raise ApiError("Show at least one injection before saving the view.")
        source = body.get("source")
        mode = body.get("mode", "overlay")
        if mode not in VIEW_MODES:
            raise ApiError(f"mode must be one of {', '.join(VIEW_MODES)}.")
        offset = _number(body.get("offset", 0.0), "offset")
        x_lo, x_hi = _range(body.get("x_range"), "x_range")
        y_range = body.get("y_range")
        y_range = None if y_range is None else _range(y_range, "y_range")
        series = self.signal_series(
            ids,
            source,
            body.get("center"),
            body.get("bw"),
            body.get("label", "condition"),
        )
        styles = None
        if source == "dad":
            centers = _wavelengths(body.get("center"))
            y_label = (
                f"Absorbance at {', '.join(f'{c:g}' for c in centers)} nm, "
                f"bw {_number(body.get('bw'), 'bw'):g} nm (mAU)"
            )
            if len(centers) > 1:
                styles = [WAVELENGTH_STYLES[centers.index(s["wl"])] for s in series]
        else:
            y_label = "Absorbance (mAU)"
        triples = [(s["label"], _array(s["t"]), _array(s["y"])) for s in series]
        colors = _color_list(body.get("colors"), len(triples))
        rt_labels = body.get("rt_labels", "none")
        if rt_labels not in RT_LABEL_CHOICES:
            raise ApiError(f"rt_labels must be one of {', '.join(RT_LABEL_CHOICES)}.")
        focus = body.get("focus")
        # Normalize lanes scales each stack lane to its maximum in view, with a scale bar per lane.
        normalize_lanes = mode == "stack" and bool(body.get("normalize_lanes"))
        # The legend keeps the injection order; the focused trace is drawn over the others.
        on_top = [mode == "overlay" and s["id"] == focus for s in series]
        legend = body.get("legend", "outside")
        if legend not in figure.LEGEND_POSITIONS:
            raise ApiError(
                f"legend must be one of {', '.join(figure.LEGEND_POSITIONS)}."
            )
        width = body.get("width_mm")
        width_mm = None if width is None else _width_mm(width, "The view width")
        # ChemStation marks belong to the recorded signal; a DAD re-extraction has none.
        marks = [self.injection(i).peaks for i in ids] if source == "aia" else None
        labelled = [
            rt_labels == "all" or (rt_labels == "focused" and i == focus) for i in ids
        ]
        # The table holds the shown time range without the stack offset, which is
        # only a way of drawing.
        shown = []
        for label, t, y in triples:
            mask = (t >= x_lo) & (t <= x_hi)
            shown.append((label, t[mask], y[mask]))
        key = _content_key(
            [
                ids,
                source,
                body.get("center"),
                body.get("bw"),
                body.get("label"),
                mode,
                offset,
                normalize_lanes,
                y_range,
                colors,
                rt_labels,
                focus,
                legend,
                width_mm,
            ]
        )
        return self._write_figure(
            body.get("output_dir"),
            body.get("overwrite") is True,
            _view_stem(
                body.get("name"),
                f"view_{x_lo:.2f}-{x_hi:.2f}min_{mode}_{len(triples)}tr_{key}",
            ),
            lambda: figure.view_signals(
                triples,
                (x_lo, x_hi),
                y_range,
                mode,
                offset,
                y_label,
                colors,
                normalize_lanes,
                peaks=marks,
                labelled=labelled,
                legend=legend,
                width_mm=width_mm,
                styles=styles,
                on_top=on_top,
            ),
            export.build_trace_rows(
                "time_min", "mAU", shown, [s["id"] for s in series]
            ),
        )

    def spectra_figure(self, body: dict) -> list[str]:
        items = body.get("items")
        if not isinstance(items, list) or not items:
            raise ApiError("items must be a non-empty list of {id, t, label}.")
        triples = []
        quiet = []
        styles = []
        sources = []
        parts = []
        subtracted = False
        for n, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                raise ApiError(f"Spectrum {n} must be an object with id, t, label.")
            label = item.get("label")
            if not isinstance(label, str) or not label.strip():
                raise ApiError(f"Spectrum {n} needs a label.")
            style = item.get("style", "solid")
            if style not in WAVELENGTH_STYLES:
                raise ApiError(
                    f"Spectrum {n} style must be one of {', '.join(WAVELENGTH_STYLES)}."
                )
            spec = self.spectrum(
                item.get("id"), item.get("t"), item.get("ref"), item.get("index")
            )
            subtracted = subtracted or spec["ref"] is not None
            triples.append((label.strip(), _array(spec["wl"]), _array(spec["a"])))
            quiet.append(spec["wl_quiet"])
            styles.append(style)
            sources.append(spec["id"])
            parts.append(_spectrum_parts(item, spec))
        given = [item.get("color") for item in items]
        colors = (
            None if all(c is None for c in given) else _color_list(given, len(given))
        )
        normalize = bool(body.get("normalize"))
        # The shown wavelength and absorbance ranges, as Save this view keeps the time range.
        x_range = body.get("x_range")
        x_range = None if x_range is None else _range(x_range, "x_range")
        y_range = body.get("y_range")
        y_range = None if y_range is None else _range(y_range, "y_range")
        legend = body.get("legend", "outside")
        if legend not in figure.LEGEND_POSITIONS:
            raise ApiError(
                f"legend must be one of {', '.join(figure.LEGEND_POSITIONS)}."
            )
        width = body.get("width_mm")
        width_mm = None if width is None else _width_mm(width, "The view width")
        key = _content_key(
            [
                [
                    (
                        item.get("id"),
                        item.get("t"),
                        item.get("label"),
                        item.get("ref"),
                        item.get("index"),
                    )
                    for item in items
                ],
                colors,
                normalize,
                styles,
                x_range,
                y_range,
                legend,
                width_mm,
            ]
        )
        y_label = (
            "Absorbance minus reference (mAU)"
            if subtracted
            else figure.ABSORBANCE_LABEL
        )
        legend_labels, title = _spectra_legend(parts, [t[0] for t in triples])
        return self._write_figure(
            body.get("output_dir"),
            body.get("overwrite") is True,
            _view_stem(body.get("name"), f"spectra_{len(triples)}_{key}"),
            lambda: figure.view_spectra(
                [(short, wl, a) for short, (_, wl, a) in zip(legend_labels, triples)],
                normalize,
                colors,
                y_label,
                styles=styles,
                x_range=x_range,
                y_range=y_range,
                normalize_ranges=quiet,
                legend=legend,
                width_mm=width_mm,
                title=title,
            ),
            # Measured absorbance even when the figure is normalized, in the shown range;
            # the columns keep the full label and name the injection.
            export.build_trace_rows(
                "wavelength_nm",
                "mAU",
                [
                    (label, wl, a)
                    if x_range is None
                    else (
                        label,
                        wl[(wl >= x_range[0]) & (wl <= x_range[1])],
                        a[(wl >= x_range[0]) & (wl <= x_range[1])],
                    )
                    for label, wl, a in triples
                ],
                sources,
            ),
        )

    def _output_dir(self, output_dir: object) -> Path:
        seq_dir = self.require_open()
        if not isinstance(output_dir, str) or not output_dir.strip():
            raise ApiError("Enter an output folder.")
        out = Path(os.path.expanduser(output_dir.strip().strip('"'))).resolve()
        if out.is_relative_to(Path(seq_dir).resolve()):
            raise ApiError(
                "Choose an output folder other than the sequence folder or a folder "
                "inside it; source data is never written to."
            )
        return out

    def _write_figure(
        self,
        output_dir: object,
        overwrite: bool,
        stem: str,
        build,
        table: tuple[list[str], list[list]],
    ) -> list[str]:
        """<stem> in each figure format, plus <stem>.csv with the x/y data the figure
        draws, into the views subfolder of the output folder."""
        out = self._output_dir(output_dir) / VIEWS_DIR
        formats = self.figure_options["formats"]
        planned = [out / f"{stem}.{ext}" for ext in (*formats, "csv")]
        _check_overwrite(planned, out, overwrite)
        with _writing(out), self.styled():
            files = figure.save(build(), out, stem, formats)
            files.append(export.write_rows_csv(str(planned[-1]), *table))
        self.written_dirs.add(_path_key(str(out)))
        return files

    def views(self) -> list[Injection]:
        out = []
        for inj in self.injections:
            record = self.edits[inj.injection_id]
            view = dataclasses.replace(
                inj, sample_name=record.sample_name, condition=record.condition
            )
            setattr(view, "role", record.role)
            out.append(view)
        return out

    def included(self) -> list[str]:
        return [i for i, record in self.edits.items() if record.include]

    def hits(self, views: list[Injection]) -> list[PeakHit]:
        return peaks.select(views, self.definitions)

    def definition(self, name: str) -> PeakDefinition:
        for d in self.definitions:
            if d.name == name:
                return d
        raise ApiError(f"No peak definition named {name!r}.", HTTPStatus.NOT_FOUND)

    def snapshot(self) -> dict:
        if self.seq_dir is None:
            return {
                "open": False,
                "error": self.error,
                "revision": self.revision,
                "version": __version__,
            }
        views = self.views()
        hits = self.hits(views)
        included = set(self.included())
        by_injection: dict[str, dict] = {}
        for hit in hits:
            by_injection.setdefault(hit.injection_id, {})[hit.peak_name] = _hit_json(
                hit
            )

        rows = []
        for order, inj in enumerate(views, start=1):
            record = self.edits[inj.injection_id]
            rows.append(
                {
                    "order": order,
                    "injection_id": inj.injection_id,
                    "vial": inj.vial,
                    "sample_name": record.sample_name,
                    "description": inj.description,
                    "condition": record.condition,
                    "role": record.role,
                    "include": record.include,
                    "concentration": record.concentration,
                    "peak_concentrations": dict(record.peak_concentrations),
                    "color": record.color,
                    "has_signal": len(inj.signal) > 0,
                    "has_dad": inj.injection_id in self.has_dad,
                    "hits": by_injection.get(inj.injection_id, {}),
                }
            )

        report = []
        for d in self.definitions:
            mine = [
                h for h in hits if h.peak_name == d.name and h.injection_id in included
            ]
            detected = sum(1 for h in mine if h.detected)
            report.append(
                {
                    "name": d.name,
                    "lo": d.lo,
                    "hi": d.hi,
                    "included": len(mine),
                    "detected": detected,
                    "not_detected": len(mine) - detected,
                    "warnings": self._window_warnings(d, hits, included, len(mine)),
                }
            )
        return {
            "open": True,
            "seq_dir": self.seq_dir,
            "default_output_dir": default_output_dir(self.seq_dir),
            "output_dir": self.output_dir_for(self.seq_dir),
            "revision": self.revision,
            "edit_count": self.edit_count(),
            "unsaved_changes": self.unsaved_changes,
            "last_saved_at": self.last_saved_at,
            "session_offer": self.session_offer,
            "restored": self.restored,
            "undo": self.undo_stack[-1][0] if self.undo_stack else None,
            "version": __version__,
            "acquisition": self.acquisition,
            "dad_default": self.dad_default,
            "warnings": self.warnings,
            "roles": list(ROLES),
            "concentration_unit": self.concentration_unit,
            "concentration_units": {
                d.name: self.unit_of(d.name) for d in self.definitions
            },
            "error_bar": self.error_bar,
            "error_bars": list(figure.ERROR_BARS),
            "figure_options": {
                **copy.deepcopy(self.figure_options),
                "width_mm": self.figure_width_mm(),
                "sizes": list(FIGURE_SIZES),
                "all_formats": list(figure.FORMATS),
                "fonts": [
                    {"name": f, "installed": not f or figure.font_available(f)}
                    for f in FONT_CHOICES
                ],
                "overlays": list(figure.OVERLAY_MODES),
                "not_detected_choices": list(NOT_DETECTED_CHOICES),
                "axis_defaults": {
                    d.name: {
                        kind: dict(
                            zip(
                                ("x", "y"),
                                figure.default_axis_labels(
                                    kind, d.name, self.unit_of(d.name)
                                ),
                            )
                        )
                        for kind in figure.AXIS_KINDS
                    }
                    for d in self.definitions
                },
            },
            # Default trace colour by position, one per injection; the signal view uses it
            # so the screen and the per-injection figures agree.
            "trace_palette": figure.trace_colors(len(self.injections)),
            "figure_conditions": self.figure_conditions(),
            "statistics": {
                **self.statistics,
                "tests": list(stats.TESTS),
                "comparisons": list(stats.COMPARISONS),
                "marks_choices": list(stats.MARKS),
            },
            "injections": rows,
            "unassigned": sum(1 for r in rows if not r["condition"]),
            "definitions": report,
        }

    def _window_warnings(
        self,
        d: PeakDefinition,
        hits: list[PeakHit],
        included: set[str],
        n_included: int,
    ) -> list[str]:
        """What makes a peak window suspect: it lies past the end of the run, it finds no
        peak in any included injection, or it overlaps another window so one ChemStation peak
        is counted for both in peaks.csv and summary.csv."""
        notes = []
        span = self.run_range()
        if span and (d.lo >= span[1] or d.hi <= span[0]):
            notes.append(f"Outside the run: the run ends at {span[1]:.2f} min.")
        elif span and d.hi > span[1]:
            notes.append(f"Ends after the run, which ends at {span[1]:.2f} min.")
        if n_included and not any(
            h.detected
            for h in hits
            if h.peak_name == d.name and h.injection_id in included
        ):
            notes.append(
                f"No peak in this window in any of {n_included} included injections."
            )
        chosen = {
            (h.injection_id, h.peak.index): h.peak.rt
            for h in hits
            if h.peak_name == d.name
            and h.detected
            and h.peak is not None
            and h.injection_id in included
        }
        for other in self.definitions:
            if other.name == d.name or other.lo > d.hi or other.hi < d.lo:
                continue
            shared = [
                (h.injection_id, chosen[(h.injection_id, h.peak.index)])
                for h in hits
                if h.peak_name == other.name
                and h.detected
                and h.peak is not None
                and (h.injection_id, h.peak.index) in chosen
            ]
            if not shared:
                notes.append(
                    f"Overlaps {other.name} ({other.lo:g} to {other.hi:g} min); "
                    "no peak is counted for both yet."
                )
                continue
            listed = ", ".join(f"{i} at {rt:.2f} min" for i, rt in shared[:3])
            more = f" and {len(shared) - 3} more" if len(shared) > 3 else ""
            notes.append(
                f"Overlaps {other.name} ({other.lo:g} to {other.hi:g} min): "
                f"{len(shared)} ChemStation peak{'s are' if len(shared) != 1 else ' is'} "
                f"counted for both ({listed}{more})."
            )
        return notes

    def figure_set(self, show_standards: bool) -> tuple[list[str], dict[str, str]]:
        """Injections a chromatogram or quant figure draws, and the role of each standard
        and blank among them. Only samples by default; show_standards adds standards and
        blanks, which the figures draw in grey. Conditions hidden in the figure condition
        list are left out."""
        hidden = set(self.figure_options["hidden"])
        included = [i for i in self.included() if self.edits[i].condition not in hidden]
        if not show_standards:
            return [i for i in included if self.edits[i].role == "sample"], {}
        return included, {
            i: self.edits[i].role for i in included if self.edits[i].role != "sample"
        }

    def chromatogram_figure(
        self, views: list[Injection], definition: PeakDefinition, show_standards: bool
    ):
        drawn, reference = self.figure_set(show_standards)
        ordered = sorted(views, key=lambda v: self.figure_rank(v.condition))
        drawn_set = set(drawn)
        in_run = [
            i.injection_id for i in self.injections if i.injection_id in drawn_set
        ]
        # Each injection takes the colours the signal view gives the same set: a picked
        # colour, else the palette by position in run order. The grouped modes pass only
        # picked colours, so ungrouped traces keep defaults apart from the group colours.
        if self.figure_options["overlay"] == "injection":
            palette = figure.trace_colors(len(in_run))
            trace_colors = {
                i: self.edits[i].color or palette[n] for n, i in enumerate(in_run)
            }
        else:
            trace_colors = {
                i: self.edits[i].color
                for i in in_run
                if self.edits[i].color is not None
            }
        names = self.figure_options["labels"]
        trace_labels = {}
        for i, label in self.labels(in_run).items():
            condition = self.edits[i].condition
            shown = names.get(condition)
            if shown and label.startswith(condition):
                label = shown + label[len(condition) :]
            trace_labels[i] = label
        return figure.chromatogram_overlay(
            ordered,
            definition,
            drawn,
            {
                **self.figure_style(),
                **self.axis_labels_of(definition.name, "chromatogram"),
                "reference": reference,
                "overlay": self.figure_options["overlay"],
                "legend": self.figure_options["chromatogram_legend"],
                "trace_colors": trace_colors,
                "trace_labels": trace_labels,
                # Hidden groups keep their colour, so ungrouped traces never take it.
                "reserved_colors": [c["color"] for c in self.figure_conditions()],
            },
        )

    def error_bar_of(self, value: object) -> str:
        """The error bar asked for, or the current one when value is None or empty."""
        if value is None or value == "":
            return self.error_bar
        if value not in figure.ERROR_BARS:
            raise ApiError(f"error_bar must be one of {', '.join(figure.ERROR_BARS)}.")
        return str(value)

    def quant_figure(
        self,
        views: list[Injection],
        definition: PeakDefinition,
        show_standards: bool,
        error_bar: str = "sd",
    ):
        drawn, reference = self.figure_set(show_standards)
        wanted = set(drawn)
        fill, fill_text, _ = self.fill_of()
        hits = [
            h for h in peaks.select(views, [definition]) if h.injection_id in wanted
        ]
        rows = self.in_figure_order(
            peaks.summarize(hits, views, drawn, fill=fill)
        )
        # A condition is grey only when no sample shares it.
        sample_conditions = {
            self.edits[i].condition for i in drawn if i not in reference
        }
        grey = {self.edits[i].condition for i in reference} - sample_conditions
        return figure.quant_bar(
            rows,
            definition.name,
            hits,
            views,
            {
                **self.figure_style(),
                **self.axis_labels_of(definition.name, "quant"),
                "reference": grey,
                "error": error_bar,
                "fill": fill,
                "fill_text": fill_text,
                "brackets": self.brackets_for(self.area_groups(views, definition)),
            },
        )

    def build_figure(
        self,
        kind: str,
        peak_name: str,
        show_standards: bool = False,
        annotate: bool = False,
        error_bar: object = None,
    ):
        """Build a matplotlib Figure. Call inside _styled() so the style applies."""
        self.require_open()
        bar = self.error_bar_of(error_bar)
        if kind in CALIBRATED_KINDS:
            payload = self.calibration_of(peak_name)
            if payload["fit"] is None:
                raise ApiError(payload["error"])
            if kind == "concentration":
                return self.concentration_figure(payload, bar)
            return self.calibration_figure(
                payload, annotate or self.figure_options["annotate"]
            )
        if kind not in FIGURE_KINDS:
            raise ApiError(
                f"kind must be one of {', '.join((*FIGURE_KINDS, *CALIBRATED_KINDS))}."
            )
        definition = self.definition(peak_name)
        views = self.views()
        if kind == "chromatogram":
            return self.chromatogram_figure(views, definition, show_standards)
        return self.quant_figure(views, definition, show_standards, bar)

    def results(self) -> dict:
        self.require_open()
        views = self.views()
        included = self.included()
        hits = self.hits(views)
        wavelength = next(
            (i.wavelength_nm for i in views if i.wavelength_nm is not None), None
        )
        peak_columns, peak_rows = export.build_peaks_rows(
            views,
            hits,
            included,
            wavelength,
            self.definitions,
            self.purity_of_hits(hits),
        )
        summary_rows = self.area_summary(hits, views)
        summary_columns, summary_values = export.build_summary_rows(
            summary_rows, self.fill_of()[2]
        )
        outliers = [
            {"injection_id": r["outlier_id"], "peak_name": r["peak_name"]}
            for r in summary_rows
            if r["outlier_id"]
        ]
        statistics, concentration_statistics = self.statistics_tables()
        concentrations: dict[str, dict] = {}
        concentration_summary: dict[str, dict] = {}
        # Fitted peaks without a unit: their figures and CSVs say "concentration units".
        unitless: list[str] = []
        payloads = {d.name: self.calibration_of(d.name) for d in self.definitions}
        for definition in self.definitions:
            payload = payloads[definition.name]
            if payload["fit"] is None:
                continue
            columns, rows = export.build_concentrations_rows(
                payload, self.figure_options["below_loq"] == "text"
            )
            concentrations[definition.name] = {"columns": columns, "rows": rows}
            if not payload["unit"]:
                unitless.append(definition.name)
            columns, rows = export.build_concentration_summary_rows(
                self.concentration_summary(payload), payload, self.fill_of(payload)[2]
            )
            concentration_summary[definition.name] = {"columns": columns, "rows": rows}
        return cast(
            dict,
            _json_safe(
                {
                    "peaks": {"columns": peak_columns, "rows": peak_rows},
                    "summary": {"columns": summary_columns, "rows": summary_values},
                    "concentrations": concentrations,
                    "concentration_summary": concentration_summary,
                    "unitless_calibrated": unitless,
                    "calibration_notes": _calibration_notes(payloads),
                    "outliers": outliers,
                    "statistics": statistics,
                    "concentration_statistics": concentration_statistics,
                    "prism": self.prism_tables(),
                }
            ),
        )

    def _check_save(self, planned: list[Path], overwrite: bool, clear: set[Path]) -> None:
        """Check the complete Save set, not independent map, DAD or view exports."""
        offer, self._archive_offer = self._archive_offer, None
        out = planned[0].parent
        names: dict[str, str] = {}
        for path in planned:
            key = _output_key(path.name)
            if key in names:
                raise ApiError(
                    f"Output filename collision: {names[key]} and {path.name}. "
                    "Rename one of the peaks before saving."
                )
            names[key] = path.name
        if not out.is_dir():
            return

        stale = []
        hint = "Choose a new output folder to keep the previous files separate."
        with _writing(out):
            for path in sorted(out.iterdir()):
                key = _output_key(path.name)
                if key not in names and not _save_output(key):
                    continue
                if (
                    path.is_symlink()
                    or not path.is_file()
                    or path.stat().st_nlink > 1
                    or (key in names and names[key] != path.name)
                    or key == SESSION_FILE + ".tmp"
                ):
                    raise ApiError(f"Conflicting output: {path.name}. {hint}")
                if key not in names:
                    stale.append(path)

            # A matching suffix alone never authorizes moving or emptying a file.
            if stale or clear:
                target = out / SESSION_FILE
                try:
                    previous = json.loads(target.read_text(encoding="utf-8"))
                except (FileNotFoundError, ValueError) as exc:
                    raise ApiError(f"Cannot verify previous outputs. {hint}") from exc
                if not isinstance(previous, dict) or previous.get("source_path") != self.seq_dir:
                    raise ApiError(f"Cannot verify previous outputs. {hint}")
                hashes = previous.get("output_sha256")
                for path in [*stale, *clear]:
                    if not isinstance(hashes, dict) or hashes.get(path.name) != _digest(path):
                        raise ApiError(f"Unverified previous output: {path.name}. {hint}")
            if stale:
                pending = (self.require_open(), tuple(planned), tuple(stale))
                if not overwrite:
                    self._archive_offer = pending
                    raise ApiError(
                        f"{len(stale)} previous output(s) no longer apply. Confirm to "
                        "move them into a previous-* subfolder and overwrite current "
                        "outputs, or choose a new output folder.",
                        HTTPStatus.CONFLICT,
                        existing=[str(p) for p in stale + planned if p.exists()],
                    )
                if offer != pending:
                    raise ApiError(f"Stale output: {stale[0].name}. {hint}")
                backup = Path(tempfile.mkdtemp(prefix="previous-", dir=out))
                for path in stale:
                    path.rename(backup / path.name)
            _check_overwrite(planned, out, overwrite)

    def save(
        self,
        output_dir: object,
        overwrite: bool,
        show_standards: bool = False,
        annotate: bool = False,
        error_bar: object = None,
        discard: bool = False,
        withheld: dict[str, str] | None = None,
    ) -> list[str]:
        seq_dir = self.require_open()
        offer = self.session_offer
        if offer and offer["autosave"] and not self._offer_replaced and not discard:
            # Save removes the autosave (see _saved): ask first, as a change does, so the
            # changes on offer are not lost without a yes.
            raise _offer_conflict(offer, seq_dir, "Save? It removes")
        out = self._output_dir(output_dir)
        bar = self.error_bar_of(error_bar)
        annotate = annotate or self.figure_options["annotate"]
        if not self.definitions:
            # Table work comes before any peak: keep names, conditions, roles and levels in
            # the session alone; figures and CSVs need a peak definition.
            target = out / SESSION_FILE
            self._check_save([target], overwrite, set())
            with _writing(out):
                out.mkdir(parents=True, exist_ok=True)
                session.save(target, self._session_payload(seq_dir, [], str(out), bar))
            self._saved(seq_dir, out, bar)
            return [str(target)]

        formats = self.figure_options["formats"]
        planned = [
            out / f"{d.name}_{kind}.{ext}"
            for d in self.definitions
            for kind in FIGURE_KINDS
            for ext in formats
        ] + [out / "peaks.csv", out / "summary.csv", out / SESSION_FILE]
        # The Prism Column tables Copy for Prism gives: <peak>_prism.csv of the areas and
        # <peak>_concentration_prism.csv for a fitted peak.
        prism_tables = self.prism_tables()
        prism_files = {}
        # Add area tables first. A peak named <other>_concentration can share its area
        # path with <other>'s concentration table; an active area table always wins.
        for name, tables in prism_tables.items():
            table = tables["area"]
            path = out / f"{name}_prism.csv"
            # A previously exported table must be cleared when all its conditions are
            # now hidden or unassigned. Fresh ungrouped saves still do not create it.
            if table["conditions"] or path.exists():
                prism_files[path] = table
        area_keys = {_output_key(p.name) for p in prism_files}
        for name, tables in prism_tables.items():
            table = tables.get("concentration")
            if table is None:
                continue
            path = out / f"{name}_concentration_prism.csv"
            if withheld is not None and table["review"] and table["conditions"]:
                withheld[name] = table["review"]
                continue
            # Do not replace an active area table at the same path.
            if _output_key(path.name) in area_keys:
                continue
            if table["conditions"] or path.exists():
                prism_files[path] = table
        # A fit can disappear, so its old concentration table is not present in
        # prism_tables(). Include that existing path and clear it on confirmed save.
        empty_prism = self._prism_table([], [], {}, {}, "", "")
        for definition in self.definitions:
            path = out / f"{definition.name}_concentration_prism.csv"
            if _output_key(path.name) in area_keys:
                continue
            if path.exists() and path not in prism_files:
                prism_files[path] = empty_prism
        planned += list(prism_files)
        # 표준이 모자라 검량선을 못 만드는 피크는 검량선 파일을 쓰지 않는다.
        calibrated = [
            c
            for c in (self.calibration_of(d.name) for d in self.definitions)
            if c["fit"] is not None
        ]
        for c in calibrated:
            planned += [
                out / f"{c['peak']}_{kind}.{ext}"
                for kind in CALIBRATED_KINDS
                for ext in formats
            ] + [
                out / f"{c['peak']}_calibration.csv",
                out / f"{c['peak']}_concentrations.csv",
                out / f"{c['peak']}_concentration_summary.csv",
            ]
        by_area, by_concentration = self.statistics_tables(for_csv=True)
        # Keep duplicate paths until preflight: merging dicts would drop one table.
        stats_files = [
            (out / f"{name}_stats.csv", table) for name, table in by_area.items()
        ] + [
            (out / f"{name}_concentration_stats.csv", table)
            for name, table in by_concentration.items()
        ]
        # Include both peak names when two quantities would use the exact same file.
        area_names = {_output_key(name): name for name in by_area}
        for name in by_concentration:
            other = area_names.get(_output_key(f"{name}_concentration"))
            if other is not None:
                raise ApiError(
                    f"Statistics filename collision: concentration for {name!r} and "
                    f"area for {other!r} both use {name}_concentration_stats.csv. "
                    "Rename one of the peaks before saving."
                )
        planned += [path for path, _ in stats_files]
        clear = {p for p, table in prism_files.items() if not table["conditions"]}
        self._check_save(planned, overwrite, clear)

        views = self.views()
        included = self.included()
        hits = self.hits(views)
        summary = self.area_summary(hits, views)
        with _writing(out):
            out.mkdir(parents=True, exist_ok=True)
            written: list[str] = []
            with self.styled():
                for d in self.definitions:
                    fig = self.chromatogram_figure(views, d, show_standards)
                    written += figure.save(fig, out, f"{d.name}_chromatogram", formats)
                    fig = self.quant_figure(views, d, show_standards, bar)
                    written += figure.save(fig, out, f"{d.name}_quant", formats)
            wavelength = next(
                (i.wavelength_nm for i in views if i.wavelength_nm is not None), None
            )
            written.append(
                export.write_peaks_csv(
                    str(out / "peaks.csv"),
                    views,
                    hits,
                    included,
                    wavelength,
                    self.definitions,
                    self.purity_of_hits(hits),
                )
            )
            written.append(
                export.write_summary_csv(
                    str(out / "summary.csv"), summary, self.fill_of()[2]
                )
            )
            for path, table in prism_files.items():
                columns, rows = export.build_prism_rows(table)
                written.append(export.write_rows_csv(str(path), columns, rows))
            for c in calibrated:
                with self.styled():
                    written += figure.save(
                        self.calibration_figure(c, annotate),
                        out,
                        f"{c['peak']}_calibration",
                        formats,
                    )
                    written += figure.save(
                        self.concentration_figure(c, bar),
                        out,
                        f"{c['peak']}_concentration",
                        formats,
                    )
                written.append(
                    export.write_calibration_csv(
                        str(out / f"{c['peak']}_calibration.csv"), c
                    )
                )
                written.append(
                    export.write_concentrations_csv(
                        str(out / f"{c['peak']}_concentrations.csv"),
                        c,
                        self.figure_options["below_loq"] == "text",
                    )
                )
                written.append(
                    export.write_concentration_summary_csv(
                        str(out / f"{c['peak']}_concentration_summary.csv"),
                        self.concentration_summary(c),
                        c,
                        self.fill_of(c)[2],
                    )
                )
            for path, table in stats_files:
                written.append(
                    export.write_rows_csv(str(path), table["columns"], table["rows"])
                )
            session_path = out / SESSION_FILE
            payload = self._session_payload(seq_dir, hits, str(out), bar)
            payload["output_sha256"] = {p.name: _digest(p) for p in map(Path, written)}
            session.save(session_path, payload)
            written.append(str(session_path))
        self._saved(seq_dir, out, bar)
        return written

    def _saved(self, seq_dir: str, out: Path, bar: str) -> None:
        self._remember_output_dir(seq_dir, str(out))
        self.error_bar = bar
        # The saved session is the edits on screen now, so there is nothing left to offer
        # and the autosave of changes not saved yet goes.
        self.session_offer = None
        self._offer_data = None
        self.unsaved_changes = 0
        self.last_saved_at = datetime.datetime.now(datetime.timezone.utc).isoformat(
            timespec="seconds"
        )
        self._autosaved = self._change_key(self._autosave_payload())
        self._drop_autosave()
        self.written_dirs.add(_path_key(str(out)))

    def reveal(self, path: object) -> str:
        """Open a folder this run wrote into in Explorer, Finder or the file manager."""
        if not isinstance(path, str) or not path.strip():
            raise ApiError("Name the folder to open.")
        folder = _user_path(path)
        if _path_key(folder) not in self.written_dirs:
            raise ApiError(
                f"{folder} is not a folder chromafig saved into in this run.",
                HTTPStatus.FORBIDDEN,
            )
        if not os.path.isdir(folder):
            raise ApiError(f"{folder} is not there any more; it was moved or deleted.")
        try:
            _open_in_file_manager(folder)
        except OSError as exc:
            raise ApiError(
                f"Could not open {folder} in the file manager ({exc}). Open it by hand."
            ) from exc
        return folder

    def _session_payload(
        self,
        seq_dir: str,
        hits: list[PeakHit],
        output_dir: str,
        error_bar: str,
        inputs: list[dict] | None = None,
    ) -> dict:
        chosen: dict[str, dict] = {}
        for hit in hits:
            if hit.detected and hit.peak is not None:
                chosen.setdefault(hit.injection_id, {})[hit.peak_name] = {
                    # Peak.index counts from 1; the session stores a 0-based ordinal.
                    "ordinal": hit.peak.index - 1,
                    "rt": hit.peak.rt,
                    "area": hit.peak.area,
                }
        return {
            "source_path": seq_dir,
            "condition_source": (
                "legacy" if self._ambiguous_legacy_conditions() else "explicit"
            ),
            "inputs": session.scan_inputs(seq_dir) if inputs is None else inputs,
            "peak_definitions": [
                {"name": d.name, "lo": d.lo, "hi": d.hi} for d in self.definitions
            ],
            "injections": {
                inj_id: {
                    "sample_name": r.sample_name,
                    "condition": r.condition,
                    "role": r.role,
                    "include": r.include,
                    "concentration": r.concentration,
                    "peak_concentrations": dict(r.peak_concentrations),
                    "color": r.color,
                    "chosen_peak": chosen.get(inj_id, {}),
                }
                for inj_id, r in self.edits.items()
            },
            "concentration_unit": self.concentration_unit,
            "concentration_units": dict(self.peak_units),
            "calibration": {
                name: {
                    "model": self.calibrations.get(name, ("linear", "none"))[0],
                    "weight": self.calibrations.get(name, ("linear", "none"))[1],
                    "skip_zero": name not in self.zero_kept,
                    "left_out": sorted(self.left_out.get(name, ())),
                }
                for name in sorted(self.fit_choice_names())
            },
            "figure": {"error_bar": error_bar, **copy.deepcopy(self.figure_options)},
            "style": None,
            "statistics": dict(self.statistics),
            "output_dir": output_dir,
        }

    def _ambiguous_legacy_conditions(self) -> list[str]:
        if self.condition_source != "legacy":
            return []
        return [
            inj.injection_id
            for inj in self.injections
            if (
                inj.description
                and self.edits[inj.injection_id].condition == inj.description
            )
        ]


def default_output_dir(seq_dir: str) -> str:
    """<parent>/chromafig_out/<sequence name>: sequences of one project folder get their
    own subfolder, so their peaks.csv, summary.csv and chromafig.json stay apart."""
    name = os.path.basename(os.path.normpath(seq_dir))
    return os.path.join(
        os.path.dirname(os.path.normpath(seq_dir)), "chromafig_out", name
    )


def autosave_path(seq_dir: str) -> Path:
    """The autosave file of one sequence in the per-user config folder, never next to
    the data: the sequence folder is only read."""
    key = hashlib.sha256(_path_key(seq_dir).encode("utf-8")).hexdigest()[:16]
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(os.path.normpath(seq_dir)))
    return _config_dir() / AUTOSAVE_DIR / f"{name[:40]}_{key}.json"


# Pages the Help menu opens. Only these, so a request cannot make the browser open any URL.
HELP_LINKS = {
    "guide": "https://github.com/gyuminlee-repo/chromafig#readme",
    "releases": "https://github.com/gyuminlee-repo/chromafig/releases/latest",
}


def _open_link(target: object) -> str:
    """Open one of HELP_LINKS in the default browser. The server opens it, so the desktop
    app, whose window cannot leave the app page, opens it in the browser too."""
    url = HELP_LINKS.get(target) if isinstance(target, str) else None
    if url is None:
        raise ApiError(f"target must be one of {', '.join(HELP_LINKS)}.")
    if not _open_url(url):
        raise ApiError(f"No browser could be opened. Open {url} by hand.")
    return url


def _open_url(url: str) -> bool:
    return webbrowser.open(url)


def _open_in_file_manager(folder: str) -> None:
    """Show a folder in Explorer, Finder or the desktop's file manager. Only folders are
    passed in, so nothing is run: Windows opens a folder in Explorer."""
    if os.name == "nt":
        getattr(os, "startfile")(folder)
        return
    command = "open" if sys.platform == "darwin" else "xdg-open"
    subprocess.Popen(
        [command, folder],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def _config_dir() -> Path:
    """Per-user config folder. CHROMAFIG_CONFIG_DIR overrides it (tests use this)."""
    override = os.environ.get("CHROMAFIG_CONFIG_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home()) / "chromafig"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "chromafig"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "chromafig"


def _read_output_dirs() -> dict[str, str]:
    path = _config_dir() / OUTPUT_FOLDERS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        # A broken file only loses the remembered folders; the defaults still work.
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def _write_output_dirs(dirs: dict[str, str]) -> None:
    folder = _config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / OUTPUT_FOLDERS_FILE
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(dirs, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _same_path(a: object, b: str) -> bool:
    return isinstance(a, str) and bool(a) and _path_key(a) == _path_key(b)


def _session_file_at(path: str) -> str | None:
    """path itself if it is a .json file, or the chromafig.json inside a folder that
    holds no .D injections (an output folder)."""
    if os.path.isfile(path) and path.lower().endswith(".json"):
        return path
    inside = os.path.join(path, SESSION_FILE)
    if os.path.isfile(inside) and not _holds_injections(path):
        return inside
    return None


def _read_session(path: str) -> dict:
    try:
        return session.load(path)
    except FileNotFoundError as exc:
        raise ApiError(f"No session file at {path}.") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise ApiError(f"{path} is not a chromafig session file: {exc}") from exc
    except OSError as exc:
        raise ApiError(f"Cannot read {path}: {exc}") from exc


def _offer_conflict(offer: dict, seq_dir: str, ask: str) -> ApiError:
    """The 409 that asks before the autosave on offer is replaced or removed."""
    count = offer["changes"] or offer["edits"]
    plural = "s" if count != 1 else ""
    what = (
        f"{count} change{plural} not saved"
        if offer["changes"]
        else f"{count} edit{plural}"
    )
    return ApiError(
        f"{ask} the autosave of your {what} from {offer['saved_at']}, so they are "
        f"no longer offered when you open {os.path.basename(seq_dir)} again. "
        "Cancel and choose Restore to keep them.",
        HTTPStatus.CONFLICT,
        confirm="discard",
        changes=count,
    )


def _count_edits(
    injections: list[Injection],
    records: dict[str, Edit],
    n_definitions: int,
    n_calibrations: int,
    unit: str,
    n_peak_units: int = 0,
) -> int:
    count = n_definitions + n_calibrations + (1 if unit else 0) + n_peak_units
    for inj in injections:
        r = records.get(inj.injection_id)
        if r is None:
            continue
        count += sum(
            (
                r.sample_name != inj.sample_name,
                r.condition != inj.condition,
                r.role != "sample",
                not r.include,
                r.concentration is not None,
                r.color is not None,
            )
        )
        if isinstance(r.peak_concentrations, dict):
            count += len(r.peak_concentrations)
    return count


def _level_rows(standards: list[dict]) -> list[dict]:
    """One row per standard concentration, lowest first: replicates with an area (n), how
    many the fit uses, mean area, %RSD of the area and mean back-calculated error of the
    used ones. Standards without a level or with Include unticked are not counted."""
    groups: dict[float, list[dict]] = {}
    for s in standards:
        if s["concentration"] is not None and s["reason"] != "excluded":
            groups.setdefault(s["concentration"], []).append(s)
    rows = []
    for conc in sorted(groups):
        group = groups[conc]
        areas = [s["area"] for s in group if s["area"] is not None]
        mean = sum(areas) / len(areas) if areas else None
        rsd = None
        if mean and len(areas) >= 2:
            sd = math.sqrt(sum((a - mean) ** 2 for a in areas) / (len(areas) - 1))
            rsd = 100.0 * sd / mean
        errors = [
            s["error_pct"]
            for s in group
            if s["used"] and s.get("error_pct") is not None
        ]
        rows.append(
            {
                "concentration": conc,
                "n": len(areas),
                "n_used": sum(1 for s in group if s["used"]),
                "mean_area": mean,
                "rsd_pct": rsd,
                "mean_error_pct": sum(errors) / len(errors) if errors else None,
            }
        )
    return rows


def _concentration(value: object) -> float | None:
    """A concentration from JSON: a number of 0 or more, or None for null or ""."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ApiError("concentration must be a number or empty.")
    try:
        number = float(value)
    except OverflowError:
        raise ApiError("concentration is too large.") from None
    if not math.isfinite(number) or number < 0:
        raise ApiError("concentration must be 0 or more.")
    return number + 0.0


def _default_figure_options() -> dict:
    """Figure condition list and width: order and hidden hold conditions, labels and
    colors map a condition to its display name and #rrggbb colour."""
    return {
        "order": [],
        "labels": {},
        "colors": {},
        "hidden": [],
        "show_n": True,
        "size": "180",
        "custom_mm": 85.0,
        "formats": ["svg", "png"],
        "font": "",
        "overlay": "condition",
        # Legend of the <peak>_chromatogram figure: right of the axes, inside them or none.
        "chromatogram_legend": "outside",
        # peak name -> figure kind -> {"x": text, "y": text}; empty text is the default.
        "axis_labels": {},
        # What a not detected injection counts as in means, error bars, points, statistics,
        # summaries and Prism tables: left out, 0, or LOD/2 of a fitted peak.
        "not_detected": "omit",
        # Model, equation and R² written inside the calibration figure.
        "annotate": False,
        # A concentration under the LOD or LOQ: its value with the flag, or the flag text in
        # place of the value in the concentration table and <peak>_concentrations.csv.
        "below_loq": "value",
    }


NOT_DETECTED_CHOICES = ("omit", "zero", "lod_half")
BELOW_LOQ_CHOICES = ("value", "text")


AREA_QUANTITY = "area (mAU·s)"


def _prism_flag_note(measured: list[dict], fit: dict, below_loq_text: bool) -> str:
    """One line on the concentrations a Prism table holds that the numbers do not show:
    how many measured values are under the LOD or LOQ or outside the standard range, and a
    fit marked Check fit. Empty when there is nothing to say."""
    counts = [
        (
            sum(1 for s in measured if s.get("limit") == calibration.BELOW_LOD),
            "below the LOD",
        ),
        (
            sum(1 for s in measured if s.get("limit") == calibration.BELOW_LOQ),
            "below the LOQ",
        ),
        (
            sum(1 for s in measured if s.get("flag") == "above range"),
            "above the top standard",
        ),
        (
            sum(1 for s in measured if s.get("flag") == "below range"),
            "below the lowest standard",
        ),
    ]
    found = [(n, what) for n, what in counts if n]
    parts = []
    if found:
        (n, what), rest = found[0], found[1:]
        said = [f"{n} {'is' if n == 1 else 'are'} {what}"] + [
            f"{m} {w}" for m, w in rest
        ]
        values = "value" if len(measured) == 1 else "values"
        listed = ", ".join(said[:-1]) + (" and " if len(said) > 1 else "") + said[-1]
        parts.append(f"Of the {len(measured)} measured {values} copied, {listed}.")
        if below_loq_text and counts[0][0] + counts[1][0]:
            parts.append("Prism gets the numbers, not the < LOQ text.")
    if fit["status"] == "check":
        r2 = f" (R² {fit['r2']:.3g})" if fit.get("r2") is not None else ""
        first = f": {fit['warnings'][0]}" if fit.get("warnings") else ""
        parts.append(f"The fit is marked Check fit{r2}{first}")
        if not parts[-1].endswith("."):
            parts[-1] += "."
    return " ".join(parts)


def _calibration_notes(payloads: dict[str, dict]) -> list[dict]:
    """Fitted peaks Save writes concentration files for that deserve a look first: a fit
    marked Check fit, and a peak whose standard levels all come from the shared Conc. column
    while another peak has levels of its own (standards meant for that other compound)."""
    own = {
        name: any(s["source"] == "peak" for s in p["standards"])
        for name, p in payloads.items()
    }
    notes = []
    for name, p in payloads.items():
        fit = p["fit"]
        if fit is None:
            continue
        owners = [o for o, has in own.items() if has and o != name]
        shared = not own[name] and bool(owners)
        check = fit["status"] == "check"
        if check or shared:
            notes.append(
                {
                    "peak": name,
                    "check": check,
                    "r2": fit["r2"],
                    "warning": fit["warnings"][0] if fit["warnings"] else "",
                    "shared": shared,
                    "owners": owners,
                }
            )
    return notes


def _concentration_quantity(payload: dict) -> str:
    return f"concentration ({payload['unit']})" if payload["unit"] else "concentration"


def _default_statistics() -> dict:
    """Off by default. reference empty means the first condition in figure order."""
    return {
        "enabled": False,
        "test": "welch",
        "comparison": "reference",
        "reference": "",
        "marks": "stars",
        "show_ns": False,
    }


def _statistics_edits(options: dict) -> int:
    """1 when the statistics options differ from the defaults; missing keys count 0."""
    default = _default_statistics()
    return int(any(options.get(k, v) != v for k, v in default.items()))


def _figure_option_edits(options: dict) -> int:
    """Figure options that differ from the defaults; keys a saved session lacks count 0."""
    default = _default_figure_options()
    count = sum(len(options.get(k) or ()) for k in ("labels", "colors", "hidden"))
    typed = options.get("axis_labels") or {}
    count += sum(
        1
        for kinds in typed.values()
        for axes in kinds.values()
        for text in axes.values()
        if text
    )
    return count + sum(
        1
        for k in (
            "order",
            "show_n",
            "size",
            "formats",
            "font",
            "overlay",
            "chromatogram_legend",
            "not_detected",
            "annotate",
            "below_loq",
        )
        if options.get(k, default[k]) != default[k]
    )


def _width_mm(value: object, what: str) -> float:
    width = _number(value, "width")
    if not figure.MIN_WIDTH_MM <= width <= figure.MAX_WIDTH_MM:
        raise ApiError(
            f"{what} must be {figure.MIN_WIDTH_MM:g} to "
            f"{figure.MAX_WIDTH_MM:g} mm, got {width:g}."
        )
    return width


def _axis_labels(value: object) -> dict:
    """{peak: {kind: {x, y}}} with every text checked; empty texts are dropped."""
    if not isinstance(value, dict):
        raise ApiError("axis_labels must be an object of peak name to figure kind.")
    out: dict = {}
    for peak_name, kinds in value.items():
        if not isinstance(kinds, dict):
            raise ApiError(f"axis_labels of {peak_name} must be an object.")
        for kind, axes in kinds.items():
            if kind not in figure.AXIS_KINDS:
                raise ApiError(
                    f"axis_labels kind must be one of {', '.join(figure.AXIS_KINDS)}."
                )
            if not isinstance(axes, dict) or set(axes) - {"x", "y"}:
                raise ApiError(f"axis_labels of {peak_name} {kind} must hold x and y.")
            for axis, text in axes.items():
                if text is None or text == "":
                    continue
                if not isinstance(text, str):
                    raise ApiError(f"The {axis} axis label of {kind} must be text.")
                text = text.strip()
                if len(text) > MAX_AXIS_LABEL_CHARS:
                    raise ApiError(
                        f"The {axis} axis label of {kind} is longer than "
                        f"{MAX_AXIS_LABEL_CHARS} characters."
                    )
                _check_mathtext(text, f"The {axis} axis label of {kind}")
                if text:
                    out.setdefault(peak_name, {}).setdefault(kind, {})[axis] = text
    return out


def _check_mathtext(text: str, what: str) -> None:
    """matplotlib reads text between two $ as math, for subscripts such as A$_{280}$;
    a broken expression would fail every figure later, so it is refused here."""
    if text.count("$") - text.count(r"\$") < 2:
        return
    from matplotlib.mathtext import MathTextParser

    try:
        MathTextParser("path").parse(text)
    except ValueError as exc:
        raise ApiError(
            f"{what} has a $...$ part matplotlib cannot read ({exc}). Remove the $ "
            r"signs, or write \$ for a dollar sign."
        ) from exc


def _content_key(parts: list) -> str:
    """Short hash of what a saved view draws, so two different views never share a file name."""
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:_VIEW_KEY_CHARS]


def _spectrum_parts(item: dict, spec: dict) -> dict | None:
    """What a saved spectrum's legend is made of: the injection name the page shows, the
    purity role, the time and what was subtracted. None when the page sent no name."""
    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    role = item.get("role")
    ref = spec["ref"]
    return {
        "name": name.strip(),
        "what": " ".join(
            p
            for p in (role if isinstance(role, str) else "", f"{spec['t']:.3f} min")
            if p
        ),
        "ref": ref["text"]
        if ref
        else (f"raw: {spec['ref_note']}" if spec["ref_note"] else ""),
    }


def _spectra_legend(
    parts: Sequence[dict | None], labels: list[str]
) -> tuple[list[str], str | None]:
    """Legend entries and title of saved spectra: what all spectra share (the injection,
    the subtracted baseline) is said once in the title and each entry keeps the rest,
    such as 'up 4.292 min', so a narrow figure does not spend its width on repeats.
    Spectra without parts keep their full label and the figure gets no title."""
    if not parts or any(p is None for p in parts):
        return labels, None
    shared = {
        key: all(p[key] == parts[0][key] for p in parts)  # type: ignore[index]
        for key in ("name", "ref")
    }
    entries = []
    for p in parts:
        assert p is not None
        text = p["what"] if shared["name"] else f"{p['name']} {p['what']}"
        if not shared["ref"] and p["ref"]:
            text = f"{text}, {p['ref']}"
        entries.append(text)
    first = parts[0]
    assert first is not None
    title = ", ".join(
        t
        for t in (
            first["name"] if shared["name"] else "",
            first["ref"] if shared["ref"] else "",
        )
        if t
    )
    return entries, title or None


def _view_stem(name: object, default: str) -> str:
    """File name stem of a saved view: the name the user typed, made portable, else default."""
    if name is None or name == "":
        return default
    if not isinstance(name, str):
        raise ApiError("name must be text.")
    stem = _BAD_NAME_CHARS.sub("_", name.strip()).strip(" .")
    if not stem:
        raise ApiError("The file name has no usable characters.")
    if len(stem) > 120:
        raise ApiError("The file name is longer than 120 characters.")
    return stem


def _condition_list(value: object, name: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError(f"{name} must be a list of conditions.")
    return list(dict.fromkeys(value))


def _condition_map(value: object, name: str) -> dict[str, str]:
    """A condition to text map; null values become empty text."""
    if not isinstance(value, dict) or not all(
        isinstance(v, str) or v is None for v in value.values()
    ):
        raise ApiError(f"{name} must map each condition to text.")
    return {str(k): (v or "").strip() for k, v in value.items()}


def _flag(value: str) -> bool:
    """Query-string switch: 1, true, yes or on."""
    return value.strip().lower() in ("1", "true", "yes", "on")


def _map_text(value: object) -> str:
    """A sample map preview cell: empty for no value, yes/no for include, 2.5 for 2.5."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _map_level(levels: dict, peak: str) -> str:
    """One peak's own level in the preview: empty when it uses Conc., '-' for no level."""
    if peak not in levels:
        return ""
    value = levels[peak]
    return samplemap.NO_LEVEL if value is None else _map_text(float(value))


def _written(files: list[str]) -> dict:
    """Reply of a save: the files and the folder that holds them, for Open folder."""
    return {"files": files, "folder": os.path.dirname(files[0]) if files else None}


def _output_key(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


_SAVE_SUFFIXES = (
    "_prism.csv", "_stats.csv", "_calibration.csv", "_concentrations.csv",
    "_concentration_summary.csv",
    *(f"_{kind}.{ext}" for kind in (*FIGURE_KINDS, *CALIBRATED_KINDS)
      for ext in figure.FORMATS),
)


def _save_output(key: str) -> bool:
    return key in ("peaks.csv", "summary.csv", SESSION_FILE + ".tmp") or key.endswith(
        _SAVE_SUFFIXES
    )


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _check_overwrite(planned: list[Path], out: Path, overwrite: bool) -> None:
    existing = [str(p) for p in planned if p.exists()]
    if existing and not overwrite:
        raise ApiError(
            f"{len(existing)} file(s) already exist in {out}. Confirm to overwrite them.",
            HTTPStatus.CONFLICT,
            existing=existing,
        )


@contextlib.contextmanager
def _writing(out: Path):
    """Turn write failures into messages that name the folder."""
    try:
        yield
    except PermissionError as exc:
        raise ApiError(
            f"Cannot write to {exc.filename or out}: permission denied. "
            "Pick another output folder."
        ) from exc
    except OSError as exc:
        raise ApiError(f"Cannot write to {out}: {exc}") from exc


def _has_uv(seq_dir: str, injection_id: str) -> bool:
    names = os.listdir(os.path.join(seq_dir, injection_id))
    return any(name.lower().endswith(".uv") for name in names)


def _acq_bandwidth(seq_dir: str, injections: list[Injection]) -> float | None:
    """Signal A bandwidth (nm) from the first acq.txt that states one."""
    for inj in injections:
        path = os.path.join(seq_dir, inj.injection_id, "acq.txt")
        if os.path.isfile(path):
            signal = reader.acq_signal(path)
            if signal is not None:
                return signal[1]
    return None


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ApiError(f"{name} must be a number, got {value!r}.")
    try:
        number = float(value)
    except ValueError as exc:
        raise ApiError(f"{name} must be a number, got {value!r}.") from exc
    if not math.isfinite(number):
        raise ApiError(f"{name} must be a finite number, got {value!r}.")
    return number


def _range(value: object, name: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ApiError(f"{name} must be [low, high].")
    lo, hi = _number(value[0], name), _number(value[1], name)
    if hi <= lo:
        raise ApiError(f"{name} must have high > low, got [{lo:g}, {hi:g}].")
    return lo, hi


_HEX_COLOR = re.compile(r"#[0-9a-fA-F]{6}")


def _hex_color(value: object) -> str:
    if not isinstance(value, str) or not _HEX_COLOR.fullmatch(value):
        raise ApiError(f"Colours must be written as #rrggbb, got {value!r}.")
    return value.lower()


def _color_list(value: object, count: int) -> list[str] | None:
    """Colours for count series in order, or None when the request sends none."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != count:
        raise ApiError(
            f"colors must be a list of {count} #rrggbb values, one per trace."
        )
    return [_hex_color(v) for v in value]


def _id_list(value: object) -> list[str]:
    """Injection ids from a list or a comma separated string, duplicates dropped."""
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ApiError("ids must be a list of injection ids.")
    return list(dict.fromkeys(v.strip() for v in value if v.strip()))


def _user_path(path: str) -> str:
    """화면에서 들어온 경로. Windows 탐색기에서 복사하면 붙는 따옴표를 떼고 ~ 를 풀어 절대 경로로 바꾼다."""
    return os.path.abspath(os.path.expanduser(path.strip().strip('"')))


# Folders Windows keeps at a drive root that a user cannot open or never needs.
_SYSTEM_FOLDERS = frozenset(
    n.lower()
    for n in (
        "System Volume Information",
        "Config.Msi",
        "Recovery",
        "Documents and Settings",
        "MSOCache",
    )
)
# FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM; st_file_attributes exists on Windows only.
_HIDDEN_ATTRIBUTES = 0x2 | 0x4
# WSL's own mounts under /mnt, which hold no user data.
_WSL_INTERNAL = frozenset({"wsl", "wslg"})


def _listed_folder(entry: os.DirEntry) -> bool:
    """False for dot folders, $RECYCLE.BIN and other $ folders, Windows system folders
    and, on Windows, folders with the hidden or system attribute."""
    name = entry.name
    if name.startswith((".", "$")) or name.lower() in _SYSTEM_FOLDERS:
        return False
    try:
        attributes = getattr(entry.stat(), "st_file_attributes", 0)
    except OSError:
        return True
    return not attributes & _HIDDEN_ATTRIBUTES


def _volume_bases() -> list[str]:
    """macOS 외장 볼륨, WSL 의 Windows 드라이브(/mnt/c), Linux 이동식 디스크가 놓이는 폴더."""
    home = os.path.expanduser("~")
    return [
        "/Volumes",
        "/mnt",
        "/media",
        os.path.join("/media", os.path.basename(home)),
    ]


def _volume(base: str, entry: os.DirEntry) -> dict | None:
    """One mounted volume: /mnt/c is labelled 'C: (/mnt/c)'. An empty folder with nothing
    mounted on it is a drive WSL or Linux does not see now, so it is marked not connected."""
    in_mnt = os.path.basename(base) == "mnt"
    if in_mnt and entry.name.lower() in _WSL_INTERNAL:
        return None
    path = entry.path
    is_letter = in_mnt and len(entry.name) == 1 and entry.name.isalpha()
    label = f"{entry.name.upper()}: ({path})" if is_letter else path
    connected = os.path.ismount(path)
    if not connected:
        try:
            with os.scandir(path) as it:
                connected = next(it, None) is not None
        except OSError:
            connected = False
    return {
        "name": label if connected else f"{label}, not connected",
        "path": path,
        "label": label,
        "drive": True,
        "connected": connected,
    }


def _roots() -> list[dict]:
    """The drive menu: name and path of each place in _places()."""
    return [{"name": p["name"], "path": p["path"]} for p in _places()]


def _places() -> list[dict]:
    """탐색기에서 고를 시작점. Windows 는 드라이브, 그 밖에는 홈, / 와 마운트된 볼륨.

    폴더를 위로만 따라가면 C:\\ 에서 D:\\ 로 건너갈 수 없어서 따로 준다. 항목마다
    label(문구에 쓸 이름), drive(여기서 Up 을 멈춘다), connected(False 면 연결 안 됨)를 더한다.
    """
    if os.name == "nt":
        listdrives = getattr(os, "listdrives", None)
        drives = (
            listdrives()
            if listdrives
            else [
                f"{c}:\\"
                for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                if os.path.exists(f"{c}:\\")
            ]
        )
        return [
            {"name": d.rstrip("\\"), "path": d, "label": d.rstrip("\\"), "drive": True}
            for d in drives
        ]
    home = os.path.expanduser("~")
    roots = [
        {"name": "Home", "path": home, "label": "Home", "drive": False},
        {"name": "/", "path": "/", "label": "/", "drive": True},
    ]
    # 없거나 못 읽는 기준 폴더는 목록에 넣지 않는다.
    for base in _volume_bases():
        if not (os.path.isdir(base) and os.access(base, os.R_OK | os.X_OK)):
            continue
        with os.scandir(base) as it:
            found = sorted(
                (e for e in it if e.is_dir() and not e.name.startswith(".")),
                key=lambda e: e.path,
            )
        known = {r["path"] for r in roots}
        for entry in found:
            volume = _volume(base, entry)
            if volume and volume["path"] not in known:
                roots.append(volume)
    return roots


def _sequence_details(folder: str) -> dict | None:
    """Injection count, AIA export and date of a sequence folder; None if it holds no .D.

    The date is the newest .D folder's modification day, which follows the last run.
    """
    count, aia, newest = 0, False, None
    try:
        with os.scandir(folder) as it:
            for e in it:
                name = e.name.upper()
                if not (name.endswith(".D") or name.endswith(".AIA")) or not e.is_dir():
                    continue
                if name.endswith(".AIA"):
                    aia = True
                    continue
                count += 1
                with contextlib.suppress(OSError):
                    mtime = e.stat().st_mtime
                    newest = mtime if newest is None else max(newest, mtime)
    except OSError:
        return None
    if count == 0:
        return None
    return {
        "injections": count,
        "aia": aia,
        "date": (
            datetime.datetime.fromtimestamp(newest).date().isoformat()
            if newest is not None
            else None
        ),
    }


def _wavelengths(value: object) -> list[float]:
    """Extract wavelengths from a number, a list or text like '220, 280'; duplicates dropped."""
    if value is None:
        value = []
    elif isinstance(value, str):
        value = [v for v in re.split(r"[,;\s]+", value.strip()) if v]
    elif not isinstance(value, list):
        value = [value]
    centers = list(dict.fromkeys(_number(v, "center") for v in value))
    if not centers:
        raise ApiError("center needs at least one wavelength in nm.")
    if len(centers) > MAX_WAVELENGTHS:
        raise ApiError(
            f"center takes at most {MAX_WAVELENGTHS} wavelengths, got {len(centers)}."
        )
    return centers


def _peak_by_index(inj: Injection, index: object) -> Peak | None:
    try:
        wanted = int(str(index))
    except ValueError as exc:
        raise ApiError("index must be a whole number (the peak index).") from exc
    return next((p for p in inj.peaks if p.index == wanted), None)


def _peak_holding(inj: Injection, t: float, index: object = None) -> Peak | None:
    """The peak with that index, else the ChemStation peak whose start-end holds t,
    the one with the nearest apex when two touch."""
    if index not in (None, ""):
        return _peak_by_index(inj, index)
    holding = [p for p in inj.peaks if p.start <= t <= p.end]
    return min(holding, key=lambda p: abs(p.rt - t)) if holding else None


def _holds_injections(folder: str) -> bool:
    try:
        with os.scandir(folder) as it:
            return any(e.name.upper().endswith(".D") and e.is_dir() for e in it)
    except OSError:
        return False


def _finite(value: object) -> object:
    """JSON has no NaN; non-finite floats go out as null."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _json_safe(value: object) -> object:
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _floats(values) -> list[float | None]:
    return [v if math.isfinite(v) else None for v in map(float, values)]


def _array(values: list[float | None]) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in values], dtype=float)


def _hit_json(hit: PeakHit) -> dict:
    p = hit.peak if hit.detected else None
    return {
        "detected": hit.detected,
        "n_candidates": hit.n_candidates,
        "missing_reason": hit.missing_reason,
        "rt": p.rt if p else None,
        "area": p.area if p else None,
    }


class _styled:
    def __init__(self, font: str = "") -> None:
        self._font = font

    def __enter__(self):
        _RENDER_LOCK.acquire()
        self._rc = matplotlib.rc_context()
        self._rc.__enter__()
        try:
            figure.apply_style(font=self._font)
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        try:
            self._rc.__exit__(*exc)
        finally:
            _RENDER_LOCK.release()
        return False


def render_svg(
    state: AppState,
    kind: str,
    peak_name: str,
    show_standards: bool = False,
    annotate: bool = False,
    error_bar: object = None,
) -> bytes:
    with state.lock, state.styled():
        fig = state.build_figure(kind, peak_name, show_standards, annotate, error_bar)
        buf = io.BytesIO()
        # The page shows the fit note of a narrow figure under the preview.
        note = figure.fit_note(fig)
        with matplotlib.rc_context(figure.save_rc(fig)):
            fig.savefig(
                buf, format="svg", metadata={"Description": note} if note else None
            )
    return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    server_version = "chromafig"

    def log_message(self, format, *args):  # noqa: A002 - signature from base class
        pass

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY_BYTES:
            raise ApiError(
                "Request body is too large.", HTTPStatus.REQUEST_ENTITY_TOO_LARGE
            )
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(f"Request body is not valid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ApiError("Request body must be a JSON object.")
        return data

    def _guard(self, method: str) -> None:
        """Refuse requests that a page from another site could make.

        The Host check blocks DNS rebinding. For POST the Origin check and the
        JSON-only body make a cross-site form or fetch fail before any write.
        """
        assert isinstance(self.server, ChromafigServer)
        port = self.server.server_address[1]
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "") not in hosts:
            raise ApiError(
                "Open this app at 127.0.0.1 or localhost.", HTTPStatus.FORBIDDEN
            )
        if method != "POST":
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin not in {f"http://{h}" for h in hosts}:
            raise ApiError(f"Request from {origin} refused.", HTTPStatus.FORBIDDEN)
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise ApiError(
                "POST bodies must be sent as application/json.",
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
            )

    def _dispatch(self, method: str) -> None:
        url = urlparse(self.path)
        route = (method, url.path)
        assert isinstance(self.server, ChromafigServer)
        state = self.server.state
        started = False
        try:
            self._guard(method)
            api_post = method == "POST" and url.path.startswith("/api/")
            body = self._body() if api_post else {}
            # A preconnected client may finish sending its request after drain starts.
            started = self.server.begin_dispatch()
            if not started:
                self.close_connection = True
                raise ApiError("Server is stopping.", HTTPStatus.SERVICE_UNAVAILABLE)
            if method == "GET" and url.path in STATIC_FILES:
                name, ctype = STATIC_FILES[url.path]
                self._send(HTTPStatus.OK, (STATIC_DIR / name).read_bytes(), ctype)
                return
            if route == ("GET", "/api/figure"):
                query = parse_qs(url.query)
                kind = query.get("kind", [""])[0]
                peak = query.get("peak", [""])[0]
                svg = render_svg(
                    state,
                    kind,
                    peak,
                    _flag(query.get("show_standards", [""])[0]),
                    _flag(query.get("annotate", [""])[0]),
                    query.get("error", [""])[0],
                )
                self._send(HTTPStatus.OK, svg, "image/svg+xml")
                return
            if route == ("GET", "/api/calibration"):
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                with state.lock:
                    payload = state.calibration_of(query.get("peak", ""))
                self._json(HTTPStatus.OK, payload)
                return
            if route == ("GET", "/api/browse"):
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                with state.lock:
                    payload = state.browse(query.get("path", ""))
                self._json(HTTPStatus.OK, payload)
                return
            if route == ("GET", "/api/injections"):
                with state.lock:
                    self._json(HTTPStatus.OK, state.snapshot())
                return
            if route == ("GET", "/api/results"):
                with state.lock:
                    self._json(HTTPStatus.OK, state.results())
                return
            if method == "GET" and url.path in (
                "/api/signal",
                "/api/peaks-of",
                "/api/spectrum",
                "/api/purity",
                "/api/purity-all",
            ):
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                with state.lock:
                    if url.path == "/api/signal":
                        payload = {
                            "series": state.signal_series(
                                _id_list(query.get("ids", "")),
                                query.get("source", "aia"),
                                query.get("center"),
                                query.get("bw"),
                                query.get("label", "condition"),
                            )
                        }
                    elif url.path == "/api/peaks-of":
                        payload = state.peaks_of(query.get("id"))
                    elif url.path == "/api/spectrum":
                        payload = state.spectrum(
                            query.get("id"),
                            query.get("t"),
                            query.get("ref"),
                            query.get("index"),
                        )
                    elif url.path == "/api/purity-all":
                        payload = state.purity_all(query.get("id"))
                    else:
                        payload = state.purity(query.get("id"), query.get("index"))
                self._json(HTTPStatus.OK, payload)
                return
            if api_post:
                with state.lock:
                    state.revision += 1
                    held = (
                        state.hold_offer(body.pop("discard", False) is True)
                        if url.path in CHANGE_PATHS
                        else None
                    )
                    if url.path == "/api/open":
                        state.open(
                            body.get("path"),
                            body.get("discard") is True,
                            bool(body.get("session")),
                        )
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/restore":
                        state.restore(body.get("path"), body.get("discard") is True)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/edit":
                        before = state.copy_edits()
                        if "edits" in body:
                            state.edit_many(body.get("edits"))
                            state.remember("Edit of several cells", before)
                        else:
                            state.edit(
                                body.get("injection_id"),
                                body.get("field"),
                                body.get("value"),
                            )
                            label = FIELD_LABELS.get(str(body.get("field")), "Edit")
                            state.remember(
                                f"{label} of {body.get('injection_id')}", before
                            )
                        state.note_change(held)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/undo":
                        undone = state.undo()
                        state.note_change(held)
                        self._json(
                            HTTPStatus.OK,
                            {"undone": undone, "snapshot": state.snapshot()},
                        )
                    elif url.path == "/api/peaks":
                        state.set_definitions(body.get("definitions"))
                        state.note_change(held)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/calibration":
                        payload = state.calibration_of(
                            body.get("peak"),
                            body.get("model"),
                            body.get("weight"),
                            body.get("skip_zero"),
                            body.get("use_in_fit"),
                        )
                        state.note_change(held)
                        self._json(HTTPStatus.OK, payload)
                    elif url.path == "/api/figure-options":
                        state.set_figure_options(body)
                        state.note_change(held)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/statistics":
                        state.set_statistics(body)
                        state.note_change(held)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/unit":
                        state.set_unit(body.get("unit"), body.get("peak"))
                        state.note_change(held)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/levels":
                        before = state.copy_edits()
                        state.set_peak_levels(body.get("peak"), body.get("levels"))
                        state.remember(f"Levels of {body.get('peak')}", before)
                        state.note_change(held)
                        self._json(HTTPStatus.OK, state.snapshot())
                    elif url.path == "/api/map-preview":
                        self._json(HTTPStatus.OK, state.map_preview(body.get("text")))
                    elif url.path == "/api/map-check":
                        self._json(
                            HTTPStatus.OK,
                            state.map_check(body.get("text"), body.get("mapping")),
                        )
                    elif url.path == "/api/map-apply":
                        before = state.copy_edits()
                        report = state.map_apply(
                            body.get("text"),
                            body.get("mapping"),
                            body.get("anyway") is True,
                        )
                        state.remember("Sample map", before)
                        state.note_change(held)
                        self._json(
                            HTTPStatus.OK,
                            {"report": report, "snapshot": state.snapshot()},
                        )
                    elif url.path == "/api/window-export":
                        self._json(HTTPStatus.OK, _written([state.window_export(body)]))
                    elif url.path == "/api/map-export":
                        path = state.map_export(
                            body.get("output_dir"), body.get("overwrite") is True
                        )
                        self._json(HTTPStatus.OK, {"files": [path]})
                    elif url.path == "/api/save":
                        withheld: dict[str, str] = {}
                        files = state.save(
                            body.get("output_dir"),
                            body.get("overwrite") is True,
                            bool(body.get("show_standards")),
                            bool(body.get("annotate")),
                            body.get("error_bar"),
                            body.get("discard") is True,
                            withheld=withheld if body.get("protect_prism") is True else None,
                        )
                        notes = state.prism_file_notes(files)
                        for name in withheld:
                            for path in files:
                                if os.path.basename(path) == f"{name}_concentration_prism.csv":
                                    notes.pop(path, None)
                        self._json(
                            HTTPStatus.OK,
                            _written(files) | {"notes": notes, "withheld": withheld},
                        )
                    elif url.path == "/api/view-figure":
                        self._json(HTTPStatus.OK, _written(state.view_figure(body)))
                    elif url.path == "/api/purity-defined":
                        self._json(HTTPStatus.OK, state.purity_defined())
                    elif url.path == "/api/spectra-figure":
                        self._json(HTTPStatus.OK, _written(state.spectra_figure(body)))
                    elif url.path == "/api/reveal":
                        # The server binds to loopback; a request from elsewhere is refused.
                        if self.client_address[0] not in ("127.0.0.1", "::1"):
                            raise ApiError(
                                "Open folder works from this computer only.",
                                HTTPStatus.FORBIDDEN,
                            )
                        folder = state.reveal(body.get("path"))
                        self._json(HTTPStatus.OK, {"opened": folder})
                    elif url.path == "/api/open-link":
                        if self.client_address[0] not in ("127.0.0.1", "::1"):
                            raise ApiError(
                                "Help links open from this computer only.",
                                HTTPStatus.FORBIDDEN,
                            )
                        self._json(
                            HTTPStatus.OK, {"opened": _open_link(body.get("target"))}
                        )
                    else:
                        raise ApiError(
                            f"Unknown endpoint {url.path}", HTTPStatus.NOT_FOUND
                        )
                return
            raise ApiError(f"Not found: {url.path}", HTTPStatus.NOT_FOUND)
        except ApiError as exc:
            self._json(exc.status, {"error": str(exc), **exc.extra})
        except Exception as exc:
            self._json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Unexpected error: {type(exc).__name__}: {exc}"},
            )
        finally:
            if started:
                self.server.end_dispatch()

    def do_GET(self):  # noqa: N802 - name fixed by BaseHTTPRequestHandler
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")


class ChromafigServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0) -> None:
        super().__init__((HOST, port), Handler)
        self.state = AppState()
        self._running = 0
        self._draining = False
        self._running_changed = threading.Condition()

    def begin_dispatch(self) -> bool:
        with self._running_changed:
            if self._draining:
                return False
            self._running += 1
            return True

    def end_dispatch(self) -> None:
        with self._running_changed:
            self._running -= 1
            self._running_changed.notify_all()

    def drain(self, timeout: float) -> int:
        """Wait up to timeout seconds for the requests in progress (an export writing
        its files) to finish; return how many are still running."""
        with self._running_changed:
            self._draining = True
            self._running_changed.wait_for(lambda: self._running == 0, timeout)
            return self._running

    def open_initial(self, path: str) -> None:
        """Open the sequence given on the command line; a failure is kept as text and
        shown by the page instead of stopping the server."""
        try:
            self.state.open(path)
        except ApiError as exc:
            self.state.error = str(exc)

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}/"


def create_server(port: int = 0, initial_path: str | None = None) -> ChromafigServer:
    """Bind to 127.0.0.1. port=0 lets the OS pick a free port.

    If initial_path is given it is opened now (see ChromafigServer.open_initial).
    """
    server = ChromafigServer(port)
    if initial_path:
        server.open_initial(initial_path)
    return server
