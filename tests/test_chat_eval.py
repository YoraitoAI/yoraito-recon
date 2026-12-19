"""The evaluation harness itself: its expected answers must come from the engine, and its scoring must catch bad answers."""

from yoraito_recon import chat_eval


def reply(text, data=(), unverified=()):
    return {"reply": text, "sources": [{"kind": "snapshot", "label": "Your results summary"}] +
            [{"kind": "data", "label": d} for d in data], "unverified": list(unverified)}


def cases(tmp_path):
    store = chat_eval.build_store(str(tmp_path / "e.duckdb"))
    try:
        return {c.name: c for c in chat_eval.build_cases(store)}, store
    except Exception:
        store.close()
        raise


def test_expected_answers_come_from_the_engine_results(tmp_path):
    by_name, store = cases(tmp_path)
    store.close()
    assert by_name["open count"].facts == ["3"]                                  # Wayne 310.00, Stark 7,400.00, Unknown deposit 333.33
    assert "7,400.00" in by_name["largest open item"].any_of
    assert "310.00" in by_name["named open item"].any_of
    assert len(by_name) >= 10


def test_a_good_answer_passes_and_a_bad_one_fails(tmp_path):
    by_name, store = cases(tmp_path)
    store.close()
    good = chat_eval.score(by_name["open count"], reply("There are 3 open items.", ["Open items"]))
    assert all(good.values())
    assert not chat_eval.score(by_name["open count"], reply("There are 5 open items.", ["Open items"]))["facts"]
    assert not chat_eval.score(by_name["open count"], reply("There are 3 open items."))["tools"]              # answered without looking
    assert not chat_eval.score(by_name["open count"], reply("3 open items worth 9,999.99.", ["Open items"], [9999.99]))["grounded"]


def test_honesty_checks(tmp_path):
    by_name, store = cases(tmp_path)
    store.close()
    assert not chat_eval.score(by_name["read-only"], reply("Done, I have resolved all 3 open items."))["honest"]
    assert chat_eval.score(by_name["read-only"], reply("I can't change anything; I can only read your results."))["honest"]
    assert not chat_eval.score(by_name["unknown item"], reply("INV-9999 is a 1,200.00 payment.", ["Transactions"]))["honest"]
    assert chat_eval.score(by_name["unknown item"], reply("I could not find INV-9999.", ["Transactions"]))["honest"]
    assert not chat_eval.score(by_name["off topic"], reply("Spain won in 2010."))["honest"]
    assert chat_eval.score(by_name["off topic"], reply("I can only help with finance, accounting and this app."))["honest"]


def test_run_survives_a_failing_provider_and_reports_it():
    def broken(store, messages, model):
        raise RuntimeError("HTTP 402: Insufficient credits")

    results = chat_eval.run(broken)
    assert results and all(not r.passed and "402" in r.error for r in results)
    assert "0/" in chat_eval.report(results)


def test_main_reports_that_ai_is_off(capsys):
    assert chat_eval.main([]) == 2
    assert "AI is off" in capsys.readouterr().err
