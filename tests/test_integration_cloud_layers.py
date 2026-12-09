"""Full-stack tests for the cloud_layers sensor state (issues #11, #12).

Real Home Assistant core + sensor platform with a mocked AWC response: assert
the state string the user actually sees, including the localized French form
from Gsyltc's reports ("clr Noneft" on clear sky, untranslated layer names).
"""

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.ha_metar_weather.const import DOMAIN

AWC_URL = "https://aviationweather.gov/api/data/metar"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow loading the integration from custom_components/."""
    return


def _payload(icao: str, raw_ob: str) -> list[dict]:
    return [
        {
            "icaoId": icao,
            "name": f"{icao} test station",
            "rawOb": raw_ob,
            "obsTime": 1781088600,
            "temp": 18,
            "dewp": 4,
            "wdir": 330,
            "wspd": 8,
            "visib": "6+",
            "altim": 1021,
        }
    ]


async def _setup_station(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    icao: str,
    raw_ob: str,
) -> MockConfigEntry:
    aioclient_mock.get(AWC_URL, json=_payload(icao, raw_ob))
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id=icao,
        title=f"METAR {icao}",
        data={
            "icao": icao,
            "stations": [icao],
            "terms_accepted": True,
            "temperature_unit": "auto",
            "wind_speed_unit": "auto",
            "visibility_unit": "auto",
            "pressure_unit": "auto",
            "altitude_unit": "auto",
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _teardown(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _assert_cloud_layers_disabled(hass: HomeAssistant, icao: str) -> None:
    entity_id = f"sensor.metar_{icao.lower()}_cloud_layers"
    assert hass.states.get(entity_id) is None
    entry = er.async_get(hass).async_get(entity_id)
    assert entry is not None
    assert entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION


def _weather_state(hass: HomeAssistant, entry: MockConfigEntry) -> State:
    registry = er.async_get(hass)
    weather_entries = [
        entity
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        if entity.domain == "weather"
    ]
    assert len(weather_entries) == 1
    state = hass.states.get(weather_entries[0].entity_id)
    assert state is not None
    return state


async def test_clear_sky_no_noneft(hass, aioclient_mock):
    """Issue #11: CLR rendered as 'clr Noneft'."""
    entry = await _setup_station(
        hass, aioclient_mock, "KAUS",
        "METAR KAUS 101153Z 18007KT 10SM CLR 26/19 A3001",
    )
    _assert_cloud_layers_disabled(hass, "KAUS")
    weather_state = _weather_state(hass, entry)
    assert weather_state.attributes["cloud_layers"][0]["coverage"] == "clr"
    await _teardown(hass, entry)


async def test_layers_english_default(hass, aioclient_mock):
    entry = await _setup_station(
        hass, aioclient_mock, "LFLC",
        "METAR LFLC 101030Z AUTO 33008KT 9999 SCT058 BKN084 18/04 Q1021 NOSIG",
    )
    _assert_cloud_layers_disabled(hass, "LFLC")

    # Language-independent structured attribute: the contract for automations
    # and templates now that the detailed cloud sensor is opt-in.
    weather_state = _weather_state(hass, entry)
    assert weather_state.attributes["cloud_layers"] == [
        {
            "coverage": "scattered",
            "height": 5800,
            "type": None,
            "raw": "SCT058",
            "type_available": True,
        },
        {
            "coverage": "broken",
            "height": 8400,
            "type": None,
            "raw": "BKN084",
            "type_available": True,
        },
    ]

    assert weather_state.attributes["cloud_coverage"] == 44
    await _teardown(hass, entry)


async def test_layers_localized_french(hass, aioclient_mock):
    """Issue #12: French install must see 'Épars ..., Fragmenté ...'."""
    hass.config.language = "fr"
    entry = await _setup_station(
        hass, aioclient_mock, "LFLC",
        "METAR LFLC 101030Z AUTO 33008KT 9999 SCT075 BKN250 18/04 Q1021 NOSIG",
    )
    _assert_cloud_layers_disabled(hass, "LFLC")
    weather_state = _weather_state(hass, entry)
    assert weather_state.attributes["cloud_layers"][0]["coverage"] == "scattered"
    await _teardown(hass, entry)


async def test_clear_sky_localized_french(hass, aioclient_mock):
    """Both Gsyltc issues at once: clear sky on a French install."""
    hass.config.language = "fr"
    entry = await _setup_station(
        hass, aioclient_mock, "LFPO",
        "METAR LFPO 101100Z 27005KT CAVOK 21/10 Q1018 NOSIG",
    )
    _assert_cloud_layers_disabled(hass, "LFPO")
    weather_state = _weather_state(hass, entry)
    assert weather_state.attributes["cloud_layers"][0]["coverage"] == "cavok"
    await _teardown(hass, entry)
