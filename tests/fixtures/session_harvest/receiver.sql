-- The receiving Gateway's own tables (DaimonApp store schema, only the columns the
-- effective-target query reads) on top of gateway.sql: chat 100, owner 100, general 8.
ALTER TABLE sessions ADD COLUMN chat_id INTEGER NOT NULL DEFAULT 100;
ALTER TABLE sessions ADD COLUMN thread_id INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN creator_user_id INTEGER NOT NULL DEFAULT 100;
ALTER TABLE sessions ADD COLUMN codex_thread_id TEXT;
ALTER TABLE sessions ADD COLUMN force_fresh_thread INTEGER NOT NULL DEFAULT 0;
UPDATE sessions SET thread_id = id + 10, codex_thread_id = 'native-' || id;
CREATE TABLE users(tg_user_id INTEGER PRIMARY KEY, allowed INTEGER NOT NULL);
INSERT INTO users VALUES (100, 1);
CREATE TABLE interaction_creations(id TEXT PRIMARY KEY, doc TEXT NOT NULL);
CREATE TABLE interaction_enrollments(creation_id TEXT NOT NULL, session_id INTEGER NOT NULL, human_id INTEGER NOT NULL,
  entry_chat INTEGER NOT NULL, entry_topic INTEGER NOT NULL, target_topic INTEGER NOT NULL, name TEXT NOT NULL);
CREATE TABLE new_topic_harness(session_id INTEGER PRIMARY KEY, harness TEXT NOT NULL, recorded_at TEXT NOT NULL);
CREATE TABLE bot_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE session_archive(session_id INTEGER PRIMARY KEY, archived INTEGER NOT NULL);
