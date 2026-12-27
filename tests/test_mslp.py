"""Offline MSM pressure queries with no terrain, download or implicit run selection."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from jma_gpv_weather import (
    Availability, EstimatedQnhQuery, MslpQuery, MsmPreparedData, PreparedForecast, RunId,
    SurfaceTemperatureQuery, SurfaceWindQuery,
)
from jma_gpv_weather.errors import InvalidQueryError
from jma_gpv_weather.models import RunSelection
from jma_gpv_weather.msm.spec import parse_listing
from jma_gpv_weather.normalized import load_records, save_records
from runtime_case import VALID, desktop_case

RUN = RunId(datetime(2026, 9, 15, 9, tzinfo=timezone.utc))
HOUR = timedelta(hours=1)
START = RUN.initial_time_utc + 14 * HOUR
QUERY = MslpQuery(30.25, 130.5, START, RUN)


@pytest.fixture
def snapshot():
    files = parse_listing("\n".join(
        f"Z__C_RJTD_{RUN}_MSM_GPV_Rjp_Lsurf_FH{hours}_grib2.bin"
        for hours in ("00-15", "16-33")
    ), "https://fixture.invalid")
    lat, lon = np.meshgrid([31., 30.], [130., 131.], indexing="ij")
    surface = {(START + h * HOUR, 0, "mslp"):
               (100000 + 100 * h + 20 * (lat - 30) + 10 * (lon - 130), lat, lon)
               for h in range(3)}
    return MsmPreparedData(RunSelection(RUN.initial_time_utc, tuple(files)), surface, {},
                           {f.url: str(i) * 64 for i, f in enumerate(files)})


def test_mslp_only_snapshot_and_utc_midnight(snapshot):
    data = MsmPreparedData.from_bytes(snapshot.to_bytes())
    exact = data.query_mslp(QUERY)
    assert exact.kind == "mslp" and exact.availability == Availability.AVAILABLE
    assert exact.values == {"mslp_pa": 100010., "mslp_hpa": 1000.1}
    assert exact.provenance.source_urls == (data.selection.files[0].url,)
    assert exact.provenance.trace["used_times_utc"] == (START.isoformat(),)
    jst = timezone(timedelta(hours=9))
    valid = START + timedelta(minutes=30, milliseconds=456)
    result = data.query_mslp(replace(QUERY, valid_time=valid.astimezone(jst),
                                     run=RunId(RUN.initial_time_utc.astimezone(jst))))
    expected = 100010 + 100 * (1800.456 / 3600)
    assert result.values["mslp_pa"] == pytest.approx(expected, abs=1e-8)
    assert result.values["mslp_hpa"] == result.values["mslp_pa"] / 100
    assert result.provenance.initial_time_utc == RUN.initial_time_utc
    trace = result.provenance.trace
    assert (trace["model"], trace["latitude"], trace["longitude"]) == ("MSM", 30.25, 130.5)
    assert trace["valid_time_utc"] == valid.isoformat()
    assert trace["used_times_utc"] == (START.isoformat(), (START + HOUR).isoformat())
    crossing = data.query_mslp(replace(QUERY, valid_time=START + 1.5 * HOUR))
    assert crossing.provenance.source_hashes == data.source_hashes
    assert crossing.values["mslp_pa"] == 100160.
    edge = data.query_mslp(replace(QUERY, latitude=31., longitude=131., valid_time=START + 2 * HOUR))
    assert edge.values["mslp_pa"] == 100230.


@pytest.mark.parametrize("change,reason", [
    ({"run": RunId(RUN.initial_time_utc + 3 * HOUR)}, "RUN_MISMATCH"),
    ({"valid_time": START - timedelta(milliseconds=1)}, "TIME_OUTSIDE_COVERAGE"),
    ({"valid_time": START + 2 * HOUR + timedelta(milliseconds=1)}, "TIME_OUTSIDE_COVERAGE"),
    ({"latitude": 29.999}, "LOCATION_NOT_PREPARED"),
    ({"longitude": 131.001}, "LOCATION_NOT_PREPARED"),
    ({"valid_time": START + HOUR}, "TIME_NOT_PREPARED"),
    ({"valid_time": START + HOUR / 2}, "TIME_NOT_PREPARED"),
    ({"valid_time": START + 1.5 * HOUR}, "TIME_NOT_PREPARED"),
])
def test_no_stale_value_extrapolation_or_gap_bridging(snapshot, change, reason):
    del snapshot.surface[START + HOUR, 0, "mslp"]
    assert snapshot.query_mslp(QUERY).values["mslp_pa"] == 100010.
    result = snapshot.query_mslp(replace(QUERY, **change))
    assert result.availability == Availability.UNAVAILABLE and result.reason_code == reason
    assert not result.values and not result.provenance.trace["used_times_utc"]
    assert result.provenance.initial_time_utc == RUN.initial_time_utc


@pytest.mark.parametrize("value,reason", [
    (np.nan, "MISSING_SOURCE_VALUE"), (np.inf, "MISSING_SOURCE_VALUE"),
    (0, "INVALID_SOURCE_VALUE"), (-1, "INVALID_SOURCE_VALUE"),
])
def test_missing_or_invalid_corner_is_not_interpolated(snapshot, value, reason):
    snapshot.surface[START + HOUR, 0, "mslp"][0][0, 1] = value
    assert snapshot.query_mslp(QUERY).availability == Availability.AVAILABLE
    for hours in (0.5, 1):
        result = snapshot.query_mslp(replace(QUERY, valid_time=START + hours * HOUR))
        assert not result.values and result.reason_code == reason


def test_all_nan_portable_record_is_distinct_from_absent(snapshot):
    for values, _, _ in snapshot.surface.values():
        values[:] = np.nan
    restored = MsmPreparedData.from_bytes(snapshot.to_bytes())
    assert restored.query_mslp(QUERY).reason_code == "MISSING_SOURCE_VALUE"
    restored.surface.clear()
    assert restored.query_mslp(QUERY).reason_code == "DATA_NOT_PREPARED"


def test_legacy_cache_dropped_nan_hour_still_blocks_interpolation(snapshot, tmp_path):
    snapshot.surface[START + HOUR, 0, "mslp"][0][:] = np.nan
    half = replace(QUERY, valid_time=START + HOUR / 2)
    assert snapshot.query_mslp(half).reason_code == "MISSING_SOURCE_VALUE"
    path = tmp_path / "legacy.nc"
    save_records(path, snapshot.surface, {}, {}, pressure_levels=())
    surface, _ = load_records(path)
    warm = replace(snapshot, surface=surface)
    assert warm.query_mslp(half).reason_code == "TIME_NOT_PREPARED"


def test_both_hourly_sources_must_belong_to_the_run(snapshot):
    first, second = snapshot.selection.files
    wrong = replace(second, run_utc=RUN.initial_time_utc + 3 * HOUR)
    forecast = PreparedForecast(replace(snapshot.selection, files=(first, wrong)),
                                snapshot.surface, {}, snapshot.source_hashes)
    assert forecast.query(QUERY).availability == Availability.AVAILABLE
    result = forecast.query(replace(QUERY, valid_time=START + 1.5 * HOUR))
    assert result.reason_code == "SOURCE_UNAVAILABLE" and not result.values


def test_existing_queries_without_mslp_or_terrain(tmp_path):
    client, req, _, selected, forecast = desktop_case(tmp_path)
    q = MslpQuery(30.4, 130.7, VALID, selected)
    legacy = (SurfaceWindQuery(30.4, 130.7, VALID), SurfaceTemperatureQuery(30.4, 130.7, VALID),
              EstimatedQnhQuery(30.4, 130.7, VALID, 10))
    expected = forecast.query_many(legacy)
    assert expected[-1].reason_code == "MODEL_TERRAIN_UNAVAILABLE"
    assert forecast.query(q).values["mslp_pa"] == pytest.approx(101004.4)
    assert len(forecast.query(q).provenance.source_urls) == 1
    data = MsmPreparedData.from_forecast(forecast)
    data.surface = {key: record for key, record in data.surface.items() if key[2] != "mslp"}
    old = client.prepare_run(selected, req, prepared_data=data)
    missing, *others = old.query_many((q, *legacy))
    assert missing.reason_code == "DATA_NOT_PREPARED" and tuple(others) == expected


@pytest.mark.parametrize("change", [{"latitude": np.nan}, {"longitude": np.inf}, {"valid_time": None},
                                    {"valid_time": START.replace(tzinfo=None)}, {"run": None}])
def test_invalid_query(snapshot, change):
    with pytest.raises(InvalidQueryError):
        snapshot.query_mslp(replace(QUERY, **change))
