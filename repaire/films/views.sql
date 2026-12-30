-- Everything a page needs to know about a title. A title is either seen or
-- not: any viewing or rating is enough, even for a series.
DROP VIEW IF EXISTS library;
CREATE VIEW library AS
WITH counted AS (
    SELECT
        t.*,
        (SELECT rating FROM ratings r WHERE r.title_id = t.id AND r.season = -1) AS rating,
        (SELECT COUNT(*) FROM watches w WHERE w.title_id = t.id) AS plays,
        (SELECT MAX(watched_at) FROM watches w WHERE w.title_id = t.id) AS last_watched_at,
        (SELECT added_at FROM watchlist i WHERE i.title_id = t.id) AS planned_at
    FROM titles t
)
SELECT
    *,
    CASE
        WHEN plays > 0 OR rating IS NOT NULL THEN 'seen'
        WHEN planned_at IS NOT NULL THEN 'planned'
        WHEN EXISTS (SELECT 1 FROM dismissed d WHERE d.media_type = counted.media_type
                     AND d.tmdb_id = counted.tmdb_id) THEN 'dismissed'
        ELSE 'untracked'
    END AS status,
    CASE  -- same rules as kind_of() in filters.py
        WHEN is_anime THEN 'anime'
        WHEN genre_ids LIKE '%,99,%' THEN 'documentary'
        WHEN genre_ids LIKE '%,16,%' THEN 'anime'
        WHEN media_type = 'movie' THEN 'film'
        ELSE 'series'
    END AS kind,
    CASE  -- same rules as style_of() in filters.py
        WHEN is_anime THEN 'anime'
        WHEN media_type = 'movie' THEN 'animated-film'
        ELSE 'cartoon'
    END AS style
FROM counted;
