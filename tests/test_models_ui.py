"""Tests for the CodeMatch 3.0 /models/ UI route (historical CSV upload & walk-forward backtest)."""
import io


def test_models_page_and_csv_upload_backtest(client):
    # Empty state renders cleanly
    rv = client.get("/models/")
    assert rv.status_code == 200
    html = rv.get_data(as_text=True)
    assert "Independent Football Models &amp; Backtest (v5.0)" in html
    assert "No historical matches imported yet" in html

    # Upload a 15-match CSV and verify backtest renders
    lines = ["Div,Date,HomeTeam,AwayTeam,FTHG,FTAG,B365H,B365D,B365A,PSCH,PSCD,PSCA"]
    teams = [
        ("StrongFC", "WeakFC", 3, 0, 1.40, 4.80, 8.00),
        ("WeakFC", "StrongFC", 0, 2, 7.50, 4.50, 1.45),
        ("MidFC", "WeakFC", 2, 1, 1.75, 3.60, 4.80),
        ("StrongFC", "MidFC", 2, 0, 1.65, 3.80, 5.20),
    ]
    for i in range(15):
        h, a, hg, ag, oh, od, oa = teams[i % 4]
        lines.append(f"E0,{i+1:02d}/09/2024,{h},{a},{hg},{ag},{oh},{od},{oa},{oh},{od},{oa}")
    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")

    rv_up = client.post(
        "/models/upload",
        data={"league_code": "E0", "season": "2425", "file": (io.BytesIO(csv_bytes), "e0.csv")},
        content_type="multipart/form-data",
    )
    assert rv_up.status_code == 200
    up_html = rv_up.get_data(as_text=True)
    assert "Imported 15 historical matches for E0 (2425)." in up_html

    rv_bt = client.get("/models/?league=E0&warmup=8&min_ev=1")
    assert rv_bt.status_code == 200
    bt_html = rv_bt.get_data(as_text=True)
    assert "Model Brier" in bt_html
    assert "Model Log-Loss" in bt_html
    assert "Brier Skill Score" in bt_html
