# Taste Engine

A Windows app that pulls my anime (MyAnimeList), music (Last.fm), books (Hardcover), and films and TV (TMDB) into one database on my PC. It shows how my taste compares with everyone else's, suggests what to watch, read, and listen to next, and makes a recap of every month and year. Not commercial, and everything stays on my computer.

![The Dashboard](docs/screenshots/dashboard.png)

*These are screenshots of the real app on my own profile, so those are my real lists and plays. No key or token shows up in any of them.*

```mermaid
flowchart LR
    APIs[MAL, Last.fm, Hardcover, TMDB APIs] --> Raw[raw pages] --> Staging[per-source tables] --> Core[shared model] --> Out[reports, recommendations, desktop app]
```

## Get it

**Windows 10 (1809) or later:** download `taste-engine-<version>-windows-x64-setup.exe` from [Releases](../../releases) and run it. It installs just for me, with no admin prompt. The installer isn't signed, so Windows warns the first time: click **More info**, then **Run anyway**.

Running the setup again updates, repairs, or uninstalls. Uninstalling keeps my profiles, settings, and backups unless I tick the boxes to delete them.

**From source** (Python 3.10+):
```
pip install -r requirements.txt
python -m taste.desktop
```

Data lives in `%LOCALAPPDATA%\taste-engine` for the installed app, or `data/` from source (git ignores it).

## Set it up

![Settings, with the Sources card open](docs/screenshots/settings.png)

Make a profile, then connect sources in **Settings > Sources**:

- **MyAnimeList:** username and a [client ID](https://myanimelist.net/apiconfig). The list has to be public.
- **Last.fm:** username and an [API key](https://www.last.fm/api/account/create).
- **Hardcover:** **Connect…** and approve read-only access in the browser. Goodreads closed its API in 2020, but Hardcover can import a Goodreads export.
- **TMDB:** save a free read access token, then **Connect…** and approve read-only access.

Each profile has its own keys, settings, and data. Keys and tokens go in Windows Credential Manager and never show again after saving.

Settings opens in **Simple**, with a sentence under each setting. **Advanced** has the rest: report limits, syncing and storage, which Dashboard cards show, the picture cache, and so on.

## Sync

**Sync everything** on the Dashboard. Its arrow syncs one source, or runs a **Quick sync** that only grabs what's new. The first sync takes a few minutes on a big library, then it's seconds. If a step fails, the log says what failed, why, and what got skipped, and the sync line turns red.

It can also sync when the app opens, or every few hours while it's open (Settings, Syncing and storage).

## What's in it

### Dashboard

A one-line take on my taste ("The night-owl, tough-grading anime fan with a soft spot for fantasy") with the numbers behind each trait, me against the crowd, this month so far, what I finished lately, albums on repeat, plays per week, my average score by year, and the genres I'm easiest and hardest on. **Airing now** shows up when something on my Watching list is airing. It's all fixed rules, no AI service.

### For You

![For You, with a pick open in the side panel](docs/screenshots/for-you.png)

Picks for anime, music, films, TV, and books. Each one has the score I'd probably give it, the chance I'd love it (8 or more), and why, in plain words. Music has new artists to try and old favorites to come back to.

- **Tune** reorders and filters a list right away: the crowd or my taste, well known or lesser known, older or newer, genres to boost or hide, and more. Every fifth card is a **wild card** by default. Each list can hide its scores or its Behind the score details.
- **More like this** swaps a tab for what the service links to a title: MAL recommendations, TMDB recommendations, Hardcover's similar books, or Last.fm's similar artists.
- **Not interested** hides a pick everywhere, other seasons included. **Settings > Hidden picks** undoes it.

![Across media, with picks like liked titles in other media](docs/screenshots/across-media.png)

**Across media** finds a film, show, or book with tags like an anime I liked (and the other way round), from MAL genres and themes, TMDB genres and keywords, and Hardcover genres and moods. Rare tags count more than common ones. Each card names the titles it's like and how strong the match is. It needs ratings in at least two of anime, films, TV, and books.

### Reports

| | |
|---|---|
| ![Anime report](docs/screenshots/anime.png) | ![Music report](docs/screenshots/music.png) |
| ![Books report](docs/screenshots/books.png) | ![Films and TV report](docs/screenshots/films-and-tv.png) |

One page each for anime, music, books, and films and TV, all the same layout: all time or one year, six numbers up top, the covers, a few charts, and the studios, artists, authors, or directors I keep coming back to. Clicking a bar, a point, a genre, or a calendar day lists what's behind it, and clicking a title opens its details.

Anime, Books, and Films and TV end with **Hot takes**: the titles I rate furthest above and below the crowd (5 a side by default, up to 10, and dropped titles can stay out). **Export CSV** has the raw numbers.

### Rev

![Rev, a month's recap as a deck of cards](docs/screenshots/rev.png)

Every month and year as a deck of phone-sized cards: my music, when I listened, shows finished, books, films and TV, and how it compares with the month before. Recaps make themselves when a month ends and keep updating for two weeks while late plays come in. **Save this card** or **Save all** saves them as pictures. Nothing gets uploaded.

![Rev's year deck, on the card about how my taste changed](docs/screenshots/rev-year.png)

Year decks add **How your taste changed**: me against the crowd next to the year before, genres that grew or faded, and how much of my listening was artists I'd just found. It stays quiet when a medium doesn't have enough data.

### Search

**Ctrl+K** searches my anime, films, TV, books, artists, and tracks. It ignores case, accents, and punctuation, and opens the details for whatever I pick.

## How the guesses work

Anime picks start from shows MAL users recommend next to ones I scored above my average. The **Usual** model guesses my score in two steps:

1. **Start from the MAL mean.** With 30 or more scored shows it fits a line, since I'm often harsher on weak shows than strong ones. With fewer, it's a plain shift.
2. **Add my leans.** Genres and studios I rate above that line get a bump. Small samples get pulled toward zero, so one show can't swing a whole genre.

To check it actually beats trusting MAL, it hides a fifth of my scores, guesses them, and compares. The chance of an 8 or more comes from how far off those hidden guesses were, and it only shows once I have 20 scored shows. Films, TV, and books work the same way against TMDB and Hardcover.

![The question about which rating model to use, with More details opened to each list](docs/screenshots/model-question.png)

The app asks once which model to use, after checking each one against ratings it hid:

- **Auto** (the default): Usual, unless another one is clearly better on my own ratings.
- **Usual:** the crowd's score plus my usual difference and leans.
- **More details:** also learns from things like format, source, year, runtime, language, pages, and moods.
- **Similar titles:** looks at up to twenty similar titles I rated.
- **Blend:** a mix of those three.

Tune can set a model for each list. To compare them myself (numbers only, never titles):
```
python -m taste --profile me lab --medium all
```

## Backups

The app backs up the open profile on its own, weekly by default, into a folder I pick the first time (or `backups` in the data folder). It keeps the newest four and never includes keys. **Settings > Backups** has Back up now, Restore, and the rest. A backup holds my whole history, so I keep it private. Restoring never replaces an existing profile, and I enter my keys again after.

## Command line

```
python -m taste --profile me sync all
python -m taste --profile me report
python -m taste --profile me status
python -m taste profiles
python -m taste --profile me backup example.tasteprofile
python -m taste restore example.tasteprofile --as restored
```

## Known limitations

- **Last.fm only sees what scrobbles to it.** For most of my history that was desktop plays only. My phone scrobbles now too, so newer months cover more. It's a sample, not my whole listening history, and every music report says which scope it uses.
- **MAL finish dates are often blank.** A completed show without one gets the day the app first saw it completed, marked as an estimate. Changing a score later never moves it. A first sync can bunch these on days I bulk-edited my list.
- **MAL keeps no watch history**, so episodes per month only count from when the app started seeing my episode counts go up.
- **TMDB knows when I rated something, not when I watched it.** Films and TV say "rated", and a re-rate stays on the day I first rated it.
- **Tracks match by artist and title**, so different spellings of a song count as different tracks.
- **Last.fm has no artist photos.** An artist's picture is their most played album cover, or a Deezer photo matched by exact name, or a lettered tile.
- **Hours of music are estimates**, since scrobbles have no length. Until half of a period's plays have one, it shows what it knows ("112+").
- **Book dates are whatever I entered on Hardcover.** A read with no finish date only counts in All time.
- **No matching across sources yet**, like an anime and its soundtrack.

## Privacy

Everything stays in files on my computer. The app only talks to MyAnimeList and Last.fm (with my usernames and keys), TMDB and Hardcover (read-only, with the tokens from approving the app), and Deezer's public artist search (just artist names, for photos). Hardcover's sign-in comes back through a one-time listener on 127.0.0.1 that closes right after. Pictures only come from those services' image servers. Nothing else leaves my PC.

## Credits

- Built with Python and [Qt for Python](https://doc.qt.io/qtforpython/) (PySide6, used under the LGPL 3.0), plus [requests](https://requests.readthedocs.io/), [keyring](https://github.com/jaraco/keyring), [python-dotenv](https://github.com/theskumar/python-dotenv), and [tzdata](https://github.com/python/tzdata).
- Fonts: [Space Grotesk](https://github.com/floriankarsten/space-grotesk) and [Inter](https://rsms.me/inter/), both under the SIL Open Font License.
- Data and pictures come from [MyAnimeList](https://myanimelist.net/), [Last.fm](https://www.last.fm/), [Deezer](https://www.deezer.com/) (artist photos when Last.fm has none), [Hardcover](https://hardcover.app/), and [TMDB](https://www.themoviedb.org/). Taste Engine isn't affiliated with any of them. This product uses the TMDB API but is not endorsed or certified by TMDB.
- The Windows download includes the full license texts in `THIRD_PARTY_NOTICES.txt`.

## More

- [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md): every table and column
- Tests: `python scripts/run_tests.py` (one process per CPU) or plain `pytest`. They never call the real APIs.
- `python scripts/time_app.py` times the app on a made-up library, not mine
- License: MIT
