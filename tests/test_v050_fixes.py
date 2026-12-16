"""Focused regression tests for the v0.5.0 fixes.

Each test pins one defect from the v0.5.0 amendment (see CHANGELOG
[0.5.0]): a qwen-rejected surname merge staying in the KG, two-character
honorific forms not normalising to their surname, and UTF-16 exports turning
into mojibake with zero records.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from minekg import ALIPAY, WECHAT, Entity, Provenance, Record, read_text
from minekg.ingest import ingest
from minekg.linkage import link
from minekg.sources import alipay

REPO_ROOT = Path(__file__).resolve().parent.parent


def _person_record(surface: str, record_id: str, source: str = ALIPAY) -> Record:
    rec = Record(
        source=source,
        raw_row=record_id,
        provenance=Provenance("x", 1),
        counterparty=surface,
        record_id=record_id,
    )
    rec.entities = [Entity(type="person", surface_form=surface)]
    return rec


class _FakeClient:
    """Minimal OpenAI-compatible client returning a fixed ``{"same": ...}``."""

    def __init__(self, same: bool):
        content = '{"same": %s}' % ("true" if same else "false")
        message = SimpleNamespace(content=content)
        completion = SimpleNamespace(choices=[SimpleNamespace(message=message)])
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: completion)
        )


# ---------------------------------------------------------------------------
# fix-qwen-rejected-merge — rejection really undoes the merge
# ---------------------------------------------------------------------------


class TestQwenRejectedMerge:
    def _records(self):
        return [
            _person_record("张三", "r1", ALIPAY),
            _person_record("小张", "r2", WECHAT),
        ]

    def test_rejected_merge_is_undone_before_aliases_and_edges(self):
        records = self._records()
        res = link(records, client=_FakeClient(same=False))

        assert records[1].entities[0].canonical_id == "person:张"
        assert "小张" not in res.aliases.get("person:张三", [])
        assert res.edges == [("r1", "person:张三"), ("r2", "person:张")]
        assert res.ambiguities == []

    def test_confirmed_merge_keeps_canonical_and_ambiguity(self):
        records = self._records()
        res = link(records, client=_FakeClient(same=True))

        assert records[1].entities[0].canonical_id == "person:张三"
        assert "小张" in res.aliases["person:张三"]
        assert "张三" in res.aliases["person:张三"]
        assert len(res.ambiguities) == 1
        amb = res.ambiguities[0]
        assert amb.canonical_id == "person:张三"
        assert set(amb.surface_forms) == {"小张", "张三"}

    def test_rule_only_mode_keeps_merge_and_ambiguity(self):
        records = self._records()
        res = link(records, client=None)

        assert records[1].entities[0].canonical_id == "person:张三"
        assert "小张" in res.aliases["person:张三"]
        assert len(res.ambiguities) == 1
        assert res.ambiguities[0].canonical_id == "person:张三"


# ---------------------------------------------------------------------------
# fix-honorific-suffix-normalization — 张总/张经理/李姐 link like surname forms
# ---------------------------------------------------------------------------


class TestHonorificSuffixNormalization:
    def _link(self, full_name: str, surface: str):
        r1 = _person_record(full_name, "r1", ALIPAY)
        r2 = _person_record(surface, "r2", WECHAT)
        return link([r1, r2]), r1, r2

    @pytest.mark.parametrize(
        ("full_name", "surface"),
        [("张三", "张总"), ("张三", "张经理"), ("李四", "李姐")],
    )
    def test_two_char_honorific_merges_and_flags(self, full_name, surface):
        res, r1, r2 = self._link(full_name, surface)
        canonical = f"person:{full_name}"

        assert r1.entities[0].canonical_id == canonical
        assert r2.entities[0].canonical_id == canonical
        assert len(res.ambiguities) == 1
        amb = res.ambiguities[0]
        assert amb.canonical_id == canonical
        assert set(amb.surface_forms) == {surface, full_name}

    def test_manager_form_creates_no_corrupted_canonical(self):
        res, r1, r2 = self._link("张三", "张经理")
        canonicals = set(res.aliases) | {
            e.canonical_id for e in res.entities
        }
        assert not any("张经" in c for c in canonicals)
        assert "person:张" not in canonicals

    def test_masked_control_unchanged(self):
        res, r1, r2 = self._link("张三", "张*")
        assert r2.entities[0].canonical_id == "person:张三"
        amb = res.ambiguities[0]
        assert amb.canonical_id == "person:张三"
        assert set(amb.surface_forms) == {"张*", "张三"}

    def test_two_char_real_name_is_not_stripped(self):
        res, r1, _ = self._link("张三", "张*")
        assert r1.entities[0].canonical_id == "person:张三"
        alone = _person_record("张三", "r3")
        res = link([alone])
        assert alone.entities[0].canonical_id == "person:张三"


# ---------------------------------------------------------------------------
# fix-utf16-read-text — UTF-16 exports decode instead of becoming mojibake
# ---------------------------------------------------------------------------


def _bundled_alipay_rows():
    path = REPO_ROOT / "examples/exports/alipay.csv"
    return [
        (r.counterparty, r.amount, r.ts)
        for r in alipay.parse(path)
    ]


class TestUtf16ReadText:
    def test_utf16le_with_bom_parses_like_utf8(self, tmp_path):
        source = REPO_ROOT / "examples/exports/alipay.csv"
        text = source.read_text("utf-8")
        p = tmp_path / "alipay.csv"
        p.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))

        decoded = read_text(p)
        assert "\ufffd" not in decoded
        assert "\x00" not in decoded
        assert _bundled_alipay_rows() == [
            ("张三", 200.0, "2025-01-10 12:00:00"),
            ("张三", 300.0, "2025-03-15 09:00:00"),
        ]
        rows = [(r.counterparty, r.amount, r.ts) for r in alipay.parse(p)]
        assert rows == _bundled_alipay_rows()

    def test_utf16_and_utf8_ingest_to_identical_jsonl(self, tmp_path):
        source = REPO_ROOT / "examples/exports/alipay.csv"
        text = source.read_text("utf-8")
        p = tmp_path / "alipay.csv"

        p.write_bytes(b"\xff\xfe" + text.encode("utf-16-le"))
        out16 = tmp_path / "out16.jsonl"
        recs16 = ingest(p, out_path=out16)

        p.write_bytes(text.encode("utf-8"))
        out8 = tmp_path / "out8.jsonl"
        recs8 = ingest(p, out_path=out8)

        assert len(recs16) == len(recs8) == 2
        assert out16.read_text("utf-8").strip()
        assert out16.read_text("utf-8") == out8.read_text("utf-8")

    def test_undecodable_bytes_raise_instead_of_zero_records(self, tmp_path):
        bad = tmp_path / "bad.txt"
        bad.write_bytes(b"\x80\xff\xfe\x00garbage")
        with pytest.raises(UnicodeDecodeError):
            read_text(bad)

    def test_existing_gb18030_and_utf8_fixtures_still_decode(self, tmp_path):
        gb = tmp_path / "gb.md"
        gb.write_bytes("2025-01-15 和小张吃饭".encode("gb18030"))
        assert "小张" in read_text(gb)

        utf8 = tmp_path / "utf8.md"
        utf8.write_text("2025-01-15 和小张吃饭", encoding="utf-8")
        assert "小张" in read_text(utf8)
