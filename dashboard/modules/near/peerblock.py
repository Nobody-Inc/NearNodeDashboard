"""Disconnect and block a peer from the page, in the host firewall, without restarting neard.

The dashboard runs unprivileged, so it asks a root-owned helper (tools/near-dashboard-peer-block,
installed by `install.sh --with-peer-blocking` together with a sudoers rule for exactly that
command) to put the peer's IP into its own nftables set with a timeout and close the connection.
Blocks expire by themselves; neard reconnects later as usual.

Turned on only by "peer_block_enabled": true in config.json (never from the page). Guards keep a
mistake from isolating the node: a few blocks at a time, a minimum number of peers left, and a
pause between blocks. Every action is printed to the service log and kept in peer_blocks."""

import json
import os
import subprocess
import sys
import threading
import time

from dashboard.core.storage import DATA_GEN
from dashboard.core.util import split_addr, valid_ip
from dashboard.modules.near.hostchecks import _remote_node_host

HELPER = "/usr/local/sbin/near-dashboard-peer-block"
MAX_ACTIVE_BLOCKS = 5
MIN_PEERS_LEFT = 10
MIN_SECONDS_BETWEEN_BLOCKS = 10
STATUS_CACHE_SEC = 60
LIST_CACHE_SEC = 60   # each helper call is a sudo run (logged by sudo), so don't ask on every page poll

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS peer_blocks (
    ts REAL, ip TEXT, peer_id TEXT, account_id TEXT, expires REAL, reason TEXT, unblocked_ts REAL)""",
    "CREATE INDEX IF NOT EXISTS peer_blocks_ip ON peer_blocks (ip, ts)",
]
# History rows go with the other data, but never while their block is still in force.
RETENTION = ["DELETE FROM peer_blocks WHERE ts < ? "
             "AND (expires < CAST(strftime('%s', 'now') AS REAL) OR unblocked_ts IS NOT NULL)"]

ENABLE_HINT = ('set "peer_block_enabled": true in config.json and restart the dashboard')
INSTALL_HINT = "re-run install.sh with --with-peer-blocking (installs the firewall helper and its sudo rule)"


class PeerBlocker:
    def __init__(self, config, near):
        self.config, self.near = config, near
        self.command = ["sudo", "-n", HELPER]   # replaced in tests
        self.lock = threading.Lock()
        self._status = (0.0, None)
        self._list = (0.0, None)
        self._last_block = 0.0

    # ---------------------------------------------------------------- helper
    def _helper(self, *args, timeout=20):
        try:
            r = subprocess.run(self.command + list(args), capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"couldn't run the peer-block helper: {e}")
        try:
            out = json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            msg = (r.stderr or r.stdout).strip()[:300]
            raise RuntimeError(f"peer-block helper failed: {msg or f'exit code {r.returncode}'}")
        if not out.get("ok"):
            raise RuntimeError(out.get("error") or "peer-block helper failed")
        return out

    def status(self, fresh=False):
        """{"available": bool, "reason": str or None}"""
        t, cached = self._status
        enabled = bool(self.config.get("peer_block_enabled"))
        if not fresh and cached is not None and cached["enabled"] == enabled and time.time() - t < STATUS_CACHE_SEC:
            return cached
        reason = None
        if not enabled:
            reason = f"Peer blocking is off: {ENABLE_HINT}."
        elif not sys.platform.startswith("linux"):
            reason = f"Peer blocking needs Linux (this is {sys.platform})."
        elif not os.path.exists(HELPER) and self.command[-1] == HELPER:
            reason = f"Peer blocking isn't installed: {INSTALL_HINT}."
        elif _remote_node_host(self.config.get("rpc_url")):
            reason = "neard runs on another machine (rpc_url), and the firewall here doesn't affect it."
        else:
            try:
                self._helper("status", timeout=10)
            except RuntimeError as e:
                reason = f"Peer blocking can't run the helper ({e}); {INSTALL_HINT}."
        status = {"enabled": enabled, "available": reason is None, "reason": reason}
        self._status = (time.time(), status)
        return status

    def _require(self):
        st = self.status()
        if not st["available"]:
            raise PermissionError(st["reason"])

    def live(self, fresh=False):
        """The firewall's current blocks: {ip: expires_at (unix time) or None}."""
        t, entries = self._list
        if fresh or entries is None or time.time() - t >= LIST_CACHE_SEC:
            t, entries = time.time(), self._helper("list")["blocked"]
            self._list = (t, entries)
        out = {}
        for e in entries:
            ip = valid_ip(str(e.get("ip")))
            if ip:
                exp = e.get("expires_in")
                expires = t + exp if isinstance(exp, (int, float)) else None
                if expires is None or expires > time.time():
                    out[ip] = expires
        return out

    # ---------------------------------------------------------------- actions
    def _peer(self, peer_id):
        names = {k.get("peer_id"): k.get("account_id") for k in self.near.known_producers if k.get("peer_id")}
        for p in self.near.active_peers:
            if p.get("id") == peer_id:
                host, _ = split_addr(p.get("addr"))
                return valid_ip(host), p.get("account_id") or names.get(peer_id)
        return None, None

    def block(self, conn, peer_id, reason=""):
        self._require()
        if not isinstance(peer_id, str) or not peer_id:
            raise ValueError("peer_id is required")
        reason = str(reason or "")[:200]
        with self.lock:
            now = time.time()
            if now - self._last_block < MIN_SECONDS_BETWEEN_BLOCKS:
                raise ValueError(f"wait {MIN_SECONDS_BETWEEN_BLOCKS} s between blocks")
            ip, account = self._peer(peer_id)
            if ip is None:
                raise ValueError("that peer isn't connected (or has no IP address to block)")
            live = self.live(fresh=True)
            if ip in live:
                raise ValueError(f"{ip} is already blocked")
            if len(live) >= MAX_ACTIVE_BLOCKS:
                raise ValueError(f"already {len(live)} peers blocked (the limit is {MAX_ACTIVE_BLOCKS}); "
                                 "unblock one first")
            addrs = [valid_ip(split_addr(p.get("addr"))[0]) for p in self.near.active_peers]
            left = sum(1 for a in addrs if a != ip)
            if left < MIN_PEERS_LEFT:
                raise ValueError(f"only {left} peers would be left (the minimum is {MIN_PEERS_LEFT}); "
                                 "blocking now could isolate the node")
            seconds = int(self.config.get("peer_block_hours")) * 3600
            result = self._helper("block", ip, str(seconds))
            self._last_block = now
            self._list = (0.0, None)
            expires = now + seconds
            conn.execute("INSERT INTO peer_blocks (ts, ip, peer_id, account_id, expires, reason) VALUES (?,?,?,?,?,?)",
                         (now, ip, peer_id, account, expires, reason))
            conn.commit()
        DATA_GEN.bump()
        shared = sum(1 for a in addrs if a == ip) - 1
        print(f"[peer block] blocked {ip} ({account or peer_id}) for {seconds // 3600} h"
              + (f": {reason}" if reason else "") + f"; connections closed: {result.get('closed')}", flush=True)
        return {"ip": ip, "peer_id": peer_id, "account_id": account, "expires": expires,
                "closed": result.get("closed"), "other_peers_on_ip": shared}

    def unblock(self, conn, ip):
        self._require()
        ip = valid_ip(str(ip or ""))
        if not ip:
            raise ValueError("ip must be an IP address")
        with self.lock:
            result = self._helper("unblock", ip)
            self._list = (0.0, None)
            conn.execute("UPDATE peer_blocks SET unblocked_ts = ? WHERE ip = ? AND unblocked_ts IS NULL", (time.time(), ip))
            conn.commit()
        DATA_GEN.bump()
        print(f"[peer block] unblocked {ip}", flush=True)
        return {"ip": ip, "was_blocked": result.get("was_blocked")}

    # ---------------------------------------------------------------- reading
    def summary(self, conn):
        """For /api/peers: availability, the block length, and the current blocks with who/why."""
        st = self.status()
        out = {"available": st["available"], "reason": st["reason"],
               "hours": self.config.get("peer_block_hours"), "blocked": [], "error": None}
        if not st["available"]:
            return out
        try:
            live = self.live()
        except RuntimeError as e:
            out["error"] = str(e)
            return out
        for ip, expires in sorted(live.items(), key=lambda kv: kv[1] or 0):
            row = conn.execute("SELECT ts, peer_id, account_id, reason FROM peer_blocks WHERE ip = ? "
                               "ORDER BY ts DESC LIMIT 1", (ip,)).fetchone()
            ts, pid, account, reason = row if row else (None, None, None, None)
            out["blocked"].append({"ip": ip, "expires": expires, "since": ts, "peer_id": pid,
                                   "account_id": account, "reason": reason})
        return out
