"""Focused regression tests for the v0.4.0 fixes.

Each test pins one defect found at tag v0.3.0 (see CHANGELOG [0.4.0]):
duplicate record edges double-counting money and provenance, 0-based
provenance line numbers, ask answering the wrong intent / fabricating an
average, and the READMEs calling the shipped interactive resolve unshipped.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import pytest

from minekg import ALIPAY, NOTES, WECHAT, Provenance, Record, __version__, to_jsonl
from minekg import kg, ner
from minekg.ask import ask
from minekg.linkage import link
from minekg.sources import alipay, bank, notes, wechat

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "minekg_home"
    h.mkdir()
    monkeypatch.setenv("MINEKG_HOME", str(h))
    return h


def _build_kg(tmp_path, records):
    """Link records, write the KG next to records.jsonl; return (records_path, db)."""
    records_path = tmp_path / "records.jsonl"
    db = tmp_path / "minekg.db"
    to_jsonl(records, records_path)
    ner.extract_many(records)
    result = link(records)
    kg.reset_db(db)
    kg.write_records(records, db)
    kg.write_linkage(result, db)
    return records_path, db


# ---------------------------------------------------------------------------
# fix-duplicate-record-edges — one record is one KG row
# ---------------------------------------------------------------------------


class TestDuplicateRecordEdges:
    def _record(self):
        # The counterparty is the full name; the body uses the colloquial
        # form. Both fold onto person:张三.
        return Record(
            source=ALIPAY,
            raw_row="a1",
            provenance=Provenance("a.csv", 5),
            counterparty="张三",
            amount=200.0,
            ts="2025-01-10",
            content="小张代付",
        )

    def test_one_edge_per_record_per_canonical(self):
        records = [self._record()]
        ner.extract_many(records)
        forms = {e.surface_form for e in records[0].entities if e.type == "person"}
        assert {"张三", "小张"} <= forms
        result = link(records)
        assert result.edges == [(records[0].record_id, "person:张三")]

    def test_sum_and_provenance_not_doubled(self, tmp_path):
        _, db = _build_kg(tmp_path, [self._record()])
        ans = ask("2025 年和小张相关的资金往来合计", db_path=db)
        assert ans.canonical_id == "person:张三"
        assert ans.value == pytest.approx(200.0)
        assert len(ans.rows) == 1
        assert "共 1 条记录" in ans.note

    def test_link_report_counts_real_rows(self, tmp_path):
        from typer.testing import CliRunner

        from minekg.cli import app

        records_path, db = _build_kg(tmp_path, [self._record()])
        out = CliRunner().invoke(app, ["link", "--records", str(records_path)])
        assert out.exit_code == 0, out.output
        conn = kg.connect(db)
        try:
            count = conn.execute(
                "SELECT COUNT(*) FROM edges WHERE canonical_id = 'person:张三'"
            ).fetchone()[0]
        finally:
            conn.close()
        assert count == 1


# ---------------------------------------------------------------------------
# fix-provenance-line-numbers — 1-based in every adapter
# ---------------------------------------------------------------------------


class TestProvenanceLineNumbers:
    def test_notes_first_line_is_line_one(self, tmp_path):
        p = tmp_path / "n.md"
        p.write_text("2025-01-15 和小张吃饭\n", encoding="utf-8")
        records = notes.parse(p)
        assert [r.provenance.line for r in records] == [1]

    def test_notes_skipped_lines_keep_true_position(self, tmp_path):
        p = tmp_path / "n.md"
        p.write_text("# 标题\n\n2025-01-15 小张吃饭\n", encoding="utf-8")
        records = notes.parse(p)
        assert records[0].content == "标题"
        assert records[0].provenance.line == 1
        assert records[1].provenance.line == 3

    def test_wechat_block_line_one(self, tmp_path):
        p = tmp_path / "w.txt"
        p.write_text("2025-01-10 12:30:00 小张\n你好\n", encoding="utf-8")
        assert wechat.parse(p)[0].provenance.line == 1

    def test_bank_date_line_is_true_position(self):
        lines = [
            "招商银行 交易明细",
            "账户 1234",
            "交易日期 摘要 交易对方 金额",
            "2023-01-15 转账 张三 200.00",
        ]
        assert bank.parse_lines(lines, "b.pdf")[0].provenance.line == 4

    def test_alipay_stays_one_based(self, tmp_path):
        p = tmp_path / "a.csv"
        p.write_text(
            "支付宝 回单\n查询时间\n"
            "交易号,交易创建时间,交易对方,金额（元）,收/支,交易状态\n"
            "1,2025-01-10,张三,200.00,收入,交易成功\n",
            encoding="utf-8",
        )
        assert alipay.parse(p)[0].provenance.line == 4


# ---------------------------------------------------------------------------
# fix-ask-answer-intents — count phrasing wins, empty average is not 0.00
# ---------------------------------------------------------------------------


def _two_amounts():
    year = datetime.now().year
    return [
        Record(source=ALIPAY, raw_row="a1", provenance=Provenance("a", 1),
               counterparty="张三", amount=200.0, ts=f"{year}-01-10"),
        Record(source=ALIPAY, raw_row="a2", provenance=Provenance("a", 2),
               counterparty="张三", amount=300.0, ts=f"{year}-03-15"),
    ]


class TestAskIntents:
    def test_duoshao_tiao_is_a_count(self, tmp_path):
        _, db = _build_kg(tmp_path, _two_amounts())
        ans = ask("今年和张三相关的资金往来有多少条", db_path=db)
        assert ans.unit == "条"
        assert ans.value == 2.0
        assert "条记录" in ans.answer

    def test_sum_question_still_sums(self, tmp_path):
        _, db = _build_kg(tmp_path, _two_amounts())
        ans = ask("今年和张三相关的资金往来合计", db_path=db)
        assert ans.unit == "元"
        assert ans.value == pytest.approx(500.0)

    def test_empty_average_does_not_fabricate_zero(self, tmp_path):
        records = [
            Record(source=NOTES, raw_row="n1", provenance=Provenance("n.md", 3),
                   content="2025-01-15 和小张吃饭", ts="2025-01-15"),
        ]
        _, db = _build_kg(tmp_path, records)
        ans = ask("2025 年和小张相关的平均金额", db_path=db)
        assert ans.value is None
        assert ans.rows == []
        assert "0.00" not in ans.answer
        assert "无法计算平均值" in ans.answer


# ---------------------------------------------------------------------------
# fix-readme-resolve-claims — docs match the shipped resolve
# ---------------------------------------------------------------------------


class TestReadmeResolveClaims:
    def test_stub_sentences_are_gone(self):
        zh = (REPO_ROOT / "README.md").read_text("utf-8")
        en = (REPO_ROOT / "README.en.md").read_text("utf-8")
        assert "只打印后续功能提示" not in zh
        assert "prints a future-feature notice" not in en

    def test_roadmap_splits_shipped_from_future(self):
        zh = (REPO_ROOT / "README.md").read_text("utf-8")
        en = (REPO_ROOT / "README.en.md").read_text("utf-8")
        assert "- [x] 交互式 resolve" in zh
        assert "- [ ] 更多银行解析器" in zh
        assert "- [x] Interactive resolve" in en
        assert "- [ ] More bank parsers" in en

    def test_resolve_actually_actions_the_flagged_pair(self, tmp_path):
        from typer.testing import CliRunner

        from minekg.cli import app

        records_path, db = _build_kg(
            tmp_path,
            [
                Record(source=ALIPAY, raw_row="a1", provenance=Provenance("a", 1),
                       counterparty="张三", amount=200.0, ts="2025-01-10"),
                Record(source=WECHAT, raw_row="w1", provenance=Provenance("w", 1),
                       counterparty="小张", content="和小张吃饭"),
            ],
        )
        before = kg.connect(db).execute(
            "SELECT COUNT(*) FROM ambiguities"
        ).fetchone()[0]
        assert before == 1
        out = CliRunner().invoke(
            app, ["resolve", "--records", str(records_path)], input="y\n"
        )
        assert out.exit_code == 0, out.output
        after = kg.connect(db).execute(
            "SELECT COUNT(*) FROM ambiguities"
        ).fetchone()[0]
        assert after == 0


# ---------------------------------------------------------------------------
# version lockstep surfaces
#
# These assertions follow the current package version instead of a frozen
# number; tests/test_v050_fixes.py carries the strict version pin so this file
# never goes stale on the next bump.
# ---------------------------------------------------------------------------


class TestVersionLockstep:
    def test_every_surface_matches_package_version(self):
        from minekg import __version__ as v

        assert (REPO_ROOT / "VERSION").read_text("utf-8").strip() == v
        pyproject = (REPO_ROOT / "pyproject.toml").read_text("utf-8")
        m = re.search(r'^version = "([^"]+)"', pyproject, re.M)
        assert m and m.group(1) == v

    def test_newest_changelog_heading_equals_version(self):
        text = (REPO_ROOT / "CHANGELOG.md").read_text("utf-8")
        headings = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", text, re.M)
        assert headings and headings[0] == __version__

    def test_site_json_surfaces(self):
        from minekg import __version__ as v

        site = json.loads((REPO_ROOT / "web/site.json").read_text("utf-8"))
        assert site["meta"]["implementation_version"] == v
        assert site["meta"]["content_version"] == f"v{v}"
        assert f"v{v}" in site["footer"]["tag"]["zh"]
        assert f"v{v}" in site["footer"]["tag"]["en"]
        assert f"v{v}" in site["demo"]["note"]["zh"]
        assert f"v{v}" in site["demo"]["note"]["en"]

    def test_demo_record_and_readmes_match(self):
        from minekg import __version__ as v

        demo = json.loads(
            (REPO_ROOT / "docs/demo-results.json").read_text("utf-8")
        )
        assert demo["version"] == __version__
        assert json.loads(demo["steps"][0]["output"])["answer"] == "500.00 元"
        zh = (REPO_ROOT / "README.md").read_text("utf-8")
        en = (REPO_ROOT / "README.en.md").read_text("utf-8")
        assert f"v{v} 的真实规则导入" in zh
        assert f"on v{v}" in en
        assert "v0.3.0 的真实规则导入" not in zh
        assert "on v0.3.0" not in en

    def test_cli_version(self, home):
        from typer.testing import CliRunner

        from minekg.cli import app

        out = CliRunner().invoke(app, ["--version"]).output
        assert __version__ in out
