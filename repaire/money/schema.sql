CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    status TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    referral TEXT NOT NULL DEFAULT '',  -- the link or the code given to a friend who wants to join
    referral_mine TEXT NOT NULL DEFAULT '',  -- what it brings to me, then to the friend
    referral_friend TEXT NOT NULL DEFAULT '',
    referral_terms TEXT NOT NULL DEFAULT '',
    referral_page TEXT NOT NULL DEFAULT '',  -- where the platform shows my link
    referral_picks TEXT NOT NULL DEFAULT '',  -- the ETFs of my plan, one on each line
    referral_rank INTEGER,  -- its place in the list, the platforms without one come last
    rate REAL,
    monthly REAL,
    minimum REAL,
    automatic INTEGER NOT NULL DEFAULT 0,
    target TEXT NOT NULL DEFAULT '',
    next_step TEXT NOT NULL DEFAULT '',
    next_date TEXT,
    notes TEXT NOT NULL DEFAULT ''
);

-- What an account was worth on a day, and the money added (or taken out, when
-- negative) since the entry before. The first entry counts entirely as money added.
CREATE TABLE IF NOT EXISTS entries (
    account_id INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    value REAL NOT NULL,
    added REAL NOT NULL DEFAULT 0,
    example INTEGER NOT NULL DEFAULT 0,  -- invented, until real values replace it
    PRIMARY KEY (account_id, day)
);

-- Which account receives the balance of a bank account read by Powens: the day of the first
-- reading, and the time of the last one.
CREATE TABLE IF NOT EXISTS bank_links (
    bank_account INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL UNIQUE REFERENCES accounts (id) ON DELETE CASCADE,
    since TEXT,
    read_at TEXT
);

-- The shares held on an account at its last reading, with their last known price.
CREATE TABLE IF NOT EXISTS holdings (
    account_id INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    isin TEXT NOT NULL,
    label TEXT NOT NULL,
    quantity REAL NOT NULL,
    price REAL NOT NULL,
    PRIMARY KEY (account_id, isin)
);

-- A typical month: what comes in (section "Income") and what is spent.
CREATE TABLE IF NOT EXISTS month_lines (
    id INTEGER PRIMARY KEY,
    section TEXT NOT NULL,
    label TEXT NOT NULL,
    amount REAL NOT NULL,
    color TEXT NOT NULL DEFAULT '',  -- such as #338ced, empty for the one of its section
    emoji TEXT NOT NULL DEFAULT ''
);

-- Things to do, with the day to check them. The next step of an account is stored with it, and
-- comes here once done.
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    due TEXT,
    done_on TEXT,
    account_id INTEGER REFERENCES accounts (id) ON DELETE CASCADE
);

-- What is known about a task, or about the next step of an account. A step also has a day to
-- check it, such as when a withdrawal should have arrived.
CREATE TABLE IF NOT EXISTS details (
    task_id INTEGER UNIQUE REFERENCES tasks (id) ON DELETE CASCADE,
    account_id INTEGER UNIQUE REFERENCES accounts (id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    upcoming TEXT NOT NULL,
    notes TEXT NOT NULL,
    check_on TEXT,
    CHECK ((task_id IS NULL) <> (account_id IS NULL))
);
