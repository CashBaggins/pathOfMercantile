BEGIN;
ALTER TABLE archive DROP CONSTRAINT IF EXISTS archive_source_check;
ALTER TABLE archive ADD CONSTRAINT archive_source_check CHECK (source IN
    ('daily','ocr','log','wallet','profile','fetch','session','state','link',
     'reference','wealth','opportunity','trade','book','check'));
CREATE TABLE IF NOT EXISTS archive_packets (
    digest text PRIMARY KEY CHECK (digest ~ '^[0-9a-f]{64}$'),
    imported_at timestamptz NOT NULL DEFAULT now(),
    received bigint NOT NULL CHECK (received > 0),
    inserted bigint NOT NULL CHECK (inserted BETWEEN 0 AND received)
);

CREATE OR REPLACE VIEW price_observations AS
    SELECT league, source, observed_at, payload->>'item' AS item,
           COALESCE(payload->>'quote', 'divine') AS quote,
           COALESCE(payload->>'rate',payload->>'divine_per_unit')::numeric AS rate,
           payload->>'day' AS day_utc, payload->>'scan_id' AS scan_id
    FROM archive WHERE source IN ('daily','ocr','log');

-- The live session and its current interval are checkpointed repeatedly.
-- Keep the revisions in the archive, and count each interval exactly once.
CREATE OR REPLACE VIEW gold_sessions AS
    SELECT DISTINCT ON (league, payload->>'id') league, payload->>'id' AS session,
           to_timestamp((payload->>'start')::double precision) AS started_at,
           observed_at AS seen_at, to_timestamp((payload->>'ended')::double precision) AS ended_at,
           to_timestamp((payload->>'last_read')::double precision) AS last_read
    FROM archive WHERE source='session'
    ORDER BY league, payload->>'id', observed_at DESC, (payload->>'ended' IS NOT NULL) DESC;

CREATE OR REPLACE VIEW gold_states AS
    SELECT DISTINCT ON (league, payload->>'session', payload->>'start')
           league, payload->>'session' AS session,
           to_timestamp((payload->>'start')::double precision) AS started_at, observed_at AS stopped_at,
           payload->>'focus' AS focus, payload->>'wallet_state' AS wallet_state,
           payload->>'area' AS area, payload->>'scene' AS scene, (payload->>'level')::integer AS level
    FROM archive WHERE source='state'
    ORDER BY league, payload->>'session', payload->>'start', observed_at DESC;

CREATE OR REPLACE VIEW gold_events AS
    SELECT w.league, w.payload->>'id' AS id, w.observed_at,
           coalesce(l.payload->>'session',w.payload->>'segment') AS session,
           (w.payload->>'balance')::bigint AS balance,
           coalesce(l.payload->>'recovered',w.payload->>'net')::bigint AS net,
           coalesce(l.payload->>'previous_utc',w.payload->>'previous_utc')::timestamptz AS previous_at,
           w.payload->>'area' AS area, w.payload->>'scene' AS scene,
           (w.payload->>'area_level')::integer AS area_level, w.payload->>'crossed_areas' AS crossed_areas,
           CASE WHEN (l.payload->>'mixed')::integer = 1 THEN 'mixed' ELSE w.payload->>'context' END AS context,
           CASE WHEN l.payload->>'recovered' IS NOT NULL THEN 'interrupted'
                ELSE w.payload->>'visibility' END AS visibility
    FROM archive w LEFT JOIN archive l ON l.league=w.league AND l.source='link' AND l.record_key=w.record_key
    WHERE w.source='wallet';

CREATE OR REPLACE VIEW currency_checks AS
    SELECT league, (payload->>'first_utc')::timestamptz AS first_at, max(observed_at) AS confirmed_at
    FROM archive WHERE source='check'
    GROUP BY league, (payload->>'first_utc')::timestamptz;

CREATE OR REPLACE VIEW wealth_events AS
    SELECT league, record_key, observed_at AS recorded_at,
           (payload#>>'{BalanceRead,at}')::timestamptz AS balance_observed_at,
           payload->>'Event' AS event, (payload->>'ScanID')::int AS scan_id, payload->>'market' AS market,
           (payload->>'ReferenceUTC')::timestamptz AS reference_at,
           (payload->>'Held')::int AS held, (payload->>'Priced')::int AS priced,
           (payload->>'TotalDiv')::numeric AS total_div, (payload->>'TotalEx')::numeric AS total_ex,
           payload->'holdings' AS holdings, payload->'scan_rates' AS scan_rates,
           payload->'BalanceRead' AS balance_read
    FROM archive WHERE source='wealth';

-- Only the exact price sources used by this event can value its positions.
CREATE OR REPLACE VIEW wealth_positions AS
    SELECT e.league, e.record_key, e.recorded_at, p.key AS item, p.value::bigint AS quantity,
           r.rate AS divine_per_unit, p.value::bigint * r.rate AS value_div,
           CASE WHEN e.scan_rates ? p.key THEN e.market WHEN p.key='Divine Orb' THEN 'Base'
                WHEN r.rate IS NOT NULL THEN 'Reference' END AS price_source
    FROM wealth_events e CROSS JOIN LATERAL jsonb_each_text(e.holdings) p
    LEFT JOIN archive ref ON ref.league=e.league AND ref.source='reference' AND ref.observed_at=e.reference_at
    CROSS JOIN LATERAL (SELECT coalesce(e.scan_rates->>p.key,
         CASE WHEN p.key='Divine Orb' THEN '1' END, ref.payload->'divine_per_unit'->>p.key)::numeric AS rate) r;

CREATE OR REPLACE VIEW trade_history AS
    SELECT DISTINCT ON (league,payload->>'ScanID',payload->>'Session',payload->>'AlertUTC')
           league, (payload->>'ScanID')::integer AS scan_id, payload->>'Session' AS session,
           observed_at AS updated_at, payload->>'Status' AS status,
           payload->'PredictedNet' AS predicted_net, payload->'ActualNet' AS actual_net,
           (payload->>'GoldCost')::numeric AS predicted_gold, nullif(payload->>'ActualGold','')::numeric AS actual_gold,
           payload->'ActualOrders' AS orders, payload->'Evidence' AS evidence
    FROM archive WHERE source='trade'
    ORDER BY league, payload->>'ScanID', payload->>'Session', payload->>'AlertUTC', observed_at DESC;

-- Replays are retrospective marks, not observations available at capture time.
CREATE OR REPLACE FUNCTION wallet_at(wanted_league text, at_time timestamptz)
RETURNS TABLE (recorded_at timestamptz, balance_observed_at timestamptz, event text, scan_id int,
               reference_at timestamptz, priced int, held int, total_div numeric, total_ex numeric,
               gold_at timestamptz, gold bigint, holdings jsonb, last_clear_read timestamptz)
LANGUAGE sql STABLE AS $$
    SELECT w.recorded_at, b.balance_observed_at, w.event, w.scan_id, w.reference_at,
           w.priced, w.held, w.total_div, w.total_ex, g.observed_at, g.balance, w.holdings,
           greatest(b.balance_observed_at, c.last_check)
    FROM (SELECT * FROM wealth_events WHERE league=wanted_league AND recorded_at<=at_time
          AND event<>'Replay' ORDER BY recorded_at DESC, record_key DESC LIMIT 1) w
    LEFT JOIN LATERAL (SELECT balance_observed_at FROM wealth_events
                       WHERE league=wanted_league AND recorded_at<=w.recorded_at
                       AND event IN ('Reference','Inventory','Edit') AND holdings=w.holdings
                       ORDER BY recorded_at DESC LIMIT 1) b ON true
    LEFT JOIN LATERAL (SELECT observed_at, balance FROM gold_events
                       WHERE league=wanted_league AND observed_at<=at_time
                       ORDER BY observed_at DESC LIMIT 1) g ON true
    LEFT JOIN LATERAL (SELECT max(CASE WHEN confirmed_at<=at_time THEN confirmed_at ELSE first_at END) AS last_check
                       FROM currency_checks WHERE league=wanted_league AND first_at<=at_time) c ON true;
$$;
COMMIT;
