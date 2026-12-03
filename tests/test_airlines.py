import os
import time

import pytest

from abovetustin.source import airlines
from abovetustin.source.airlines import AirlineConfig, AirlineDirectory

CSV = """﻿Code,Name,ICAO,IATA,PositioningFlightPattern,CharterFlightPattern
1B,Abacus International,,1B,,
SWA,Southwest Airlines,SWA,WN,,
SKW,SkyWest Airlines,SKW,OO,,
EJA,NetJets,EJA,1I,,.*
"XYZ","Quoted, Inc",XYZ,,,
"""


class TestParse:
    def test_designator_to_name(self):
        names = airlines.parse(CSV)
        assert names == {
            "SWA": "Southwest Airlines",
            "SKW": "SkyWest Airlines",
            "EJA": "NetJets",
            "XYZ": "Quoted, Inc",
        }

    def test_name_by_callsign(self):
        d = AirlineDirectory(airlines.parse(CSV))
        assert d.name("SWA933") == "Southwest Airlines"
        assert d.name(" skw5351 ") == "SkyWest Airlines"
        assert d.name("N805FA") is None
        assert d.name("UAL1") is None
        assert d.name(None) is None
        assert len(d) == 4


class FakeFetch:
    def __init__(self, data):
        self.data = data
        self.calls = 0

    def __call__(self, url, timeout_s):
        self.calls += 1
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class TestLoad:
    def test_downloads_when_missing_and_saves(self, tmp_path):
        path = tmp_path / "airlines.csv"
        fetch = FakeFetch(CSV.encode("utf-8"))
        d = AirlineDirectory.load(AirlineConfig(path=path), fetch)
        assert d.name("SWA1") == "Southwest Airlines"
        assert path.read_text(encoding="utf-8-sig") == CSV.lstrip("﻿")
        assert fetch.calls == 1

    def test_fresh_copy_is_not_downloaded_again(self, tmp_path):
        path = tmp_path / "airlines.csv"
        path.write_text(CSV, encoding="utf-8")
        fetch = FakeFetch(b"")
        d = AirlineDirectory.load(AirlineConfig(path=path, refresh_s=1000.0), fetch)
        assert d.name("EJA462") == "NetJets"
        assert fetch.calls == 0

    def test_stale_copy_is_refreshed(self, tmp_path):
        path = tmp_path / "airlines.csv"
        path.write_text(CSV, encoding="utf-8")
        old = time.time() - 5000
        os.utime(path, (old, old))
        newer = CSV.replace("Southwest Airlines", "Southwest")
        fetch = FakeFetch(newer.encode())
        d = AirlineDirectory.load(AirlineConfig(path=path, refresh_s=1000.0), fetch)
        assert d.name("SWA1") == "Southwest"
        assert fetch.calls == 1

    def test_failed_refresh_keeps_the_old_copy(self, tmp_path, caplog):
        path = tmp_path / "airlines.csv"
        path.write_text(CSV, encoding="utf-8")
        old = time.time() - 5000
        os.utime(path, (old, old))
        d = AirlineDirectory.load(
            AirlineConfig(path=path, refresh_s=1000.0), FakeFetch(OSError("x"))
        )
        assert d.name("SWA1") == "Southwest Airlines"
        assert "download" in caplog.text and "failed" in caplog.text

    def test_empty_download_is_a_failure(self, tmp_path):
        path = tmp_path / "airlines.csv"
        d = AirlineDirectory.load(AirlineConfig(path=path), FakeFetch(b"Code,Name,ICAO\n"))
        assert len(d) == 0 and not path.exists()

    def test_no_copy_and_no_network_means_no_names(self, tmp_path, caplog):
        d = AirlineDirectory.load(AirlineConfig(path=tmp_path / "none.csv"), FakeFetch(OSError()))
        assert d.name("SWA1") is None
        assert "no airline list" in caplog.text


@pytest.mark.skipif(
    not os.environ.get("ABOVETUSTIN_LIVE_ROUTES"),
    reason="set ABOVETUSTIN_LIVE_ROUTES=1 to download",
)
def test_live_download(tmp_path):
    d = AirlineDirectory.load(AirlineConfig(path=tmp_path / "airlines.csv"))
    assert d.name("SWA1") == "Southwest Airlines" and len(d) > 3000
