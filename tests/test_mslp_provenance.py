"""Exercise the actual MSM reader and disk cache with synthetic GRIB messages."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest

from jma_gpv_weather import (
    Availability, EstimatedQnhQuery, ForecastRequirements, MslpQuery, MsmClient, MsmPreparedData, RunId,
    SurfaceTemperatureQuery, WeatherVariable,
)
from jma_gpv_weather.models import RunSelection
from jma_gpv_weather.msm.spec import parse_listing

RUN = RunId(datetime(2026, 9, 15, 9, tzinfo=timezone.utc))
HOUR = timedelta(hours=1)
AT = RUN.initial_time_utc + 15 * HOUR
QUERY = MslpQuery(30.5, 130.5, AT, RUN)
REQ = ForecastRequirements((AT,), frozenset({WeatherVariable.SURFACE_TEMPERATURE}))


def remote(hours):
    return parse_listing(f"Z__C_RJTD_{RUN}_MSM_GPV_Rjp_Lsurf_FH{hours}_grib2.bin",
                         "https://fixture.invalid")[0]


def seed(root, file, pa):
    raw = root / "raw" / str(RUN) / file.name
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(f"GRIB{pa}7777".encode())
    return hashlib.sha256(raw.read_bytes()).hexdigest()


class GribMessages(list):
    def close(self):
        pass


def messages(path):
    path = Path(path)
    pa = float(path.read_bytes()[4:-4])
    file = parse_listing(path.name, "https://fixture.invalid")[0]
    lat, lon = np.meshgrid([31., 30.], [130., 131.], indexing="ij")
    result = GribMessages()
    for hour in range(file.first_hour, file.last_hour + 1):
        for level_type, level, name, value in (("meanSea", 0, "msl", pa),
                                               ("heightAboveGround", 2, "2t", 289.)):
            result.append(SimpleNamespace(
                validDate=RUN.initial_time_utc + hour * HOUR, typeOfLevel=level_type,
                level=level, shortName=name,
                data=lambda value=value, **kw: (np.full(lat.shape, value), lat, lon),
            ))
    return result


def prepare(root, files, req=REQ, *, warm=False):
    selection = RunSelection(RUN.initial_time_utc, files)
    with patch("pygrib.open", side_effect=messages) as opened, \
            patch("jma_gpv_weather.sources.rish.RishSource.download", side_effect=AssertionError):
        forecast = MsmClient(root).prepare_run(RUN, req, available_runs=(selection,))
    if warm:
        opened.assert_not_called()
    return forecast


def snapshot(forecast):
    payload = MsmPreparedData.from_forecast(forecast).to_bytes()
    return MsmPreparedData.from_bytes(payload, expected_sha256=hashlib.sha256(payload).hexdigest())


@pytest.mark.parametrize("second_range", ["12-33", "12-27"])
def test_overlapping_lsurf_cannot_identify_retained_record(tmp_path, second_range):
    narrow, wide = remote("00-15"), remote(second_range)
    seed(tmp_path, narrow, 100100)
    second_hash = seed(tmp_path, wide, 100900)
    req = replace(REQ, valid_times=(AT, AT + HOUR))
    forecast = prepare(tmp_path, (narrow, wide), req)
    # The second file wins even when discovery prefers the first by width or name.
    assert np.all(forecast.surface[AT, 0, "mslp"][0] == 100900)
    warm = prepare(tmp_path, (narrow, wide), req, warm=True)
    data = snapshot(warm)
    for query in (forecast.query, warm.query, data.query_mslp):
        for valid in (AT, AT + HOUR / 2):
            result = query(replace(QUERY, valid_time=valid))
            assert result.reason_code == "SOURCE_UNAVAILABLE", result
            assert not result.values and not result.provenance.source_hashes
        unique = query(replace(QUERY, valid_time=AT + HOUR))
        assert unique.values["mslp_pa"] == 100900
        assert unique.provenance.source_hashes == {wide.url: second_hash}


def test_narrowing_a_portable_selection_cannot_restore_lost_origin(tmp_path):
    narrow, wide = remote("00-15"), remote("12-33")
    seed(tmp_path, narrow, 100100)
    seed(tmp_path, wide, 100900)
    data = snapshot(prepare(tmp_path, (narrow, wide)))
    forecast = MsmClient(tmp_path).prepare_run(RUN, REQ, prepared_data=data)
    assert forecast.selection.files == (narrow,)
    assert forecast.query(SurfaceTemperatureQuery(30.5, 130.5, AT)).values["temperature_k"] == 289.
    for result in (forecast.query(QUERY), snapshot(forecast).query_mslp(QUERY)):
        assert result.availability == Availability.UNAVAILABLE, result
        assert not result.values and not result.provenance.source_urls


def test_narrowed_roundtrip_keeps_qnh_diagnostic_without_inventing_mslp_origin(tmp_path):
    wide, middle = remote("00-33"), remote("15-15")
    seed(tmp_path, wide, 100100)
    seed(tmp_path, middle, 100900)
    req = replace(REQ, valid_times=(AT - HOUR, AT, AT + HOUR))
    data = snapshot(prepare(tmp_path, (wide, middle), req))
    for valid in req.valid_times:
        _, lat, lon = data.surface[valid, 0, "mslp"]
        data.surface[valid, 0, "sp"] = (np.full(lat.shape, 100000.), lat, lon)
        data.surface[valid, 2, "rh"] = (np.full(lat.shape, 50.), lat, lon)
    selection = RunSelection(RUN.initial_time_utc, (wide,))
    qnh = EstimatedQnhQuery(30.5, 130.5, AT, 0)
    for _ in range(2):
        forecast = MsmClient(tmp_path).prepare_run(
            RUN, replace(req, variables=frozenset({WeatherVariable.ESTIMATED_QNH})),
            available_runs=(selection,), terrain_provider=lambda *_: 0., prepared_data=data,
        )
        assert forecast.query(qnh).values["diagnostic_mslp_pa"] == 100900
        assert forecast.query(QUERY).reason_code == "SOURCE_UNAVAILABLE"
        data = snapshot(forecast)
    assert data.query_mslp(QUERY).reason_code == "SOURCE_UNAVAILABLE"
    assert data.query_mslp(replace(QUERY, valid_time=AT + HOUR)).values["mslp_pa"] == 100100


@pytest.mark.parametrize("change", ["selection", "digest", "legacy", "missing", "malformed", "netcdf"])
def test_normalized_msm_matches_current_source_and_reuses_rebuild(tmp_path, change):
    first = remote("00-15")
    seed(tmp_path, first, 100100)
    old = prepare(tmp_path, (first,))
    assert old.query(QUERY).values["mslp_pa"] == 100100
    path = next((tmp_path / "normalized/v1").rglob("manifest.json"))
    current = remote("00-33") if change == "selection" else first
    digest = seed(tmp_path, current, 100900)
    if change in ("legacy", "netcdf"):
        manifest = json.loads(path.read_text())
        manifest["source_hashes"] = {current.url: digest}
        if change == "legacy":
            manifest.pop("normalized_sha256", None)
        else:
            manifest["normalized_sha256"] = "0" * 64
        path.write_text(json.dumps(manifest))
    elif change == "missing":
        path.unlink()
    elif change == "malformed":
        path.write_text("[]")
    new = prepare(tmp_path, (current,))
    result = new.query(QUERY)
    assert result.values["mslp_pa"] == 100900, result
    assert result.provenance.source_hashes == {current.url: digest}
    assert snapshot(new).query_mslp(QUERY) == result
    assert prepare(tmp_path, (current,), warm=True).query(QUERY) == result


def test_digest_change_survives_process_restart(tmp_path):
    file = remote("00-15")
    seed(tmp_path, file, 100100)
    prepare(tmp_path, (file,))
    digest = seed(tmp_path, file, 100900)
    child = """
import sys
from pathlib import Path
from test_mslp_provenance import prepare, remote, QUERY
root, digest = sys.argv[1:]
file = remote("00-15")
for warm in (False, True):
    result = prepare(Path(root), (file,), warm=warm).query(QUERY)
    assert result.values["mslp_pa"] == 100900, result
    assert result.provenance.source_hashes == {file.url: digest}
"""
    subprocess.run([sys.executable, "-c", child, str(tmp_path), digest],
                   cwd=Path(__file__).parent, check=True)
