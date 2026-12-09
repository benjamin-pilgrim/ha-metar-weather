"""Unit tests for TAF parsing."""

from datetime import datetime, timezone

import pytest

from custom_components.ha_metar_weather.taf_parser import TafParser


def parse_at(raw: str, now: datetime) -> dict:
    return TafParser(raw, now=now).get_parsed_data()


def test_simple_awc_taf_parses_issue_validity_and_initial_conditions():
    data = parse_at(
        "TAF EGLL 190453Z 1906/2012 01008KT 9999 FEW040",
        datetime(2026, 7, 19, 5, 0, tzinfo=timezone.utc),
    )

    assert data["station"] == "EGLL"
    assert data["issue_time"] == "2026-07-19T04:53:00+00:00"
    assert data["valid_from"] == "2026-07-19T06:00:00+00:00"
    assert data["valid_to"] == "2026-07-20T12:00:00+00:00"
    assert data["summary"] == "1 forecast period"

    period = data["periods"][0]
    assert period["change_indicator"] == "initial"
    assert period["time_from"] == "2026-07-19T06:00:00+00:00"
    assert period["conditions"]["wind_direction"] == pytest.approx(10.0)
    assert period["conditions"]["wind_speed"] == pytest.approx(14.816)
    assert period["conditions"]["visibility"] == pytest.approx(10.0)
    assert period["conditions"]["cloud_layers"] == [{
        "coverage": "few",
        "height": 4000,
        "type": None,
        "raw": "FEW040",
        "type_available": True,
    }]


def test_met_office_example_with_prob_tempo_and_becmg():
    data = parse_at(
        "TAF EGLL 102225Z 110624 13010KT 9000 BKN010 "
        "BECMG 0608 SCT015 PROB30 TEMPO 0816 17025G40KT 4000 TSRA BKN012CB "
        "BECMG 1821 3000 BR NSC=",
        datetime(2026, 7, 10, 22, 30, tzinfo=timezone.utc),
    )

    assert data["issue_time"] == "2026-07-10T22:25:00+00:00"
    assert data["valid_from"] == "2026-07-11T06:00:00+00:00"
    assert data["valid_to"] == "2026-07-12T00:00:00+00:00"
    assert data["summary"] == "4 forecast periods: BECMG, TEMPO, BECMG"

    initial, becoming, tempo, final = data["periods"]
    assert initial["conditions"]["visibility"] == pytest.approx(9.0)
    assert initial["conditions"]["cloud_coverage_state"] == "broken"

    assert becoming["change_indicator"] == "becmg"
    assert becoming["time_from"] == "2026-07-11T06:00:00+00:00"
    assert becoming["time_to"] == "2026-07-11T08:00:00+00:00"
    assert becoming["conditions"]["wind_direction"] == pytest.approx(130.0)
    assert becoming["conditions"]["visibility"] == pytest.approx(9.0)
    assert becoming["conditions"]["cloud_coverage_state"] == "scattered"

    assert tempo["change_indicator"] == "tempo"
    assert tempo["probability"] == 30
    assert tempo["time_from"] == "2026-07-11T08:00:00+00:00"
    assert tempo["time_to"] == "2026-07-11T16:00:00+00:00"
    assert tempo["conditions"]["weather"] == "thunderstorm_rain"
    assert tempo["conditions"]["cloud_coverage_type"] == "cumulonimbus"

    assert final["change_indicator"] == "becmg"
    assert final["time_from"] == "2026-07-11T18:00:00+00:00"
    assert final["time_to"] == "2026-07-11T21:00:00+00:00"
    assert final["conditions"]["wind_direction"] == pytest.approx(130.0)
    assert final["conditions"]["weather"] == "mist"
    assert final["conditions"]["cloud_coverage_state"] == "no_significant"


def test_fm_change_group_sets_period_start():
    data = parse_at(
        "TAF EGGW 300915Z 301019 23010KT 9999 SCT010 "
        "FM301800 30020G30KT 9999 -SHRA BKN015CB=",
        datetime(2026, 7, 30, 9, 30, tzinfo=timezone.utc),
    )

    fm = data["periods"][1]
    assert fm["change_indicator"] == "fm"
    assert fm["time_from"] == "2026-07-30T18:00:00+00:00"
    assert fm["conditions"]["wind_direction"] == pytest.approx(300.0)
    assert fm["conditions"]["wind_gust"] == pytest.approx(55.56)
    assert fm["conditions"]["weather"] == "light_showers_rain"


def test_tempo_does_not_replace_prevailing_conditions_for_later_groups():
    data = parse_at(
        "TAF EGSS 190500Z 1906/1918 33008KT 9999 FEW040 "
        "TEMPO 0812 4000 SHRA BKN012 "
        "BECMG 1214 CAVOK=",
        datetime(2026, 7, 19, 5, 30, tzinfo=timezone.utc),
    )

    initial, tempo, becoming = data["periods"]
    assert initial["conditions"]["cloud_coverage_state"] == "few"

    assert tempo["conditions"]["wind_direction"] == pytest.approx(330.0)
    assert tempo["conditions"]["visibility"] == pytest.approx(4.0)
    assert tempo["conditions"]["weather"] == "showers_rain"
    assert tempo["conditions"]["cloud_coverage_state"] == "broken"

    assert becoming["conditions"]["wind_direction"] == pytest.approx(330.0)
    assert becoming["conditions"]["visibility"] == pytest.approx(10.0)
    assert becoming["conditions"]["weather"] == "clear"
    assert becoming["conditions"]["cloud_coverage_state"] == "cavok"


def test_taf_periods_inherit_rvr_until_explicitly_changed():
    data = parse_at(
        "TAF EGLL 190453Z 1906/1918 01008KT 0800 R27R/0750D FG VV002 "
        "BECMG 1012 9999 NSW SCT015=",
        datetime(2026, 7, 19, 5, 0, tzinfo=timezone.utc),
    )

    initial, becoming = data["periods"]
    assert initial["conditions"]["runway_visual_ranges"]["27R"]["min_range_m"] == 750
    assert initial["conditions"]["runway_visual_ranges"]["27R"]["trend"] == "downward"

    assert becoming["conditions"]["runway_visual_ranges"]["27R"]["min_range_m"] == 750
    assert becoming["conditions"]["visibility"] == pytest.approx(10.0)
    assert becoming["conditions"]["weather"] == "clear"
