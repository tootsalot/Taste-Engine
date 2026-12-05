# Taste Engine

A desktop app that pulls my anime list (MyAnimeList), listening history (Last.fm), books (Hardcover), and film and TV ratings (TMDB) into one SQLite database, shows how my taste compares to everyone else's, suggests what to watch and listen to next, and makes a recap of every month and year. It runs on my own computer and keeps everything there.

![The Dashboard](docs/screenshots/dashboard.png)

*The screenshots are the real app on my own profile, so they show my real lists and plays. No key, token, or password appears in any of them.*

```mermaid
flowchart LR
    APIs[MAL, Last.fm, Hardcover, TMDB APIs] --> Raw[raw pages] --> Staging[per-source tables] --> Core[shared model] --> Out[reports, recommendations, desktop app]
```

## Run it

**Windows:** download the latest `taste-engine-<version>-windows-x64-setup.exe` from [Releases](../../releases) and run it (Windows 10 version 1809 or later). It installs just for me, with no admin prompt, to `%LOCALAPPDATA%\Programs\Taste Engine`, and adds a Start menu shortcut (a desktop one is optional). Windows warns the first time because the installer isn't signed: click **More info**, then **Run anyway**.

The setup follows the Windows light or dark setting. Running it again offers to update, repair, or uninstall; if the app is open, updating offers to close it and uninstalling asks me to close it first. On a fresh install a **Backups** page asks where the weekly backups should go (the default is a `backups` folder in the data folder). Uninstalling keeps my profiles, backups, and settings unless I tick a box. "Also delete my profiles, settings, and saved API keys" deletes those (never the backups), and a separate "Also delete my backups", with the backup folder shown, has the app delete only the backup files it made there, so anything else in a folder I chose stays. A silent uninstall deletes nothing.

**From source** (Python 3.10+):
```
pip install -r requirements.txt
python -m taste.desktop
```

## Use it

### Profiles and sources

![Settings, with the Sources card open](docs/screenshots/settings.png)

Create a profile. Each profile has its own keys, settings, and data. The profile's name sits at the top of the sidebar; click it to switch profiles, add one, or give a profile its own picture.

**Settings** has a row of tabs under its title (Sources, Profile, Last.fm, Reports, Recommendations, Recaps, Syncing and storage, Backups, Display, Hidden picks, About; they wrap onto a second line in a narrow window), and clicking one shows that section's cards; the app remembers the last one I opened. Every setting is a tile with its name and a sentence on the left and its control on the right, two tiles across on a wide window. The **Sources** card has one row per source, each the same shape: whether it's connected, when it last synced and how much it holds, then the username and key (or a Connect button), **Sync now**, and a ⋯ menu with **Test connection** and **Remove** or **Disconnect**. **Save** shows up once I've typed something. MyAnimeList needs my username and a [client ID](https://myanimelist.net/apiconfig), Last.fm my username and an [API key](https://www.last.fm/api/account/create). For books, **Connect…** opens [Hardcover](https://hardcover.app/) in the browser to approve read-only access, and the app picks up where the browser sends me back. Goodreads closed its public API in 2020, but Hardcover can import a Goodreads export, and from then on its API keeps everything current. For films and TV, I save a free TMDB read access token, then **Connect…**, which also opens the browser to approve read-only access.

The rest of Settings opens in **Simple**, with the everyday settings and a sentence under each saying what it does; Simple covers things like a 12- or 24-hour clock, whether weeks start on Sunday or Monday, and syncing when the app opens (off, every time, or once a day). **Advanced** adds report limits, syncing, and storage (including syncing while the app stays open, and how many backups are kept), plus which cards the Dashboard shows (the rest widen to fill the room), whether report pages open on all time or the latest year, how many votes a TMDB average needs before film and TV picks trust it, and how big the picture cache can grow. **Motion** is Full (pages and new cards fade in, panels slide, pictures fade in), Reduced (quick fades only), or Off. When Windows' own animation effects are off, the app doesn't animate either.

### Syncing

On the **Dashboard**, click **Sync everything** (its arrow lists each connected source, to sync just one). The arrow also has **Quick sync**, which reads only new and changed ratings, plays, and lists, skips refreshing details I already have, and recomputes suggestions from what's saved; the button itself is a full sync. Settings, Syncing and storage, sets how far back Last.fm history goes (all of it, or the last 5, 2, or 1 years), which makes a first sync faster. The first time, it also fetches what the recommendations need, which takes a few minutes for a big list. After that it's seconds: Hardcover sends only the books that changed, with a full read once a week. While it runs, a status line shows each step and its progress; **Show log** has the details, and a sync with problems turns the line red. When everything synced together, the line says so once. Sync everything runs the sources side by side, so it takes about as long as the slowest one. A sync waits up to five minutes for another writer to finish with the database (everything else waits ten seconds), makes no network request while the database is locked for writing, and spaces TMDB requests 0.05 s apart. A TMDB sync refreshes at most 60 older titles each time, so a big library catches up over a few syncs; new titles are always fetched. Last.fm's older artist details refresh a slice per sync, so they don't all come due on the same day, and if Last.fm is down the sync gives up after about six seconds with a plain message and carries on from its saved place next time.

**Sync while the app is open** (Settings, Syncing and storage) is Off to start, or every 3 or 6 hours. When one comes due, it runs Sync everything only if nothing else is running (a sync, a suggestions refresh, a rating check) and the app isn't closing; otherwise it waits for the next one.

Clicks that save something (Not interested, Undo, Save settings, saving a username) are written on a background queue in the order I made them, so the window never freezes behind a sync. If one can't be saved, the app says so and puts the change back.

### Dashboard

The **Dashboard** (at the top of this page) opens with **Your taste**: a one-line description of me worked out from all of it ("The night-owl, tough-grading anime fan with a soft spot for fantasy"), and the traits behind it, each with its number, like "41% of plays between 10 PM and 4 AM". Fixed rules, no AI service; a medium without enough data says nothing. Traits that say the same thing about different media fold into one, like "Tough critic: 0.9 below MAL, 2.0 below TMDB, 1.1★ below Hardcover". Below it: **You vs the crowd** (my average against MAL's, TMDB's, and Hardcover's for the same titles, and how much of my listening goes beyond my ten most played artists), my scores 1 to 10, this month so far (plays, shows, books, and films on bold tiles in their colors), what I finished lately, the albums on repeat, plays per week, **Taste over time** (my average score for each year, one line each for anime, films and TV, and books, so they share a 1 to 10 scale), and which genres I'm most generous or harshest with. Anime and books go by the year I finished them and films and TV by the year I rated them, and a year needs at least 5 ratings in a medium to be a point on its line. Once books and films are in, their shelves join it. The cards share the window's height, so full screen gives bigger posters and more genres instead of empty space, and a new profile gets a short getting-started panel instead of empty cards. Since my scores are whole numbers, "lower" and "higher" than MAL count against its average rounded to a whole score: a 7 for a show MAL rates 7.2 matches it.

**Airing now** sits beside This month when a show on my Watching list is currently airing. Each row has its poster, title, and MAL's next weekly broadcast in my profile's time zone, followed by "next for you: ep 7" from my list progress. That isn't a claim about which episode airs next: MAL doesn't give that history. The last known episode is marked "final episode", and a show without a schedule says "no set time" and sorts last. If I've already recorded every known episode, it says so. The card updates after a MAL sync, and changing my clock or time zone changes its times without another sync. I can turn it off in Dashboard cards; when nothing is airing, it disappears by itself. Adult shows stay out while Include NSFW anime is off.

### For You

![For You, with a pick open in the side panel](docs/screenshots/for-you.png)

**For You** is a grid of picks with a panel beside it for the one I've clicked. The panel says what the pick is (MAL's synopsis, the artist's Last.fm bio, the film or show's TMDB overview, or the book's Hardcover description) and how popular it is (MAL members and rank, Last.fm listeners, TMDB votes, Hardcover readers). Anime suggestions each come with the whole score I'd most likely give (the exact prediction and the MAL mean beside it), the chance I'd give it an 8 or more, and a one-line reason in plain words ("Because you loved A and really liked B"). Music has new artists to try, each with how closely Last.fm says it matches the nearest artist I play (like "95%, Strong match"), and old favorites to rediscover. **Films** works like anime: TMDB's recommendations for the films I rated highest, each with a predicted rating for me next to the TMDB average. Films that aren't out yet are left out, and an average built on few votes counts for less, so a brand-new film's early hype doesn't top the list. **TV** has its own tab after Films. It uses the same model on my TV ratings, with creators instead of directors, and starts from TMDB's recommendations for shows I rated above my own TV average, plus my watchlist. Anime stays out of it (MAL and the Anime tab cover that), going by TMDB's animation genre and Japanese origin. Shows not out yet are left out, thin TMDB averages count for less, and watchlist picks are marked. The reason reads like a sentence; the individual shows and my ratings are kept under Behind the score. TV episode lengths say "45m episodes", so I do not mistake one episode for the whole show. A small library uses my usual difference from TMDB; the chance of an 8 or more appears only once there are at least 20 rated shows to check it against. **Books** too: Hardcover's similar books for the ones I rated highest (plus my Want to Read), with predicted stars next to the Hardcover average. The last list, [Across media](#across-media), finds picks like titles I liked in other media.

**Tune** opens a panel for the list in front of me. Sliders lean the order toward the crowd's score or my own taste, well-known or lesser-known picks, and older or newer titles; I can boost genres or never show them, set a lowest crowd score and a longest length, and leave out sequels or my Plan to Watch, watchlist, or Want to Read. The cards reorder as a slider moves, with no network and no recompute, because each list keeps its whole pool of picks (up to 400), and a card a control moved says so. By default every fifth card is a **Wild card**: a pick outside the genres I usually lean toward that still has a fair chance of an 8 or more. Each list remembers its controls, and Reset puts them back. The panel also holds each list's recommendation settings, like its rating model and how many cards to show. Each Reports page ends with how well For You predicts me on ratings it never saw, beside the crowd's score alone.

**More like this**, on a pick's panel and on a title's or artist's details sheet (from search or a chart), swaps that medium's tab for what the service links to it: MAL's user recommendations, TMDB's recommendations, Hardcover's similar books, or Last.fm's similar artists, most similar first. These follow the service's order, not my model, so each card shows the crowd's score (or Last.fm's match) instead of a prediction. What I've already rated, finished, played, or hidden stays out; Plan to Watch, watchlist, and Want to Read stay in, marked. When nothing is saved for that title, the app asks the service once (and not again for 30 days if it has nothing). **Back to For You** brings the list back as it was.

**Not interested** hides a pick everywhere. Hiding an anime also hides its other seasons (MAL's sequels and prequels, followed both ways), and a hide covers the same title recorded under another source, in every list. **Settings > Hidden picks** lists what I hid, with **Undo** on each. Undo on one season can leave it hidden while another hidden season still covers it.

### Reports

| | |
|---|---|
| ![Anime report](docs/screenshots/anime.png) | ![Music report](docs/screenshots/music.png) |
| ![Books report](docs/screenshots/books.png) | ![Films and TV report](docs/screenshots/films-and-tv.png) |

**Reports** is all charts, one page per medium under Reports in the sidebar, and every page has the same shape: All time or any one year, six numbers across the top (the first three on a bold tile in the medium's color), the pictures beside the main chart, three more charts, then the people I keep coming back to. **Anime**: the shows I finished with my score on each, my average for shows at each level of the MAL mean, my scores 1 to 10, genres I rate closest to and furthest below MAL, where I tend to drop shows, and the studios I watch most. **Music**: the albums I played most, plays per week, month, or year as a smooth curve (as many as fit the window, with the period still in progress marked "so far"), top tracks, plays by hour and day, a listening calendar (a year of days, weeks across, each day colored by how many plays it had), and my top artists with their plays month by month. **Books** borrows from Hardcover's own stats page, for all time or any one year: books, pages, and hours listened, the covers I read (rereads marked), books per year, genres and moods, fiction against nonfiction, paper against ebook and audio, and how many I gave stars, my stars in half steps, my stars against Hardcover's average for books it rates about the same, and my most read authors with my stars for each of their books in reading order. **Films and TV** works like Books, for all time or a year: films and shows rated, hours of film, my average against TMDB's, the posters with my rating on each, my ratings (Films or TV), genres, decades, my rating against TMDB's average for titles it rates about the same, and the directors I keep coming back to. Anime, Books, and Films and TV each end with **Hot takes**: the five titles I rate furthest above the crowd (MAL, Hardcover, or TMDB) and the five furthest below, for the span I picked, counting only titles enough people have rated there so a handful of early ratings can't top the list (100 MAL scorers, 20 Hardcover ratings, and 100 TMDB votes by default, in Advanced settings). Clicking one opens its details. Music has none, since Last.fm has no scores. Short charts show their counts and long ones a scale. **Clicking a bar, a point, a genre row, or a day on the calendar** opens a pop-up listing what is behind it, with a small poster or cover and a number for each row; the list adds up to the number I clicked and follows the year I picked. Clicking a title, book, or track in that list (or Enter on it) opens its details, the same sheet a search result opens, and closing them brings the list back where I left it. Charts take the keyboard too (Tab to a chart, arrows to choose, Enter to open). Every tile across the top has a number, never a dash, and a second line (like "+4 finished this month") and, for points against MAL, a small line by year. The numbers behind everything are in **Export CSV**, one report at a time or all at once.

### Rev

![Rev, a month's recap as a deck of cards](docs/screenshots/rev.png)

**Rev** is my month or year as a deck of up to seven phone-sized cards (eight for a year, with [how my taste changed](#how-my-taste-changed)), swiped through with the arrows (or the arrow keys): the month at a glance, my music (plays, about how many hours, top artists and albums), when I listened, shows finished and how I scored them against MAL, books, films and TV, and a last card comparing it with the month before plus one closing sentence. On the first launch with past history (or the first sync of a new profile), the Dashboard offers to make my missing monthly and yearly recaps. **Make them** shows progress on the sync line; if I close the app partway through, it continues next time. **Not now** leaves them for me to open one at a time on Rev. Each recap makes itself after its month ends (on the next launch or sync) and keeps itself up to date for two weeks while late plays and dates come in, and the Dashboard says when one is ready. Beside the deck, every card is a thumbnail to jump to. **Save this card** asks for a folder the first time and saves straight there after that; **Save all** saves the whole deck. Nothing is uploaded; sharing a card is up to me.

### Around the app

The look is a navy background with borderless cards, bold tiles in each medium's color, thin line icons, smooth area charts for plays over time, and pill-shaped bars. The sidebar has Dashboard, For You, and Rev at the top, then the four report pages under **Reports**; the page I'm on is a pill in its medium's color (coral for Music, amber for Books, teal for Films and TV, lilac for the rest). It collapses to icons with the button at its top or **Ctrl+B**, and the app remembers which way I left it. Settings sits at the bottom, with when I last synced just above it (a long time wraps to two lines and ends in "…", with the whole text on hover).

**Search** sits under my profile at the top of the sidebar, and **Ctrl+K** jumps to it from any page (with the sidebar collapsed, it opens the sidebar for the search and puts it back after). As I type, a list drops down with my anime, films, TV, books, artists, and tracks in groups, each with a small poster or cover. It ignores case, accents, and punctuation, and looks at English and original titles, a book's author, and an artist's name. Pressing **Enter** opens a **Search** page in the window with every match as a card, tabs for each kind with a count, and 15 to a page; **Back** returns to the page I came from. Picking a result opens its details in a sheet that slides up over the dimmed page (Esc or a click outside closes it), the same as a chart's list: for a title, its poster, my score against the crowd's, status, dates, and its synopsis; for a book, the author, stars, pages, and read dates; for an artist, a cover, my plays, first and last played, and top tracks and albums (a top track opens its own details). Each has a link to its page on the source. Adult anime are left out while Include NSFW anime is off.

The app opens faster because the four Reports pages are built the first time I open each one, not at launch. Closing never shows "Not responding": the window hides at once and finishes closing when anything still running ends. Clearing the picture cache and saving a profile picture happen in the background.

Keys and sign-in tokens are stored in Windows Credential Manager, never in plain text, and never shown again after saving. Everything under `data/` is ignored by git, so my databases, recaps, and fallback key files can't be committed. Data lives in `%LOCALAPPDATA%\taste-engine` for the packaged app, or `data/` when run from source.

There's also a command line:
```
python -m taste --profile me sync all
python -m taste --profile me sync hardcover
python -m taste --profile me report
python -m taste --profile me status
python -m taste profiles
```

## How the anime suggestions work

I get anime film suggestions on the Anime tab, including in Across media.
Films leaves them out of suggestions, while my rated anime films still count in
the film model and the Films and TV report.

Candidates are shows that MAL users recommend alongside shows I scored above my own average, plus sequels and related shows of things I liked. On Usual, each one gets a predicted score for me in two steps:

1. **Start from the MAL mean.** With 30 or more scored shows, the app fits my score as a straight line in the MAL mean instead of just subtracting my usual difference. A harsh critic is often harsher on weak shows than on strong ones, and a line captures that. With fewer shows a fitted line swings too much, so it stays a plain shift.
2. **Add my leans.** What's left after step 1 is averaged per genre and per studio, so a show gets a bump for genres and studios I rate above that baseline. Small samples are pulled toward zero, so one show can't swing a whole genre.

To check that this beats simply trusting MAL, the app hides a fifth of my scored shows, predicts them, and compares the error with the MAL mean alone. Both guess whole scores, like the ones I give, which also misses by a little less than the raw decimal does. The result is shown on the For You page, so I can see whether the personal part actually helps.

The averages themselves stay decimal: rounding the MAL mean before comparing would only add noise (a show at 7.49 and one at 7.51 are nearly the same, but would become a 7 and an 8).

Predictions are averages, so they rarely reach the top of the scale. That's why each card also says how likely I am to give the show an 8 or more. The app predicts each of my scored shows without its own score (in five rounds), looks at how far my real scores landed from those predictions, and applies the same spread to the new show. It's left out when I have fewer than 20 scored shows.

The reason on each card names the shows I liked that point to it, using English titles when MAL has one. The vote counts and genre numbers behind it are in the card's tooltip.

## Choosing a rating model

After the first page appears and launch sync finishes or is skipped, the app asks how
For You should guess my ratings. It asks once per profile for this set of models, then
asks again only when the set changes. Decide later leaves it for my next launch. If no
list has twenty rated titles yet, it skips the question until a new model set arrives.

![The question about which rating model to use, with More details opened to each list](docs/screenshots/model-question.png)

The question checks all four models against ratings hidden during fitting. Each row
shows how often it guessed within one point, how many of my highest-rated titles it
ranked near the top, and whether the paired check finds it better or worse than Usual.
Books use half a star instead of one point. The summary weights each list by its rated
count; See each list opens the separate results. Titles and pictures are never part of
this check, including adult anime when I hide them.

Use this applies my choice to anime, films, TV, and books and rebuilds the lists from
the cache. **Auto** is the default: each list keeps Usual unless another model is clearly
better on my own held-out ratings, and its note says what Auto chose. **Usual** starts from
the crowd's score and learns my usual difference, including the genres and credited people
I rate higher or lower. Films, TV, and books fit how strongly to trust those leans to their
own ratings. The Tune panel can set a model by hand for each list, and one set by hand
stays. The other choices:

- **More details** learns from genres and studios, directors, creators, or authors, plus
  the details already saved for that medium. For anime those include format, source
  material, year, episode count, members, and popularity rank. Films also use language,
  decade, runtime, and vote count. TV uses language, decade, networks, season count, and
  vote count. Books use moods, literary type, decade, pages, and rating count.
- **Similar titles** looks for up to twenty similar titles I rated, using shared genres
  and credited people, plus MAL's recommendation links or Hardcover's similar-book links.
  It learns from how my ratings differ from the usual crowd line.
- **Blend** combines Usual, More details, and Similar titles. It chooses the mix using
  ratings held out inside its training part.

I can also compare the models in the lab:

```text
python -m taste --profile me lab --medium all
```

The lab opens an existing profile read-only, uses the same five folds for every model,
and prints aggregate numbers only, never titles, people, profile names, or item IDs. It
shows average error, rank agreement, how often predictions recover my top fifth, and a
paired interval against Usual. Only an interval wholly below zero counts as better. Books
use doubled stars on the 1 to 10 scale. With fewer than twenty ratings for a medium, it
prints the count without accuracy numbers. All fitting and tuning stay inside training
ratings, and every run uses the same rules and bootstrap seed.

The selected model uses the cache, without fetching more details. Its note in For You
uses the same plain accuracy wording as the question, and Behind the score names it too.
The within-one-point check uses raw guesses on the 1 to 10 scale; the anime lab also
shows whole-score errors, like the scores I give. The five-fold check is reused until my
ratings or the facts the model reads change, so recomputing an unchanged list does not
repeat that check.
Its chance of an 8 or more, or 4 stars, comes from that model's own held-out misses. The
switches for learning from Not interested, recent ratings, and borrowed themes apply to
Usual only. Dismissed picks stay hidden with every model. Across media keeps each pick's
own medium's prediction, and music keeps its listening model.

## Across media

![Across media, with picks like liked titles in other media](docs/screenshots/across-media.png)

For You has an **Across media** list after Books. An anime I liked
can lead to a film, show, or book with similar tags. Several liked titles can support one
pick together. I need ratings in at least two of those four media, then **Refresh
recommendations**. Music stays in Discover and Rediscover.

The list uses MAL genres, themes, and demographics; TMDB genres and keywords; and Hardcover
genres and moods. Rare shared terms count more than broad ones, and a match needs at least
one shared term beyond the broad theme map. Medium labels such as Animation or based on
manga cannot make two titles similar. Each reason names one to three titles I rated above
my average in another medium and shows the shared terms. It says a pick is like those
titles, never that they are the same work. Item identity still comes only from recorded
source IDs.

Every pick keeps the score its own tab predicts with its selected model. Cross support
decides its place, with its prediction relative to my usual breaking ties, so the list
fills up like the other tabs. Each card says how strong the match is (Strong match, Good
match, or Worth a try) and whether its prediction is above, near, or below my usual. Behind the score shows that support, how many liked
titles in other media were compared, and the prediction against my usual. Balanced is the
default; its Tune panel also offers Best first and Strict rotation across anime, films,
TV, and books.

All, Anime, Films, TV, and Books filter the saved picks instantly. The app remembers my
filter for each profile. A separate **Outside your usual** card highlights the best
eligible pick in a medium I have rated least. It counts toward the list size. Hidden adult
anime still count in my averages, but cannot appear as a named seed, a pick, or a picture
when Include NSFW anime is off.

TMDB keywords arrive with the existing details request. The first sync after updating
takes longer because it refreshes older titles once to collect them. Keywords do not feed
any rating model. Older saved mixed lists rebuild from the cache when I open For You.

I can check whether cross support predicts what my Usual model missed, without writing
anything or printing titles, IDs, or terms:

```text
python -m taste --profile me lab --cross
```

It prints counts, rank correlation, and average held-out misses for no, low, and high
support, per medium and overall. The rules and weights are fixed in the code.

I can inspect the broader theme map without writing anything or printing titles:

```text
python -m taste --profile me themes
```

It prints mapped title and tag counts per medium and up to twenty common unmapped terms.
Audience labels stay literal, such as "teen audience"; they do not imply a plot. Terms
such as awards and distribution formats stay unmapped. The map describes broad overlaps,
not the meaning of an individual item, and the other lists keep their existing models.

A third switch, in the Tune panel for TV and Books, lets them borrow theme leans from the
other media while their own ratings are sparse, and the influence fades as their ratings
grow. It is on Auto: on only when its off/on check says it predicts my held-out ratings
better. Not
interested on a pick hides it in both places, the mix and its own list, whichever one I press
it in. Theme overlap alone never links titles across sources.

## Not interested and recent ratings

Each rated list's Tune panel has two more switches. Learning a little from **Not interested**
is on to start, gently, and anime and books I dropped without rating count too. Giving dated
ratings from the last two years 25% more weight is on Auto: on only for a list where its
off/on holdout check predicts my ratings better. A switch I turned on by hand stays on. Off
keeps the usual picks exactly. Dismissals still hide the item either way.

MAL's last list edit is only a proxy for a rating date. Hardcover does not supply a rating
timestamp, so its undated ratings keep their usual weight. Music plays are not ratings.
The usual accuracy line remains the baseline check; experiment checks are stored separately.

## How my taste changed

![Rev's year deck, on the card about how my taste changed](docs/screenshots/rev-year.png)

Yearly Rev decks can include **How your taste changed**, after the year card. I can compare
my current ratings against the crowd for each year's activity, genres that grew or faded,
and the share of my recorded plays from artists first heard that year. It stays quiet for
a medium without enough data in both years. The minimums are in Advanced settings. These
are comparisons of saved history, not snapshots of how I rated something years ago.

## Back up a profile

While the app is open, it backs up the open profile by itself (weekly unless I pick daily or monthly in **Settings > Backups**), a few seconds after it opens and after each sync, into one backup folder (a subfolder per profile). The first time, the app asks where that should be: the `backups` folder in the data folder, or any folder I pick, such as one on another drive. The newest four are kept (2, 4, 8 or 12 in Advanced), keys are never included, and a backup that fails says so, and names the folder, without holding anything up. If I pick a folder on a drive that's later unplugged, the backup fails instead of quietly going somewhere else. **Settings > Backups** has the **Back up automatically** switch, **How often to back up** (daily, weekly, or every 30 days), **Backups to keep**, the folder (with **Change…**, **Open**, and **Use default**), when the last backup ran with **Back up now**, and the hand-made **Back up this profile** and **Restore a profile**. Changing the folder doesn't move the backups already made. These files are the same kind as a hand-made one, so **Restore a profile** opens them.

I can use **Settings > Backups > Back up this profile** to save a `.tasteprofile` file, or run
`python -m taste --profile example_user backup example.tasteprofile`. It includes a consistent
copy of my database, my retained recaps, and my profile picture. It contains personal history,
so I keep it somewhere private. Keys and tokens stay out.

**Restore a profile** offers the backup's own id (what I want on a new computer), imports it
under that id or one I type if it's taken here, and switches to it. A backup from a newer
version of the app is refused. I enter its source keys again on Settings. From the command line I use
`python -m taste restore example.tasteprofile --as restored`. An existing profile or retained
recap folder is never replaced.

## Storage and timing

I keep raw responses so I can rebuild the staging data. Pages older than three days use
zlib and base64 in the background after a sync. Readers handle both formats, identical pages
still reuse the stored copy, and retention rules stay the same. When a quarter or more of the
database file is left empty that way, the sync compacts the file too, so it gets smaller on
disk (usually once, after the first compression). To measure the app without
my data or live APIs, I run `python scripts/time_app.py`, which builds the made-up test library
in a temporary folder and prints timings. They measure the made-up library, not my own. The Music report reads my plays in two passes instead of nine, and its first view is prepared in the background shortly after launch, so opening it is quick. Opening a profile skips setting up its database again once this version has done it. Only the newest 20 saved suggestion runs of each list are kept.

## Known limitations

- **Last.fm only sees what scrobbles to it.** For most of my history that was desktop plays only (Tidal on my PC). My phone scrobbles now too, so newer plays cover more of my listening than older ones, and comparisons across that change aren't even. Either way it's a sample, not my full listening history. Each profile sets its own capture scope, every play keeps the scope it was synced under, and every Last.fm report and music suggestion says which scope applies.
- **The MAL list has to be public.** The app uses a client ID only, no login.
- **MAL watch dates are self-reported and often blank.** A completed show without a finish date gets the date I last edited the entry instead, labeled as an estimate. Those estimates cluster on days I bulk-edited my list, so "Recently finished" can show a batch of shows from the same day.
- **Tracks are matched by artist and title**, because MusicBrainz IDs are often missing. Different spellings of the same song count as different tracks.
- **Last.fm has no artist photos.** It returns the same blank image for every artist, so an artist's picture is the cover of their most played album (or their top album, for artists I've never played). When Last.fm has no cover at all, the picture is a photo from Deezer, and a Deezer photo also stands in when a cover can't be downloaded. Only an exact name match counts, so a few artists still get a lettered placeholder rather than a photo of someone else.
- **Music suggestions only know what Last.fm thinks is similar.** They come from Last.fm's similar artists, weighted by how much and how recently I play each artist.
- **Hours of music are estimates.** Scrobbles have no length, so the app looks lengths up on Last.fm, a few hundred tracks a sync: the recent months first, then the rest of my history until most plays have one. A track without a known length counts as a typical one, which is why it says "about". Until half the plays in a period have a length, it shows the hours it knows of ("112+") instead of a guess.
- **MAL doesn't keep a watch history.** For episodes per month, the app notes each time a sync sees my episode count go up. Before that, a finished show's episodes all count in the month it finished.
- **Book dates are whatever I entered on Hardcover.** A book counts in a month or year only if a read of it has a finish date. Books marked read with no date at all count in All time only, and the page says how many. Genres and moods are what Hardcover's readers tagged, so a book nobody tagged has none.
- **TMDB knows when I rated something, not when I watched it.** Films and TV are counted by the day I rated them and always say "rated", and rewatches aren't known.
- **No matching across sources yet** (for example an anime and its soundtrack).

## Credits

- Built with Python and [Qt for Python](https://doc.qt.io/qtforpython/) (PySide6, used under the LGPL 3.0), plus [requests](https://requests.readthedocs.io/), [keyring](https://github.com/jaraco/keyring), [python-dotenv](https://github.com/theskumar/python-dotenv), and [tzdata](https://github.com/python/tzdata).
- Fonts: [Space Grotesk](https://github.com/floriankarsten/space-grotesk) and [Inter](https://rsms.me/inter/), both under the SIL Open Font License.
- Anime data and posters come from [MyAnimeList](https://myanimelist.net/), music data and album covers from [Last.fm](https://www.last.fm/), artist photos from [Deezer](https://www.deezer.com/) when Last.fm has none, books and their covers from [Hardcover](https://hardcover.app/), and film and TV data and posters from [TMDB](https://www.themoviedb.org/). Taste Engine isn't affiliated with any of them. This product uses the TMDB API but is not endorsed or certified by TMDB.
- The Windows download includes the full license texts in `THIRD_PARTY_NOTICES.txt`.

## Privacy

Everything the app collects stays in files on my computer, recaps included. It talks to these services: MyAnimeList and Last.fm, with my usernames and API keys, to fetch my list and plays (and the synopses, bios, and counts for suggestions); TMDB and Hardcover, with the tokens from approving the app (read-only), to read my ratings, lists, and library; and Deezer's public artist search, which gets the names of suggested artists (no key or account) to find their photos. Hardcover's sign-in comes back to the app through a one-time listener on 127.0.0.1, which closes as soon as it's done. Pictures are downloaded only from those services' image servers. Nothing else leaves the computer.

## More

- [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md): every table and column
- Screenshots: `docs/screenshots/`, taken from the real app on my own profile
- Tests: `pytest` (they never call the real APIs)
- License: MIT
