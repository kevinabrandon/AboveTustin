from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from abovetustin import config

EXAMPLE = Path(__file__).resolve().parents[1] / "config.example.toml"

MINIMAL = """
[receiver]
latitude_deg = 33.7458
longitude_deg = -117.8261

[tracker]
distance_alarm = "2 km"
elevation_alarm_deg = 45
"""


def test_example_file_parses():
    cfg = config.load(EXAMPLE)
    assert cfg.receiver == (33.7458, -117.8261)
    assert cfg.source.url == "http://localhost/tar1090/data/aircraft.json"
    assert cfg.source.poll_interval_s == 1.0
    assert cfg.source.timeout_s == 10.0
    assert cfg.tracker.distance_alarm_m == pytest.approx(1931.2128)
    assert cfg.tracker.elevation_alarm_deg == 50.0
    assert cfg.tracker.wait_updates == 4
    assert cfg.tracker.max_position_age_s == 30.0
    assert cfg.log_path == Path("~/.local/share/abovetustin/sightings.jsonl").expanduser()
    assert cfg.render is not None
    assert cfg.render.url == "http://localhost/tar1090/"
    assert cfg.render.zoom == 11
    assert cfg.render.grid_deg == 0.1
    assert cfg.render.center == "grid"
    assert cfg.render.show_receiver is False
    assert cfg.render.ring_distances_m == pytest.approx((1609.344, 3218.688, 8046.72))
    assert cfg.render.reload_after_s == 3600.0
    assert cfg.render.photo_wait_s == 8.0
    assert (cfg.render.photo_source, cfg.render.operator_contact) == ("planespotting", "")
    assert cfg.image_dir == Path("~/.local/share/abovetustin/images").expanduser()
    assert cfg.post.template == config.DEFAULT_TEMPLATE
    assert cfg.post.hashtags == ("#ADSB", "#readsb")
    assert cfg.post.tz is None
    assert [r.tag for r in cfg.post.rules] == [
        "#AfterHours",
        "#2CloseForComfort",
        "#ProbablyLanding",
        "#UpInTheClouds",
        "#WayTheHeckUpThere",
        "#MovingQuickly",
        "#FlyingFast",
        None,
        None,
        "#WelcomeHome",
        "#ComeBackSoon",
        None,
        "#Military",
        "#Helicopter",
        "#AirAmbulance",
        "#Oddball",
        "#Vintage",
        "#Interesting",
        None,
        None,
        "#FirstSighting",
        "#Regular",
        "#FrequentFlyer",
        None,
    ]
    assert (
        cfg.post.rules[23].append == "${seen_ordinal} sighting."
        and cfg.post.rules[23].seen_min == 2
    )
    assert (cfg.post.rules[20].seen_min, cfg.post.rules[20].seen_max) == (None, 1)
    assert (cfg.post.rules[21].seen_min, cfg.post.rules[21].seen_max) == (5, 9)
    assert (cfg.post.rules[22].seen_min, cfg.post.rules[22].seen_max) == (10, None)
    assert cfg.post.rules[11].skip is True and cfg.post.rules[11].military is False
    assert cfg.post.rules[11].altitude_min_m == pytest.approx(7620.0)
    assert cfg.post.rules[12].military is True and cfg.post.rules[12].skip is False
    assert cfg.post.rules[13].categories == frozenset({"A7"})
    assert "reach air" in cfg.post.rules[14].operator_contains
    assert cfg.post.rules[16].year_max == 1979
    assert cfg.post.rules[17].interesting is True
    assert cfg.post.rules[18].desc_known is False and "${type}" in (
        cfg.post.rules[18].template or ""
    )
    assert cfg.post.rules[19].year_known is False and "${year}" not in (
        cfg.post.rules[19].template or ""
    )
    assert cfg.post.rules[7].route_known is True and "${route}" in (
        cfg.post.rules[7].template or ""
    )
    assert cfg.post.rules[8].anonymous is True and cfg.post.rules[8].template
    assert cfg.post.rules[9].destination == frozenset({"SNA"})
    assert cfg.post.rules[10].origin == frozenset({"SNA"})
    assert cfg.routes is not None
    assert cfg.routes.order == ("adsb.im", "standing-data")  # [aeroapi] is commented out
    assert cfg.routes.routeset_url == "http://adsb.im/api/0/routeset"
    assert cfg.routes.contact == "https://github.com/kevinabrandon/AboveTustin"
    assert cfg.routes.url.startswith("https://vrs-standing-data.adsb.lol/")
    assert (cfg.routes.timeout_s, cfg.routes.cache_s) == (10.0, 21600.0)
    assert cfg.routes.max_off_route_m == 150_000.0
    assert cfg.routes.max_past_end_m == 100_000.0
    assert cfg.routes.low_altitude_m == pytest.approx(3048.0)
    assert cfg.routes.terminal_radius_m == 100_000.0
    assert cfg.airlines is not None
    assert cfg.airlines.url.endswith("airlines/schema-01/airlines.csv")
    assert cfg.airlines.path == Path("~/.local/share/abovetustin/airlines.csv").expanduser()
    assert (cfg.airlines.timeout_s, cfg.airlines.refresh_s) == (30.0, 30 * 86400.0)
    assert cfg.aeroapi is None  # commented out in the example
    landing = cfg.post.rules[2]
    assert landing.altitude_min_m == pytest.approx(304.8)
    assert landing.altitude_max_m == pytest.approx(762.0)
    assert (landing.heading_min_deg, landing.heading_max_deg) == (157.5, 247.5)
    assert cfg.post.rules[0].hours == (time(23, 0), time(7, 0))
    assert cfg.bluesky is None


class TestPostSection:
    def test_timezone_and_weekdays(self):
        cfg = config.parse(
            MINIMAL
            + '[post]\ntimezone = "America/Los_Angeles"\n'
            + '[[post.rules]]\ntag = "#Weekend"\nweekdays = ["Saturday", "sun"]\n'
        )
        assert cfg.post.tz == ZoneInfo("America/Los_Angeles")
        assert cfg.post.rules[0].weekdays == frozenset({"sat", "sun"})

    def test_bad_timezone(self):
        with pytest.raises(config.ConfigError, match="unknown time zone 'Mars/Olympus'"):
            config.parse(MINIMAL + '[post]\ntimezone = "Mars/Olympus"\n')

    def test_bad_template_variable(self):
        with pytest.raises(
            config.ConfigError, match=r"\[post\] template: unknown template variable"
        ):
            config.parse(MINIMAL + '[post]\ntemplate = "${altitude}"\n')

    def test_rule_needs_tag_or_template(self):
        with pytest.raises(
            config.ConfigError,
            match=r"\[post.rules\[0\]\] needs a tag, a template, an append or skip",
        ):
            config.parse(MINIMAL + '[[post.rules]]\naltitude_max = "1000 ft"\n')

    def test_skip_rule(self):
        cfg = config.parse(MINIMAL + "[[post.rules]]\nskip = true\nmilitary = false\n")
        assert cfg.post.rules[0].skip is True and cfg.post.rules[0].military is False
        with pytest.raises(config.ConfigError, match="a skip rule posts nothing"):
            config.parse(MINIMAL + '[[post.rules]]\nskip = true\ntag = "#x"\n')
        with pytest.raises(config.ConfigError, match="skip must be true or false"):
            config.parse(MINIMAL + '[[post.rules]]\nskip = "yes"\n')

    def test_rule_unknown_key(self):
        with pytest.raises(
            config.ConfigError, match=r"post.rules\[0\]\] unknown key\(s\): altitude"
        ):
            config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\naltitude = "1000 ft"\n')

    def test_rule_bad_hours_and_weekday(self):
        with pytest.raises(config.ConfigError, match='hours must look like "23:00-07:00"'):
            config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nhours = "late"\n')
        with pytest.raises(config.ConfigError, match="unknown day"):
            config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nweekdays = ["funday"]\n')

    def test_rule_quantity_dimension(self):
        with pytest.raises(config.ConfigError, match="speed_min: '300 ft'"):
            config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nspeed_min = "300 ft"\n')

    def test_rules_must_be_an_array_of_tables(self):
        with pytest.raises(config.ConfigError, match="array of tables"):
            config.parse(MINIMAL + '[post]\nrules = "none"\n')


class TestWebhooks:
    RULES = '[[post.rules]]\ntag = "#Low"\naltitude_max = "1000 ft"\n'

    def test_full_and_defaults(self):
        cfg = config.parse(
            MINIMAL
            + self.RULES
            + '[[post.webhooks]]\nname = "clock"\nurl = "http://d.example/s?t=${text}&f=${flight}"\n'
            + 'template = "${flight} ${alt_ft}ft"\nonly_tagged = ["#Low"]\nhours = "08:00-22:00"\n'
            + 'method = "GET"\ntimeout = "5 s"\n'
            + '[[post.webhooks]]\nurl = "http://e.example/?text=${text}"\n'
        )
        clock, other = cfg.webhooks
        assert (clock.name, clock.method, clock.timeout_s) == ("clock", "GET", 5.0)
        assert clock.only_tagged == frozenset({"#Low"})
        assert clock.hours == (time(8, 0), time(22, 0))
        assert clock.template == "${flight} ${alt_ft}ft"
        assert (other.name, other.method, other.timeout_s) == ("webhook 2", "POST", 30.0)
        assert other.only_tagged == frozenset() and other.hours is None and other.template is None

    def test_none_by_default(self):
        assert config.parse(MINIMAL).webhooks == ()

    def test_rules_with_templates(self):
        cfg = config.parse(
            MINIMAL
            + '[[post.webhooks]]\nurl = "http://d.example/?t=${text}"\ntemplate = "${flight}"\n'
            + '[[post.webhooks.rules]]\nroute_known = true\ntemplate = "${flight} ${route}"\n'
            + '[[post.webhooks.rules]]\naltitude_max = "1000 ft"\ntemplate = "low ${flight}"\n'
        )
        (hook,) = cfg.webhooks
        assert [r.template for r in hook.rules] == ["${flight} ${route}", "low ${flight}"]
        assert hook.rules[0].route_known is True
        assert hook.rules[1].altitude_max_m == pytest.approx(304.8)

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ('name = "x"', r"\[post.webhooks\[0\]\] is missing url"),
            (
                'url = "http://x/?t=${text}"\n[[post.webhooks.rules]]\ntag = "#Low"',
                r"\[post.webhooks\[0\].rules\[0\]\] a webhook rule chooses the text",
            ),
            (
                'url = "http://x/?t=${text}"\n[[post.webhooks.rules]]\nskip = true',
                r"\[post.webhooks\[0\].rules\[0\]\] a webhook rule chooses the text",
            ),
            (
                'url = "http://x/?t=${text}"\n[[post.webhooks.rules]]\ntemplate = "${nope}"',
                r"\[post.webhooks\[0\].rules\[0\]\] template: unknown template variable",
            ),
            ('url = "http://x/?t=${txt}"', "url: unknown variable\(s\): txt"),
            ('url = "http://x/?t=${"', "url: malformed template"),
            (
                'url = "http://x/?t=${text}"\ntemplate = "${nope}"',
                "template: unknown template variable",
            ),
            ('url = "http://x/?t=${text}"\nonly_tagged = ["#Nope"]', "#Nope is not the tag of any"),
            ('url = "http://x/?t=${text}"\nonly_tagged = ["Low"]', "Low is not the tag of any"),
            ('url = "http://x/?t=${text}"\nonly_tagged = []', "must list at least one tag"),
            ('url = "http://x/?t=${text}"\nmethod = "PUT"', "method must be one of POST, GET"),
            ('url = "http://x/?t=${text}"\ncolour = "red"', "unknown key\(s\): colour"),
            ('url = "http://x/?t=${text}"\nhours = "late"', 'hours must look like "23:00-07:00"'),
        ],
    )
    def test_rejected(self, body, message):
        with pytest.raises(config.ConfigError, match=message):
            config.parse(MINIMAL + self.RULES + "[[post.webhooks]]\n" + body + "\n")


class TestAeroApiSection:
    def test_present(self):
        cfg = config.parse(MINIMAL + '[aeroapi]\napi_key = "k"\ndaily_limit = 40\n')
        assert cfg.aeroapi is not None
        assert (cfg.aeroapi.api_key, cfg.aeroapi.daily_limit) == ("k", 40)
        assert cfg.aeroapi.url == "https://aeroapi.flightaware.com/aeroapi"
        assert (cfg.aeroapi.timeout_s, cfg.aeroapi.cache_s) == (10.0, 21600.0)

    def test_absent_or_disabled(self):
        assert config.parse(MINIMAL).aeroapi is None
        assert config.parse(MINIMAL + '[aeroapi]\napi_key = "k"\nenabled = false\n').aeroapi is None

    def test_key_required(self):
        with pytest.raises(config.ConfigError, match=r"\[aeroapi\] is missing api_key"):
            config.parse(MINIMAL + "[aeroapi]\ndaily_limit = 5\n")


class TestBlueskySection:
    def test_present(self):
        cfg = config.parse(MINIMAL + '[bluesky]\nhandle = "a.b.c"\napp_password = "p"\n')
        assert cfg.bluesky is not None
        assert (cfg.bluesky.handle, cfg.bluesky.app_password) == ("a.b.c", "p")
        assert cfg.bluesky.service == "https://bsky.social"

    def test_missing_password_names_the_key(self):
        with pytest.raises(config.ConfigError, match=r"\[bluesky\] is missing app_password"):
            config.parse(MINIMAL + '[bluesky]\nhandle = "a.b.c"\n')

    def test_manifest_is_off_unless_asked_for(self):
        section = '[bluesky]\nhandle = "a.b.c"\napp_password = "p"\n'
        assert config.parse(MINIMAL + section).bluesky.manifest_collection is None
        on = config.parse(MINIMAL + section + "manifest = true\n")
        assert on.bluesky.manifest_collection == "io.github.kevinabrandon.abovetustin.sighting"
        own = config.parse(
            MINIMAL + section + 'manifest = true\nmanifest_collection = "com.example.above.pass"\n'
        )
        assert own.bluesky.manifest_collection == "com.example.above.pass"
        off = config.parse(MINIMAL + section + 'manifest_collection = "com.example.above.pass"\n')
        assert off.bluesky.manifest_collection is None

    def test_manifest_collection_must_look_like_a_reverse_domain(self):
        section = '[bluesky]\nhandle = "a.b.c"\napp_password = "p"\nmanifest = true\n'
        with pytest.raises(config.ConfigError, match=r"manifest_collection must be"):
            config.parse(MINIMAL + section + 'manifest_collection = "sightings"\n')
        with pytest.raises(config.ConfigError, match=r"manifest_collection must be"):
            config.parse(MINIMAL + section + 'manifest_collection = "a..b"\n')


class TestThreadsSection:
    BLUESKY = '[bluesky]\nhandle = "a.b.c"\napp_password = "p"\n'

    def test_absent(self):
        assert config.parse(MINIMAL).threads is None

    def test_defaults(self):
        cfg = config.parse(MINIMAL + self.BLUESKY + '[threads]\naccess_token = "TH..."\n')
        assert cfg.threads is not None
        assert cfg.threads.access_token == "TH..."
        assert cfg.threads.images == "bluesky"
        assert cfg.threads.topic_tag is True
        assert cfg.threads.timeout_s == 30.0
        assert cfg.threads.token_path == config.data_dir() / "threads_token.json"

    def test_values(self):
        cfg = config.parse(
            MINIMAL
            + '[threads]\naccess_token = "T"\nimages = "none"\ntopic_tag = false\n'
            + 'timeout = "10 s"\ntoken_path = "~/t.json"\n'
        )
        assert (cfg.threads.images, cfg.threads.topic_tag, cfg.threads.timeout_s) == (
            "none",
            False,
            10.0,
        )
        assert cfg.threads.token_path == Path("~/t.json").expanduser()

    def test_images_from_bluesky_need_a_bluesky_section(self):
        with pytest.raises(config.ConfigError, match=r"needs a \[bluesky\] section"):
            config.parse(MINIMAL + '[threads]\naccess_token = "T"\n')

    def test_unknown_image_source(self):
        with pytest.raises(config.ConfigError, match="images"):
            config.parse(MINIMAL + '[threads]\naccess_token = "T"\nimages = "imgur"\n')

    def test_topic_tag_fixed_or_switched_off(self):
        base = MINIMAL + '[threads]\naccess_token = "T"\nimages = "none"\n'
        assert config.parse(base + 'topic_tag = "#planespotting"\n').threads.topic_tag == (
            "planespotting"
        )
        assert config.parse(base + "topic_tag = false\n").threads.topic_tag is False
        for bad in ("topic_tag = 3", 'topic_tag = ""', 'topic_tag = "two words"'):
            with pytest.raises(config.ConfigError, match=r"\[threads\] topic_tag is a tag name"):
                config.parse(base + bad + "\n")

    def test_missing_token_names_the_key(self):
        with pytest.raises(config.ConfigError, match=r"\[threads\] is missing access_token"):
            config.parse(MINIMAL + self.BLUESKY + '[threads]\nimages = "bluesky"\n')


class TestXSection:
    KEYS = '[x]\nclient_id = "CID"\nclient_secret = "CS"\naccess_token = "A"\nrefresh_token = "R"\n'

    def test_absent(self):
        assert config.parse(MINIMAL).x is None

    def test_defaults(self):
        cfg = config.parse(MINIMAL + self.KEYS)
        assert cfg.x is not None
        assert (cfg.x.client_id, cfg.x.client_secret) == ("CID", "CS")
        assert (cfg.x.access_token, cfg.x.refresh_token) == ("A", "R")
        assert cfg.x.token_path == config.data_dir() / "x_token.json"
        assert cfg.x.links is False and cfg.x.alt_text is True
        assert cfg.x.timeout_s == 30.0 and cfg.x.only_tagged == frozenset()
        assert cfg.x_post == cfg.post

    def test_values(self):
        cfg = config.parse(
            MINIMAL
            + '[post]\n[[post.rules]]\ntag = "#Heli"\ncategory = ["helicopter"]\n'
            + self.KEYS
            + 'links = true\nalt_text = false\ntimeout = "10 s"\nonly_tagged = ["#Heli"]\n'
            + 'hashtags = ["#avgeek"]\ntoken_path = "~/x.json"\n'
        )
        assert (cfg.x.links, cfg.x.alt_text, cfg.x.timeout_s) == (True, False, 10.0)
        assert cfg.x.token_path == Path("~/x.json").expanduser()
        assert cfg.x.only_tagged == frozenset({"#Heli"})
        assert cfg.x_post.hashtags == ("#avgeek",) and cfg.post.hashtags == ()

    def test_missing_key_is_named(self):
        with pytest.raises(config.ConfigError, match=r"\[x\] is missing client_id"):
            config.parse(MINIMAL + self.KEYS.replace('client_id = "CID"\n', ""))
        cfg = config.parse(MINIMAL + self.KEYS.replace('refresh_token = "R"\n', ""))
        assert cfg.x.refresh_token == ""  # until x-login has run
        cfg = config.parse(MINIMAL + self.KEYS.replace('client_secret = "CS"\n', ""))
        assert cfg.x.client_secret == ""  # a public client has none

    def test_only_tagged_must_name_a_rule_tag(self):
        with pytest.raises(config.ConfigError, match=r"\[x\] only_tagged: #Nope is not the tag"):
            config.parse(MINIMAL + self.KEYS + 'only_tagged = ["#Nope"]\n')


class TestAccountOverrides:
    POST = (
        '[post]\ntemplate = "${flight} ${alt_ft}"\nhashtags = ["#ADSB"]\n'
        '[[post.rules]]\ntag = "#Low"\naltitude_max = "1000 ft"\n'
        '[[post.rules]]\nskip = true\naltitude_min = "40000 ft"\n'
    )
    BLUESKY = '[bluesky]\nhandle = "a.b.c"\napp_password = "p"\n'
    THREADS = '[threads]\naccess_token = "T"\n'

    def test_without_overrides_both_accounts_post_the_shared_text(self):
        cfg = config.parse(MINIMAL + self.POST + self.BLUESKY + self.THREADS)
        assert cfg.bluesky_post == cfg.post and cfg.threads_post == cfg.post
        assert cfg.bluesky.only_tagged == frozenset() and cfg.threads.only_tagged == frozenset()

    def test_threads_template_and_hashtags_replace_the_shared_ones(self):
        cfg = config.parse(
            MINIMAL
            + self.POST
            + self.BLUESKY
            + self.THREADS
            + 'template = "${flight} is ${dist_mi} mi away"\nhashtags = []\n'
        )
        assert cfg.bluesky_post == cfg.post
        assert cfg.threads_post.template == "${flight} is ${dist_mi} mi away"
        assert cfg.threads_post.hashtags == ()
        assert cfg.threads_post.rules == cfg.post.rules  # inherited
        assert cfg.threads_post.links == cfg.post.links

    def test_own_rules_replace_the_shared_ones_and_cannot_skip(self):
        cfg = config.parse(
            MINIMAL
            + self.POST
            + self.BLUESKY
            + self.THREADS
            + '[[threads.rules]]\ntag = "#Chopper"\ncategory = ["helicopter"]\n'
        )
        assert [r.tag for r in cfg.threads_post.rules] == ["#Chopper"]
        assert [r.tag for r in cfg.post.rules] == ["#Low", None]
        with pytest.raises(config.ConfigError, match=r"\[\[threads.rules\]\] cannot skip"):
            config.parse(
                MINIMAL
                + self.POST
                + self.BLUESKY
                + self.THREADS
                + '[[threads.rules]]\nskip = true\naltitude_min = "1 ft"\n'
            )
        with pytest.raises(config.ConfigError, match=r"\[threads.rules\[0\]\] unknown key"):
            config.parse(
                MINIMAL + self.POST + self.BLUESKY + self.THREADS + "[[threads.rules]]\nbogus = 1\n"
            )

    def test_bad_template_is_named(self):
        with pytest.raises(
            config.ConfigError, match=r"\[bluesky\] template: unknown template variable"
        ):
            config.parse(MINIMAL + self.BLUESKY + 'template = "${nope}"\n')

    def test_only_tagged_is_checked_against_the_rules_that_apply(self):
        cfg = config.parse(
            MINIMAL + self.POST + self.BLUESKY + 'only_tagged = ["#Low"]\n' + self.THREADS
        )
        assert cfg.bluesky.only_tagged == frozenset({"#Low"})
        with pytest.raises(
            config.ConfigError, match=r"#Nope is not the tag of any \[\[post.rules\]\]"
        ):
            config.parse(MINIMAL + self.POST + self.BLUESKY + 'only_tagged = ["#Nope"]\n')
        with pytest.raises(
            config.ConfigError, match=r"#Low is not the tag of any \[\[threads.rules\]\]"
        ):
            config.parse(
                MINIMAL
                + self.POST
                + self.BLUESKY
                + self.THREADS
                + 'only_tagged = ["#Low"]\n'
                + '[[threads.rules]]\ntag = "#Chopper"\ncategory = ["helicopter"]\n'
            )
        with pytest.raises(config.ConfigError, match="only_tagged must list at least one tag"):
            config.parse(MINIMAL + self.POST + self.BLUESKY + "only_tagged = []\n")


class TestRoutesSection:
    def test_can_be_disabled(self):
        assert config.parse(MINIMAL + "[routes]\nenabled = false\n").routes is None

    def test_values(self):
        cfg = config.parse(MINIMAL + '[routes]\nurl = "http://x/{callsign}"\ncache = "1 h"\n')
        assert cfg.routes is not None
        assert (cfg.routes.url, cfg.routes.cache_s, cfg.routes.timeout_s) == (
            "http://x/{callsign}",
            3600.0,
            10.0,
        )
        cfg = config.parse(MINIMAL + '[routes]\nrouteset_url = ""\ncontact = "mailto:me@x.y"\n')
        assert cfg.routes is not None
        assert (cfg.routes.routeset_url, cfg.routes.contact) == ("", "mailto:me@x.y")

    def test_default_order_is_every_configured_source_free_ones_first(self):
        assert config.parse(MINIMAL).routes.order == ("adsb.im", "standing-data")
        with_paid = config.parse(MINIMAL + '[aeroapi]\napi_key = "k"\n')
        assert with_paid.routes.order == ("adsb.im", "standing-data", "flightaware")
        off = config.parse(MINIMAL + '[aeroapi]\napi_key = "k"\nenabled = false\n')
        assert off.routes.order == ("adsb.im", "standing-data")
        no_api = config.parse(MINIMAL + '[routes]\nrouteset_url = ""\n')
        assert no_api.routes.order == ("standing-data",)

    def test_order_is_taken_as_written(self):
        cfg = config.parse(
            MINIMAL + '[routes]\norder = ["flightaware", "adsb.im"]\n[aeroapi]\napi_key = "k"\n'
        )
        assert cfg.routes.order == ("flightaware", "adsb.im")
        assert config.parse(MINIMAL + "[routes]\norder = []\n").routes.order == ()

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ('order = ["adsb.lol"]', r"order: unknown source\(s\) adsb.lol; the sources are"),
            ('order = ["adsb.im", "adsb.im"]', "order lists a source twice"),
            (
                'order = ["flightaware"]',
                r"order names flightaware, which needs an \[aeroapi\] section with api_key",
            ),
            (
                'order = ["adsb.im"]\nrouteset_url = ""',
                "order names adsb.im, which needs a routeset_url",
            ),
            ('order = "adsb.im"', "order must be a list of strings"),
        ],
    )
    def test_order_rejected(self, body, message):
        with pytest.raises(config.ConfigError, match=message):
            config.parse(MINIMAL + "[routes]\n" + body + "\n")

    def test_rule_route_source(self):
        cfg = config.parse(
            MINIMAL + '[[post.rules]]\ntag = "#AeroAPI"\nroute_source = ["flightaware"]\n'
        )
        assert cfg.post.rules[0].route_sources == ("flightaware",)
        with pytest.raises(config.ConfigError, match="route_source: unknown fr24; the sources are"):
            config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nroute_source = ["fr24"]\n')

    def test_airlines_can_be_disabled_and_configured(self):
        assert config.parse(MINIMAL + "[airlines]\nenabled = false\n").airlines is None
        cfg = config.parse(MINIMAL + '[airlines]\npath = "/tmp/a.csv"\nrefresh = "1 d"\n')
        assert cfg.airlines is not None
        assert (cfg.airlines.path, cfg.airlines.refresh_s) == (Path("/tmp/a.csv"), 86400.0)
        cfg = config.parse(MINIMAL + '[routes]\nmax_off_route = "100 mi"\n')
        assert cfg.routes is not None and cfg.routes.max_off_route_m == pytest.approx(160_934.4)
        cfg = config.parse(
            MINIMAL
            + '[routes]\nmax_past_end = "40 nmi"\nlow_altitude = "8000 ft"\n'
            + 'terminal_radius = "50 mi"\n'
        )
        assert cfg.routes is not None
        assert cfg.routes.max_past_end_m == pytest.approx(74_080.0)
        assert cfg.routes.low_altitude_m == pytest.approx(2438.4)
        assert cfg.routes.terminal_radius_m == pytest.approx(80_467.2)

    def test_rule_airports_are_upper_cased(self):
        cfg = config.parse(
            MINIMAL + '[[post.rules]]\ntag = "#Home"\ndestination = ["sna", "KLAX"]\n'
        )
        assert cfg.post.rules[0].destination == frozenset({"SNA", "KLAX"})
        assert cfg.post.rules[0].origin == frozenset()

    @pytest.mark.parametrize("value", ['"SNA"', "[]", '["S"]', '["TOOLONG"]'])
    def test_rule_airports_must_be_codes(self, value):
        with pytest.raises(config.ConfigError, match="origin must be a list of airport codes"):
            config.parse(MINIMAL + f'[[post.rules]]\ntag = "#x"\norigin = {value}\n')

    def test_rule_field_conditions(self):
        cfg = config.parse(
            MINIMAL
            + '[[post.rules]]\ntag = "#x"\ntype = ["ec35", " C172 "]\n'
            + 'category = ["Helicopter", "a1"]\ndesc_contains = ["Cessna"]\n'
            + 'operator_contains = ["FedEx", "federal express"]\nyear_min = 1950\nyear_max = 1979\n'
            + "interesting = false\ndesc_known = true\nyear_known = true\n"
        )
        rule = cfg.post.rules[0]
        assert rule.aircraft_types == frozenset({"EC35", "C172"})
        assert rule.categories == frozenset({"A7", "A1"})
        assert rule.desc_contains == ("Cessna",)
        assert rule.operator_contains == ("FedEx", "federal express")
        assert (rule.year_min, rule.year_max) == (1950, 1979)
        assert (rule.interesting, rule.desc_known, rule.year_known) == (False, True, True)

    @pytest.mark.parametrize(
        ("line", "message"),
        [
            ('category = ["boat"]', "category: unknown boat"),
            ("type = []", "type must list at least one value"),
            ('type = "EC35"', "type must be a list of strings"),
            ('year_max = "1979"', "year_max must be a whole number"),
            ("interesting = 1", "interesting must be true or false"),
        ],
    )
    def test_rule_field_conditions_rejected(self, line, message):
        with pytest.raises(config.ConfigError, match=message):
            config.parse(MINIMAL + f'[[post.rules]]\ntag = "#x"\n{line}\n')

    def test_rule_route_known_is_a_flag(self):
        cfg = config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nroute_known = false\n')
        assert cfg.post.rules[0].route_known is False
        cfg = config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\ndestination_known = false\n')
        assert cfg.post.rules[0].destination_known is False
        assert cfg.post.rules[0].route_known is None
        with pytest.raises(config.ConfigError, match="route_known must be true or false"):
            config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nroute_known = "yes"\n')


def test_rule_append_is_a_template():
    cfg = config.parse(
        MINIMAL + '[[post.rules]]\nseen_min = 2\nappend = "${seen_ordinal} sighting."\n'
    )
    assert cfg.post.rules[0].append == "${seen_ordinal} sighting." and cfg.post.rules[0].tag is None
    with pytest.raises(config.ConfigError, match="unknown template variable"):
        config.parse(MINIMAL + '[[post.rules]]\nappend = "${nope}"\n')
    with pytest.raises(config.ConfigError, match="takes no tag, template or append"):
        config.parse(MINIMAL + '[[post.rules]]\nskip = true\nappend = "x"\n')
    with pytest.raises(config.ConfigError, match="takes no tag, append or skip"):
        config.parse(
            MINIMAL
            + '[[post.webhooks]]\nurl = "http://x/?t=${text}"\n'
            + '[[post.webhooks.rules]]\nroute_known = true\ntemplate = "t"\nappend = "a"\n'
        )


def test_rule_seen_counts_are_integers():
    cfg = config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nseen_min = 2\nseen_max = 4\n')
    assert (cfg.post.rules[0].seen_min, cfg.post.rules[0].seen_max) == (2, 4)
    with pytest.raises(config.ConfigError, match="seen_min"):
        config.parse(MINIMAL + '[[post.rules]]\ntag = "#x"\nseen_min = "two"\n')


def test_post_links():
    cfg = config.parse(MINIMAL + '[post]\nlinks = ["adsb.fi", "flightaware"]\n')
    assert cfg.post.links == ("adsb.fi", "flightaware")
    assert config.parse(MINIMAL).post.links == ()
    with pytest.raises(config.ConfigError, match="unknown site.*fr24; the sites are adsb.fi"):
        config.parse(MINIMAL + '[post]\nlinks = ["fr24"]\n')
    with pytest.raises(config.ConfigError, match="twice"):
        config.parse(MINIMAL + '[post]\nlinks = ["adsb.fi", "adsb.fi"]\n')


def test_post_photo_and_the_lookup_it_needs():
    from abovetustin.source.photos import PhotoConfig

    plain = config.parse(MINIMAL)
    assert plain.post.photo == "none" and plain.photos is None
    cfg = config.parse(
        MINIMAL + '[post]\nphoto = "after"\n[render]\noperator_contact = "https://x.org"\n'
    )
    assert cfg.post.photo == "after" and cfg.photos == PhotoConfig(contact="https://x.org")
    with pytest.raises(config.ConfigError, match='photo = "before" needs \\[render\\] operator'):
        config.parse(MINIMAL + '[post]\nphoto = "before"\n')
    with pytest.raises(config.ConfigError, match="photo must be one of none, after, before"):
        config.parse(MINIMAL + '[post]\nphoto = "beside"\n')
    # The map panel's planespotters photo wants the lookup too; with the panel off, nothing does.
    panel = MINIMAL + (
        '[render]\ninfo_panel = true\nphoto_source = "planespotters"\noperator_contact = "x@y.z"\n'
    )
    assert config.parse(panel).photos == PhotoConfig(contact="x@y.z")
    assert config.parse(panel.replace("info_panel = true\n", "")).photos is None
    assert config.parse(panel.replace("[render]\n", "[render]\nenabled = false\n")).photos is None


def test_photo_source():
    cfg = config.parse(
        MINIMAL + '[render]\nphoto_source = "planespotters"\noperator_contact = "https://x.org"\n'
    )
    assert cfg.render is not None
    assert (cfg.render.photo_source, cfg.render.operator_contact) == (
        "planespotters",
        "https://x.org",
    )
    assert config.parse(MINIMAL + '[render]\nphoto_source = "none"\n').render.photo_source == "none"
    with pytest.raises(config.ConfigError, match="needs operator_contact"):
        config.parse(MINIMAL + '[render]\nphoto_source = "planespotters"\n')
    with pytest.raises(config.ConfigError, match="photo_source must be one of"):
        config.parse(MINIMAL + '[render]\nphoto_source = "flickr"\n')


def test_render_can_be_disabled():
    cfg = config.parse(MINIMAL + "[render]\nenabled = false\n")
    assert cfg.render is None
    with pytest.raises(config.ConfigError, match="enabled must be true or false"):
        config.parse(MINIMAL + '[render]\nenabled = "no"\n')


def test_render_centred_on_the_receiver_with_rings():
    cfg = config.parse(
        MINIMAL + '[render]\ncenter = "receiver"\nshow_receiver = true\nring_distances = ["2 km"]\n'
    )
    assert cfg.render is not None
    assert cfg.render.center == "receiver"
    assert cfg.render.show_receiver is True
    assert cfg.render.ring_distances_m == (2000.0,)


def test_render_labels_selected_only():
    assert config.parse(MINIMAL).render.labels_selected_only is False
    cfg = config.parse(MINIMAL + "[render]\nlabels_selected_only = true\n")
    assert cfg.render.labels_selected_only is True


def test_render_info_panel():
    assert config.parse(MINIMAL).render.info_panel is False
    assert config.parse(MINIMAL + "[render]\ninfo_panel = true\n").render.info_panel is True


def test_render_passthrough_tables():
    cfg = config.parse(
        MINIMAL
        + "[render.tar1090]\nenableLabels = true\nextendedLabels = 2\nmapDim = 0.45\n"
        + "[render.toggles]\nMapDim = true\nuseRouteAPI = true\n"
    )
    assert cfg.render is not None
    assert cfg.render.url_params == {"enableLabels": True, "extendedLabels": 2, "mapDim": 0.45}
    assert cfg.render.toggles == {"MapDim": True, "useRouteAPI": True}


def test_render_passthrough_rejects_nested_and_non_bool_toggles():
    with pytest.raises(config.ConfigError, match=r"\[render.tar1090\] nested must be strings"):
        config.parse(MINIMAL + "[render.tar1090]\nnested = [1, 2]\n")
    with pytest.raises(config.ConfigError, match=r"\[render.toggles\] MapDim must be true/false"):
        config.parse(MINIMAL + '[render.toggles]\nMapDim = "yes"\n')
    with pytest.raises(config.ConfigError, match=r"tar1090 must be a table"):
        config.parse(MINIMAL + '[render]\ntar1090 = "x"\n')


def test_render_bad_centre_and_rings():
    with pytest.raises(
        config.ConfigError, match="center must be one of grid, receiver, aircraft, track"
    ):
        config.parse(MINIMAL + '[render]\ncenter = "house"\n')
    with pytest.raises(config.ConfigError, match="ring_distances must be a list"):
        config.parse(MINIMAL + '[render]\nring_distances = "1 mi"\n')
    with pytest.raises(config.ConfigError, match="not a quantity compatible with 'm'"):
        config.parse(MINIMAL + '[render]\nring_distances = ["1 mi", "30 s"]\n')


def test_minimal_file_fills_defaults():
    cfg = config.parse(MINIMAL)
    assert cfg.tracker.distance_alarm_m == 2000.0
    assert cfg.tracker.elevation_alarm_deg == 45.0
    assert cfg.tracker.wait_updates == 4
    assert cfg.source.poll_interval_s == 1.0
    assert cfg.log_path == config.data_dir() / "sightings.jsonl"
    assert cfg.render is not None and cfg.render.browser_channel == "chrome"


def test_missing_file(tmp_path):
    with pytest.raises(config.ConfigError, match="no config file"):
        config.load(tmp_path / "nope.toml")


def test_invalid_toml():
    with pytest.raises(config.ConfigError, match="not valid TOML"):
        config.parse("[receiver\n")


def test_missing_section():
    with pytest.raises(config.ConfigError, match=r"missing \[tracker\] section"):
        config.parse("[receiver]\nlatitude_deg = 1\nlongitude_deg = 2\n")


def test_missing_key():
    with pytest.raises(config.ConfigError, match=r"\[receiver\] is missing longitude_deg"):
        config.parse("[receiver]\nlatitude_deg = 1\n[tracker]\n")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("1.2", "must be a string with units"),
        ('"1.2"', "not a quantity compatible with 'm'"),
        ('"30 s"', "not a quantity compatible with 'm'"),
        ('"nonsense"', "not a quantity compatible with 'm'"),
        ('"3 furlongs 2 s"', "not a quantity compatible with 'm'"),
    ],
)
def test_bad_quantities(value, message):
    text = MINIMAL.replace('distance_alarm = "2 km"', f"distance_alarm = {value}")
    with pytest.raises(config.ConfigError, match=message):
        config.parse(text)


def test_wrong_types():
    with pytest.raises(config.ConfigError, match="elevation_alarm_deg must be a number"):
        config.parse(MINIMAL.replace("elevation_alarm_deg = 45", 'elevation_alarm_deg = "45"'))
    with pytest.raises(config.ConfigError, match="wait_updates must be a whole number"):
        config.parse(MINIMAL + "wait_updates = 2.5\n")


class TestDataDir:
    def test_under_the_home_directory_by_default(self, monkeypatch):
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        assert config.data_dir() == Path("~/.local/share/abovetustin").expanduser()

    def test_xdg_data_home_moves_every_default_path(self, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", "/data")
        cfg = config.parse(MINIMAL)
        assert cfg.log_path == Path("/data/abovetustin/sightings.jsonl")
        assert cfg.image_dir == Path("/data/abovetustin/images")
        assert cfg.airlines is not None
        assert cfg.airlines.path == Path("/data/abovetustin/airlines.csv")

    def test_explicit_paths_win(self, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", "/data")
        cfg = config.parse(MINIMAL + '[log]\npath = "/elsewhere/log.jsonl"\n')
        assert cfg.log_path == Path("/elsewhere/log.jsonl")
