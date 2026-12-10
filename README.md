# calendar-sync

Sync your event schedule from [SpielerPlus](https://www.spielerplus.de/) into
Google Calendar. One-way: SpielerPlus is the source of truth, Google
Calendar gets created, updated and deleted to match it.

The project is split into three independent layers:

- **`calendar_sync.spielerplus`** — a client for SpielerPlus. It has no
  public API, so this scrapes the same server-rendered pages a browser
  would (login, optional profile/team switching, the "Events" page). The
  login/parsing flow is ported from the reverse-engineered Rust reference
  at [janic0/autospieler](https://github.com/janic0/autospieler/blob/main/src/main.rs).
- **`calendar_sync.google_calendar`** — a thin wrapper around the Google
  Calendar API v3 (OAuth installed-app flow + `google-api-python-client`).
- **`calendar_sync.sync`** — the sync logic on top, decoupled from both
  clients via `typing.Protocol`, so it can be tested with in-memory fakes.

Because SpielerPlus has no public API, the HTML selectors this project
relies on may need adjusting if SpielerPlus changes their markup — see
[Caveats](#caveats--known-limitations) below.

## How matching works

Every event created in Google Calendar carries a private [extended
property](https://developers.google.com/calendar/api/guides/extended-properties)
recording a `spielerplus-sync` tag and the SpielerPlus event's stable id
(`{event_type}-{event_id}`, e.g. `training-48213`). On every run:

1. Fetch all current events from SpielerPlus.
2. List only the Google Calendar events carrying our tag (via the API's
   `privateExtendedProperty` filter) — events you created manually are
   never touched.
3. Create events present in SpielerPlus but missing in Google Calendar.
4. Update events whose title/description/start/end changed.
5. Delete previously-synced Google Calendar events that no longer exist
   in SpielerPlus.

## Installation

Requires Python 3.10+. Prefer containers? See [Running with Docker](#running-with-docker).

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Configuration

Copy `.env.example` to `.env` and fill it in:

```bash
cp .env.example .env
```

| Variable | Required | Description |
| --- | --- | --- |
| `SPIELERPLUS_EMAIL` | yes | SpielerPlus login email |
| `SPIELERPLUS_PASSWORD` | yes | SpielerPlus login password |
| `SPIELERPLUS_USER_ID` | no | Profile/team id to switch to after login — only needed for shared logins that manage several profiles (see below) |
| `GOOGLE_CALENDAR_ID` | no (default `primary`) | Target Google Calendar id |
| `GOOGLE_CREDENTIALS_PATH` | no (default `google_credentials.json`) | OAuth client secret file downloaded from Google Cloud Console |
| `GOOGLE_TOKEN_PATH` | no (default `google_token.json`) | Where the OAuth refresh token is cached after the first login |
| `CALENDAR_SYNC_TIMEZONE` | no (default `Europe/Berlin`) | IANA timezone used for created events |
| `CALENDAR_SYNC_TAG` | no (default `spielerplus-sync`) | Tag used to identify events this tool manages |
| `CALENDAR_SYNC_USE_MEETING_TIME` | no (default `false`) | Start events at the meeting time ("Treffen") instead of the start time; the real start goes into the description. Can also be set per job as `use_meeting_time = true` in the jobs file |
| `CALENDAR_SYNC_INCLUDE_LOCATION` | no (default `false`) | Copy the event address ("Adresse" on the event's detail page) into the calendar entry's location. Costs one extra request per event. Can also be set per job as `include_location = true` |
| `CALENDAR_SYNC_LOCATION_LOOKAHEAD_DAYS` | no (default `14`) | Only events starting within this many days get their address looked up; events further out get it once they enter the window. A failed lookup keeps the current location instead of clearing it |
| `CALENDAR_SYNC_JOBS_FILE` | no | Path to a multi-job TOML config — see [Multiple jobs](#multiple-jobs) |

### Setting up Google Calendar API access

1. In [Google Cloud Console](https://console.cloud.google.com/), create a
   project and enable the **Google Calendar API**.
2. Create an **OAuth client ID** of type "Desktop app" and download the
   JSON as `google_credentials.json` (path configurable via
   `GOOGLE_CREDENTIALS_PATH`).
3. Run `calendar-sync google-login` once — it opens a browser for
   consent and caches a refresh token at `GOOGLE_TOKEN_PATH`. Subsequent
   `sync` runs (including on a headless server) reuse that token. In a
   container there is no browser, so use the copy/paste flow described in
   [Headless Google login](#headless-google-login).

### Multiple jobs

Some SpielerPlus logins manage several profiles under one account (e.g.
a shared family login covering multiple children/teams — SpielerPlus
calls this "switching users"). For a single such profile, just set
`SPIELERPLUS_USER_ID` in `.env` as usual. To sync **several** profiles,
each to its own Google Calendar, define a "job" per profile in a TOML
file instead:

```bash
cp jobs.example.toml jobs.toml   # then edit it
```

```toml
[[job]]
name = "u7"
spielerplus_user_id = "16828345"
google_calendar_id = "aaaa...@group.calendar.google.com"

[[job]]
name = "u9"
spielerplus_user_id = "16836032"
google_calendar_id = "bbbb...@group.calendar.google.com"
```

Every field except `name` is optional per job and falls back to the
matching value from `.env`/the environment (`SPIELERPLUS_USER_ID`,
`GOOGLE_CALENDAR_ID`, `CALENDAR_SYNC_TAG`, `CALENDAR_SYNC_TIMEZONE`,
`GOOGLE_TOKEN_PATH`) — see the comments in `jobs.example.toml` for the
full list and when you'd want to override one. `GOOGLE_CREDENTIALS_PATH`
(the OAuth client) is always shared across jobs.

You can also point several jobs at the same Google Calendar instead of
giving each its own — handy if you'd rather see every team in one place.
Give each such job its own `sync_tag` (so their managed events don't
collide) and a `title_prefix`, which gets prepended to every event title
as `[prefix]`, so events stay distinguishable, e.g.:

```toml
[[job]]
name = "u7"
spielerplus_user_id = "16828345"
google_calendar_id = "shared@group.calendar.google.com"
sync_tag = "spielerplus-sync-u7"
title_prefix = "U7"

[[job]]
name = "thomas"
spielerplus_user_id = "16999999"
google_calendar_id = "shared@group.calendar.google.com"
sync_tag = "spielerplus-sync-thomas"
title_prefix = "Thomas"
```

Point calendar-sync at the file with `CALENDAR_SYNC_JOBS_FILE=jobs.toml`
in `.env`, or pass `--jobs-file jobs.toml` on the command line. Once
configured, `sync`/`list-events`/`google-login` all become multi-job
aware:

```bash
calendar-sync list-jobs               # sanity-check the resolved config
calendar-sync google-login            # caches a token for every distinct calendar/account used
calendar-sync sync                    # runs every job, one after another
calendar-sync sync --job u7           # ...or just one
calendar-sync list-events --job u7    # list-events needs --job once there's more than one
```

All jobs share a single logged-in SpielerPlus session (switching profile
between jobs) rather than logging in once per job, and jobs targeting
the same Google account share one cached OAuth token. If one job fails
(e.g. a bad calendar id), `sync` still runs the remaining jobs and exits
non-zero at the end so the failure isn't silently swallowed.

## Usage

```bash
# One-time: cache a Google OAuth token
calendar-sync google-login

# Print what SpielerPlus currently has, without touching Google Calendar
calendar-sync list-events

# Sync SpielerPlus -> Google Calendar
calendar-sync sync
```

Run on a schedule (cron, systemd timer, CI) to keep the calendar in sync
periodically. `calendar-sync sync` is idempotent — running it repeatedly
without changes on SpielerPlus is a no-op. (Add `--jobs-file jobs.toml`
to any of the above to sync multiple profiles — see
[Multiple jobs](#multiple-jobs).)

## Running on a schedule with systemd

`scripts/install-systemd.sh` sets up a systemd **timer** (a cron-like,
declarative periodic job — not the `cron` daemon) that runs
`calendar-sync sync` on a schedule, plus a oneshot **service** it
triggers. Both are generated from the templates in `systemd/` at
install time, with your project path and interpreter substituted in.

```bash
# Every 15 minutes (default), as your own user -- no root needed
scripts/install-systemd.sh

# Or pick your own schedule (systemd calendar syntax, not cron syntax)
scripts/install-systemd.sh --on-calendar hourly
scripts/install-systemd.sh --on-calendar '*-*-* 06,18:00:00'   # twice a day
scripts/install-systemd.sh --on-calendar 'Mon..Fri *-*-* 07:00:00'
```

Validate a schedule pattern before installing with
`systemd-analyze calendar '<pattern>'` — it prints the next few times it
would fire. See `man systemd.time` for the full syntax.

Useful commands after installing:

```bash
systemctl --user list-timers calendar-sync.timer   # when it'll next run
systemctl --user start calendar-sync.service        # trigger a run right now
journalctl --user -u calendar-sync.service           # logs
scripts/uninstall-systemd.sh                          # remove it again
```

By default this installs a **per-user** unit
(`~/.config/systemd/user/`) that runs as you, with no `sudo` required —
appropriate since it holds your personal SpielerPlus/Google credentials.
The tradeoff: user services normally only run while you're logged in.
For a headless box (or to keep syncing after logout), enable lingering
once: `sudo loginctl enable-linger $USER`. The install script prints
this reminder.

For a shared/headless machine you'd rather manage system-wide, pass
`--system` (installs to `/etc/systemd/system/`, needs `sudo`, and runs
as whichever user you pass via `--run-as`, defaulting to whoever ran the
script — never as root). Uninstall with the matching
`scripts/uninstall-systemd.sh --system`.

Re-running `install-systemd.sh` (e.g. after changing `--on-calendar` or
editing a template) is safe — it overwrites the installed unit files and
re-enables the timer.

## Running with Docker

A container image is built from the `Dockerfile` in this repo and published to the GitHub
Container Registry by `.github/workflows/docker.yml` (see
[Publishing the image](#publishing-the-image)). It supports `linux/amd64`, `linux/arm64`
and `linux/arm/v7`, so it also runs on a Raspberry Pi 2 or newer.

By default the container runs `calendar-sync sync` in a loop, once every
`SYNC_INTERVAL_SECONDS` (default `3600`, i.e. hourly). A failed run is logged and retried
at the next interval; the container keeps running. It stops cleanly on `docker stop`.

### Quick start (Docker Compose)

Create a directory with this layout:

```
docker-compose.yml
.env                          # SPIELERPLUS_EMAIL / SPIELERPLUS_PASSWORD (+ optional settings)
config/
  jobs.toml                   # your jobs, see "Multiple jobs" (paths below are container paths)
  google_credentials.json     # OAuth client file from Google Cloud Console
data/                         # holds the cached Google token(s); must be writable by uid 1000
```

`docker-compose.yml`:

```yaml
services:
  calendar-sync:
    image: ghcr.io/YOUR_GITHUB_USER/calendar-sync:latest   # lowercase!
    restart: unless-stopped
    init: true
    env_file: .env
    environment:                      # these override same-named values in .env
      SYNC_INTERVAL_SECONDS: "3600"
      CALENDAR_SYNC_JOBS_FILE: /config/jobs.toml   # remove if you only sync one profile via .env
      GOOGLE_CREDENTIALS_PATH: /config/google_credentials.json
      GOOGLE_TOKEN_PATH: /data/google_token.json
      # CALENDAR_SYNC_USE_MEETING_TIME: "true"     # start events at the meeting time
      # CALENDAR_SYNC_INCLUDE_LOCATION: "true"     # copy the event address into the location
      # TZ: Europe/Vienna                          # timezone for log timestamps
    volumes:
      - ./config:/config:ro
      - ./data:/data
```

Then:

```bash
mkdir -p config data && sudo chown 1000:1000 data   # the container runs as uid 1000, not root
docker compose run --rm calendar-sync google-login  # one-time, see "Headless Google login"
docker compose up -d
docker compose logs -f                              # watch the sync runs
```

All settings from [Configuration](#configuration) work as environment variables (via `.env`
or `environment:`). Inside the container the Google paths default to
`/config/google_credentials.json` and `/data/google_token.json`. Relative paths (for example a
per-job `google_token_path = "token_u7.json"`) resolve against `/data`; use absolute paths for
anything under `/config`.

### Headless Google login

`calendar-sync google-login` normally opens a browser on the same machine, which a container
doesn't have (without a cached token, `sync` fails with `could not locate runnable browser`).
In the image, `google-login` is therefore replaced by a copy/paste flow. It still runs the
tool's own login command for every job in your `jobs.toml`, so token files, scopes and formats
are identical. Only the browser step differs:

```bash
docker compose run --rm calendar-sync google-login
```

1. The container prints a Google login link. Open it in a browser on **any** device (your
   PC or phone; the Pi can stay headless).
2. Sign in with the Google account that owns the calendar and approve access.
3. The browser then shows an error page ("localhost refused to connect"). **That is
   expected**, because nothing is listening there. Copy the **full URL** from the address bar.
4. Paste it into the terminal and press Enter. The token is written to `/data`
   (`./data/google_token.json` on the host). The login runs once per distinct token file:
   jobs that share a `google_token_path` share one login, and a job with its own
   `google_token_path` needs its own. Repeat steps 1 to 4 when prompted again.

Afterwards run `docker compose up -d` (or `docker compose restart`) so the loop picks the
token up. If the container logs `WARNING: no Google token yet` at startup, this step is
still missing.

Notes:

- Create the OAuth client in Google Cloud Console as type **Desktop app**; other types won't
  accept the `localhost` redirect.
- If your OAuth consent screen is in **Testing** mode, Google expires the refresh token after
  7 days and the sync stops with an authentication error. Publish the app ("In production")
  to avoid this. For personal use it can stay unverified (you'll see a "Google hasn't
  verified this app" screen during login).

### Other commands

Any arguments other than `loop` (the default) and `google-login` are passed to the
`calendar-sync` CLI:

```bash
docker compose run --rm calendar-sync list-jobs        # resolved jobs and token paths
docker compose run --rm calendar-sync list-events      # what SpielerPlus currently shows
docker compose run --rm calendar-sync sync             # one sync right now
docker compose run --rm calendar-sync sync --job u7    # only one job from jobs.toml
```

(`docker run` works the same way if you don't use Compose: mount the same two volumes, pass the
environment, and append the command.)

### Updating

```bash
docker compose pull && docker compose up -d
```

### Publishing the image

`.github/workflows/docker.yml` builds the multi-arch image and pushes it to
`ghcr.io/<owner>/<repo>` using the built-in `GITHUB_TOKEN` (no secrets to set up):

| Trigger | Result |
| --- | --- |
| push to `main` | tags `latest`, `main` and `sha-<commit>` |
| tag `v1.2.3` | tags `1.2.3`, `1.2` and `sha-<commit>` (the metadata action may also move `latest` for release tags) |
| pull request | build only, nothing is pushed |

To use it on your own copy: fork the repo and enable workflows in the **Actions** tab of the
fork. The first build takes 10 to 20 minutes because of the ARM emulation; later builds use
the cache. New GHCR packages are private by default. Either make the package public
(Packages → Package settings → Change visibility) or log in on the machine that runs it:

```bash
echo "$GITHUB_PAT" | docker login ghcr.io -u YOUR_GITHUB_USER --password-stdin   # PAT with read:packages
```

Image names must be lowercase.

To build locally instead:

```bash
docker build -t calendar-sync .
# or, for another architecture (e.g. a Pi from a PC):
docker buildx build --platform linux/arm/v7 -t calendar-sync --load .
```

The image runs as a non-root user and contains no credentials: `.env`, `jobs.toml`, the Google
client file and the token are excluded by `.dockerignore` and are only ever mounted or passed
at runtime. Keep your `.env` and `data/` out of version control.

### Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `webbrowser.Error: could not locate runnable browser` | No usable token at the job's token path. Run the [headless login](#headless-google-login) and check the path with `list-jobs`. |
| `Permission denied` writing the token | `./data` isn't writable by uid 1000: `sudo chown -R 1000:1000 data`. |
| Sync stops after about a week with an auth error | OAuth consent screen is in Testing mode; publish it (see above). |
| `403` from SpielerPlus | See the Cloudflare note under [Caveats](#caveats--known-limitations); check the logs for the exact response. |
| Events appear shifted by an hour | Check `CALENDAR_SYNC_TIMEZONE` (event timezone) and optionally `TZ` (container clock). |

## Development

```bash
pip install -e ".[dev]"
pytest                                        # run the test suite
pytest --cov=calendar_sync --cov-report=term-missing  # with coverage
```

Tests are fully offline:

- `calendar_sync.spielerplus.parser` is pure HTML-in/data-out and is
  tested against static fixtures in `tests/fixtures/`.
- `calendar_sync.spielerplus.client` is tested with the
  [`responses`](https://github.com/getsentry/responses) library mocking
  `spielerplus.de` HTTP calls.
- `calendar_sync.google_calendar.client` is tested against a mocked
  `googleapiclient` discovery `Resource`, asserting the request bodies
  and filters sent to the Calendar API without any real network calls.
- `calendar_sync.sync.service` is tested against in-memory fakes of both
  clients (see `tests/unit/test_sync_service.py`), independent of both
  SpielerPlus and Google.

## Project layout

```
src/calendar_sync/
  spielerplus/       # SpielerPlus client (HTTP session, HTML parser, models)
  google_calendar/    # Google Calendar API client (auth, CRUD, models)
  sync/                # SyncService tying the two together
  config.py            # Settings + multi-job (JobConfig/load_jobs) config
  cli.py                # `calendar-sync` command line entry point
tests/
  fixtures/             # Static SpielerPlus HTML samples used by parser tests
  unit/
jobs.example.toml        # Template for multi-job configuration (see above)
systemd/                 # calendar-sync.service / .timer templates
Dockerfile               # Container image (see Running with Docker)
docker/                  # entrypoint.sh (sync loop) and google_login.py (headless login)
docker-compose.yml       # Example Compose service
.github/workflows/       # docker.yml builds and publishes the image to GHCR
scripts/                 # install-systemd.sh / uninstall-systemd.sh
```

## Caveats & known limitations

- **Reverse-engineered HTML scraping.** SpielerPlus exposes no public
  API. The CSS selectors and login flow in
  `calendar_sync.spielerplus.parser`/`client` were ported from the Rust
  reference implementation and adapted, then validated end-to-end
  against a live SpielerPlus account (login, team list, and event
  parsing for `training`/`tournament` events all confirmed working). If
  SpielerPlus changes their markup, parsing will raise `ParseError` —
  check `parser.py` first when that happens.
- **Cloudflare in front of SpielerPlus.** `spielerplus.de` returns a
  bare `403` for requests carrying the default `python-requests`
  User-Agent, before login is even attempted. `SpielerPlusClient` sends
  a browser-like User-Agent by default to get past this (see
  `_DEFAULT_HEADERS` in `client.py`); this is unrelated to your
  credentials.
- **Event date resolution.** SpielerPlus displays event dates without a
  year. The year is inferred by assuming the event list only contains
  upcoming events (`resolve_event_date` in `parser.py`); see its
  docstring for the exact heuristic.
- **Estimated end times.** If SpielerPlus doesn't publish an end time,
  it's estimated as `start + 2h` and the event is flagged
  `end_is_estimated=True` (surfaced in the synced event's description).
- **One-way sync only.** Changes made directly in Google Calendar are
  never written back to SpielerPlus, and attendance/participation is not
  synced in either direction (though `SpielerPlusClient.set_attendance`
  exists and is unit-tested, in case you want to build on it).
