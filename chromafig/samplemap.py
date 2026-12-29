"""시료 대응표 CSV 를 시퀀스의 주입에 맞춰 이름표를 한 번에 바꾼다.

ChemStation 시퀀스 표의 이름이 실제 시료와 어긋났을 때 쓴다. 원본 .D 는 건드리지 않고
편집 값만 바꾼다. 대응표는 한 행이 주입 하나이고 주입을 가리키는 열(key)이 있어야 한다.
key 값은 .D 이름(확장자 생략 가능), 시퀀스 번호(.D 이름 앞 숫자), 바이알, 시퀀스 표의 원래
시료 이름 순으로 맞춘다. 대소문자는 가리지 않고 둘 이상에 맞으면 거부한다.
"""

from __future__ import annotations

import csv
import io
import math
import re

ROLES = ("sample", "standard", "blank")
ROLE_ALIASES = {
    "sample": "sample",
    "standard": "standard",
    "std": "standard",
    "blank": "blank",
    "blk": "blank",
}
TRUE_TEXT = {"true", "yes", "y", "1", "include", "included"}
FALSE_TEXT = {"false", "no", "n", "0", "exclude", "excluded"}
SINGLE_FIELDS = ("role", "concentration", "include")
JOINED_FIELDS = ("sample_name", "condition")

# 피크 하나의 농도 열은 "concentration:<피크 이름>" 이다. 혼합 표준처럼 피크마다 수준이 다를 때 쓴다.
# 빈 칸은 그 피크의 값을 지워 concentration 열 값을 쓰게 하고 "-" 는 그 피크의 농도가 없다는 뜻이다.
PEAK_PREFIX = "concentration:"
NO_LEVEL = "-"

_LEADING_NUMBER = re.compile(r"^([0-9]+)")
_DIGITS = re.compile(r"[0-9]+")
# 표준 농도 열 이름(std_uM, std_mM, std_conc). std_dev 같은 통계 열은 고르지 않는다.
_STD_CONC = re.compile(r"^std_(conc|[a-zµμ]?m)$", re.IGNORECASE)
_KEY_NAMES = (
    "injection_id",
    "injection",
    "data_file",
    "seq",
    "inj",
    "vial",
    "sample_name",
    "name",
)
_GUESSES = {
    "sample_name": ("sample_name", "label", "name", "sample"),
    "condition": ("condition", "group"),
    "role": ("role", "kind", "type", "sample_type"),
    "concentration": ("concentration", "conc", "amount"),
    "include": ("include",),
}


EXPORT_COLUMNS = (
    "seq",
    "injection_id",
    "vial",
    "sample_name",
    "condition",
    "role",
    "concentration",
    "include",
)


def _level_text(value: float | None) -> str:
    return NO_LEVEL if value is None else repr(float(value))


def export_csv(rows: list[dict], peaks: list[str] | tuple[str, ...] = ()) -> str:
    """현재 표를 대응표 CSV 글로 낸다. 다시 가져오면 같은 표가 된다.

    rows 는 EXPORT_COLUMNS 를 키로 갖고 peak_concentrations(피크별 농도) 를 가질 수 있다.
    peaks 마다 concentration:<피크> 열을 덧붙인다. 앞에 UTF-8 BOM 을 붙여 Excel 이 한글과 µ 를
    깨지 않고 연다.
    """
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([*EXPORT_COLUMNS, *(PEAK_PREFIX + p for p in peaks)])
    for row in rows:
        conc = row["concentration"]
        own = row.get("peak_concentrations") or {}
        writer.writerow(
            [
                row["seq"],
                row["injection_id"],
                row["vial"],
                row["sample_name"],
                row["condition"],
                row["role"],
                "" if conc is None else repr(float(conc)),
                "true" if row["include"] else "false",
                *(_level_text(own[p]) if p in own else "" for p in peaks),
            ]
        )
    return "\ufeff" + buf.getvalue()


class MapError(ValueError):
    """대응표를 적용할 수 없을 때. 메시지는 사용자에게 그대로 보인다."""


def read_table(text: str) -> tuple[list[str], list[dict[str, str]]]:
    """CSV 글을 (열 이름, 행 목록)으로 읽는다. 빈 행은 버린다.

    헤더에 쉼표가 없고 세미콜론이나 탭이 있으면 그것을 구분자로 쓴다. 유럽식 소수점 설정의 Excel 은
    세미콜론으로 저장한다.
    """
    if "\ufffd" in text:
        raise MapError(
            "The file has characters that could not be read. "
            "Save it again as 'CSV UTF-8' and import that file."
        )
    text = text.lstrip("\ufeff")
    header = text.split("\n", 1)[0]
    delimiter = ","
    if "," not in header:
        delimiter = next((d for d in (";", "\t") if d in header), ",")
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    if not reader.fieldnames:
        raise MapError("The file has no header row.")
    columns = [c.strip() for c in reader.fieldnames]
    if "" in columns:
        raise MapError("Every column needs a name in the header row.")
    repeated = sorted({c for c in columns if columns.count(c) > 1})
    if repeated:
        raise MapError(f"Column names are repeated: {', '.join(repeated)}.")
    rows = []
    for raw in reader:
        if None in raw:
            raise MapError(
                f"Row {reader.line_num} has more cells than the header has columns."
            )
        row = {k.strip(): (v or "").strip() for k, v in raw.items()}
        if any(row.values()):
            rows.append(row)
    if not rows:
        raise MapError("The file has a header row but no data rows.")
    return columns, rows


def guess_mapping(columns: list[str]) -> dict:
    """열 이름으로 key 와 각 대상 칸의 기본 선택을 고른다. 못 고르면 비워 둔다."""
    lower = {c.lower(): c for c in columns}

    def first(names: tuple[str, ...]) -> str | None:
        return next((lower[n] for n in names if n in lower), None)

    key = first(_KEY_NAMES)
    mapping: dict = {"key": key}
    for field, names in _GUESSES.items():
        # key 열은 주입을 가리키는 데 쓰므로 복사 대상으로 다시 고르지 않는다.
        found = first(tuple(n for n in names if key is None or n != key.lower()))
        if field in JOINED_FIELDS:
            mapping[field] = [found] if found else []
        else:
            mapping[field] = found
    if mapping["concentration"] is None:
        # 표준 농도를 std_<unit> 형식으로 적은 열을 농도로 추정한다.
        mapping["concentration"] = next(
            (c for c in columns if _STD_CONC.match(c)), None
        )
    return mapping


def _match(
    value: str, ids: list[str], vials: dict[str, str], names: dict[str, str]
) -> list[str]:
    folded = value.lower()
    exact = [i for i in ids if folded in (i.lower(), i.lower().removesuffix(".d"))]
    if exact:
        return exact
    if _DIGITS.fullmatch(value):
        number = int(value)
        by_number = []
        for i in ids:
            m = _LEADING_NUMBER.match(i)
            if m and int(m.group(1)) == number:
                by_number.append(i)
        if by_number:
            return by_number
    by_vial = [i for i in ids if vials.get(i, "").lower() == folded]
    if by_vial:
        return by_vial
    return [i for i in ids if names.get(i, "").strip().lower() == folded]


def _number(text: str, where: str) -> float | None:
    if text == "":
        return None
    try:
        value = float(text)
    except ValueError:
        raise MapError(f"{where}: concentration {text!r} is not a number.") from None
    if not math.isfinite(value) or value < 0:
        raise MapError(f"{where}: concentration must be 0 or more, got {text!r}.")
    return value + 0.0


def _include(text: str, where: str) -> bool | None:
    folded = text.lower()
    if folded == "":
        return None
    if folded in TRUE_TEXT:
        return True
    if folded in FALSE_TEXT:
        return False
    raise MapError(f"{where}: include {text!r} is not yes/no or true/false.")


def peak_columns(
    columns: list[str], peaks: list[str]
) -> tuple[dict[str, str], list[str]]:
    """concentration:<피크> 열 중 정의된 피크의 열({피크: 열})과 정의에 없는 피크의 열 목록."""
    found: dict[str, str] = {}
    unknown: list[str] = []
    for col in columns:
        if not col.lower().startswith(PEAK_PREFIX):
            continue
        peak = col[len(PEAK_PREFIX) :].strip()
        if peak in peaks:
            found[peak] = col
        else:
            unknown.append(col)
    return found, unknown


def plan(
    columns: list[str],
    rows: list[dict[str, str]],
    mapping: dict,
    ids: list[str],
    vials: dict[str, str],
    names: dict[str, str] | None = None,
    peaks: list[str] | None = None,
    *,
    role_aliases: dict[str, str] | None = None,
) -> tuple[dict[str, dict], dict]:
    """적용할 편집 값(주입별)과 보고를 만든다. names 는 시퀀스 표의 원래 시료 이름이다. 문제가 하나라도 있으면 아무것도 바꾸지 않도록
    여기서 MapError 를 낸다.

    peaks 는 정의된 피크 이름이다. concentration:<피크> 열은 고르지 않아도 그 피크의 농도로 쓴다.
    update 의 peak_concentrations 는 빈 칸이 아닌 칸만 담고 보고의 peak_columns 가 바꾼 피크를 알린다.

    고른 열은 그 대상을 값으로 바꾼다. 이름·조건·농도는 빈 칸이면 비운다. 낡은 이름표를
    바로잡는 것이 목적이라 빈 칸에 옛 값을 남기면 안 된다. role 과 include 는 값이 꼭 있어야 하는
    칸이라 빈 칸이면 현재 값을 둔다. 알 수 없는 role 값(QC 등)도 현재 값을 둔다. sample 로 읽으면
    그 주입이 조건 통계에 몰래 들어간다.

    맞는 주입이 없는 행과 알 수 없는 role 값은 거부하지 않고 보고의 unmatched_rows, unknown_roles
    에 담는다. 적용할지는 호출한 쪽이 사용자에게 묻는다. row_targets 는 대응표의 행마다
    (행 번호, key 값, 맞은 주입 또는 None, 알 수 없는 role 값 또는 None)을 담아 미리보기에 쓴다.
    """
    key = mapping.get("key")
    if key not in columns:
        raise MapError("Choose the column that names the injection (key).")
    joined: dict[str, list[str]] = {}
    for field in JOINED_FIELDS:
        cols = mapping.get(field) or []
        if isinstance(cols, str):
            cols = [cols]
        if not isinstance(cols, list) or not all(isinstance(c, str) for c in cols):
            raise MapError(f"{field} must be a list of column names.")
        if cols:
            joined[field] = list(cols)
    single: dict[str, str] = {}
    for field in SINGLE_FIELDS:
        col = mapping.get(field)
        if col is not None and not isinstance(col, str):
            raise MapError(f"{field} must be one column name.")
        if col:
            single[field] = col
    used = [c for cols in joined.values() for c in cols] + list(single.values())
    unknown = sorted({c for c in used if c not in columns})
    if unknown:
        raise MapError(f"Not a column of this file: {', '.join(unknown)}.")
    by_peak, other_peaks = peak_columns(columns, peaks or [])
    if not used and not by_peak:
        raise MapError("Choose at least one column to copy into the table.")

    updates: dict[str, dict] = {}
    source_row: dict[str, int] = {}
    unmatched: list[str] = []
    unknown_roles: set[str] = set()
    row_targets: list[dict] = []
    for n, row in enumerate(rows, start=2):
        where = f"Row {n} ({key}={row[key]!r})"
        if row[key] == "":
            raise MapError(f"Row {n}: the {key} cell is empty.")
        hits = _match(row[key], ids, vials, names or {})
        target_row = {
            "row": n,
            "key": row[key],
            "injection_id": None,
            "unknown_role": None,
        }
        row_targets.append(target_row)
        if not hits:
            unmatched.append(row[key])
            continue
        if len(hits) > 1:
            raise MapError(
                f"{where} matches {len(hits)} injections ({', '.join(hits)}). "
                "Use a column with the .D name or the sequence number, or make the "
                "sample names unique."
            )
        target = hits[0]
        if target in source_row:
            raise MapError(
                f"{where} and row {source_row[target]} both point at {target}."
            )
        source_row[target] = n
        target_row["injection_id"] = target
        update: dict = {}
        for field, cols in joined.items():
            update[field] = " ".join(row[c] for c in cols if row[c])
        if "role" in single and row[single["role"]]:
            raw = row[single["role"]]
            role = (role_aliases or ROLE_ALIASES).get(raw.lower())
            if role not in ROLES:
                role = None
            if role is None:
                unknown_roles.add(raw)
                target_row["unknown_role"] = raw
            else:
                update["role"] = role
        if "concentration" in single:
            update["concentration"] = _number(row[single["concentration"]], where)
        if "include" in single:
            flag = _include(row[single["include"]], where)
            if flag is not None:
                update["include"] = flag
        if by_peak:
            levels: dict[str, float | None] = {}
            for peak, col in by_peak.items():
                text = row[col]
                if text == NO_LEVEL:
                    levels[peak] = None
                elif text != "":
                    levels[peak] = _number(text, f"{where}, {col}")
            update["peak_concentrations"] = levels
        updates[target] = update
    if not updates:
        raise MapError(
            f"No row of the {key} column matches an injection of this sequence."
        )
    report = {
        "matched": len(updates),
        "rows": len(rows),
        "unmatched_rows": unmatched,
        "not_in_file": [i for i in ids if i not in updates],
        "unknown_roles": sorted(unknown_roles),
        "fields": [*joined, *single],
        "row_targets": row_targets,
        "peak_columns": by_peak,
        "unknown_peak_columns": other_peaks,
    }
    return updates, report
