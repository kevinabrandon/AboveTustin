import os

import pytest

from abovetustin.render import tar1090

CONFIG = tar1090.RenderConfig(url="http://localhost/tar1090/", zoom=11, grid_deg=0.1)


class TestSnap:
    @pytest.mark.parametrize(
        ("position", "expected"),
        [
            ((33.7458, -117.8261), (33.7, -117.8)),
            ((33.76, -117.86), (33.8, -117.9)),
            ((33.75, -117.85), (33.8, -117.8)),  # round half to even, like Python
            ((0.0, 0.0), (0.0, 0.0)),
        ],
    )
    def test_to_tenth_of_a_degree(self, position, expected):
        assert tar1090.snap(position, 0.1) == expected

    def test_finer_grid(self):
        assert tar1090.snap((33.7458, -117.8261), 0.01) == (33.75, -117.83)

    def test_result_is_never_the_input_unless_on_grid(self):
        assert tar1090.snap((33.7458, -117.8261), 0.1) != (33.7458, -117.8261)


class TestPageUrl:
    def test_centre_zoom_and_privacy_flags(self):
        url = tar1090.page_url(CONFIG, (33.7, -117.8))
        assert url.startswith("http://localhost/tar1090/?")
        assert "lat=33.7000" in url and "lon=-117.8000" in url and "zoom=11" in url
        assert "rangeRings=0" in url and "outlineWidth=0" in url
        for flag in ("hideSidebar", "hideButtons", "noVanish"):
            assert flag in url

    def test_defaults_are_flags_and_values(self):
        url = tar1090.page_url(CONFIG, (33.7, -117.8))
        assert "&hideSidebar&hideButtons&noVanish" in url
        assert "mapDim=0" in url and "toggles" not in url

    def test_url_params_pass_through_and_override(self):
        config = tar1090.RenderConfig(
            url=CONFIG.url,
            url_params={
                "enableLabels": True,
                "extendedLabels": 2,
                "baseMap": "esri",
                "overlays": "noaa_radar,tfrs",
                "mapDim": 0.45,
                "noVanish": False,
            },
        )
        url = tar1090.page_url(config, (33.7, -117.8))
        assert "&enableLabels" in url and "extendedLabels=2" in url
        assert "baseMap=esri" in url
        assert "overlays=noaa_radar%2Ctfrs" in url
        assert "mapDim=0.45" in url and "mapDim=0&" not in url
        assert "noVanish" not in url

    def test_info_panel_picks_the_photo_source_that_serves_bots(self):
        config = tar1090.RenderConfig(url=CONFIG.url, info_panel=True)
        url = tar1090.page_url(config, (33.7, -117.8))
        assert "toggles=planespottersAPI%2C0%2CplanespottingAPI%2C1" in url
        # and a user toggle still overrides
        config = tar1090.RenderConfig(
            url=CONFIG.url, info_panel=True, toggles={"planespottersAPI": True}
        )
        assert "planespottersAPI%2C1" in tar1090.page_url(config, (33.7, -117.8))

    def test_photo_source_sets_the_toggles(self):
        def url(source):
            return tar1090.page_url(
                tar1090.RenderConfig(url=CONFIG.url, info_panel=True, photo_source=source),
                (33.7, -117.8),
            )

        # planespotters.net photos are fetched by the bot, so the page's own
        # lookup stays off whatever the source.
        assert "planespottersAPI%2C0%2CplanespottingAPI%2C0" in url("planespotters")
        assert "planespottersAPI%2C0%2CplanespottingAPI%2C1" in url("planespotting")
        assert "planespottersAPI%2C0%2CplanespottingAPI%2C0" in url("none")

    def test_toggles(self):
        config = tar1090.RenderConfig(
            url=CONFIG.url, toggles={"MapDim": True, "useRouteAPI": True, "darkMode": False}
        )
        assert "toggles=MapDim%2C1%2CuseRouteAPI%2C1%2CdarkMode%2C0" in tar1090.page_url(
            config, (33.7, -117.8)
        )

    def test_receiver_layers_named(self):
        assert "Site position" in tar1090.RECEIVER_LAYERS
        assert "Range rings" in tar1090.RECEIVER_LAYERS


class TestLaunchOptions:
    def test_channel_when_configured(self):
        config = tar1090.RenderConfig(url=CONFIG.url, browser_channel="chrome")
        assert tar1090.launch_options(config) == {"headless": True, "channel": "chrome"}

    def test_downloaded_chromium_when_the_channel_is_empty(self):
        config = tar1090.RenderConfig(url=CONFIG.url, browser_channel="")
        assert tar1090.launch_options(config) == {"headless": True}


class TestCentreAndRings:
    def test_grid_centre_is_snapped(self):
        r = tar1090.Tar1090Renderer(CONFIG, (33.7458, -117.8261))
        assert r.center == (33.7, -117.8)

    def test_receiver_centre_is_exact(self):
        config = tar1090.RenderConfig(url=CONFIG.url, center="receiver")
        assert tar1090.Tar1090Renderer(config, (33.7458, -117.8261)).center == (33.7458, -117.8261)

    @pytest.mark.parametrize("mode", ["aircraft", "track"])
    def test_aircraft_relative_modes_open_on_the_grid_point(self, mode):
        config = tar1090.RenderConfig(url=CONFIG.url, center=mode)
        assert tar1090.Tar1090Renderer(config, (33.7458, -117.8261)).center == (33.7, -117.8)

    def test_unknown_centre_is_rejected(self):
        with pytest.raises(ValueError, match="center must be one of"):
            tar1090.map_center(tar1090.RenderConfig(url=CONFIG.url, center="house"), (0.0, 0.0))

    def test_default_rings_are_one_two_five_miles(self):
        assert tar1090.ring_distances_mi(CONFIG) == pytest.approx([1.0, 2.0, 5.0])

    def test_rings_convert_from_si(self):
        config = tar1090.RenderConfig(url=CONFIG.url, ring_distances_m=(1609.344, 8046.72))
        assert tar1090.ring_distances_mi(config) == pytest.approx([1.0, 5.0])


class FakePage:
    """Records the scripts render() runs, in place of a browser page."""

    def __init__(self, planes=("a1b2c3",)):
        self.planes = set(planes)
        self.calls: list[tuple[str, object]] = []

    def evaluate(self, script, arg=None):
        self.calls.append((script, arg))
        if script is tar1090._SELECT_JS:
            return arg in self.planes
        return None

    def wait_for_timeout(self, ms):
        pass

    def wait_for_function(self, script, timeout=None, polling=None):
        self.calls.append(("wait_for_function", (script, timeout)))
        if getattr(self, "photo_never_loads", False):
            from playwright.sync_api import TimeoutError as PlaywrightTimeout

            raise PlaywrightTimeout("photo")

    def screenshot(self, type="png", quality=None):
        self.screenshots = getattr(self, "screenshots", []) + [(type, quality)]
        return b"\x89PNG-fake" if type == "png" else b"\xff\xd8-fake"


def renderer_with_fake_page(**overrides):
    config = tar1090.RenderConfig(url=CONFIG.url, zoom=11, **overrides)
    r = tar1090.Tar1090Renderer(config, (33.7458, -117.8261))
    r._page = FakePage()
    return r, r._page


class TestFraming:
    POSITION = (33.76, -117.80)

    def test_grid_mode_centres_on_the_grid_point(self):
        r, page = renderer_with_fake_page(center="grid")
        image = r.render("a1b2c3", self.POSITION)
        assert image.data == b"\xff\xd8-fake"
        assert (image.media_type, image.width_px, image.height_px) == ("image/jpeg", 1280, 720)
        assert page.screenshots == [("jpeg", 85)]
        assert (tar1090._CENTER_JS, [33.7, -117.8, 11]) in page.calls

    def test_waits_for_the_photo_only_with_the_info_panel(self):
        r, page = renderer_with_fake_page(center="grid")
        r.render("a1b2c3", self.POSITION)
        assert not any(c[0] == "wait_for_function" for c in page.calls)
        r, page = renderer_with_fake_page(center="grid", info_panel=True, photo_wait_s=5.0)
        r.render("a1b2c3", self.POSITION)
        assert ("wait_for_function", (tar1090._PHOTO_SETTLED_JS, 5000.0)) in page.calls
        r, page = renderer_with_fake_page(center="grid", info_panel=True, photo_wait_s=0.0)
        r.render("a1b2c3", self.POSITION)
        assert not any(c[0] == "wait_for_function" for c in page.calls)

    def test_late_photo_does_not_stop_the_screenshot(self, caplog):
        r, page = renderer_with_fake_page(center="grid", info_panel=True, photo_wait_s=2.0)
        page.photo_never_loads = True
        with caplog.at_level("INFO"):
            image = r.render("a1b2c3", self.POSITION)
        assert image.data == b"\xff\xd8-fake"
        assert "photo for a1b2c3 did not load within 2 s" in caplog.text

    def test_planespotters_photo_is_seeded_into_the_page(self):
        from abovetustin.source.photos import Photo

        r, page = renderer_with_fake_page(
            center="grid", info_panel=True, photo_source="planespotters"
        )
        photo = Photo(b"\xff\xd8", "image/jpeg", "https://p.example/1", "Someone")
        r.render("a1b2c3", self.POSITION, photo)
        seeds = [arg for script, arg in page.calls if script == tar1090._SEED_PHOTO_JS]
        assert seeds == [
            [
                [
                    {
                        "thumbnail": {"src": "data:image/jpeg;base64,/9g="},
                        "link": "https://p.example/1",
                        "photographer": "Someone",
                    }
                ]
            ]
        ]
        scripts = [script for script, _ in page.calls if script != "wait_for_function"]
        assert scripts[-2:] == [tar1090._DESELECT_JS, tar1090._RESET_PHOTO_JS]

    def test_planespotters_without_a_photo_seeds_an_empty_answer(self):
        r, page = renderer_with_fake_page(
            center="grid", info_panel=True, photo_source="planespotters"
        )
        r.render("a1b2c3", self.POSITION, None)
        assert (tar1090._SEED_PHOTO_JS, [[]]) in page.calls

    def test_other_sources_do_not_seed(self):
        for source in ("planespotting", "none"):
            r, page = renderer_with_fake_page(center="grid", info_panel=True, photo_source=source)
            r.render("a1b2c3", self.POSITION)
            assert not any(s == tar1090._SEED_PHOTO_JS for s, _ in page.calls)

    def test_png_when_asked(self):
        r, page = renderer_with_fake_page(image_format="png", width_px=800, height_px=800)
        image = r.render("a1b2c3", self.POSITION)
        assert image.data == b"\x89PNG-fake"
        assert (image.media_type, image.width_px, image.height_px) == ("image/png", 800, 800)
        assert page.screenshots == [("png", None)]

    def test_receiver_mode_centres_on_the_receiver(self):
        r, page = renderer_with_fake_page(center="receiver")
        r.render("a1b2c3", self.POSITION)
        assert (tar1090._CENTER_JS, [33.7458, -117.8261, 11]) in page.calls

    def test_aircraft_mode_centres_on_the_closest_approach(self):
        r, page = renderer_with_fake_page(center="aircraft")
        r.render("a1b2c3", self.POSITION)
        assert (tar1090._CENTER_JS, [33.76, -117.8, 11]) in page.calls

    def test_track_mode_fits_the_trail_capped_at_zoom(self):
        r, page = renderer_with_fake_page(center="track")
        r.render("a1b2c3", self.POSITION)
        assert (
            tar1090._FIT_TRACK_JS,
            ["a1b2c3", 33.76, -117.8, 11, tar1090.TRACK_PADDING_PX],
        ) in page.calls
        assert not any(script is tar1090._CENTER_JS for script, _ in page.calls)

    def test_selects_then_frames_then_deselects(self):
        r, page = renderer_with_fake_page(center="grid")
        r.render("a1b2c3", self.POSITION)
        scripts = [script for script, _ in page.calls if script != "wait_for_function"]
        assert scripts == [tar1090._SELECT_JS, tar1090._CENTER_JS, tar1090._DESELECT_JS]

    def test_unknown_aircraft(self):
        r, page = renderer_with_fake_page()
        with pytest.raises(tar1090.RenderError, match="not on the map"):
            r.render("000000", self.POSITION)
        assert len(page.calls) == 1

    def test_browser_failure_is_a_render_error(self):
        r, page = renderer_with_fake_page()
        page.screenshot = lambda **kw: (_ for _ in ()).throw(RuntimeError("gone"))
        with pytest.raises(tar1090.RenderError, match="browser failure: gone"):
            r.render("a1b2c3", self.POSITION)


class TestReload:
    POSITION = (33.76, -117.80)

    def test_a_reload_that_fails_leaves_the_renderer_closed_until_the_next_try(self, caplog):
        # 2026-12-12: the page reload timed out. The old browser is closed
        # first (even if closing it fails too), the failure is raised for the
        # loop to log, render says the renderer is not open, and the next idle
        # poll tries again because the page is still stale.
        r, _ = renderer_with_fake_page(reload_after_s=3600.0)
        attempts = []

        class DeadBrowser:
            def close(self):
                raise RuntimeError("already gone")

        r._browser = DeadBrowser()
        r._opened_at = -10_000.0

        def failing_open():
            attempts.append(1)
            raise TimeoutError("Page.goto: Timeout 60000ms exceeded.")

        r._open = failing_open
        with caplog.at_level("WARNING"), pytest.raises(TimeoutError):
            r.reload_if_stale()
        assert r._browser is None and r._page is None
        assert "closing the browser failed: already gone" in caplog.text
        with pytest.raises(tar1090.RenderError, match="renderer is not open"):
            r.render("a1b2c3", self.POSITION)
        with pytest.raises(TimeoutError):
            r.reload_if_stale()
        assert attempts == [1, 1]

    def test_a_fresh_page_is_not_reloaded(self):
        r, page = renderer_with_fake_page(reload_after_s=3600.0)
        r._open = lambda: (_ for _ in ()).throw(AssertionError("must not reopen"))
        r._opened_at = tar1090.time.monotonic()
        r.reload_if_stale()
        assert r._page is page


@pytest.mark.skipif(
    not os.environ.get("ABOVETUSTIN_TAR1090_URL"),
    reason="set ABOVETUSTIN_TAR1090_URL to a live tar1090 to run the browser test",
)
def test_live_page_opens_and_hides_receiver_layers():
    from abovetustin.render.tar1090 import Tar1090Renderer

    config = tar1090.RenderConfig(url=os.environ["ABOVETUSTIN_TAR1090_URL"])
    with Tar1090Renderer(config, (33.7458, -117.8261)) as r:
        hidden = r._page.evaluate(
            "(t) => OLMap.getLayers().getArray().filter(l => t.includes(l.get('title')))"
            ".map(l => l.getVisible())",
            list(tar1090.RECEIVER_LAYERS),
        )
        assert hidden and not any(hidden)
        with pytest.raises(tar1090.RenderError, match="not on the map"):
            r.render("000000", (33.7458, -117.8261))
