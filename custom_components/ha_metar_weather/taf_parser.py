"""Parser for Terminal Aerodrome Forecast (TAF) reports."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, Optional

from .metar_parser import MetarParser

_LOGGER = logging.getLogger(__name__)

_CHANGE_TOKENS = ("BECMG", "TEMPO")
_PROB_RE = re.compile(r"PROB(30|40)$")
_FM_RE = re.compile(r"FM(\d{2})(\d{2})(\d{2})$")
_ISSUE_RE = re.compile(r"(\d{2})(\d{2})(\d{2})Z$")
_ICAO_RE = re.compile(r"^[A-Z0-9]{4}$")

_WIND_FIELDS = ("wind_speed", "wind_direction", "wind_gust", "wind_variable_direction")
_VISIBILITY_FIELDS = ("visibility", "cavok")
_WEATHER_FIELDS = ("weather", "weather_groups")
_CLOUD_FIELDS = (
    "cloud_layers",
    "cloud_coverage_state",
    "cloud_coverage_height",
    "cloud_coverage_type",
)
_RVR_FIELDS = ("runway_visual_ranges",)


@dataclass
class TafPeriod:
    """Forecast period or change group within a TAF."""

    change_indicator: str
    raw: str
    time_from: Optional[str]
    time_to: Optional[str]
    probability: Optional[int]
    conditions: dict[str, Any]


class TafParser:
    """Parse a raw TAF into a stable, automation-friendly dictionary."""

    def __init__(self, raw_taf: str, now: Optional[datetime] = None) -> None:
        """Initialize the parser."""
        self.raw_taf = (raw_taf or "").strip()
        self._now = now

    def get_parsed_data(self) -> dict[str, Any]:
        """Return parsed TAF data."""
        try:
            tokens = self._tokens()
            header = self._parse_header(tokens)
            if header is None:
                return {"raw_taf": self.raw_taf, "periods": []}

            station, issue_token, validity_token, start_index, modifier = header
            issue_time = self._parse_issue_time(issue_token)
            valid_from, valid_to = self._parse_validity(validity_token, issue_time)

            periods = self._parse_periods(
                station=station,
                issue_token=issue_token,
                issue_time=issue_time,
                valid_from=valid_from,
                valid_to=valid_to,
                tokens=tokens[start_index:],
            )

            return {
                "raw_taf": self.raw_taf,
                "station": station,
                "report_type": "TAF",
                "report_modifier": modifier,
                "issue_time": issue_time.isoformat() if issue_time else None,
                "valid_from": valid_from.isoformat() if valid_from else None,
                "valid_to": valid_to.isoformat() if valid_to else None,
                "summary": self._summary(periods),
                "periods": [period.__dict__ for period in periods],
            }
        except Exception as err:
            _LOGGER.error("Error parsing TAF: %s", err)
            return {"raw_taf": self.raw_taf, "periods": []}

    def _tokens(self) -> list[str]:
        """Tokenize a TAF, dropping AFTN terminators."""
        normalized = self.raw_taf.replace("\n", " ").replace("\r", " ")
        return [token.strip("=").upper() for token in normalized.split() if token.strip("=")]

    def _parse_header(
        self, tokens: list[str]
    ) -> Optional[tuple[str, str, str, int, Optional[str]]]:
        """Find the TAF station, issue time, validity group, and body index."""
        start = 0
        modifier = None
        if "TAF" in tokens:
            start = tokens.index("TAF") + 1
            if start < len(tokens) and tokens[start] in {"AMD", "COR"}:
                modifier = tokens[start].lower()
                start += 1

        for index in range(start, len(tokens) - 2):
            if (
                _ICAO_RE.fullmatch(tokens[index])
                and _ISSUE_RE.fullmatch(tokens[index + 1])
                and self._looks_like_validity(tokens[index + 2])
            ):
                return tokens[index], tokens[index + 1], tokens[index + 2], index + 3, modifier
        return None

    @staticmethod
    def _looks_like_validity(token: str) -> bool:
        return bool(
            re.fullmatch(r"\d{4}/\d{4}", token)
            or re.fullmatch(r"\d{6}", token)
        )

    def _parse_issue_time(self, issue_token: str) -> Optional[datetime]:
        """Parse a DDHHMMZ TAF issue time."""
        match = _ISSUE_RE.fullmatch(issue_token)
        if not match:
            return None
        day = int(match.group(1))
        hour = int(match.group(2))
        minute = int(match.group(3))
        return self._nearest_datetime(day, hour, minute)

    def _parse_validity(
        self, validity: str, issue_time: Optional[datetime]
    ) -> tuple[Optional[datetime], Optional[datetime]]:
        """Parse TAF validity as DDHH/DDHH or compact UK DDHHHH."""
        if match := re.fullmatch(r"(\d{2})(\d{2})/(\d{2})(\d{2})", validity):
            start_day = int(match.group(1))
            start_hour = int(match.group(2))
            end_day = int(match.group(3))
            end_hour = int(match.group(4))
        elif match := re.fullmatch(r"(\d{2})(\d{2})(\d{2})", validity):
            start_day = int(match.group(1))
            start_hour = int(match.group(2))
            end_day = start_day
            end_hour = int(match.group(3))
        else:
            return None, None

        start = self._datetime_near_reference(start_day, start_hour, 0, issue_time)
        end = self._datetime_near_reference(end_day, end_hour, 0, start)
        if start and end and end <= start:
            end += timedelta(days=1)
        return start, end

    def _parse_periods(
        self,
        station: str,
        issue_token: str,
        issue_time: Optional[datetime],
        valid_from: Optional[datetime],
        valid_to: Optional[datetime],
        tokens: list[str],
    ) -> list[TafPeriod]:
        """Parse initial conditions and TAF change groups."""
        periods: list[TafPeriod] = []
        prevailing_conditions: dict[str, Any] = {}
        initial_tokens, index = self._collect_until_change(tokens, 0)
        if initial_tokens:
            initial = self._period(
                station,
                issue_token,
                issue_time,
                "initial",
                initial_tokens,
                valid_from,
                valid_to,
                None,
            )
            prevailing_conditions = deepcopy(initial.conditions)
            periods.append(initial)

        while index < len(tokens):
            probability = None
            indicator = tokens[index]
            index += 1

            if prob_match := _PROB_RE.fullmatch(indicator):
                probability = int(prob_match.group(1))
                if index < len(tokens) and tokens[index] in _CHANGE_TOKENS:
                    indicator = tokens[index]
                    index += 1
                else:
                    indicator = "PROB"

            time_from = valid_from
            time_to = valid_to
            if fm_match := _FM_RE.fullmatch(indicator):
                indicator = "FM"
                time_from = self._datetime_near_reference(
                    int(fm_match.group(1)),
                    int(fm_match.group(2)),
                    int(fm_match.group(3)),
                    valid_from or issue_time,
                )
                time_to = valid_to
            elif index < len(tokens) and re.fullmatch(r"\d{4}", tokens[index]):
                time_from, time_to = self._parse_change_window(tokens[index], valid_from)
                index += 1

            group_tokens, index = self._collect_until_change(tokens, index)
            period = self._period(
                station,
                issue_token,
                issue_time,
                indicator.lower(),
                group_tokens,
                time_from,
                time_to,
                probability,
            )

            if period.change_indicator == "fm" or not prevailing_conditions:
                prevailing_conditions = deepcopy(period.conditions)
            else:
                merged = self._merge_with_prevailing(
                    prevailing_conditions, period.conditions, group_tokens
                )
                period.conditions = merged
                if period.change_indicator == "becmg":
                    prevailing_conditions = deepcopy(merged)

            periods.append(period)

        return periods

    def _collect_until_change(
        self, tokens: list[str], index: int
    ) -> tuple[list[str], int]:
        """Collect condition tokens until the next change indicator."""
        collected: list[str] = []
        while index < len(tokens):
            token = tokens[index]
            if token in _CHANGE_TOKENS or _PROB_RE.fullmatch(token) or _FM_RE.fullmatch(token):
                break
            collected.append(token)
            index += 1
        return collected, index

    def _period(
        self,
        station: str,
        issue_token: str,
        issue_time: Optional[datetime],
        indicator: str,
        tokens: list[str],
        time_from: Optional[datetime],
        time_to: Optional[datetime],
        probability: Optional[int],
    ) -> TafPeriod:
        """Build a parsed TAF period."""
        raw = " ".join(tokens)
        metar_like = f"{station} {issue_token} {raw}".strip()
        conditions = MetarParser(metar_like, now=issue_time or self._now).get_parsed_data()
        wanted = (
            "cloud_layers",
            "cloud_coverage_state",
            "cloud_coverage_height",
            "cloud_coverage_type",
            "weather",
            "weather_groups",
            "wind_speed",
            "wind_direction",
            "wind_gust",
            "wind_variable_direction",
            "visibility",
            "cavok",
            "runway_visual_ranges",
        )
        return TafPeriod(
            change_indicator=indicator,
            raw=raw,
            time_from=time_from.isoformat() if time_from else None,
            time_to=time_to.isoformat() if time_to else None,
            probability=probability,
            conditions={key: conditions.get(key) for key in wanted},
        )

    def _merge_with_prevailing(
        self,
        prevailing: dict[str, Any],
        parsed: dict[str, Any],
        tokens: list[str],
    ) -> dict[str, Any]:
        """Overlay fields explicitly changed by a TAF group onto prevailing data."""
        merged = deepcopy(prevailing)
        domains = self._condition_domains(tokens)

        if "wind" in domains:
            self._copy_fields(merged, parsed, _WIND_FIELDS)
        if "visibility" in domains:
            self._copy_fields(merged, parsed, _VISIBILITY_FIELDS)
        if "weather" in domains:
            self._copy_fields(merged, parsed, _WEATHER_FIELDS)
        if "cloud" in domains:
            self._copy_fields(merged, parsed, _CLOUD_FIELDS)
        if "rvr" in domains:
            self._copy_fields(merged, parsed, _RVR_FIELDS)

        return merged

    @staticmethod
    def _copy_fields(
        target: dict[str, Any], source: dict[str, Any], fields: tuple[str, ...]
    ) -> None:
        for field in fields:
            target[field] = deepcopy(source.get(field))

    def _condition_domains(self, tokens: list[str]) -> set[str]:
        """Return weather domains explicitly present in a TAF condition group."""
        domains: set[str] = set()
        for token in tokens:
            if self._is_wind_token(token):
                domains.add("wind")
            if self._is_visibility_token(token):
                domains.update({"visibility", "weather", "cloud"} if token == "CAVOK" else {"visibility"})
            if self._is_weather_token(token):
                domains.add("weather")
            if self._is_cloud_token(token):
                domains.add("cloud")
            if self._is_rvr_token(token):
                domains.add("rvr")
        return domains

    @staticmethod
    def _is_wind_token(token: str) -> bool:
        return bool(
            re.fullmatch(
                r"(?:VRB|\d{3})(?:\d{2,3}|/{2,3})(?:G(?:\d{2,3}|/{2,3}))?(?:KT|MPS)",
                token,
            )
        )

    @staticmethod
    def _is_visibility_token(token: str) -> bool:
        return bool(
            token == "CAVOK"
            or re.fullmatch(r"\d{4}(?:NDV|[NSEW]{1,2})?", token)
            or re.fullmatch(r"[PM]?\d+(?:/\d+)?SM", token)
        )

    @staticmethod
    def _is_cloud_token(token: str) -> bool:
        return bool(
            token == "CAVOK"
            or token in {"SKC", "CLR", "NSC", "NCD"}
            or token.startswith(("FEW", "SCT", "BKN", "OVC", "VV", "///"))
        )

    def _is_weather_token(self, token: str) -> bool:
        return token == "NSW" or bool(MetarParser(token)._parse_weather_group(token))

    @staticmethod
    def _is_rvr_token(token: str) -> bool:
        return bool(
            re.fullmatch(
                r"R\d{2}[LCR]?/[MP]?\d{4}(?:V[MP]?\d{4})?[UDN]?(?:FT)?",
                token,
            )
        )

    def _parse_change_window(
        self, token: str, valid_from: Optional[datetime]
    ) -> tuple[Optional[datetime], Optional[datetime]]:
        """Parse a TAF HHHH change window against the validity start date."""
        if valid_from is None:
            return None, None
        start_hour = int(token[:2])
        end_hour = int(token[2:])
        start = self._hour_on_or_after(valid_from, start_hour)
        end = self._hour_on_or_after(start, end_hour)
        if end <= start:
            end += timedelta(days=1)
        return start, end

    @staticmethod
    def _hour_on_or_after(reference: datetime, hour: int) -> datetime:
        """Return the next UTC datetime at the requested hour."""
        if hour == 24:
            candidate = reference.replace(hour=0, minute=0, second=0, microsecond=0)
            if candidate <= reference:
                candidate += timedelta(days=1)
            return candidate

        candidate = reference.replace(hour=hour, minute=0, second=0, microsecond=0)
        while candidate < reference:
            candidate += timedelta(days=1)
        return candidate

    def _nearest_datetime(self, day: int, hour: int, minute: int) -> Optional[datetime]:
        """Return nearest UTC datetime for a DDHHMM group."""
        now = self._now or datetime.now(timezone.utc)
        return self._datetime_near_reference(day, hour, minute, now)

    def _datetime_near_reference(
        self, day: int, hour: int, minute: int, reference: Optional[datetime]
    ) -> Optional[datetime]:
        """Resolve a day/time group near a reference date."""
        if hour == 24:
            hour = 0
            extra_day = 1
        else:
            extra_day = 0

        ref = reference or self._now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        else:
            ref = ref.astimezone(timezone.utc)

        candidates = []
        for month_offset in (-1, 0, 1):
            year, month = self._shift_month(ref.year, ref.month, month_offset)
            try:
                candidate = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
            except ValueError:
                continue
            candidates.append(candidate + timedelta(days=extra_day))
        return min(candidates, key=lambda candidate: abs(candidate - ref)) if candidates else None

    @staticmethod
    def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
        """Return ``(year, month)`` shifted by whole months."""
        month_index = (year * 12) + (month - 1) + offset
        return month_index // 12, (month_index % 12) + 1

    @staticmethod
    def _summary(periods: list[TafPeriod]) -> Optional[str]:
        """Create a compact state string for the TAF sensor."""
        if not periods:
            return None
        changes = [
            period.change_indicator.upper()
            for period in periods[1:]
            if period.change_indicator != "initial"
        ]
        if not changes:
            return "1 forecast period"
        suffix = ", ".join(changes[:4])
        if len(changes) > 4:
            suffix += ", ..."
        return f"{len(periods)} forecast periods: {suffix}"
