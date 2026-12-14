CREATE TABLE IF NOT EXISTS comment_label (
    comment_id TEXT NOT NULL,
    body_hash TEXT NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('human', 'ai')),
    confidence TEXT NOT NULL,
    model TEXT NOT NULL,
    labelled_at TEXT NOT NULL,
    PRIMARY KEY (comment_id, body_hash)
);

CREATE TABLE IF NOT EXISTS comment_label_spend (
    spent_at TEXT NOT NULL,
    cost_usd REAL NOT NULL,
    comments INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS comment_label_spend_by_time
    ON comment_label_spend (spent_at);
