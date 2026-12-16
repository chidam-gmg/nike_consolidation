-- DEV. Every action in a completed dev run that needs a person, on the business auto-approval rule ("8.12 Comments":
-- size only): the line takes the store above its tier's size max (Tier 1: 5 a size, Tier 2 / NFS: 3). Everything else is
-- auto-approved. Same lines as the dev app's "Needs you" queue (wb_io.REVIEW_RULE = SIZE_MAX); current status comes from
-- the app's decisions (wb_decisions). The prod function (review_actions_view.sql) is unchanged: prod has no tier data.
CREATE OR REPLACE FUNCTION sports_analytics_test.nike_consolidation_dev.agent_review_actions_for(
  run_ref STRING DEFAULT 'latest' COMMENT 'latest = last completed run, or an engine run_id')
RETURNS TABLE (run_id STRING, run_by STRING, sales_through DATE, line_type STRING, line_key STRING, review_reason STRING,
               country STRING, category STRING, style_code STRING, style_name STRING, article STRING, size STRING,
               from_site STRING, from_name STRING, to_site STRING, to_name STRING, qty INT, value_aed DOUBLE,
               engine_reason STRING, current_status STRING, decision STRING, comment STRING)
COMMENT 'Dev: actions in a completed stock movement run that take a store above its tier size max and so need human review, with the current decision and blank decision / comment columns for the reviewer.'
RETURN
WITH run AS (
  SELECT run_id, CASE WHEN triggered_by IN ('app', 'manual') OR triggered_by IS NULL OR trim(triggered_by) = '' THEN 'scheduled' ELSE triggered_by END AS run_by,
         as_of_date AS sales_through
  FROM sports_analytics_test.nike_consolidation_dev.run_stats_history
  WHERE run_id = CASE WHEN lower(trim(run_ref)) IN ('', 'latest') OR run_ref IS NULL
                      THEN (SELECT MAX_BY(run_id, run_ts) FROM sports_analytics_test.nike_consolidation_dev.run_stats_history)
                      ELSE trim(run_ref) END),
nm AS (SELECT store_id, MAX(store_name) AS store_name FROM sports_analytics_test.nike_consolidation_dev.effective_stock GROUP BY store_id),
m AS (
  SELECT h.run_id, 'Store move' AS line_type, 'IBT' AS mt, CONCAT(h.donor_store, '|', h.receiver_store, '|', h.article) AS line_key,
         'Above tier size max' AS review_reason,
         h.country, h.business_category AS category, h.parent_article AS style_code, h.generic_article_name AS style_name, h.article, h.size,
         h.donor_store AS from_site, h.donor_store_name AS from_name, h.receiver_store AS to_site, h.receiver_store_name AS to_name,
         CAST(h.recommended_qty AS INT) AS qty, CAST(ROUND(h.inventory_cost_aed, 0) AS DOUBLE) AS value_aed,
         CONCAT_WS(' · ', CONCAT('Store would hold ', CAST(h.receiver_stock_post_move + COALESCE(h.receiver_intransit, 0) AS INT),
                                 ' of this size; Tier ', h.receiver_tier, ' max is ', CAST(h.receiver_size_max AS INT)),
                   h.movement_note) AS engine_reason
  FROM sports_analytics_test.nike_consolidation_dev.recommendations_history h JOIN run ON run.run_id = h.run_id
  WHERE COALESCE(h.auto_approve, 'Y') = 'N'),
d AS (
  SELECT r.run_id, 'DC line', 'DC_TRANSFER', CONCAT(r.source, '|', r.receiver_store, '|', r.article),
         'Above tier size max',
         r.country, r.category, r.parent_article, r.generic_article_name, r.article, r.size,
         r.source, CAST(NULL AS STRING), r.receiver_store, n.store_name,
         CAST(r.recommended_qty AS INT), CAST(ROUND(r.recommended_qty * r.unit_price_aed, 0) AS DOUBLE),
         CONCAT_WS(' · ', CONCAT('Store would hold ', CAST(COALESCE(r.store_atp, 0) + COALESCE(r.store_intransit, 0) + r.recommended_qty AS INT),
                                 ' of this size; Tier ', r.store_tier, ' max is ', CAST(r.size_max AS INT)),
                   r.reason)
  FROM sports_analytics_test.nike_consolidation_dev.replen_recommendations_history r JOIN run ON run.run_id = r.run_id
  LEFT JOIN nm n ON n.store_id = r.receiver_store
  WHERE r.recommended_qty >= 1 AND r.size_max IS NOT NULL
    AND COALESCE(r.store_atp, 0) + COALESCE(r.store_intransit, 0) + r.recommended_qty > r.size_max),
x AS (
  SELECT run_id, movement_type, line_key, status, qty, reason, mgr_decision
  FROM sports_analytics_test.nike_consolidation_dev.wb_decisions
  QUALIFY ROW_NUMBER() OVER (PARTITION BY run_id, movement_type, line_key ORDER BY decided_at DESC) = 1)
SELECT u.run_id, run.run_by, run.sales_through, u.line_type, u.line_key, u.review_reason, u.country, u.category, u.style_code,
       u.style_name, u.article, u.size, u.from_site, u.from_name, u.to_site, u.to_name, u.qty, u.value_aed, u.engine_reason,
       CASE WHEN x.status IS NULL OR x.mgr_decision = 'SENT_BACK' THEN 'Pending'
            WHEN x.status = 'APPROVED' AND x.qty <> u.qty THEN CONCAT('Approved, qty changed to ', x.qty)
            WHEN x.status = 'APPROVED' THEN 'Approved'
            WHEN x.status = 'REJECTED' THEN 'Rejected'
            WHEN x.status = 'CHANGED' THEN CONCAT('Qty changed to ', x.qty, ', with line manager') ELSE 'Pending' END,
       CASE WHEN x.mgr_decision = 'SENT_BACK' THEN NULL WHEN x.status = 'APPROVED' THEN 'Approve' WHEN x.status = 'REJECTED' THEN 'Reject' END,
       CASE WHEN x.mgr_decision = 'SENT_BACK' THEN NULL ELSE x.reason END
FROM (SELECT * FROM m UNION ALL SELECT * FROM d) u JOIN run ON run.run_id = u.run_id
LEFT JOIN x ON x.run_id = u.run_id AND x.movement_type = u.mt AND x.line_key = u.line_key
