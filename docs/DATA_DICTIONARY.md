# Data Dictionary

Every table and view in a profile database (`data/profiles/<profile_id>.db` from source, `%LOCALAPPDATA%\taste-engine\profiles\` in the packaged app). Each profile has its own file with the same schema. The DDL lives in `taste/sql/schema.sql` and `taste/sql/views.sql`.

Conventions used throughout:

- **Timestamps** are UTC text in the form `YYYY-MM-DD HH:MM:SS`.
- **Dates** are text `YYYY-MM-DD`. MAL sometimes gives partial dates (`YYYY` or `YYYY-MM`), and those are kept as sent.
- **Booleans** are INTEGER 0 or 1.
- **`source`** is a code from `core_sources` (`mal`, `lastfm`, `deezer`, `hardcover`, `tmdb`).
- Columns inside unique keys use `''` for "empty" instead of NULL, so the keys behave the same in SQLite and SQL Server.

Table prefixes: `sync_` bookkeeping, `raw_` API pages as fetched, `stg_` per-source staging, `core_` source-agnostic model, `rec_` saved recommendations, `rpt_` report views.

Posters and album covers aren't stored in the database. Only their URLs are (`core_item_images`); the pictures themselves are cached as files in `<data folder>/cache/images`, capped at 100 MB unless I choose 300 MB or 1 GB in Settings, Advanced.

Recaps (the Rev page's cards) are image files, not database rows: `<data folder>/recaps/<profile>/<period>/` holds `01-cover.png`, `02-music.png`, and so on, plus `recap.json` with the numbers behind them. `recap_runs` (below) only remembers which were made.

Window preferences shared by every profile (whether the sidebar is collapsed, Simple or Advanced settings, whether Reports shows plays per week, month, or year, and where the weekly backups go: `backup_folder`, empty or missing for the default, and `backup_folder_chosen`, true once the person has answered, the default included) live in `<data folder>/ui_state.json`, not in any database. A missing or unreadable file means the defaults.

`for_you_mix_filter` in that file is a mapping from profile ID to `all`, `anime`, `film`,
`tv`, or `book`. It remembers each viewer's Across media filter without changing saved
recommendation rows or profile settings. Missing or invalid values, including the former
`music` value, use `all`.

Weekly automatic backups are files, not rows: `<backup folder>/<profile_id>/backup-<UTC YYYYMMDD-HHMMSS>.tasteprofile` (the backup folder is `<data folder>/backups` unless the person chose another one, which is one folder for every profile and never inside the data folder; a chosen folder's path is also written on one line to `<data folder>/backup_folder.txt` so the uninstaller can name it), the same archive as a hand-made backup (see Portable profile backups). The newest few per profile are kept (`backup_keep`, four unless changed), and the app is never given a key to put in one. The `auto_backup` setting turns them off and `backup_every` says how old the newest may get; whether one is due comes from the newest file's stamp, so no table holds it. The uninstaller's "Also delete my backups" runs `taste-engine --delete-backups <folder>`, which removes only these files (and a half-written one), then emptied subfolders, then the folder if empty.

A profile's own picture, when one is chosen, is `<profile_id>.picture.png` beside its database in the profiles folder: a 256 px square cut from the middle of the chosen image. It's not in the database, and it's deleted with the profile.

---

## Bookkeeping

### `sync_runs`
One row per sync attempt.

| Column | Type | Description |
|---|---|---|
| sync_run_id | INTEGER PK | Surrogate key. |
| source | TEXT | Which source was synced: `mal`, `lastfm`, or `deezer` (artist photo lookups, always mode `enrich`). |
| mode | TEXT | `full` (whole history or whole list), `incremental` (Last.fm, new window only), `resume` (Last.fm, finishing an interrupted window first), or `enrich` (fetching details for recommendations; not shown as a sync in the app). |
| started_at | TEXT | When the run started (UTC). |
| ended_at | TEXT | When it finished. NULL while running. |
| status | TEXT | `running`, `success`, or `failed`. A run left `running` by a killed process is marked `failed` with the message "interrupted" the next time that source syncs. |
| pages_fetched | INTEGER | API pages successfully fetched and stored. |
| rows_fetched | INTEGER | Items in those pages (MAL list entries or completed scrobbles; now-playing tracks aren't counted). |
| rows_inserted | INTEGER | New staging rows. |
| rows_updated | INTEGER | Staging rows that changed (MAL list edits). Always 0 for Last.fm, since a scrobble never changes. |
| error_message | TEXT | Why the run failed. API keys and client IDs are scrubbed out. |

### `sync_lastfm_windows`
The Last.fm resume ledger. Each sync fetches a fixed time window `[from_unix, to_unix)` newest first and records how far it got.

| Column | Type | Description |
|---|---|---|
| window_id | INTEGER PK | Surrogate key. |
| opened_by_run_id | INTEGER FK sync_runs | The run that created the window. |
| from_unix | INTEGER | Inclusive lower bound (Unix seconds). 0 means the start of history. Incremental windows start 14 days before the previous window's end, to catch late scrobbles. |
| to_unix | INTEGER | Exclusive upper bound, fixed when the window opens, so new scrobbles can't shift the pages mid-run. |
| cursor_unix | INTEGER | Oldest scrobble committed so far in this window. A resumed run requests `to = cursor_unix + 1`. |
| status | TEXT | `open` (unfinished, the next run resumes it), `complete`, or `superseded` (left open by another Last.fm account, never resumed). |
| completed_at | TEXT | When the last page was committed. |
| username | TEXT | The Last.fm account the window read, in lowercase. Each account has its own windows, so a new username reads its own history from the start. |

---

## Raw

### `raw_api_pages`
Every successful API response page, unchanged. Identical repeats aren't stored twice, Last.fm pages with nothing new aren't kept, and pages older than `raw_retention_days` (default 180) are pruned after each sync unless staging points to them or they're the latest copy of their request. This makes re-processing possible without calling the APIs again. Indexed by request (source, endpoint, request_params), and each staging table's raw page column is indexed, so saving and pruning pages are lookups rather than scans.

| Column | Type | Description |
|---|---|---|
| raw_page_id | INTEGER PK | Surrogate key. |
| sync_run_id | INTEGER FK sync_runs | The run that fetched it. |
| source | TEXT | Source code. |
| endpoint | TEXT | `/users/{username}/animelist` or `/anime/{id}` (details) for MAL. `user.getrecenttracks`, `artist.getsimilar`, `artist.gettoptags`, or `artist.gettopalbums` for Last.fm. `search/artist` for Deezer. |
| request_params | TEXT | JSON of the query parameters, with `api_key` and other secrets removed. The MAL client ID is a header, so it's never here. |
| page_number | INTEGER | Page number within the run (MAL) or window fetch (Last.fm), starting at 1. |
| http_status | INTEGER | HTTP status of the response. |
| fetched_at | TEXT | When it was fetched (UTC). |
| payload | TEXT | The full JSON body. |

---

## Staging: MyAnimeList

### `stg_mal_anime`
One row per anime that has appeared on my list or was fetched as a recommendation candidate. These fields describe the show itself, not my opinion of it.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK | MAL's anime ID. |
| title | TEXT | Main title as MAL lists it (usually romaji). |
| title_en | TEXT | English title. NULL when MAL has none. |
| title_ja | TEXT | Japanese title. NULL when MAL has none. |
| synonyms_json | TEXT | JSON array of other titles. |
| media_type | TEXT | `tv`, `movie`, `ona`, `ova`, `special`, `tv_special`, `music`, `pv`. |
| num_episodes | INTEGER | Episode count. NULL when unknown (MAL sends 0, usually for shows still airing). |
| start_season_year | INTEGER | Year of the premiere season. |
| start_season | TEXT | `winter`, `spring`, `summer`, `fall`. |
| airing_status | TEXT | MAL `status`, for example `finished_airing` or `currently_airing`. |
| broadcast_day | TEXT | MAL `broadcast.day_of_the_week`, a weekday such as `saturday`. Added through `ADDED_COLUMNS` for existing profiles. NULL when absent. |
| broadcast_time | TEXT | MAL `broadcast.start_time` as `HH:MM` in Asia/Tokyo. A recurring Japan-time slot, not a UTC timestamp. Added through `ADDED_COLUMNS`; NULL when absent. |
| start_date | TEXT | Air start date, possibly partial. |
| end_date | TEXT | Air end date, possibly partial. |
| content_rating | TEXT | MAL `rating`, for example `pg_13`. |
| source_material | TEXT | MAL `source`, for example `manga` or `original`. |
| avg_episode_seconds | INTEGER | Average episode length in seconds. |
| community_mean | REAL | MAL community mean score (1 to 10). NULL when MAL has too few ratings. |
| num_scoring_users | INTEGER | How many MAL users scored it. |
| main_picture_url | TEXT | Poster URL on MAL's image server (`main_picture.medium`). Kept when a later response leaves it out. |
| nsfw_rating | TEXT | MAL's `nsfw` value: `white` (safe), `gray`, or `black` (adult). Recommendations leave out `black` shows unless the profile includes NSFW anime. |
| last_raw_page_id | INTEGER FK raw_api_pages | The raw page this row was last loaded from. |
| loaded_at | TEXT | When this row was last written. |
| num_list_users, popularity_rank, score_rank | INTEGER | How many MAL users list it, and its place in MAL's popularity and score rankings. Kept when a later response leaves them out. |
| synopsis | TEXT | MAL's synopsis, from a details fetch (the list doesn't send it). Shown on For You. |

A list sync requests `broadcast` along with the anime fields and keeps the original response in `raw_api_pages`. A later absent or empty broadcast clears these fields. `taste/airing.py` uses the two fields only for non-removed Watching entries whose `airing_status` is `currently_airing`, converting the next weekly slot to the profile's time zone with daylight saving rules. It sorts by the actual instant, then title and MAL id; unknown or invalid slots sort last. Episode progress is `num_episodes_watched + 1`, not an inferred broadcast episode. Hidden adult shows are removed with `activity.hidden_items()` before a title or poster reaches the card.

The new Dashboard card is enabled once when a profile gains the broadcast columns, preserving its other card choices. Later opens respect turning the card off. Clock and time-zone changes only recompute the display; they do not need another MAL request.

### `stg_mal_anime_genres`
Genres per anime. MAL mixes true genres, themes (Isekai), and demographics (Shounen) in one list and doesn't label which is which.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK, FK | The anime. |
| genre_id | INTEGER PK | MAL genre ID. |
| genre_name | TEXT | Genre name. |

### `stg_mal_anime_studios`
Studios per anime.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK, FK | The anime. |
| studio_id | INTEGER PK | MAL studio ID. |
| studio_name | TEXT | Studio name. |

### `stg_mal_list_entries`
My list status for each anime. This is my side: what I scored, how far I got, and so on.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK, FK | The anime. |
| status | TEXT | `watching`, `completed`, `on_hold`, `dropped`, `plan_to_watch`. |
| score | INTEGER | My score, 1 to 10. **NULL means not scored** (MAL sends 0). |
| num_episodes_watched | INTEGER | Episodes watched. |
| is_rewatching | INTEGER | 1 if I'm currently rewatching. |
| num_times_rewatched | INTEGER | Completed rewatches. |
| priority | INTEGER | MAL priority (0 low, 1 medium, 2 high). |
| rewatch_value | INTEGER | MAL rewatch value (0 to 5). |
| tags_json | TEXT | JSON array of my MAL tags. |
| comments | TEXT | My MAL comments. |
| start_date | TEXT | Date I started, as I entered it. NULL if I didn't. |
| finish_date | TEXT | Date I finished, as I entered it. NULL if I didn't. |
| mal_updated_at | TEXT | Last time I edited the entry on MAL (UTC). |
| first_seen_at | TEXT | First time a sync saw this entry. |
| last_seen_run_id | INTEGER FK sync_runs | The last sync that saw it. |
| removed_at | TEXT | Set when a complete sync no longer finds the entry (I removed it from my list). Cleared if it comes back. |
| last_raw_page_id | INTEGER FK raw_api_pages | The raw page this row was last loaded from. |

---

## Staging: Last.fm

### `stg_lastfm_scrobbles`
One row per completed scrobble. **Desktop listening only.**

| Column | Type | Description |
|---|---|---|
| scrobble_id | INTEGER PK | Surrogate key. |
| played_at_unix | INTEGER | When the track was played, Unix seconds (Last.fm `date.uts`). |
| played_at_utc | TEXT | Same moment as UTC text. |
| artist_name | TEXT | Artist credit as scrobbled. |
| artist_mbid | TEXT | MusicBrainz artist ID, `''` if empty (common). |
| track_name | TEXT | Track title as scrobbled. |
| track_mbid | TEXT | MusicBrainz recording ID, `''` if empty. |
| album_name | TEXT | Album title, `''` if none. |
| album_mbid | TEXT | MusicBrainz release ID, `''` if empty. |
| track_url | TEXT | Last.fm page for the track. |
| image_url | TEXT | Album cover URL from the scrobble (the 300 px `extralarge` size when Last.fm sent one). NULL when there's none or it's Last.fm's blank placeholder. Older rows were filled in from the raw pages, without new API calls. |
| raw_page_id | INTEGER FK raw_api_pages | The raw page it came from. |
| loaded_at | TEXT | When it was inserted. |

Unique on `(played_at_unix, artist_name, track_name)`. That's the dedupe key, since MBIDs are often empty.

---

## Staging: enrichment

Extra details fetched for recommendations and art, cached and refreshed about every 30 days. Last.fm artist keys are the lowercased artist name, the same as `lastfm_artist_key` in `core_creator_external_ids`.

A details sheet also fills in what is missing when it opens (a show's synopsis, a book's description, an artist's or track's text), with the same requests and the same cache rows, so each is fetched once; one with no text is recorded as a miss and asked again after 30 days.

### `stg_mal_anime_details`
Which anime have had their MAL details fetched (`/anime/{id}`), and when. The details themselves land in `stg_mal_anime` and the two tables below.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK | The anime. |
| fetched_at | TEXT | When the details were last fetched (UTC). |
| raw_page_id | INTEGER FK raw_api_pages | The raw response. |
| fields_version | INTEGER | Which set of detail fields the fetch asked for (2 added the synopsis and popularity). A suggested show fetched with an older set is fetched once more. |
| unavailable_at | TEXT | When MAL last answered 404 for the show (UTC), or NULL. A show that is gone from MAL is not suggested. A later successful fetch clears it. |

### `stg_mal_anime_recommendations`
MAL's "users who liked this also recommend" list for a show.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK | The show the recommendation is from. |
| recommended_id | INTEGER PK | The recommended show. |
| recommended_title | TEXT | Its title as MAL sent it. |
| num_recommendations | INTEGER | How many MAL users made this recommendation. |

### `stg_mal_related_anime`
Sequels, prequels, side stories, and other relations.

| Column | Type | Description |
|---|---|---|
| mal_anime_id | INTEGER PK | The show. |
| related_id | INTEGER PK | The related show. |
| related_title | TEXT | Its title as MAL sent it. |
| relation_type | TEXT | MAL's relation, for example `sequel`, `prequel`, `side_story`, `summary`. `other` when MAL sends none. |

Indexed on `related_id` too, because hiding a season follows links from either side.

### `stg_lastfm_artist_info`
Who a suggested artist is (`artist.getinfo`), for the For You panel. Cached 30 days; a row with every field NULL is a miss.

| Column | Type | Description |
|---|---|---|
| artist_key | TEXT PK | The artist. |
| bio | TEXT | The bio's summary as plain text: Last.fm's "Read more" link and other markup removed. |
| listeners, playcount | INTEGER | Last.fm's counts for the artist. |
| raw_page_id | INTEGER FK raw_api_pages | Not set yet (the response is stored raw under the run). |
| fetched_at | TEXT | When it was looked up (UTC). |

### `stg_lastfm_artist_fetches`
When each Last.fm artist method was last called for an artist, so refreshes only fetch what's stale.

| Column | Type | Description |
|---|---|---|
| artist_key | TEXT PK | The artist. |
| method | TEXT PK | `artist.getsimilar` or `artist.gettoptags`. |
| fetched_at | TEXT | When it was last fetched (UTC). |

### `stg_lastfm_similar_artists`
Last.fm's similar artists for each artist I play a lot.

| Column | Type | Description |
|---|---|---|
| artist_key | TEXT PK | The artist I play. |
| similar_key | TEXT PK | The similar artist. |
| similar_name | TEXT | Its name as Last.fm sent it. |
| similar_mbid | TEXT | MusicBrainz artist ID, `''` if empty. |
| match | REAL | Last.fm's similarity, 0 to 1. |

### `stg_lastfm_artist_tags`
Last.fm's top tags for an artist.

| Column | Type | Description |
|---|---|---|
| artist_key | TEXT PK | The artist. |
| tag | TEXT PK | Tag name, as Last.fm sent it. |
| tag_count | INTEGER | Last.fm's relative weight for the tag (0 to 100). |

### `stg_lastfm_artist_top_album`
The top album of a suggested artist I've never played, fetched only so the suggestion has a cover. Last.fm has no artist photos (it returns the same placeholder for every artist), so an artist's picture is an album cover, or a Deezer photo (below) when there's no cover.

| Column | Type | Description |
|---|---|---|
| artist_key | TEXT PK | The artist. |
| album_name | TEXT | The album's title. |
| image_url | TEXT | Cover URL. NULL when Last.fm has none. |
| fetched_at | TEXT | When it was fetched (UTC). |

### `stg_deezer_artists`
Deezer's artist search, used only for photos of suggested artists. Every suggested artist is looked up and cached for 30 days, misses included, so a miss isn't asked again on every refresh. The photo is the picture when Last.fm has no cover, and otherwise a backup the card switches to when the cover can't be downloaded.

| Column | Type | Description |
|---|---|---|
| artist_key | TEXT PK | The artist, keyed like the Last.fm tables. |
| deezer_id | INTEGER | Deezer's artist ID. NULL when there was no match. |
| name | TEXT | The name Deezer matched. Only an exact (case-insensitive) match counts, so a wrong photo is never used. `''` when there was no match. |
| picture_url | TEXT | Photo URL. NULL when there was no exact match, or Deezer only had its blank placeholder. |
| fetched_at | TEXT | When it was looked up (UTC). |

### `stg_lastfm_track_info`
Track lengths from Last.fm `track.getinfo`, for "about how many hours" on the Dashboard, Reports, and recaps. Scrobbles carry no length. After each Last.fm sync, up to 300 tracks played in the periods whose recaps can still change are looked up, most played first. A length doesn't change, so rows are kept for good, misses too.

| Column | Type | Description |
|---|---|---|
| track_key | TEXT PK | The track's `lastfm_track_key` (artist and title, lowercased). |
| artist_name | TEXT | As scrobbled. |
| track_name | TEXT | As scrobbled. |
| duration_ms | INTEGER | Length in milliseconds. NULL when Last.fm has none (it sends 0) or doesn't know the track. |
| fetched_at | TEXT | When it was looked up (UTC). |
| wiki | TEXT | Last.fm's short description of the track as plain text, looked up when the track's details sheet opens. NULL when Last.fm has none. |
| wiki_checked_at | TEXT | When the description was asked for (UTC). NULL: never asked. A track with no description is asked again after 30 days. |

---

## Staging: Hardcover

My library from Hardcover's GraphQL API, read with the tokens from signing in (OAuth with PKCE, read-only scopes). Each sync is one `sync_runs` row with mode `full`; `me` gives my user id, then `user_books` comes 100 to a page, each page one raw page (endpoint `graphql:Library`, request parameters holding only the offset and limit). Tokens are never stored in the database. Profiles from before Hardcover had books from a Goodreads export with Open Library covers; those rows and tables are removed once, the first time the app opens the profile, since Hardcover holds the same history.

### `stg_hardcover_user_books`
One row per book in my library.

| Column | Type | Meaning |
|---|---|---|
| user_book_id | INTEGER PK | Hardcover's id for this book in my library. |
| book_id | INTEGER | The book (`stg_hardcover_books`). |
| status_id | INTEGER | 1 want to read, 2 reading, 3 read, 4 paused, 5 did not finish, 6 ignored. |
| rating | REAL | My stars, 0.5 to 5 in halves. NULL when not rated (Hardcover sends 0 or null). |
| date_added, first_started_date, first_read_date, last_read_date | TEXT | Days (`YYYY-MM-DD`) as Hardcover keeps them. |
| read_count | INTEGER | Hardcover's count of finished reads. |
| owned | INTEGER | 1 when I own a copy. |
| edition_id, reading_format_id, edition_pages, edition_seconds | INTEGER | The edition I picked: format 1 physical, 2 audio, 3 both, 4 ebook; its pages and audio length. NULL when no edition is picked. |
| first_seen_at, last_seen_run_id, removed_at, last_raw_page_id | | Bookkeeping, as for MAL list entries. `removed_at` is set when a sync no longer sees the book. |

### `stg_hardcover_reads`
One row per read-through (Hardcover's `user_book_reads`).

| Column | Type | Meaning |
|---|---|---|
| read_id | INTEGER PK | Hardcover's id. |
| user_book_id | INTEGER | The book in my library. |
| started_at, finished_at | TEXT | Days I started and finished; NULL when not entered. |
| edition_id | INTEGER | The edition of that read, when picked. |
| first_seen_at, last_seen_run_id, removed_at, last_raw_page_id | | Bookkeeping. |

### `stg_hardcover_books`
The book itself, refreshed on every sync.

| Column | Type | Meaning |
|---|---|---|
| book_id | INTEGER PK | Hardcover's book id. |
| title, subtitle, slug | TEXT | As on Hardcover. |
| pages, audio_seconds, release_year | INTEGER | The book's usual length and first year. |
| rating, ratings_count | REAL, INTEGER | The Hardcover average (0 to 5) and how many rated it. |
| literary_type_id | INTEGER | 1 fiction, 2 nonfiction, NULL when not set. |
| image_url | TEXT | The cover. |
| authors_json | TEXT | `[{"id", "name"}]` for contributions credited as author, in order (illustrators and translators left out). |
| genres_json, moods_json | TEXT | The top five genre and mood tags readers gave the book, most tagged first. |
| last_raw_page_id, updated_at | | Bookkeeping. |
| similar_json | TEXT | For books in my library: the first 20 of Hardcover's similar books (ids), most similar first. The book suggestion candidates. |
| description | TEXT | From a details lookup (`graphql:Books`, mode `enrich`): the book's description as plain text. |
| users_count, users_read_count | INTEGER | How many Hardcover readers have it, and have read it. |
| details_at | TEXT | When the details lookup last ran (UTC); refreshed after 30 days. Suggestions also include books only known from these lookups, not in my library. |
| unavailable_at | TEXT | When a details lookup last asked for the book and Hardcover did not send it back (UTC), or NULL. Such a book is not suggested. A later lookup that finds it clears it. |

## Staging: TMDB

Films and TV come from my TMDB account: ratings (0.5 to 10, in halves), watchlist, and favorites, read whole on every sync (mode `full`), plus details for each title (mode `enrich` when fetched for suggestions). TMDB keeps when I rated something, not when I watched it, so nothing here says "watched". The account token comes from approving the app on themoviedb.org and is kept in the credential store, never in the database.

### `stg_tmdb_account_ratings`

| Column | Type | Description |
|---|---|---|
| media_type | TEXT PK | `movie` or `tv`. |
| tmdb_id | INTEGER PK | TMDB's ID. |
| season, episode | INTEGER PK | `0` for a film or a show (no NULLs in the key). Episode ratings aren't read yet. |
| title | TEXT | As listed. |
| rating | REAL | My rating, 0.5 to 10. |
| rated_at | TEXT | When I first rated it (UTC). Becomes a `rated` event. Changing the rating later keeps this date (the earliest of TMDB's date, the stored one, and `first_seen_at`), since a new score isn't a new watch. |
| first_seen_at, last_seen_run_id, removed_at, last_raw_page_id | | As in the other staging tables: a full read that no longer has a rating sets `removed_at`. |

### `stg_tmdb_account_lists`
Watchlist and favorites membership. Key: `(media_type, tmdb_id, list_name)`, where `list_name` is `watchlist` or `favorites`. Columns: title, last_seen_run_id, removed_at.

### `stg_tmdb_movies`, `stg_tmdb_tv`
Details per title: title (name), original title, release or first air date, runtime (episode run time for TV), the TMDB average and vote count, poster path, genres (`genres_json`), directors (`directors_json`, films) or creators (`creators_json`, TV), seasons and episodes and networks (TV), `raw_page_id`, and `fetched_at` (`''` while only a list entry is known; refreshed after 30 days). Both keep TMDB's `overview`; films also keep `popularity`. Older details get those fields back from the stored raw response without another request. TV's `overview` is added through `ADDED_COLUMNS` when an existing profile opens. TV also keeps `original_language` and `origin_country_json` (a JSON list of country codes), `''` and `'[]'` when TMDB has none; TV suggestions use them to leave out anime (Animation from Japan, by language or origin). A profile from before they existed gets them from the stored raw responses once, when it opens. Film suggestions also leave out anime, using Animation plus the saved Japanese original language because film details have no origin country here. This changes suggestions only; rated anime films remain in staging, core ratings, the film model, and the Films and TV report.

| Column on both detail tables | Type | Description |
|---|---|---|
| keywords_json | TEXT | JSON array of TMDB keyword names. NULL means keywords were never asked for (a row from before they were read), so the next sync asks; `'[]'` means TMDB returned none, or answered without keyword data. An answer without keyword data keeps keywords already stored. Added to existing profiles through `db.ADDED_COLUMNS`. |

Keywords append to the existing detail request: `credits,keywords` for films and `keywords`
for TV. Film names come from `keywords.keywords`, TV names from `keywords.results`. Names
are treated as untrusted data: only non-empty strings survive, trimmed, casefold-deduplicated,
and capped at 64 per title. A detail row
with NULL keywords is fetched again even when its ordinary detail age is current. This
refreshes account titles on the next sync and candidate titles during recommendation
refresh, so the first sync after updating takes longer. Core stores these names as
`core_tags.tag_kind = 'keyword'`. Rating models and theme transfer continue to read only
genre, theme, and mood tags; keywords are used only for cross-media similarity.

### `stg_tmdb_movie_recommendations`
TMDB's recommendations for films I rated above my own average: the film suggestion candidates. Key `(tmdb_id, recommended_id)`, plus recommended_title and position (0 is TMDB's first). `stg_tmdb_fetches` records when each list was fetched, so it's asked again only after 30 days.

### `stg_tmdb_tv_recommendations`
TV suggestions from `/3/tv/{id}/recommendations`, for shows I rated above my own TV average. The key is `(tmdb_id, recommended_id)`. `recommended_title` and `position` (starting at 0) have the same meaning as in the film table. `source` is `tmdb`, and `raw_page_id` links the row to the response kept in `raw_api_pages`. It is written in the INSERT, registered in `taste/raw.py` `REFERENCES`, and indexed by `ix_stg_tmdb_tv_recommendations_raw (raw_page_id)`. Pruning and discard keep pages still referenced here, including superseded responses. Refreshing replaces a seed's list idempotently; details are fetched for the strongest 120 candidates per medium. Recommendation responses use page 1, as film picks already do.

### `stg_tmdb_fetches`
Key `(tmdb_id, method)`, plus `fetched_at` as UTC text. Film recommendation lists use method `recommendations`, TV lists use `tv_recommendations`, so the same numeric id in both media cannot share a cache entry. Both expire after 30 days. Missing details use `gone_movie` or `gone_tv` to avoid repeatedly asking for titles that returned 404.

TV suggestion runs use `rec_runs.kind = 'tv'`. Their saved items and dismissals use kind `tv` too, separately from films. Community scores remain in `core_community_ratings`, account ratings in `core_ratings`, and watchlist membership in `core_curation`.

---

## Core

### `core_sources`
Reference list of data sources, seeded by `schema.sql`.

| Column | Type | Description |
|---|---|---|
| source | TEXT PK | Source code. |
| display_name | TEXT | Human-readable name. |
| default_capture_scope | TEXT | How complete this source's data is. MAL: `self_reported`. Last.fm: copied from the profile's `lastfm_capture_scope` setting (`desktop_only`, `mobile_only`, `all_devices`, `unknown`). Deezer: `not_applicable`, since it supplies photos, not taste data. |
| scope_note | TEXT | A plain-English caveat. The Last.fm note comes from the profile's `lastfm_scope_note` setting (or a standard note for the scope) and is copied into every Last.fm report as `data_scope`. |

### `core_items`
One row per piece of media, whatever the type. Anime that only appear as recommendation candidates get a row too, so they can carry a poster and similarity links.

| Column | Type | Description |
|---|---|---|
| item_id | INTEGER PK | Surrogate key. |
| media_type | TEXT | `anime`, `track`, `album`. Later `book`, `film`. |
| title | TEXT | Display title. For Last.fm items, it's the spelling from the oldest scrobble. |
| title_alt | TEXT | Alternate title, for example the English title of an anime. |
| release_year | INTEGER | MAL start season year (or air start year). NULL for Last.fm items. |
| source | TEXT | The source that created the item. |
| created_at | TEXT | When it was created. |
| updated_at | TEXT | When its descriptive fields last changed. |

### `core_item_external_ids`
Maps items to their IDs in each source. Entity resolution will plug in here later: matching means pointing another source's ID at an existing `item_id`.

| Column | Type | Description |
|---|---|---|
| source | TEXT PK | Source of the ID. |
| id_type | TEXT PK | `mal_anime_id`, `lastfm_track_key`, `lastfm_album_key`, `musicbrainz_recording`, `musicbrainz_release`. |
| external_id | TEXT PK | The ID value. Last.fm keys are lowercased `artist` + separator + `track` (or `album`), because MBIDs are often empty. |
| item_id | INTEGER FK core_items | The item. |
| match_method | TEXT | `source_native` in Phase 1. Later `exact`, `manual`, `fuzzy`. |
| match_confidence | REAL | NULL for `source_native`. |

### `core_item_links`
Relations between items.

| Column | Type | Description |
|---|---|---|
| parent_item_id | INTEGER PK, FK | For `appears_on`, the album. |
| child_item_id | INTEGER PK, FK | For `appears_on`, the track. |
| link_type | TEXT PK | `appears_on` in Phase 1. |
| source | TEXT | Source of the link. |

### `core_item_images`
Picture URLs for items. The pictures are downloaded when first shown and cached as files, only from MAL's and Last.fm's image servers.

| Column | Type | Description |
|---|---|---|
| item_id | INTEGER PK, FK | The item. |
| source | TEXT PK | Where the URL came from. |
| kind | TEXT PK | `poster` (MAL anime) or `cover` (Last.fm album, the newest cover seen on a scrobble). |
| url | TEXT | The image URL. |

### `core_item_similarity`
Links between items that a source considers alike. Only MAL fills it so far: Last.fm's similar artists are creators, not items, and stay in `stg_lastfm_similar_artists`.

| Column | Type | Description |
|---|---|---|
| item_id | INTEGER PK, FK | The item the link is from. |
| similar_item_id | INTEGER PK, FK | The item it points to. |
| source | TEXT PK | Who says they're alike. |
| kind | TEXT PK | `user_recommended` (MAL user recommendations) or `related_<relation>`, for example `related_sequel`. |
| score | REAL | For `user_recommended`, the number of users who recommended it. 1.0 for related shows. |

Rewritten for a show each time its details are fetched.

### `core_creators`
Artists, studios, and later authors and directors.

| Column | Type | Description |
|---|---|---|
| creator_id | INTEGER PK | Surrogate key. |
| name | TEXT | Display name (for Last.fm, the spelling from the oldest scrobble). |
| source | TEXT | Source that created it. |
| created_at | TEXT | When it was created. |

### `core_creator_external_ids`
Same idea as the item version.

| Column | Type | Description |
|---|---|---|
| source | TEXT PK | Source of the ID. |
| id_type | TEXT PK | `mal_studio_id`, `lastfm_artist_key` (lowercased name), `musicbrainz_artist`. |
| external_id | TEXT PK | The ID value. |
| creator_id | INTEGER FK core_creators | The creator. |
| match_method | TEXT | `source_native` in Phase 1. |
| match_confidence | REAL | NULL for `source_native`. |

### `core_item_creators`
Which creators made which items, and in what role. The role is on the link, because one person can be an author on one item and a director on another.

| Column | Type | Description |
|---|---|---|
| item_id | INTEGER PK, FK | The item. |
| creator_id | INTEGER PK, FK | The creator. |
| role | TEXT PK | `studio` (MAL) or `artist` (Last.fm). Later `author`, `director`. |
| source | TEXT | Source of the link. |

### `core_tags`
Tag vocabulary.

| Column | Type | Description |
|---|---|---|
| tag_id | INTEGER PK | Surrogate key. |
| name | TEXT | Tag name. |
| tag_kind | TEXT | Tag category, including `genre`, `theme`, `mood`, and TMDB `keyword`. Unique together with `name`. |

### `core_item_tags`
Tags on items.

| Column | Type | Description |
|---|---|---|
| item_id | INTEGER PK, FK | The item. |
| tag_id | INTEGER PK, FK | The tag. |
| source | TEXT PK | Who applied the tag. |
| weight | REAL | NULL for MAL genres. Reserved for weighted tags like Last.fm tag counts. |

### `core_ratings`
**What I thought.** My current score for an item in each source. Unscored items have no row.

| Column | Type | Description |
|---|---|---|
| rating_id | INTEGER PK | Surrogate key. |
| item_id | INTEGER FK | The item. |
| source | TEXT | Where the rating came from. Unique together with `item_id`. |
| raw_score | REAL | The score as given (MAL 1 to 10). |
| scale_min | REAL | Bottom of the source's scale (MAL 1). |
| scale_max | REAL | Top of the source's scale (MAL 10). |
| normalized_score | REAL | `(raw_score - scale_min) / (scale_max - scale_min)`, so the bottom of any scale is 0.0 and the top is 1.0. |
| source_updated_at | TEXT | MAL `updated_at`. MAL doesn't record when the score itself changed. |

### `core_community_ratings`
**What everyone else thought.** Kept separate from my ratings so the two never mix.

| Column | Type | Description |
|---|---|---|
| item_id | INTEGER PK, FK | The item. |
| source | TEXT PK | Where the mean came from. |
| mean_score | REAL | Community mean on the source's scale. |
| scale_min | REAL | Bottom of the scale. |
| scale_max | REAL | Top of the scale. |
| normalized_mean | REAL | Same formula as `normalized_score`. |
| num_raters | INTEGER | Number of people who rated it. |
| observed_at | TEXT | When this value was fetched. The mean drifts over time, and only the latest value is kept. |

### `core_behavior_events`
**What I actually did.** Plays and watches with times.

| Column | Type | Description |
|---|---|---|
| event_id | INTEGER PK | Surrogate key. |
| item_id | INTEGER FK | The track or anime. |
| source | TEXT | Source of the event. |
| event_type | TEXT | `play` (Last.fm), `watch_started`, `watch_finished`, `episode_watched` (MAL), `read_finished` (Hardcover), `rated` (TMDB). |
| occurred_at_utc | TEXT | When it happened. For day, month, or year precision, it's the calendar date I entered with time `00:00:00`, and that date has no time zone. |
| occurred_at_unix | INTEGER | Unix seconds when the exact moment is known. NULL for date-only events. |
| time_precision | TEXT | `second`, `day`, `month`, or `year`. |
| time_basis | TEXT | Where the time came from: `source_timestamp` (Last.fm scrobble time), `user_entered` (a date I typed on MAL or Hardcover), `fallback_list_updated_at` (see below), `observed_list_updated_at` (episodes, see below), or `rating_created_at` (TMDB). |
| capture_scope | TEXT | Last.fm: the profile's capture scope at the time the play was synced. Changing the setting later doesn't relabel old plays. MAL: `self_reported`. |
| source_event_key | TEXT | Dedupe key, unique per source. Last.fm: `uts\|artist\|track`. MAL: `{anime_id}:started`, `{anime_id}:finished`, or `{anime_id}:ep:{w or r1, r2, ...}:{episode}`. Hardcover: `{user_book_id}:read:{read_id}` per read-through, or `{user_book_id}:read` for a book marked read with only a last read date. TMDB: `{movie or tv}:{id}:rated`. |

**About `fallback_list_updated_at`:** when a completed MAL entry has no finish date, its `watch_finished` event uses the entry's last edit at the sync that first sees it completed, and keeps that time through later edits: a score change is not a new watch. That's an upper bound, not the real finish date. Most of these stand-in dates land on one bulk-edit day, so for timelines, filter to `user_entered` or treat fallbacks as "finished on or before." Fallbacks are never skipped. Start dates have no fallback. Monthly recaps and "this month" numbers count a fallback only when that edit happened after the profile's first MAL sync (seen close to when it happened); all-time numbers count every one.

**About episodes:** MAL keeps only how many episodes I've watched, not when. When a sync sees the count go up, it records one `episode_watched` event per new episode, dated at the entry's last edit (an upper bound). A first sync records none. Periods before this tracking count a finished show's episodes in the month it finished.

### `core_curation`
**What I chose to save or list.**

| Column | Type | Description |
|---|---|---|
| curation_id | INTEGER PK | Surrogate key. |
| item_id | INTEGER FK | The item. |
| source | TEXT | Source. |
| curation_type | TEXT | `list_status` (MAL and Hardcover), `owned` (Hardcover, when I own a copy), `watchlist` and `favorite` (TMDB). |
| list_name | TEXT | `''` (no source uses named lists yet). |
| value | TEXT | For `list_status`: `watching`, `completed`, `on_hold`, `dropped`, `plan_to_watch` (MAL), or `want_to_read`, `reading`, `read`, `paused`, `did_not_finish`, `ignored` (Hardcover). |
| progress | INTEGER | Episodes watched, or pages for a book I've read. |
| progress_total | INTEGER | Total episodes. NULL if unknown. |
| is_repeat | INTEGER | 1 if currently rewatching. |
| repeat_count | INTEGER | Number of completed rewatches. |
| source_updated_at | TEXT | When the entry was last edited at the source. |

Unique on `(source, item_id, curation_type, list_name)`.

### `core_event_local_times`
Event times converted to the profile's time zone by Python (`taste/local_time.py`, using `zoneinfo`, so daylight saving is handled). Rebuilt when the time zone setting changes. Only events with an exact time (`occurred_at_unix` not NULL) get a row.

| Column | Type | Description |
|---|---|---|
| event_id | INTEGER PK, FK | The event. Deleted with it (`ON DELETE CASCADE`). |
| occurred_at_unix | INTEGER | Copy of the event's time, used to spot events whose time changed. |
| tz_name | TEXT | IANA time zone used, for example `America/Phoenix`. |
| local_ts | TEXT | Local timestamp `YYYY-MM-DD HH:MM:SS`. |
| local_date | TEXT | Local date. |
| local_year | INTEGER | Local year. |
| local_month | TEXT | Local month `YYYY-MM`. |
| local_hour | INTEGER | Local hour, 0 to 23. |
| local_weekday_num | INTEGER | 0 = Sunday through 6 = Saturday. |

---

## Profile settings

### `app_settings`
One row per setting. Types, defaults, and validation live in `taste/settings.py`. API keys are never stored here.

| Column | Type | Description |
|---|---|---|
| setting_key | TEXT PK | Profile: `display_name`, `mal_username`, `lastfm_username`, `timezone`, `include_nsfw`. Last.fm: `lastfm_capture_scope`, `lastfm_scope_note`. Reports: `genre_min_sample`, `in_line_threshold`, `top_n_all_time`, `top_n_per_year`, `top_n_per_month`, `hot_takes_min_mal`, `hot_takes_min_hardcover`, `hot_takes_min_tmdb` (how many people must have rated a title on MAL, Hardcover, or TMDB before it counts in a page's Hot takes; 100, 20, and 100 by default; read from `core_community_ratings.num_raters`). Recommendations, set in For You's Tune panel since 5.1: `rec_count`, `rec_min_raters`, `rec_media_types`, `rec_include_plan_to_watch`, `rec_seed_artists`, `rec_model_anime`, `rec_model_film`, `rec_model_tv`, `rec_model_book` (`auto` by default), `rec_dismissal_signal` (on by default), `rec_recent_ratings` and `rec_theme_transfer` (`auto`, `on`, or `off`; `auto` by default), `mix_balance`, `film_prior_votes` (TMDB votes before an average is trusted; 1000 by default). Recaps: `recap_monthly`, `recap_yearly` (booleans, on by default: make each period's recap by itself). Syncing and storage: `lastfm_history` (`all`, `5`, `2`, or `1` years: where the first Last.fm sync starts; a longer span later adds one window reading the older plays), `lastfm_lookback_days`, `raw_retention_days`, `sync_on_launch` (`off`, `launch`, or `daily`), `sync_while_open` (`off`, `3h`, or `6h`: a timer in the open app starts Sync everything). Backups: `auto_backup` (boolean, on by default: the automatic backup), `backup_every` (`daily`, `weekly`, or `monthly`: 1, 7, or 30 days; `weekly` by default), `backup_keep` (`2`, `4`, `8`, or `12` newest kept per profile; `4` by default). Display: `clock_format`, `week_start`, `report_span`, `dashboard_cards` (comma-separated card names; `trend` is the Taste over time card). A stored value this version can't read (not a number, an unknown choice) is read as the setting's default. |
| setting_value | TEXT | The value as text (booleans are `1` / `0`, `rec_media_types` is a comma-separated list such as `tv,movie,ona,ova`). Views `CAST` the numeric ones. |
| updated_at | TEXT | When it was last changed (UTC). |

---

## Recommendations

Every recommendation run is saved with its settings, scores, and reasons, so a list can be explained later and compared with older runs. The For You page shows the newest run of each kind.

### `rec_runs`
One row per computed list. After each save, only the newest 20 runs of each kind are kept (older ones and their `rec_items` are deleted); a dismissal saved without a title is given its name first, so the Hidden picks list keeps it. Since 5.1 the newest run of each kind keeps its whole pool of picks in `rec_items` (see Tuning below); older runs keep only the cards they showed.

| Column | Type | Description |
|---|---|---|
| rec_run_id | INTEGER PK | Surrogate key. |
| kind | TEXT | `anime`, `film`, `tv`, `book`, `music_discover` (artists I've never played), `music_rediscover` (artists I played a lot who have gone quiet), or `everything` (the Across media list; older runs used the mixed-list shape). |
| created_at | TEXT | When it was computed (UTC). |
| params_json | TEXT | The recommendation settings used, as JSON. |
| metrics_json | TEXT | Accuracy and diagnostic numbers. Usual anime retains `model_overall_bias` (my usual difference from the MAL mean), `held_out` (scored shows hidden from the model), and average whole-score errors in `model`, `community` (MAL alone), and `overall` (MAL plus my usual difference). Non-Usual rated lists carry the `selected_model` object described under Rating models and the lab below. Since 5.1 every rated list also stores `check` and, when Auto chose its model, `auto`; `music_discover` stores its own `check` (see Tuning below). `{}` for `music_rediscover`. |

### `rec_model_calibrations`

One replaceable row per rated medium and model, at most sixteen rows per
profile. Keeping calibration separate from `rec_runs` lets model switches reuse an
unchanged check even after newer runs are saved. List recomputes and the startup model
comparison worker write this cache; the lab remains read-only.

| Column | Type | Description |
|---|---|---|
| medium | TEXT PK | `anime`, `film`, `tv`, or `book`. Never null. |
| model_name | TEXT PK | `usual`, `details`, `similar`, or `blend`. Never null; combined key with medium. |
| fingerprint | TEXT | SHA-256 of the model set version, medium, model name, rated rows (source id, personal score, crowd score), fitted rated metadata, and relevant similarity links between rated titles. Contains no titles or keys. |
| predictions_json | TEXT | `selected` and `usual` arrays of `[source_id, actual_score, held_out_prediction]`, in fold-major order, plus a cached `summary` and its `summary_fingerprint` checksum. Both prediction arrays use identical source-id-modulo-five folds with training-only fits. Empty arrays below twenty ratings. Books use doubled stars. |
| updated_at | TEXT | When this cache entry was replaced, as UTC text. |

The fingerprint includes genres and credited people, details-model features where used,
MAL recommendation votes between rated titles for Similar titles and Blend, and rated
Hardcover similar-book links for those models. Hidden adult anime remain in the rated
rows and accuracy counts. A changed training input replaces the row; corrupt prediction
JSON is discarded and rebuilt. New suggestions get a fresh full-data fit without
invalidating held-out checks that do not use their metadata. The model set version
invalidates older checks when fitting rules change. Predictions, residuals, and
accuracy numbers are identical whether the unchanged check is cached or fitted again.
The `summary` object has these fields. Below twenty ratings, only `count` has a value;
the other fields are null.

| Field | Meaning |
|---|---|
| `count` | Number of eligible rated titles, including hidden adult anime. |
| `within_one` | Share of raw held-out predictions within one point on the 1 to 10 scale, equivalent to half a star for books. |
| `top_hits` | Share of the highest-rated fifth recovered in the predicted top fifth, using the lab's tie rules. |
| `verdict` | `better`, `same`, or `worse` against plain Usual, according to the paired interval. |
| `interval` | Two-element 95% paired-bootstrap interval for candidate minus Usual absolute error. Better requires both endpoints below zero. |

The startup question combines eligible media by rated count; each list keeps its own
summary. These cached summaries do not change saved recommendation metrics or scores.
The summary checksum binds its fields to both prediction arrays. A damaged or missing
summary is rebuilt from valid predictions in a worker, without refitting the folds.

### `rec_items`
The suggestions in a run, best first.

| Column | Type | Description |
|---|---|---|
| rec_run_id | INTEGER PK, FK rec_runs | The run. Deleted with it. |
| rank | INTEGER PK | Position in the list, from 1. |
| item_key | TEXT | MAL anime ID, or the Last.fm artist key. |
| title | TEXT | Display title (the English title for anime when MAL has one). |
| subtitle | TEXT | Short facts line. `anime`: type, year, and episodes ("TV · 2019 · 24 eps"); the MAL mean is in `facts_json`. `music_discover`: "Sounds like 3 artists you play". `music_rediscover`: when I last played them ("Last played Mar 4, 2025"). |
| score | REAL | `anime`: predicted score for me (1 to 10). `music_discover`: match strength, the sum of weighted similarities, so it can pass 1. It ranks the list; the card shows `best_match` and the match label instead (see `facts_json`). `music_rediscover`: all-time plays. |
| support | REAL | `anime`: how strongly shows I liked point at it, the tiebreaker. Each liked show adds (my score minus my average) times log(1 + users recommending), and a sequel or other related show adds (my score minus my average). 0 for Plan to Watch shows nothing points at, and for music. |
| badge | TEXT | A label such as "On your Plan to Watch". `''` when none. |
| image_url | TEXT | Poster or cover URL. NULL when there's none. |
| url | TEXT | Link to the show on MyAnimeList or the artist on Last.fm. |
| reasons_json | TEXT | JSON array of the plain-English reasons shown on the card. |
| facts_json | TEXT | JSON object of extra numbers for the card, `{}` for runs saved before it existed. `mal_mean`: the show's MAL mean, shown next to the prediction. `chance_8_plus`: the chance (0 to 1) that I'd give it an 8 or more, from how far my real scores landed from predictions made without them (5 folds); missing under 20 scored shows. `match_label`: "Strong match", "Good match", or "Worth a try", by thirds of the `music_discover` list. `best_match`: a `music_discover` pick's highest Last.fm similarity to any one artist I play (0 to 1), which the card shows as a percentage; runs saved before 4.0 don't have it and show the label alone. `fallback_image`: a Deezer photo the card switches to if the cover can't be downloaded. `details`: the numbers behind the reasons (vote counts, genre leans, match strength), shown as the card's tooltip. |

### `rec_dismissed`
"Not interested". These are never suggested again. Also a gentle taste signal while "Learn a little from Not interested" is on, the default since 5.1 (it reads only the dismissed titles themselves). A dismissal also hides the same item in other lists when `core_item_external_ids` records it there, and for anime every season of the same work (MAL's sequel and prequel links, followed both ways). A pick from the mixed list is stored under its own list.

| Column | Type | Description |
|---|---|---|
| kind | TEXT PK | `anime`, `artist`, `film`, `tv`, or `book`. |
| item_key | TEXT PK | MAL anime ID, Last.fm artist key, TMDB film or TV ID, or Hardcover book ID. |
| dismissed_at | TEXT | When it was dismissed (UTC). |
| title | TEXT | The name the card showed, for the hidden list. `''` on rows saved before it existed; those are named from the source tables when shown. |

---

## Recaps

### `app_state`
Per-profile app state, separate from editable settings. Columns: `state_key` (TEXT primary key), `state_value` (TEXT), and `updated_at` (UTC TEXT). Key `past_recaps` stays absent until I start or decline the offer, then holds `making`, `done`, or `declined`. The app uses it to resume an interrupted batch or stop repeating a declined offer; finished recap output remains in `recap_runs` and the recap files.

Key `dashboard_card_trend` (value `offered`) is written once per profile, the first time its database is set up by a version that has the Taste over time card. If the profile already had its own choice of Dashboard cards without it, the card is added then; the marker means turning it off later sticks.

Key `rec_model_asked` stores the answered rating-model set version as decimal text.
`recommend.MODEL_SET_VERSION` starts at 1. Choosing a model stores this version along
with the four `rec_model_*` settings. A profile with fewer than twenty usable ratings in
every medium stores the version silently. Decide later leaves it unanswered for the
next launch; an in-memory guard prevents repeat offers in the same window. Raising the
model set version makes the question eligible again without changing saved settings.

Keys `rec_tuning:<kind>` hold each For You list's Tune controls as JSON (see Tuning below).
Key `rec_models_auto` (value `1`) marks a profile whose rating-model settings were moved to
5.1's defaults once: `usual` models to `auto`, Not interested learning on, and the recency
and theme switches to `auto` unless they were on, in which case they became `on`.

### `recap_runs`
One row per recap the app made by itself (the Rev page). A month's recap is made on the first launch or sync after the month ends and rebuilt during the next 14 days whenever its numbers change; after that it's final. Years work the same way, in January.

| Column | Type | Description |
|---|---|---|
| period_kind | TEXT PK | `month` or `year`. |
| period_key | TEXT PK | `YYYY-MM` or `YYYY`. |
| built_at | TEXT | When it was last made (UTC). |
| fingerprint | TEXT | SHA-256 of the numbers on the cards. A rebuild happens only when it changes. |
| cards | INTEGER | How many cards it has. |
| final | INTEGER | 1 once the late-data window has passed: no more automatic rebuilds. |
| announced | INTEGER | 1 once the Dashboard banner has mentioned it. |
| pictures_missing | INTEGER | 1 when the last drawing had to use a lettered placeholder for a picture that didn't arrive, so the next automatic check draws it again even if the numbers are the same. Added to existing profiles through `db.ADDED_COLUMNS`. |

---

## Report views

All views read from core, plus `app_settings` through `rpt_settings`. Every Last.fm view includes **`data_scope`** (the profile's scope note) and **`capture_scopes`** (the scope stored on the rows, or `mixed` if plays were captured under different settings).

| View | Columns |
|---|---|
| `rpt_settings` | Helper. One row: genre_min_sample, in_line_threshold, top_n_all_time, top_n_per_year, top_n_per_month, timezone. |
| `rpt_lastfm_scope` | Helper. One row: data_scope, capture_scopes. |
| `rpt_mal_score_vs_community` | item_id, title, title_english, release_year, list_status, my_score, community_mean, score_diff (mine minus community), normalized_diff, community_raters |
| `rpt_mal_critic_summary` | shows_scored, my_avg_score, community_avg_score, avg_diff, share_scored_below, share_scored_above, share_scored_same. The shares compare my score with the community mean rounded to a whole score (7.5 counts as 8), since MAL scores are whole numbers: a 7 for a show at 7.2 is the same, not below. The averages aren't rounded. |
| `rpt_mal_genre_vs_community` | genre, shows_scored, my_avg_score, community_avg_score, avg_diff, diff_vs_my_norm (genre avg_diff minus my overall avg_diff), vs_community (`above` if avg_diff >= the `in_line_threshold` setting, `below` if <= minus it, else `in_line`), min_sample_size (the `genre_min_sample` setting). Genres with fewer scored shows are left out. |
| `rpt_mal_dropped_on_hold` | item_id, title, title_english, list_status, episodes_watched, total_episodes, pct_complete (NULL when total unknown), my_score, last_updated_utc |
| `rpt_lastfm_plays_local` | Helper. event_id, track_item_id, track, artist_id, artist, occurred_at_utc, occurred_at_local, local_year, local_month, local_hour, local_weekday_num (0 = Sunday), tz_name, capture_scope, data_scope. Local means the profile's time zone setting, from `core_event_local_times`. |
| `rpt_lastfm_top_artists_all_time` | play_rank (`top_n_all_time`, default 50), artist, plays, distinct_tracks, first_play_local, last_play_local, data_scope, capture_scopes |
| `rpt_lastfm_top_artists_by_year` | local_year, play_rank (`top_n_per_year`, default 25), artist, plays, data_scope, capture_scopes |
| `rpt_lastfm_top_artists_by_month` | local_month, play_rank (`top_n_per_month`, default 10), artist, plays, data_scope, capture_scopes |
| `rpt_lastfm_top_tracks_all_time` | play_rank (`top_n_all_time`, default 50), track, artist, plays, first_play_local, last_play_local, data_scope, capture_scopes |
| `rpt_lastfm_top_tracks_by_year` | local_year, play_rank (`top_n_per_year`, default 25), track, artist, plays, data_scope, capture_scopes |
| `rpt_lastfm_top_tracks_by_month` | local_month, play_rank (`top_n_per_month`, default 10), track, artist, plays, data_scope, capture_scopes |
| `rpt_lastfm_by_hour` | local_hour (all 24), plays, pct_of_plays, data_scope, capture_scopes |
| `rpt_lastfm_by_weekday` | local_weekday_num, weekday (all 7), plays, pct_of_plays, data_scope, capture_scopes |
| `rpt_hardcover_books` | item_id, title, first_published, status, my_stars, hardcover_average, hardcover_ratings, stars_diff, vs_average (`higher`, `level`, or `lower` against the average rounded to the nearest half star; NULL when either is missing), last_read, times_read |
| `rpt_tmdb_ratings` | item_id, media_type (`film` or `tv_show`), title, release_year, my_rating, tmdb_average, tmdb_votes, rating_diff, rated_at (when I rated it, not when I watched) |

Ties in the ranked views are broken alphabetically, so the order is stable.


## Database setup stamp

A profile database records that this version of the app already set it up in `PRAGMA user_version`, which is not a table. The number is a hash of the schema and views, the columns added later (`ADDED_COLUMNS`), the settings registry, the Last.fm scope notes, the retired sources, the app's version, and SQLite's own schema version. Opening a database reads it, checks that no later column is missing and no retired source is left, and skips the setup (defaults, views, local times, ANALYZE) when all match, so an ordinary open does no writes. `0` means never set up. The stamp is written last, so a setup that stopped partway runs again on the next open. A database with a stamp from an older version, or none, is set up again and restamped.

A sync's connection waits up to 300 seconds for another writer, every other connection 10 seconds (`busy_timeout`). Write transactions begin with `BEGIN IMMEDIATE`, so several syncs queue instead of failing with "database is locked".


## Portable profile backups (3.0)

A `.tasteprofile` is a ZIP archive, format 1. `manifest.json` records `format` (integer),
`app_version`, `profile_id`, `display_name`, and `created_at` (UTC text). `profile.db` is a
consistent SQLite backup, `picture.png` is optional, and `recaps/` contains only that profile's
recap files. Credential stores, fallback `.keys.json` files, reports, and shared caches are
excluded. No database table is added. Restore refuses a manifest whose `app_version` is newer
than the app's, upgrades the staged database through `db.connect`, and installs only under an
unused id (the desktop offers the backup's own id first). Retained recap files also reserve an id. Restore rejects
unknown member names, duplicate paths, traversal, absolute paths, links, encryption, unsupported
formats, more than 10,000 members, or more than 1 GiB unpacked. Manifests are capped at 64 KiB.


## Raw payload encoding (3.0)

`raw_api_pages.payload_encoding` is TEXT NOT NULL DEFAULT ''. An empty value means plain
JSON. `zlib-b64` means UTF-8 JSON compressed with zlib and encoded as base64, still TEXT.
`taste.raw.read_page` is the reader for both forms. Pages older than three days are compressed
in batches of 100 after sync, inside the sync worker in the desktop app. Small pages that
would grow stay plain. Decoding refuses damaged data, unknown encodings, or more than 64 MiB
decoded from one compressed page. Identical-page detection compares decoded content. Existing
retention, raw references, and pruning do not change. The column is upgraded through ADDED_COLUMNS.
SQLite reuses freed space but never returns it to the disk, so after compressing, a sync runs
VACUUM (then a WAL checkpoint) when at least a quarter of the file's pages are free. It's
skipped if it fails, for example when the disk lacks about the file's size in free space.


## Yearly taste comparisons (3.0)

Recap JSON adds `drift`, grouped by anime, film, TV, book, and music. The payload and its
numbers enter the recap fingerprint. Title media record both activity counts, current and
previous mean differences against the crowd when enough pairs exist, and the largest growing
and fading genre shares (at least 10 percentage points). Books use stars; MAL and TMDB use
points. Adult shows count without titles or pictures. These are current saved ratings for
that year's activity, not historical rating snapshots. Music records play totals, plays from
artists first recorded in each year, their shares, both top-five lists, and retained artists.
No table is added. `drift_min_titles` (default 10) and `drift_min_plays` (default 100) live in
app_settings, require both years to qualify, and are Advanced settings. Years have at most
eight slides; months stay at most seven. `drift` follows the combined clock/year slide.


## Optional recommendation experiments (3.0)

`rec_dismissal_signal` is an app_settings boolean, true by default since 5.1, and
`rec_recent_ratings` a choice of `auto` (the default since 5.1), `on`, or `off`. Both are
included in rec_runs.params_json and set in For You's Tune panel. They apply only to lists
using Usual.
The first subtracts 0.3 times a dismissed
feature's count divided by count + shrinkage (genres 5, people 3), with the existing half
weight on people. Studios, directors, creators, and authors use the same feature slot.
No dismissal becomes a core_rating. The second gives samples with known dates in the last
two calendar years weight 1.25 in the same slope, shift, and feature fit. Future dates and
unknown dates keep weight 1. MAL uses its last list edit as a proxy; TMDB uses its rating
date; Hardcover's core source_updated_at is absent, so it is not assigned a made-up date.

Each list using Usual saves `experiments.dismissal` and `experiments.recency` in metrics_json, each
with `setting`, `enabled`, `off`, and `on`. `setting` is the stored value; `enabled` says
whether this run used the signal. On `auto` it is used only when `on`'s mae is at least
0.01 below `off`'s. Each check records `count` and `mae` on the existing 1 to 10
model scale, including doubled book stars. Each experiment is compared independently against
both off. All use the same five folds by source id, fitting without held-out ratings. Under
20 ratings, count is 0 and mae is null, rather than an invented accuracy. The ordinary
accuracy fields describe the usual model. Chance estimates use the active experiment fit.
Music has no personal rating holdout and keeps its listening model.


## Rating models and the lab (3.1)

Four choice settings, in each rated list's Tune panel since 5.1, select a model
independently for each rated list. They live in `app_settings` and are included in
`rec_runs.params_json`; changing one recomputes recommendations from the cache.

| Setting | List | Default |
|---|---|---|
| `rec_model_anime` | Anime | `auto` |
| `rec_model_film` | Films | `auto` |
| `rec_model_tv` | TV | `auto` |
| `rec_model_book` | Books | `auto` |

Each accepts `auto` (Auto), `usual` (Usual), `details` (More details), `similar` (Similar
titles), or `blend` (Blend). Auto, the default since 5.1, uses the model with the lowest
held-out error among those whose paired check says it beats Usual, else Usual, from the
same cached calibrations; below twenty ratings it is Usual. Usual keeps the existing scores,
reasons, chances, and accuracy fields. The 3.0 dismissal, recency, and theme-transfer
switches apply to Usual only.

On another model, `rec_runs.metrics_json.selected_model` is an object:

| Field | Meaning |
|---|---|
| `name` | `details`, `similar`, or `blend`. |
| `count` | Eligible rated titles. At twenty or more, each was predicted once outside its training fold. |
| `mae` | Mean absolute error of the selected model on those held-out titles, on the 1 to 10 scale. |
| `usual_mae` | Plain Usual's mean absolute error on the same titles and folds, with the three 3.0 switches off. |
| `whole_mae` | Anime only: selected-model error after converting each held-out prediction with `whole_score`, as the lab does. |
| `usual_whole_mae` | Anime only: plain Usual's whole-score error on those same five folds. |

Book errors use doubled stars, matching the lab. Stored values and lab output stay on
the doubled scale. Below
twenty eligible ratings, `count` still records the actual number, all errors are null,
and no chance estimate is shown. Usual does not gain this block. In particular, anime's
existing numeric `model` field remains its old single-fold whole-score error on Usual.
For You reads the cached plain accuracy summary described above, using raw held-out
errors within one point or half a star instead of showing raw MAE. Missing summaries
request a recompute. Saved 3.1 runs that used an object under `model` are
translated to `selected_model` when read, without rewriting the run. An old anime
comparison without a cached summary also requests a recompute.

`rec_items.facts_json.details` gains a sentence such as `Predicted by Similar titles.`
on non-Usual lists (runs saved before 5.1 add `, experimental`). Seed and genre reasons still describe real ratings.
Their `chance_8_plus`, or `chance_4_plus` for books, uses residuals from the selected
model's own five folds, including hidden adult anime in the counts. Hidden adult titles
and pictures are still withheld. Across media uses the complete scored candidate pools
and retains each pick's own medium's selected-model prediction.

`taste.recommend.lab.evaluate` and the read-only `lab` command compare `usual`,
`dismissals`, `recency`, `details`, `similar`, and `blend` on identical source-id-modulo-five
folds. Lab results are not written to `rec_runs` or another table. Every fitted base,
vocabulary, numeric scale, penalty, neighbor leftover, and blend weight uses training
ratings only; tuning uses inner folds. Item metadata may include held-out titles.

The lab records decimal MAE, whole-score MAE for anime, Spearman correlation with average
ranks for ties, and top-fifth recovery. Top-fifth sets contain `ceil(count / 5)` titles;
source ID breaks ties. This rule can favor constant predictions. Undefined rank
correlation is null. Candidate-minus-Usual absolute-error differences use 1,000 paired
bootstrap resamples with `random.Random(0)` and a 95% percentile interval. An interval
wholly below zero means better, wholly above zero means worse, and otherwise means same.
Below twenty ratings, only the count is reported. Runtime seconds are observational;
numeric model results are deterministic. The lab's recency reference is the medium's
latest valid stored rating date, ignoring malformed dates and using a fixed epoch
reference when no valid dates are known.


## Shared themes and cross-media suggestions (4.0)

`taste/themes.py` holds a hand-written, case-insensitive map of MAL genres/themes, TMDB genres,
Hardcover genres/moods, and Last.fm artist tags. It maps categories, never item titles.
`MIXED_MAP` extends the original `MAP` for cross-media terms and the coverage command;
the optional TV/book transfer retains `MAP`. Unknown raw tags supply no mapped theme,
but can still supply a literal term for cross-media similarity. Audience terms map to
literal audience labels. Sexual-content terms never imply romance. Cross-source identity
remains in `core_item_external_ids`. Similarity never creates an identity, a source ID,
or an item relationship, and reasons say "like" or "shares" rather than claiming two
items are the same work.

The shared-theme profile retains source-tagged core ratings paired with community ratings.
Each theme records a medium's count, mean rating difference normalized to that source's
scale, and a lean centered on the medium's overall difference, shrunk by 5. Music contributes
recorded play shares for mapped artist tags, never a personal rating. Its maximum lean is
0.1, shrunk by 100 plays. Each other medium contributes one lean to a theme's mean. This
profile remains available for the existing optional TV/book transfer; cross-media picks
use the separate term similarity described below.

### Across media

The stored `rec_runs.kind` remains `everything`. New runs have `metrics_json.cross_media = 1`.
The tab is Across media and includes anime, films, TV, and books.
Music's Discover and Rediscover lists keep their own behavior. A saved `everything` run
without the cross-media marker is withheld as stale, including 3.0 and earlier 4.0-dev
shapes. For You requests one cache-only background rebuild instead of showing that list.

Candidates come from each medium's complete eligible scored pool before its `rec_count`
cutoff. The ordinary lists save exactly their usual cutoffs, scores, reasons, and metrics.
When a recompute includes a medium and Across media, it reuses that scored pool. Candidate
eligibility stays with the medium: ratings, dismissals, release dates, adult visibility,
minimum raters, and the medium's other restrictions still apply. A cross-media pick must
have other-media support. Its prediction against its medium's personal mean only breaks
ties, so the list fills to `rec_count` like the other tabs. Its native prediction remains `rec_items.score`, including book stars. Keywords never enter
any rating model.

Terms are casefolded, trimmed, and have repeated whitespace collapsed. Raw MAL genres
(including themes and demographics), TMDB genres plus keywords, and Hardcover genres plus
moods are combined with the existing expanded mapped themes. A small explicit stop list
removes medium markers, including Animation, anime, based on manga, and based on novel or
book. Every term's inverse document frequency is `log((N + 1) / (document_count + 1)) + 1`,
where the corpus is the titles in the four media, rated titles and candidates together.
Similarity is the weighted cosine: the sum of squared shared term weights divided by the
product of both titles' weight norms. Cosine rather than Jaccard, because a TMDB title can
carry dozens of keywords against a few MAL genres. An inverted term index avoids comparing
every seed/candidate pair. A match needs at least one shared literal term that is not a
generic broad theme. Broad Drama alone can never create a match.

Liked seeds have personal scores strictly above their own medium's average. A seed's
weight is `(score - mean) / max(population_standard_deviation, floor)` on its native
scale, with a floor of 0.5 stars for books and 1 point for the other media. Hidden adult
anime remain in means, spreads, and rating counts but cannot be seeds or picks when
Include NSFW anime is off. Only seeds from a different medium than the candidate count.
Cross support sums seed weight times similarity over the strongest three eligible seeds.
Constants are fixed in code and are not fitted to a real profile.

Picks rank by descending cross support, then descending standardized prediction above
their medium's mean, with stable medium/item tie breaks. `mix_balance` remains an
`app_settings` choice, set by the order of media in Across media's Tune panel since 5.1: `balanced` (default), `best`, or `rotation`. It is saved in
`params_json` only for `everything`. Balanced makes room in the first ten for unseen media
within 1.0 support of the best remaining pick and limits same-medium streaks to two while
alternatives remain. Best first follows the support ranking. Strict rotation cycles the
available media. The list keeps `rec_count` picks, including a separate surprise card.

Cross-media `rec_items.facts_json` retains the candidate's own-medium facts and adds:

| Field | Meaning |
|---|---|
| `medium` | `anime`, `film`, `tv`, or `book`, used for badges and filtering. |
| `source_item_key` | The original source-list item key, before namespacing it as `medium:key`. |
| `list_kind` | The candidate's own list kind, used to format its native predicted score. |
| `cross_seeds` | One to three objects, strongest first, each with `medium`, `item_key`, `title`, and `my_score`. Scores use native scales: books in stars, the others in points. |
| `shared_terms` | Up to five shared terms that supported the match, rarest first. Displayed as plain-text chips. |
| `cross_support` | Sum of the strongest other-media seed contributions. It determines ranking, never the predicted score. |
| `cross_compared` | Number of liked other-media seeds sharing at least one specific raw term with the pick. Own-medium seeds and recorded aliases of the same core item are excluded. |
| `usual_mean` | Personal average for the pick's medium, on that medium's native score scale. |
| `relative_score` | The candidate's prediction minus its medium's mean, divided by its floored native spread. Used to break support ties. |
| `match_label` | "Strong match", "Good match", or "Worth a try", by thirds of the saved list's cross support. |
| `usual_comparison` | The match label and whether the native prediction is above, near, or below the personal mean ("Good match · Below your usual for films"). |
| `outside_usual` | True only on the separate surprise card, when one exists. |
| `surprise_reason` | Plain explanation of the least-rated eligible medium and the pick's prediction. |
| `details` | Sentences giving cross support, compared seed count, and native prediction against the personal mean, for Behind the score. |

The surprise is the highest-ranked eligible pick in an available medium with the fewest
personal ratings. Ties follow the ordinary cross-support ranking. It is removed from the
regular grid and counts toward `rec_count` and balancing's first ten. It follows the same
eligibility as other cross-media picks. At least one other
pick must remain in the regular list for the separate card to appear.

Cross-media `metrics_json` stores:

| Field | Meaning |
|---|---|
| `cross_media` | Integer 1, marking the new saved-run shape. Missing means stale. |
| `experimental` | True. Kept for older readers; nothing shows it since 5.1. |
| `visibility` | Current anime visibility stamp. |
| `means_spreads` | Per-medium objects with rating `count`, native `mean`, and floored native `spread`; mean/spread are null without ratings. |
| `balance` | The selected `mix_balance` value. |
| `max_seeds` | Maximum number of counted seeds per pick, 3. |

Dismissal stores the pick under its own kind and source key (`anime` and `101` for a
made-up example), so its ordinary list hides it too. Original-list dismissals also filter
fresh and saved cross-media picks. Anime and cross-media runs record
`params_json.anime_visibility`: the NSFW setting plus a hash of adult classifications.
A mismatch with current policy withholds the saved list, including old seed reasons,
until the background worker recomputes it. No source-id link is added for similarity.
Titles, keywords, reasons, and all other API data are rendered as plain text, including
data-bearing tooltips.

### Read-only checks and optional transfer

The `themes` command prints expanded mapping coverage through an existing read-only
database without setup or migration. Coverage contains `media`, `totals`, and up to twenty
`unmapped` pairs of taxonomy term and count. Each media/totals block stores `titles`,
`mapped_titles`, `tags`, and `mapped_tags`. Music counts artists with recorded plays,
not rated titles. Hidden anime remain in counts; no titles or credited people are printed.

`python -m taste [--profile ID | --db PATH] lab --cross` also opens an existing database
read-only. For each rated title it compares cross support from liked titles in other media
with the personal score minus its Usual five-fold held-out prediction. Own-medium seeds
and the title's own rating never contribute to its support. It does not write the model
calibration cache or recommendation runs. Output is aggregate only: per-medium and overall
supported counts, Spearman correlation of support with the miss, and mean misses for no,
low, and high support. It prints no titles, IDs, or terms. Undefined correlations and
unavailable held-out results are reported without inventing evidence.
Misses use the Usual 1 to 10 scale, including doubled book stars. No-support titles form
their own group; low and high are the outer thirds of positive support, with at least
one observation per outer group when any exist. Titles without enough crowd metadata or
the twenty-rating minimum still contribute rated and supported counts, but have no
held-out miss. This command never reads or writes cached calibrations.
The read-only check's IDF corpus uses all cached titles in the four media. Ordinary
recommendation recomputes use rated titles plus the current complete eligible scored pools.

`rec_theme_transfer` is an `app_settings` choice of `auto` (the default since 5.1), `on`, or
`off`, recorded with run parameters and set in the TV and Books Tune panels. It applies only
to TV and book lists using Usual, and `auto` uses it on the same rule as recency. When on, those
predictions add 5 times the other media's mean theme lean, multiplied by
`10 / (own rated count + 10)`. The shift is on the 1 to 10 model scale and clipped to its
limits, with book stars converted back afterwards. `facts_json.details` states the shift
(`Theme adjustment: ...`; runs saved before 5.1 begin `Experimental theme adjustment`).
`metrics_json.theme_transfer` stores enabled/off/on checks. Each fold removes held-out core
items from the theme profile as well as the rating fit, including explicit cross-source
identities. The two earlier experiments' separate checks always exclude transfer.

## Tuning, Auto, and Reports checks (5.1)

For You's Tune panel reorders and filters a saved pool at display time, with no network
and no recompute. The newest run of each list keeps up to 400 picks in `rec_items`, best
first, plus any further pick on my Plan to Watch, watchlist, or Want to Read; `rank` runs
over the whole pool. Saving a newer run trims older runs of that kind back to `rec_count`
items. The cards shown are the pool after the list's controls, cut to `rec_count`.

Each pick's `facts_json.tune` holds what tuning reads: `crowd` (the crowd's score on the
1 to 10 scale, book stars doubled), `year`, `length` (episodes, minutes, or pages),
`popularity` (members, votes, ratings, or listeners), `genres` (top tags for music),
anime's `type` and `sequel`, `saved` (on my Plan to Watch, watchlist, or Want to Read), and
`outside` (none of its genres is one I lean toward; for music, a low tag fit). Music picks
store `value` (their score times 10) instead of a crowd score.
`facts_json.medium_ratings` on an Across media pick is that medium's rating count.

`app_state` key `rec_tuning:<kind>` stores one list's controls as JSON, for `anime`,
`film`, `tv`, `book`, `music_discover`, `music_rediscover`, and `everything`:

| Field | Meaning |
|---|---|
| `taste` | 0 to 2. 0 is the crowd's score alone, 1 (default) my usual difference, 2 doubles it. |
| `discovery` | -1 to 1. Toward well-known (-1) or lesser-known (1) picks, by log popularity. 0 by default. |
| `era` | -1 to 1. Toward older (-1) or newer (1) titles. 0 by default. |
| `wild` | `off`, `10`, or `5`: a wild card in every tenth or fifth slot. `5` by default. A wild card is an `outside` pick with at least a 0.3 chance of an 8 or more, when that chance is known. |
| `boost` | Genres or tags to lift. |
| `block` | Genres or tags never to show. |
| `min_crowd` | Lowest crowd score on the medium's own scale (stars for books); 0 is no limit. |
| `max_length` | Longest length; 0 is no limit. |
| `sequels` | Anime only: show sequels and other seasons. |
| `saved` | Show picks on my Plan to Watch, watchlist, or Want to Read. Anime starts from the old `rec_include_plan_to_watch`. |
| `order` | Across media: `balanced`, `best`, or `rotation`. |

A missing or unreadable value, or one out of range, is read as its default. Defaults
reproduce the builders' own order.

Each rated list's `metrics_json.check` compares its model's held-out predictions with the
crowd's score alone on the same ratings, for the card at the bottom of its Reports page:
`count`, and `model` and `crowd` objects each with `within_one` (share within one point,
or half a star for books), `top_hits`, and `mae`, all on the 1 to 10 scale; under twenty
ratings only `count`. `auto` is `true` when Auto chose the
list's model. `music_discover`'s `check` hides the last 90 days of plays, rebuilds
Discover from the plays before them, and counts the artists I started playing in those
days (three plays or more, never played before): `started`, `reachable` (among the
suggestions at all), and how many land in the first `count` (`model_found`) and in the
first `pool` (400, `model_in_pool`), with `plain_found` and `plain_in_pool` for similar
artists alone. With no seeds or no new artists it stores `started` and null counts.

Discover music scores a suggested artist by its Last.fm similarity to the artists I play,
each weighted by the square root of its recent plays relative to my most played artist,
times 0.6 plus up to 0.4 for how well its top tags match mine (the median fit when it has
no tags). Sync looks up the top tags of up to
60 suggested artists, best first, recorded in `stg_lastfm_artist_fetches` as
`artist.gettoptags` and fetched again after 30 days.

### More like this (5.1)

More like this adds no table. It reads the similar links already saved for suggestions:
`stg_mal_anime_recommendations` (by `num_recommendations`), `stg_tmdb_movie_recommendations`
and `stg_tmdb_tv_recommendations` (by `position`), `stg_hardcover_books.similar_json` (in
order), and `stg_lastfm_similar_artists` (by `match`). Nothing it shows is saved as a run.
When a title has no saved links and was not asked about in the last 30 days, it asks once,
writing the same rows enrichment writes: MAL's details for the show (`stg_mal_anime_details`),
TMDB's recommendations (`stg_tmdb_fetches`), Last.fm's artist.getsimilar
(`stg_lastfm_artist_fetches`), or Hardcover's `graphql:Similar` page, which saves the book's
details and `similar_json`, then one `graphql:Books` page for the similar books not looked up
yet. Each ask is one `sync_runs` row with mode `enrich`.
