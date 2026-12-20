-- Each revision arrives in one ordinary desktop packet. Only the source allowlist changes.
BEGIN;
SET LOCAL lock_timeout = '10s';
ALTER TABLE archive DROP CONSTRAINT IF EXISTS archive_source_check;
ALTER TABLE archive ADD CONSTRAINT archive_source_check CHECK (source IN
    ('daily','ocr','log','wallet','profile','fetch','session','state','link',
     'reference','wealth','opportunity','trade','book','check','review'));
CREATE OR REPLACE VIEW session_review_revisions AS
    SELECT league, payload->>'session' AS session, observed_at AS captured_at,
           payload->>'revision' AS revision, count(*) AS fragments,
           count(*) = max((payload->>'parts')::int)
             AND count(DISTINCT payload->>'part') = count(*) AS complete
    FROM archive WHERE source='review'
    GROUP BY league, payload->>'session', observed_at, payload->>'revision';
COMMIT;
