CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE accounts (
    tenant_id text PRIMARY KEY, name text, plan text NOT NULL, region text,
    storage_used_gib int, storage_limit_gib int
);
CREATE TABLE users (
    user_id text PRIMARY KEY, tenant_id text REFERENCES accounts
);
CREATE TABLE services (
    region text, service_id text, status text, description text, incident_id text,
    PRIMARY KEY (region, service_id)
);
CREATE TABLE tickets (
    ticket_id text PRIMARY KEY, user_id text REFERENCES users,
    text text NOT NULL, status text NOT NULL, proposal_id uuid UNIQUE,
    subject text, service_id text, priority text
);

CREATE TABLE chunks (
    document_id text, version int, chunk_id int, title text, kind text,
    text text, embedding vector, PRIMARY KEY (document_id, version, chunk_id)
);
CREATE TABLE memory (
    user_id text REFERENCES users, key text, value text, revision uuid NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE memory_index (
    user_id text, key text, revision uuid NOT NULL, embedding vector,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE dialogs (
    user_id text REFERENCES users, dialog text, PRIMARY KEY (user_id, dialog)
);
CREATE TABLE messages (
    id bigserial PRIMARY KEY, user_id text, dialog text, role text, content text,
    facts uuid[] NOT NULL DEFAULT '{}',
    FOREIGN KEY (user_id, dialog) REFERENCES dialogs
);
CREATE TABLE requests (
    request_id uuid PRIMARY KEY, user_id text, dialog text, state text,
    version jsonb, trace jsonb, first_ms real, total_ms real,
    started_at timestamptz DEFAULT now(),
    FOREIGN KEY (user_id, dialog) REFERENCES dialogs
);
CREATE UNIQUE INDEX one_chat ON requests(user_id, dialog) WHERE state = 'running';

CREATE TABLE proposals (
    proposal_id uuid PRIMARY KEY, user_id text, dialog text, text text NOT NULL,
    state text DEFAULT 'draft', ticket_id text, confirm_key text,
    FOREIGN KEY (user_id, dialog) REFERENCES dialogs
);
