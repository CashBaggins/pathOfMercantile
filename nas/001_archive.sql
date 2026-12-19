BEGIN;
CREATE TABLE IF NOT EXISTS archive (
    league text NOT NULL,
    source text NOT NULL CHECK (source IN ('daily','ocr','log','wallet')),
    record_key text NOT NULL,
    observed_at timestamptz NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'object'),
    PRIMARY KEY (league, source, record_key)
);
CREATE INDEX IF NOT EXISTS archive_timeline ON archive (league, source, observed_at);
CREATE OR REPLACE VIEW wallet_changes AS
    SELECT league, observed_at, payload->>'segment' AS segment,
           (payload->>'balance')::bigint AS balance, (payload->>'net')::bigint AS net,
           payload->>'context' AS context, payload->>'scene' AS scene,
           payload->>'visibility' AS visibility
    FROM archive WHERE source = 'wallet';
CREATE OR REPLACE VIEW price_observations AS
    SELECT league, source, observed_at, payload->>'item' AS item,
           COALESCE(payload->>'quote', 'divine') AS quote,
           COALESCE(payload->>'rate',payload->>'divine_per_unit')::numeric AS rate,
           payload->>'day' AS day_utc, payload->>'scan_id' AS scan_id
    FROM archive WHERE source <> 'wallet';
CREATE OR REPLACE VIEW scan_benchmarks AS
    SELECT DISTINCT ON (league, scan_id, item)
           league, scan_id, item, observed_at, source, rate AS divine_per_unit
    FROM price_observations
    WHERE source IN ('ocr', 'log')
    ORDER BY league, scan_id, item, (source='ocr') DESC, observed_at DESC, rate DESC;
COMMIT;
