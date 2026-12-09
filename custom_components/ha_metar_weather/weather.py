"""
Weather platform for METAR Weather integration.

@license: MIT
@github: https://github.com/smkrv/ha-metar-weather
@source: https://github.com/smkrv/ha-metar-weather
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.weather import (
    ATTR_CONDITION_CLOUDY,
    ATTR_CONDITION_EXCEPTIONAL,
    ATTR_CONDITION_FOG,
    ATTR_CONDITION_HAIL,
    ATTR_CONDITION_LIGHTNING,
    ATTR_CONDITION_LIGHTNING_RAINY,
    ATTR_CONDITION_PARTLYCLOUDY,
    ATTR_CONDITION_POURING,
    ATTR_CONDITION_RAINY,
    ATTR_CONDITION_SNOWY,
    ATTR_CONDITION_SNOWY_RAINY,
    ATTR_CONDITION_SUNNY,
    Forecast,
    WeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfLength,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .const import (
    ATTR_LAST_UPDATE,
    ATTR_RAW_METAR,
    ATTR_STATION_NAME,
    ATTR_WIND_GUST,
    ATTR_WIND_VARIABLE_DIRECTION,
    CONF_STATIONS,
    DOMAIN,
    VERSION,
)

_LOGGER = logging.getLogger(__name__)

_CLEAR_COVERAGE = {"clear", "clear_sky", "clr", "no_significant", "ncd", "cavok"}
_PARTLY_CLOUDY_COVERAGE = {"few", "scattered"}
_CLOUDY_COVERAGE = {"broken", "overcast", "vertical_visibility", "amount_unknown"}
_CLOUD_COVERAGE_PERCENT = {
    "clear": 0,
    "clear_sky": 0,
    "clr": 0,
    "no_significant": 0,
    "ncd": 0,
    "cavok": 0,
    "few": 19,
    "scattered": 44,
    "broken": 75,
    "overcast": 100,
    "vertical_visibility": 100,
    "amount_unknown": None,
}
_AIRPORT_SUFFIX_RE = re.compile(
    r"\s+(?:arpt|airport|aerodrome|airfield|intl|international)\.?$",
    re.IGNORECASE,
)


def _as_float(value: Any) -> float | None:
    """Return a numeric value as float, or None when unavailable."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _condition_from_data(data: dict[str, Any]) -> str:
    """Map METAR parser slugs to Home Assistant weather condition strings."""
    weather = str(data.get("weather") or "clear")
    tokens = set(weather.split("_"))

    if "thunderstorm" in tokens:
        if {"rain", "drizzle", "showers"} & tokens:
            return ATTR_CONDITION_LIGHTNING_RAINY
        return ATTR_CONDITION_LIGHTNING

    if {"hail", "small", "small_hail"} & tokens:
        return ATTR_CONDITION_HAIL

    has_rain = bool({"rain", "drizzle", "showers"} & tokens)
    has_snow = bool({"snow", "snow_grains", "ice_crystals", "ice_pellets"} & tokens)
    has_freezing = "freezing" in tokens or "freezing_rain" in weather

    if has_rain and has_snow:
        return ATTR_CONDITION_SNOWY_RAINY
    if has_snow:
        return ATTR_CONDITION_SNOWY_RAINY if has_freezing else ATTR_CONDITION_SNOWY
    if has_rain:
        return ATTR_CONDITION_POURING if "heavy" in tokens else ATTR_CONDITION_RAINY

    if {"fog", "mist", "haze", "smoke", "dust", "sand", "spray"} & tokens:
        return ATTR_CONDITION_FOG

    if {"volcanic", "ash", "funnel", "sandstorm", "duststorm"} & tokens:
        return ATTR_CONDITION_EXCEPTIONAL

    coverage = str(data.get("cloud_coverage_state") or "clear")
    if coverage in _PARTLY_CLOUDY_COVERAGE:
        return ATTR_CONDITION_PARTLYCLOUDY
    if coverage in _CLOUDY_COVERAGE:
        return ATTR_CONDITION_CLOUDY
    if coverage in _CLEAR_COVERAGE:
        return ATTR_CONDITION_SUNNY

    return ATTR_CONDITION_CLOUDY


def _station_display_name(station: str, data: dict[str, Any] | None) -> str:
    """Derive a concise display name from provider station metadata."""
    station_name = (data or {}).get("station_name")
    if not station_name:
        return f"METAR {station}"

    name = str(station_name).split(",", 1)[0].strip()
    if "/" in name:
        name = name.rsplit("/", 1)[-1].strip()
    name = _AIRPORT_SUFFIX_RE.sub("", name).strip()

    return name or f"METAR {station}"


def _parse_iso_datetime(value: Any) -> datetime | None:
    """Parse an ISO timestamp as UTC."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ceil_hour(value: datetime) -> datetime:
    """Round a datetime up to the next whole UTC hour."""
    value = value.astimezone(timezone.utc)
    rounded = value.replace(minute=0, second=0, microsecond=0)
    if rounded < value:
        rounded += timedelta(hours=1)
    return rounded


def _forecast_entry_from_conditions(
    forecast_time: datetime,
    conditions: dict[str, Any],
    probability: int | None = None,
) -> Forecast:
    """Convert parsed TAF conditions into a Home Assistant forecast entry."""
    entry: Forecast = {
        "datetime": forecast_time.isoformat(),
        "condition": _condition_from_data(conditions),
    }

    if probability is not None:
        entry["precipitation_probability"] = probability
    if conditions.get("wind_direction") is not None:
        entry["wind_bearing"] = conditions["wind_direction"]
    elif conditions.get("wind_variable_direction") == "VRB":
        entry["wind_bearing"] = "VRB"
    if conditions.get("wind_speed") is not None:
        entry["native_wind_speed"] = _as_float(conditions["wind_speed"])
    if conditions.get("wind_gust") is not None:
        entry["native_wind_gust_speed"] = _as_float(conditions["wind_gust"])

    coverage = conditions.get("cloud_coverage_state")
    cloud_coverage = _CLOUD_COVERAGE_PERCENT.get(coverage)
    if cloud_coverage is not None:
        entry["cloud_coverage"] = cloud_coverage

    return entry


def _hourly_forecast_from_taf(
    taf: dict[str, Any] | None,
    now: datetime | None = None,
) -> list[Forecast]:
    """Expand parsed TAF periods into future hourly forecast samples."""
    if not taf:
        return []

    periods = taf.get("periods") or []
    if not periods:
        return []

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    valid_from = _parse_iso_datetime(taf.get("valid_from"))
    valid_to = _parse_iso_datetime(taf.get("valid_to"))
    if valid_to is None:
        valid_to = max(
            (
                parsed
                for period in periods
                if (parsed := _parse_iso_datetime(period.get("time_to"))) is not None
            ),
            default=None,
        )
    if valid_to is None or valid_to <= now_utc:
        return []

    start = _ceil_hour(max(now_utc, valid_from or now_utc))
    if start >= valid_to:
        return []

    end = min(valid_to, start + timedelta(hours=48))
    forecast: list[Forecast] = []
    cursor = start
    while cursor < end:
        active = _conditions_for_taf_hour(periods, cursor)
        if active:
            conditions, probability = active
            forecast.append(_forecast_entry_from_conditions(cursor, conditions, probability))
        cursor += timedelta(hours=1)

    return forecast


def _conditions_for_taf_hour(
    periods: list[dict[str, Any]],
    forecast_time: datetime,
) -> tuple[dict[str, Any], int | None] | None:
    """Return the prevailing or temporary TAF conditions for a forecast hour."""
    prevailing: dict[str, Any] | None = None
    temporary: tuple[dict[str, Any], int | None] | None = None

    for period in periods:
        conditions = period.get("conditions") or {}
        time_from = _parse_iso_datetime(period.get("time_from"))
        time_to = _parse_iso_datetime(period.get("time_to"))
        if time_from is None or forecast_time < time_from:
            continue

        indicator = period.get("change_indicator")
        if indicator in {"initial", "becmg", "fm"}:
            prevailing = conditions
            continue

        if indicator in {"tempo", "prob"} and (time_to is None or forecast_time < time_to):
            probability = period.get("probability")
            temporary = (
                conditions,
                int(probability) if isinstance(probability, int) else None,
            )

    if temporary:
        return temporary
    if prevailing:
        return prevailing, None
    return None


class MetarWeatherEntity(CoordinatorEntity, WeatherEntity):
    """Weather entity backed by a single METAR station coordinator."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_visibility_unit = UnitOfLength.KILOMETERS
    _attr_native_wind_speed_unit = UnitOfSpeed.KILOMETERS_PER_HOUR

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        station: str,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the weather entity."""
        super().__init__(coordinator)
        self._station = station
        self._config_entry = config_entry
        self._attr_unique_id = f"{DOMAIN}_{station}_weather"
        self._attr_suggested_object_id = f"metar_{station.lower()}"
        self._refresh_name()
        self._attr_device_info = {
            "identifiers": {(DOMAIN, station)},
            "name": f"METAR {station}",
            "manufacturer": "NOAA / AWC",
            "model": "METAR Weather Station",
            "sw_version": VERSION,
            "entry_type": DeviceEntryType.SERVICE,
        }

    def _refresh_name(self) -> None:
        """Refresh the display name from the latest station metadata."""
        self._attr_name = _station_display_name(self._station, self.coordinator.data)

    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._refresh_name()
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return self.coordinator.last_update_success and bool(self.coordinator.data)

    @property
    def supported_features(self) -> WeatherEntityFeature:
        """Return supported features for the current station data."""
        taf = (self.coordinator.data or {}).get("taf")
        if taf and taf.get("periods"):
            return WeatherEntityFeature.FORECAST_HOURLY
        return WeatherEntityFeature(0)

    @property
    def condition(self) -> str | None:
        """Return the current condition."""
        if not self.coordinator.data:
            return None
        return _condition_from_data(self.coordinator.data)

    @property
    def native_temperature(self) -> float | None:
        """Return the temperature in Celsius."""
        return _as_float((self.coordinator.data or {}).get("temperature"))

    @property
    def native_dew_point(self) -> float | None:
        """Return the dew point in Celsius."""
        return _as_float((self.coordinator.data or {}).get("dew_point"))

    @property
    def humidity(self) -> float | None:
        """Return relative humidity percentage."""
        return _as_float((self.coordinator.data or {}).get("humidity"))

    @property
    def cloud_coverage(self) -> int | None:
        """Return current cloud coverage percentage."""
        coverage = (self.coordinator.data or {}).get("cloud_coverage_state")
        return _CLOUD_COVERAGE_PERCENT.get(coverage)

    @property
    def native_wind_speed(self) -> float | None:
        """Return wind speed in km/h."""
        return _as_float((self.coordinator.data or {}).get("wind_speed"))

    @property
    def native_wind_gust_speed(self) -> float | None:
        """Return wind gust speed in km/h."""
        return _as_float((self.coordinator.data or {}).get("wind_gust"))

    @property
    def wind_bearing(self) -> float | str | None:
        """Return wind bearing in degrees, or VRB for variable wind."""
        wind_bearing = _as_float((self.coordinator.data or {}).get("wind_direction"))
        if wind_bearing is not None:
            return wind_bearing
        return (self.coordinator.data or {}).get("wind_variable_direction")

    @property
    def native_pressure(self) -> float | None:
        """Return pressure in hPa."""
        return _as_float((self.coordinator.data or {}).get("pressure"))

    @property
    def native_visibility(self) -> float | None:
        """Return visibility in km."""
        return _as_float((self.coordinator.data or {}).get("visibility"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return station metadata and raw METAR details."""
        data = self.coordinator.data or {}
        attrs: dict[str, Any] = {
            "station": self._station,
            "display_name": _station_display_name(self._station, data),
            "latitude": _as_float(data.get("latitude")),
            "longitude": _as_float(data.get("longitude")),
            "elevation": _as_float(data.get("elevation")),
            ATTR_LAST_UPDATE: data.get("observation_time"),
            ATTR_RAW_METAR: data.get("raw_metar"),
        }

        if station_name := data.get("station_name"):
            attrs[ATTR_STATION_NAME] = station_name
        if wind_gust := data.get("wind_gust"):
            attrs[ATTR_WIND_GUST] = wind_gust
        if variable_direction := data.get("wind_variable_direction"):
            attrs[ATTR_WIND_VARIABLE_DIRECTION] = variable_direction
        if weather_groups := data.get("weather_groups"):
            attrs["weather_groups"] = weather_groups
        if cloud_layers := data.get("cloud_layers"):
            attrs["cloud_layers"] = cloud_layers
        if runway_visual_ranges := data.get("runway_visual_ranges"):
            attrs["runway_visual_ranges"] = runway_visual_ranges
        if taf := data.get("taf"):
            attrs["raw_taf"] = taf.get("raw_taf")
            attrs["taf_issue_time"] = taf.get("issue_time")
            attrs["taf_valid_from"] = taf.get("valid_from")
            attrs["taf_valid_to"] = taf.get("valid_to")
            attrs["taf_summary"] = taf.get("summary")
            attrs["taf_periods"] = taf.get("periods")

        if hasattr(self.coordinator, "client") and hasattr(
            self.coordinator.client, "last_source"
        ):
            attrs["data_source"] = self.coordinator.client.last_source

        return {key: value for key, value in attrs.items() if value is not None}

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        """Return TAF periods through Home Assistant's hourly forecast API."""
        return _hourly_forecast_from_taf((self.coordinator.data or {}).get("taf"))


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the METAR weather entities."""
    coordinators = hass.data[DOMAIN][config_entry.entry_id]
    entities: list[MetarWeatherEntity] = []

    for station in config_entry.data[CONF_STATIONS]:
        station_upper = station.upper()
        coordinator = coordinators.get(station_upper)

        if not coordinator:
            _LOGGER.warning("Coordinator not found for station %s", station)
            continue

        entities.append(
            MetarWeatherEntity(
                coordinator=coordinator,
                station=station_upper,
                config_entry=config_entry,
            )
        )

    async_add_entities(entities)
