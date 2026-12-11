# AboveTustin

AboveTustin watches a local ADS-B receiver and, whenever an aircraft passes close
overhead, posts a short note and a map of its track.

It started in 2016 as a Raspberry Pi in a Tustin, California window, under the
approach into Orange County Airport (SNA), tweeting as
[@AboveTustin](https://twitter.com/abovetustin). It posted tens of thousands of
times until moving day, when the Pi was one of the last things unplugged. The new
house isn't under an approach, so it sat in a box while the services it used were
retired. In 2026 it was rebuilt from the ground up and posts to Bluesky, to Threads
and, for the sightings worth paying X's per-post price for, to X.

## Quick start

You need four things:

* **readsb and tar1090** serving `aircraft.json` somewhere you can reach over HTTP
  (wiedehopf's install scripts set both up on a Pi or any Linux box)
* **Google Chrome**, or run `uv run playwright install chromium` once and set
  `browser_channel = ""` in the config
* **[uv](https://docs.astral.sh/uv/)**, which fetches Python 3.12 and the
  dependencies itself on the first run
* **A Bluesky account** with an app password (and, if you like, a Threads
  account with an API token or an X developer app with its tokens;
  `config.example.toml` says how to get them)

```sh
git clone https://github.com/kevinabrandon/AboveTustin && cd AboveTustin
mkdir -p ~/.config/abovetustin
cp config.example.toml ~/.config/abovetustin/config.toml   # set the receiver position, tar1090 URL and Bluesky login
uv run abovetustin check              # config, receiver and login
uv run abovetustin run --dry-run      # log and render sightings, post nothing
uv run abovetustin run                # post them
```

`deploy/README.md` covers running it as a systemd service that starts at boot and
restarts on failure, and as a Docker container from
`ghcr.io/kevinabrandon/abovetustin`, with a compose file for sitting next to an
ultrafeeder-style stack. `abovetustin compose` shows what recent sightings would
post as, for tuning the template and rules.

## How it works

The receiver (readsb) decodes the position reports that aircraft broadcast and
publishes them as JSON once a second. The bot polls that feed and applies one
rule, unchanged since 2016:

* An aircraft is **in the alarm zone** when it is closer than a configured
  distance *or* higher above the horizon than a configured elevation angle.
* While it is in the zone, remember its state at the **closest approach**.
* Once it has been out of the zone for a few consecutive polls, **post** the
  closest-approach sighting: callsign, distance, altitude, elevation, heading,
  speed, time, and a map image of the track.

A post looks like this:

```
#SKW4530 LAX-SNA : 0.2 mi away @ 1600 ft and 59.7° frm hrzn, heading SW @ 132.3mi/h 20:02:31. #ProbablyLanding
```

Under the text, a line of links can take the reader to the flight on adsb.fi
(tar1090's globe with the day's trace, free), adsb.lol, airplanes.live,
FlightAware or Flightradar24, whichever the config lists.

The bot also remembers how often it has posted each aircraft, counted from its
own log, so a template or a rule can say when one is back (`${seen}`,
`seen_min`): a first sighting, a regular, a frequent flyer.

The text comes from a template, and rules in the config add hashtags, swap in a
different template or skip the post altogether, by altitude, distance, speed,
heading, time of day, aircraft type, operator, age, military flag or whether the
route is known. Every sighting, posted or not, is appended to a JSON Lines log
under an id of its own, with a manifest of where it went: the URL of each post it
became and each webhook that was called. The Bluesky account can carry that
manifest too, as a public record per sighting that a web page can read without a
key, to link a Bluesky post to its Threads and X twins.

Each sighting is filled in from beyond the receiver:

* **Route**, where the flight came from and where it is going, from a
  configurable chain of sources: [adsb.im's route API](https://adsb.im), the one
  tar1090 uses, [Virtual Radar Server's standing data](https://github.com/vradarserver/standing-data)
  via adsb.lol, and FlightAware's AeroAPI for what they miss. See
  [Route data and its licences](#route-data-and-its-licences) for what each
  source allows.
* **Aircraft type, operator, owner and year**, from readsb's aircraft database.
* **A photo** of the airframe from [planespotters.net](https://www.planespotters.net),
  with the photographer's credit: drawn on the map image, or posted as a second
  image after the map (or before it) with the credit on the links line, or both.

The map image comes from [tar1090](https://github.com/wiedehopf/tar1090) through a
headless browser, so it looks like the map you already watch. It can be framed on a
fixed point near the receiver (the default, so posts don't all point at one spot),
on the receiver itself, on the aircraft at its closest approach, or fitted to the
whole track, with an optional receiver marker and distance rings. See
`config.example.toml`.

Each account can have a template, hashtags and rules of its own in place of the
shared ones, and can be limited to sightings with certain tags.

Besides Bluesky, Threads and X, a sighting can be sent to any HTTP endpoint through
**webhooks**, each with its own template and rules, for a display or a database
of your own.

## What's next

- [ ] X posts
- [ ] Other photo sources beside planespotters.net, so a post might carry
      several photos of the aircraft with the map

## History

v1 (2016 to 2020) was a handful of Python 3.4 scripts on a Raspberry Pi 2:
dump1090-mutability for the receiver, PhantomJS screenshots of its web map,
Twitter's v1.1 API, FlightAware's FlightXML3 for routes. By the time the Pi came
out of its box, every one of those had been retired. The last working v1 code is preserved at tag
[`v1.0.0`](https://github.com/kevinabrandon/AboveTustin/tree/v1.0.0).

v2 (2026) keeps the alarm-zone rule and the post template variables, and
replaces everything underneath: [readsb](https://github.com/wiedehopf/readsb) and
tar1090, Playwright, Bluesky, the route chain above, TOML configuration with the
receiver position and credentials outside the repo, SI units internally
(converted at the edges by [pint](https://pint.readthedocs.io/)), and a Python
3.12 package with tests and CI.

## Route data and its licences

The route is the one thing the receiver cannot hear, so it comes from
other people's data, and each source has terms on what may be kept and
published. The sightings log is permanent and the posts are public, so a
source only qualifies if its terms allow both. Checked 2026-12-08:

**FlightAware AeroAPI (Personal tier): allowed.** The
[Personal License Agreement](https://www.flightaware.com/commercial/aeroapi/AeroAPI_Personal_License_Jul2026_v2.pdf)
grants "personal, home, recreational, or academic" use and the creation of
Derivative Works, "new data points derived from AeroAPI Data". Raw responses
may not be stored "for a period longer than thirty (30) days", but "Derivative
Works may be stored in perpetuity", and FlightAware's
[tier table](https://www.flightaware.com/commercial/aeroapi/) describes the
Personal tier as "storage and distribution of derivative works for personal
or academic purposes only". The
bot stores nothing raw: `source/aeroapi.py` parses the response into a
`Route`, keeps that in memory for six hours and drops the JSON. The log record
and the post text are derivative works and are kept. No attribution is
required outside academic publication; the optional `#AeroAPI` template does
it anyway. One limit to respect: AeroAPI data may not be used "in conjunction
with or as a backfill to data sourced from any other real-time or
near-real-time flight data provider" without written permission. The route
API and the standing data are static route tables and the receiver is our
own, so the current chain is fine, but AeroAPI must not be combined with
Flightradar24, ADS-B Exchange, OpenSky or the like.

**Flightradar24 API: not allowed, so it will not be implemented.** The
[Storage Rules](https://fr24api.flightradar24.com/docs/storage-rules) say
"all data accumulated from the FR24 API should not be stored for more than
30 days from the date it was first received. After this period, all stored
data must be permanently deleted." Asked on 2026-12-08 whether a permanent
one-line-per-aircraft log and permanent public posts carrying the two airport
codes were acceptable for a personal, non-commercial project, Flightradar24
support (ticket 793422) said no: the limit applies to the log and to "any
third-party platforms where the data is published or stored, including social
media platforms such as Bluesky, regardless of whether the use is personal or
commercial". Reformatting the data into a sentence does not change this, in
their reading. Only the receiver's own data may be kept. A route that has to
be erased after 30 days is useless to a permanent log, so Flightradar24 is
not a route source for this project.

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Pull requests are welcome; see `CONTRIBUTING.md` for the workflow and the unit
convention.

## Credits

Written by [Kevin Brandon](https://github.com/kevinabrandon), with contributions
to v1 from [John Wiseman](https://github.com/wiseman) (Virtual Radar Server
support, aircraft identification), [Joseph Prochazka](https://github.com/jprochazka)
(the [adsb-receiver](https://github.com/jprochazka/adsb-receiver) integration),
[Sergiusz Paprzycki](https://github.com/spaprzycki) (FlightAware route lookup) and
[Scott Schulz](https://github.com/Jestre) (screenshot cropping). The original `flightdata.py` grew out of
[martinohanlon/flightdata](https://github.com/martinohanlon/flightdata).

MIT licensed.
