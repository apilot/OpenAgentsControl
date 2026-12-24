"""Opt-in Z.AI Coding Plan telemetry. No credential discovery, retries or redirects."""
import http.client
import json
import os
import ssl
import time
from datetime import datetime

MAX_BYTES = 131072
HOUR = 3600000
WINDOWS = {
    ("TOKENS_LIMIT", 3, 5): ("5h", 5 * HOUR),
    ("TOKENS_LIMIT", 6, 1): ("weekly", 168 * HOUR),
    ("TIME_LIMIT", 5, 1): ("mcp", 32 * 24 * HOUR),
}


def _window(row, now):
    if not isinstance(row, dict) or not isinstance(row.get("type"), str):
        raise ValueError
    fields = ("unit", "number", "percentage", "nextResetTime")
    if any(type(row.get(field)) is not int for field in fields):
        raise ValueError
    name, span = WINDOWS[row["type"], row["unit"], row["number"]]
    percent, reset = row["percentage"], row["nextResetTime"]
    if not (0 <= percent <= 100 and now < reset <= now + span):
        raise ValueError
    result = {"used_percent": percent, "reset_ms": reset}
    if name == "mcp":
        total, remaining = row.get("usage"), row.get("remaining")
        if type(total) is int and type(remaining) is int and 0 <= remaining <= total:
            result.update(total=total, remaining=remaining)
    return name, result


def parse(payload, now, weekly_optional=False):
    """Decode one response; weekly_optional accepts only a truly absent weekly record."""
    windows = {"5h": None, "weekly": None, "mcp": None}
    result = {"source": "zai", "checked_ms": now, "windows": windows, "status": "unknown"}
    if not isinstance(payload, dict) or payload.get("success") is not True or payload.get("code") != 200:
        return result
    data = payload.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("limits"), list):
        return result
    complete = True
    seen = set()
    weekly_seen = False
    for row in data["limits"]:
        try:
            name, detail = _window(row, now)
        except (KeyError, ValueError):
            complete = False
            continue
        if name != "mcp" and detail["used_percent"] == 100:
            result["status"] = "blocked"
        if name == "weekly":
            weekly_seen = True
        windows[name] = None if name in seen else detail
        seen.add(name)
    unexhausted = windows["5h"] is not None and result["status"] != "blocked"
    weekly_ok = windows["weekly"] is not None or (weekly_optional and not weekly_seen)
    if complete and unexhausted and weekly_ok:
        result["status"] = "ok"
    return result


def _request(key, timeout):
    client = http.client.HTTPSConnection("api.z.ai", timeout=timeout, context=ssl.create_default_context())
    try:
        client.request("GET", "/api/monitor/usage/quota/limit",
                       headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            return None
        body = response.read(MAX_BYTES + 1)
        return json.loads(body) if len(body) <= MAX_BYTES else None
    finally:
        client.close()


def fetch(timeout, weekly_optional=False):
    key = os.getenv("ZAI_CODING_PLAN_API_KEY") or os.getenv("ZAI_API_KEY")
    try:
        payload = _request(key, timeout) if key and key.isascii() and key.isprintable() else None
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        payload = None
    return parse(payload, int(time.time() * 1000), weekly_optional=weekly_optional)


def display(report):
    def local(ms):
        return datetime.fromtimestamp(ms / 1000).astimezone().isoformat(timespec="seconds")

    lines = ["Z.AI · " + local(report["checked_ms"])]
    for key, label in (("5h", "5 ч"), ("weekly", "Неделя"), ("mcp", "MCP")):
        row = report["windows"][key]
        if row is None:
            lines.append(f"{label}: неизвестно")
            continue
        used = row["used_percent"]
        left = (f"{row['remaining']} из {row['total']}" if "remaining" in row
                else f"{100-used}%")
        lines.append(f"{label}: использовано {used}%, осталось {left}, сброс {local(row['reset_ms'])}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(display(fetch(12)))
