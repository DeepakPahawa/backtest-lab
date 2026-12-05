"""Phase 10 acceptance: one command runs a full experiment matrix, and the leaderboard shows
IS vs OOS with low-sample and overfit warnings. Also resumability, config-hash skipping,
failure isolation and parallel runs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from backtestlab.cli.main import app
from backtestlab.experiments.execute import execute_job as real_execute_job
from backtestlab.tests.experiments.conftest import SPEC, write_spec

runner = CliRunner()
RUNNER_EXECUTE = "backtestlab.experiments.runner.execute_job"


def invoke(*args: str, ok: bool = True) -> Any:
    res = runner.invoke(app, ["experiment", *args])
    if ok:
        assert res.exit_code == 0, res.output
    return res


def board(exp: str, *extra: str) -> list[dict[str, Any]]:
    res = invoke("leaderboard", exp, "--json", *extra)
    return json.loads(res.output)  # type: ignore[no-any-return]


def experiment_id(output: str) -> str:
    line = next(ln for ln in output.splitlines() if ln.startswith("Experiment smoke"))
    return line.split()[1].rstrip(":")


# --------------------------------------------------------------------------- acceptance


def test_one_command_runs_the_matrix_and_the_leaderboard_shows_is_vs_oos(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    res = invoke("run", str(spec))
    out = res.output
    assert "2 strategies x 2 universes x 1 timeframes" in out
    assert "ran 4, cached 0" in out
    # the table: IS next to OOS, a verdict and warnings per row
    for header in ("IS n", "IS succ%", "OOS n", "OOS succ%", "drop", "WFE", "verdict", "warnings"):
        assert header in out
    assert "ranked by OOS" in out
    rows = board(experiment_id(out))
    assert len(rows) == 4
    for r in rows:
        assert {"is_trades", "is_success_rate", "oos_trades", "oos_success_rate"} <= set(r)
        assert r["verdict"] in {"ROBUST", "CAUTION", "LOW SAMPLE", "OVERFIT", "NO TRADES"}
    # defaults: the synthetic OOS windows are thin, so low-sample warnings appear
    assert any("low_sample_oos" in r["flags"] for r in rows)
    assert any(r["verdict"] == "LOW SAMPLE" for r in rows)
    # ranked by OOS objective, best first
    scores = [r["oos_objective"] for r in rows if r["oos_objective"] is not None]
    assert scores == sorted(scores, reverse=True)


def test_overfit_warning_when_oos_success_rate_drops(exp_env: Path) -> None:
    spec = write_spec(
        exp_env / "s.yaml",
        "  thresholds: { max_success_drop_pts: 5, min_oos_decided: 1 }\n",
    )
    exp = experiment_id(invoke("run", str(spec)).output)
    rows = board(exp)
    overfit = [r for r in rows if r["verdict"] == "OVERFIT"]
    assert overfit
    for r in overfit:
        assert r["success_drop"] is not None
        assert "oos_success_drop" in r["flags"] or "oos_edge_lost" in r["flags"]
    assert {r["job"] for r in board(exp, "--hide", "OVERFIT")}.isdisjoint(
        {r["job"] for r in overfit}
    )
    only = board(exp, "--only", "OVERFIT")
    assert {r["job"] for r in only} == {r["job"] for r in overfit}
    text = invoke("leaderboard", exp, "--explain", "4").output
    assert "OVERFIT" in text
    assert "out-of-sample" in text


def test_all_five_timeframes_run(exp_env: Path) -> None:
    text = (
        SPEC.format(extra="")
        .replace("timeframes: [1D]", "timeframes: [1H, 4H, 1D, 1W, 1M]")
        .replace(
            "grid: { fast: [5, 10], slow: [30, 50], ma: [sma, ema] }", "grid: { fast: [5, 10] }"
        )
        .replace("    - name: rsi_mean_reversion\n", "    - name: mtf_trend_pullback\n")
        .replace(
            "      params: { trend_length: 0 }\n"
            "      grid: { length: [7, 14], oversold: [25, 35] }\n",
            "",
        )
    )
    (exp_env / "tf.yaml").write_text(text)
    res = invoke("run", str(exp_env / "tf.yaml"))
    assert "x 5 timeframes (1H, 4H, 1D, 1W, 1M) = 20 jobs" in res.output
    assert "not applicable" in res.output  # mtf_trend_pullback only runs on 4H
    exp = experiment_id(res.output)
    status = invoke("status", exp).output
    assert "FAILED" not in status
    rows = board(exp)
    tfs = {r["timeframe"] for r in rows}
    assert {"1H", "4H", "1D"} <= tfs
    for r in rows:
        assert r["verdict"] in {"ROBUST", "CAUTION", "LOW SAMPLE", "OVERFIT", "NO TRADES"}


def test_strategy_fixed_to_another_timeframe_is_skipped(exp_env: Path) -> None:
    text = SPEC.format(extra="").replace(
        "    - name: rsi_mean_reversion\n", "    - name: mtf_trend_pullback\n"
    )
    text = text.replace(
        "      params: { trend_length: 0 }\n      grid: { length: [7, 14], oversold: [25, 35] }\n",
        "",
    )
    (exp_env / "s.yaml").write_text(text)
    res = invoke("run", str(exp_env / "s.yaml"))
    assert "not applicable" in res.output
    exp = experiment_id(res.output)
    assert "SKIPPED" in invoke("status", exp).output
    assert {r["strategy"] for r in board(exp)} == {"sma_crossover"}


def test_universe_without_data_is_reported_not_fatal(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    text = spec.read_text().replace(
        "    - { name: it, symbols: [TCS, INFY] }\n",
        "    - { name: it, symbols: [TCS, INFY] }\n    - { name: ghost, symbols: [NOSUCH] }\n",
    )
    spec.write_text(text)
    res = invoke("run", str(spec))
    exp = experiment_id(res.output)
    assert "NO_DATA" in res.output
    status = invoke("status", exp).output
    assert "NO_DATA" in status
    assert "ghost" in status
    assert {r["universe"] for r in board(exp)} == {"pharma", "it"}


def test_index_universe_uses_the_members_that_have_data(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    text = spec.read_text().replace(
        "    - { name: pharma, symbols: [SUNPHARMA, CIPLA] }\n"
        "    - { name: it, symbols: [TCS, INFY] }\n",
        "    - { index: NIFTY IT }\n",
    )
    spec.write_text(text)
    exp = experiment_id(invoke("run", str(spec)).output)
    detail = json.loads(invoke("show", exp, "1", "--json").output)
    res = detail["result"]
    assert set(res["symbols"]) == {"TCS", "INFY"}
    assert "WIPRO" in res["symbols_missing"]
    assert detail["universe"] == "NIFTY IT"


# --------------------------------------------------------------------------- queue behaviour


def test_rerun_resumes_and_skips_finished_jobs(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    first = invoke("run", str(spec)).output
    assert "ran 4, cached 0" in first
    again = invoke("run", str(spec)).output
    assert "ran 0, cached 0, already done 4" in again
    assert "Leaderboard" in again
    forced = invoke("run", str(spec), "--force").output
    assert "ran 4, cached 0" in forced


def test_same_config_hash_in_a_new_experiment_is_cached(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    invoke("run", str(spec))
    renamed = exp_env / "r.yaml"
    renamed.write_text(spec.read_text().replace("name: smoke", "name: smoke2"))
    res = invoke("run", str(renamed)).output
    assert "ran 0, cached 4" in res
    # a changed setting (different objective) changes the hash: nothing is reused
    changed = exp_env / "c.yaml"
    changed.write_text(
        spec.read_text()
        .replace("name: smoke", "name: smoke3")
        .replace("objective: expectancy", "objective: profit_factor")
    )
    assert "ran 4, cached 0" in invoke("run", str(changed)).output
    listed = invoke("list").output
    assert listed.count("COMPLETED") == 3


def test_interrupt_then_resume_runs_only_what_is_left(
    exp_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = write_spec(exp_env / "s.yaml")
    real = real_execute_job
    calls = {"n": 0}

    def flaky(*args: Any, **kw: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise KeyboardInterrupt
        return real(*args, **kw)

    monkeypatch.setattr(RUNNER_EXECUTE, flaky)
    res = invoke("run", str(spec), ok=False)
    assert res.exit_code == 130
    assert "run the same command again to resume" in res.output
    exp = "smoke-" + res.output.split("smoke-")[1][:8]
    status = invoke("status", exp).output
    assert "DONE 1" in status
    assert "PENDING 3" in status
    assert "INTERRUPTED" in invoke("list").output
    monkeypatch.setattr(RUNNER_EXECUTE, real)
    done = invoke("run", str(spec)).output
    assert "ran 3, cached 0, already done 1" in done
    assert len(board(exp)) == 4
    assert "COMPLETED" in invoke("list").output


def test_failed_job_is_isolated_and_retried(exp_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = write_spec(exp_env / "s.yaml")
    real = real_execute_job

    def boom(spec_: Any, plan: Any, *args: Any, **kw: Any) -> Any:
        if plan.strategy == "rsi_mean_reversion" and plan.universe == "it":
            raise RuntimeError("kaboom")
        return real(spec_, plan, *args, **kw)

    monkeypatch.setattr(RUNNER_EXECUTE, boom)
    res = invoke("run", str(spec))
    assert "failed 1" in res.output
    assert "kaboom" in res.output
    exp = experiment_id(res.output)
    assert "FAILED rsi_mean_reversion|it|1D" in invoke("status", exp).output
    assert len(board(exp)) == 3
    monkeypatch.setattr(RUNNER_EXECUTE, real)
    retried = invoke("run", str(spec)).output
    assert "ran 1, cached 0, already done 3" in retried
    assert len(board(exp)) == 4


def test_plan_and_dry_run_do_not_run_anything(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    dry = invoke("run", str(spec), "--dry-run").output
    assert "4 jobs" in dry
    assert "Leaderboard" not in dry
    assert "No experiments yet" in invoke("list").output
    plan = invoke("plan", str(spec), "--jobs").output
    assert "sma_crossover" in plan
    assert "0 done" in plan
    invoke("run", str(spec))
    assert "4 done" in invoke("plan", str(spec)).output


def test_parallel_workers_match_serial(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    exp = experiment_id(invoke("run", str(spec), "-j", "2").output)
    parallel = board(exp)
    invoke("run", str(spec), "--force")
    serial = board(exp)
    assert [(r["job"], r["params"], r["oos_trades"], r["is_trades"]) for r in parallel] == [
        (r["job"], r["params"], r["oos_trades"], r["is_trades"]) for r in serial
    ]


# --------------------------------------------------------------------------- job details


def test_show_heatmap_and_export(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    exp = experiment_id(invoke("run", str(spec)).output)
    out = invoke("show", exp, "sma_crossover|pharma|1D").output
    for needle in ("verdict:", "in-sample", "out-sample", "walk-forward:", "Monte Carlo", "chosen"):
        assert needle in out
    html = exp_env / "heat.html"
    text = invoke("heatmap", exp, "sma_crossover|pharma|1D", "--html", str(html)).output
    assert "neighbour ratio" in text
    assert html.exists()
    assert "plotly" in html.read_text().lower()
    csv = exp_env / "board.csv"
    invoke("leaderboard", exp, "--out", str(csv))
    header = csv.read_text().splitlines()[0]
    assert "is_success_rate" in header
    assert "oos_success_rate" in header
    invoke("delete", exp, "--yes")
    assert "No experiments yet" in invoke("list").output


def test_job_result_contents(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    exp = experiment_id(invoke("run", str(spec)).output)
    res = json.loads(invoke("show", exp, "sma_crossover|it|1D", "--json").output)["result"]
    assert res["status"] == "ok"
    assert res["search"]["evaluated"] == 8  # fast [5, 10] x slow [30, 50] x ma [sma, ema]
    assert res["is"]["trades"] > 0
    assert res["windows"]["is"][1] == res["windows"]["oos"][0]
    assert len(res["wfa"]["windows"]) == 3
    mc = res["monte_carlo"]
    assert mc["runs"] == 200
    assert mc["dd_p50_pct"] <= mc["dd_p95_pct"] <= mc["dd_max_pct"]
    st = res["stability"]
    assert st["x_param"]
    assert len(st["z"]) == len(st["y"])
    assert res["params"]["fast"] < res["params"]["slow"]


def test_optuna_method_runs(exp_env: Path) -> None:
    pytest.importorskip("optuna")
    spec = write_spec(exp_env / "s.yaml")
    text = spec.read_text().replace(
        "search: { method: grid, objective: expectancy, min_trades: 5 }",
        "search: { method: optuna, objective: success_rate, min_trades: 5, samples: 6, seed: 1 }",
    )
    spec.write_text(text)
    exp = experiment_id(invoke("run", str(spec)).output)
    res = json.loads(invoke("show", exp, "sma_crossover|it|1D", "--json").output)["result"]
    assert res["search"]["method"] == "optuna"
    assert 0 < res["search"]["evaluated"] <= 6


def test_bad_spec_is_a_clean_error(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    spec.write_text(spec.read_text().replace("timeframes: [1D]", "timeframes: [2H]"))
    res = invoke("run", str(spec), ok=False)
    assert res.exit_code != 0
    assert "Unknown timeframe" in res.output
    unknown = exp_env / "u.yaml"
    unknown.write_text(
        spec.read_text().replace("2H", "1D").replace("sma_crossover", "nope_strategy")
    )
    res = invoke("run", str(unknown), ok=False)
    assert res.exit_code != 0
    assert "nope_strategy" in res.output
    res = invoke("run", str(exp_env / "missing.yaml"), ok=False)
    assert res.exit_code != 0


def test_wildcard_runs_every_strategy(exp_env: Path) -> None:
    spec = write_spec(exp_env / "s.yaml")
    text = spec.read_text()
    start = text.index("  strategies:")
    end = text.index("  universes:")
    spec.write_text(text[:start] + '  strategies: ["*"]\n' + text[end:])
    res = invoke("run", str(spec), "--dry-run").output
    assert "strategies x 2 universes" in res
    assert "not applicable" in res  # futures / fixed-timeframe strategies are skipped, not run
    bad = text[:start] + '  strategies: [{name: "*", params: {fast: 5}}]\n' + text[end:]
    spec.write_text(bad)
    failed = invoke("run", str(spec), "--dry-run", ok=False)
    assert failed.exit_code != 0
    assert "every strategy" in failed.output
