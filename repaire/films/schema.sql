CREATE TABLE IF NOT EXISTS titles (
    id INTEGER PRIMARY KEY,
    media_type TEXT NOT NULL CHECK (media_type IN ('movie', 'show')),
    tmdb_id INTEGER,
    trakt_id INTEGER,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    overview TEXT,
    poster_path TEXT,
    backdrop_path TEXT,
    genres TEXT,
    genre_ids TEXT,
    original_language TEXT,
    directors TEXT,
    actors TEXT,
    runtime INTEGER,
    community_rating REAL,
    community_votes INTEGER,
    release_date TEXT,
    production_status TEXT,
    is_anime INTEGER NOT NULL DEFAULT 0,
    details_updated_at TEXT,
    UNIQUE (media_type, tmdb_id),
    UNIQUE (media_type, trakt_id)
);

CREATE TABLE IF NOT EXISTS episodes (
    title_id INTEGER NOT NULL REFERENCES titles (id) ON DELETE CASCADE,
    season INTEGER NOT NULL,
    number INTEGER NOT NULL,
    name TEXT,
    air_date TEXT,
    runtime INTEGER,
    PRIMARY KEY (title_id, season, number)
);

-- One row per viewing. season and number come from the Trakt history; a title
-- marked as seen here is seen as a whole, so both stay NULL.
CREATE TABLE IF NOT EXISTS watches (
    id INTEGER PRIMARY KEY,
    title_id INTEGER NOT NULL REFERENCES titles (id) ON DELETE CASCADE,
    season INTEGER,
    number INTEGER,
    watched_at TEXT NOT NULL,
    source_id TEXT UNIQUE
);
CREATE INDEX IF NOT EXISTS watches_by_title ON watches (title_id, season, number);
CREATE INDEX IF NOT EXISTS watches_by_date ON watches (watched_at);

-- season = -1 rates the whole title.
CREATE TABLE IF NOT EXISTS ratings (
    title_id INTEGER NOT NULL REFERENCES titles (id) ON DELETE CASCADE,
    season INTEGER NOT NULL DEFAULT -1,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 10),
    rated_at TEXT NOT NULL,
    PRIMARY KEY (title_id, season)
);

CREATE TABLE IF NOT EXISTS watchlist (
    title_id INTEGER PRIMARY KEY REFERENCES titles (id) ON DELETE CASCADE,
    added_at TEXT NOT NULL
);

-- Titles that TMDB relates to the ones in the library.
CREATE TABLE IF NOT EXISTS candidates (
    media_type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    overview TEXT,
    poster_path TEXT,
    backdrop_path TEXT,
    genre_ids TEXT,
    original_language TEXT,
    community_rating REAL,
    community_votes INTEGER,
    release_date TEXT,
    is_anime INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (media_type, tmdb_id)
);
CREATE TABLE IF NOT EXISTS related (
    title_id INTEGER NOT NULL REFERENCES titles (id) ON DELETE CASCADE,
    media_type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    PRIMARY KEY (title_id, media_type, tmdb_id)
);

-- Recommendations the person does not want to see again.
CREATE TABLE IF NOT EXISTS dismissed (
    media_type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    PRIMARY KEY (media_type, tmdb_id)
);

-- Whether a title can be streamed somewhere, to avoid asking TMDB every time.
CREATE TABLE IF NOT EXISTS availability (
    media_type TEXT NOT NULL,
    tmdb_id INTEGER NOT NULL,
    streaming INTEGER NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (media_type, tmdb_id)
);
