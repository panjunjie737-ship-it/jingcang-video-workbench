import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from .settings import settings


def now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def connect():
    data = settings()['data']
    data.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(data / 'catalog.sqlite3', timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA busy_timeout=30000')
    return connection


@contextmanager
def transaction():
    connection = connect()
    try:
        connection.execute('BEGIN IMMEDIATE')
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def rows(query, params=()):
    connection = connect()
    try:
        return [dict(row) for row in connection.execute(query, params)]
    finally:
        connection.close()


def audit(connection, actor, action, target, detail):
    connection.execute('INSERT INTO audit(actor,action,target,detail,created) VALUES(?,?,?,?,?)',
                       (actor, action, target, json.dumps(detail, ensure_ascii=False), now()))


def init():
    connection = connect()
    connection.execute('PRAGMA journal_mode=WAL')
    connection.executescript('''
    CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,password TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('admin','reviewer','viewer')),active INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),expires REAL);
    CREATE TABLE IF NOT EXISTS device_bindings(
      token TEXT PRIMARY KEY,user_id TEXT NOT NULL REFERENCES users(id),created TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS device_bindings_user ON device_bindings(user_id);
    CREATE TABLE IF NOT EXISTS api_tokens(token TEXT PRIMARY KEY,name TEXT,created TEXT);
    CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY,name TEXT UNIQUE NOT NULL,config TEXT NOT NULL,
      revision INTEGER NOT NULL DEFAULT 1,active_build TEXT,created TEXT);
    CREATE TABLE IF NOT EXISTS sources(id TEXT PRIMARY KEY,path TEXT NOT NULL,original_path TEXT,name TEXT,
      bytes INTEGER NOT NULL,created TEXT);
    CREATE TABLE IF NOT EXISTS source_locations(source_id TEXT REFERENCES sources(id),path TEXT,
      PRIMARY KEY(source_id,path));
    CREATE TABLE IF NOT EXISTS product_sources(product_id TEXT REFERENCES products(id),source_id TEXT REFERENCES sources(id),
      PRIMARY KEY(product_id,source_id));
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,product_id TEXT REFERENCES products(id),kind TEXT NOT NULL,
      status TEXT NOT NULL,payload TEXT NOT NULL,stage TEXT NOT NULL DEFAULT 'queued',done INTEGER DEFAULT 0,
      total INTEGER DEFAULT 0,message TEXT DEFAULT '',created TEXT,started TEXT,finished TEXT,heartbeat TEXT,
      cancel_requested INTEGER DEFAULT 0,attempt INTEGER DEFAULT 1,parent_id TEXT);
    CREATE TABLE IF NOT EXISTS job_events(id INTEGER PRIMARY KEY,job_id TEXT REFERENCES jobs(id),stage TEXT,
      message TEXT,created TEXT);
    CREATE TABLE IF NOT EXISTS assets(id TEXT PRIMARY KEY,product_id TEXT REFERENCES products(id),
      source_id TEXT REFERENCES sources(id),job_id TEXT REFERENCES jobs(id),start REAL,end REAL,duration REAL,
      actual_duration REAL,path TEXT NOT NULL,thumbnail TEXT,sha256 TEXT NOT NULL,predicted_category TEXT,
      confidence REAL,category TEXT,roles TEXT NOT NULL DEFAULT '[]',tags TEXT NOT NULL DEFAULT '[]',
      status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
      quality TEXT NOT NULL DEFAULT 'ok',revision INTEGER NOT NULL DEFAULT 1,created TEXT);
    CREATE INDEX IF NOT EXISTS asset_filter ON assets(product_id,status,category);
    CREATE TABLE IF NOT EXISTS review_events(id INTEGER PRIMARY KEY,asset_id TEXT REFERENCES assets(id),
      actor TEXT,before_json TEXT,after_json TEXT,created TEXT);
    CREATE TABLE IF NOT EXISTS builds(id TEXT PRIMARY KEY,product_id TEXT REFERENCES products(id),
      status TEXT NOT NULL,path TEXT NOT NULL,manifest_hash TEXT NOT NULL,created TEXT,actor TEXT);
    CREATE TABLE IF NOT EXISTS build_assets(build_id TEXT REFERENCES builds(id),asset_id TEXT REFERENCES assets(id),
      snapshot TEXT NOT NULL,PRIMARY KEY(build_id,asset_id));
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,actor TEXT,action TEXT,target TEXT,detail TEXT,created TEXT);
    CREATE TABLE IF NOT EXISTS framework_mappings(
      source_system TEXT NOT NULL, source_product_id TEXT NOT NULL,
      material_product_id TEXT NOT NULL REFERENCES products(id),
      mapping_status TEXT NOT NULL CHECK(mapping_status='confirmed'),
      confirmed_by TEXT NOT NULL, confirmed_at TEXT NOT NULL, evidence TEXT NOT NULL,
      selection_version INTEGER NOT NULL DEFAULT 0,
      PRIMARY KEY(source_system,source_product_id));
    CREATE TABLE IF NOT EXISTS framework_links(
      id TEXT PRIMARY KEY, request_hash TEXT NOT NULL,
      source_system TEXT NOT NULL, source_product_id TEXT NOT NULL,
      material_product_id TEXT NOT NULL REFERENCES products(id), material_revision INTEGER NOT NULL,
      selection_version INTEGER NOT NULL, framework_id TEXT NOT NULL, framework_revision TEXT NOT NULL,
      snapshot TEXT NOT NULL, blockers TEXT NOT NULL, confirmed_by TEXT NOT NULL,
      confirmed_at TEXT NOT NULL, evidence TEXT NOT NULL,
      FOREIGN KEY(source_system,source_product_id) REFERENCES framework_mappings(source_system,source_product_id),
      UNIQUE(source_system,source_product_id,selection_version));
    CREATE INDEX IF NOT EXISTS framework_links_product ON framework_links(material_product_id,confirmed_at);
    ''')
    from .native_library import SCHEMA
    connection.executescript(SCHEMA)
    from .feishu_backflow import SCHEMA as FEISHU_BACKFLOW_SCHEMA
    connection.executescript(FEISHU_BACKFLOW_SCHEMA)
    connection.close()
