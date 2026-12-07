CREATE EXTENSION IF NOT EXISTS vector;

-- One row per downloaded docs page.
CREATE TABLE IF NOT EXISTS documents (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    url        text NOT NULL UNIQUE,
    path       text NOT NULL,
    title      text NOT NULL,
    section    text NOT NULL,
    sha256     text NOT NULL,
    fetched_at timestamptz NOT NULL
);

-- One row per chunk. 384 is the vector size of the embedding model.
CREATE TABLE IF NOT EXISTS chunks (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    document_id     bigint NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    chunk_index     integer NOT NULL,
    heading_path    text NOT NULL,
    content         text NOT NULL,
    token_count     integer NOT NULL,
    source_url      text NOT NULL,
    embedding       vector(384) NOT NULL,
    embedding_model text NOT NULL,
    -- Keyword search over the heading path and the content. Heading words get
    -- weight A so a match there ranks above the same word in the body (B).
    search_tsv      tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', heading_path), 'A') ||
        setweight(to_tsvector('english', content), 'B')
    ) STORED,
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS chunks_search_tsv_idx ON chunks USING gin (search_tsv);
