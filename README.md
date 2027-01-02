# Bobine, a self-hosted film and series tracker

Web app that keeps track of the films, series and anime I watch and rate, and estimates the rating
I would give to the ones I have not seen. It replaces my Trakt account: one import brings the whole
history over. Built with FastAPI, SQLite and the [TMDB](https://www.themoviedb.org) catalogue.

![Home page: new titles on streaming, then recommendations](docs/img/home.jpg)

> **Scope.** By default, one user on their own computer: there is no login, and the server only
> answers to that computer. An [online mode](#online-mode) gives each person an account: I
> run it for a few friends. The screenshots show real
> titles from TMDB with random ratings, not my library. The rating estimate is only slightly better than simple
> baselines, see [Results](#results).

## Quick start

Needs [uv](https://docs.astral.sh/uv/). The demo needs no account and no key:

```bash
uv sync
uv run python scripts/demo.py     # http://127.0.0.1:8485/bobine
```

Its titles, posters and accounts are invented. `scripts/demo.py --tmdb` draws real ones instead, as in the
screenshots, and needs a TMDB key.

With a real library:

```bash
uv run python launch.pyw          # http://127.0.0.1:8484/bobine
```

Then add a free [TMDB key](https://www.themoviedb.org/settings/api) in the settings page. On Windows, a
shortcut to `pythonw launch.pyw` starts the app without a terminal. To bring a Trakt export in:

```bash
uv run python -m repaire.films.trakt_import export.zip
```

## Features

- Browse the TMDB catalogue, or the library, by type, genre, year and rating ranges. Animation
  splits into anime, cartoons and animated films
- Mark as watched, rate from 1 to 10, add to the watchlist or turn down, straight from the posters.
  A series is watched as a whole, unless its page says which seasons
- Keep only what is on streaming in at least one country (no rental, no cinema)
- Recommendations sorted by estimated rating, from 20 rated titles on, and a random pick from the watchlist.
  Titles marked "Not interested" lower the similar ones
- Calendar of new episodes, for the series rated 6 or more
- Statistics: time spent, ratings compared with the public, genres, languages, favourite directors
  and actors, hidden gems
- Daily local backups, plus a copy in a folder of your choice, such as a synchronised one

![Statistics page](docs/img/statistics.jpg)

## Architecture

```mermaid
flowchart LR
    A[Trakt export<br/>zip of JSON files] -->|trakt_import.py| B[(SQLite)]
    C[TMDB API] -->|enrichment.py<br/>background refresh| B
    B -->|recommendations.py| D[Ridge regression<br/>estimated ratings]
    B --> E[FastAPI + Jinja]
    C -->|live search, cached trends| E
    D --> E
    E --> F[Browser]
```

- **One view for the status.** Viewings, ratings and the watchlist are separate tables. The
  `library` SQL view derives from them whether a title is seen or planned, so it is never stored twice.
- **Repeatable import.** Trakt splits long lists into numbered files, and gave new identifiers to
  the history between two exports: matching on them would have doubled 11,581 viewings. A viewing is
  therefore recognised by its title, episode and date.
- **No front-end build.** Pages are rendered on the server, with a short script to avoid full reloads.

## Rating estimate

TMDB lists related titles for each title of the library: these are the candidates. Each one is
described by:

| Feature | Meaning |
|---|---|
| Neighbours | How I rated its related titles, weighted by closeness |
| Public rating | Pulled towards the average when votes are few |
| Type | Series or not, Asian animation or not |
| Year and votes | Release year, and number of public votes on a log scale |
| Genres, language, decade | One yes/no column each, when at least three rated titles share it |

A ridge regression, written in plain Python, learns the weights from my ratings. When it describes a
title I rated, that rating is left out of the neighbours, otherwise the model would learn from the
answer.

The first version, which summed up the genres in one number, is still there: add
`"rating_model": "simple"` to `data/settings.json` to use it.

### Results

10-fold cross-validation on my 774 ratings, December 2026:

| Prediction | Mean absolute error |
|---|---|
| Model | **1.14** |
| My median rating | 1.17 |
| First version of the model | 1.21 |
| Public rating | 1.23 |
| My average rating | 1.25 |

- The correlation between estimates and real ratings is 0.40, against 0.28 for the first version.
- Learning on the oldest 486 ratings to predict the 288 that followed gives an error of 1.39,
  against 1.47 for the first version.
- Ranking is where it helps: I rated the top 20 % of its predictions 7.93 on average, against 7.11
  for all titles.
- Also tried: directors, actors, keywords, countries, plot embeddings, nearest neighbours, gradient
  boosting and averages of several models. None did clearly better on the ratings that came later.
- The ratings are biased: I mostly watch what I expect to like, so there are few low ones to learn from.

`uv run python -m repaire.films.recommendations` runs the same measure on the local library.

## Coffre: savings and investments

The hub also hosts Coffre (`/coffre`), which replaces the Notion table where I followed my accounts.
It is a first version:

- Net worth, gains, compounded yearly return, expected yearly income, and their evolution next to
  the money invested
- A map of the accounts, sized by amount and grouped by type, availability, yield or plan
- Cash flow of a typical month: what comes in, what is spent, what is invested and what is left.
  Each line can have an emoji and a color, and an expense can be dragged to another section.
  Each amount is changed by clicking it on the drawing
- A to-do list, with the next step of each account, and where each one stands
- The referral link of each platform, arranged as a recommended setup, with what it brings to each side and what to buy there
- Between two updates, a value typed by hand grows with the expected rate and the amount added each month
- One form to update every account at once. Deposits are typed apart, so they never count as gains

The settings connect banks through [Powens](https://www.powens.com). Each bank account can fill an
account of Coffre: its value is updated several times a day, and the transfers are counted as
deposits, not as gains. Some banks are only read when the user signs in: between two readings, the
shares follow their market price. The other values are typed by hand. The client secret is never
saved, and the access token stays in `data/settings.json`.

## Online mode

Both apps can be shared with a few people, with one account for the two. Visitors without an account can
browse the catalogue of Bobine and an invented example of Coffre, and save nothing. Each account has its own
folder, with its SQLite file and its access to the banks, so the pages and the
queries are the same as on one computer. Setting `REPAIRE_HOST` turns this mode on:

| Variable | Meaning |
|---|---|
| `REPAIRE_HOST` | Public name of the server, such as `bobine.example.com` |
| `REPAIRE_INVITE` | Secret of the invitation link: `/join?invite=<secret>`. Without it, nobody can join |
| `TMDB_API_KEY` | Key used for everyone |
| `REPAIRE_DATA` | Folder that holds the accounts and the libraries |

```bash
IP=0.0.0.0 PORT=8000 sh scripts/serve.sh   # reads these variables from .env
```

It must run behind a proxy that provides HTTPS: the session cookie is refused otherwise. A device stays
signed in for a year. Passwords are hashed with scrypt, and ten wrong ones block an account for
15 minutes. No email is asked, so a forgotten password is replaced on the server, with
`python -m repaire.accounts <name>`. The TMDB key and the backup folder are closed in this mode, and
backups are left to the host.

To bring a local library online, `scripts/films_only.py` copies it without anything from Coffre, and
`scripts/copy_coffre.py` copies Coffre alone into an existing account. Online, the values of Coffre are typed by
hand: the settings do not offer to connect a bank. The first account is the one of the person
who runs the server: it keeps the whole of Coffre. The others get a short version, with three kinds of accounts
and without the to-do list, the plan and the gains. They see the referrals of the first account
with their conditions, not its notes or amounts.

## Tests

```bash
uv run ruff check .
uv run pytest
```

The tests replace TMDB with fixed answers, so they need no key and no network. CI runs them on
Linux and Windows. The browser script has no automated test.

## Limits

- A series that has been started counts as seen: there is no per-episode tracking.
- All the lists of a Trakt export are merged into a single watchlist.
- The TMDB key, the library and the account values are stored unencrypted in `data/`, which is not versioned.
- Online, accounts are separate but not encrypted: whoever runs the server can read its files.

## Layout

```
repaire/            hub page, accounts, settings, database and backups
repaire/films/      Bobine: import, TMDB client, filters, statistics, recommendations
repaire/money/      Coffre: accounts, values over time, charts
repaire/templates/  Jinja pages
repaire/static/     style, script, icons, font
scripts/demo.py     demo library and accounts
tests/              pytest
launch.pyw          starts the server and opens the browser
```

`repaire` ("den" in French) is the hub that hosts both apps, and `coffre` means "safe".

## License

MIT. The Instrument Sans font is under the SIL Open Font License.
Posters and pictures in the screenshots come from TMDB and belong to their owners.
This product uses the TMDB API but is not endorsed or certified by TMDB. Streaming availability is
provided by JustWatch through TMDB.
