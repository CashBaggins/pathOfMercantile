-- The reference stream is independent of daily buckets and scan benchmarks.
CREATE OR REPLACE VIEW reference_prices AS
    SELECT a.league, a.observed_at AS checked_at, q.key AS item,
           q.value::numeric AS divine_per_unit,
           COALESCE(a.payload->>'producer', 'desktop') AS producer,
           a.payload->'sources' AS sources
    FROM archive a
    CROSS JOIN LATERAL jsonb_each_text(a.payload->'divine_per_unit') q
    WHERE a.source = 'reference';
