-- Fictional new-core store (daimon-core store.rs schema v1): a Claude conversation
-- renewed once, so its first native session is archived.
CREATE TABLE docs(kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind, id));
CREATE TABLE outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files(digest TEXT PRIMARY KEY, body BLOB NOT NULL);
INSERT INTO meta VALUES ('schema','1'),('counter','15');
INSERT INTO docs VALUES
 ('conversation','100:1','{"id":"100:1","owner":"daimon-entry","participants":["100"],"harness":"claude","session":"100:1~2","revision":2,"stop":null,"reachable":[],"arbiter":false,"home_surface":"telegram"}'),
 ('session','100:1~1','{"id":"100:1~1","conversation":"100:1","harness":"claude","native_session":"aaaaaaaa-0000-4000-8000-000000000001","revision":1,"state":{"state":"archived"}}'),
 ('session','100:1~2','{"id":"100:1~2","conversation":"100:1","harness":"claude","native_session":"bbbbbbbb-0000-4000-8000-000000000002","revision":2,"state":{"state":"open"}}'),
 ('turn','t-e0000000002','{"id":"t-e0000000002","session":"100:1~1","conversation":"100:1","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796374800000}}'),
 ('turn','t-e0000000003','{"id":"t-e0000000003","session":"100:1~1","conversation":"100:1","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796378400000}}'),
 ('turn','t-e0000000010','{"id":"t-e0000000010","session":"100:1~2","conversation":"100:1","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796382000000}}'),
 ('turn','t-e0000000011','{"id":"t-e0000000011","session":"100:1~2","conversation":"100:1","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"refused_before_work"},"at":1796385600000}}'),
 ('turn','t-e0000000012','{"id":"t-e0000000012","session":"100:1~2","conversation":"100:1","kind":{"kind":"continuation"},"state":{"state":"finished","result":{"result":"completed","parts":[]},"at":1796389200000}}'),
 ('turn','t-e0000000013','{"id":"t-e0000000013","session":"100:1~2","conversation":"100:1","kind":{"kind":"originals"},"state":{"state":"finished","result":{"result":"interrupted"},"at":1796392800000}}'),
 ('turn','t-e0000000014','{"id":"t-e0000000014","session":"100:1~2","conversation":"100:1","kind":{"kind":"originals"},"state":{"state":"running"},"started_at":1796396400000}'),
 ('original','o-e0000000009','{"id":"o-e0000000009","conversation":"100:1","text":"not read by the harvest"}');
