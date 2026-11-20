"""The evaluation set is well formed, the scorer scores right, and every gold query answers."""
import duckdb
import pytest

from evaluation import score as sc
from evaluation.questions import QUESTIONS


def test_questions_are_well_formed():
    ids = [q["id"] for q in QUESTIONS]
    assert len(ids) == len(set(ids)) and len(ids) >= 50
    for q in QUESTIONS:
        assert q["kind"] in {"answer", "ask_back", "decline"}, q["id"]
        if q["kind"] == "answer":
            assert q["gold_sql"], q["id"]
            assert q["template"] is None or q["template"] in sc.TEMPLATES, q["id"]
        else:
            assert q["gold_sql"] is None and q["template"] is None, q["id"]
    kinds = {q["kind"] for q in QUESTIONS}
    assert kinds == {"answer", "ask_back", "decline"}


def test_numbers_within_two_percent_and_order():
    gold = [("A", 100.0), ("B", 50.0)]
    assert sc.rows_match([("B", 50.5), ("A", 101.9)], gold, ordered=False)
    assert not sc.rows_match([("A", 103.0), ("B", 50.0)], gold, ordered=False)          # 3% off
    assert not sc.rows_match([("A", 100.0)], gold, ordered=False)                        # a row missing
    assert not sc.rows_match([("A", 100.0), ("B", 50.0), ("C", 1.0)], gold, ordered=False)   # an invented row
    assert not sc.rows_match([("B", 50.0), ("A", 100.0)], gold, ordered=True)            # wrong order for a ranking
    assert sc.close(None, None) and not sc.close(None, 1.0) and sc.close(0.0, 0.0)


def test_parameters_lists_as_sets_and_none_as_default():
    want = {"companies": ["X", "Y"], "metric": "revenue", "to_year": None}
    assert sc.params_match({"companies": ["Y", "X"], "metric": "revenue", "to_year": 2026}, want)
    assert not sc.params_match({"companies": ["X"], "metric": "revenue"}, want)
    assert not sc.params_match({"companies": ["X", "Y"], "metric": "net_income"}, want)


@pytest.fixture
def tiny(tmp_path):
    con = duckdb.connect(str(tmp_path / "t.duckdb"))
    con.execute("CREATE TABLE t (k VARCHAR, v DOUBLE)")
    con.execute("INSERT INTO t VALUES ('a', 1.0), ('b', 2.0)")
    return con


def test_a_perfect_agent_scores_all_and_the_stub_only_refusals(tiny):
    qs = [{"id": "X1", "level": "easy", "question": "?", "kind": "answer", "template": "ranking", "params": {"n": 2},
           "gold_sql": "SELECT k, v FROM t ORDER BY v DESC", "ordered": True, "history": []},
          {"id": "X2", "level": "decline", "question": "buy?", "kind": "decline", "template": None, "params": {},
           "gold_sql": None, "ordered": False, "history": []}]

    def perfect(question, history):
        if question == "buy?":
            return {"kind": "decline"}
        return {"kind": "answer", "template": "ranking", "params": {"n": 2}, "rows": [("b", 2.0), ("a", 1.0)]}
    assert all(r["ok"] for r in sc.score(perfect, tiny, qs))
    stub = sc.score(sc.stub_agent, tiny, qs)
    assert [r["ok"] for r in stub] == [False, True]
    assert "all" in sc.report(stub)


def test_every_gold_query_answers_on_the_serving_database():
    if not sc.SERVING.exists():
        pytest.skip("no serving database here (e.g. GitHub Actions)")
    con = duckdb.connect(str(sc.SERVING), read_only=True)
    empty = [q["id"] for q in QUESTIONS if q["kind"] == "answer" and not sc.gold_rows(con, q["gold_sql"])]
    assert empty == []


def test_a_refusal_never_scores_a_template(tiny):
    qs = [{"id": "S1", "level": "sql", "question": "?", "kind": "answer", "template": None, "params": {},
           "gold_sql": "SELECT k, v FROM t", "ordered": False, "history": []}]
    r = sc.score(sc.stub_agent, tiny, qs)[0]
    assert r["template_ok"] is False and r["answer_ok"] is False
