CREATE TABLE attachments(id INTEGER PRIMARY KEY, iid INTEGER, file_id TEXT, name TEXT, seen REAL, path TEXT);
CREATE TABLE calendar_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, occ REAL DEFAULT 0, mark TEXT UNIQUE, key TEXT UNIQUE,
  state TEXT, was TEXT, undo TEXT, at REAL, UNIQUE(event, occ));
CREATE TABLE calendar_jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT, state TEXT, at REAL);
CREATE TABLE corrections(id INTEGER PRIMARY KEY, iid INTEGER, text TEXT, at REAL, given INTEGER DEFAULT 0);
CREATE TABLE desktop_tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, state TEXT DEFAULT 'new', shows INTEGER DEFAULT 0,
  created REAL, changed REAL, result TEXT);
CREATE TABLE desktop_to(id INTEGER PRIMARY KEY, title TEXT, used INTEGER DEFAULT 0);
CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT, photo INTEGER);
CREATE TABLE grants(nonce TEXT PRIMARY KEY, turn TEXT, kind TEXT, folder TEXT, risk TEXT, body TEXT,
  state TEXT DEFAULT 'offered', made REAL, at REAL);
CREATE TABLE inbox(
  id INTEGER PRIMARY KEY, source TEXT, ext_id TEXT UNIQUE, text TEXT,
  status TEXT DEFAULT 'new', message_id INTEGER, created REAL, started REAL, lane TEXT DEFAULT 'main', turn TEXT, title TEXT, dir TEXT, result TEXT, tokens INTEGER DEFAULT 0, progress REAL, told TEXT, reply TEXT, module TEXT, mixed INTEGER DEFAULT 0, seen INTEGER DEFAULT 0);
CREATE TABLE inbox_debts(
  id INTEGER PRIMARY KEY, side TEXT, chat TEXT, who TEXT, what TEXT, quote TEXT, msg INTEGER, since REAL, due TEXT, check_at REAL,
  state TEXT, hint TEXT DEFAULT '', nudged INTEGER DEFAULT 0, last_nudge REAL, closed REAL, origin TEXT, UNIQUE(chat, msg, side));
CREATE TABLE inbox_drafts(
  id INTEGER PRIMARY KEY, sid INTEGER, chat TEXT, who TEXT, reply_to INTEGER, last INTEGER, text TEXT, more TEXT,
  random_id INTEGER UNIQUE, state TEXT, made REAL, due REAL, sent REAL);
CREATE TABLE inbox_signals(
  id INTEGER PRIMARY KEY, kind TEXT, key TEXT UNIQUE, chat TEXT, who TEXT, title TEXT, body TEXT,
  ts REAL, created REAL, state TEXT, unread INTEGER DEFAULT 1, what TEXT, why TEXT, step TEXT, sent REAL, fb TEXT);
CREATE TABLE judged2(k TEXT PRIMARY KEY, verdict TEXT, why TEXT, what TEXT, risk TEXT, at REAL);
CREATE TABLE kv(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE outbox(id INTEGER PRIMARY KEY, text TEXT, buttons TEXT, html INTEGER DEFAULT 0);
CREATE TABLE passed(at REAL, turn TEXT, what TEXT);
CREATE TABLE perms(nonce TEXT PRIMARY KEY, turn TEXT, key TEXT, state TEXT DEFAULT 'open', alive REAL);
CREATE TABLE places(
  chat TEXT PRIMARY KEY, name TEXT, state TEXT, made REAL, manner TEXT DEFAULT '', about TEXT DEFAULT '', project TEXT DEFAULT '',
  root TEXT DEFAULT '', digest TEXT DEFAULT '', pause REAL DEFAULT 0, last INTEGER DEFAULT 0);
CREATE TABLE places_facts(id INTEGER PRIMARY KEY, chat TEXT, fact TEXT, who_id INTEGER, who TEXT, msg INTEGER, at REAL);
CREATE TABLE places_log(
  id INTEGER PRIMARY KEY, chat TEXT, msg INTEGER, kind TEXT, state TEXT, thread INTEGER, who_id INTEGER, who TEXT, text TEXT DEFAULT '',
  more TEXT DEFAULT '{}', answer TEXT DEFAULT '', sent INTEGER, asked INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, at REAL, due REAL DEFAULT 0);
CREATE TABLE plaud_asks(id INTEGER PRIMARY KEY, file_id TEXT UNIQUE, text TEXT, created REAL);
CREATE TABLE plaud_notes(
  id INTEGER PRIMARY KEY, file_id TEXT UNIQUE, at REAL, sec INTEGER, next_try REAL, tries INTEGER DEFAULT 0,
  kind TEXT, title TEXT, gist TEXT, points TEXT, told TEXT, created REAL);
CREATE TABLE plaud_recs(file_id TEXT PRIMARY KEY, state TEXT, first_seen REAL);
CREATE TABLE reminders(id INTEGER PRIMARY KEY, due REAL, text TEXT);
CREATE TABLE routines(id INTEGER PRIMARY KEY, rule TEXT, words TEXT, text TEXT, state TEXT DEFAULT 'on',
  next REAL, last REAL, fails INTEGER DEFAULT 0, made REAL, name TEXT DEFAULT '', gone REAL, why TEXT DEFAULT '');
CREATE TABLE scout_ideas(
  id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, fp TEXT, kind TEXT, folder TEXT, title TEXT, what TEXT, why TEXT, step TEXT,
  state TEXT, created REAL, sent REAL, later REAL, reminded INTEGER DEFAULT 0, fb TEXT, UNIQUE(key, fp));
CREATE TABLE scout_seen(
  key TEXT PRIMARY KEY, mtime REAL, fp TEXT, kind TEXT, folder TEXT, ready REAL, state TEXT);
CREATE TABLE scout_sites(
  target TEXT, key TEXT, folder TEXT, owner INTEGER, work INTEGER, total INTEGER, at REAL, judged REAL DEFAULT 0,
  PRIMARY KEY(target, key));
CREATE TABLE scout_tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, why TEXT, rule TEXT, folder TEXT DEFAULT '', origin TEXT, state TEXT, added REAL,
  until REAL DEFAULT 0, next REAL DEFAULT 0, last REAL DEFAULT 0, memo TEXT DEFAULT '', silent INTEGER DEFAULT 0,
  slow INTEGER DEFAULT 1, busy TEXT DEFAULT '', fails INTEGER DEFAULT 0);
CREATE TABLE scout_watch(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, target TEXT, host TEXT, why TEXT, origin TEXT, state TEXT, added REAL,
  next REAL DEFAULT 0, last REAL DEFAULT 0, text TEXT DEFAULT '', fails INTEGER DEFAULT 0, first REAL DEFAULT 0, since REAL DEFAULT 0,
  oks INTEGER DEFAULT 0, back REAL DEFAULT 0, down INTEGER DEFAULT 0, told INTEGER DEFAULT 0, cert REAL DEFAULT 0,
  UNIQUE(kind, target));
CREATE TABLE spend(day TEXT, what TEXT, brain TEXT, link TEXT, model TEXT, runs INTEGER DEFAULT 0, failed INTEGER DEFAULT 0,
  input INTEGER DEFAULT 0, cache_write INTEGER DEFAULT 0, cache_read INTEGER DEFAULT 0, output INTEGER DEFAULT 0, usd REAL,
  PRIMARY KEY(day,what,brain,link,model));
CREATE TABLE voices(ext_id TEXT PRIMARY KEY, file_id TEXT, source TEXT, message_id INTEGER,
  state TEXT DEFAULT 'pending', first_seen REAL);
