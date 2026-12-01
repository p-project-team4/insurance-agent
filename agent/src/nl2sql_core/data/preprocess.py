"""원본 CSV 8개를 전처리한 CSV 10개로 바꾼다 (명세: 저장소 `docs/preprocessing.md`).

    python -m nl2sql_core.data.preprocess [--raw agent/data/raw] [--out agent/data/processed]

변환은 아래가 전부이고, 그 밖의 값은 문자 하나도 바꾸지 않는다.

1. 모든 원본 행에 `row_id` (헤더를 빼고 1부터 센 원본 행 순서).
2. `SDB1_I_PT_VCTM`: JOIN_SN 이 "0"이고 JOIN_SN_TYP 이 빈 값/공백이면 둘 다 NULL(빈 칸).
3. `SDB1_I_CT_CONT_PVT`: CT_EFCTV_DT, CT_RST_DT, CT_TRMNT_DT 의 "999912"만 NULL(빈 칸).
4. `SDB1_I_CT_CONT_PVT`, `SDB1_I_CT_MGG_PVT`: YM_ 25개의 연속된 1을 (row_id, 시작월, 종료월)로.

원칙: 원본은 수정하지 않고, 행을 지우지 않고, 같은 원본이면 바이트까지 같은 결과를 만든다.
잘못된 입력이 하나라도 있으면 전체를 멈춘다. **오류 메시지, 예외 체인, CLI 출력에는 데이터 값이
들어가지 않는다** (파일명, 데이터 행 번호(row_id), 컬럼명, 오류 종류만 쓴다). 그래서 값을
`int()`나 디코딩에 넘기기 전에 정규식과 `bytes.isascii()`로 먼저 검사하고, 예외를 잡은 자리에서
새 예외를 만들지 않는다.

결과는 같은 부모 폴더의 임시 폴더에 모두 쓰고 `verify_processed`를 통과한 뒤에만 `--out`과
바꾼다. 실패하면 이전 결과는 그대로다. 모든 처리는 스트리밍이라 전체 행을 메모리에 쌓지 않는다.

T06b(적재기)가 쓰는 것: `preprocess`, `verify_processed`, `read_manifest`, `Manifest`,
`schema.TABLES`(결과 CSV 10개의 구조, 파일명은 `{테이블명}.csv`).
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nl2sql_core.data.schema import (
    SOURCE_TABLES,
    TABLES,
    TABLES_BY_NAME,
    VALID_TABLE_OF,
    YM_MONTHS,
    Column,
    Table,
)

FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
SPECIAL_MONTH = "999912"

_AGENT_DIR = Path(__file__).resolve().parents[3]
DEFAULT_RAW_DIR = _AGENT_DIR / "data" / "raw"
DEFAULT_OUT_DIR = _AGENT_DIR / "data" / "processed"

VCTM = "sdb1_i_pt_vctm"
# 999912 를 NULL 로 바꾸는 컬럼 (CT_END_DT 는 바꾸지 않는다)
NULL_MONTH_COLUMNS: dict[str, tuple[str, ...]] = {
    "sdb1_i_ct_cont": ("CT_EFCTV_DT", "CT_RST_DT", "CT_TRMNT_DT"),
}
AMOUNT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("sdb1_i_ct_cont", "CT_PY_AMT"),
    ("sdb1_i_ct_mgg", "MGG_AMT_SUM"),
    ("sdb1_i_ct_mgg", "MGG_AMT_MAX"),
    ("sdb1_i_ct_mgg", "MGG_AMT_MIN"),
    ("sdb1_i_pt_pmntdtl", "PMNT_AMT"),
)

OUTPUT_FILE_NAMES = frozenset({t.csv_file for t in TABLES} | {MANIFEST_NAME})
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1
_MONTH_INDEX = {m: i for i, m in enumerate(YM_MONTHS)}
_N_MONTHS = len(YM_MONTHS)


class PreprocessError(Exception):
    """입력이나 결과가 잘못되었다. 메시지에는 데이터 값이 들어가지 않는다."""


class VerificationError(PreprocessError):
    """결과 검사(verify_processed)에서 원본과 맞지 않는 곳을 찾았다."""


# ---------------------------------------------------------------- manifest


@dataclass(frozen=True)
class FileInfo:
    sha256: str
    rows: int  # 헤더를 뺀 데이터 행 수


@dataclass(frozen=True)
class ValidSpan:
    first_ym: str | None
    last_ym: str | None


def _null_keys() -> tuple[str, ...]:
    keys = [f"{t}.{c.lower()}" for t, cols in NULL_MONTH_COLUMNS.items() for c in cols]
    keys += [f"{VCTM}.join_sn", f"{VCTM}.join_sn_typ"]
    return tuple(keys)


_SOURCE_KEYS = frozenset(t.csv_file for t in SOURCE_TABLES)
_OUTPUT_KEYS = frozenset(t.csv_file for t in TABLES)
_AMOUNT_KEYS = frozenset(f"{t}.{c.lower()}" for t, c in AMOUNT_COLUMNS)
_NULL_KEYS = frozenset(_null_keys())
_VALID_KEYS = frozenset(VALID_TABLE_OF.values())
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_MONTH_RE = re.compile(r"[0-9]{4}(?:0[1-9]|1[0-2])")


def _bad_manifest() -> PreprocessError:
    return PreprocessError("manifest.json: invalid structure or unsupported format")


@dataclass(frozen=True)
class Manifest:
    """전처리 결과의 집계. `manifest.json`과 같은 내용이며 시각·절대경로는 없다."""

    format_version: int
    source_files: dict[str, FileInfo]  # 원본 파일명(대문자 .csv) -> sha256, 행 수
    output_files: dict[str, FileInfo]  # 결과 파일명({테이블}.csv, 10개) -> sha256, 행 수
    amount_sums: dict[str, int]  # "테이블.컬럼" -> 원본 값의 합계 (천원)
    null_conversions: dict[str, int]  # "테이블.컬럼" -> NULL 로 바꾼 건수
    valid_periods: dict[str, ValidSpan]  # 유효기간 테이블 -> 첫 달, 마지막 달 (행이 없으면 None)

    def rows_by_table(self) -> dict[str, int]:
        """결과 테이블 10개의 행 수 (DB 적재 후 행 수 비교용)."""
        return {t.name: self.output_files[t.csv_file].rows for t in TABLES}

    def to_dict(self) -> dict[str, Any]:
        def files(d: dict[str, FileInfo]) -> dict[str, Any]:
            return {k: {"rows": v.rows, "sha256": v.sha256} for k, v in d.items()}

        return {
            "format_version": self.format_version,
            "source_files": files(self.source_files),
            "output_files": files(self.output_files),
            "amount_sums": dict(self.amount_sums),
            "null_conversions": dict(self.null_conversions),
            "valid_periods": {
                k: {"first_ym": v.first_ym, "last_ym": v.last_ym}
                for k, v in self.valid_periods.items()
            },
        }

    @classmethod
    def from_dict(cls, obj: Any) -> Manifest:
        if not isinstance(obj, dict) or set(obj) != {
            "format_version",
            "source_files",
            "output_files",
            "amount_sums",
            "null_conversions",
            "valid_periods",
        }:
            raise _bad_manifest()
        if type(obj["format_version"]) is not int or obj["format_version"] != FORMAT_VERSION:
            raise _bad_manifest()

        def num(v: Any, *, non_negative: bool) -> int:
            if type(v) is not int or (non_negative and v < 0):
                raise _bad_manifest()
            return v

        def section(name: str, keys: frozenset[str]) -> dict[str, Any]:
            d = obj[name]
            if not isinstance(d, dict) or set(d) != keys:
                raise _bad_manifest()
            return d

        def files(name: str, keys: frozenset[str]) -> dict[str, FileInfo]:
            out = {}
            for k, v in section(name, keys).items():
                if not isinstance(v, dict) or set(v) != {"rows", "sha256"}:
                    raise _bad_manifest()
                sha = v["sha256"]
                if not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
                    raise _bad_manifest()
                out[k] = FileInfo(sha, num(v["rows"], non_negative=True))
            return out

        def span(v: Any) -> ValidSpan:
            if not isinstance(v, dict) or set(v) != {"first_ym", "last_ym"}:
                raise _bad_manifest()
            for m in v.values():
                if m is not None and not (isinstance(m, str) and _MONTH_RE.fullmatch(m)):
                    raise _bad_manifest()
            return ValidSpan(v["first_ym"], v["last_ym"])

        return cls(
            format_version=FORMAT_VERSION,
            source_files=files("source_files", _SOURCE_KEYS),
            output_files=files("output_files", _OUTPUT_KEYS),
            amount_sums={
                k: num(v, non_negative=False)
                for k, v in section("amount_sums", _AMOUNT_KEYS).items()
            },
            null_conversions={
                k: num(v, non_negative=True)
                for k, v in section("null_conversions", _NULL_KEYS).items()
            },
            valid_periods={k: span(v) for k, v in section("valid_periods", _VALID_KEYS).items()},
        )


def read_manifest(processed_dir: str | Path) -> Manifest:
    """결과 폴더의 manifest.json 을 읽고 구조를 확인한다. 잘못되었으면 PreprocessError."""
    path = Path(processed_dir) / MANIFEST_NAME
    if path.is_symlink() or not path.is_file():
        raise PreprocessError(f"{MANIFEST_NAME}: file not found")
    try:
        obj = json.loads(path.read_bytes().decode("ascii"))
    except (OSError, ValueError):
        obj = None
    if not isinstance(obj, dict):
        raise PreprocessError(f"{MANIFEST_NAME}: unreadable or not a JSON object")
    return Manifest.from_dict(obj)


# ---------------------------------------------------------------- 테이블별 규칙


_NS = r'[^\x00-\x20\x7f,"]'  # 공백이 아닌 출력 가능 문자
_MID = r'[^\x00-\x1f\x7f,"]'  # 공백도 허용
_INT_RE = re.compile(r"0|-?[1-9][0-9]*")
_CTRL_RE = re.compile(rb"[\x00-\x1f\x7f]")


def _code_pattern(n: int) -> str:
    return _NS if n == 1 else f"{_NS}(?:{_MID}{{0,{n - 2}}}{_NS})?"


def _field_pattern(table: str, col: Column) -> str:
    """빠른 경로용 패턴. 이 패턴에 맞으면 확실히 유효하다 (bigint 는 18자리까지만)."""
    if col.kind == "bigint":
        return r"(?:0|-?[1-9][0-9]{0,17})"
    if col.kind == "ym_flag":
        return "[01]"
    if col.kind == "month":
        return r"[0-9]{4}(?:0[1-9]|1[0-2])"
    if table == VCTM and col.name == "JOIN_SN_TYP":
        return f"(?:{_NS}| *)"
    return _code_pattern(col.max_length or 1)


@dataclass(frozen=True)
class _Spec:
    src: Table
    out: Table
    valid: Table | None
    header: bytes
    ncol: int
    n_plain: int  # YM_ 앞까지의 컬럼 수
    fast_re: re.Pattern[str]
    null_idx: tuple[tuple[int, str], ...]  # (컬럼 위치, "테이블.컬럼")
    amount_idx: tuple[tuple[int, str], ...]
    join_sn_idx: int
    join_sn_typ_idx: int


def _make_spec(src: Table) -> _Spec:
    cols = src.columns
    n_plain = next((i for i, c in enumerate(cols) if c.kind == "ym_flag"), len(cols))
    index = {c.name: i for i, c in enumerate(cols)}
    pattern = ",".join(_field_pattern(src.name, c) for c in cols)
    valid_name = VALID_TABLE_OF.get(src.name)
    return _Spec(
        src=src,
        out=TABLES_BY_NAME[src.name],
        valid=TABLES_BY_NAME[valid_name] if valid_name else None,
        header=",".join(src.column_names).encode("ascii"),
        ncol=len(cols),
        n_plain=n_plain,
        fast_re=re.compile(pattern),
        null_idx=tuple(
            (index[c], f"{src.name}.{c.lower()}") for c in NULL_MONTH_COLUMNS.get(src.name, ())
        ),
        amount_idx=tuple(
            (index[c], f"{t}.{c.lower()}") for t, c in AMOUNT_COLUMNS if t == src.name
        ),
        join_sn_idx=index.get("JOIN_SN", -1) if src.name == VCTM else -1,
        join_sn_typ_idx=index.get("JOIN_SN_TYP", -1) if src.name == VCTM else -1,
    )


_SPECS: tuple[_Spec, ...] = tuple(_make_spec(t) for t in SOURCE_TABLES)


# ---------------------------------------------------------------- 쓰기 도구


class _Sink:
    """결과 파일 하나. 0600 으로 만들고, 쓰면서 SHA-256 과 행 수를 센다."""

    def __init__(self, path: Path) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self._f = os.fdopen(fd, "wb")
        self._buf = bytearray()
        self._hash = hashlib.sha256()
        self.rows = 0

    def __enter__(self) -> _Sink:
        return self

    def __exit__(self, *exc: object) -> None:
        self._f.close()

    def header(self, text: str) -> None:
        self._buf += text.encode("ascii") + b"\n"

    def line(self, text: str) -> None:
        self._buf += text.encode("ascii")
        self._buf += b"\n"
        self.rows += 1
        if len(self._buf) >= 1 << 20:
            self._flush()

    def _flush(self) -> None:
        if self._buf:
            self._hash.update(self._buf)
            self._f.write(self._buf)
            self._buf.clear()

    def finish(self) -> FileInfo:
        self._flush()
        self._f.flush()
        os.fsync(self._f.fileno())
        return FileInfo(self._hash.hexdigest(), self.rows)


def _write_bytes_0600(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


# ---------------------------------------------------------------- 입력 읽기와 검사


def _chomp(raw: bytes, file: str, where: str) -> bytes:
    if raw.endswith(b"\r\n"):
        return raw[:-2]
    if raw.endswith(b"\n"):
        raise PreprocessError(f"{file}: {where}: line ending must be CRLF")
    return raw  # 마지막 줄은 줄바꿈이 없어도 된다


def _header_error(file: str, body: bytes, spec: _Spec) -> PreprocessError:
    got = body.split(b",")
    want = spec.header.split(b",")
    pos = next((i for i, (g, w) in enumerate(zip(got, want, strict=False)) if g != w), None)
    if pos is None:
        pos = min(len(got), len(want))
    if pos < len(want):
        detail = f"(expected {want[pos].decode('ascii')})"
    else:
        detail = "(unexpected extra columns)"
    return PreprocessError(f"{file}: header mismatch at column {pos + 1} {detail}")


def _check_field(spec: _Spec, col: Column, part: bytes, file: str, rid: int) -> None:
    def err(kind: str) -> PreprocessError:
        return PreprocessError(f"{file}: row {rid}: column {col.name}: {kind}")

    if not part.isascii():
        raise err("non-ASCII byte")
    if b"\x00" in part:
        raise err("NUL byte")
    if b'"' in part:
        raise err("quote character")
    if _CTRL_RE.search(part):
        raise err("control character")
    s = part.decode("ascii")
    if s.strip() == "":
        if spec.src.name == VCTM and col.name == "JOIN_SN_TYP":
            return  # 표본 밖 피해자의 빈 차주구분 (JOIN_SN 과의 관계는 따로 확인)
        raise err("empty value")
    if s != s.strip():
        raise err("surrounding whitespace")
    if col.kind == "bigint":
        if not _INT_RE.fullmatch(s):
            raise err("not a canonical integer")
        if len(s) > 20 or not _INT64_MIN <= int(s) <= _INT64_MAX:
            raise err("outside 64-bit range")
    elif col.kind == "code":
        if len(s) > (col.max_length or 1):
            raise err("code length out of range")
    elif col.kind == "month":
        if not _MONTH_RE.fullmatch(s):
            raise err("month format must be YYYYMM")
    elif s not in ("0", "1"):
        raise err("must be 0 or 1")


def _diagnose(body: bytes, spec: _Spec, file: str, rid: int) -> list[str]:
    """빠른 경로에 맞지 않은 행을 하나씩 검사한다. 잘못이 있으면 예외, 없으면 필드 목록."""
    parts = body.split(b",")
    if len(parts) != spec.ncol:
        raise PreprocessError(f"{file}: row {rid}: wrong column count")
    for col, part in zip(spec.src.columns, parts, strict=True):
        _check_field(spec, col, part, file, rid)
    return [p.decode("ascii") for p in parts]


def _source_path(raw: Path, t: Table) -> Path:
    p = raw / t.csv_file
    if p.is_symlink():
        raise PreprocessError(f"{t.csv_file}: symbolic link is not allowed")
    if not p.exists():
        raise PreprocessError(f"{t.csv_file}: file not found")
    if not p.is_file():
        raise PreprocessError(f"{t.csv_file}: not a regular file")
    return p


@dataclass
class _TableResult:
    source: FileInfo
    output: FileInfo
    valid: FileInfo | None
    nulls: dict[str, int]
    sums: dict[str, int]
    span: ValidSpan | None


def _runs(flags: str) -> tuple[tuple[str, ...], int, int]:
    lines = tuple(
        f"{YM_MONTHS[m.start()]},{YM_MONTHS[m.end() - 1]}" for m in re.finditer("1+", flags)
    )
    return lines, flags.index("1"), flags.rindex("1")


def _convert_table(spec: _Spec, raw_path: Path, out_dir: Path) -> _TableResult:
    file = spec.src.csv_file
    n_plain, ncol = spec.n_plain, spec.ncol
    fast = spec.fast_re.fullmatch
    nulls = {key: 0 for _, key in spec.null_idx}
    sums = {key: 0 for _, key in spec.amount_idx}
    is_vctm = spec.src.name == VCTM
    if is_vctm:
        nulls = {f"{VCTM}.join_sn": 0, f"{VCTM}.join_sn_typ": 0}
    src_hash = hashlib.sha256()
    cache: dict[str, tuple[tuple[str, ...], int, int]] = {}
    lo, hi = _N_MONTHS, -1
    valid_sink = None

    with contextlib.ExitStack() as stack:
        main = stack.enter_context(_Sink(out_dir / spec.out.csv_file))
        main.header(",".join(spec.out.db_column_names))
        if spec.valid is not None:
            valid_sink = stack.enter_context(_Sink(out_dir / spec.valid.csv_file))
            valid_sink.header(",".join(spec.valid.db_column_names))
        f = stack.enter_context(open(raw_path, "rb"))  # noqa: SIM115
        it = iter(f)
        first = next(it, None)
        if first is None:
            raise PreprocessError(f"{file}: header is missing")
        src_hash.update(first)
        head = _chomp(first, file, "header")
        if head != spec.header:
            raise _header_error(file, head, spec)
        rid = 0
        for raw in it:
            src_hash.update(raw)
            rid += 1
            if raw.endswith(b"\r\n"):
                body = raw[:-2]
            else:
                body = _chomp(raw, file, f"row {rid}")
            if not body:
                raise PreprocessError(f"{file}: row {rid}: blank line")
            fields = None
            if body.isascii():
                text = body.decode("ascii")
                if fast(text) is not None:
                    fields = text.split(",")
            if fields is None:
                fields = _diagnose(body, spec, file, rid)
            if is_vctm:
                zero = fields[spec.join_sn_idx] == "0"
                blank = fields[spec.join_sn_typ_idx].strip() == ""
                if zero and blank:
                    fields[spec.join_sn_idx] = ""
                    fields[spec.join_sn_typ_idx] = ""
                    nulls[f"{VCTM}.join_sn"] += 1
                    nulls[f"{VCTM}.join_sn_typ"] += 1
                elif zero or blank:
                    raise PreprocessError(
                        f"{file}: row {rid}: columns JOIN_SN and JOIN_SN_TYP are inconsistent"
                    )
            for i, key in spec.null_idx:
                if fields[i] == SPECIAL_MONTH:
                    fields[i] = ""
                    nulls[key] += 1
            for i, key in spec.amount_idx:
                sums[key] += int(fields[i])
            main.line(f"{rid},{','.join(fields[:n_plain] if n_plain < ncol else fields)}")
            if valid_sink is not None:
                flags = "".join(fields[n_plain:])
                if "1" in flags:
                    got = cache.get(flags)
                    if got is None:
                        if len(cache) > 50_000:
                            cache.clear()
                        got = cache[flags] = _runs(flags)
                    for ln in got[0]:
                        valid_sink.line(f"{rid},{ln}")
                    lo, hi = min(lo, got[1]), max(hi, got[2])
        out_info = main.finish()
        valid_info = valid_sink.finish() if valid_sink is not None else None
    span = None
    if spec.valid is not None:
        span = ValidSpan(YM_MONTHS[lo], YM_MONTHS[hi]) if hi >= 0 else ValidSpan(None, None)
    return _TableResult(
        FileInfo(src_hash.hexdigest(), rid), out_info, valid_info, nulls, sums, span
    )


# ---------------------------------------------------------------- 경로와 교체


_rename = os.rename  # 테스트가 바꿔 끼울 수 있게 한 곳에서만 쓴다


def _resolve_paths(raw_dir: str | Path, out_dir: str | Path) -> tuple[Path, Path]:
    raw, out = Path(raw_dir), Path(out_dir)
    if not raw.is_dir():
        raise PreprocessError("raw folder does not exist or is not a folder")
    if out.is_symlink():
        raise PreprocessError("output folder must not be a symbolic link")
    raw_r, out_r = raw.resolve(), out.resolve()
    if raw_r == out_r or raw_r in out_r.parents or out_r in raw_r.parents:
        raise PreprocessError("raw and output folders overlap")
    return raw_r, out_r


def _check_existing_out(out: Path) -> None:
    """이 프로그램이 만든 결과 폴더(또는 빈 폴더)만 바꿀 수 있다."""
    if not os.path.lexists(out):
        return
    if not out.is_dir():
        raise PreprocessError("output path exists and is not a folder")
    entries = list(os.scandir(out))
    if not entries:
        return
    names = {e.name for e in entries}
    if names - OUTPUT_FILE_NAMES or any(
        e.is_symlink() or not e.is_file(follow_symlinks=False) for e in entries
    ):
        raise PreprocessError(
            "output folder contains files this program did not create; nothing was changed"
        )
    if MANIFEST_NAME not in names:
        raise PreprocessError("output folder has no manifest.json; nothing was changed")
    read_manifest(out)


def _install(tmp: Path, out: Path) -> None:
    """임시 폴더를 out 으로 바꿔 넣는다. 중간에 실패하면 이전 폴더를 되돌린다."""
    if not os.path.lexists(out):
        _rename(tmp, out)
        return
    backup = out.parent / f".{out.name}.old-{uuid.uuid4().hex[:12]}"
    _rename(out, backup)
    try:
        _rename(tmp, out)
    except BaseException:
        _rename(backup, out)
        raise
    shutil.rmtree(backup, ignore_errors=True)


# ---------------------------------------------------------------- 공개 함수


def _build(raw: Path, tmp: Path) -> Manifest:
    paths = {s.src.name: _source_path(raw, s.src) for s in _SPECS}
    source_files: dict[str, FileInfo] = {}
    output_files: dict[str, FileInfo] = {}
    amount_sums: dict[str, int] = {}
    null_conv: dict[str, int] = {k: 0 for k in _NULL_KEYS}
    spans: dict[str, ValidSpan] = {}
    for spec in _SPECS:
        r = _convert_table(spec, paths[spec.src.name], tmp)
        source_files[spec.src.csv_file] = r.source
        output_files[spec.out.csv_file] = r.output
        if spec.valid is not None and r.valid is not None and r.span is not None:
            output_files[spec.valid.csv_file] = r.valid
            spans[spec.valid.name] = r.span
        amount_sums.update(r.sums)
        null_conv.update(r.nulls)
    manifest = Manifest(FORMAT_VERSION, source_files, output_files, amount_sums, null_conv, spans)
    text = json.dumps(manifest.to_dict(), sort_keys=True, indent=2) + "\n"
    _write_bytes_0600(tmp / MANIFEST_NAME, text.encode("ascii"))
    return manifest


def preprocess(raw_dir: str | Path, out_dir: str | Path) -> Manifest:
    """원본 CSV 8개를 읽어 전처리 CSV 10개와 manifest.json 을 `out_dir`에 만든다.

    새 결과는 같은 부모 폴더의 임시 폴더에 쓰고 `verify_processed`를 통과한 뒤에만 `out_dir`과
    바꾼다. 실패하면 `out_dir`(이전 결과)은 그대로다. `raw_dir`에는 아무것도 쓰지 않는다.
    """
    raw, out = _resolve_paths(raw_dir, out_dir)
    _check_existing_out(out)
    for spec in _SPECS:
        _source_path(raw, spec.src)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{out.name}.tmp-", dir=out.parent))
    try:
        os.chmod(tmp, 0o700)
        manifest = _build(raw, tmp)
        verify_processed(raw, tmp)
        _install(tmp, out)
    finally:
        if os.path.lexists(tmp):
            shutil.rmtree(tmp, ignore_errors=True)
    return manifest


# ---------------------------------------------------------------- 결과 검사 (변환 코드와 별개)
#
# 원본과 결과를 나란히 다시 읽고 규칙으로 비교한다. 위의 변환 함수는 호출하지 않는다.


def _fail(msg: str) -> VerificationError:
    return VerificationError(msg)


def _vchomp(raw: bytes, file: str, where: str) -> bytes:
    if raw.endswith(b"\r\n"):
        return raw[:-2]
    if raw.endswith(b"\n"):
        raise _fail(f"{file}: {where}: line ending must be CRLF")
    return raw


def _vraw_rows(path: Path, spec: _Spec, digest: Any) -> Iterator[tuple[int, list[str]]]:
    file = spec.src.csv_file
    with open(path, "rb") as f:
        it = iter(f)
        first = next(it, None)
        if first is None:
            raise _fail(f"{file}: header is missing")
        digest.update(first)
        if _vchomp(first, file, "header") != spec.header:
            raise _fail(f"{file}: header mismatch")
        for rid, raw in enumerate(it, start=1):
            digest.update(raw)
            body = _vchomp(raw, file, f"row {rid}")
            if not body:
                raise _fail(f"{file}: row {rid}: blank line")
            if not body.isascii() or b'"' in body:
                raise _fail(f"{file}: row {rid}: invalid characters")
            fields = body.decode("ascii").split(",")
            if len(fields) != spec.ncol:
                raise _fail(f"{file}: row {rid}: wrong column count")
            yield rid, fields


_V_INT = re.compile(r"-?[0-9]{1,19}")
_V_ROW_ID = re.compile(r"[1-9][0-9]{0,18}")


def _read_valid(pf: Any, digest: Any, file: str, counter: list[int]) -> tuple[int, int, int] | None:
    line = pf.readline()
    if not line:
        return None
    digest.update(line)
    counter[0] += 1
    if not line.endswith(b"\n") or not line.isascii():
        raise _fail(f"{file}: valid period row malformed")
    parts = line[:-1].decode("ascii").split(",")
    if len(parts) != 3 or not _V_ROW_ID.fullmatch(parts[0]):
        raise _fail(f"{file}: valid period row malformed")
    s, e = _MONTH_INDEX.get(parts[1]), _MONTH_INDEX.get(parts[2])
    if s is None or e is None:
        raise _fail(f"{file}: valid period outside the source month range or malformed")
    if s > e:
        raise _fail(f"{file}: row_id {int(parts[0])}: valid period starts after it ends")
    return int(parts[0]), s, e


def _verify_table(spec: _Spec, raw_path: Path, proc: Path) -> _TableResult:
    out_file = spec.out.csv_file
    n_plain = spec.n_plain
    null_idx = {i: key for i, key in spec.null_idx}
    nulls = {k: 0 for k in _NULL_KEYS if k.startswith(spec.src.name + ".")}
    sums = {key: 0 for _, key in spec.amount_idx}
    src_hash, out_hash, valid_hash = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    v_rows = [0]
    lo, hi = _N_MONTHS, -1
    is_vctm = spec.src.name == VCTM
    n_out_rows = 0

    with contextlib.ExitStack() as stack:
        pf = stack.enter_context(open(proc / out_file, "rb"))
        head = pf.readline()
        out_hash.update(head)
        if head != (",".join(spec.out.db_column_names) + "\n").encode("ascii"):
            raise _fail(f"{out_file}: header mismatch")
        vf = pend = None
        v_file = ""
        if spec.valid is not None:
            v_file = spec.valid.csv_file
            vf = stack.enter_context(open(proc / v_file, "rb"))
            vhead = vf.readline()
            valid_hash.update(vhead)
            if vhead != (",".join(spec.valid.db_column_names) + "\n").encode("ascii"):
                raise _fail(f"{v_file}: header mismatch")
            pend = _read_valid(vf, valid_hash, v_file, v_rows)
        rows = _vraw_rows(raw_path, spec, src_hash)
        stack.callback(rows.close)
        src_rows = 0
        for rid, rf in rows:
            src_rows = rid
            line = pf.readline()
            if not line:
                raise _fail(f"{out_file}: missing rows (ends before row {rid})")
            out_hash.update(line)
            n_out_rows += 1
            if not line.endswith(b"\n") or not line.isascii():
                raise _fail(f"{out_file}: row {rid}: malformed line")
            pfields = line[:-1].decode("ascii").split(",")
            if len(pfields) != n_plain + 1:
                raise _fail(f"{out_file}: row {rid}: wrong column count")
            if pfields[0] != str(rid):
                raise _fail(f"{out_file}: row {rid}: row_id mismatch")
            exp = rf[:n_plain]
            for i, key in null_idx.items():
                if exp[i] == SPECIAL_MONTH:
                    exp[i] = ""
                    nulls[key] += 1
            if is_vctm and exp[spec.join_sn_idx] == "0" and exp[spec.join_sn_typ_idx].strip() == "":
                exp[spec.join_sn_idx] = exp[spec.join_sn_typ_idx] = ""
                nulls[f"{VCTM}.join_sn"] += 1
                nulls[f"{VCTM}.join_sn_typ"] += 1
            if pfields[1:] != exp:
                bad = next(
                    i for i, (a, b) in enumerate(zip(pfields[1:], exp, strict=True)) if a != b
                )
                raise _fail(
                    f"{out_file}: row {rid}: column {spec.src.columns[bad].name}: value mismatch"
                )
            for i, key in spec.amount_idx:
                if not _V_INT.fullmatch(rf[i]):
                    raise _fail(
                        f"{spec.src.csv_file}: row {rid}: column {spec.src.columns[i].name}"
                    )
                sums[key] += int(rf[i])
            if vf is not None:
                flags = "".join(rf[n_plain:])
                if len(flags) != _N_MONTHS or flags.strip("01"):
                    raise _fail(f"{spec.src.csv_file}: row {rid}: YM values are not 0/1")
                cur: list[tuple[int, int]] = []
                while pend is not None and pend[0] == rid:
                    cur.append((pend[1], pend[2]))
                    pend = _read_valid(vf, valid_hash, v_file, v_rows)
                if pend is not None and pend[0] < rid:
                    raise _fail(f"{v_file}: valid period row has no parent or is out of order")
                restored = ["0"] * _N_MONTHS
                prev_end = -2
                for s, e in cur:
                    if s <= prev_end:
                        raise _fail(
                            f"{v_file}: row_id {rid}: valid period rows overlap or are unordered"
                        )
                    if s == prev_end + 1:
                        raise _fail(
                            f"{v_file}: row_id {rid}: valid period is not maximal (adjacent)"
                        )
                    restored[s : e + 1] = "1" * (e - s + 1)
                    prev_end = e
                    lo, hi = min(lo, s), max(hi, e)
                if "".join(restored) != flags:
                    raise _fail(
                        f"{v_file}: row_id {rid}: valid period does not match source YM values"
                    )
        if pf.readline():
            raise _fail(f"{out_file}: extra rows after row {src_rows}")
        if vf is not None and pend is not None:
            raise _fail(f"{v_file}: valid period row has no parent row")
    valid_info = span = None
    if spec.valid is not None:
        valid_info = FileInfo(valid_hash.hexdigest(), v_rows[0])
        span = ValidSpan(YM_MONTHS[lo], YM_MONTHS[hi]) if hi >= 0 else ValidSpan(None, None)
    return _TableResult(
        FileInfo(src_hash.hexdigest(), src_rows),
        FileInfo(out_hash.hexdigest(), n_out_rows),
        valid_info,
        nulls,
        sums,
        span,
    )


def _first_difference(a: Any, b: Any, path: str = "") -> str | None:
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                return f"{path}/{k}"
            diff = _first_difference(a[k], b[k], f"{path}/{k}")
            if diff:
                return diff
        return None
    return None if a == b else path


def verify_processed(raw_dir: str | Path, processed_dir: str | Path) -> None:
    """결과(`processed_dir`)가 원본(`raw_dir`)과 맞는지 확인한다. 맞지 않으면 VerificationError.

    변환 코드를 다시 부르지 않고 원본과 결과를 나란히 읽어 규칙으로 비교한다: 행 수와 row_id,
    모든 값(허용한 NULL 변환만 예외), 유효기간을 0/1로 복원한 값, 구간이 최대 길이인지, 부모 없는
    유효기간 행, 금액 합계, NULL 변환 건수, manifest 의 모든 값. 스트리밍으로 한다.
    """
    raw, proc = Path(raw_dir), Path(processed_dir)
    if not proc.is_dir() or proc.is_symlink():
        raise _fail("processed folder not found")
    names = {e.name for e in os.scandir(proc)}
    if names != OUTPUT_FILE_NAMES:
        raise _fail("processed folder: unexpected file set")
    for n in names:
        p = proc / n
        if p.is_symlink() or not p.is_file():
            raise _fail("processed folder: unexpected file set")
    manifest = read_manifest(proc)

    source_files: dict[str, FileInfo] = {}
    output_files: dict[str, FileInfo] = {}
    sums: dict[str, int] = {}
    nulls = {k: 0 for k in _NULL_KEYS}
    spans: dict[str, ValidSpan] = {}
    for spec in _SPECS:
        try:
            raw_path = _source_path(raw, spec.src)
        except PreprocessError as exc:
            raise _fail(str(exc)) from None
        r = _verify_table(spec, raw_path, proc)
        source_files[spec.src.csv_file] = r.source
        output_files[spec.out.csv_file] = r.output
        if spec.valid is not None and r.valid is not None and r.span is not None:
            output_files[spec.valid.csv_file] = r.valid
            spans[spec.valid.name] = r.span
        sums.update(r.sums)
        nulls.update(r.nulls)
    computed = Manifest(FORMAT_VERSION, source_files, output_files, sums, nulls, spans)
    diff = _first_difference(computed.to_dict(), manifest.to_dict())
    if diff:
        raise _fail(f"manifest mismatch at {diff}")


# ---------------------------------------------------------------- CLI


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m nl2sql_core.data.preprocess",
        description="원본 CSV 8개를 전처리 CSV 10개로 바꾼다.",
    )
    ap.add_argument(
        "--raw", type=Path, default=DEFAULT_RAW_DIR, help="원본 폴더 (기본: agent/data/raw)"
    )
    ap.add_argument(
        "--out", type=Path, default=DEFAULT_OUT_DIR, help="결과 폴더 (기본: agent/data/processed)"
    )
    args = ap.parse_args(argv)
    try:
        manifest = preprocess(args.raw, args.out)
    except PreprocessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print("테이블별 행 수")
    for name, rows in manifest.rows_by_table().items():
        print(f"  {name}: {rows}")
    print("NULL 변환 건수")
    for key in sorted(manifest.null_conversions):
        print(f"  {key}: {manifest.null_conversions[key]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
