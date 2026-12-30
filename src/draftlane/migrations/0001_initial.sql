CREATE TABLE users (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    roles TEXT NOT NULL  -- space-separated: editor, reviewer, operator
);
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    csrf TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE requests (
    actor TEXT NOT NULL,
    request_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    result_id TEXT NOT NULL,
    PRIMARY KEY (actor, request_key)
);
CREATE TABLE briefs (
    id TEXT PRIMARY KEY,
    content JSONB NOT NULL,  -- validated, including the optional performance summary
    author TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    seq INTEGER GENERATED ALWAYS AS IDENTITY,  -- order of creation
    brief_id TEXT NOT NULL REFERENCES briefs(id),
    requester TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'generating', 'completed', 'failed')),
    attempt INTEGER NOT NULL DEFAULT 0 CHECK (attempt BETWEEN 0 AND 3),
    error_code TEXT,
    provider_mode TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE UNIQUE INDEX one_active_run ON runs(brief_id) WHERE state IN ('queued', 'generating');
CREATE TABLE drafts (
    id TEXT NOT NULL,
    brief_id TEXT NOT NULL REFERENCES briefs(id),
    version INTEGER NOT NULL CHECK (version > 0),
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    fact_ids TEXT NOT NULL,
    performance_note TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_review'
        CHECK (status IN ('pending_review', 'superseded', 'rejected', 'approved')),
    author TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('generated', 'edited')),
    provider_mode TEXT NOT NULL,
    model_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (id, version)
);
CREATE UNIQUE INDEX one_pending_version ON drafts(id) WHERE status = 'pending_review';
CREATE TABLE decisions (
    draft_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    actor TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('approved', 'rejected')),
    reason TEXT,
    at TEXT NOT NULL,
    PRIMARY KEY (draft_id, version),
    FOREIGN KEY (draft_id, version) REFERENCES drafts(id, version),
    CHECK (outcome = 'approved' OR reason IS NOT NULL)
);
CREATE TABLE outbox (
    draft_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    seq INTEGER GENERATED ALWAYS AS IDENTITY,
    file BYTEA NOT NULL,
    output_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (draft_id, version),
    FOREIGN KEY (draft_id, version) REFERENCES decisions(draft_id, version)
);
-- A version's words never change after it is saved. Only its status moves.
CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'draft versions are kept as saved';
END $$;
CREATE TRIGGER drafts_are_immutable
BEFORE UPDATE OF id, version, subject, body, fact_ids, performance_note, content_hash, author ON drafts
FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER drafts_are_kept BEFORE DELETE ON drafts FOR EACH ROW EXECUTE FUNCTION refuse_change();

CREATE FUNCTION require_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM decisions
                   WHERE draft_id = NEW.draft_id AND version = NEW.version AND outcome = 'approved') THEN
        RAISE EXCEPTION 'not approved';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER outbox_needs_approval BEFORE INSERT ON outbox FOR EACH ROW EXECUTE FUNCTION require_approval();
