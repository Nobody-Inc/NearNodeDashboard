"""Peer impact: flags peers whose connection was followed by the node's performance getting worse.

For every peer join (from peer_events), once `window` minutes have passed, each performance signal
is compared across three spans:

    baseline   [join - lookback, join - PRE_SEC)   how the node was doing
    pre        [join - PRE_SEC, join)               must still look like the baseline: a drop that
                                                    began before the peer connected isn't its doing
    after      [join, join + window)                must be clearly worse than the baseline

and the peer must have stayed connected for at least half of the window. A signal is "worse" when
it moved the wrong way by both an absolute amount and a ratio (SIGNALS), so noise on a near-zero
value doesn't count.

This shows timing, not cause: anything that happened at the same moment looks the same. To keep
that honest, each incident records how many other peers joined within CO_JOIN_SEC (with several,
the incident is "ambiguous" and never alerts by itself), and when a flagged peer later leaves, the
same signal is checked again. It counts as "recovered" only if the node was still slow right up to
the moment the peer left and got better once it was gone; a slowdown that ended on its own while
the peer stayed is recorded as such and says nothing against the peer. Alerts only fire for peers
that are connected now and either did this more than once or the node recovered after they left a
previous time."""

import time
from collections import namedtuple

from dashboard.core.alerts import alert
from dashboard.core.storage import DATA_GEN, db_connect

Signal = namedtuple("Signal", "key label table col abs_worse ratio unit")

# Signals where a higher value is worse. abs_worse and ratio must both be exceeded.
SIGNALS = [
    Signal("missed", "Missed blocks/chunks/endorsements", "near", None, 2.0, 2.0, "%"),
    Signal("block_lag", "Block lag", "near", "block_lag_sec", 5.0, 2.0, "s"),
    Signal("rpc_latency", "RPC latency", "near", "rpc_latency_ms", 200.0, 2.0, "ms"),
    Signal("endorse_reject", "Rejected chunk endorsements", "neard", "endorse_reject_pct", 2.0, 2.0, "%"),
    Signal("witness_rtt", "State witness round trip", "neard", "witness_rtt_ms", 100.0, 1.5, "ms"),
    Signal("block_processing", "Block processing time", "neard", "block_processing_ms", 100.0, 1.5, "ms"),
    Signal("finality_lag", "Finality lag", "neard", "finality_lag_blocks", 3.0, 2.0, "blocks"),
    Signal("peer_ping", "Median peer ping", "ping_rounds", "median_ms", 30.0, 1.5, "ms"),
]
SIGNAL_BY_KEY = {s.key: s for s in SIGNALS}

PRE_SEC = 300            # the last 5 minutes before a join must not already be degraded
MIN_LOOKBACK_SEC = 1800  # baseline span: at least 30 minutes (or twice the window)
MIN_SAMPLES = 3          # per span, for averaged signals
MIN_EXPECTED = 5         # duties expected in a span before a missed % means anything
CO_JOIN_SEC = 120        # other joins this close to the join make it ambiguous...
AMBIGUOUS_CO_JOINS = 3   # ...from this many on
RECOVERED_SHARE = 0.5    # after the peer left, the signal fell back at least this share of the rise
# peer_impact.recovered: 1 = got better once the peer left; 0 = still slow after it left;
# -1 = the slowdown had already ended before the peer left (says nothing either way); NULL = no data.
RECOVERED, NOT_RECOVERED, ENDED_BEFORE_LEAVE = 1, 0, -1
STARTUP_LOOKBACK_SEC = 2 * 3600   # on start, (re)evaluate joins this far back (idempotent)
ALERT_HISTORY_SEC = 24 * 3600     # incidents counted for alerts
MAX_PEER_ALERTS = 5

SCHEMA = [
    # One row per (join, signal) that got worse after the join. ts = the join time.
    """CREATE TABLE IF NOT EXISTS peer_impact (
    ts REAL, peer_id TEXT, ip TEXT, account_id TEXT, signal TEXT,
    baseline REAL, after REAL, co_joins INTEGER,
    left_ts REAL, after_leave REAL, recovered INTEGER,
    PRIMARY KEY (ts, peer_id, signal))""",
    "CREATE INDEX IF NOT EXISTS peer_impact_peer ON peer_impact (peer_id, ts)",
]
RETENTION = ["DELETE FROM peer_impact WHERE ts < ?"]


def times(n):
    return "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def is_worse(sig, base, value):
    return base is not None and value is not None and value - base >= sig.abs_worse and value >= base * sig.ratio


def signal_value(conn, sig, t0, t1):
    """The signal over [t0, t1), or None without enough data."""
    if sig.key == "missed":
        return missed_pct(conn, t0, t1)
    avg, n = conn.execute(f"SELECT AVG({sig.col}), COUNT({sig.col}) FROM {sig.table} WHERE ts >= ? AND ts < ?",
                          (t0, t1)).fetchone()
    return float(avg) if n >= MIN_SAMPLES and isinstance(avg, (int, float)) else None


def missed_pct(conn, t0, t1):
    """Share of the duties expected within [t0, t1) that weren't produced, from the growth of the
    per-epoch produced/expected counters. None across an epoch change (the counters restart)."""
    kinds = ("blocks", "chunks", "endorsements")
    cols = ",".join(f"MIN({k}_produced), MAX({k}_produced), MIN({k}_expected), MAX({k}_expected)" for k in kinds)
    r = conn.execute(f"SELECT MIN(epoch_height), MAX(epoch_height), {cols} FROM near WHERE ts >= ? AND ts < ?",
                     (t0, t1)).fetchone()
    if r is None or r[0] is None or r[0] != r[1]:
        return None
    produced = expected = 0.0
    for i in range(len(kinds)):
        p0, p1, e0, e1 = r[2 + 4 * i: 6 + 4 * i]
        if None not in (p0, p1, e0, e1):
            produced += p1 - p0
            expected += e1 - e0
    if expected < MIN_EXPECTED:
        return None
    return max(0.0, (expected - produced) / expected * 100)


class PeerImpact:
    def __init__(self, config):
        self.config = config
        self.checked_until = None   # joins up to this time have been evaluated
        self.status = {"last_run": None, "error": None, "evaluated": 0}

    def window_sec(self):
        return int(self.config.get("peer_impact_window_minutes")) * 60

    def enabled(self):
        return bool(self.config.get("peer_impact_enabled") and self.config.get("collect_peers"))

    # ---------------------------------------------------------------- evaluation
    def evaluate(self, conn, now=None):
        now = time.time() if now is None else now
        window = self.window_sec()
        lookback = max(MIN_LOOKBACK_SEC, 2 * window)
        until = now - window
        start = self.checked_until if self.checked_until is not None else now - STARTUP_LOOKBACK_SEC
        joins = conn.execute("SELECT ts, peer_id, ip, account_id FROM peer_events "
                             "WHERE event = 'join' AND ts > ? AND ts <= ? ORDER BY ts", (start, until)).fetchall()
        rows = []
        for ts, pid, ip, account in joins:
            rows += self._evaluate_join(conn, ts, pid, ip, account, window, lookback)
        if rows:
            conn.executemany("INSERT OR IGNORE INTO peer_impact (ts, peer_id, ip, account_id, signal, baseline, after, "
                             "co_joins) VALUES (?,?,?,?,?,?,?,?)", rows)
        changed = self._check_recovery(conn, now, window)
        conn.commit()
        if rows or changed:
            DATA_GEN.bump()
        self.checked_until = max(start, until)
        self.status = {"last_run": now, "error": None, "evaluated": len(joins)}
        return rows

    def _evaluate_join(self, conn, ts, pid, ip, account, window, lookback):
        # The peer must have stayed for at least half the window.
        left = conn.execute("SELECT MIN(ts) FROM peer_events WHERE peer_id = ? AND event = 'leave' AND ts > ? AND ts < ?",
                            (pid, ts, ts + window / 2)).fetchone()[0]
        if left is not None:
            return []
        out, co_joins = [], None
        for sig in SIGNALS:
            base = signal_value(conn, sig, ts - lookback, ts - PRE_SEC)
            if base is None:
                continue
            after = signal_value(conn, sig, ts, ts + window)
            if not is_worse(sig, base, after):
                continue
            pre = signal_value(conn, sig, ts - PRE_SEC, ts)
            if pre is not None and is_worse(sig, base, pre):
                continue   # already getting worse before the peer connected
            if co_joins is None:
                co_joins = conn.execute("SELECT COUNT(DISTINCT peer_id) FROM peer_events WHERE event = 'join' "
                                        "AND ts BETWEEN ? AND ? AND peer_id != ?",
                                        (ts - CO_JOIN_SEC, ts + CO_JOIN_SEC, pid)).fetchone()[0]
            out.append((ts, pid, ip, account, sig.key, base, after, co_joins))
        return out

    def _check_recovery(self, conn, now, window):
        """For flagged incidents whose peer has since left (and a full window has passed): did the
        signal fall back once it was gone?"""
        pending = conn.execute("SELECT ts, peer_id, signal, baseline, after FROM peer_impact WHERE left_ts IS NULL").fetchall()
        updates = []
        for ts, pid, key, base, after in pending:
            sig = SIGNAL_BY_KEY.get(key)
            left = conn.execute("SELECT MIN(ts) FROM peer_events WHERE peer_id = ? AND event = 'leave' AND ts > ?",
                                (pid, ts)).fetchone()[0]
            if sig is None or left is None or left + window > now:
                continue
            # How the signal was just before the peer left (never reaching back before the join)...
            still = signal_value(conn, sig, max(ts, left - window), left)
            # ...and once it was gone.
            value = signal_value(conn, sig, left, left + window)
            if still is None or value is None:
                recovered = None
            elif not is_worse(sig, base, still):
                recovered = ENDED_BEFORE_LEAVE
            else:
                recovered = RECOVERED if value <= base + (still - base) * (1 - RECOVERED_SHARE) else NOT_RECOVERED
            updates.append((left, value, recovered, ts, pid, key))
        if updates:
            conn.executemany("UPDATE peer_impact SET left_ts = ?, after_leave = ?, recovered = ? "
                             "WHERE ts = ? AND peer_id = ? AND signal = ?", updates)
        return bool(updates)

    def run(self, db_path, stop):
        conn = db_connect(db_path)
        while not stop.is_set():
            if self.enabled():
                try:
                    self.evaluate(conn)
                except Exception as e:   # never let the loop die
                    self.status = {**self.status, "error": str(e)}
                    print(f"[peer impact] {e!r}", flush=True)
            else:
                self.checked_until = None   # on resume, look back again instead of skipping the gap
            stop.wait(60)
        conn.close()

    # ---------------------------------------------------------------- reading
    def incidents(self, conn, since, limit=100):
        """Incidents (one per join) since `since`, newest first, with the signals that got worse."""
        by_join = {}
        for ts, pid, ip, account, key, base, after, co, left, after_leave, rec in conn.execute(
                "SELECT ts, peer_id, ip, account_id, signal, baseline, after, co_joins, left_ts, after_leave, recovered "
                "FROM peer_impact WHERE ts >= ? ORDER BY ts DESC", (since,)):
            inc = by_join.setdefault((ts, pid), {
                "ts": ts, "peer_id": pid, "ip": ip, "account_id": account, "co_joins": co,
                "ambiguous": (co or 0) >= AMBIGUOUS_CO_JOINS, "left_ts": left, "signals": []})
            sig = SIGNAL_BY_KEY.get(key)
            inc["signals"].append({"key": key, "label": sig.label if sig else key, "unit": sig.unit if sig else "",
                                   "baseline": base, "after": after, "after_leave": after_leave, "recovered": rec})
        out = list(by_join.values())[:limit]
        for inc in out:
            recs = {s["recovered"] for s in inc["signals"]}
            inc["recovery"] = ("recovered" if RECOVERED in recs else "not_recovered" if NOT_RECOVERED in recs
                               else "ended_before_leave" if ENDED_BEFORE_LEAVE in recs else None)
        return out

    def per_peer(self, incidents):
        """peer_id -> {incidents, clear (not ambiguous), recovered, last, signals}."""
        out = {}
        for inc in incidents:
            p = out.setdefault(inc["peer_id"], {"incidents": 0, "clear": 0, "recovered": 0, "last": None, "signals": []})
            p["incidents"] += 1
            p["clear"] += 0 if inc["ambiguous"] else 1
            # A recovery only counts for an incident that pointed at this peer in the first place.
            p["recovered"] += 1 if inc["recovery"] == "recovered" and not inc["ambiguous"] else 0
            p["last"] = max(p["last"] or 0, inc["ts"])
            for s in inc["signals"]:
                if s["label"] not in p["signals"]:
                    p["signals"].append(s["label"])
        return out

    def alerts(self, conn, connected_ids, now=None):
        """Warn about connected peers that repeatedly came before a slowdown, or after whose last
        departure the node recovered; info for a single clear incident in the last hour."""
        if not self.enabled():
            return []
        now = time.time() if now is None else now
        incidents = self.incidents(conn, now - ALERT_HISTORY_SEC, limit=1000)
        names = {i["peer_id"]: i["account_id"] or i["ip"] or i["peer_id"][:16] for i in incidents}
        window = self.window_sec()
        clear = [i for i in incidents if not i["ambiguous"]]
        out = []
        for pid, p in sorted(self.per_peer(incidents).items(), key=lambda kv: -kv[1]["clear"]):
            if pid not in connected_ids or not p["clear"]:
                continue
            what = ", ".join(p["signals"][:3]).lower()
            if p["clear"] >= 2 or p["recovered"]:
                detail = (f"{what} got worse after it connected ({times(p['clear'])} in the last 24 hours)"
                          + (f", and recovered after it left ({times(p['recovered'])})" if p["recovered"] else "")
                          + ". It's connected now; see Peers → Joined before a slowdown.")
                out.append(alert(f"peer_impact_{pid[:24]}", "warning", f"Peer {names[pid]} may be slowing the node", detail))
            elif now - p["last"] < 3600 and not any(i["peer_id"] != pid and abs(i["ts"] - p["last"]) <= window
                                                   for i in clear):
                # One slowdown flags every peer that joined shortly before it; with more than one,
                # it doesn't point at this peer, so no alert (they're all listed on the page).
                out.append(alert(f"peer_impact_{pid[:24]}", "info", f"Performance dropped after {names[pid]} connected",
                                 f"{what} got worse in the {self.window_sec() // 60} minutes after it joined. "
                                 "Could be a coincidence; it's flagged if it happens again."))
        if len(out) > MAX_PEER_ALERTS:
            extra = len(out) - MAX_PEER_ALERTS
            out = out[:MAX_PEER_ALERTS] + [alert("peer_impact_more", "info", f"{extra} more peer(s) flagged",
                                                 "See Peers → Joined before a slowdown.")]
        return out
