"""Owner-only, historical shadow scoring. No connection to the execution ledger."""
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sqlite3
import logging
import threading
import requests
import time

from scripts import review_models, review_store
from web import platform_hub as hub
from web import shadow_review as shadow


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def model_input(data):
    # Explicit allowlist, including nested structures. No date, outcome or user data.
    return dict(coin=data["coin"], timeframe="4H", side=data["side"], price=data["price"],
                regime={k: data["regime"][k] for k in
                        ("code", "label", "close", "er", "atr_pct", "atr_rank", "ema20", "ema50")},
                bars_4h=[{k: bar[k] for k in "ohlc"} for bar in data["bars_4h"][-8:]])


def ordered(rows):
    """Deterministic proportional sampling without inspecting returns or exit time."""
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        data = model_input(row["data"])
        identity = (data["coin"], row["strategy"], row["entry"])
        if identity in seen:
            raise ValueError("duplicate entry")
        seen.add(identity)
        rank = digest(["replay-v1", identity])
        rule = hub.evaluate_bypass_deterministic(data, data["regime"])["decision"]
        item = dict(row, data=data, rule=rule, key=digest([shadow.PROMPT, data]))
        groups[(data["coin"], row["entry"][:4])].append((rank, item))
    queue = []
    for group in groups.values():
        for i, (rank, item) in enumerate(sorted(group)):
            queue.append(((i + 0.5) / len(group), rank, item))
    return [item for _, _, item in sorted(queue)]


@lru_cache(maxsize=2)
def load(path, mtime):
    return ordered(json.loads(path.read_text(encoding="utf8")))


def metrics(rows, arm):
    # Realized drawdown in USDT, ordered by close. Simultaneous closes are netted.
    selected = [r for r in rows if arm == "raw" or r[arm]]
    by_time = defaultdict(float)
    wins = losses = 0.
    for r in selected:
        by_time[r["exit"]] += r["net"]
        wins += max(0, r["net"])
        losses += max(0, -r["net"])
    balance = peak = dd = 0.
    for ts in sorted(by_time):
        balance += by_time[ts]
        peak = max(peak, balance)
        dd = max(dd, peak - balance)
    return dict(n=len(selected), net=round(balance, 4), drawdown=round(dd, 4),
                win=round(100 * sum(r["net"] > 0 for r in selected) / len(selected), 1) if selected else None,
                pf=round(wins / losses, 2) if losses else None)


def compare(rows, arms):
    result = {}
    for arm in arms:
        stats = metrics(rows, arm)
        skipped = [r["net"] for r in rows if arm != "raw" and not r[arm]]
        avoided = -sum(x for x in skipped if x < 0)
        missed = sum(x for x in skipped if x > 0)
        result[arm] = dict(stats, avoided=round(avoided, 4), missed=round(missed, 4),
                           delta=round(avoided - missed, 4))
    return result


class ReviewFailure(RuntimeError):
    def __init__(self, exc):
        self.retryable = True
        if isinstance(exc, requests.HTTPError):
            code = exc.response.status_code if exc.response is not None else 0
            self.retryable = code in (408, 429, 500, 502, 503, 504)
            label = {401:"密钥无效", 402:"余额不足", 403:"权限不足", 429:"请求限流"}.get(code, "接口错误")
            reason = f"DeepSeek HTTP {code} · {label}"
        elif isinstance(exc, (requests.Timeout, TimeoutError)):
            reason = "模型请求超时"
        elif isinstance(exc, requests.ConnectionError):
            reason = "模型连接失败"
        elif isinstance(exc, json.JSONDecodeError):
            reason = "模型返回的 JSON 无法解析"
        elif isinstance(exc, (KeyError, TypeError, IndexError, ValueError)):
            reason = {"invalid decision":"模型判断字段或取值不符合要求",
                      "incomplete":"模型输出被截断或拒答"}.get(str(exc), "模型返回结构异常")
        else:
            self.retryable = False
            reason = "内部错误"
        logging.warning("Replay request failed: %s (%s)", reason, type(exc).__name__)
        super().__init__(reason)


class Replay:
    def __init__(self, root: Path, db: Path, uid: int, size: int):
        path = root / "research" / "ai_replay.json"
        all_rows = load(path, path.stat().st_mtime_ns)
        self.size = size
        self.total = len(all_rows)
        self.rows = all_rows[:size] if size else all_rows
        self.uid, self.db = uid, db
        profile = review_store.read().get("profiles", {}).get("deepseek", {})
        self.model = review_models.endpoint("deepseek", profile)[1]
        self.version = digest([uid, self.model, [(r["key"], r["entry"], r["net"]) for r in self.rows]])
        with closing(self.connect()) as c, c:
            c.execute("""CREATE TABLE IF NOT EXISTS replay_results(
                uid INTEGER, model TEXT, fingerprint TEXT, started REAL, result TEXT,
                PRIMARY KEY(uid, model, fingerprint))""")

            c.execute("""CREATE TABLE IF NOT EXISTS replay_jobs(
                uid INTEGER PRIMARY KEY, started REAL, updated REAL, payload TEXT, stop INTEGER)""")
            c.execute("""CREATE TABLE IF NOT EXISTS replay_errors(
                uid INTEGER, model TEXT, fingerprint TEXT, ts REAL, attempt INTEGER, reason TEXT)""")

    def connect(self):
        return sqlite3.connect(self.db, timeout=5)

    def results(self, c):
        return {k: json.loads(v) for k, v in c.execute(
            "SELECT fingerprint,result FROM replay_results WHERE uid=? AND model=? AND result IS NOT NULL",
            (self.uid, self.model))}

    def job(self):
        with closing(self.connect()) as c:
            row = c.execute("SELECT updated, payload, stop FROM replay_jobs WHERE uid=?", (self.uid,)).fetchone()
        if not row:
            return {}
        j = json.loads(row[1])
        j["stop"] = bool(row[2])
        j["elapsed"] = round(row[0] - j["started"])
        if j["running"] and time.time()-row[0] > 240:
            j.update(running=False, message="任务中断，可继续回放")
        return j

    def start(self, version, limit):
        if version != self.version:
            raise ValueError("数据或模型已改变，请刷新")
        if shadow.credentials()[0][1] != self.model:
            raise ValueError("模型已改变")
        with closing(self.connect()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            if self.job().get("running"):
                raise ValueError("已有后台任务运行中")
            done = self.results(c)
            pending = [r["key"] for r in self.rows if r["key"] not in done][:limit]
            if not pending:
                raise ValueError("已经全部完成")
            now = time.time()
            j = dict(started=now, version=version, size=self.size, running=True, target=len(pending),
                     base=sum(r["key"] in done for r in self.rows),
                     success=0, failed=0, retries=0, message="准备运行")
            c.execute("INSERT OR REPLACE INTO replay_jobs VALUES(?,?,?,?,0)",
                      (self.uid, now, now, json.dumps(j)))
        threading.Thread(target=self.worker, args=(j, pending), daemon=True).start()

    def pause(self):
        with closing(self.connect()) as c, c:
            c.execute("UPDATE replay_jobs SET stop=1 WHERE uid=?", (self.uid,))

    def publish(self, j, message):
        j["message"] = message
        with closing(self.connect()) as c, c:
            cur = c.execute("UPDATE replay_jobs SET updated=?,payload=? WHERE uid=? AND started=?",
                            (time.time(), json.dumps(j), self.uid, j["started"]))
            return bool(cur.rowcount)

    def worker(self, j, pending):
        message = "本批结束"
        streak = 0
        try:
            for fingerprint in pending:
                for attempt in range(4):
                    if not self.publish(j, "正在审核" if not attempt else f"正在第 {attempt} 次重试") or self.job()["stop"]:
                        message = "已暂停"
                        return
                    if attempt:
                        j["retries"] += 1
                    try:
                        if not self.step(j["version"], fingerprint):
                            message = "进度有变化，请刷新"
                            return
                        j["success"] += 1
                        streak = 0
                        break
                    except ReviewFailure as exc:
                        reason = str(exc)
                        with closing(self.connect()) as c, c:
                            c.execute("INSERT INTO replay_errors VALUES(?,?,?,?,?,?)",
                                      (self.uid, self.model, fingerprint, time.time(), attempt, reason))
                        if not exc.retryable or attempt == 3:
                            j["failed"] += 1
                            streak += 1
                            if not exc.retryable or streak >= 3:
                                message = f"已暂停 · {reason}"
                                return
                            break
                        delay = (8 if "429" in reason else 2) * 2**attempt
                        self.publish(j, f"{reason}，{delay} 秒后第 {attempt+1} 次重试")
                        for _ in range(delay):
                            time.sleep(1)
                            if self.job()["stop"]:
                                message = "已暂停"
                                return
                self.publish(j, "已处理本笔")
                time.sleep(0.6)
        except Exception as exc:
            message = "已暂停 · " + (str(exc) if isinstance(exc, ValueError) and str(exc) in
                       ("模型已改变，请刷新", "已有请求执行中，请稍后刷新") else "检查密钥或服务状态")
            logging.warning("Replay worker interrupted: %s", type(exc).__name__)
        finally:
            j["running"] = False
            self.publish(j, message)

    def step(self, version, target=None):
        if version != self.version:
            raise ValueError("数据或模型已改变，请刷新后重新确认")
        spec, key = shadow.credentials()
        if spec[1] != self.model:
            raise ValueError("模型已改变，请刷新")
        with closing(self.connect()) as c, c:
            c.execute("BEGIN IMMEDIATE")
            now = time.time()
            if c.execute("SELECT 1 FROM replay_results WHERE uid=? AND result IS NULL AND started>?",
                         (self.uid, now - 180)).fetchone():
                raise ValueError("已有请求执行中，请稍后刷新")
            done = self.results(c)
            item = next((r for r in self.rows if r["key"] not in done and target in (None, r["key"])), None)
            if not item:
                return False
            ident = (self.uid, self.model, item["key"], now)
            c.execute("INSERT OR REPLACE INTO replay_results VALUES(?,?,?,?,NULL)", ident)
        try:
            reply = review_models.structured(item["data"], key, "deepseek", spec,
                                             review_models.FIELDS, shadow.PROMPT, "shadow_entry", 450)
            saved = json.dumps(reply, allow_nan=False)
        except Exception as exc:
            with closing(self.connect()) as c, c:
                c.execute("DELETE FROM replay_results WHERE uid=? AND model=? AND fingerprint=? AND started=?", ident)
            raise ReviewFailure(exc) from None
        with closing(self.connect()) as c, c:
            c.execute("UPDATE replay_results SET result=? WHERE uid=? AND model=? AND fingerprint=? AND started=?",
                      (saved, *ident))
        return True

    def report(self):
        with closing(self.connect()) as c:
            done = self.results(c)
            failures = {k: reason for k, reason in c.execute(
                "SELECT fingerprint,reason FROM replay_errors WHERE uid=? AND model=? ORDER BY ts",
                (self.uid, self.model))}
        records, paired, groups = [], [], defaultdict(list)
        tokens = 0
        for index, r in enumerate(self.rows):
            data = r["data"]
            row = dict(coin=data["coin"], side=data["side"], regime=data["regime"]["label"],
                       strategy=r["strategy"], entry=r["entry"], exit=r["exit"], net=r["net"],
                       rule=r["rule"] == "APPROVE", rule_vote=r["rule"])
            answer = done.get(r["key"])
            if not answer and r["key"] in failures:
                row["error"] = failures[r["key"]]
            if answer:
                tokens += answer.get("usage", {}).get("total_tokens", 0)
                row.update(ai=answer["decision"] == "ACCEPT", reason=answer["reason"],
                           risk=answer["risk"], model=answer["model"])
                paired.append(row)
                if len(self.rows) > 100:
                    groups["首批 100 笔" if index < 100 else "后续验证"].append(row)
                for label in (row["coin"], row["regime"], row["model"]):
                    groups[label].append(row)
            records.append(row)
        arms = ("raw", "rule", "ai")
        return dict(job=self.job(), total=self.total, count=len(records), completed=len(paired), model=self.model,
                    version=self.version, tokens=tokens, baseline=compare(records, arms[:2]),
                    paired=compare(paired, arms), groups=[dict(label=k, stats=compare(g, arms))
                                                          for k, g in groups.items()],
                    records=records)
