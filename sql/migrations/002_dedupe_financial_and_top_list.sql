-- MUTATING: run only after a verified backup.
-- For financial revisions, keep the row with the latest announcement date.
BEGIN;

WITH ranked AS (
  SELECT ctid,
         row_number() OVER (
           PARTITION BY ts_code, end_date
           ORDER BY ann_date DESC NULLS LAST, ctid DESC
         ) AS row_number
  FROM fina_indicator
)
DELETE FROM fina_indicator f
USING ranked r
WHERE f.ctid = r.ctid AND r.row_number > 1;

-- Remove only byte-for-byte-equivalent business rows from top_list.
-- Different records sharing date/code/reason are retained for manual review.
WITH ranked AS (
  SELECT ctid,
         row_number() OVER (
           PARTITION BY trade_date, ts_code, name, p_change, amount, net_buy, reason
           ORDER BY ctid
         ) AS row_number
  FROM top_list
)
DELETE FROM top_list t
USING ranked r
WHERE t.ctid = r.ctid AND r.row_number > 1;

COMMIT;
