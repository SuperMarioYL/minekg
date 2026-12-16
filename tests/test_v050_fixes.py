"""Focused regression tests for the v0.5.0 fixes.

Each test pins one defect from the v0.5.0 amendment (see CHANGELOG
[0.5.0]): a qwen-rejected surname merge staying in the KG, two-character
honorific forms not normalising to their surname, UTF-16 exports turning
into mojibake with zero records, time/place aliases hijacking person
questions, a failed link destroying the previous KG, zero-record ingests
overwriting records.jsonl, and malformed config files crashing the CLI.
This file also carries the strict version lockstep pin for 0.5.0.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import minekg.ask as ask_module
from minekg import (
    ALIPAY,
    WECHAT,
    Entity,
    Provenance,
    Record,
    __version__,
    read_text,
    to_jsonl,
)
from minekg import kg
from minekg.ask import ask
from minekg.cli import app
from minekg.ingest import IngestError, ingest
from minekg.linkage import link
from minekg.sources import alipay

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "minekg_home"
    h.mkdir()
    monkeypatch.setenv("MINEKG_HOME", str(h))
    return h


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


# ---------------------------------------------------------------------------
# fix-ask-person-alias-filter — time/place aliases cannot hijack person asks
# ---------------------------------------------------------------------------


class TestAskPersonAliasFilter:
    def test_longer_time_alias_does_not_shadow_person(self, tmp_path, monkeypatch):
        exports = tmp_path / "exports"
        exports.mkdir()
        (exports / "alipay.csv").write_text(
            "支付宝 回单\n"
            "交易号,交易创建时间,交易对方,金额（元）,收/支,交易状态\n"
            "1,2026-11-05 12:00:00,张三,200.00,收入,交易成功\n",
            encoding="utf-8",
        )
        (exports / "notes.md").write_text(
            "2026-11-10 上个月借给小张 300\n", encoding="utf-8"
        )
        records_path = tmp_path / "records.jsonl"
        db = tmp_path / "minekg.db"
        ingest(exports, out_path=records_path)
        kg.link_records(records_path=records_path, db_path_arg=db, client=None)

        class _FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 12, 17, 12, 0, 0)

        monkeypatch.setattr(ask_module, "datetime", _FrozenDateTime)

        ans = ask("上个月和小张相关的所有资金往来合计", db_path=db)
        assert ans.value == pytest.approx(200.0)
        assert "200.00" in ans.answer
        assert ans.canonical_id == "person:张三"
        assert ans.matched_aliases == ["小张"]
        assert len(ans.rows) == 1
        assert Path(ans.rows[0]["file"]).name == "alipay.csv"
        assert ans.rows[0]["line"] == 3

        control = ask("和小张相关的所有资金往来合计", db_path=db)
        assert control.value == pytest.approx(200.0)
        assert "200.00" in control.answer


# ---------------------------------------------------------------------------
# fix-link-rebuild-atomic-idempotent — rebuild from scratch, swap atomically
# ---------------------------------------------------------------------------


def _three_record_jsonl(tmp_path):
    records = [
        Record(source=ALIPAY, raw_row="a1", provenance=Provenance("a.csv", 1),
               counterparty="张三", amount=200.0, ts="2025-01-10"),
        Record(source=ALIPAY, raw_row="a2", provenance=Provenance("a.csv", 2),
               counterparty="张三", amount=300.0, ts="2025-03-15"),
        Record(source=WECHAT, raw_row="w1", provenance=Provenance("w.txt", 1),
               content="和小张吃饭", ts="2025-02-01"),
    ]
    path = tmp_path / "records.jsonl"
    to_jsonl(records, path)
    return path


def _db_snapshot(db):
    conn = kg.connect(db)
    try:
        snap = {}
        for table in ("records", "entities", "aliases", "edges", "ambiguities"):
            rows = conn.execute(f"SELECT * FROM {table}").fetchall()
            snap[table] = sorted(
                (tuple(r) for r in rows),
                key=lambda r: tuple("" if c is None else str(c) for c in r),
            )
        return snap
    finally:
        conn.close()


def _table_counts(db):
    conn = kg.connect(db)
    try:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("records", "entities", "aliases", "edges", "ambiguities")
        }
    finally:
        conn.close()


class TestLinkRebuildAtomicIdempotent:
    def test_link_records_twice_is_idempotent(self, tmp_path):
        path = tmp_path / "records.jsonl"
        to_jsonl(
            [Record(source=ALIPAY, raw_row="a1", provenance=Provenance("a.csv", 1),
                    counterparty="张三", amount=200.0, ts="2025-01-10")],
            path,
        )
        db = tmp_path / "minekg.db"
        kg.link_records(records_path=path, db_path_arg=db, client=None)
        kg.link_records(records_path=path, db_path_arg=db, client=None)

        assert _table_counts(db) == {
            "records": 1, "entities": 1, "aliases": 1, "edges": 1, "ambiguities": 0
        }
        ans = ask("2025年和张三相关的资金往来合计", db_path=db)
        assert ans.value == pytest.approx(200.0)
        assert len(ans.rows) == 1
        assert "共 1 条记录" in ans.note

    def test_cli_link_twice_is_idempotent(self, tmp_path, home):
        path = tmp_path / "records.jsonl"
        to_jsonl(
            [Record(source=ALIPAY, raw_row="a1", provenance=Provenance("a.csv", 1),
                    counterparty="张三", amount=200.0, ts="2025-01-10")],
            path,
        )
        runner = CliRunner()
        for _ in range(2):
            out = runner.invoke(app, ["link", "--records", str(path)])
            assert out.exit_code == 0, out.output
        db = tmp_path / "minekg.db"
        assert _table_counts(db) == {
            "records": 1, "entities": 1, "aliases": 1, "edges": 1, "ambiguities": 0
        }
        ans = ask("2025年和张三相关的资金往来合计", db_path=db)
        assert ans.value == pytest.approx(200.0)
        assert len(ans.rows) == 1

    def test_failed_relink_leaves_previous_kg_untouched(self, tmp_path, home, monkeypatch):
        path = _three_record_jsonl(tmp_path)
        db = tmp_path / "minekg.db"
        runner = CliRunner()
        out = runner.invoke(app, ["link", "--records", str(path)])
        assert out.exit_code == 0, out.output

        resolved = runner.invoke(
            app, ["resolve", "--records", str(path)], input="n\n"
        )
        assert resolved.exit_code == 0, resolved.output
        snapshot = _db_snapshot(db)
        assert ("person:小张", "小张") in snapshot["aliases"]
        before = ask("2025年和张三相关的资金往来合计", db_path=db)
        assert before.value == pytest.approx(500.0)

        def _boom(*_args, **_kwargs):
            raise RuntimeError("injected write_linkage failure")

        with monkeypatch.context() as m:
            m.setattr(kg, "write_linkage", _boom)
            failed = runner.invoke(app, ["link", "--records", str(path)])
        assert failed.exit_code != 0
        assert _db_snapshot(db) == snapshot
        after = ask("2025年和张三相关的资金往来合计", db_path=db)
        assert after.value == pytest.approx(500.0)
        assert len(after.rows) == 2

        # The same relink without the fault succeeds and rebuilds completely.
        ok = runner.invoke(app, ["link", "--records", str(path)])
        assert ok.exit_code == 0, ok.output
        final = ask("2025年和小张相关的资金往来合计", db_path=db)
        assert final.value == pytest.approx(500.0)
        assert len(final.rows) == 2
        # no temp database left next to the target
        leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
        assert leftovers == []


# ---------------------------------------------------------------------------
# fix-ingest-no-record-overwrite — zero-record ingests never truncate records
# ---------------------------------------------------------------------------


class TestIngestNoRecordOverwrite:
    def test_zero_and_malformed_ingests_keep_previous_records(self, tmp_path, home):
        runner = CliRunner()
        exports = REPO_ROOT / "examples/exports"

        first = runner.invoke(app, ["ingest", str(exports)])
        assert first.exit_code == 0, first.output
        records_file = home / "records.jsonl"
        original = records_file.read_bytes()
        assert original.strip()

        empty_dir = tmp_path / "empty_dir"
        empty_dir.mkdir()
        out = runner.invoke(app, ["ingest", str(empty_dir)])
        assert out.exit_code == 1
        assert str(empty_dir) in out.output
        assert "0 records" in out.output
        assert records_file.read_bytes() == original

        unsupported = tmp_path / "unsupported"
        unsupported.mkdir()
        (unsupported / "readme.xyz").write_text("hello", encoding="utf-8")
        out = runner.invoke(app, ["ingest", str(unsupported)])
        assert out.exit_code == 1
        assert "readme.xyz" in out.output
        assert records_file.read_bytes() == original

        malformed = tmp_path / "malformed"
        malformed.mkdir()
        (malformed / "alipay.csv").write_text("foo,bar\n1,2\n", encoding="utf-8")
        out = runner.invoke(app, ["ingest", str(malformed)])
        assert out.exit_code == 1
        assert "alipay.csv" in out.output
        assert records_file.read_bytes() == original

        again = runner.invoke(app, ["ingest", str(exports)])
        assert again.exit_code == 0, again.output
        assert len([line for line in records_file.read_text("utf-8").splitlines() if line]) == 11

    def test_library_ingest_raises_on_zero_records(self, tmp_path):
        empty_dir = tmp_path / "empty"
        empty_dir.mkdir()
        with pytest.raises(IngestError):
            ingest(empty_dir, out_path=tmp_path / "records.jsonl")
        assert not (tmp_path / "records.jsonl").exists()

    def test_write_failure_keeps_previous_records(self, tmp_path, monkeypatch):
        from minekg import ingest as ingest_mod

        out_path = tmp_path / "records.jsonl"
        out_path.write_text('{"keep": true}\n', encoding="utf-8")
        before = out_path.read_bytes()

        def _boom(*_args, **_kwargs):
            raise OSError("disk full")

        with monkeypatch.context() as m:
            m.setattr(ingest_mod, "to_jsonl", _boom)
            with pytest.raises(OSError):
                ingest(REPO_ROOT / "examples/exports", out_path=out_path)
        assert out_path.read_bytes() == before
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


# ---------------------------------------------------------------------------
# fix-malformed-config-fallback — bad config.json falls back to rule mode
# ---------------------------------------------------------------------------


class TestMalformedConfigFallback:
    @pytest.mark.parametrize(
        "content",
        ["[]", "null", '{"dashscope_api_key": 12345}'],
    )
    def test_config_command_accepts_malformed_json_shapes(
        self, tmp_path, home, content
    ):
        home.joinpath("config.json").write_text(content, encoding="utf-8")
        out = CliRunner().invoke(app, ["config"])
        assert out.exit_code == 0, out.output
        assert "未配置" in out.output
        assert "使用规则模式" in out.output

    def test_link_with_list_config_runs_rule_mode(self, tmp_path, home):
        home.joinpath("config.json").write_text("[]", encoding="utf-8")
        path = tmp_path / "records.jsonl"
        to_jsonl(
            [Record(source=ALIPAY, raw_row="a1", provenance=Provenance("a.csv", 1),
                    counterparty="张三", amount=200.0, ts="2025-01-10")],
            path,
        )
        out = CliRunner().invoke(app, ["link", "--records", str(path)])
        assert out.exit_code == 0, out.output
        assert _table_counts(tmp_path / "minekg.db")["records"] == 1

    def test_missing_and_empty_config_still_rule_mode(self, home):
        out = CliRunner().invoke(app, ["config"])
        assert out.exit_code == 0
        assert "未配置" in out.output and "使用规则模式" in out.output
        home.joinpath("config.json").write_text("{}", encoding="utf-8")
        out = CliRunner().invoke(app, ["config"])
        assert out.exit_code == 0
        assert "未配置" in out.output and "使用规则模式" in out.output

    def test_valid_key_masked_and_shown(self, home):
        home.joinpath("config.json").write_text(
            '{"dashscope_api_key": "sk-test"}', encoding="utf-8"
        )
        plain = CliRunner().invoke(app, ["config"])
        assert plain.exit_code == 0
        assert "sk-test" not in plain.output
        assert "sk-tes***" in plain.output
        shown = CliRunner().invoke(app, ["config", "--show"])
        assert shown.exit_code == 0
        assert "sk-test" in shown.output


# ---------------------------------------------------------------------------
# fix-version-lockstep-v050 — strict lockstep pin for this release
# ---------------------------------------------------------------------------


class TestVersionLockstep:
    def test_every_surface_is_050(self):
        assert __version__ == "0.5.0"
        assert (REPO_ROOT / "VERSION").read_text("utf-8").strip() == "0.5.0"
        pyproject = (REPO_ROOT / "pyproject.toml").read_text("utf-8")
        m = re.search(r'^version = "([^"]+)"', pyproject, re.M)
        assert m and m.group(1) == "0.5.0"

    def test_newest_changelog_heading_equals_version(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text("utf-8")
        headings = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", text, re.M)
        assert headings and headings[0] == __version__

    def test_site_json_surfaces(self):
        site = json.loads((REPO_ROOT / "web/site.json").read_text("utf-8"))
        assert site["meta"]["implementation_version"] == "0.5.0"
        assert site["meta"]["content_version"] == "v0.5.0"
        assert "v0.5.0" in site["footer"]["tag"]["zh"]
        assert "v0.5.0" in site["footer"]["tag"]["en"]
        assert "v0.5.0" in site["demo"]["note"]["zh"]
        assert "v0.5.0" in site["demo"]["note"]["en"]

    def test_demo_record_matches_live_run_and_readmes(self):
        demo = json.loads(
            (REPO_ROOT / "docs/demo-results.json").read_text("utf-8")
        )
        assert demo["version"] == __version__
        proc = subprocess.run(
            [sys.executable, "examples/presentation_demo.py"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=120,
        )
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout) == json.loads(demo["steps"][0]["output"])
        assert json.loads(demo["steps"][0]["output"])["answer"] == "500.00 元"
        zh = (REPO_ROOT / "README.md").read_text("utf-8")
        en = (REPO_ROOT / "README.en.md").read_text("utf-8")
        assert "v0.5.0 的真实规则导入" in zh
        assert "on v0.5.0" in en
        assert "v0.4.0 的真实规则导入" not in zh
        assert "on v0.4.0" not in en

    def test_cli_version(self, home):
        out = CliRunner().invoke(app, ["--version"]).output
        assert "0.5.0" in out
