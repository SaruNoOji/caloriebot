-- Initial schema. See docs/PROJECT.md §5.

CREATE TABLE users (
    telegram_id     INTEGER PRIMARY KEY,
    name            TEXT NOT NULL DEFAULT '',
    day_start_hour  INTEGER NOT NULL DEFAULT 5 CHECK (day_start_hour BETWEEN 0 AND 12),
    goal_kcal       REAL,
    goal_protein    REAL,
    goal_fat        REAL,
    goal_carbs      REAL,
    active_dish_id  INTEGER REFERENCES dishes(id),
    pending_json    TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE products (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    brand            TEXT,
    variant          TEXT,
    state            TEXT NOT NULL DEFAULT 'na' CHECK (state IN ('raw', 'cooked', 'na')),
    basis            TEXT NOT NULL DEFAULT 'g' CHECK (basis IN ('g', 'ml')),
    kcal             REAL NOT NULL CHECK (kcal >= 0),
    protein          REAL NOT NULL CHECK (protein >= 0),
    fat              REAL NOT NULL CHECK (fat >= 0),
    carbs            REAL NOT NULL CHECK (carbs >= 0),
    density_g_per_ml REAL CHECK (density_g_per_ml IS NULL OR density_g_per_ml > 0),
    piece_weight_g   REAL CHECK (piece_weight_g IS NULL OR piece_weight_g > 0),
    barcode          TEXT UNIQUE,
    source           TEXT NOT NULL CHECK (source IN ('label', 'off', 'usda', 'manual', 'estimate')),
    source_ref       TEXT,
    trust            TEXT NOT NULL CHECK (trust IN ('verified', 'external', 'approximate')),
    name_key         TEXT NOT NULL,
    created_by       INTEGER,
    created_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    archived         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX ix_products_name_key ON products(name_key);

CREATE TABLE product_aliases (
    alias       TEXT NOT NULL,
    product_id  INTEGER NOT NULL REFERENCES products(id),
    PRIMARY KEY (alias, product_id)
);

CREATE TABLE dishes (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('cooking', 'done', 'archived')),
    started_by         INTEGER NOT NULL,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    final_weight_g     REAL CHECK (final_weight_g IS NULL OR final_weight_g > 0),
    final_weight_kind  TEXT CHECK (final_weight_kind IN ('measured', 'estimated')),
    raw_weight_g       REAL,
    total_kcal         REAL,
    total_protein      REAL,
    total_fat          REAL,
    total_carbs        REAL
);

CREATE TABLE dish_ingredients (
    id           INTEGER PRIMARY KEY,
    dish_id      INTEGER NOT NULL REFERENCES dishes(id),
    product_id   INTEGER REFERENCES products(id),
    name         TEXT NOT NULL,
    amount       REAL NOT NULL CHECK (amount <> 0),
    unit         TEXT NOT NULL CHECK (unit IN ('g', 'ml')),
    grams        REAL,
    kcal         REAL NOT NULL,
    protein      REAL NOT NULL,
    fat          REAL NOT NULL,
    carbs        REAL NOT NULL,
    approximate  INTEGER NOT NULL DEFAULT 0,
    added_by     INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    deleted_at   TEXT
);
CREATE INDEX ix_ingredients_dish ON dish_ingredients(dish_id);

CREATE TABLE diary_entries (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(telegram_id),
    eaten_at     TEXT NOT NULL,
    local_date   TEXT NOT NULL,
    product_id   INTEGER REFERENCES products(id),
    dish_id      INTEGER REFERENCES dishes(id),
    name         TEXT NOT NULL,
    amount       REAL NOT NULL CHECK (amount > 0),
    unit         TEXT NOT NULL CHECK (unit IN ('g', 'ml')),
    kcal         REAL NOT NULL,
    protein      REAL NOT NULL,
    fat          REAL NOT NULL,
    carbs        REAL NOT NULL,
    approximate  INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    deleted_at   TEXT,
    CHECK (product_id IS NULL OR dish_id IS NULL)
);
CREATE INDEX ix_diary_user_date ON diary_entries(user_id, local_date);
CREATE INDEX ix_diary_dish ON diary_entries(dish_id);

CREATE TABLE inbox (
    id                   INTEGER PRIMARY KEY,
    chat_id              INTEGER NOT NULL,
    message_id           INTEGER NOT NULL,
    user_id              INTEGER NOT NULL,
    media_group_id       TEXT,
    text                 TEXT,
    photo_file_ids       TEXT,
    reply_to_message_id  INTEGER,
    received_at          TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'failed')),
    error                TEXT,
    UNIQUE (chat_id, message_id)
);
CREATE INDEX ix_inbox_status ON inbox(status, user_id);

CREATE TABLE action_log (
    id              INTEGER PRIMARY KEY,
    user_id         INTEGER NOT NULL,
    kind            TEXT NOT NULL,
    entity          TEXT NOT NULL,
    entity_id       INTEGER,
    before_json     TEXT,
    after_json      TEXT,
    bot_message_id  INTEGER,
    created_at      TEXT NOT NULL,
    undone_at       TEXT
);
CREATE INDEX ix_action_user ON action_log(user_id, id);
CREATE INDEX ix_action_msg ON action_log(bot_message_id);

CREATE TABLE ai_usage (
    id             INTEGER PRIMARY KEY,
    created_at     TEXT NOT NULL,
    user_id        INTEGER,
    model          TEXT NOT NULL,
    purpose        TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd       REAL NOT NULL DEFAULT 0,
    ok             INTEGER NOT NULL
);
CREATE INDEX ix_ai_usage_created ON ai_usage(created_at);

CREATE TABLE meta (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
