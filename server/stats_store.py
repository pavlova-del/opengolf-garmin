"""
Shared pure-Python stats aggregation, delta merging, and snapshot formatting.

Used by both Render (server/app.py) and Modal (ai_extractor/modal_app.py) so
stats persist across Render sleeps and redeploys. No IPs or GPS coordinates are stored.

App user counts ("users") hold one random ID per watch, made up by the app itself, with
the days it was opened, app version and watch model. The IDs never leave this store:
/v1/stats shows totals only.
"""
import copy
import re
import time

MAX_PERSISTED_COURSES = 250
MAX_PERSISTED_ISSUES = 50
MAX_DAILY_DAYS = 90
MAX_USERS_PER_APP = 20000
USER_DAYS_KEPT = 30
USER_APPS = {"drp": "Driving Range Pro", "og": "OpenGolf"}

_USER_ID_RE = re.compile(r"[0-9a-f]{16}")
_VERSION_RE = re.compile(r"\d{1,3}(\.\d{1,3}){1,3}")
_MODEL_RE = re.compile(r"[0-9A-Z-]{1,16}")


def parse_ping(app: str, user_id: str, version: str, model: str) -> dict:
    """Validate one "app opened today" ping; raises ValueError when it isn't one of ours."""
    if app not in USER_APPS:
        raise ValueError("Unknown app")
    if not _USER_ID_RE.fullmatch(user_id):
        raise ValueError("Invalid id")
    return {
        "app": app,
        "id": user_id,
        "v": version if _VERSION_RE.fullmatch(version) else "unknown",
        "m": model if _MODEL_RE.fullmatch(model) else "unknown",
    }


def empty_raw_stats(now_ts: float = None) -> dict:
    ts = time.time() if now_ts is None else now_ts
    return {
        "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)),
        "endpoints": {},
        "clients": {},
        "hole_sources": {},
        "zero_result_searches": 0,
        "courses": {},
        "daily": {},
        "recent_issues": [],
        "users": {},
    }


def is_empty_delta(raw: dict) -> bool:
    return not raw.get("endpoints") and not raw.get("recent_issues")


def record_event_into(
    raw: dict,
    path: str,
    status: int,
    elapsed_ms: int,
    client_family: str,
    diag: dict,
    payload: dict,
    now_ts: float = None,
) -> None:
    """Mutate a raw stats dict in place with one privacy-safe request event."""
    if path in ("/", "/health", "/v1/stats"):
        return

    ts = time.time() if now_ts is None else now_ts
    day = time.strftime("%Y-%m-%d", time.gmtime(ts))
    iso_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))

    ep = raw["endpoints"].setdefault(path, {
        "count": 0, "errors": 0, "cache_hits": 0,
        "total_ms": 0, "max_ms": 0, "statuses": {},
    })
    ep["count"] += 1
    ep["total_ms"] += elapsed_ms
    if elapsed_ms > ep["max_ms"]:
        ep["max_ms"] = elapsed_ms
    if status >= 400:
        ep["errors"] += 1
    if diag.get("cache") == "hit":
        ep["cache_hits"] += 1
    st_key = str(status)
    ep["statuses"][st_key] = ep["statuses"].get(st_key, 0) + 1

    # Pings come from other apps, so keep them out of the OpenGolf request totals below.
    if path == "/v1/ping":
        ping = diag.get("ping")
        if status == 200 and ping:
            day_no = int(ts // 86400)
            _merge_user(raw, ping["app"], ping["id"], {
                "first": day_no, "days": [day_no], "v": ping["v"], "m": ping["m"],
            })
        return

    raw["clients"][client_family] = raw["clients"].get(client_family, 0) + 1

    drow = raw["daily"].setdefault(day, {
        "requests": 0, "nearby": 0, "searches": 0, "course_loads": 0, "hole_maps": 0, "errors": 0,
    })
    drow["requests"] += 1
    if status >= 400:
        drow["errors"] += 1
    if path == "/v1/nearby":
        drow["nearby"] += 1
    elif path == "/v1/search":
        drow["searches"] += 1
    elif path == "/v1/course" and status == 200:
        drow["course_loads"] += 1
    elif path == "/v1/hole" and status == 200:
        drow["hole_maps"] += 1

    if path == "/v1/search" and status == 200:
        courses = payload.get("courses")
        if isinstance(courses, list) and len(courses) == 0:
            raw["zero_result_searches"] += 1

    if path == "/v1/course":
        hsrc = diag.get("hole_src")
        if hsrc:
            raw["hole_sources"][hsrc] = raw["hole_sources"].get(hsrc, 0) + 1
        if status == 200:
            cid = str(payload.get("id") or diag.get("id") or "")
            if cid:
                entry = raw["courses"].get(cid)
                if entry is None:
                    entry = {
                        "id": cid,
                        "name": str(payload.get("name") or "")[:48],
                        "holes": len(payload.get("holes") or []),
                        "maps": int(diag.get("maps_count", 0)),
                        "hole_src": hsrc or "unknown",
                        "loads": 0,
                        "last_seen": iso_ts,
                    }
                    raw["courses"][cid] = entry
                else:
                    if payload.get("name"):
                        entry["name"] = str(payload["name"])[:48]
                    if hsrc:
                        entry["hole_src"] = hsrc
                    if diag.get("maps_count") is not None:
                        entry["maps"] = int(diag["maps_count"])
                entry["loads"] += 1
                entry["last_seen"] = iso_ts

    if status >= 400:
        raw["recent_issues"].append({
            "ts": iso_ts,
            "path": path,
            "status": status,
            "ms": elapsed_ms,
            "id": diag.get("id"),
            "name": diag.get("course_name"),
            "feats": diag.get("feats"),
            "tags": diag.get("tag_summary"),
            "err": (payload.get("error") if isinstance(payload, dict) else None),
        })
        if len(raw["recent_issues"]) > MAX_PERSISTED_ISSUES:
            raw["recent_issues"] = raw["recent_issues"][-MAX_PERSISTED_ISSUES:]

    _trim_raw_stats(raw)


def _merge_user(raw: dict, app: str, user_id: str, new: dict) -> None:
    """Union one user's record into `raw`. Safe to repeat: a resent batch never counts twice."""
    users = raw.setdefault("users", {}).setdefault(app, {})
    old = users.get(user_id)
    if old is None:
        if len(users) < MAX_USERS_PER_APP:
            users[user_id] = {**new, "days": list(new["days"])}
        return
    if max(new["days"]) >= max(old["days"]):
        old["v"], old["m"] = new["v"], new["m"]
    old["first"] = min(old["first"], new["first"])
    days = sorted(set(old["days"]) | set(new["days"]))
    old["days"] = [d for d in days if d > days[-1] - USER_DAYS_KEPT]


def merge_stats_delta(base: dict, delta: dict) -> dict:
    """Merge `delta` raw stats into `base` (mutating and returning `base`)."""
    if not delta:
        return base
    if not base.get("since") or (delta.get("since") and delta["since"] < base["since"]):
        base["since"] = delta.get("since") or base.get("since")

    for p, dep in (delta.get("endpoints") or {}).items():
        bep = base["endpoints"].setdefault(p, {
            "count": 0, "errors": 0, "cache_hits": 0,
            "total_ms": 0, "max_ms": 0, "statuses": {},
        })
        bep["count"] += int(dep.get("count", 0))
        bep["errors"] += int(dep.get("errors", 0))
        bep["cache_hits"] += int(dep.get("cache_hits", 0))
        bep["total_ms"] += int(dep.get("total_ms", 0))
        if int(dep.get("max_ms", 0)) > bep["max_ms"]:
            bep["max_ms"] = int(dep["max_ms"])
        for st, cnt in (dep.get("statuses") or {}).items():
            bep["statuses"][st] = bep["statuses"].get(st, 0) + int(cnt)

    for k, cnt in (delta.get("clients") or {}).items():
        base["clients"][k] = base["clients"].get(k, 0) + int(cnt)

    for k, cnt in (delta.get("hole_sources") or {}).items():
        base["hole_sources"][k] = base["hole_sources"].get(k, 0) + int(cnt)

    base["zero_result_searches"] = int(base.get("zero_result_searches", 0)) + int(delta.get("zero_result_searches", 0))

    for cid, c in (delta.get("courses") or {}).items():
        bc = base["courses"].get(cid)
        if bc is None:
            base["courses"][cid] = copy.deepcopy(c)
        else:
            bc["loads"] = int(bc.get("loads", 0)) + int(c.get("loads", 0))
            if c.get("name"):
                bc["name"] = c["name"]
            if c.get("holes"):
                bc["holes"] = c["holes"]
            if c.get("maps") is not None:
                bc["maps"] = c["maps"]
            if c.get("hole_src"):
                bc["hole_src"] = c["hole_src"]
            if c.get("last_seen", "") > bc.get("last_seen", ""):
                bc["last_seen"] = c["last_seen"]

    for day, drow in (delta.get("daily") or {}).items():
        brow = base["daily"].setdefault(day, {
            "requests": 0, "nearby": 0, "searches": 0, "course_loads": 0, "hole_maps": 0, "errors": 0,
        })
        for field in ("requests", "nearby", "searches", "course_loads", "hole_maps", "errors"):
            brow[field] = int(brow.get(field, 0)) + int(drow.get(field, 0))

    for app, users in (delta.get("users") or {}).items():
        for uid, u in users.items():
            _merge_user(base, app, uid, u)

    issues = delta.get("recent_issues") or []
    if issues:
        base["recent_issues"].extend(issues)
        if len(base["recent_issues"]) > MAX_PERSISTED_ISSUES:
            base["recent_issues"] = base["recent_issues"][-MAX_PERSISTED_ISSUES:]

    _trim_raw_stats(base)
    return base


def _trim_raw_stats(raw: dict) -> None:
    courses = raw.get("courses") or {}
    if len(courses) > MAX_PERSISTED_COURSES:
        ranked = sorted(courses.values(), key=lambda c: (c.get("loads", 0), c.get("last_seen", "")), reverse=True)
        raw["courses"] = {c["id"]: c for c in ranked[:MAX_PERSISTED_COURSES]}

    daily = raw.get("daily") or {}
    if len(daily) > MAX_DAILY_DAYS:
        keep_days = sorted(daily.keys())[-MAX_DAILY_DAYS:]
        raw["daily"] = {d: daily[d] for d in keep_days}


def format_users(raw: dict, model_names: dict = None, now_ts: float = None) -> dict:
    """Per-app user totals (days are UTC). Never includes the IDs themselves."""
    today = int((time.time() if now_ts is None else now_ts) // 86400)
    names = model_names or {}
    out = {}
    for app, users in (raw.get("users") or {}).items():
        versions, models, daily = {}, {}, {}
        for u in users.values():
            versions[u["v"]] = versions.get(u["v"], 0) + 1
            model = names.get(u["m"], u["m"])
            models[model] = models.get(model, 0) + 1
            for d in u["days"]:
                if d > today - USER_DAYS_KEPT:
                    row = daily.setdefault(d, {"active": 0, "new": 0})
                    row["active"] += 1
                    row["new"] += int(d == u["first"])

        def active_since(days_back: int) -> int:
            return sum(1 for u in users.values() if max(u["days"]) > today - days_back)

        out[app] = {
            "name": USER_APPS.get(app, app),
            "total": len(users),
            "today": active_since(1),
            "last_7_days": active_since(7),
            "last_30_days": active_since(30),
            "full": len(users) >= MAX_USERS_PER_APP,
            "daily": {
                time.strftime("%Y-%m-%d", time.gmtime(d * 86400)): daily[d]
                for d in sorted(daily, reverse=True)
            },
            "versions": dict(sorted(versions.items(), key=lambda kv: -kv[1])),
            "models": dict(sorted(models.items(), key=lambda kv: -kv[1])),
        }
    return out


def format_stats_snapshot(
    raw: dict,
    service_version: str,
    started_ts: float,
    persistent: bool,
    synced: bool,
    model_names: dict = None,
) -> dict:
    """Format raw merged stats into the public /v1/stats JSON view."""
    endpoints_out = {}
    for p, ep in (raw.get("endpoints") or {}).items():
        cnt = int(ep.get("count", 0))
        endpoints_out[p] = {
            "count": cnt,
            "errors": int(ep.get("errors", 0)),
            "cache_hits": int(ep.get("cache_hits", 0)),
            "cache_hit_pct": round(100.0 * int(ep.get("cache_hits", 0)) / cnt, 1) if cnt else 0.0,
            "avg_ms": round(int(ep.get("total_ms", 0)) / cnt) if cnt else 0,
            "max_ms": int(ep.get("max_ms", 0)),
            "statuses": dict(ep.get("statuses") or {}),
        }

    top_courses = sorted(
        (raw.get("courses") or {}).values(),
        key=lambda c: (c.get("loads", 0), c.get("last_seen", "")),
        reverse=True,
    )[:50]

    daily = raw.get("daily") or {}
    daily_ordered = {d: daily[d] for d in sorted(daily.keys(), reverse=True)[:30]}

    return {
        "service": "opengolf-api",
        "version": service_version,
        "persistent": persistent,
        "synced": synced,
        "since": raw.get("since"),
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started_ts)),
        "uptime_s": int(time.time() - started_ts),
        "unique_courses_loaded": len(raw.get("courses") or {}),
        "endpoints": endpoints_out,
        "clients": dict(raw.get("clients") or {}),
        "hole_sources": dict(raw.get("hole_sources") or {}),
        "zero_result_searches": int(raw.get("zero_result_searches", 0)),
        "daily": daily_ordered,
        "top_courses": top_courses,
        "recent_issues": list(raw.get("recent_issues") or []),
        "users": format_users(raw, model_names),
    }
