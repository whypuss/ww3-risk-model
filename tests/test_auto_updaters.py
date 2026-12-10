"""Offline unit tests for automated protests_updater and structural_updater pipelines.

Zero network calls: all external feeds are deterministically mocked.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from scripts.fetchers.protests_updater import (
    build_protests_snapshot,
    parse_gdelt_protests_and_conflicts,
    run_protests_updater,
)
from scripts.fetchers.structural_updater import (
    compute_indicator_updates,
    run_structural_updater,
)
from ww3_risk.dashboard import build_dashboard
from ww3_risk.indicators import ScenarioData


def _make_gdelt_row(
    *,
    sqldate: str = "20261210",
    event_code: str = "141",
    root_code: str = "14",
    quad_class: str = "3",
    cc: str = "FR",
    location: str = "Paris, France",
    url: str = "https://www.reuters.com/world/europe/paris-protest",
) -> str:
    cols = [""] * 61
    cols[0] = "100001"
    cols[1] = sqldate
    cols[26] = event_code
    cols[28] = root_code
    cols[29] = quad_class
    cols[34] = "-3.5"
    cols[51] = cc
    cols[52] = location
    cols[53] = cc
    cols[60] = url
    return "\t".join(cols)


def test_protests_updater_parses_aggregates_and_verifies_sources(tmp_path):
    """Verify GDELT protest aggregation, multi-domain verification, and theater conflict tracking."""
    rows = [
        # France: 2 independent sources + violent protest -> severe & verified
        _make_gdelt_row(event_code="145", cc="FR", location="Paris, France", url="https://www.reuters.com/a"),
        _make_gdelt_row(event_code="145", cc="FR", location="Lyon, France", url="https://www.france24.com/b"),
        _make_gdelt_row(event_code="143", cc="FR", location="Marseille, France", url="https://www.lemonde.fr/c"),
        # US: 2 sources -> verified
        _make_gdelt_row(event_code="141", cc="US", location="New York, US", url="https://apnews.com/1"),
        _make_gdelt_row(event_code="141", cc="US", location="Chicago, US", url="https://www.bbc.com/2"),
        # India: 1 source -> single
        _make_gdelt_row(event_code="144", cc="IN", location="New Delhi, India", url="https://www.thehindu.com/1"),
        # Germany: 1 source -> single
        _make_gdelt_row(event_code="141", cc="GM", location="Berlin, Germany", url="https://www.dw.com/1"),
        # UK: 1 source -> single
        _make_gdelt_row(event_code="143", cc="UK", location="London, UK", url="https://www.theguardian.com/1"),
        # Country without valid URL must be excluded
        _make_gdelt_row(event_code="141", cc="BR", location="Rio, Brazil", url=""),
        # Armed conflict events in Ukraine & Middle East theaters
        _make_gdelt_row(event_code="190", root_code="19", quad_class="4", cc="UP", location="Kyiv", url="https://kyivindependent.com/1"),
        _make_gdelt_row(event_code="195", root_code="19", quad_class="4", cc="IS", location="Haifa", url="https://www.timesofisrael.com/1"),
    ]
    ts = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
    samples = [(ts, "\n".join(rows))]

    out_path = tmp_path / "protests_snapshot.json"
    snap = run_protests_updater(
        output_path=out_path,
        mock_samples=samples,
        now_utc=ts,
    )

    assert out_path.exists()
    assert snap["as_of"] == "2026-12-10"
    assert snap["auto_updated"] is True
    assert len(snap["countries"]) == 5  # Brazil excluded due to missing URL
    assert len(snap["hotspots"]) == 5

    fr = next(c for c in snap["countries"] if c["name_zh"] == "法國")
    assert fr["level"] == "severe"
    assert fr["evidence"] == "verified"
    assert len(fr["sources"]) == 3
    assert len(fr["summary"]) >= 20

    ind = next(c for c in snap["countries"] if c["name_zh"] == "印度")
    assert ind["evidence"] == "single"
    assert len(ind["sources"]) == 1

    gt = snap["gdelt_telemetry"]
    assert gt["theater_conflicts_sampled"]["ukraine_russia"] == 1
    assert gt["theater_conflicts_sampled"]["middle_east"] == 1


def test_structural_updater_updates_19_indicators_and_syncs_files(tmp_path):
    """Verify structural_updater updates machine-readable indicators and raises fresh count."""
    baseline_src = json.loads(Path("data/baseline_2026.json").read_text(encoding="utf-8"))
    base_tmp = tmp_path / "data_baseline.json"
    scen_tmp = tmp_path / "scen_baseline.json"
    prot_tmp = tmp_path / "protests.json"
    rep_tmp = tmp_path / "report.json"

    base_tmp.write_text(json.dumps(baseline_src, ensure_ascii=False), encoding="utf-8")
    scen_tmp.write_text(json.dumps(baseline_src, ensure_ascii=False), encoding="utf-8")
    prot_tmp.write_text(
        json.dumps(
            {
                "as_of": "2026-12-10",
                "gdelt_telemetry": {
                    "sample_windows": 24,
                    "daily_protests_estimated": 520,
                    "theater_conflicts_sampled": {
                        "ukraine_russia": 25,
                        "middle_east": 30,
                        "taiwan_strait": 5,
                        "south_china_sea": 4,
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    mock_sources = {
        "fao_ffpi": {"ym": "2026-11", "ffpi": 132.0, "cereals": 113.6, "source_url": "https://www.fao.org/ffpi"},
        "nasa_giss": {"year": 2026, "month": 11, "month_name": "Nov", "ym": "2026-11", "ytd_anomaly_preind": 1.55, "latest_month_preind": 1.72, "source_url": "https://data.giss.nasa.gov/"},
        "hormuz": {"total_24h": 48, "in_24h": 24, "out_24h": 24, "tankers_24h": 18, "vessels": 110, "health": "live", "generated_at": "2026-12-10T10:00:00Z", "source_url": "https://hormuz.now/"},
        "doomsday_clock": {"seconds": 85, "year": 2026, "source_url": "https://thebulletin.org/doomsday-clock/"},
        "wb_milex_gdp": {"WLD": [(2024, 2.40), (2025, 2.48)]},
        "wb_unemp": {"WLD": [(2024, 4.85), (2025, 4.79)]},
        "wb_youth_unemp": {"WLD": [(2024, 13.5), (2025, 13.41)]},
        "wb_fossil": {"WLD": [(2024, 80.06)]},
        "wb_trade": {"WLD": [(2024, 66.2), (2025, 68.49)]},
        "wb_gdp_growth": {"WLD": [(2024, 3.1), (2025, 2.92)]},
        "wb_cpi": {"WLD": [(2021, 3.5), (2022, 8.0), (2023, 5.7), (2024, 3.6), (2025, 3.04)]},
        "wb_tfr": {"WLD": [(2024, 2.19)], "CHN": [(2024, 1.01)], "KOR": [(2024, 0.75)], "JPN": [(2024, 1.20)], "RUS": [(2024, 1.41)], "DEU": [(2024, 1.38)]},
        "wb_gini_major": {"USA": [(2024, 41.8)], "CHN": [(2025, 36.2)], "DEU": [(2024, 31.7)]},
        "owid_fossil": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2025", "86.24"]],
        "owid_milex": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2024", "2692307700000"], ["World", "OWID_WRL", "2025", "2771294000000"]],
        "owid_deaths": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2025", "244579"], ["World", "OWID_WRL", "2026", "108594"]],
        "owid_nuclear": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2026", "12187"], ["China", "CHN", "2026", "620"]],
        "owid_democracy": [
            ["Entity", "Code", "Year", "Val"],
            ["World", "OWID_WRL", "2025", "0.483"],
            ["Alpha", "ALP", "2015", "0.60"],
            ["Alpha", "ALP", "2025", "0.30"],
            ["Beta", "BET", "2015", "0.70"],
            ["Beta", "BET", "2025", "0.71"],
        ],
        "owid_top1_wealth": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2024", "36.44"]],
        "owid_youth_neet": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2025", "20.05"]],
        "owid_water_stress": [["Entity", "Code", "Year", "Val"], ["World", "OWID_WRL", "2023", "17.59"], ["Qatar", "QAT", "2023", "431.0"]],
        "owid_govt_debt": [["Entity", "Code", "Year", "Val"], ["United States", "USA", "2024", "108.63"]],
    }

    report = run_structural_updater(
        baseline_path=base_tmp,
        scenario_path=scen_tmp,
        protests_path=prot_tmp,
        report_path=rep_tmp,
        mock_sources=mock_sources,
        today_utc="2026-12-10",
    )

    assert report["indicators_updated_count"] == 20
    assert rep_tmp.exists()
    assert base_tmp.read_text(encoding="utf-8") == scen_tmp.read_text(encoding="utf-8")

    updated_sc = ScenarioData.from_dict(json.loads(scen_tmp.read_text(encoding="utf-8")))
    dq = updated_sc.calculate_data_quality(as_of_date="2026-12-10")
    assert dq["total_indicators"] == 36
    assert dq["missing_count"] == 0
    assert dq["fresh_count"] >= 20

    # Verify Doomsday Clock 85s updated l4_nuclear_breakout to 68.0
    l4_nuc = updated_sc.layers["L4"].get_indicator("l4_nuclear_breakout")
    assert l4_nuc is not None
    assert l4_nuc.raw_value == 85
    assert l4_nuc.value == 68.0

    # Verify non-API indicator retained its original score while getting audited last_checked
    l2_mob = updated_sc.layers["L2"].get_indicator("l2_social_mobility")
    assert l2_mob is not None
    assert l2_mob.last_checked == "2026-12-10"


def test_dashboard_renders_dynamic_audit_tag_and_indicator_ids(tmp_path):
    """Verify updated dashboard HTML contains dynamic audit tag, indicator row IDs, and protests API hook."""
    out_html = tmp_path / "dashboard.html"
    build_dashboard(
        scenario_path="scenarios/baseline_2026.json",
        output_html_path=out_html,
        output_json_path=tmp_path / "dashboard_data.json",
        ui_step=5,
        api_base="https://ww3-risk-api.whymeymmy.workers.dev",
    )
    html = out_html.read_text(encoding="utf-8")
    assert 'id="quality-audited-tag"' in html
    assert 'data-indicator-id="l1_food_security"' in html
    assert 'data-indicator-id="gate_nuclear_deterrence_stability"' in html
    assert "fetchProtestsLatest" in html
    assert "applyProtestsData" in html
