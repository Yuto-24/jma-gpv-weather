from __future__ import annotations
import math
from datetime import datetime, timedelta
from typing import Callable
from .spec import LEVELS_HPA, _bracket_hours, required_valid_times
from ..models import RunSelection
from ..errors import InvalidQueryError
from ..interpolation import wind_metrics
from ..models import (
    AloftQuery, AloftTemperatureQuery, Availability, EstimatedQnhQuery,
    SurfaceWindQuery, SurfaceTemperatureQuery, WeatherResult, ForecastRequirements, WeatherVariable,
    HumidityProfileQuery, CloudCoverQuery, MslpQuery, Provenance, RunId,
)
from ..time_utils import UTC
from ..wx import _sample, query_wx
from ..weather import WeatherDataset, RecordMap
from .qnh import estimate_qnh

TerrainProvider = Callable[[float, float], float | None]

class PreparedForecast(WeatherDataset):
    # Narrowing a snapshot can hide an overlapping source without changing its arrays.
    _excluded_mslp_times: frozenset[datetime] = frozenset()

    def __init__(self, selection, surface, pressure, source_hashes, terrain_provider=None):
        super().__init__(selection, surface, pressure, source_hashes, pressure_levels=LEVELS_HPA)
        self.terrain_provider = terrain_provider

    def check_altitude_coverage(self, query: AloftQuery) -> WeatherResult:
        """Public post-prepare HGT coverage; data failures never mean range exclusion."""
        try:
            self._validate_altitude_query(query)
        except ValueError as exc:
            raise InvalidQueryError(str(exc)) from exc
        needed = required_valid_times(ForecastRequirements(
            (query.valid_time,), frozenset({WeatherVariable.ALOFT_TEMPERATURE})
        ))
        return self._check_altitude_coverage(query, needed["L-pall"])

    def query(self, query):
        if isinstance(query, MslpQuery):
            return self.query_mslp(query)
        if query.valid_time.tzinfo is None:
            raise InvalidQueryError("valid_time must be timezone-aware")
        if isinstance(query, (HumidityProfileQuery, CloudCoverQuery)):
            try:
                return query_wx(self, query, model="MSM")
            except ValueError as exc:
                raise InvalidQueryError(str(exc)) from exc
        if isinstance(query, AloftTemperatureQuery):
            return self.query_aloft_temperature(query)
        if isinstance(query, SurfaceTemperatureQuery):
            return self.query_surface_temperature(query)
        if isinstance(query, AloftQuery):
            return self.query_aloft(query)
        if isinstance(query, SurfaceWindQuery):
            return self.query_surface_wind(query)
        if isinstance(query, EstimatedQnhQuery):
            return self.query_estimated_qnh(query)
        raise InvalidQueryError(f"unsupported query type: {type(query).__name__}")

    def query_many(self, queries):
        return tuple(self.query(query) for query in queries)

    def query_surface_wind(self, query: SurfaceWindQuery):
        if query.requested_agl_m != 0:
            raise InvalidQueryError("surface wind accepts only requested_agl_m=0")
        u = self._surface_scalar("u", query.latitude, query.longitude, query.valid_time)
        v = self._surface_scalar("v", query.latitude, query.longitude, query.valid_time)
        if u is None or v is None:
            return WeatherResult(Availability.UNAVAILABLE, "surface_wind", reason_code="MISSING_SOURCE_VALUE")
        speed_ms, speed_kt, direction = wind_metrics(u[0], v[0])
        return WeatherResult(
            Availability.AVAILABLE,
            "surface_wind",
            {
                "requested_height_agl_m": 0.0,
                "representative_height_agl_m": 10.0,
                "u_ms": u[0],
                "v_ms": v[0],
                "wind_speed_ms": speed_ms,
                "wind_speed_kt": speed_kt,
                "wind_direction_deg_from": direction,
            },
            provenance=self._provenance("bilinear,time-linear", {"u": u[1], "v": v[1]}),
        )

    def query_mslp(self, query: MslpQuery) -> WeatherResult:
        """Sample forecast mean sea level pressure directly from existing Lsurf records."""
        if not isinstance(query, MslpQuery) or not isinstance(query.run, RunId):
            raise InvalidQueryError("MSLP requires an MslpQuery with a fixed RunId")
        if not isinstance(query.valid_time, datetime) or query.valid_time.utcoffset() is None:
            raise InvalidQueryError("valid_time must be timezone-aware")
        if not all(math.isfinite(v) for v in (query.latitude, query.longitude)):
            raise InvalidQueryError("query coordinates must be finite")

        run = self.selection.run_utc.astimezone(UTC)
        valid = query.valid_time.astimezone(UTC)
        trace = {"model": "MSM", "latitude": query.latitude, "longitude": query.longitude,
                 "valid_time_utc": valid.isoformat(), "used_times_utc": ()}

        def unavailable(reason):
            return WeatherResult(Availability.UNAVAILABLE, "mslp", reason_code=reason,
                                 provenance=Provenance(initial_time_utc=run, trace=trace))

        if query.run.initial_time_utc.astimezone(UTC) != run:
            return unavailable("RUN_MISMATCH")
        available = [t for t, level, name in self.surface if level == 0 and name == "mslp"]
        if not available:
            return unavailable("DATA_NOT_PREPARED")
        if not min(available) <= valid <= max(available):
            return unavailable("TIME_OUTSIDE_COVERAGE")

        # Never interpolate across a missing hourly slice, even at an exact hour.
        times = _bracket_hours(valid, 1)
        if any((t, 0, "mslp") not in self.surface for t in times):
            return unavailable("TIME_NOT_PREPARED")
        hashes = {}
        for t in times:
            # Discovery's preferred file cannot identify which duplicate GRIB record survived.
            hour = (t - run) // timedelta(hours=1)
            sources = [f for f in self.selection.files if f.kind == "Lsurf" and f.run_utc == run
                       and f.first_hour <= hour <= f.last_hour]
            if (t in self._excluded_mslp_times or len(sources) != 1
                    or sources[0].url not in self.source_hashes):
                return unavailable("SOURCE_UNAVAILABLE")
            url = sources[0].url
            hashes[url] = self.source_hashes[url]
        pa, reason, samples = _sample(self.surface, "mslp", 0, times, query, positive=True)
        if reason:
            return unavailable(reason)
        provenance = Provenance(
            initial_time_utc=run, source_urls=tuple(hashes), source_hashes=hashes,
            interpolation_method="bilinear" if len(times) == 1 else "bilinear,time-linear",
            trace={**trace, "used_times_utc": tuple(t.isoformat() for t in times), "samples": samples},
        )
        return WeatherResult(Availability.AVAILABLE, "mslp",
                             {"mslp_pa": pa, "mslp_hpa": pa / 100}, provenance=provenance)

    def query_estimated_qnh(self, query: EstimatedQnhQuery):
        if self.terrain_provider is None:
            return WeatherResult(
                Availability.UNAVAILABLE,
                "estimated_qnh",
                reason_code="MODEL_TERRAIN_UNAVAILABLE",
                warnings=("ESTIMATED_QNH_NOT_OFFICIAL", "NOT_FOR_OPERATIONAL_USE"),
            )
        terrain = self.terrain_provider(query.latitude, query.longitude)
        fields = [
            self._surface_scalar(name, query.latitude, query.longitude, query.valid_time)
            for name in ("sp", "tmp_surface", "rh")
        ]
        if terrain is None or any(field is None for field in fields):
            return WeatherResult(
                Availability.UNAVAILABLE,
                "estimated_qnh",
                reason_code="QNH_INPUT_UNAVAILABLE",
                warnings=("ESTIMATED_QNH_NOT_OFFICIAL", "NOT_FOR_OPERATIONAL_USE"),
            )
        estimate = estimate_qnh(fields[0][0], fields[1][0], fields[2][0], terrain, query.elevation_msl_m)
        mslp = self._surface_scalar("mslp", query.latitude, query.longitude, query.valid_time)
        warnings = ["ESTIMATED_QNH_NOT_OFFICIAL", "NOT_FOR_OPERATIONAL_USE"]
        if abs(estimate.terrain_difference_m) > 100:
            warnings.append("MODEL_TERRAIN_DIFFERENCE")
        return WeatherResult(
            Availability.AVAILABLE,
            "estimated_qnh",
            {
                "label": "MSM-derived estimated QNH",
                "qnh_pa": estimate.qnh_pa,
                "qnh_hpa": estimate.qnh_pa / 100,
                "station_pressure_pa": estimate.station_pressure_pa,
                "model_terrain_height_m": terrain,
                "requested_elevation_msl_m": query.elevation_msl_m,
                "terrain_difference_m": estimate.terrain_difference_m,
                "diagnostic_mslp_pa": None if mslp is None else mslp[0],
                "method_version": estimate.method_version,
            },
            warnings=tuple(warnings),
            provenance=self._provenance(
                "bilinear,time-linear,hypsometric-isa-v1",
                {
                    "terrain_source": getattr(self.terrain_provider, "source", None),
                    "terrain_source_sha256": getattr(
                        self.terrain_provider, "source_sha256", None
                    ),
                },
            ),
        )
