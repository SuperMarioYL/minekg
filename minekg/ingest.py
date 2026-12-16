"""Ingest — auto-detect source files and emit unified Record JSONL.

``minekg ingest ./exports`` scans a directory, routes each file to the right
adapter by extension + content sniffing, collects every ``Record`` and writes
them as one JSONL stream (default ``~/.minekg/records.jsonl``) with full
provenance (source file + line number per record).
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from . import ALIPAY, BANK, NOTES, WECHAT, to_jsonl
from .sources import alipay, bank, notes, wechat


class IngestError(RuntimeError):
    """Raised when an ingest yields zero usable records.

    ``errors`` carries one message per failed file (or the directory itself
    when no export file was recognised).  Nothing is written to the output
    path when this is raised.
    """

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


def _looks_like_wechat_txt(text: str) -> bool:
    # Heuristic: presence of a timestamp-prefixed message line.
    import re

    return bool(re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}[\sT]+\d{1,2}:\d{2}", text))


def _looks_like_alipay_csv(text: str) -> bool:
    head = text[:600]
    return ("交易对方" in head or "支付宝" in head) and ("金额" in head or "," in head)


def detect_source(path: os.PathLike | str) -> str | None:
    """Return the source tag for a file, or ``None`` if unrecognised."""
    path = Path(path)
    name = path.name.lower()
    if name.endswith(".pdf"):
        return BANK
    if name.endswith(".csv"):
        return ALIPAY
    if name.endswith(".md") or name.endswith(".markdown"):
        return NOTES
    if name.endswith(".txt"):
        from . import read_text

        text = read_text(path)
        if _looks_like_wechat_txt(text):
            return WECHAT
        if _looks_like_alipay_csv(text):
            return ALIPAY
        # ambiguous txt → treat as notes-ish free text
        return NOTES
    return None


def ingest_file(path: os.PathLike | str) -> list:
    """Parse a single file into records (auto-detected)."""
    path = Path(path)
    source = detect_source(path)
    if source == WECHAT:
        return wechat.parse(path)
    if source == ALIPAY:
        return alipay.parse(path)
    if source == BANK:
        return bank.parse(path)
    if source == NOTES:
        return notes.parse(path)
    return []


def _write_jsonl_atomic(records: list, out_path: os.PathLike | str) -> str:
    """Write JSONL to a temp file next to ``out_path`` and replace on success."""
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        to_jsonl(records, tmp_path)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return str(path)


def ingest(exports_dir: os.PathLike | str, out_path: os.PathLike | str | None = None) -> list:
    """Ingest every recognised file in ``exports_dir`` → unified JSONL.

    Returns the list of records (also written to ``out_path``, default
    ``~/.minekg/records.jsonl``).  Raises :class:`IngestError` without touching
    ``out_path`` when the directory yields no records or any detected file
    parses to zero records.  The JSONL is written atomically, so a failed write
    leaves any previous records file intact.
    """
    exports_dir = Path(exports_dir)
    records: list = []
    errors: list[str] = []
    if exports_dir.is_file():
        source = detect_source(exports_dir)
        parsed = ingest_file(exports_dir)
        if not parsed:
            if source is None:
                errors.append(
                    f"{exports_dir}: 未识别的导出格式 (expected alipay.csv / "
                    "bank.pdf / wechat.txt / notes.md)"
                )
            else:
                errors.append(f"{exports_dir}: 解析失败 — 0 records")
        records.extend(parsed)
    else:
        unrecognised: list[str] = []
        for p in sorted(exports_dir.iterdir()):
            if not p.is_file():
                continue
            if detect_source(p) is None:
                unrecognised.append(p.name)
                continue
            parsed = ingest_file(p)
            if not parsed:
                errors.append(f"{p}: 解析失败 — 0 records")
            records.extend(parsed)
        if not records and not errors:
            found = f"; 发现未识别文件: {', '.join(unrecognised)}" if unrecognised else ""
            errors.append(
                f"{exports_dir}: 未解析出任何记录 — 0 records{found} "
                "(expected alipay.csv / bank.pdf / wechat.txt / notes.md)"
            )

    if errors:
        raise IngestError(errors)

    if out_path is None:
        from . import records_path

        out_path = records_path()
    _write_jsonl_atomic(records, out_path)
    return records
