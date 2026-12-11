# Running AboveTustin as a service

The bot is a long-running process: it polls the receiver once a second and keeps a
headless browser page open on tar1090. Run it under systemd so it starts at boot,
restarts if it fails, and logs to the journal.

## Prerequisites

- readsb and tar1090 serving `aircraft.json` on the same machine or the LAN.
  wiedehopf's installers set both up:
  [readsb](https://github.com/wiedehopf/adsb-scripts/wiki/Automatic-installation-for-readsb),
  [tar1090](https://github.com/wiedehopf/tar1090).
- Google Chrome (or run `uv run playwright install chromium` and set
  `browser_channel = ""` in the config). `abovetustin check` launches it once to
  make sure.
- A config file at `~/.config/abovetustin/config.toml`, copied from
  `config.example.toml`, with the receiver position set and, to post, a
  `[bluesky]` section holding the handle and an app password, and a `[threads]`
  section with its token or an `[x]` section with its tokens to post there as
  well. Keep it mode 0600.

## Aircraft database

readsb only reports registration, type, the long type name, owner and year behind
`${desc}`, `${owner}` and `${year}`, and the flags behind the `military` rule
condition, when it is started with wiedehopf's aircraft database. The readsb
installer may already have done this; if `aircraft.json` entries have no `r`,
`t` or `dbFlags` keys, add it:

```sh
sudo wget -O /usr/local/share/tar1090/aircraft.csv.gz \
  https://github.com/wiedehopf/tar1090-db/raw/csv/aircraft.csv.gz
# in /etc/default/readsb, append to JSON_OPTIONS:
#   --db-file=/usr/local/share/tar1090/aircraft.csv.gz --db-file-lt
sudo systemctl restart readsb
```

The file is a snapshot; re-run the download now and then. readsb only writes
`dbFlags` when it is non-zero, so most aircraft never show it; `r` and `t` on
nearly every aircraft is the sign the database is on. `abovetustin check` warns
when the rules mention `military` and the receiver sends no database fields.

## Install

```sh
git clone https://github.com/kevinabrandon/AboveTustin ~/src/AboveTustin
cd ~/src/AboveTustin
uv sync
uv run abovetustin check                   # config, receiver and login all good?
uv run abovetustin run --dry-run           # watch a few sightings land in the log
mkdir -p ~/.config/systemd/user
cp deploy/abovetustin.service ~/.config/systemd/user/
# If the checkout is somewhere other than ~/src/AboveTustin, edit the two paths
# in the unit.
systemctl --user daemon-reload
systemctl --user enable --now abovetustin
loginctl enable-linger "$USER"             # run without an interactive login
```

## Operate

```sh
systemctl --user status abovetustin
journalctl --user -u abovetustin -f        # live log
systemctl --user restart abovetustin       # after changing the config
abovetustin compose --last 5               # what recent sightings would post as
```

Sightings are appended to `~/.local/share/abovetustin/sightings.jsonl` and images
to `~/.local/share/abovetustin/images/` by default, posted or not.

## Upgrade

```sh
cd ~/src/AboveTustin && git pull && uv sync && systemctl --user restart abovetustin
```

## Docker

The image `ghcr.io/kevinabrandon/abovetustin` holds the package, Python 3.12 and
Playwright's headless chromium with its libraries, built by CI for amd64 and
arm64: tag `edge` follows `master`, a version tag follows each release. The
`Dockerfile` at the repository root builds the same image locally
(`docker build -t abovetustin .`).

The container reads its config from `/config/config.toml` (the `ABOVETUSTIN_CONFIG`
environment variable sets `--config`'s default) and, with `XDG_DATA_HOME=/data`,
keeps the sightings log, images and airline list under `/data/abovetustin/`
unless the config gives them paths. So a config for the container differs from
the example only in where tar1090 is and in using the downloaded chromium rather
than Google Chrome:

```toml
[source]
url = "http://ultrafeeder/tar1090/data/aircraft.json"   # or wherever tar1090 is
[render]
url = "http://ultrafeeder/tar1090/"
browser_channel = ""
```

`docker-compose.yml` in this directory is a service written to sit next to an
[ultrafeeder](https://github.com/sdr-enthusiasts/docker-adsb-ultrafeeder)-style
stack: in the same compose file, the bot reaches tar1090 by the service's name
over the stack's network and publishes no port. Copy it beside your stack, put
`config.toml` in `./config` (readable by uid 1000, which the container runs as,
or set `user:`), and:

```sh
docker compose run --rm abovetustin check       # config, receiver, browser, login
docker compose up -d abovetustin
docker compose logs -f abovetustin
docker compose run --rm abovetustin compose --last 5
docker compose pull abovetustin && docker compose up -d abovetustin   # upgrade
```

The named volume `abovetustin-data` keeps the log and images across upgrades; a
bind mount works too, owned by the uid the container runs as. Chromium keeps its
certificate store there as well, under `pki/`. Headless chromium needs more
shared memory than Docker's 64 MB default, hence `shm_size: 1gb`.
