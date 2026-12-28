-- Skema SQLite Edge Service Store-and-Forward Buffer (Kelompok 4)
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;

CREATE TABLE IF NOT EXISTS buffer_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_id TEXT NOT NULL,
    jenis_pesan TEXT NOT NULL CHECK (jenis_pesan IN ('ringkasan', 'anomali')),
    seq INTEGER NOT NULL,
    topic TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'synced')),
    created_at INTEGER NOT NULL,
    synced_at INTEGER,
    UNIQUE(node_id, jenis_pesan, seq)
);

CREATE INDEX IF NOT EXISTS idx_buffer_status_seq
    ON buffer_queue (status, seq ASC, id ASC);
