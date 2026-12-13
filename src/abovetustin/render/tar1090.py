"""Map images from tar1090, through a headless browser.

tar1090 already draws the map, the aircraft and their trails, so the
renderer keeps one browser page open on it and, when a sighting completes,
selects that aircraft and takes a screenshot. The page stays open between
sightings because that is where the trail history lives: readsb's JSON only
carries current positions, and tar1090 accumulates the track in the page as
the aircraft is watched.

The page is opened with the receiver's range rings and range outline
switched off, the layer with the receiver marker is hidden, and the info
panel (which prints the aircraft's distance from the receiver) is
suppressed; ``show_receiver = true`` puts the marker and rings back, at
``ring_distances``, and ``info_panel = true`` lets tar1090 show its
selected-aircraft panel, with the photo from ``photo_source``:
planespotting.be is fetched by tar1090 itself and needs nothing, but has
mostly European coverage; planespotters.net covers the world but blocks
headless browsers at its edge, so the bot fetches those photos
(``source.photos``) and hands them to tar1090 through :meth:`render`'s
``photo`` argument. That site asks automated clients to say who runs
them, hence ``operator_contact``. The photographer's credit comes with
each photo and tar1090 draws it under the picture.

``center`` chooses the framing of each image:

* ``grid``: the receiver position snapped to a ``grid_deg`` grid. The
  default, because the centres of many posts then cluster on a grid point
  rather than on the receiver.
* ``receiver``: the receiver itself.
* ``aircraft``: the aircraft at its closest approach.
* ``track``: the whole trail, fitted to the frame, zoomed in no further
  than ``zoom``.

``labels_selected_only`` uses tar1090's multi-select mode, in which only
selected aircraft carry a label, so with labels enabled the sighted
aircraft is labelled and the rest are not.

Everything tar1090 can do from its URL is passed through: ``url_params``
are added to the page URL (``enableLabels``, ``baseMap``, ``overlays``,
``mapDim`` and so on; ``true`` means a bare flag) and override the
renderer's own defaults, and ``toggles`` set the switches from tar1090's
settings menu (``MapDim``, ``useRouteAPI``, ``darkMode``, ...).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlencode

from abovetustin import units
from abovetustin.geomath import LatLonDeg
from abovetustin.render import MapImage
from abovetustin.source.photos import Photo

log = logging.getLogger(__name__)

#: tar1090 layer titles that reveal where the receiver is.
RECEIVER_LAYERS = ("Site position", "Range rings", "actual range outline")

_HIDE_LAYERS_JS = """(titles) => OLMap.getLayers().getArray().forEach(layer => {
    if (titles.includes(layer.get('title'))) layer.setVisible(false);
})"""
_SHOW_LAYERS_JS = """(titles) => OLMap.getLayers().getArray().forEach(layer => {
    if (titles.includes(layer.get('title'))) layer.setVisible(true);
})"""
# Rings are drawn in tar1090's display units; switch the page to statute
# miles so the ring labels read like the posts do.
_DRAW_RINGS_JS = """(miles) => {
    DisplayUnits = 'imperial';
    SiteCircles = true;
    SiteCirclesDistances = miles;
    SiteCirclesColors = ['#444444'];
    SiteCirclesLineDash = [6, 6];
    drawSiteCircle();
}"""
_HIDE_SIDEBAR_CSS = "#sidebar_container { display: none !important; }"
_HIDE_INFOBLOCK_CSS = "#selected_infoblock { display: none !important; }"
_SELECT_JS = """(hex) => {
    if (!g.planes[hex]) return false;
    selectPlaneByHex(hex, {noDeselect: true});
    return true;
}"""
_CENTER_JS = """([lat, lon, zoom]) => {
    OLMap.getView().setCenter(ol.proj.fromLonLat([lon, lat]));
    OLMap.getView().setZoom(zoom);
}"""
# Fit the view to the selected aircraft's trail; fall back to centring on
# the aircraft when there is no trail to fit.
_FIT_TRACK_JS = """([hex, lat, lon, zoom, pad]) => {
    const segs = (g.planes[hex].track_linesegs || []).filter(s => s.fixed);
    if (segs.length === 0) {
        OLMap.getView().setCenter(ol.proj.fromLonLat([lon, lat]));
        OLMap.getView().setZoom(zoom);
        return 0;
    }
    const here = ol.proj.fromLonLat([lon, lat]);
    let extent = [here[0], here[1], here[0], here[1]];
    segs.forEach(s => {
        const e = s.fixed.getExtent();
        extent = [Math.min(extent[0], e[0]), Math.min(extent[1], e[1]),
                  Math.max(extent[2], e[2]), Math.max(extent[3], e[3])];
    });
    OLMap.getView().fit(extent, {padding: [pad, pad, pad, pad], maxZoom: zoom});
    return segs.length;
}"""
_DESELECT_JS = "() => deselectAllPlanes()"
# Hand tar1090 the photo (or the lack of one) for the selected aircraft, in
# the shape its own planespotters.net lookup would have produced, and switch
# that lookup on so its refresh ticks take the cached path and draw it. The
# toggle goes off again in _RESET_PHOTO_JS, so tar1090 never calls out.
_SEED_PHOTO_JS = """([photos]) => {
    const p = SelectedPlane;
    if (!p) return false;
    planespottersAPI = true;
    showPictures = true;
    jQuery('#photo_container').removeClass('hidden');
    p.psAPIparam = p.registration != null ? 'DB' : 'hex';
    p.psAPIresponse = {photos: photos};
    displayPhoto();
    adjustInfoBlock();
    return true;
}"""
_RESET_PHOTO_JS = """() => {
    planespottersAPI = false;
    showPictures = false;
    jQuery('#photo_container').addClass('hidden');
}"""
# True once tar1090 has finished with the selected aircraft's photo: the
# database entry is in, planespotting.be has answered (a photo or none), and
# if there is a photo the <img> has loaded. Mirrors refreshPhoto() and
# displayPhoto() in tar1090's script.js.
_PHOTO_SETTLED_JS = """() => {
    const p = SelectedPlane;
    if (!p || !showPictures || p.icao[0] == '~') return true;
    if (!p.dbinfoLoaded || !p.psAPIresponse) return false;
    const photos = p.psAPIresponse.photos || p.psAPIresponse.images;
    if (!photos || photos.length == 0) return true;
    const img = document.getElementById('airplanePhoto');
    return !!img && img.complete && img.naturalWidth > 0;
}"""
_SELECTED_LABELS_ONLY_JS = "() => toggleMultiSelect('on')"


class RenderError(Exception):
    pass


CENTER_MODES = ("grid", "receiver", "aircraft", "track")
PHOTO_SOURCES = ("planespotting", "planespotters", "none")
#: Pixels between the fitted track and the frame edge in "track" mode.
TRACK_PADDING_PX = 60
DEFAULT_RING_DISTANCES_M = tuple(units.parse(f"{n} mi", "m") for n in (1, 2, 5))


@dataclass(frozen=True, slots=True)
class RenderConfig:
    #: The tar1090 page, e.g. ``http://localhost/tar1090/``.
    url: str
    zoom: int = 11
    width_px: int = 1280
    height_px: int = 720
    #: "jpeg" or "png". Bluesky's limit is 1,000,000 bytes per image and a
    #: 1280x720 PNG of the map is over it; a JPEG is a fifth of the size.
    image_format: str = "jpeg"
    jpeg_quality: int = 85
    #: One of CENTER_MODES; see the module docstring.
    center: str = "grid"
    grid_deg: float = 0.1
    #: Draw tar1090's receiver marker and range rings.
    show_receiver: bool = False
    #: Leave tar1090's selected-aircraft panel (photo, registration, distance
    #: from the receiver, ...) visible in the image.
    info_panel: bool = False
    #: With labels enabled (enableLabels in url_params), label only the sighted aircraft.
    labels_selected_only: bool = False
    #: With the info panel on, how long to wait for the aircraft photo to load
    #: before taking the screenshot without it. 0 does not wait.
    photo_wait_s: float = 8.0
    #: One of PHOTO_SOURCES. "planespotters" photos arrive through render()'s
    #: ``photo`` argument; the page itself is kept from calling out.
    photo_source: str = "planespotting"
    #: How to reach whoever runs this bot, a URL or email; planespotters.net
    #: requires it of automated clients. Not the photographer: that credit
    #: arrives with each photo.
    operator_contact: str = ""
    ring_distances_m: tuple[float, ...] = DEFAULT_RING_DISTANCES_M
    #: Playwright browser channel: "chrome", "msedge", or "" for its own chromium.
    browser_channel: str = "chrome"
    #: Reload the page this often, when nothing is being tracked, to keep its memory in check.
    reload_after_s: float = 3600.0
    #: Extra tar1090 URL parameters; True is a bare flag, False or None drops the parameter.
    url_params: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)
    #: tar1090 settings-menu toggles, applied via its ``toggles=`` parameter.
    toggles: Mapping[str, bool] = field(default_factory=dict)


def snap(position: LatLonDeg, grid_deg: float) -> LatLonDeg:
    """``position`` moved to the nearest point of a ``grid_deg`` grid."""
    return (
        round(round(position[0] / grid_deg) * grid_deg, 6),
        round(round(position[1] / grid_deg) * grid_deg, 6),
    )


def map_center(config: RenderConfig, receiver: LatLonDeg) -> LatLonDeg:
    """Where the page is centred when it opens, and the fixed centre for the
    ``grid`` and ``receiver`` modes. The aircraft-relative modes reframe per
    image and start from the grid point."""
    if config.center == "receiver":
        return receiver
    if config.center in CENTER_MODES:
        return snap(receiver, config.grid_deg)
    raise ValueError(f"center must be one of {CENTER_MODES}, not {config.center!r}")


def ring_distances_mi(config: RenderConfig) -> list[float]:
    """Ring radii in statute miles, which is how tar1090 is told to draw them."""
    return [units.Quantity(d_m, "m").to("mi").magnitude for d_m in config.ring_distances_m]


def page_url(config: RenderConfig, center: LatLonDeg) -> str:
    """The tar1090 URL the renderer opens: centred and quiet. The receiver's
    rings and outline are off here and turned back on after load when asked.
    ``config.url_params`` are applied last and win over these defaults."""
    params: dict[str, str | int | float | bool | None] = {
        "lat": f"{center[0]:.4f}",
        "lon": f"{center[1]:.4f}",
        "zoom": config.zoom,
        "rangeRings": 0,
        "outlineWidth": 0,
        "mapDim": 0,
        "hideSidebar": True,
        "hideButtons": True,
        "noVanish": True,
    }
    toggles = _default_toggles(config)
    toggles.update(config.toggles)
    if toggles:
        params["toggles"] = ",".join(f"{k},{int(bool(v))}" for k, v in toggles.items())
    params.update(config.url_params)
    parts = []
    for key, value in params.items():
        if value is False or value is None:
            continue
        parts.append(key if value is True else urlencode({key: value}))
    return f"{config.url}?{'&'.join(parts)}"


def _default_toggles(config: RenderConfig) -> dict[str, bool]:
    """Settings-menu toggles the renderer sets before the user's own."""
    toggles: dict[str, bool] = {}
    if config.info_panel:
        # planespotters.net photos are fetched by the bot and seeded into the
        # page, so that toggle stays off here and is raised only while drawing.
        toggles.update(
            planespottersAPI=False, planespottingAPI=config.photo_source == "planespotting"
        )
    return toggles


def _seed(photo: Photo | None) -> list[dict[str, object]]:
    """The ``photos`` list tar1090 expects, with the image inlined."""
    if photo is None:
        return []
    return [
        {
            "thumbnail": {"src": photo.data_url},
            "link": photo.link,
            "photographer": photo.photographer,
        }
    ]


def launch_options(config: RenderConfig) -> dict[str, object]:
    """Playwright's launch arguments: headless, in the configured browser channel
    when there is one, else the chromium Playwright downloaded."""
    launch: dict[str, object] = {"headless": True}
    if config.browser_channel:
        launch["channel"] = config.browser_channel
    return launch


def browser_problem(config: RenderConfig) -> str | None:
    """Launch the configured browser and close it again. Returns None when it
    works, else the first line of Playwright's error, such as the browser not
    being installed. The ``check`` command uses it so a wrong browser_channel
    fails at start-up instead of at the first sighting."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch(**launch_options(config)).close()
    except PlaywrightError as exc:
        return str(exc).strip().splitlines()[0]
    return None


class Tar1090Renderer:
    """Keeps a browser page open on tar1090 and screenshots selected aircraft.

    Use as a context manager. ``render`` raises :class:`RenderError` when the
    aircraft is not on the map or the browser has gone away; the caller
    decides whether a post goes out without an image.
    """

    def __init__(self, config: RenderConfig, receiver: LatLonDeg) -> None:
        self.config = config
        self.center = map_center(config, receiver)
        self._playwright = None
        self._browser = None
        self._page = None
        self._opened_at = 0.0

    def __enter__(self) -> Tar1090Renderer:
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        self._open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._close_browser()
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None

    def _open(self) -> None:
        assert self._playwright is not None
        self._browser = self._playwright.chromium.launch(**launch_options(self.config))
        self._page = self._browser.new_page(
            viewport={"width": self.config.width_px, "height": self.config.height_px}
        )
        self._page.goto(
            page_url(self.config, self.center), wait_until="networkidle", timeout=60_000
        )
        self._page.evaluate(_HIDE_LAYERS_JS, list(RECEIVER_LAYERS))
        if self.config.show_receiver:
            self._page.evaluate(_SHOW_LAYERS_JS, ["Site position", "Range rings"])
            self._page.evaluate(_DRAW_RINGS_JS, ring_distances_mi(self.config))
        if self.config.labels_selected_only:
            self._page.evaluate(_SELECTED_LABELS_ONLY_JS)
        self._page.add_style_tag(content=_HIDE_SIDEBAR_CSS)
        if not self.config.info_panel:
            self._page.add_style_tag(content=_HIDE_INFOBLOCK_CSS)
        self._opened_at = time.monotonic()
        log.info("tar1090 page open at %s", page_url(self.config, self.center))

    def reload_if_stale(self) -> None:
        """Reopen the page if it has been up longer than ``reload_after_s``.
        Call only when nothing is being tracked: the trails are lost. If the
        page will not open (a timeout, once, on 2026-12-12), the renderer is
        left closed, so ``render`` says so until the next call here tries
        again; the failure is raised for the caller to log."""
        if time.monotonic() - self._opened_at >= self.config.reload_after_s:
            log.info("reloading the tar1090 page")
            self._close_browser()
            try:
                self._open()
            except Exception:
                self._close_browser()
                raise

    def _close_browser(self) -> None:
        """Close the browser if there is one, swallowing a browser that is
        already gone; the page goes with it."""
        browser, self._browser, self._page = self._browser, None, None
        if browser is not None:
            try:
                browser.close()
            except Exception as exc:
                log.warning("closing the browser failed: %s", exc)

    def render(self, hex_code: str, position: LatLonDeg, photo: Photo | None = None) -> MapImage:
        """Image of the map with ``hex_code`` selected and its trail shown,
        framed per ``config.center``. ``position`` is the aircraft's
        closest-approach position. With ``photo_source = "planespotters"``,
        ``photo`` is what the bot fetched for it, None for no photo."""
        if self._page is None:
            raise RenderError("renderer is not open")
        try:
            if not self._page.evaluate(_SELECT_JS, hex_code):
                raise RenderError(f"{hex_code} is not on the map")
            self._frame(hex_code, position)
            if self.config.info_panel and self.config.photo_source == "planespotters":
                self._page.evaluate(_SEED_PHOTO_JS, [_seed(photo)])
            self._page.wait_for_timeout(1500)
            self._wait_for_photo(hex_code)
            if self.config.image_format == "jpeg":
                data = self._page.screenshot(type="jpeg", quality=self.config.jpeg_quality)
            else:
                data = self._page.screenshot(type="png")
            self._page.evaluate(_DESELECT_JS)
            if self.config.photo_source == "planespotters":
                self._page.evaluate(_RESET_PHOTO_JS)
        except RenderError:
            raise
        except Exception as exc:  # Playwright errors: browser gone, page crashed
            raise RenderError(f"browser failure: {exc}") from exc
        return MapImage(
            data,
            f"image/{self.config.image_format}",
            self.config.width_px,
            self.config.height_px,
        )

    def _wait_for_photo(self, hex_code: str) -> None:
        """Give planespotting.be and the photo itself time to arrive; the
        screenshot goes ahead without them when they are late."""
        assert self._page is not None
        if not self.config.info_panel or self.config.photo_wait_s <= 0:
            return
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        try:
            self._page.wait_for_function(
                _PHOTO_SETTLED_JS, timeout=self.config.photo_wait_s * 1000, polling=250
            )
        except PlaywrightTimeout:
            log.info("photo for %s did not load within %.0f s", hex_code, self.config.photo_wait_s)

    def _frame(self, hex_code: str, position: LatLonDeg) -> None:
        assert self._page is not None
        zoom = self.config.zoom
        if self.config.center == "track":
            self._page.evaluate(
                _FIT_TRACK_JS, [hex_code, position[0], position[1], zoom, TRACK_PADDING_PX]
            )
        elif self.config.center == "aircraft":
            self._page.evaluate(_CENTER_JS, [position[0], position[1], zoom])
        else:
            self._page.evaluate(_CENTER_JS, [self.center[0], self.center[1], zoom])
