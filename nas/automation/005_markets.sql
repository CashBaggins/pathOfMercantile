-- Research inputs and as-published forecasts. No joins into wallet or trading prices.
BEGIN;
CREATE TABLE IF NOT EXISTS market_research (
    league text NOT NULL,
    league_start timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('hours','forecasts')),
    slot timestamptz NOT NULL,
    observed_at timestamptz NOT NULL,
    checksum text NOT NULL,
    payload jsonb NOT NULL,
    PRIMARY KEY (league, league_start, kind, slot),
    CHECK (observed_at >= slot + CASE WHEN kind='hours' THEN interval '1 hour' ELSE interval '0' END),
    CHECK (payload->>'realm' = 'poe2' AND payload->>'league' = league AND payload->>'kind' = kind)
);

-- Preserve GGG orientation, including zero-volume listings. Filter hours first.
CREATE OR REPLACE VIEW exchange_pair_hours AS
SELECT league, league_start, slot AS hour_start, observed_at AS fetched_at,
       r->>0 AS item_a, r->>1 AS item_b,
       (r->>2)::bigint AS volume_a, (r->>3)::bigint AS volume_b,
       (r->>4)::bigint AS low_stock_a, (r->>5)::bigint AS low_stock_b,
       (r->>6)::bigint AS high_stock_a, (r->>7)::bigint AS high_stock_b,
       (r->>8)::bigint AS low_ratio_a, (r->>9)::bigint AS low_ratio_b,
       (r->>10)::bigint AS high_ratio_a, (r->>11)::bigint AS high_ratio_b
FROM market_research CROSS JOIN LATERAL jsonb_array_elements(payload->'pairs') AS t(r)
WHERE kind='hours';

CREATE OR REPLACE VIEW market_forecasts AS
SELECT league, league_start, slot AS data_through, observed_at AS published_at,
       payload->>'method' AS method, row_data
FROM market_research CROSS JOIN LATERAL jsonb_array_elements(payload->'rows') AS t(row_data)
WHERE kind='forecasts';
COMMIT;
