"""Tests for Home Assistant weather forecast contract."""

from datetime import datetime, timezone
from unittest.mock import MagicMock

from homeassistant.components.weather import WeatherEntityFeature

from custom_components.ha_metar_weather.weather import (
    MetarWeatherEntity,
    _hourly_forecast_from_taf,
)


def _entity(data: dict) -> MetarWeatherEntity:
    coordinator = MagicMock()
    coordinator.data = data
    coordinator.last_update_success = True
    return MetarWeatherEntity(coordinator, "EGSS", MagicMock())


async def test_no_taf_does_not_advertise_hourly_forecast():
    entity = _entity({"taf": None})

    assert entity.supported_features == WeatherEntityFeature(0)
    assert await entity.async_forecast_hourly() == []


async def test_taf_periods_advertise_hourly_forecast():
    entity = _entity({
        "taf": {
            "periods": [
                {
                    "time_from": "2026-07-19T12:00:00+00:00",
                    "conditions": {
                        "weather": "clear",
                        "cloud_coverage_state": "few",
                    },
                }
            ]
        }
    })

    assert entity.supported_features == WeatherEntityFeature.FORECAST_HOURLY
    assert await entity.async_forecast_hourly() == []


def test_taf_periods_expand_to_future_hourly_samples():
    forecast = _hourly_forecast_from_taf(
        {
            "valid_from": "2026-07-19T06:00:00+00:00",
            "valid_to": "2026-07-19T15:00:00+00:00",
            "periods": [
                {
                    "change_indicator": "initial",
                    "time_from": "2026-07-19T06:00:00+00:00",
                    "time_to": "2026-07-19T15:00:00+00:00",
                    "conditions": {
                        "weather": "clear",
                        "cloud_coverage_state": "few",
                        "wind_direction": 330.0,
                        "wind_speed": 16.668,
                    },
                },
                {
                    "change_indicator": "becmg",
                    "time_from": "2026-07-19T12:00:00+00:00",
                    "time_to": "2026-07-19T14:00:00+00:00",
                    "conditions": {
                        "weather": "clear",
                        "cloud_coverage_state": "broken",
                        "wind_direction": 330.0,
                        "wind_speed": 16.668,
                    },
                },
            ],
        },
        now=datetime(2026, 7, 19, 11, 25, tzinfo=timezone.utc),
    )

    assert [entry["datetime"] for entry in forecast] == [
        "2026-07-19T12:00:00+00:00",
        "2026-07-19T13:00:00+00:00",
        "2026-07-19T14:00:00+00:00",
    ]
    assert forecast[0]["condition"] == "cloudy"
    assert forecast[0]["cloud_coverage"] == 75
    assert forecast[0]["wind_bearing"] == 330.0
    assert forecast[0]["native_wind_speed"] == 16.668


def test_tempo_period_overlays_hourly_sample_without_replacing_baseline():
    forecast = _hourly_forecast_from_taf(
        {
            "valid_from": "2026-07-19T06:00:00+00:00",
            "valid_to": "2026-07-19T14:00:00+00:00",
            "periods": [
                {
                    "change_indicator": "initial",
                    "time_from": "2026-07-19T06:00:00+00:00",
                    "time_to": "2026-07-19T14:00:00+00:00",
                    "conditions": {
                        "weather": "clear",
                        "cloud_coverage_state": "few",
                    },
                },
                {
                    "change_indicator": "tempo",
                    "time_from": "2026-07-19T10:00:00+00:00",
                    "time_to": "2026-07-19T12:00:00+00:00",
                    "probability": 30,
                    "conditions": {
                        "weather": "showers_rain",
                        "cloud_coverage_state": "broken",
                    },
                },
            ],
        },
        now=datetime(2026, 7, 19, 9, 45, tzinfo=timezone.utc),
    )

    assert [entry["condition"] for entry in forecast] == [
        "rainy",
        "rainy",
        "partlycloudy",
        "partlycloudy",
    ]
    assert forecast[0]["precipitation_probability"] == 30
    assert forecast[2]["cloud_coverage"] == 19
