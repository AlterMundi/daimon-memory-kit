-- Fictional new-core store (daimon-core store.rs schema v1): an Antigravity conversation with one new turn.
CREATE TABLE docs(kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind, id));
CREATE TABLE outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files(digest TEXT PRIMARY KEY, body BLOB NOT NULL);
INSERT INTO meta VALUES ('schema','1'),('counter','3');
INSERT INTO docs VALUES
 ('conversation','100:3','{"id":"100:3","owner":"daimon-entry","participants":["100"],"harness":"antigravity","session":"100:3~1","revision":1,"stop":null,"reachable":[],"arbiter":false}'),
 ('session','100:3~1','{"id":"100:3~1","conversation":"100:3","harness":"antigravity","native_session":"cccccccc-0000-4000-8000-000000000004","revision":1,"state":{"state":"open"}}'),
 ('turn','t-e0000000002','{"id":"t-e0000000002","session":"100:3~1","conversation":"100:3","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796389200000}}');
