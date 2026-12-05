-- Minimal fictional Gateway store: only the columns the harvest reads.
CREATE TABLE sessions(id INTEGER PRIMARY KEY, session_title TEXT, busy INTEGER NOT NULL DEFAULT 0);
CREATE TABLE turns(id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, status TEXT NOT NULL,
                   started_at TEXT, completed_at TEXT);
INSERT INTO sessions VALUES (1,'General',0),(2,'Refactor',1),(3,'Quiet',0),(4,'SabioGPT',0),(5,'Sueño',0),(6,'Lonely',0);
INSERT INTO turns VALUES
 (10,1,'completed','2026-12-04T10:00:00Z','2026-12-04T10:05:00.123456789+00:00'),
 (11,1,'completed','2026-12-04T11:00:00Z','2026-12-04T11:02:00+00:00'),
 (12,1,'failed','2026-12-04T12:00:00Z','2026-12-04T12:01:00+00:00'),
 (20,2,'completed','2026-12-04T09:00:00Z','2026-12-04T09:30:00+00:00'),
 (21,2,'completed','2026-12-04T13:00:00Z','2026-12-04T13:30:00+00:00'),
 (22,2,'completed','2026-12-04T14:00:00Z','2026-12-04T14:30:00+00:00'),
 (23,2,'running','2026-12-05T01:00:00Z',NULL),
 (40,4,'completed','2026-12-04T08:00:00Z','2026-12-04T08:01:00+00:00'),
 (41,4,'completed','2026-12-04T08:10:00Z','2026-12-04T08:11:00+00:00'),
 (50,5,'completed','2026-12-04T03:00:00Z','2026-12-04T03:01:00+00:00'),
 (51,5,'completed','2026-12-04T03:10:00Z','2026-12-04T03:11:00+00:00'),
 (60,6,'completed','2026-12-04T07:00:00Z','2026-12-04T07:01:00+00:00');
