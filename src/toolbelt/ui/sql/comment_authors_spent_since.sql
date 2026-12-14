SELECT COALESCE(SUM(cost_usd), 0.0) FROM comment_label_spend WHERE spent_at >= ?
