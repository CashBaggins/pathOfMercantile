-- archive.sh has already started a transaction and copied one verified packet.
LOCK TABLE archive IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM incoming) THEN
        RAISE EXCEPTION 'Refusing an empty packet';
    END IF;
    IF EXISTS (SELECT FROM incoming i JOIN archive a USING (league, source, record_key)
               WHERE (i.observed_at,i.payload) IS DISTINCT FROM (a.observed_at,a.payload)) THEN
        RAISE EXCEPTION 'Conflicting data for an existing record key. Packet rolled back';
    END IF;
END $$;
WITH added AS (
    INSERT INTO archive SELECT * FROM incoming ON CONFLICT DO NOTHING RETURNING 1
), report AS (
    SELECT current_setting('mercantile.digest') AS digest,
           (SELECT count(*) FROM incoming) AS received, count(*) AS inserted FROM added
), logged AS (
    INSERT INTO archive_packets (digest, received, inserted)
    SELECT digest, received, inserted FROM report ON CONFLICT DO NOTHING
)
SELECT digest, received, inserted, received-inserted AS unchanged FROM report;
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM incoming i JOIN wealth_events e USING (league, record_key)
        LEFT JOIN wealth_positions p USING (league, record_key)
        WHERE i.source='wealth'
        GROUP BY e.league,e.record_key,e.held,e.priced,e.total_div
        HAVING count(p.item) <> e.held OR count(p.value_div) <> e.priced
           OR abs(coalesce(sum(p.value_div),0)-coalesce(e.total_div,0)) > 1e-10 * greatest(1,e.total_div)
    ) THEN
        RAISE EXCEPTION 'Wallet coverage or valuation mismatch. Packet rolled back';
    END IF;
END $$;
COMMIT;
