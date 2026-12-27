"""Portable MSM records, independent of GRIB, NetCDF, transport and file locks."""
from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
from datetime import datetime
import re

import numpy as np

from ..errors import CacheIntegrityError, SelectedRunCoverageError
from ..models import MslpQuery, RemoteFile, RunSelection, WeatherResult
from ..prepared import encode_prepared, decode_prepared
from ..weather import RecordMap
from ..models import PRESSURE_RH_LEVELS_HPA
from ..wx import CLOUD_FIELDS
from .spec import LEVELS_HPA, parse_listing, required_valid_times, select_compatible_runs


@dataclass
class MsmPreparedData:
    """Decoded SI-unit records with original GRIB source identity and hashes.

    Keys are (aware valid time, level, variable); values are (values, latitude,
    longitude), all matching 2-D arrays. Pressure levels are hPa, HGT is metres,
    temperature kelvin and wind m/s. Surface levels follow the desktop decoder.
    NaN source values remain missing data, never inferred coverage exclusions.
    """

    selection: RunSelection
    surface: RecordMap
    pressure: RecordMap
    source_hashes: dict[str, str]
    _excluded_mslp_times: frozenset[datetime] = field(default_factory=frozenset, kw_only=True)

    @classmethod
    def from_forecast(cls, forecast):
        """Snapshot a desktop PreparedForecast without exposing private records."""
        from .dataset import PreparedForecast
        if not isinstance(forecast, PreparedForecast):
            raise TypeError("forecast must be an MSM PreparedForecast")
        surface, pressure = deepcopy((dict(forecast.surface), dict(forecast.pressure)))
        result = cls(forecast.selection, surface, pressure,
                     dict(forecast.source_hashes), _excluded_mslp_times=forecast._excluded_mslp_times)
        result.validate()
        return result

    def validate(self):
        """Reject malformed/foreign data; preserve missing-value query semantics."""
        try:
            self._validate()
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise CacheIntegrityError(f"Invalid MSM prepared data: {exc}") from exc

    def _validate(self):
        def invalid(message):
            raise CacheIntegrityError(f"Invalid MSM prepared data: {message}")

        if not isinstance(self.selection, RunSelection) or not self.selection.files:
            invalid("missing source selection")
        if any((t, 0, "mslp") not in self.surface for t in self._excluded_mslp_times):
            invalid("unattributed MSLP time without record")
        urls = set()
        for remote in self.selection.files:
            if not isinstance(remote, RemoteFile) or not isinstance(remote.url, str):
                invalid("invalid source file")
            parsed = parse_listing(remote.name, remote.url.rsplit('/', 1)[0])
            if (parsed != [remote] or remote.run_utc != self.selection.run_utc
                    or remote.url in urls):
                invalid("source/model/run identity mismatch")
            urls.add(remote.url)
        if set(self.source_hashes) != urls or any(
            not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None
            for value in self.source_hashes.values()
        ):
            invalid("source SHA-256 mapping mismatch")
        surface_levels = {"u": (10,), "v": (10,), "tmp_surface": (0, 2),
                          "rh": (0, 2), "sp": (0,), "mslp": (0,),
                          **{name: (0,) for name in CLOUD_FIELDS.values()}}
        for kind, records in (("Lsurf", self.surface), ("L-pall", self.pressure)):
            reference = None
            identities = set()
            for key, record in records.items():
                if not isinstance(key, tuple) or len(key) != 3:
                    invalid("invalid record key")
                valid, level, name = key
                if (not isinstance(valid, datetime) or valid.tzinfo is None
                        or not isinstance(level, int) or isinstance(level, bool)):
                    invalid("invalid record time/level")
                allowed = (level in surface_levels.get(name, ()) if kind == "Lsurf"
                           else (level in LEVELS_HPA and name in ("hgt", "u", "v", "tmp"))
                           or (level in PRESSURE_RH_LEVELS_HPA and name in ("hgt", "rh")))
                hour = (valid - self.selection.run_utc).total_seconds() / 3600
                if (not allowed or hour < 0 or hour % (1 if kind == "Lsurf" else 3)
                        or not any(f.kind == kind and f.first_hour <= hour <= f.last_hour
                                   for f in self.selection.files)):
                    invalid("record outside source product/time/level")
                identity = (valid, name, level if kind == "L-pall" else None)
                if identity in identities:
                    invalid("ambiguous surface level")
                identities.add(identity)
                if not isinstance(record, (tuple, list)) or len(record) != 3:
                    invalid("invalid record arrays")
                if any(not isinstance(a, np.ndarray) or np.ma.isMaskedArray(a) for a in record):
                    invalid("records require NumPy arrays; represent missing values with NaN")
                values, lat, lon = record
                if (values.ndim != 2 or not values.size or lat.shape != values.shape
                        or lon.shape != values.shape or any(a.dtype.kind not in "fiu" for a in (values, lat, lon))):
                    invalid("invalid array shape/dtype")
                if (not np.isfinite(lat).all() or not np.isfinite(lon).all()
                        or not np.array_equal(lat, np.broadcast_to(lat[:, :1], lat.shape))
                        or not np.array_equal(lon, np.broadcast_to(lon[:1, :], lon.shape))
                        or np.any((lat < 22.4) | (lat > 47.6))
                        or np.any((lon < 120) | (lon > 150))):
                    invalid("invalid MSM grid")
                for axis in (lat[:, 0], lon[0, :]):
                    delta = np.diff(axis.astype(float, copy=False))
                    if not ((delta > 0).all() or (delta < 0).all()):
                        invalid("non-monotonic grid")
                if reference is not None and any(
                    not np.array_equal(a, b) for a, b in zip(reference, (lat, lon))
                ):
                    invalid("inconsistent product grids")
                reference = lat, lon

    def query_mslp(self, query: MslpQuery) -> WeatherResult:
        """Query this snapshot directly, even when no other fields were prepared."""
        from .dataset import PreparedForecast
        self.validate()
        forecast = PreparedForecast(self.selection, self.surface, self.pressure, self.source_hashes)
        forecast._excluded_mslp_times = self._excluded_mslp_times
        return forecast.query_mslp(query)

    def _prepare(self, selection, requirements, *, terrain_provider=None):
        """Internal assembly used by MsmClient after its ordinary Run selection."""
        from .client import MsmClient
        from .dataset import PreparedForecast
        if (selection.run_utc != self.selection.run_utc
                or any(f not in self.selection.files for f in selection.files)):
            raise CacheIntegrityError("MSM prepared data does not match selected source files")
        if not select_compatible_runs(selection.files, requirements):
            raise SelectedRunCoverageError("Selected source files do not cover the request")

        def selected_records(records, kind):
            files = tuple(remote for remote in selection.files if remote.kind == kind)
            return {key: record for key, record in records.items()
                    if any(remote.first_hour <= (key[0] - remote.run_utc).total_seconds() / 3600
                           <= remote.last_hour for remote in files)}

        surface = selected_records(self.surface, "Lsurf")
        pressure = selected_records(self.pressure, "L-pall")
        MsmClient._validate_prepared(requirements, required_valid_times(requirements),
                                     surface, pressure)
        source_hashes = {remote.url: self.source_hashes[remote.url] for remote in selection.files}
        forecast = PreparedForecast(selection, surface, pressure,
                                    source_hashes, terrain_provider=terrain_provider)
        # Keep legacy fields (including diagnostic MSLP) intact, but don't let narrowing
        # turn an ambiguous hour into an apparently unique source for MslpQuery.
        excluded = [f for f in self.selection.files if f.kind == "Lsurf" and f not in selection.files]
        forecast._excluded_mslp_times = frozenset(
            valid for valid, _, name in surface if name == "mslp" and (
                valid in self._excluded_mslp_times or any(
                    f.first_hour <= (valid - f.run_utc).total_seconds() / 3600 <= f.last_hour
                    for f in excluded))
        )
        return forecast

    def to_bytes(self) -> bytes:
        """Versioned NPZ snapshot with bounded, pickle-free public decoding."""
        return encode_prepared(self, "MSM")

    @classmethod
    def from_bytes(cls, payload: bytes, *, expected_sha256: str | None = None):
        """Validate model, hash and bounded ZIP/NPY allocation before loading.

        Limits: 32 MiB compressed, 2048 members, 32 MiB/member, 128 MiB expanded,
        1 MiB metadata. Source hashes describe GRIB inputs, not this payload.
        """
        return decode_prepared(cls, payload, model="MSM", error_type=CacheIntegrityError,
                               expected_sha256=expected_sha256)
