"""SQLite trace store: every tool call, its target, latency, effect, and a thumbnail on disk."""
import json
import os
import sqlite3
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "traces")

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
  id INTEGER PRIMARY KEY, started REAL, client TEXT, udid TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS step (
  id INTEGER PRIMARY KEY, session_id INTEGER REFERENCES session(id), ts REAL, tool TEXT,
  args TEXT, target_label TEXT, target_type TEXT, x REAL, y REAL, ok INTEGER, error TEXT,
  latency_ms REAL, changed REAL, fg_before TEXT, fg_after TEXT, frame_path TEXT);
CREATE TABLE IF NOT EXISTS trial (
  id INTEGER PRIMARY KEY, suite TEXT, task TEXT, agent TEXT, started REAL, seconds REAL,
  steps INTEGER, success INTEGER, oracle_detail TEXT, session_id INTEGER, excluded TEXT);
CREATE INDEX IF NOT EXISTS step_session ON step(session_id);
"""


class Trace:
    def __init__(self, client="unknown", udid="", path=None):
        os.makedirs(os.path.join(ROOT, "frames"), exist_ok=True)
        self.db = sqlite3.connect(path or os.path.join(ROOT, "ipadpilot.sqlite"), check_same_thread=False)
        self.db.executescript(SCHEMA)
        cur = self.db.execute("INSERT INTO session(started, client, udid) VALUES (?,?,?)",
                              (time.time(), client, udid))
        self.session = cur.lastrowid
        self.db.commit()

    def step(self, tool, args, ok, error=None, target=None, xy=(None, None), latency_ms=None,
             changed=None, fg_before=None, fg_after=None, frame=None):
        path = None
        if frame is not None:
            path = os.path.join(ROOT, "frames", f"s{self.session}_{int(time.time() * 1000)}.jpg")
            frame.convert("RGB").resize((frame.width // 2, frame.height // 2)).save(path, quality=70)
        self.db.execute(
            "INSERT INTO step(session_id, ts, tool, args, target_label, target_type, x, y, ok, error,"
            " latency_ms, changed, fg_before, fg_after, frame_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.session, time.time(), tool, json.dumps(args), (target or {}).get("label"),
             (target or {}).get("type"), xy[0], xy[1], int(ok), error, latency_ms, changed,
             fg_before, fg_after, path))
        self.db.commit()
