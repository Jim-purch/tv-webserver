#!/usr/bin/env python3
"""
TV Web Server - Auto-rotating webpage display, fully configurable
through the built-in web admin panel (/admin).
"""

import hashlib
import re
import json
import os
import random
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import urlparse, parse_qs
from urllib.request import urlopen, Request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
STATIC_DIR = os.path.join(BASE_DIR, "static")
CACHE_DIR = os.path.join(BASE_DIR, "cache")

DEFAULT_PORT = 8788

DEFAULT_CONFIG = {
    "urls": [],
    "interval": 10,
    "fullscreen_selectors": [
        "全屏显示",
        "全屏",
        "fullscreen",
        "Fullscreen",
        "全螢幕",
    ],
    "music_url": "",
}

# --- Config state (thread-safe, version counter for multi-client sync) ---
_config_lock = threading.Lock()
_config_version = 0


def get_config_version():
    """Get the current config version (bumped on every save)."""
    with _config_lock:
        return _config_version


# --- Music state (thread-safe, persistent with version counter) ---
_music_lock = threading.Lock()
_music_state = "stopped"  # "playing" | "stopped"
_music_cached_url = ""  # The URL of the currently cached/playing music
_music_version = 0  # Monotonic counter, incremented on every state change
_music_celebration_data = {}  # {"salesperson": "", "amount": "", "deal_time": ""}


def set_music_command(cmd, cached_url="", celebration_data=None):
    """Set the music state for clients to poll. cmd: 'play' or 'stop'."""
    global _music_state, _music_cached_url, _music_version, _music_celebration_data
    with _music_lock:
        if cmd == "play":
            _music_state = "playing"
            if cached_url:
                _music_cached_url = cached_url
            _music_celebration_data = celebration_data or {}
        elif cmd == "stop":
            _music_state = "stopped"
            _music_celebration_data = {}
        _music_version += 1


def get_music_state():
    """Get the current music state (persistent, not one-shot)."""
    with _music_lock:
        return _music_state, _music_cached_url, _music_version, _music_celebration_data.copy()


# --- Force page state (thread-safe, one-shot broadcast with version) ---
_force_lock = threading.Lock()
_forced_url = ""
_force_version = 0


def set_force_page(url):
    """Broadcast a one-shot 'all clients switch to this page' command."""
    global _forced_url, _force_version
    with _force_lock:
        _forced_url = url
        _force_version += 1


def get_force_state():
    """Get the latest forced page (url, version)."""
    with _force_lock:
        return _forced_url, _force_version


# --- Lottery system (SQLite-backed wheel draws) ---
LOTTERY_DB = os.path.join(BASE_DIR, "lottery.db")

DEFAULT_LOTTERY_SETTINGS = {
    "spin_duration": "6",    # 转盘旋转时长 (秒)
    "result_display": "8",   # 中奖结果展示时长 (秒)
    "show_delay": "8",       # 庆祝页面弹出后延迟多少秒出现转盘
}

_lottery_db_lock = threading.Lock()
_lottery_conn = None

# Runtime lottery state (thread-safe, version counter like the music state)
_lottery_lock = threading.Lock()
_lottery_status = "idle"  # "idle" | "pending" | "completed"
_lottery_trigger = {}  # {"rule_id", "rule_name", "amount", "amount_display", "salesperson", "triggered_at"}
_lottery_result = None  # {"draw_id", "prize": {...}, "drawn_at"}
_lottery_version = 0


def _lottery_db():
    """Get (or lazily create) the shared SQLite connection."""
    global _lottery_conn
    if _lottery_conn is None:
        _lottery_conn = sqlite3.connect(LOTTERY_DB, check_same_thread=False)
        _lottery_conn.row_factory = sqlite3.Row
        _lottery_conn.execute("PRAGMA journal_mode=WAL")
    return _lottery_conn


def init_lottery_db():
    """Create lottery tables and seed defaults on first run."""
    with _lottery_db_lock:
        conn = _lottery_db()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lottery_settings (
                key   TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS lottery_rules (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                name       TEXT    NOT NULL DEFAULT '',
                amount_min REAL    NOT NULL DEFAULT 0,
                amount_max REAL,
                time_start TEXT    NOT NULL DEFAULT '00:00',
                time_end   TEXT    NOT NULL DEFAULT '23:59',
                enabled    INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS lottery_prizes (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                name       TEXT    NOT NULL DEFAULT '',
                icon       TEXT    NOT NULL DEFAULT '🎁',
                weight     REAL    NOT NULL DEFAULT 1,
                stock      INTEGER NOT NULL DEFAULT -1,
                is_thanks  INTEGER NOT NULL DEFAULT 0,
                enabled    INTEGER NOT NULL DEFAULT 1,
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS lottery_draws (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                rule_id     INTEGER,
                rule_name   TEXT    NOT NULL DEFAULT '',
                salesperson TEXT    NOT NULL DEFAULT '',
                amount      REAL    NOT NULL DEFAULT 0,
                prize_id    INTEGER,
                prize_name  TEXT    NOT NULL DEFAULT '',
                prize_icon  TEXT    NOT NULL DEFAULT '',
                is_win      INTEGER NOT NULL DEFAULT 1,
                drawn_at    TEXT    NOT NULL
            );
            """
        )
        if conn.execute("SELECT COUNT(*) FROM lottery_settings").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO lottery_settings (key, value) VALUES (?, ?)",
                list(DEFAULT_LOTTERY_SETTINGS.items()),
            )
        if conn.execute("SELECT COUNT(*) FROM lottery_rules").fetchone()[0] == 0:
            conn.execute(
                "INSERT INTO lottery_rules (name, amount_min, amount_max, time_start, time_end, enabled) "
                "VALUES ('成交大抽奖', 10000, NULL, '00:00', '23:59', 1)"
            )
        if conn.execute("SELECT COUNT(*) FROM lottery_prizes").fetchone()[0] == 0:
            conn.executemany(
                "INSERT INTO lottery_prizes (name, icon, weight, stock, is_thanks, enabled, sort_order) "
                "VALUES (?, ?, ?, ?, ?, 1, ?)",
                [
                    ("一等奖", "🏆", 1, 1, 0, 0),
                    ("二等奖", "🥈", 3, 2, 0, 1),
                    ("三等奖", "🧸", 6, 5, 0, 2),
                    ("幸运奖", "🧧", 15, -1, 0, 3),
                    ("谢谢参与", "💐", 75, -1, 1, 4),
                ],
            )
        conn.commit()


def _parse_hhmm(value, field):
    value = (value or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
        raise ValueError(f"{field} 格式必须为 HH:MM")
    return value


def get_lottery_settings():
    """Read lottery settings merged over defaults, coerced to positive ints."""
    with _lottery_db_lock:
        rows = _lottery_db().execute("SELECT key, value FROM lottery_settings").fetchall()
    merged = dict(DEFAULT_LOTTERY_SETTINGS)
    for row in rows:
        if row["key"] in merged:
            merged[row["key"]] = row["value"]
    result = {}
    for key, value in merged.items():
        try:
            result[key] = max(1, int(float(value)))
        except (TypeError, ValueError):
            result[key] = int(DEFAULT_LOTTERY_SETTINGS[key])
    return result


def save_lottery_settings(settings):
    with _lottery_db_lock:
        conn = _lottery_db()
        for key in DEFAULT_LOTTERY_SETTINGS:
            if key not in settings or settings[key] is None:
                continue
            try:
                value = str(max(1, int(float(settings[key]))))
            except (TypeError, ValueError):
                return False, f"设置 {key} 必须是数字"
            conn.execute(
                "INSERT INTO lottery_settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
        conn.commit()
    return True, "抽奖设置已保存"


def get_lottery_rules(only_enabled=False):
    sql = "SELECT * FROM lottery_rules"
    if only_enabled:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY id"
    with _lottery_db_lock:
        rows = _lottery_db().execute(sql).fetchall()
    return [dict(row) for row in rows]


def save_lottery_rules(rules):
    """Replace all rules with the given list (validated)."""
    cleaned = []
    for i, rule in enumerate(rules):
        name = str(rule.get("name", "")).strip() or f"规则{i + 1}"
        try:
            amount_min = float(rule.get("amount_min") or 0)
        except (TypeError, ValueError):
            return False, f"规则「{name}」的最低金额必须是数字"
        raw_max = rule.get("amount_max")
        amount_max = None
        if raw_max is not None and str(raw_max).strip() != "":
            try:
                amount_max = float(raw_max)
            except (TypeError, ValueError):
                return False, f"规则「{name}」的最高金额必须是数字"
        if amount_max is not None and amount_max < amount_min:
            return False, f"规则「{name}」的最高金额不能低于最低金额"
        try:
            time_start = _parse_hhmm(rule.get("time_start"), f"规则「{name}」开始时间")
            time_end = _parse_hhmm(rule.get("time_end"), f"规则「{name}」结束时间")
        except ValueError as e:
            return False, str(e)
        cleaned.append(
            (name, amount_min, amount_max, time_start, time_end, 1 if rule.get("enabled") else 0)
        )
    with _lottery_db_lock:
        conn = _lottery_db()
        conn.execute("DELETE FROM lottery_rules")
        conn.executemany(
            "INSERT INTO lottery_rules (name, amount_min, amount_max, time_start, time_end, enabled) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            cleaned,
        )
        conn.commit()
    return True, f"已保存 {len(cleaned)} 条抽奖规则"


def get_lottery_prizes(only_enabled=False):
    sql = "SELECT * FROM lottery_prizes"
    if only_enabled:
        sql += " WHERE enabled = 1"
    sql += " ORDER BY sort_order, id"
    with _lottery_db_lock:
        rows = _lottery_db().execute(sql).fetchall()
    return [dict(row) for row in rows]


def save_lottery_prizes(prizes):
    """Replace all prizes with the given list (validated)."""
    cleaned = []
    for i, prize in enumerate(prizes):
        name = str(prize.get("name", "")).strip()
        if not name:
            return False, f"第 {i + 1} 个奖品缺少名称"
        icon = str(prize.get("icon", "")).strip() or "🎁"
        raw_weight = prize.get("weight")
        try:
            weight = float(1 if raw_weight is None or str(raw_weight).strip() == "" else raw_weight)
        except (TypeError, ValueError):
            return False, f"奖品「{name}」的权重必须是数字"
        if weight < 0:
            return False, f"奖品「{name}」的权重不能为负"
        raw_stock = prize.get("stock")
        try:
            stock = int(-1 if raw_stock is None or str(raw_stock).strip() == "" else float(raw_stock))
        except (TypeError, ValueError):
            return False, f"奖品「{name}」的库存必须是整数"
        if stock < -1:
            return False, f"奖品「{name}」的库存不能小于 -1（-1 表示不限）"
        cleaned.append(
            (name, icon, weight, stock, 1 if prize.get("is_thanks") else 0, 1 if prize.get("enabled") else 0, i)
        )
    with _lottery_db_lock:
        conn = _lottery_db()
        conn.execute("DELETE FROM lottery_prizes")
        conn.executemany(
            "INSERT INTO lottery_prizes (name, icon, weight, stock, is_thanks, enabled, sort_order) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            cleaned,
        )
        conn.commit()
    return True, f"已保存 {len(cleaned)} 个奖品"


def get_lottery_records(limit=100):
    limit = max(1, min(int(limit or 100), 500))
    with _lottery_db_lock:
        conn = _lottery_db()
        rows = conn.execute("SELECT * FROM lottery_draws ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        total = conn.execute("SELECT COUNT(*) FROM lottery_draws").fetchone()[0]
        wins = conn.execute("SELECT COUNT(*) FROM lottery_draws WHERE is_win = 1").fetchone()[0]
    return [dict(row) for row in rows], {"total": total, "wins": wins}


def _in_time_window(now_hm, start, end):
    """HH:MM membership check; supports overnight windows (e.g. 20:00-02:00)."""
    if start <= end:
        return start <= now_hm <= end
    return now_hm >= start or now_hm <= end


def _parse_amount(amount):
    """Extract a float from a free-form amount string ('¥52,000' -> 52000)."""
    try:
        return float(re.sub(r"[^\d.]", "", str(amount or "")))
    except ValueError:
        return 0.0


def _drawable_prizes():
    return [
        p for p in get_lottery_prizes(only_enabled=True)
        if p["weight"] > 0 and p["stock"] != 0
    ]


def lottery_arm(rule, amount, amount_display, salesperson):
    """Move the lottery into the pending state (wheel about to show)."""
    global _lottery_status, _lottery_trigger, _lottery_result, _lottery_version
    with _lottery_lock:
        _lottery_status = "pending"
        _lottery_trigger = {
            "rule_id": rule["id"],
            "rule_name": rule["name"],
            "amount": amount,
            "amount_display": amount_display,
            "salesperson": salesperson,
            "triggered_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        _lottery_result = None
        _lottery_version += 1


def evaluate_lottery_trigger(amount_str, salesperson=""):
    """On a celebration (music play), arm the lottery if a rule matches.

    A rule matches when the deal amount falls inside its amount tier and the
    current time is inside its time window. The first matching rule wins.
    """
    amount = _parse_amount(amount_str)
    if amount <= 0:
        return False
    rules = get_lottery_rules(only_enabled=True)
    now_hm = datetime.now().strftime("%H:%M")
    for rule in rules:
        in_amount = amount >= rule["amount_min"] and (
            rule["amount_max"] is None or amount <= rule["amount_max"]
        )
        if not in_amount:
            continue
        if not _in_time_window(now_hm, rule["time_start"], rule["time_end"]):
            continue
        if not _drawable_prizes():
            return False
        lottery_arm(rule, amount, str(amount_str or "").strip(), str(salesperson or "").strip())
        return True
    return False


def lottery_cancel(pending_only=True):
    """Return the lottery to idle. pending_only keeps completed results visible."""
    global _lottery_status, _lottery_trigger, _lottery_result, _lottery_version
    with _lottery_lock:
        if _lottery_status == "idle":
            return False
        if pending_only and _lottery_status != "pending":
            return False
        _lottery_status = "idle"
        _lottery_trigger = {}
        _lottery_result = None
        _lottery_version += 1
        return True


def get_lottery_state():
    """Snapshot polled by display pages: status + trigger + result + drawable prizes."""
    with _lottery_lock:
        payload = {
            "status": _lottery_status,
            "version": _lottery_version,
            "trigger": _lottery_trigger.copy(),
            "result": _lottery_result.copy() if _lottery_result else None,
        }
    payload["prizes"] = [
        {k: p[k] for k in ("id", "name", "icon", "weight", "is_thanks")}
        for p in _drawable_prizes()
    ]
    payload["settings"] = get_lottery_settings()
    return payload


def do_lottery_draw():
    """Pick a prize by weight (server-side), record the draw, complete the state."""
    global _lottery_status, _lottery_result, _lottery_version
    with _lottery_lock:
        if _lottery_status == "completed":
            return {
                "status": "ok",
                "already": True,
                "trigger": _lottery_trigger.copy(),
                "result": _lottery_result.copy() if _lottery_result else None,
            }
        if _lottery_status != "pending":
            return {"status": "error", "message": "当前没有进行中的抽奖"}
        trigger = _lottery_trigger.copy()

    drawable = _drawable_prizes()
    if drawable:
        total = sum(p["weight"] for p in drawable)
        pick = random.uniform(0, total)
        acc = 0.0
        prize = drawable[-1]
        for p in drawable:
            acc += p["weight"]
            if pick <= acc:
                prize = p
                break
    else:
        prize = {"id": None, "name": "谢谢参与", "icon": "💐", "is_thanks": 1, "stock": -1}

    is_win = 0 if prize["is_thanks"] else 1
    drawn_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _lottery_db_lock:
        conn = _lottery_db()
        if prize["id"] is not None and not prize["is_thanks"] and prize["stock"] > 0:
            conn.execute("UPDATE lottery_prizes SET stock = stock - 1 WHERE id = ?", (prize["id"],))
        cursor = conn.execute(
            "INSERT INTO lottery_draws "
            "(rule_id, rule_name, salesperson, amount, prize_id, prize_name, prize_icon, is_win, drawn_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                trigger.get("rule_id"),
                trigger.get("rule_name", ""),
                trigger.get("salesperson", ""),
                trigger.get("amount", 0),
                prize["id"],
                prize["name"],
                prize["icon"],
                is_win,
                drawn_at,
            ),
        )
        conn.commit()
        draw_id = cursor.lastrowid

    result = {
        "draw_id": draw_id,
        "prize": {
            "id": prize["id"],
            "name": prize["name"],
            "icon": prize["icon"],
            "is_thanks": prize["is_thanks"],
        },
        "drawn_at": drawn_at,
    }
    with _lottery_lock:
        if _lottery_status == "pending":
            _lottery_status = "completed"
            _lottery_result = result
            _lottery_version += 1
    return {"status": "ok", "trigger": trigger, "result": result}


# --- Music caching ---
def ensure_cache_dir():
    """Ensure the cache directory exists."""
    os.makedirs(CACHE_DIR, exist_ok=True)


def _url_to_cache_filename(url):
    """Generate a stable cache filename from a URL."""
    url_hash = hashlib.md5(url.encode()).hexdigest()
    # Try to preserve the file extension
    parsed = urlparse(url)
    ext = os.path.splitext(parsed.path)[1]
    if not ext or len(ext) > 10:
        ext = ".mp3"
    return f"music_{url_hash}{ext}"


def get_cached_music_path(url):
    """Return the cached file path if it exists, else None."""
    if not url:
        return None
    filename = _url_to_cache_filename(url)
    path = os.path.join(CACHE_DIR, filename)
    if os.path.exists(path):
        return path
    return None


def download_music(url, progress_callback=None):
    """Download music from URL to cache. Returns (success, cache_filename)."""
    ensure_cache_dir()
    filename = _url_to_cache_filename(url)
    path = os.path.join(CACHE_DIR, filename)

    # Already cached
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return True, filename

    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=60) as resp:
            total = resp.headers.get("Content-Length")
            total = int(total) if total else None
            downloaded = 0
            with open(path, "wb") as f:
                while True:
                    chunk = resp.read(8192)
                    if not chunk:
                        break
                    f.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback and total:
                        progress_callback(downloaded, total)
        return True, filename
    except Exception as e:
        # Clean up partial file
        if os.path.exists(path):
            os.remove(path)
        print(f"Music download failed: {e}")
        return False, str(e)


def load_config():
    """Load configuration from JSON file."""
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            config = json.load(f)
            # Ensure fullscreen_selectors exists
            if "fullscreen_selectors" not in config:
                config["fullscreen_selectors"] = DEFAULT_CONFIG["fullscreen_selectors"]
            if "music_url" not in config:
                config["music_url"] = ""
            return config
    except (FileNotFoundError, json.JSONDecodeError):
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG.copy()


def save_config(config):
    """Save configuration to JSON file and bump the sync version."""
    global _config_version
    with _config_lock:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        _config_version += 1


def update_frpc_port(port):
    """Update the localPort in frpc.toml to match the server port."""
    frpc_conf = os.path.join(BASE_DIR, "frpc.toml")
    try:
        with open(frpc_conf, "r", encoding="utf-8") as f:
            content = f.read()
        new_content = re.sub(r'(localPort\s*=\s*)\d+', f'\\g<1>{port}', content)
        if new_content != content:
            with open(frpc_conf, "w", encoding="utf-8") as f:
                f.write(new_content)
            print(f"Updated frpc.toml localPort to {port}")
        return True
    except Exception as e:
        print(f"Failed to update frpc.toml: {e}")
        return False


# --- frpc tunnel process management (moved from GUI, thread-safe) ---
_frpc_lock = threading.Lock()
_frpc_process = None
_frpc_ready = threading.Event()  # set when frpc reports "start proxy success"
_frpc_error = []  # first fatal error line reported by frpc, if any


def _frpc_paths():
    """Return (frpc_binary_path, frpc_config_path)."""
    frpc_ext = ".exe" if os.name == "nt" else ""
    return (
        os.path.join(BASE_DIR, f"frpc{frpc_ext}"),
        os.path.join(BASE_DIR, "frpc.toml"),
    )


def start_frpc_process(server_port):
    """Start the frpc subprocess, syncing localPort to this server's port.

    Returns (success, message).
    """
    global _frpc_process
    with _frpc_lock:
        if _frpc_process is not None and _frpc_process.poll() is None:
            return False, "frpc 已在运行中"

        frpc_bin, frpc_conf = _frpc_paths()
        if not os.path.exists(frpc_bin):
            return False, f"找不到 frpc 可执行文件:\n{frpc_bin}"
        if not os.path.exists(frpc_conf):
            return False, f"找不到 frpc 配置文件:\n{frpc_conf}"

        # Sync frpc.toml localPort so the tunnel matches this server's port
        update_frpc_port(server_port)

        try:
            creationflags = 0
            if os.name == "nt":
                creationflags = 0x08000000  # CREATE_NO_WINDOW

            proc = subprocess.Popen(
                [frpc_bin, "-c", frpc_conf],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=BASE_DIR,
                creationflags=creationflags,
            )
        except Exception as e:
            return False, f"启动 frpc 失败:\n{e}"

        _frpc_process = proc
        _frpc_ready.clear()
        del _frpc_error[:]

    def read_output():
        try:
            for line in iter(proc.stdout.readline, b""):
                text = line.decode("utf-8", errors="replace").rstrip()
                print(f"[frpc] {text}")
                lowered = text.lower()
                if "start proxy success" in lowered:
                    _frpc_ready.set()
                elif (
                    "login to server failed" in lowered
                    or "connect server failed" in lowered
                    or "resolve server addr failed" in lowered
                ) and not _frpc_error:
                    _frpc_error.append(text)
        except Exception:
            pass

    threading.Thread(target=read_output, daemon=True).start()
    return True, "frpc 已启动"


def wait_frpc_ready(timeout=8):
    """Wait for the tunnel handshake. Returns (ok, detail).

    ok: True = proxy ready, None = still pending, False = fatal error.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _frpc_error:
            return False, _frpc_error[0]
        status = get_frpc_status()
        if not status["running"]:
            return False, "frpc 进程意外退出"
        if _frpc_ready.is_set():
            return True, status["tunnel_url"]
        time.sleep(0.3)
    status = get_frpc_status()
    if status["running"]:
        return None, "进程运行中但未确认隧道握手（可稍后重试或检查网络）"
    return False, "frpc 进程意外退出"


def stop_frpc_process():
    """Terminate the frpc subprocess if running. Safe to call repeatedly.

    Returns (success, message).
    """
    global _frpc_process
    with _frpc_lock:
        proc = _frpc_process
        if proc is None or proc.poll() is not None:
            _frpc_process = None
            return False, "frpc 未在运行"
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        except Exception:
            pass
        _frpc_process = None
    return True, "frpc 已停止"


def get_frpc_status():
    """Return {"running": bool, "tunnel_url": str} parsed from frpc.toml."""
    with _frpc_lock:
        running = _frpc_process is not None and _frpc_process.poll() is None
    _, frpc_conf = _frpc_paths()
    try:
        with open(frpc_conf, "r", encoding="utf-8") as f:
            content = f.read()
        addr = re.search(r'serverAddr\s*=\s*["\']([^"\']+)["\']', content)
        rport = re.search(r'remotePort\s*=\s*(\d+)', content)
        tunnel_url = (
            f"http://{addr.group(1)}:{rport.group(1)}" if addr and rport else ""
        )
        return {"running": running, "tunnel_url": tunnel_url}
    except Exception:
        return {"running": running, "tunnel_url": ""}


class TVWebHandler(SimpleHTTPRequestHandler):
    """Custom HTTP request handler for the TV web server."""

    # Use HTTP/1.1 to work properly behind Nginx reverse proxy
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            self._serve_file("index.html", "text/html")
        elif path == "/admin" or path == "/admin.html":
            self._serve_file("admin.html", "text/html")
        elif path == "/api/config":
            cfg = load_config()
            self._serve_json({**cfg, "version": get_config_version()})
        elif path == "/api/config_version":
            self._serve_json({"version": get_config_version()})
        elif path == "/api/music_command":
            state, cached_url, version, celebration = get_music_state()
            self._serve_json({"state": state, "music_url": cached_url, "version": version, "celebration": celebration})
        elif path == "/api/force_page":
            forced_url, version = get_force_state()
            self._serve_json({"url": forced_url, "version": version})
        elif path == "/api/lottery/state":
            self._serve_json(get_lottery_state())
        elif path == "/api/lottery/config":
            self._serve_json(
                {
                    "rules": get_lottery_rules(),
                    "prizes": get_lottery_prizes(),
                    "settings": get_lottery_settings(),
                }
            )
        elif path == "/api/lottery/records":
            query = parse_qs(parsed.query)
            limit = query.get("limit", ["100"])[0]
            try:
                records, stats = get_lottery_records(limit)
                self._serve_json({"records": records, "stats": stats})
            except ValueError:
                self._serve_json({"error": "limit 必须是数字"}, 400)
        elif path == "/api/frpc_status":
            self._serve_json(get_frpc_status())
        elif path.startswith("/cache/"):
            # Serve cached music files
            filename = path.split("/cache/", 1)[1]
            # Sanitize filename to prevent directory traversal
            filename = os.path.basename(filename)
            file_path = os.path.join(CACHE_DIR, filename)
            if os.path.exists(file_path):
                ext = os.path.splitext(file_path)[1].lower()
                audio_types = {
                    ".mp3": "audio/mpeg",
                    ".wav": "audio/wav",
                    ".ogg": "audio/ogg",
                    ".m4a": "audio/mp4",
                    ".aac": "audio/aac",
                    ".flac": "audio/flac",
                    ".wma": "audio/x-ms-wma",
                }
                ct = audio_types.get(ext, "application/octet-stream")
                self._serve_file_path(file_path, ct)
            else:
                self.send_error(404)
        elif path.startswith("/static/"):
            # Serve static files
            file_path = os.path.join(BASE_DIR, path.lstrip("/"))
            if os.path.exists(file_path):
                ext = os.path.splitext(file_path)[1]
                content_types = {
                    ".css": "text/css",
                    ".js": "application/javascript",
                    ".png": "image/png",
                    ".jpg": "image/jpeg",
                    ".svg": "image/svg+xml",
                    ".ico": "image/x-icon",
                }
                ct = content_types.get(ext, "application/octet-stream")
                self._serve_file_path(file_path, ct)
            else:
                self.send_error(404)
        else:
            self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/config":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                new_config = json.loads(body.decode("utf-8"))
                # Validate
                if "urls" not in new_config or "interval" not in new_config:
                    self._serve_json({"error": "Missing required fields"}, 400)
                    return
                new_config["interval"] = max(1, int(new_config["interval"]))
                if "fullscreen_selectors" not in new_config:
                    new_config["fullscreen_selectors"] = DEFAULT_CONFIG[
                        "fullscreen_selectors"
                    ]
                if "music_url" not in new_config:
                    new_config["music_url"] = load_config().get("music_url", "")
                save_config(new_config)
                self._serve_json({"status": "ok", "config": new_config, "version": get_config_version()})
            except (json.JSONDecodeError, ValueError) as e:
                self._serve_json({"error": str(e)}, 400)
        elif path == "/api/music_url":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body.decode("utf-8"))
                music_url = data.get("music_url", "").strip()
                config = load_config()
                config["music_url"] = music_url
                save_config(config)
                self._serve_json({"status": "ok", "music_url": music_url})
            except (json.JSONDecodeError, ValueError) as e:
                self._serve_json({"error": str(e)}, 400)
        elif path == "/api/remote/music":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body.decode("utf-8"))
                action = data.get("action", "").strip().lower()

                if action == "play":
                    # Optionally accept a music_url in the request body
                    music_url = data.get("music_url", "").strip()
                    if not music_url:
                        cfg = load_config()
                        music_url = cfg.get("music_url", "")
                    if not music_url:
                        self._serve_json(
                            {
                                "status": "error",
                                "action": "play",
                                "message": "未配置音乐链接，请先在config或请求中提供music_url",
                            },
                            400,
                        )
                        return

                    # Extract celebration data
                    celebration_data = {
                        "salesperson": data.get("salesperson", "").strip(),
                        "amount": data.get("amount", "").strip(),
                        "deal_time": data.get("deal_time", "").strip(),
                    }

                    # Save music URL to config
                    cfg = load_config()
                    cfg["music_url"] = music_url
                    save_config(cfg)

                    # Download synchronously (mirrors GUI play_music logic)
                    success, result = download_music(music_url)
                    if success:
                        cache_url = f"/cache/{result}"
                        set_music_command("play", cache_url, celebration_data)
                        # Arm the lottery wheel if amount tier + time window match a rule
                        lottery_triggered = evaluate_lottery_trigger(
                            celebration_data.get("amount", ""),
                            celebration_data.get("salesperson", ""),
                        )
                        self._serve_json(
                            {
                                "status": "ok",
                                "action": "play",
                                "message": "音乐播放指令已发送",
                                "music_url": music_url,
                                "cache_url": cache_url,
                                "celebration": celebration_data,
                                "lottery_triggered": lottery_triggered,
                            }
                        )
                    else:
                        self._serve_json(
                            {
                                "status": "error",
                                "action": "play",
                                "message": f"音乐下载失败: {result}",
                            },
                            500,
                        )

                elif action == "stop":
                    set_music_command("stop")
                    # Stopping the music aborts a pending (not yet drawn) lottery
                    lottery_cancel(pending_only=True)
                    self._serve_json(
                        {
                            "status": "ok",
                            "action": "stop",
                            "message": "音乐已停止",
                        }
                    )

                else:
                    self._serve_json(
                        {
                            "status": "error",
                            "message": f"无效的action: '{action}'，支持: play, stop",
                        },
                        400,
                    )
            except json.JSONDecodeError:
                self._serve_json(
                    {"status": "error", "message": "请求体必须是有效的JSON"},
                    400,
                )
            except Exception as e:
                self._serve_json(
                    {"status": "error", "message": f"服务器内部错误: {str(e)}"},
                    500,
                )
        elif path == "/api/force_page":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body.decode("utf-8"))
                url = data.get("url", "").strip()
                if not url:
                    self._serve_json({"status": "error", "message": "缺少 url 字段"}, 400)
                    return
                if url not in load_config().get("urls", []):
                    self._serve_json(
                        {
                            "status": "error",
                            "message": "该链接不在已保存的列表中，请先保存配置",
                        },
                        400,
                    )
                    return
                set_force_page(url)
                self._serve_json(
                    {"status": "ok", "message": "切换指令已发送", "url": url}
                )
            except json.JSONDecodeError:
                self._serve_json(
                    {"status": "error", "message": "请求体必须是有效的JSON"},
                    400,
                )
        elif path == "/api/frpc_control":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body.decode("utf-8"))
                action = data.get("action", "").strip().lower()

                if action == "start":
                    success, message = start_frpc_process(self.server.server_port)
                    self._serve_json(
                        {"status": "ok" if success else "error", "action": "start", "message": message},
                        200 if success else 400,
                    )
                elif action == "stop":
                    success, message = stop_frpc_process()
                    self._serve_json(
                        {"status": "ok" if success else "error", "action": "stop", "message": message},
                        200 if success else 400,
                    )
                else:
                    self._serve_json(
                        {"status": "error", "message": f"无效的action: '{action}'，支持: start, stop"},
                        400,
                    )
            except json.JSONDecodeError:
                self._serve_json(
                    {"status": "error", "message": "请求体必须是有效的JSON"},
                    400,
                )
        elif path.startswith("/api/lottery/"):
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            action = path[len("/api/lottery/"):]
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except json.JSONDecodeError:
                self._serve_json({"status": "error", "message": "请求体必须是有效的JSON"}, 400)
                return
            try:
                if action == "rules":
                    ok, message = save_lottery_rules(data.get("rules", []))
                    self._serve_json({"status": "ok" if ok else "error", "message": message}, 200 if ok else 400)
                elif action == "prizes":
                    ok, message = save_lottery_prizes(data.get("prizes", []))
                    self._serve_json({"status": "ok" if ok else "error", "message": message}, 200 if ok else 400)
                elif action == "settings":
                    ok, message = save_lottery_settings(data.get("settings", data))
                    self._serve_json({"status": "ok" if ok else "error", "message": message}, 200 if ok else 400)
                elif action == "draw":
                    result = do_lottery_draw()
                    self._serve_json(result, 200 if result.get("status") == "ok" else 400)
                elif action == "close":
                    cancelled = lottery_cancel(pending_only=False)
                    self._serve_json({"status": "ok", "message": "已结束当前抽奖" if cancelled else "当前没有进行中的抽奖"})
                elif action == "trigger":
                    salesperson = str(data.get("salesperson", "")).strip()
                    amount = str(data.get("amount", "")).strip()
                    if evaluate_lottery_trigger(amount, salesperson):
                        trigger = get_lottery_state()["trigger"]
                        self._serve_json(
                            {
                                "status": "ok",
                                "message": f"已触发抽奖「{trigger.get('rule_name', '')}」，展示页即将弹出转盘",
                                "trigger": trigger,
                            }
                        )
                    else:
                        self._serve_json(
                            {"status": "error", "message": "没有匹配的抽奖规则（金额/时间不符，或没有可用奖品）"},
                            400,
                        )
                else:
                    self._serve_json({"status": "error", "message": f"未知的抽奖接口: {action}"}, 404)
            except Exception as e:
                self._serve_json({"status": "error", "message": f"服务器内部错误: {str(e)}"}, 500)
        else:
            self.send_error(404)

    def _serve_json(self, data, status=200):
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", len(content))
        self.end_headers()
        self.wfile.write(content)

    def _serve_file(self, filename, content_type):
        file_path = os.path.join(STATIC_DIR, filename)
        self._serve_file_path(file_path, content_type)

    def _serve_file_path(self, file_path, content_type):
        try:
            with open(file_path, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", len(content))
            self.end_headers()
            self.wfile.write(content)
        except FileNotFoundError:
            self.send_error(404)

    def log_message(self, format, *args):
        """Custom log format."""
        print(f"[{self.log_date_time_string()}] {format % args}")


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    """Handle requests in separate threads for concurrent access."""
    daemon_threads = True


# --- Startup self-check ---
def _check_http(port, path):
    """GET a local endpoint; returns (state, detail)."""
    try:
        with urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
            if resp.status == 200:
                return "ok", "HTTP 200"
            return "fail", f"HTTP {resp.status}"
    except Exception as e:
        return "fail", str(e)


def _check_config():
    cfg = load_config()
    count = len(cfg.get("urls", []))
    return "ok", f"有效，{count} 个展示链接"


def _check_lottery_db():
    prizes = len(get_lottery_prizes())
    rules = len(get_lottery_rules())
    return "ok", f"正常，{rules} 条规则 / {prizes} 个奖品"


def _check_frpc_tunnel():
    ok, detail = wait_frpc_ready(timeout=8)
    if ok is True:
        return "ok", f"隧道就绪 {detail}"
    if ok is None:
        return "warn", detail
    return "fail", detail


def startup_self_check(port, with_frpc):
    """Run post-startup self-checks and print the report."""
    items = [
        ("展示页 GET /", lambda: _check_http(port, "/")),
        ("管理页 GET /admin", lambda: _check_http(port, "/admin")),
        ("配置接口 GET /api/config", lambda: _check_http(port, "/api/config")),
        ("配置文件 config.json", _check_config),
        ("抽奖数据库 lottery.db", _check_lottery_db),
    ]
    if with_frpc and get_frpc_status()["running"]:
        items.append(("frpc 远程隧道", _check_frpc_tunnel))

    results = []
    for name, fn in items:
        try:
            state, detail = fn()
        except Exception as e:
            state, detail = "fail", str(e)
        results.append((name, state, detail))

    icon = {"ok": "[OK]", "warn": "[警告]", "fail": "[失败]"}
    print("-" * 50)
    print("  启动自检结果")
    for name, state, detail in results:
        line = f"  {icon.get(state, '[?]')} {name}"
        if detail:
            line += f" - {detail}"
        print(line)
    print("-" * 50)


def run_server(host="0.0.0.0", port=DEFAULT_PORT, with_frpc=True):
    """Start the HTTP server, auto-start the frpc tunnel and self-check."""

    def _graceful_exit(signum, frame):
        print(f"\nReceived signal {signum}, shutting down...")
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _graceful_exit)

    ensure_cache_dir()
    init_lottery_db()

    server = ThreadingHTTPServer((host, port), TVWebHandler)
    print("=" * 50)
    print("  TV Web Server")
    print(f"  Display:  http://localhost:{port}/")
    print(f"  Admin:    http://localhost:{port}/admin")

    if with_frpc:
        success, message = start_frpc_process(port)
        print(f"  frpc:     {message.splitlines()[0]}")
    else:
        print("  frpc:     未启动 (--no-frpc)")
    print("=" * 50)

    # Self-check runs in the background so a slow tunnel handshake
    # never delays serving requests.
    threading.Thread(
        target=startup_self_check, args=(port, with_frpc), daemon=True
    ).start()

    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        # Clean up the frpc tunnel process on exit
        stop_frpc_process()
        server.server_close()
        print("\nServer stopped.")


if __name__ == "__main__":
    port = DEFAULT_PORT
    with_frpc = "--no-frpc" not in sys.argv
    for i, arg in enumerate(sys.argv):
        if arg == "--port" and i + 1 < len(sys.argv):
            port = int(sys.argv[i + 1])
    run_server("0.0.0.0", port, with_frpc=with_frpc)
