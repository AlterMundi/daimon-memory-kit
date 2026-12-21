-- Fictional new-core store (daimon-core store.rs schema v1): a Codex conversation.
CREATE TABLE docs(kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind, id));
CREATE TABLE outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files(digest TEXT PRIMARY KEY, body BLOB NOT NULL);
INSERT INTO meta VALUES ('schema','1'),('counter','8');
INSERT INTO docs VALUES
 ('conversation','100:2','{"id":"100:2","owner":"daimon-entry","participants":["100"],"harness":"codex","session":"100:2~1","revision":1,"stop":null,"reachable":[],"arbiter":false}'),
 ('session','100:2~1','{"id":"100:2~1","conversation":"100:2","harness":"codex","native_session":"01a29000-0000-7000-8000-000000000003","revision":1,"state":{"state":"open"}}'),
 ('turn','t-e0000000002','{"id":"t-e0000000002","session":"100:2~1","conversation":"100:2","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1793527200000}}'),
 ('turn','t-e0000000004','{"id":"t-e0000000004","session":"100:2~1","conversation":"100:2","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796378400000}}'),
 ('turn','t-e0000000006','{"id":"t-e0000000006","session":"100:2~1","conversation":"100:2","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796385600000}}'),
 ('turn','t-e0000000008','{"id":"t-e0000000008","session":"100:2~1","conversation":"100:2","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796392800000}}');
