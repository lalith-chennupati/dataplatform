WITH metrics AS (
    SELECT
        (SELECT count(*) FROM ${env}_ml_consumption.churn_features) AS feat_cnt,
        (SELECT count(*) FROM ${env}_ml_consumption.churn_features WHERE as_of_date > current_date) AS future_feats,
        (SELECT count(*) FROM ${env}_ml_consumption.churn_features
         WHERE region IS NULL OR segment IS NULL OR days_since_last_order IS NULL) AS null_feats,
        (SELECT count(*) FROM ${env}_ml_consumption.churn_scores) AS score_cnt,
        (SELECT count(*) FROM ${env}_ml_consumption.churn_scores
         WHERE churn_prob < 0.0 OR churn_prob > 1.0 OR churn_prob IS NULL) AS bad_probs,
        (SELECT count(*) FROM ${env}_ml_consumption.churn_scores
         WHERE feature_snapshot_id IS NULL) AS missing_snap
)
SELECT 'no_future_dated_features', future_feats = 0 AND feat_cnt > 0 FROM metrics
UNION ALL
SELECT 'feature_null_rate_within_threshold',
       CASE WHEN feat_cnt = 0 THEN false
            ELSE (100.0 * null_feats / feat_cnt) <= ${max_feature_null_pct}
       END FROM metrics
UNION ALL
SELECT 'scores_cover_all_feature_customers', score_cnt = feat_cnt AND score_cnt > 0 FROM metrics
UNION ALL
SELECT 'scores_in_valid_probability_range', bad_probs = 0 FROM metrics
UNION ALL
SELECT 'scores_pinned_to_feature_snapshot', missing_snap = 0 FROM metrics
