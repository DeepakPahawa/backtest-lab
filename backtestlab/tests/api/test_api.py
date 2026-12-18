"""The HTTP API end to end: catalogue, universes, backtest jobs, results, leaderboards."""

from __future__ import annotations

from typing import Any

from backtestlab.tests.api.conftest import Api

IT = {"industries": ["Information Technology"]}


def test_openapi_documents_every_area(api: Api) -> None:
    spec = api.client.get("/openapi.json").json()
    paths = set(spec["paths"])
    for p in (
        "/plugins",
        "/instruments",
        "/universes/resolve",
        "/industries",
        "/data/fetch",
        "/data/status",
        "/backtests",
        "/backtests/{run_id}/trades",
        "/backtests/{run_id}/metrics",
        "/backtests/{run_id}/equity",
        "/experiments",
        "/leaderboard",
        "/patterns/scan",
        "/jobs/{job_id}",
    ):
        assert p in paths, p
    assert api.client.get("/docs").status_code == 200


def test_plugins_have_param_schemas(api: Api) -> None:
    out = api.client.get("/plugins").json()
    rsi = next(s for s in out["strategies"] if s["name"] == "rsi_mean_reversion")
    assert rsi["params_schema"]["properties"]["length"]["default"] == 14
    assert rsi["search_space"]["length"]["step"] == 1
    assert {"zerodha", "none"} <= {c["name"] for c in out["cost_models"]}
    assert any(p["name"] == "double_top" for p in out["patterns"])
    assert api.client.get("/plugins/strategies/nope").status_code == 404


def test_instruments_industries_and_universe_resolution(api: Api) -> None:
    inst = api.client.get("/instruments", params={"q": "tcs"}).json()
    assert [i["tradingsymbol"] for i in inst["items"]] == ["TCS"]
    names = {i["name"] for i in api.client.get("/industries").json()}
    assert "Information Technology" in names
    res = api.client.post("/universes/resolve", json=IT, params={"timeframes": ["4H", "1D"]}).json()
    got = {i["symbol"]: i for i in res["items"]}
    assert {"TCS", "INFY", "HCLTECH", "WIPRO"} <= set(got)
    assert got["TCS"]["data"]["4H"] > 0
    assert got["TCS"]["industry"] == "Information Technology"
    assert api.client.post("/universes/resolve", json={}).status_code == 422


def test_data_status_and_kite_without_credentials(api: Api) -> None:
    status = api.client.get("/data/status").json()
    assert status["kite"]["logged_in"] is False
    assert status["series_count"] == 8  # 4 symbols x (1H, 1D)
    bars = api.client.get("/data/bars", params={"symbol": "TCS", "timeframe": "4H", "limit": 5})
    assert bars.status_code == 200
    assert len(bars.json()) == 5
    assert api.client.get("/data/bars", params={"symbol": "NOPE"}).status_code == 404
    fetch = api.client.post("/data/fetch", json={"universe": {"symbols": ["TCS"]}})
    assert fetch.status_code == 409
    assert api.client.get("/data/quality", params={"symbol": "TCS"}).json()["series_checked"] == 2


def test_acceptance_rsi_mean_reversion_on_it_industry_4h(api: Api) -> None:
    resp = api.client.post(
        "/backtests",
        json={
            "strategy": "rsi_mean_reversion",
            "params": {"trend_length": 0},
            "universe": IT,
            "timeframes": ["4H"],
            "start": "2022-06-01",
        },
    )
    assert resp.status_code == 202, resp.text
    job = api.wait(resp.json())
    assert job["status"] == "DONE", job
    run = job["result"]["runs"][0]
    assert run["timeframe"] == "4H"
    assert run["symbols"] == 4
    assert run["trades"] > 0
    rid = run["run_id"]

    detail = api.client.get(f"/backtests/{rid}").json()
    assert detail["status"] == "COMPLETED"
    assert detail["overall"]["success_rate"] == run["success_rate"]
    assert detail["overall"]["trades"] == run["trades"]
    for key in ("profit_factor", "expectancy", "max_drawdown_pct", "cagr_pct"):
        assert key in detail["overall"]

    trades = api.client.get(f"/backtests/{rid}/trades").json()
    assert len(trades) == run["trades"]
    assert {t["outcome"] for t in trades} <= {"SUCCESS", "FAILURE", "BREAKEVEN"}
    assert {t["industry"] for t in trades} == {"Information Technology"}
    # timestamps stay in IST (09:15 session open), not UTC
    assert trades[0]["entry_time"].endswith("+05:30")
    only = api.client.get(f"/backtests/{rid}/trades", params={"outcome": "success"}).json()
    assert all(t["outcome"] == "SUCCESS" for t in only)

    eq = api.client.get(f"/backtests/{rid}/equity").json()["points"]
    assert eq
    assert {"time", "equity", "drawdown_pct"} <= set(eq[0])
    assert min(p["drawdown_pct"] for p in eq) <= 0

    metrics = api.client.get(f"/backtests/{rid}/metrics", params={"scope": "symbol"}).json()
    assert {m["scope_key"] for m in metrics} <= {"TCS", "INFY", "HCLTECH", "WIPRO"}

    sym = trades[0]["symbol"]
    chart = api.client.get(f"/backtests/{rid}/chart", params={"symbol": sym}).json()
    assert chart["timeframe"] == "4H"
    assert chart["bars"]
    assert chart["bars"][0]["time"].endswith("+05:30")
    assert chart["trades"][0]["entry_time"][-6:] == "+05:30"
    assert {i["name"] for i in chart["indicators"]} >= {"rsi"}
    assert chart["trades"]
    assert isinstance(chart["patterns"], list)

    board = api.client.get("/leaderboard", params={"group_by": ["industry", "timeframe"]}).json()
    row = next(r for r in board if r["timeframe"] == "4H")
    assert row["industry"] == "Information Technology"
    assert row["trades"] == run["trades"]

    listed = api.client.get("/backtests").json()
    assert [r["id"] for r in listed] == [rid]
    assert api.client.delete(f"/backtests/{rid}").status_code == 204
    assert api.client.get(f"/backtests/{rid}").status_code == 404


def test_backtest_request_errors_are_4xx_not_failed_jobs(api: Api) -> None:
    base: dict[str, Any] = {"strategy": "rsi_mean_reversion", "universe": IT, "timeframes": ["1D"]}
    r = api.client.post("/backtests", json=base | {"strategy": "nope"})
    assert r.status_code == 404
    r = api.client.post("/backtests", json=base | {"params": {"length": 1}})
    assert r.status_code == 422
    assert "length" in r.json()["detail"]
    r = api.client.post("/backtests", json=base | {"timeframes": ["2H"]})
    assert r.status_code == 422
    r = api.client.post("/backtests", json=base | {"universe": {}})
    assert r.status_code == 422
    r = api.client.post("/backtests", json=base | {"costs": {"cost_model": "nope"}})
    assert r.status_code == 422
    r = api.client.post("/backtests", json=base | {"bogus": 1})
    assert r.status_code == 422


def test_missing_data_is_a_clear_failed_job(api: Api) -> None:
    r = api.client.post(
        "/backtests",
        json={
            "strategy": "rsi_mean_reversion",
            "universe": {"symbols": ["RELIANCE"]},
            "timeframes": ["1W"],
        },
    )
    job = api.wait(r.json())
    assert job["status"] == "FAILED"
    assert "No stored" in job["error"]


def test_costs_and_sizing_change_the_result(api: Api) -> None:
    def run(**extra: Any) -> dict[str, Any]:
        body = {
            "strategy": "sma_crossover",
            "universe": {"symbols": ["TCS"]},
            "timeframes": ["1D"],
        } | extra
        job = api.wait(api.client.post("/backtests", json=body).json())
        assert job["status"] == "DONE", job
        return job["result"]["runs"][0]  # type: ignore[no-any-return]

    free = run(costs={"cost_model": "none"})
    paid = run(
        costs={
            "cost_model": "zerodha",
            "slippage_model": "fixed_bps",
            "slippage_params": {"bps": 20},
        }
    )
    assert paid["net_pnl"] < free["net_pnl"]


def test_pattern_scan_and_stats(api: Api) -> None:
    r = api.client.post(
        "/patterns/scan",
        json={"universe": IT, "timeframe": "1D", "kind": "all", "since": "2023-01-01"},
    )
    assert r.status_code == 202
    job = api.wait(r.json())
    assert job["status"] == "DONE", job
    assert job["result"]["symbols_scanned"] == 4
    stored = api.client.get("/patterns", params={"timeframe": "1D", "limit": 5000}).json()
    assert len(stored) == job["result"]["count"]
    stats = api.client.get("/patterns/stats", params={"by": ["pattern"]}).json()
    assert stats == [] or {"pattern", "n", "success_rate"} <= set(stats[0])
    assert api.client.get("/patterns/stats", params={"by": ["bogus"]}).status_code == 422


def test_experiment_plan_run_and_leaderboard(api: Api) -> None:
    spec = {
        "name": "api-test",
        "start": "2022-03-01",
        "end": "2024-06-28",
        "strategies": ["rsi_mean_reversion"],
        "universes": [{"name": "it", "symbols": ["TCS", "INFY", "HCLTECH", "WIPRO"]}],
        "timeframes": ["1D"],
        "walk_forward": {"enabled": False},
        "monte_carlo": {"enabled": False},
    }
    plan = api.client.post("/experiments/plan", json={"spec": spec}).json()
    assert plan["runnable"] == 1
    r = api.client.post("/experiments", json={"spec": spec})
    assert r.status_code == 202, r.text
    job = api.wait(r.json())
    assert job["status"] == "DONE", job
    exp_id = job["result"]["experiment_id"]
    assert [e["id"] for e in api.client.get("/experiments").json()] == [exp_id]
    assert api.client.get(f"/experiments/{exp_id}").json()["counts"]
    board = api.client.get(f"/experiments/{exp_id}/leaderboard").json()
    assert len(board) == 1
    assert board[0]["strategy"] == "rsi_mean_reversion"
    assert (
        api.client.get(f"/experiments/{exp_id}/leaderboard", params={"sort": "x"}).status_code
        == 422
    )
    assert api.client.post("/experiments/plan", json={"spec": {"name": "x"}}).status_code == 422


def test_unknown_job_is_404(api: Api) -> None:
    assert api.client.get("/jobs/doesnotexist").status_code == 404
    assert api.client.get("/jobs").json() == []


def test_volume_profile_symbols_and_profile(api: Api) -> None:
    syms = {s["symbol"]: s for s in api.client.get("/volume-profile/symbols").json()}
    assert set(syms) >= {"TCS", "INFY"}
    assert syms["TCS"]["has_1h"] is True
    r = api.client.get("/volume-profile", params={"symbol": "tcs", "period": "month", "count": 3})
    assert r.status_code == 200
    body = r.json()
    assert body["symbol"] == "TCS"
    assert [p["source"] for p in body["profiles"]] == ["1H", "1H", "1H"]
    assert body["levels"]["poc"] == body["profiles"][-1]["poc"]  # 2024 data: all complete
    assert api.client.get("/volume-profile", params={"symbol": "NOPE"}).status_code == 404
    assert (
        api.client.get("/volume-profile", params={"symbol": "TCS", "count": 0}).status_code == 422
    )


def test_ema_vp_cross_page(api: Api) -> None:
    syms = {s["symbol"]: s for s in api.client.get("/ema-vp-cross/symbols").json()}
    assert set(syms) >= {"TCS", "INFY"}
    loose = {"min_turnover": 0, "min_price": 0, "os_level": 100, "use_div": 0, "vol_mult": 0}
    r = api.client.post(
        "/ema-vp-cross", json={"symbol": "tcs", "strategy_params": loose, "start_year": 2023}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["symbol"] == "TCS"
    assert body["first_day"] >= "2023-01-01"
    assert body["bars"]
    assert body["crosses"]
    assert {"ema_fast", "ema_slow", "poc", "val", "vah"} <= set(body["bars"][0])
    assert int(body["summary"]["trades"]) == len(body["trades"])
    go = [c["time"] for c in body["crosses"] if c["go"]]
    # each trade is entered at the open after a "go" cross
    assert all(any(g < t["entry_time"] for g in go) for t in body["trades"])
    assert api.client.post("/ema-vp-cross", json={"symbol": "NOPE"}).status_code == 404
    bad = {"symbol": "TCS", "strategy_params": {"fast": 1}}
    assert api.client.post("/ema-vp-cross", json=bad).status_code == 422
