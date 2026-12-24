# Changelog

Each release's notes on GitHub come from its section here.

## [5.1.1]

Fixes from a read of the whole app. Nothing new to learn, and no setting changed.

For You
- A pick that Tune moved down says what I asked for. It used to say the opposite ("you asked for lesser-known picks" while asking for well-known ones)
- Across media compares how known a pick is within its own medium. MyAnimeList counts its users in the hundreds of thousands and Hardcover its readers in the hundreds, so the slider used to move whole media instead of picks
- Across media's top ten looks for a pick from each medium from the best match down, even after Tune has reordered the list
- More like this never suggests a book I've already rated
- While adult anime are hidden, film and TV lists saved while they were shown wait for a refresh, like the anime list does. An adult show and a regular one with the same title are no longer mixed up in the reasons
- A list setting changed under Tune just before switching lists or profiles is saved instead of lost, and one that couldn't be saved goes back to what is saved
- An older More like this search that fails no longer ends the newer one
- Genres and tags with an & in the name show it

Syncs
- When Hardcover is down, the sync says so instead of trying to read the whole library
- When a list comes back short and is read again, nothing is removed unless the second read reached the end too
- A book removed from Hardcover and added again no longer counts each read twice until the next full read
- TMDB entries with no id are reported as skipped, and a page count that shrinks partway no longer hides that a list is incomplete
- A film removed and later rated again counts on the day of the new rating. A recommendations answer without a list is a problem in the log instead of clearing the saved ones

Numbers
- "You vs the crowd" counts only the films and books that have a crowd score, the ones its average is made from
- A book read twice in earlier years and again this year counts all of its reads
- Reading pace no longer drops last year when nothing is finished yet this year
- An artist whose name is spelled with different capitals is one artist in themes too
- The command line report never lists a genre as both my most generous and my harshest, uses the minimum from Settings, and shows 0% for shows I stopped at the start
- A difference that rounds to nothing reads "the same as" or "+0.0" instead of "0.0 below" or "-0.0"

Window
- Picking an older year no longer leaves a dark, unreadable label on the year buttons
- Rebuild waits while recap cards are being saved, and Open folder opens the new folder after I change it
- Switching profiles while past recaps are being made starts the new profile's own recaps when that one stops, and never shows the other profile's progress
- Opening a sheet over one still fading in, clicking quickly between tabs, and new recap cards arriving mid-slide all end in the right place
- The backup folder question says so when a folder can't be used or saved, and makes room for its messages
- Removing a picture while it is still being made waits, so it can't come back
- A picture with only a second choice shows it, and a chart squeezed very narrow draws nothing instead of a tangle

Keys and backups
- Removing a key says so when the credential store refuses, instead of saying it's gone
- Errors hide every kind of key and token in a web address, including the last error of a request that gave up
- A restore reads only the two kinds of compression backups are made with, checks that the file is a Taste Engine database before reading it all, and writes everything into the one file it installs
- An old backup that another program has open is left for next time instead of failing the new one

## [5.1.0]

Syncs say plainly what went wrong, For You talks in plain words and has more switches, and the pages share one set of measurements. Also fixes from audits, and a few things got faster.

Sync problems
- A step that fails during a sync writes one line in the log: what failed, why, and what was skipped ("Problem: Last.fm sync failed. Why: Last.fm is having trouble on its side (error 16). Skipped: ..."). The reason comes from the service's status or error code, never its reply, and it says when to check a key or username in Settings
- The side jobs that used to fail without a word (track lengths, artist pictures, bios, tags, Deezer photos, book and film details for suggestions) report the same way
- Every sync's log ends with a summary: no problems, or one line per problem. Any problem turns the Dashboard's sync line red, even when the main sync finished. The command line prints the same lines

Look
- Every page has the same edges and the same gap under its title, so titles line up page to page. Dialogs and sheets share one padding and title size
- One badge style everywhere, colored by medium. Each medium's buttons lighten the same way on hover, instead of turning white
- Rev's Earlier and Later buttons are round, like the deck's arrows
- Progress bars are lilac everywhere (coral means music only)

Make it mine
- Hot takes (Settings, Profile): a switch hides the card on the Anime, Books, and Films and TV pages, each side can list 1 to 10 titles, and titles I dropped on MyAnimeList or marked Did not finish on Hardcover can be left out
- Each For You list has its own "Show scores and how well each pick fits" and "Show Behind the score" boxes under Tune. With scores off, that list's cards show no score, no chance I'd love it, and no match words, only the reasons. Reset leaves both as they are
- For You explains its picks in much simpler words: "You loved A. This one is a lot like it.", "You'd probably give it this (7.7). People on MAL gave it 8.26.", "Chance you'd love it (8 or more): 68%". The same goes for the list notes, Across media, More like this, and wild cards. Saved lists pick up the new words on their next refresh

Rating changes aren't watches
- Changing a score on MyAnimeList no longer moves a completed show without a finish date into "recently finished", this month, or a recap. Its estimated finish is the edit where the app first saw it completed, and it stays there
- Re-rating a film or show on TMDB keeps it counted on the day I first rated it, instead of moving it to the day of the new score

Fixes from audits
- A Hardcover sign-in that can't refresh, or a credential store that can't be read, during a suggestions refresh now counts as a problem in the sync's summary instead of passing quietly
- A "couldn't find it" (HTTP 404) only says to check the username for MyAnimeList and Last.fm, the two that use one. A service's own error message is cut short in the log
- A show MyAnimeList no longer has isn't asked for its summary again on every refresh
- While For You refreshes, each saved list is read off the window's thread, so the window no longer stutters through a refresh or after Not interested
- Switching profiles while a recap was being drawn no longer skips the new profile's recap check until the next sync
- A poster that arrives empty draws its lettered tile instead of an error, and a score chart with a single narrow band draws
- Connecting TMDB asks once with the approved request, since it only works once, so a lost answer can't turn into a confusing "not approved"
- Sign-in tokens never show in a debug print or a traceback
- A key saved in the plain key file before the credential store worked is removed from that file once the store has it, instead of staying on disk unread
- A request that a service redirects to another site loses every header that could hold a key (like MyAnimeList's client ID), not only the sign-in header
- A Deezer answer in an unexpected shape counts as no photo instead of an error
- CSV exports also quote a cell that starts with spaces or a line break before =, +, - or @
- Deleting everything at uninstall removes a folder link in the data folder without following it
- Rotating backups can never delete the backup it just wrote
- An export still running when the window closes no longer reports into a page that is gone
- A recap that failed to draw for another profile no longer shows its error on the one I switched to, and a save folder that can't be made says so instead of doing nothing
- A window settings file saved by Notepad (with a byte order mark) is read instead of being reset
- A damaged Tune setting or a pick saved without tags falls back to the default instead of stopping For You, and Across media ranks the same way on every run
- Running from source on Python 3.10 or 3.11 no longer fails at backups, restores or the uninstall cleanup (they asked for a folder-link check that only Python 3.12 has)
- Two recommendation refreshes at once can no longer trip over each other's saved model fits
- A pick's link only opens a plain https address on the service's own site (no user name or odd port), and a malformed one is ignored instead of raising an error
- Music enrichment reads the stored pages for missing covers before it takes the database's write lock, so other work waits less
- A book or title whose stored author or genre list isn't a list shows no names instead of an error
- An empty anime list now points to Tune, where the minimum raters and anime types moved in 5.0.1, not Settings
- An unexpected error in one source (an answer in a shape nobody planned for, say) now stops only that source, in a sync or a recommendations refresh. The others finish, and the summary names the one that failed. Before, it stopped every source
- After Refresh recommendations, For You reads the new lists off the window's thread
- An anime with a damaged list of other titles no longer stops search from loading
- Settings counts the saved pictures in the background, so a full 1 GB picture cache on a slow drive no longer holds up opening its Advanced tab
- A profile name that ends in a line break is refused, like any other name with characters that aren't allowed. A backup names the profile it restores as, and the old check let that one through
- A restore that fails partway no longer leaves a copy of the backup behind in the profiles folder: the app now closes the database it was setting up before cleaning up
- When MyAnimeList, TMDB or Hardcover sends back an empty list, or one missing more than half of what was there, the app reads it again before it removes anything. Before, one bad answer could clear a short list
- A connection that drops partway through an answer is tried again, like any other connection problem
- A film or show I liked that TMDB has since deleted no longer stops the suggestions based on my other titles

Faster
- The database keeps up to 32 MB of recently read pages in memory instead of 2 MB. Reports that read every play jump around the file, and on a made-up library with 140,000 plays a year's new artists went from 1.2 seconds to 0.24
- For You opens faster (checking a list's saved accuracy reads only my rated titles, not every title the app knows), a year's recap reuses the music numbers it already read, and music enrichment holds the database's write lock about half as long while filling in old album covers

Building it
- The tests run in one process per CPU (`python scripts/run_tests.py`), about 3 minutes instead of 20 on my PC. A test that times an animation and fails while every process is busy gets one quiet retry, and the run names it
- A release builds the installer while the tests run, instead of after them. It still publishes only when both pass
- CI runs Ruff on its own first, which takes seconds, so a lint slip fails before the slower test jobs start. A newer push cancels the checks still running for the older one
- The .env.example file is gone, since keys go in Settings. A .env file still works when running from source

## [5.0.1]

Recommendations I can tune: a Tune panel on For You reorders and filters each list at once, from what's saved, and every list's model is now its own. Also fixes from an audit of 5.0.0: a profile deleted while the app is open, pictures and connections left open, and a few slow or fragile corners.

Tune
- A Tune button on For You opens a panel for the list in front: sliders for the crowd or my own taste, well known or lesser known, and older or newer, plus wild cards (off, 1 in 10, or 1 in 5), genres to boost or never show, a lowest crowd score, a longest length (episodes, minutes, or pages), sequels, and my Plan to Watch, watchlist, or Want to Read. Across media gets the same controls and its order of media
- The cards reorder as a slider moves, with no network and no recompute: each list keeps its whole pool of picks (up to 400). A card a control moved says so ("Moved up because you asked for newer titles"). Each list remembers its controls, and Reset puts them back
- Wild cards: by default every fifth card is a pick outside the genres I usually lean toward, still with a fair chance I'd give it an 8 or more, marked "Wild card"
- The recommendation settings moved from Settings into the panel, beside the list they change (the rating model, anime types, minimum raters, vote trust, seed artists, how many cards). Settings' Recommendations tab points there

Models
- Each rated list (anime, films, TV, books) picks its own model on Auto, the new default: Usual unless another model is clearly better on my own held-out ratings. A list I set to a model by hand keeps it
- Films, TV and books fit their own genre and creator leans to my ratings instead of borrowing anime's settings
- Discover music has its own model: similar artists weighted by how much I play each artist (by its square root, so one artist on repeat doesn't decide the list), how recently, and how well their Last.fm tags match what I play. Suggested artists' tags are fetched once and kept for 30 days
- Learning from Not interested is on by default, gently, and anime and books I dropped without rating count too
- Giving recent ratings more weight and borrowing themes for TV and books are Auto by default: on only for a list where they predict my held-out ratings better. If I had turned one on, it stays on
- The rating models, the theme adjustment and Across media are finished, so For You, Behind the score and Across media no longer call them experimental

More like this
- A pick's panel on For You, and a title's or artist's details sheet, have More like this: the medium's tab shows what MyAnimeList, TMDB, Hardcover or Last.fm links to it, most similar first, with the crowd's score (or Last.fm's match) on each card. What I've rated, finished, played or hidden stays out. Back to For You brings the list back
- When nothing is saved for that title, the app asks the service once, and not again for 30 days if it has nothing

Reports
- Each Reports page ends with how well For You predicts me: on ratings it never saw, how often it lands within a point (half a star for books) and how many of my favorites it ranks near the top, beside the crowd score alone. Music checks Discover against the artists I started playing in the last 90 days

Reliability
- A profile deleted elsewhere while it is open (by the command line, say) no longer stops a page, Settings, a backup, a scheduled sync or the past recaps question with an error. The app moves off it, as it does when it notices any other way
- A poster shown at two sizes downloads once, not twice. Closing the app cuts off picture downloads still under way, so a stalled one never holds up quitting, and pictures already on disk still show
- Every connection a sync, a connection test, a token refresh or About makes is closed when it is done, instead of waiting for Python to tidy it up. Requests to one site from several threads keep their spacing
- Waiting on one profile's key file (when there is no credential store) no longer holds up every other profile's
- A Unix time past the year 3000 converts instead of failing on Windows
- The database's views are rebuilt in one step, so another window never reads a half-built set
- A connection test with an unreadable key file says so instead of failing
- After switching profiles during a Hardcover sign-in, the new profile's Connect button comes back

Speed
- Fitting films', TV's and books' own leans reuses its work across a recompute, so a refresh stays within a fraction of a second of before
- A film or TV title with no overview is read once, not again on every sync, and the number of recommendation lists fetched is counted right
- Finished shows and episodes for a span of dates are picked out by the database instead of reading every watch

Fixes
- Deleting backups never follows a backup folder that is a link
- Deleting a profile waits for a Rev save in progress to finish
- A book's Hardcover link works when its slug holds a character a link can't, a track's details are a track's, and a MAL entry can't show fewer than zero episodes watched
- `--smoke-test` with no report path says so instead of failing

## [5.0.0]

A new look, search across everything I've logged, charts I can click into, backups that go where I choose, and a window that opens, switches pages and syncs without freezing. The same ratings still give the same predicted scores, but hidden seasons and titles recorded under another source now drop out of the lists.

Look
- A navy look with borderless cards, bold tiles in each medium's color, a sidebar pill in the page's medium color, new line icons, pill bars, and smooth area charts for plays over time with the period in progress marked "so far"
- A picture that never arrived shows a tinted tile with the title's first letter. Profile pictures and icons are drawn at the screen's sharpest scale
- Pop-ups and questions are sheets: a panel that slides up over the dimmed page inside the window, with an x at its top right. Esc or a click on the dimmed page closes one, and keyboard focus moves into it, stays there, and goes back where it was when it closes (Reduced Motion only fades, Off is instant). The chart lists, search details, the new-profile form, the delete-profile and quit-during-a-sync questions, the rating-model question, the replace-an-earlier-export question, the restore-profile name prompt and the TMDB approval question are all sheets. The file pickers stay the system's own
- Settings has a row of tabs under its title (Sources, the setting groups, Backups, Display, Hidden picks, About; they wrap onto a second line in a narrow window) and shows one section at a time. Every setting is a tile with its name and sentence on the left and its control on the right, two tiles across on a wide window. It remembers the last section I opened
- This month so far centers each tile's number and caption, puts the hours of music on the plays caption, and shows the top artist under the plays tile and the top show under the shows tile, each with its picture. Clicking one opens its details
- The sidebar's last-sync line wraps to two lines and ends in "…" with the whole text on hover, instead of being cut off at the edge. In a narrow window the Dashboard's recap notices move to a line of their own under the sync status, and a notice too long for its room ends in "…" with the whole text on hover

Search
- A search field sits under the profile in the sidebar, and Ctrl+K puts the cursor in it from any page. As I type, a list drops down with anime, films, TV, books, artists and tracks in groups, each with a small poster or cover. It ignores case, accents and punctuation, looks at English and original titles, a book's author and an artist's name, and ranks exact matches first. Up and Down move through it, Enter opens one, Esc clears it. Each group shows its best five, and "Show more" reveals 15 more at a time (up to the best 60). With the sidebar collapsed to icons it is a search icon that opens the sidebar for the search and folds it back after
- Pressing Enter opens a Search results page inside the window: the search box at its top (editable, searching as I type), tabs for All, Anime, Films, TV, Books, Artists and Tracks with a count on each, and the matches as cards shaped like their pictures, 15 to a page. Back (the button, Alt+Left or the mouse's back button) returns to the page I came from. It searches again when a sync rebuilds the index
- Picking a result opens its details: a title shows its poster, my score against the crowd's, status, dates and a link to MyAnimeList or TMDB; a book its author, stars, pages, read dates and a Hardcover link; an artist a cover, my plays, first and last played, top tracks and albums and a Last.fm link. The About text (a synopsis, a book's description, an artist's bio, or for a track Last.fm's description of it) is fetched when the sheet opens if the app hasn't stored it yet, once per title, with a quiet "Couldn't get ... just now" line when it can't be reached
- Adult anime are never listed or opened while Include NSFW anime is off

Charts
- Clicking a bar, a point, a day or a genre row on a Dashboard or Reports chart opens a list of what is behind it, each row with a small poster or cover, the name and its number. The list adds up to the number I clicked, follows the year I picked, counts days in my time zone, and starts weeks on the day I chose. It is sized to the window, 15 rows to a page with page numbers (the left and right arrow keys too), so a year of plays can be paged through in full. Adult anime count but are never named while Include NSFW anime is off, and the list says how many are not shown
- Clicking a title, book, or track in a chart's list (or Enter on it) opens its details, the same sheet a search result opens, over the list; closing it brings the list back on the same page. An artist's top tracks open their own details the same way
- Anime, Books, and Films and TV have a Hot takes card: the five titles I rate furthest above the crowd (MAL, Hardcover, or TMDB) and the five furthest below, with my score, the crowd's and the gap. It follows the span I picked and counts only titles enough people have rated there (100 MAL scorers, 20 Hardcover ratings and 100 TMDB votes by default, set in Advanced). Films and TV mixes both, each marked Film or TV. Clicking one, or Enter on it, opens its details. Adult anime are left out while Include NSFW anime is off
- Charts take the keyboard: Tab to a chart, the arrow keys, Home and End choose a bar, and Enter or Space opens it
- The Music report has a listening calendar: a year of days, each colored by its plays (in quartiles of my busy days, so a few huge days don't flatten the rest). Hovering a day gives its date and plays, and clicking one opens that day's tracks
- The Dashboard has a "Taste over time" card: my average score by year, one line each for anime, films and TV, and books (stars doubled), on one 1 to 10 scale. Anime and books go by the year I finished them, films and TV by the year I rated them, since TMDB keeps no watch date. A year needs at least 5 ratings to be a point. Clicking a point lists the titles behind it. It can be hidden in Settings

Backups
- The open profile is backed up while the app is open, whenever one is due (a few seconds after it opens, after each sync, and when switching profiles): history, recaps and picture, never keys. Settings > Backups sets how often (Daily, Weekly or Monthly; Weekly by default) and how many to keep (2, 4, 8 or 12, in Advanced; 4 by default), shows when the last one ran, and has Back up now, Back up this profile and Restore. A backup that fails says so without holding anything up
- I choose where backups go. The first time one is due, a sheet asks "Where should backups go?" with the default folder shown; closing it keeps the default, so it asks once. The installer asks the same on a fresh install (a silent install skips it). Settings > Backups shows the folder with Change…, Open and Use default, and checks a new folder in the background. One folder holds every profile, with a subfolder each. A folder that has gone missing or can't be written (an unplugged drive) fails with a plain message naming it, and the backup never falls back to another folder. A folder inside the app's data folder is refused, since it goes with the data. Changing the folder moves nothing and says where the earlier backups are
- Uninstalling asks about backups in a box of their own, "Also delete my backups" (unticked, with the folder shown), apart from "Also delete my profiles, settings, and saved API keys", which never deletes backups. Ticking it deletes only the backup files the app made and the subfolders that leaves empty, so other files in a folder I chose stay. A silent uninstall deletes nothing

Syncing
- Sync everything runs the sources side by side instead of one after another
- A sync's connection waits up to five minutes for another writer to finish; every other connection still waits ten seconds. No network request is made while the database is locked for writing, and if one source's sync thread can't start, the sync waits for the ones already running instead of leaving them behind
- TMDB requests are spaced 0.05 s apart instead of 0.3 s, and a sync refreshes at most 60 older titles at a time. A title that answers without keywords is fetched once, not again on every sync
- Last.fm's older artists (similar artists and tags) refresh a slice per run, so they don't all come due on the same day. A Last.fm outage gives up after about six seconds with a plain message ("Last.fm is having trouble on its side"), and the sync carries on from its saved place next time
- Settings has "Sync while the app is open": Off (the default), every 3 hours or every 6 hours. A tick starts Sync everything only if nothing else is running and the app isn't closing, and otherwise waits for the next one

Speed
- While a sync, the search index or another background job was busy, the window took seconds to open a pop-up or show search results, because every call Qt makes waited for the interpreter. The window and its workers now trade it every 0.2 ms instead of every 5 ms (on the test library with a busy worker, a pop-up took 14 s before and 0.35 s after)
- The Reports pages are built, and their numbers read, the first time I open each one instead of at launch. On the test library the window is up and painted in 0.75 s instead of 0.96 s (median of five launches)
- The first Music view is prepared in the background shortly after launch and after a sync, so opening it the first time went from 0.36 s to 0.05 s on the test library. The Music report reads my plays twice instead of nine times and the Dashboard's "Your taste" card once instead of three, with the same numbers
- Startup imports about a quarter of a second less (`requests` loads on first use), and the rating model check fits the More details model once per set of rows, about 1.7 times faster with identical predictions
- Switching pages shows the page as it was drawn last, at once; a page with new numbers then reads them on a background thread and fades them in. On the test library going back to the Dashboard after a sync took 178 ms with an empty first frame, and now takes 3 ms
- The page in front when a sync ends (the Dashboard, or For You) reads its new numbers on a background thread and keeps what it shows until they arrive. On the test library with a busy worker the longest freeze went from 722 ms to 163 ms, which is now only the drawing
- Changing the year on Anime, Music, Books and Films and TV reads it on a background thread and keeps the old numbers up until the new ones fade in, instead of a blank, half-built page
- For You keeps the cards of a list that hasn't changed and builds the lists not in front in the background, so switching lists shows the whole grid at once (63 ms with blank frames before, 13 ms after). Pictures still download only once a card is shown
- Rev's Save all and Save this card write the cards on a background thread: the window used to freeze for about 0.6 to 0.9 s while the cards were encoded. On the test library with a busy worker the longest freeze went from 839 ms to 31 ms
- Collapsing or opening the sidebar lays the pages out once at their final width instead of reflowing them a dozen times during the slide, and Show log opens over the page instead of pushing the cards down
- Opening a profile no longer sets its database up again: a stamp in the file (`PRAGMA user_version`) says this version already did, so an ordinary open does no writes and can't fail while another process is syncing

Recommendations
- Settings has a Hidden picks tab listing what I hid, with Undo on each. Hiding an anime also hides its other seasons (MAL's sequels and prequels, followed both ways), and a hide also covers the same title recorded under another source, in every list
- Only the newest 20 saved runs of each list are kept. A hidden pick keeps its name for the Hidden picks list

Reliability
- Not interested, Undo, Save settings and saving a username write on a background thread, one after another in the order I clicked, so the window stays responsive while a sync holds the database. If one can't be saved, the app says so and puts the change back
- Closing the app never shows "Not responding": the window hides at once and finishes closing when the running threads end
- Settings' Clear pictures runs in the background, and so does saving a new profile picture
- A saved setting that can't be used (not a number, a choice this version doesn't know) is read as its default instead of stopping the profile from opening. A sync or enrichment stopped by Ctrl+C or a closing app is marked failed instead of staying "running" for six hours

Fixes
- On Books, the year marked "so far" follows my time zone's calendar, not UTC, so it is right in the hours around New Year
- A month recap still in progress says "so far" in a label on the year line, clear of the month's name

Repo
- Everything under `data/` is ignored by git apart from `.gitkeep`, and the README screenshots are the real app on my own profile
- `urllib3` is pinned in `requirements.txt` next to `requests`, so a fresh install can't pick up an untested release. The installer test checks the Backups page's and the uninstaller's commands (`--set-backup-folder`, `--delete-backups`)

## [4.0.2]

A faster, lighter app and a tidier installer, from an audit of 4.0.0. 4.0.1 was tagged with these changes but never released: one of its tests failed on Linux, where an older SQLite plans a query differently.

Speed and memory
- Reports about a span of dates start from those dates instead of reading every play: SQLite now keeps the row counts it plans queries from. On the test library, on Windows, the Dashboard's month card went from 25 ms to 2 ms and a month's recap from 116 ms to 49 ms. An older SQLite, as on Ubuntu 24.04, may still plan these the old way
- For You keeps the tiles and the panel whose pick hasn't changed. Hiding a pick, or a list saved during a refresh, used to build every tile again (135 ms for 60)
- Rev draws its cards when the page is shown. Every launch and profile switch used to draw last month's deck and keep it, about 60 MB, whether or not Rev was opened
- Window preferences are read from disk once, not twice for each picture that arrives and once for each tile that fades in
- Changing the year on the Music report no longer lists the years again, which read every play

Fixes
- Posters and covers are sharp on a display scaled above 100%: they were decoded for an unscaled display and stretched
- Switching profiles on Rev clears the other profile's cards at once

Security
- The session key file of the web app removed in an earlier version is no longer tracked. Nothing has read it since that web app went, so it protects nothing
- The Hardcover sign-in listener no longer lets another program share its port
- The release workflow passes the tag name through the environment instead of pasting it into a command

Installer
- Setup refuses Windows older than 10 version 1809 (the oldest Qt 6 runs on) with a clear message, instead of installing an app that won't open
- The setup file and taste-engine.exe carry their name and version, shown in Properties, Task Manager, and firewall prompts
- A second setup started while one is running waits for it
- The download is smaller: Qt's unused translations and its 20 MB software OpenGL fallback are left out

## [4.0.0]

Cross-media picks from titles I liked, and rating models I can compare before choosing one for a list.

For You
- A question after launch sync compares all four models on my own ratings, once per profile and model set, with Decide later for the next launch
- Plain accuracy wording shows guesses within one point or half a star, recovery of my highest ratings, and a paired verdict against Usual; each list has its own breakdown
- Use this applies one model to all four rated lists and recomputes from the cache; Advanced settings still choose each list separately
- Four Advanced settings select a model independently for anime, films, TV, and books; Usual remains the default
- More details learns from saved metadata, Similar titles learns from nearby rated titles, and Blend learns a mix of both with Usual
- Rated lists name their model and use the question's plain accuracy wording, with chances based on that model's own misses
- Stored anime comparisons keep both models' whole-score errors, matching the lab; the chooser uses raw held-out guesses for its within-one-point check
- Anime films are suggested through Anime only, including in Across media; rated anime films stay in the film model and report
- Seed and genre reasons keep describing real ratings; the three 3.0 model switches apply to Usual only
- Across media replaces Across everything with anime, film, TV, and book picks like titles I rated above my average in other media; music stays in Discover and Rediscover
- One to three liked titles and their shared terms explain each pick; broad themes alone and labels such as Animation or based on manga cannot make a match
- Each pick keeps its own tab's predicted score; cross support ranks it without changing the rating models or other lists, and the list fills to the same count as the other tabs
- Cards say how strong each match is (Strong match, Good match, Worth a try) and whether the prediction is above, near, or below my usual for that medium
- Balanced, Best first, and Strict rotation control the order across those four media, with an instant remembered medium filter
- A separate Outside your usual card highlights the best eligible pick in a medium I have rated least
- TMDB keywords arrive with the existing details request; the first sync after updating takes longer while older titles collect them once
- Older saved mixed lists rebuild from the cache when For You opens; hidden adult anime still count in my averages without appearing as picks or named seeds
- Discover music cards show how close a new artist is to the nearest artist I play, so they never read above 100% (an artist like several of mine showed sums like 162%); lists saved before this show the match words alone
- Settings saved while suggestions are recomputing or a sync is running now reach the lists: they recompute again once that work ends
- Deleting a profile first waits for a stopped rating check or recap drawing to close the database, which Windows refused to delete while it was open

Syncing
- Quick sync in the Sync everything menu reads new and changed ratings, plays, and lists, skips refreshing details I already have, and recomputes suggestions without fetching; the button itself is still a full sync (`sync --quick` on the command line)
- A setting chooses how far back Last.fm history goes: all of it, or the last 5, 2, or 1 years. Choosing a longer span later reads the older plays on the next sync; a shorter one never deletes plays. With a shorter span, reports count an artist as new the first time they appear in the synced plays

Speed and fixes
- For You responds faster: a poster that loads now tells only the tiles waiting for it, not every tile in the app, and a click restyles only the two tiles whose outline changes
- Collapsing or opening the sidebar no longer re-decodes every poster on every animation frame; pictures redraw sharp once the size settles
- The Music report reads its list of years once instead of three times, and For You's reload reads only the dismissed titles' ids instead of every recorded id
- A damaged key file or window-preferences file no longer crashes the app, and never stops a profile from being deleted
- The profile switcher's tooltip shows a display name as plain text

Data safety
- A TMDB sign-in finished after switching profiles is saved to the profile that started it, never to the one on screen
- Moving the original single database into the profiles folder now copies through SQLite, so changes still in its write-ahead log aren't lost, and keeps the original until the copy is whole
- A sync no longer removes ratings, list entries, or books because of a malformed answer or a list longer than the page limit: TMDB and Hardcover pages must say what they hold, and removals wait for a read that reached the last page
- A rating or book removed between two page requests no longer makes another one disappear: TMDB and Hardcover read the list again before removing, as MyAnimeList already did
- A Last.fm page that doesn't say how many pages there are fails the sync instead of marking history complete, and each Last.fm username has its own history, so changing it reads the new account from the start
- Two plays whose artist or track names hold a "|" no longer merge into one
- Finishing a MyAnimeList rewatch counts its last episodes as the rewatch, not as the first watch
- Hardcover details refresh a Want to Read book's title and average in reports too
- Key file writes (on systems without a credential store) can no longer bring back a used Hardcover refresh token, and a token refresh is never sent twice or by two syncs at once
- "Delete all data" removes retained recaps too
- A backup with a deeply nested manifest is reported as damaged instead of crashing

Suggestions
- Titles gone from MyAnimeList, TMDB, or Hardcover are no longer suggested from their cached details
- Unreleased anime and books, and planned titles I already rated, are no longer suggested
- With adult anime hidden, a film or show recorded as the same title is no longer named as a reason
- Rating dates and themes of a film or show recorded as the same title as an anime count for films and TV again

Rev and the window
- Rev can't save one month's cards under another month's name while new cards are drawing, and clicking through months quickly draws only the last one
- Opening and collapsing the sidebar quickly no longer leaves it narrow
- The welcome screen shows its whole sentence

Speed
- CSV exports run in the background and stream their rows, so a long history no longer freezes the window
- Similar titles and Blend keep only the neighbors a fit can read (at most 100 per title instead of every pair), with the same predictions
- Music hours count plays by track length instead of listing every play

Lab and checks
- A read-only `themes` command prints mapped title/tag counts and common unmapped taxonomy terms without printing titles
- A read-only `lab` command compares all candidates on the same five held-out folds without printing titles or writing recommendation runs
- A read-only `lab --cross` check shows cross-support counts, rank correlation with Usual's held-out misses, and average misses by support level, without printing titles, IDs, or terms
- Average error, rank agreement, top-fifth recovery, and paired bootstrap intervals show whether a model beats Usual; small samples show counts without accuracy numbers
- Feature vocabularies, scaling, penalties, neighbors, and blend weights are fitted inside training folds, including nested tuning
- Selected models reuse their five-fold checks until the rated scores or fitted metadata change, with a small cache per profile
- Similar-title neighbors are built only for predicted titles and inner validation, keeping the same predictions
- Blend prepares item metadata once per fit; every fold still learns its own vocabulary, scaling, and weights
- Saved comparisons use `selected_model`, leaving Usual anime's numeric `model` field intact; older runs still open
- `scripts/time_app.py --models` measures fits, predictions, first and unchanged second list recomputes, and Across media on the invented library, using the app's transaction path for saves
- Late startup-sync and recap callbacks cannot recreate a profile after its window closes or its file is deleted
- The first check of a model after my ratings change is faster (anime Similar titles about three times, anime Blend about a fifth), with the same predictions: the accuracy interval no longer uses exact fractions, and Similar titles reads MAL's links and ranks neighbors once per check instead of once per fold
- Tests now check that no saved list keeps a model block under `model` with any model, that For You opens lists saved in the 3.1 layout, and that every list computes on an empty profile; the startup tests no longer rename a database that is still open, which Windows refuses

## [3.0.0]

Backup and restore, a Rev card on how my taste changed over the year, an experimental list that mixes all my media, and a smaller database.

Profiles
- I can back up a profile's history, recaps, and picture from Settings or the command line, without its keys
- Restore makes a new profile, upgrades older databases, and leaves existing profiles and retained recaps alone
- Restore offers the backup's own id, so moving to a new computer keeps it, and refuses a backup from a newer version of the app
- Archives are checked before anything is installed, with limits on unpacked size and safe file names

For You
- Across everything mixes the existing lists with shared genre themes, keeps each pick's medium color and native score, and is marked Experimental
- A third switch can let sparse TV and book ratings borrow themes from the other media, off by default, with separate holdout checks
- Not interested on a mixed pick hides it in its own list too
- The list pills wrap at narrow widths, and cached anime reasons are withheld if NSFW visibility or adult classifications change; a list held back this way (including every anime list saved by 2.5) is rebuilt from the cache when For You opens, without the network
- Two Advanced switches can learn a little from dismissed picks or weight recent dated ratings more, both off to start
- Saved metrics compare each idea off and on against the same held-out ratings, without treating dismissals or plays as ratings

Rev
- Year decks compare how my ratings differ from the crowd, which genres grew or faded, and how my recorded listening changed
- Each comparison carries its numbers and waits for enough data in both years, with the minimums in Advanced settings

Storage and speed
- Old raw pages are compressed after a sync, in small background batches, with one reader for plain and compressed JSON
- When that leaves a quarter of the database file empty, the sync compacts the file so it gets smaller on disk
- I can time launch, page switches, sync, settings, and picks against the invented library with scripts/time_app.py

Under the hood
- Charts, report and Dashboard cards, recommendation lists, and Hardcover sign-in live in smaller modules

## [2.5.0]

An audit for bugs, glitches, and security problems before 3.0.

Security
- The bundled certificate list is updated: the older one still trusted an authority whose keys were compromised, which could let someone on the network pose as MyAnimeList, Last.fm, TMDB, or Hardcover
- Hardcover sign-in can't be held up by a connection that opens and never speaks (a browser's spare connection, or any program on the computer); it used to wait on it for good, and Stop couldn't end it
- TMDB's approval link carries its token encoded, so nothing in it can change where the link goes

Glitches
- At the size the app opens at (and up to about 1300 px wide), the Dashboard and the four Reports pages no longer scroll sideways with their right edges cut off: notices and tile lines shorten with "…" (the whole text is a hover away), person cards show as many covers as fit, a card's switch drops under its title when the card is narrow, and This month gets more of its row
- The Dashboard's status line stays one line in a narrow window, and the recap-ready notice keeps its whole sentence while the longer messages beside it shorten
- The profile switcher is its full height again, clicking it no longer leaves an outline around it, and its menu has rounded corners, matches the switcher's width, and shows the profile in use in bold

Build
- Pillow, used only to make the icon, is updated to 13.0.0

## [2.4.1]

Everything in 2.4.0 below. The 2.4.0 build stopped on a test limit before anything was published (Linux renders fonts a little differently, which nudged one layout measurement over its limit), so this is the first release with the 2.4 look.

## [2.4.0]

A calmer, roomier look: the same colors and fonts, with more space, clearer titles, and fewer buttons competing for attention.

The frame
- No more top bar or status bar: the profile's name sits at the top of the sidebar, and clicking it switches profiles or adds one
- A profile can have its own picture (Change picture in the same menu): any photo, cropped to its middle square and kept on this computer beside the profile
- Messages like "Created me" show as a short toast near the bottom of the page
- The sidebar's last-sync line stays on one line

Every page
- Card titles in sentence case at a readable size, instead of small capitals
- More room between cards and rounder corners
- Bar charts draw one bar at full color (the highest) and the rest softer, with rounded tops, so a chart isn't a solid wall of color
- Genre rows have a faint track the whole way across, so each name reads straight to its bar
- Checked boxes show a check mark

Dashboard
- The title says Dashboard (the profile's name is in the sidebar now), and the status line's notices are soft pills instead of boxes

Settings
- Each source shows Sync now and a ⋯ menu with Test connection and Remove or Disconnect, instead of four buttons a row; Save appears once something's typed

For You and Rev
- For You switches lists with the same pill switch as Reports and Rev, lit in each medium's color, with each list's count after a dot
- A pick's score sits beside its title, picks light up when hovered, books select in amber, and the detail panel keeps its buttons together under the text, with Open in the list's color
- Rev's neighboring cards fade into the panel instead of being cut off at its edge

## [2.3.0]

TV suggestions join For You, the Dashboard shows what's airing this week, and Rev offers to make the recaps for every month and year before I started using it.

Rev
- On the first launch with past history, or after a new profile's first sync, the Dashboard offers to make my missing monthly and yearly recaps
- Progress stays on the sync line, and an interrupted batch continues next time without repeating recaps already made
- Not now stops the offer; I can still open an older month or year on Rev

Dashboard
- Airing now sits beside This month for currently airing shows on my Watching list, with posters and the next weekly broadcast in my time zone
- Each row says which episode is next for me, marks the final known episode, and puts shows with no set time last
- The card follows my clock and time-zone settings without another sync, hides itself when empty, and leaves adult shows out while Include NSFW anime is off; like the other shelves, it never pictures an adult poster
- Dashboard cards can turn it off, and a long airing list scrolls inside the card so the full-screen Dashboard still fits
- Compact sync-line buttons and equal-height recap notices keep progress and banner changes from moving the page

For You
- TV has its own tab after Films, with picks from shows I rated above my own TV average and my watchlist
- TV picks use the film model with my TV ratings, genre and creator leans, and the same caution on averages from few votes
- Each TV pick gives its reason in one sentence, the way films do, and its subtitle says the episode length
- TV picks leave out anime (animation from Japan), since the Anime tab covers it; animation from elsewhere stays
- Shows not out yet stay out, watchlist picks are marked, and Not interested hides a TV pick without hiding a film with the same TMDB id
- The TMDB vote setting now says it covers both film and TV suggestions

Under the hood
- Raw-page pruning knows about the pages TV recommendations point to, with an index to find them
- Film and TV descriptions missing from older syncs are filled in from stored responses once per refresh
- Each show's original language and country of origin are kept, and filled in once from stored responses for shows synced before

## [2.2.0]

An audit of the whole app: Rev's Rebuild really rebuilds, adult anime is hidden without losing any history, and about thirty fixes for wrong numbers, crashes at exit, and wasted requests.

Rev
- Rebuild asks again for pictures that couldn't be downloaded before, instead of keeping the placeholder until the app restarts
- Rebuild also replaces the cards of that recap I'd already saved, found by which card they are and renamed if the deck grew; cards I never saved stay unsaved
- A recap made while a picture couldn't load is drawn again by itself once it can
- The year card never calls a later show the first or last finish of the year

Adult anime
- Every sync now brings in adult shows, so turning off "Include NSFW anime" never removes their scores or episode history
- With it off they still count in every number, but they're never named or pictured: not on the Dashboard, Rev, the Reports wall, CSV exports, or in a suggestion's reasons

Numbers that were wrong
- A rewatch years later no longer changes how many episodes count in the month I first finished the show
- Books vs Hardcover compares the same books on both sides
- Films and TV count by my local day, like everything else, so an evening rating on New Year's Eve lands in the right year
- A read-through deleted on Hardcover stops counting on the next sync, not a week later
- A MAL list longer than one page is read again before an entry is treated as removed, so an edit during a sync can't delete a show's history
- The Your taste headline names a genre only from its own medium

Crashes and quitting
- Closing the app during a sync, a Test connection, or a recap drawing waits for it in the background instead of crashing
- Ctrl+C in the terminal closes the app cleanly when it's run from source
- A locked or broken credential store says "Couldn't read the saved keys" instead of failing, and Sync everything goes on with the other sources
- Deleting a profile that's in use leaves its keys alone
- A sync running in another window is no longer marked interrupted

Fixes
- Not interested on a suggested book sticks
- Pictures that failed on a timeout or a server error get another try after ten minutes, and Clear in Settings gives every failed picture another try
- The artist picture is found whatever the capitals in the name
- A stray request to the sign-in page no longer ends a Hardcover sign-in, and saying no on Hardcover still ends it at once
- Titles in CSV exports that start like a spreadsheet formula are written as text
- Window preferences are saved so a crash mid-save can't wipe them
- The sidebar's arrow keys and the status dot's tooltip follow the app's own rules for safe widgets and plain text
- Music suggestions look up each artist's details once, a TMDB title that's gone isn't asked for on every sync, and a Hardcover book that's gone waits a month before it's asked for again

## [2.1.0]

Cleanup, consistency, and speed: one place for every source, steadier motion, fewer empty corners, and more settings.

Syncing and sources
- One Sync everything button on the Dashboard, with an arrow that lists each connected source to sync just one
- Syncing shows on the status line, with the progress bar beside the step, so the cards never move; Show log has the details, and a sync with problems turns the line red
- When every source synced together, the status line says so once instead of once per source
- Settings has one Sources card, a row per source in the same columns: whether it's connected, when it last synced and how much it holds, the username and key (or Connect), Test, Sync now, and Remove or Disconnect
- Hardcover gets Test connection, and asks only for the books that changed since the last sync, with a full read once a week
- Music hours keep improving: track lengths are looked up for the rest of the history too, a few hundred a sync, until most plays have one; until then a period shows the hours it knows of ("112+") instead of a dash

New settings
- Clock: 12-hour or 24-hour, everywhere in the app and on Rev's cards
- Weeks start on Sunday or Monday, for plays per week, plays by day, and Rev's calendar
- Sync when the app opens: off, every time, or once a day
- Advanced: which cards the Dashboard shows (the rest widen to fill the room), whether report pages open on all time or the latest year, how many votes a TMDB average needs before film picks trust it, and how big the picture cache can grow (100 MB, 300 MB, or 1 GB, with a Clear button)

Pages
- Your taste folds critic traits that agree into one, like "Tough critic" with a number for MAL, TMDB, and Hardcover
- You vs the crowd replaces How critical you are: my average against MAL's, TMDB's, and Hardcover's for the same titles, and how much of my listening goes beyond my ten most played artists
- This month hides zero counts
- Books: Your stars vs Hardcover replaces Length, and Kind, format, and stars adds how many books I gave stars
- Films and TV: Your rating vs TMDB replaces Rated each year, following the Films | TV switch
- Every Reports tile has a number and a second line, never a dash
- Studios, artists, authors, and directors cards grow their covers with the card
- Music suggestions show how closely they match as a number ("95%, Strong match"), and For You's notes all look the same
- Rev: thumbnails of every card beside the deck to jump to one, no zero tiles on the cover, and About these numbers folds away
- Settings balances its columns on wide windows, and Advanced never scrolls sideways

Film picks
- Films that aren't out yet are left out
- A TMDB average built on few votes counts for less, pulled toward TMDB's typical average, so a new film's early hype doesn't top the list; the card still shows TMDB's own average and the hover says how it was weighed

Motion and speed
- Page changes fade the new page in without grabbing the old one, so switching is quick and smooth; a second switch finishes the first
- For You fades in only the picks it hadn't shown, and Rev's deck continues a slide from where it is instead of jumping
- Pages off screen catch up when they're opened instead of all redrawing after every sync, and Reports redraws only the page in front
- Faster albums on repeat, and the Dashboard skips rebuilding shelves that didn't change

Fixes
- Settings' sources show the latest sync right after one ends
- "1 reread", not "1 rereads"
- An audiobook without a length on Hardcover no longer counts as 0 hours
- The "so far" label on a chart's last bar no longer covers a number
- The Dashboard no longer scrolls during a sync or when a recap is ready
- Hardcover's "not connected" message no longer says "Hardcover:" twice
- The picture cache holds 300 MB by default, up from 100 MB, so big walls don't download their covers again

Upkeep
- CI and releases run on Ubuntu 24.04 with the Node 24 versions of GitHub's actions
- README screenshots of every page, drawn from a made-up library

## [2.0.0]

Books and films join anime and music, every month and year gets a recap, and the whole app was reworked to fill the window and move smoothly.

New sources
- Books from a Hardcover account, connected in the browser with read-only access (OAuth with PKCE, through a one-time listener on 127.0.0.1): my stars in half steps, statuses, every read-through, genres, moods, formats, and covers
- Films and TV from a TMDB account, connected with read-only access: ratings, watchlist, and favorites, counted by the day I rated them
- Hours of music, from Last.fm track lengths looked up after each sync and kept for good, always shown as "about"
- Episodes per month, from the episode counts each MAL sync sees go up

New and redesigned pages
- Rev: a recap of a month or a year as a deck of up to seven phone-sized cards (1080 x 1920) in the After Hours look, swiped through with arrows or the arrow keys; Save this card asks for a folder once and remembers it, and Save all saves the deck; recaps make themselves after each month and year and stay up to date for two weeks while late data comes in, with a Dashboard banner when one is ready
- Reports is a page per medium (Anime, Music, Books, Films and TV), grouped under a Reports heading in the sidebar, all on one shape: All time or a year, six tiles, a picture wall beside the main chart, three charts, and the studios, artists, authors, or directors I keep coming back to
- A Books page modeled on Hardcover's stats, for all time or any year: books, pages, and hours listened, the covers read with rereads marked, books per year, genres, moods, fiction and format, stars, lengths, and most read authors
- For You is a grid of picks with a panel for the selected one, which says what the pick is (synopsis, bio, overview, or description) and how popular it is
- Film suggestions from TMDB's recommendations for the films I rated highest, and book suggestions from Hardcover's similar books for the ones I rated highest, both predicted the same way as anime
- Your taste, across the top of the Dashboard: a one-line description from all my data and the traits behind it, each with its number
- Films and TV rebuilt like Books, for all time or a year: posters with my ratings, ratings for Films or TV, genres, decades, and repeat directors
- Dashboard: a "This month so far" card, a plays-per-week strip, shelves for books, films, and TV, and a getting-started panel for a new profile
- Reports tiles get a second line, and points against MAL a small line by year

Everywhere
- Every page uses the whole window: the Dashboard's cards share its height, Settings flows into columns, and a test keeps bare background under 15% at 2560 x 1380 and 1920 x 1040
- Smooth motion: pages fade and rise, the sidebar and panels slide, pictures fade in, and suggestions arrive and leave gently; Settings has Full, Reduced, or Off, and the app follows Windows when its animations are off
- Books, films, and TV in the CSV export

Fixes
- Tooltips show titles from the services exactly as written, never as markup
- Closing the app no longer risks a crash while windows are torn down, and a recap finishing after its page closed no longer touches it
- Status messages no longer draw over the version line
- Most rated directors no longer lists the same person once per film
- Charts whose labels skip a bar (whole stars over half stars) no longer lose every label
- Pictures fetched twice at once no longer fail on Windows ("Access is denied" in the console)
- Fades on widgets that are rebuilt mid-fade no longer flood the console with Qt warnings
- A full-screen Dashboard fits without scrolling again, Your taste and all four media included

Upgrading
- Books imported from a Goodreads export (with Open Library covers) are removed the first time 2.0.0 opens a profile, since Hardcover holds the same history; connect Hardcover in Settings to bring them back. The export file itself isn't touched.

## [1.0.0]

First packaged release: a desktop app with profiles, recommendations, and artwork.

- A real Windows app with the After Hours look: dark, lilac and coral, Space Grotesk and Inter, and a two-disc logo
- A Windows installer: per user with no admin prompt, light or dark to match Windows with the app's logo, a Start menu shortcut and an optional desktop one; running it again offers Update, Repair, or Uninstall, and uninstalling keeps profiles and settings unless asked to delete them (saved API keys included, and nothing else in that folder)
- If Taste Engine is open, updating offers to close it and uninstalling asks you to close it first
- Profiles, each with its own API keys, settings, and data
- API keys entered in the app and kept in Windows Credential Manager
- Dashboard with recently finished anime, albums on repeat in the last 30 days, my score distribution, how often I score lower or higher than MAL (against its mean rounded to a whole score, since mine are whole numbers), and my most generous and harshest genres; the sync log opens only while a sync runs, and stays open if something went wrong
- For You: anime suggestions with a predicted score for me and the reasons behind each, new artists to try, and old favorites to rediscover, each with "Not interested" and a link to MyAnimeList or Last.fm
- Suggestions explained in plain words, with English titles when MAL has one ("Because you loved A and really liked B"); the numbers behind each reason are in the card's tooltip
- Each anime card shows the whole score I'd most likely give, with the exact prediction and the MAL mean beside it, and the chance I'd give the show an 8 or more (left out under 20 scored shows)
- Music suggestions labeled Strong match, Good match, or Worth a try, with similarity given as a percent
- With 30 or more scored shows, the anime model scales the MAL mean instead of only shifting it, which predicts harsh critics better
- An accuracy check on the anime predictions, compared with the MAL mean alone, both guessing whole scores like the ones I give
- Quick on a big library: recommendations recompute in a fraction of a second, and cleaning up old raw pages after a sync no longer scans every page
- Posters and album covers, downloaded only from MAL's and Last.fm's image servers and cached on disk (capped at 100 MB); covers that moved to another address on the same server still load
- Artist photos from Deezer when Last.fm has no cover, and as a backup when a cover can't be downloaded (exact name matches only)
- Sync everything also refreshes recommendations; the first refresh takes a few minutes, later ones seconds
- Settings grouped by topic: time zone (with daylight saving), Last.fm capture scope, report thresholds, top-N limits, and recommendation options (anime types are checkboxes)
- Settings opens in Simple mode with the everyday settings, each explained in a sentence under its name; Advanced shows every setting, and the app remembers which was picked
- Sync from the app with live progress; interrupted Last.fm syncs resume
- Raw API pages no longer pile up: identical pages are stored once, and old ones are pruned after 180 days (a setting)
- Reports as charts: my score against MAL's, where I drop shows, genre leans, plays per week, month, or year, top artists and tracks, and plays by hour and day; every report's numbers export as CSV, one at a time or all at once
- Pages fill a wide window: long charts show as many of the latest weeks or months as fit, the Dashboard's shelves as many posters and covers (only those on screen are downloaded), and For You puts up to four cards side by side
- A sidebar with icons that collapses to a narrow rail (Ctrl+B) and remembers how it was left, with Settings at the bottom and the last sync just above it
- Thin scroll bars that match the dark theme
- Times shown in the profile's time zone, in plain words ("today at 10:52 PM")
- Visible keyboard focus on buttons, links, checkboxes, and fields
- Existing `data/taste.db` from 0.1 becomes the `default` profile automatically
- The installed app includes LICENSE.txt and THIRD_PARTY_NOTICES.txt (Settings, About, Third-party notices)

## [0.1.0]

Command-line version: MyAnimeList and Last.fm sync into SQLite, with reports as CSV.
