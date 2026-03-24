#!/Library/Developer/CommandLineTools/usr/bin/python3
import argparse
import html
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None


BASE_URL = "https://oa.feishu.cn/report/v3/api"
SKILL_DIR = Path(__file__).resolve().parents[1]
STATE_DIR = SKILL_DIR / "state"
REGISTRY_FILE = STATE_DIR / "rules.json"


class ApiResponseError(RuntimeError):
    def __init__(self, status: int, body: dict):
        super().__init__(f"api request failed: http={status}")
        self.status = status
        self.body = body


def ensure_state_dir() -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def parse_rule_id(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)
    rule_ids = query.get("ruleId")
    if not rule_ids or not rule_ids[0]:
        raise ValueError("missing ruleId in url")
    return rule_ids[0]


def is_probable_rule_id(value: str) -> bool:
    return value.isdigit() and len(value) >= 10


def build_detail_url(rule_id: str) -> str:
    return f"https://oa.feishu.cn/report/record/detail?ruleId={rule_id}&routeFrom=/record/list"


def normalize_detail_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError("invalid detail url")
    rule_id = parse_rule_id(url)
    return build_detail_url(rule_id)


def load_registry() -> dict:
    ensure_state_dir()
    return read_json(REGISTRY_FILE, default={"rules": []})


def save_registry(registry: dict) -> None:
    write_json(REGISTRY_FILE, registry)


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def sort_rules(rules: List[dict]) -> List[dict]:
    def key(item: dict):
        return (
            item.get("last_used_at") or "",
            item.get("last_submit_at") or "",
            item.get("updated_at") or "",
            item.get("created_at") or "",
            item.get("name") or "",
        )

    return sorted(rules, key=key, reverse=True)


def upsert_rule(name: str, *, url: Optional[str] = None, rule_id: Optional[str] = None) -> dict:
    registry = load_registry()
    ts = now_iso()
    resolved_rule_id = rule_id
    if url:
        normalized_url = normalize_detail_url(url)
        resolved_rule_id = parse_rule_id(normalized_url)
    elif resolved_rule_id:
        if not is_probable_rule_id(resolved_rule_id):
            raise ValueError("invalid rule_id")
        normalized_url = build_detail_url(resolved_rule_id)
    else:
        raise ValueError("one of url or rule_id is required")
    rules = registry.setdefault("rules", [])

    updated = None
    for item in rules:
        if item["name"] == name or item["rule_id"] == resolved_rule_id:
            item["name"] = name
            item["rule_id"] = resolved_rule_id
            item["url"] = normalized_url
            item["updated_at"] = ts
            updated = item
            break
    if updated is None:
        updated = {
            "name": name,
            "rule_id": resolved_rule_id,
            "url": normalized_url,
            "created_at": ts,
            "updated_at": ts,
        }
        rules.append(updated)
    save_registry(registry)
    return updated


def list_rules() -> List[dict]:
    return sort_rules(load_registry().get("rules", []))


def remember_rule(rule: dict, **updates) -> dict:
    registry = load_registry()
    rules = registry.setdefault("rules", [])
    ts = now_iso()
    rule_id = rule["rule_id"]
    url = rule["url"]
    name = rule.get("name") or rule_id

    current = None
    for item in rules:
        if item["rule_id"] == rule_id:
            current = item
            break

    if current is None:
        current = {
            "name": name,
            "rule_id": rule_id,
            "url": url,
            "created_at": ts,
        }
        rules.append(current)
    else:
        current["url"] = url
        if current.get("name") == current["rule_id"] or name != rule_id:
            current["name"] = name

    current["updated_at"] = ts
    for key, value in updates.items():
        if value is not None:
            current[key] = value
    save_registry(registry)
    return current


def resolve_rule(identifier: str) -> dict:
    if identifier.startswith("http://") or identifier.startswith("https://"):
        rule_id = parse_rule_id(identifier)
        url = normalize_detail_url(identifier)
        return {"name": rule_id, "rule_id": rule_id, "url": url}
    if is_probable_rule_id(identifier):
        return {"name": identifier, "rule_id": identifier, "url": build_detail_url(identifier)}

    matches = []
    for item in list_rules():
        if item["name"] == identifier or item["rule_id"] == identifier:
            return item
        if identifier in item["name"]:
            matches.append(item)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValueError(f"ambiguous rule identifier: {identifier}")
    raise ValueError(f"unknown rule: {identifier}")


def rule_paths(rule_id: str) -> dict:
    rule_dir = STATE_DIR / rule_id
    return {
        "rule_dir": rule_dir,
        "profile_dir": rule_dir / "profile",
        "state_file": rule_dir / "storage-state.json",
        "cookie_file": rule_dir / "cookie-header.txt",
        "template_file": rule_dir / "template.json",
        "last_preview_file": rule_dir / "last-preview-payload.json",
        "last_payload_file": rule_dir / "last-payload.json",
        "last_response_file": rule_dir / "last-submit-response.json",
    }


def feishu_cookies(cookies: List[dict]) -> List[dict]:
    return [item for item in cookies if "feishu.cn" in item.get("domain", "")]


def cookie_header_from_cookies(cookies: List[dict]) -> str:
    return "; ".join(f"{item['name']}={item['value']}" for item in cookies if item.get("name"))


def load_cookie_header_from_state(state_file: Path) -> str:
    state = read_json(state_file, default={"cookies": []})
    cookies = feishu_cookies(state.get("cookies", []))
    if not cookies:
        raise ValueError(f"no feishu cookies found in {state_file}")
    return cookie_header_from_cookies(cookies)


def find_cookie_value(cookie_header: str, name: str) -> Optional[str]:
    prefix = f"{name}="
    for item in cookie_header.split(";"):
        item = item.strip()
        if item.startswith(prefix):
            return item[len(prefix) :]
    return None


def make_log_id() -> str:
    return f"02{int(time.time() * 1000)}{secrets.token_hex(12)}"


def request_raw_json(
    endpoint: str,
    *,
    cookie_header: str,
    csrf_token: Optional[str],
    body: Optional[dict],
    rule_id: str,
    locale: str = "zh",
    timezone: str = "-480",
) -> tuple[int, dict]:
    headers = {
        "content-type": "application/json",
        "cookie": cookie_header,
        "referer": f"https://oa.feishu.cn/report/record/detail?ruleId={rule_id}&routeFrom=/record/list",
        "x-larkgw-use-lark-session": "1",
    }
    if locale:
        headers["accept-language"] = locale
        headers["locale"] = locale
    if timezone:
        headers["timezone"] = timezone
    if csrf_token:
        log_id = make_log_id()
        headers["x-lgw-csrf-token"] = csrf_token
        headers["x-lgw-os-type"] = "3"
        headers["x-lgw-terminal-type"] = "2"
        headers["x-steam-logid"] = log_id
        headers["x-tt-logid"] = log_id

    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(f"{BASE_URL}/{endpoint}", data=data, headers=headers, method="POST")

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = exc.code

    try:
        parsed = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        parsed = {"parse_error": str(exc), "raw": raw[:2000]}
    return status, parsed


def is_auth_failure(status: int, body: dict) -> bool:
    code = body.get("code") if isinstance(body, dict) else None
    raw = body.get("raw", "") if isinstance(body, dict) else ""
    if status in {401, 403}:
        return True
    if code in {9499, 99991641}:
        return True
    lowered = raw.lower()
    return "<!doctype html" in lowered or "accounts/page/login" in lowered or "not find in cookie" in lowered


def fetch_template_with_state(state_file: Path, rule_id: str, template_file: Optional[Path] = None) -> dict:
    cookie_header = load_cookie_header_from_state(state_file)
    csrf_token = find_cookie_value(cookie_header, "lgw_csrf_token")
    status, body = request_raw_json(
        "GetUserRuleWriteView",
        cookie_header=cookie_header,
        csrf_token=csrf_token,
        body={"ruleId": rule_id, "isSupply": 0, "commitTime": 0},
        rule_id=rule_id,
    )
    if status != 200 or body.get("code") != 0:
        raise ApiResponseError(status, body)
    detail = body["data"]["userRuleWriteViewWriteVO"]
    if template_file:
        write_json(template_file, detail)
    return detail


def field_summary(report_detail: dict) -> List[dict]:
    result = []
    for definition in report_detail.get("form", {}).get("fieldDefinitions", []):
        result.append(
            {
                "id": definition.get("id"),
                "title": definition.get("title"),
                "component": definition.get("component"),
                "required": "required" in definition.get("validate", []),
            }
        )
    return result


def build_plain_rich_text(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        payload = {
            "html": '<div data-zone-id="0" data-line-index="0" data-line="true" style="white-space: pre-wrap;"></div>',
            "text": "\n",
            "deltaSet": {"_deltas": {"0": {"ops": [{"insert": "\n"}], "zoneId": "0", "zoneType": "Z"}}},
            "isEmpty": True,
            "at": [],
        }
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    normalized = text if text.endswith("\n") else text + "\n"
    lines = normalized.rstrip("\n").split("\n")
    html_lines = "".join(
        f'<div data-zone-id="0" data-line-index="{idx}" data-line="true" style="white-space: pre-wrap;">{html.escape(line)}</div>'
        for idx, line in enumerate(lines)
    )
    payload = {
        "html": html_lines,
        "text": normalized,
        "deltaSet": {"_deltas": {"0": {"ops": [{"insert": normalized}], "zoneId": "0", "zoneType": "Z"}}},
        "isEmpty": False,
        "at": [],
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def apply_field_values(report_detail: dict, replacements: Dict[str, str]) -> dict:
    result = deepcopy(report_detail)
    form = result.get("form", {})
    definitions = {item.get("id"): item for item in form.get("fieldDefinitions", [])}
    titles = {item.get("title"): item.get("id") for item in form.get("fieldDefinitions", [])}

    resolved: Dict[str, str] = {}
    for key, value in replacements.items():
        if key in definitions:
            resolved[key] = value
            continue
        if key in titles:
            resolved[titles[key]] = value
            continue
        raise KeyError(f"unknown field key/title: {key}")

    for field_value in form.get("fieldValues", []):
        field_id = field_value.get("fieldDefinitionId")
        definition = definitions.get(field_id, {})
        if field_id not in resolved:
            continue
        replacement = resolved[field_id]
        if definition.get("component") == "attachment":
            field_value["value"] = replacement if replacement.strip() else "[]"
            field_value["valueType"] = 0
            continue
        field_value["value"] = build_plain_rich_text(replacement)
        field_value["valueType"] = 1
    return {"reportDetail": result}


def preview_field_values(report_detail: dict, replacements: Dict[str, str]) -> List[dict]:
    form = report_detail.get("form", {})
    definitions = {item.get("id"): item for item in form.get("fieldDefinitions", [])}
    titles = {item.get("title"): item.get("id") for item in form.get("fieldDefinitions", [])}

    resolved: Dict[str, str] = {}
    for key, value in replacements.items():
        if key in definitions:
            resolved[key] = value
            continue
        if key in titles:
            resolved[titles[key]] = value
            continue
        raise KeyError(f"unknown field key/title: {key}")

    preview = []
    for definition in form.get("fieldDefinitions", []):
        field_id = definition.get("id")
        if field_id not in resolved:
            continue
        preview.append(
            {
                "id": field_id,
                "title": definition.get("title"),
                "component": definition.get("component"),
                "required": "required" in definition.get("validate", []),
                "value": resolved[field_id],
            }
        )
    return preview


def load_replacements(path: Path) -> Dict[str, str]:
    value = read_json(path)
    if not isinstance(value, dict):
        raise ValueError("fields file must be a JSON object")
    return {str(k): "" if v is None else str(v) for k, v in value.items()}


def submit_with_state(state_file: Path, rule_id: str, payload: dict) -> dict:
    cookie_header = load_cookie_header_from_state(state_file)
    csrf_token = find_cookie_value(cookie_header, "lgw_csrf_token")
    status, body = request_raw_json(
        "PutReportDetail",
        cookie_header=cookie_header,
        csrf_token=csrf_token,
        body=payload,
        rule_id=rule_id,
    )
    if status != 200 or body.get("code") != 0:
        raise ApiResponseError(status, body)
    return body


def capture_login(rule: dict, paths: dict, timeout_seconds: int) -> None:
    if sync_playwright is None:
        raise RuntimeError("playwright is not installed in the current Python environment")

    paths["rule_dir"].mkdir(parents=True, exist_ok=True)
    paths["profile_dir"].mkdir(parents=True, exist_ok=True)
    snapshot = {"saved": False}

    def save_snapshot(context, reason: str) -> None:
        cookies = feishu_cookies(context.cookies())
        context.storage_state(path=str(paths["state_file"]))
        write_text(paths["cookie_file"], cookie_header_from_cookies(cookies))
        snapshot["saved"] = True
        print(json.dumps({"event": "session_saved", "reason": reason}, ensure_ascii=False))

    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(paths["profile_dir"]),
            headless=False,
            viewport={"width": 1440, "height": 960},
        )

        def on_response(response):
            if (
                not snapshot["saved"]
                and response.status == 200
                and response.url == f"{BASE_URL}/GetUserRuleWriteView"
            ):
                save_snapshot(context, "GetUserRuleWriteView")

        context.on("response", on_response)

        page = context.pages[0] if context.pages else context.new_page()
        page.goto(rule["url"], wait_until="domcontentloaded")

        start = time.time()
        while True:
            if snapshot["saved"]:
                break
            if timeout_seconds and time.time() - start > timeout_seconds:
                raise TimeoutError("login timed out before GetUserRuleWriteView succeeded")
            open_pages = [item for item in context.pages if not item.is_closed()]
            if not open_pages:
                raise RuntimeError("browser was closed before session snapshot was captured")
            open_pages[0].wait_for_timeout(500)

        try:
            save_snapshot(context, "shutdown")
        except Exception:  # noqa: BLE001
            pass
        context.close()


def ensure_login_and_template(rule: dict, paths: dict, timeout_seconds: int) -> dict:
    capture_login(rule, paths, timeout_seconds)
    template = fetch_template_with_state(paths["state_file"], rule["rule_id"], paths["template_file"])
    return {
        "rule": rule,
        "state_file": str(paths["state_file"]),
        "cookie_file": str(paths["cookie_file"]),
        "template_file": str(paths["template_file"]),
        "fields": field_summary(template),
    }


def ensure_template(rule: dict, paths: dict, *, refresh: bool, auto_login: bool, timeout_seconds: int) -> dict:
    if not paths["state_file"].exists():
        if not auto_login:
            raise FileNotFoundError("missing session state, run login first or pass --auto-login")
        ensure_login_and_template(rule, paths, timeout_seconds)

    if paths["template_file"].exists() and not refresh:
        return read_json(paths["template_file"])

    try:
        return fetch_template_with_state(paths["state_file"], rule["rule_id"], paths["template_file"])
    except ApiResponseError as exc:
        if auto_login and is_auth_failure(exc.status, exc.body):
            ensure_login_and_template(rule, paths, timeout_seconds)
            return read_json(paths["template_file"])
        raise


def cmd_register(args: argparse.Namespace) -> int:
    rule = upsert_rule(args.name, url=args.url, rule_id=args.rule_id)
    print(json.dumps({"ok": True, "rule": rule}, ensure_ascii=False, indent=2))
    return 0


def cmd_list_rules(_: argparse.Namespace) -> int:
    print(json.dumps({"rules": list_rules()}, ensure_ascii=False, indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    rule = resolve_rule(args.rule)
    paths = rule_paths(rule["rule_id"])
    template = read_json(paths["template_file"])
    payload = {
        "rule": rule,
        "paths": {key: str(value) for key, value in paths.items()},
        "has_session": paths["state_file"].exists(),
        "has_cookie_header": paths["cookie_file"].exists(),
        "has_template": paths["template_file"].exists(),
        "fields": field_summary(template) if template else [],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    rule = resolve_rule(args.rule)
    paths = rule_paths(rule["rule_id"])
    payload = ensure_login_and_template(rule, paths, args.timeout_seconds)
    rule = remember_rule(rule, last_login_at=now_iso(), last_used_at=now_iso())
    print(json.dumps({"ok": True, **payload}, ensure_ascii=False, indent=2))
    return 0


def cmd_show_fields(args: argparse.Namespace) -> int:
    rule = resolve_rule(args.rule)
    paths = rule_paths(rule["rule_id"])
    template = ensure_template(
        rule,
        paths,
        refresh=args.refresh_template,
        auto_login=args.auto_login,
        timeout_seconds=args.timeout_seconds,
    )
    rule = remember_rule(rule, last_used_at=now_iso())
    print(
        json.dumps(
            {
                "ok": True,
                "rule": rule,
                "template_file": str(paths["template_file"]),
                "fields": field_summary(template),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_preview(args: argparse.Namespace) -> int:
    rule = resolve_rule(args.rule)
    paths = rule_paths(rule["rule_id"])

    template = ensure_template(
        rule,
        paths,
        refresh=args.refresh_template,
        auto_login=args.auto_login,
        timeout_seconds=args.timeout_seconds,
    )
    replacements = load_replacements(Path(args.fields_json))
    preview = preview_field_values(template, replacements)
    payload = apply_field_values(template, replacements)
    payload_file = Path(args.payload_out) if args.payload_out else paths["last_preview_file"]
    write_json(payload_file, payload)
    rule = remember_rule(rule, last_used_at=now_iso())
    print(
        json.dumps(
            {
                "ok": True,
                "rule": rule,
                "preview": preview,
                "payload_file": str(payload_file),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_submit(args: argparse.Namespace) -> int:
    rule = resolve_rule(args.rule)
    paths = rule_paths(rule["rule_id"])

    template = ensure_template(
        rule,
        paths,
        refresh=args.refresh_template,
        auto_login=args.auto_login,
        timeout_seconds=args.timeout_seconds,
    )
    replacements = load_replacements(Path(args.fields_json))
    payload = apply_field_values(template, replacements)
    payload_file = Path(args.payload_out) if args.payload_out else paths["last_payload_file"]
    response_file = Path(args.out) if args.out else paths["last_response_file"]
    write_json(payload_file, payload)

    try:
        response = submit_with_state(paths["state_file"], rule["rule_id"], payload)
    except ApiResponseError as exc:
        if not args.auto_login or not is_auth_failure(exc.status, exc.body):
            raise
        ensure_login_and_template(rule, paths, args.timeout_seconds)
        template = ensure_template(
            rule,
            paths,
            refresh=True,
            auto_login=False,
            timeout_seconds=args.timeout_seconds,
        )
        payload = apply_field_values(template, replacements)
        write_json(payload_file, payload)
        response = submit_with_state(paths["state_file"], rule["rule_id"], payload)

    rule = remember_rule(rule, last_submit_at=now_iso(), last_used_at=now_iso())
    write_json(response_file, response)
    print(
        json.dumps(
            {
                "ok": True,
                "rule": rule,
                "payload_file": str(payload_file),
                "response_file": str(response_file),
                "response": response,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Submit Feishu reports with cached login state and cached templates.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    register_parser = subparsers.add_parser("register", help="register a report rule alias")
    register_parser.add_argument("--name", required=True)
    source_group = register_parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--url")
    source_group.add_argument("--rule-id")
    register_parser.set_defaults(func=cmd_register)

    list_parser = subparsers.add_parser("list-rules", help="list registered report rules")
    list_parser.set_defaults(func=cmd_list_rules)

    status_parser = subparsers.add_parser("status", help="show local state for a rule")
    status_parser.add_argument("--rule", required=True)
    status_parser.set_defaults(func=cmd_status)

    login_parser = subparsers.add_parser("login", help="open a browser, login, and cache session/template")
    login_parser.add_argument("--rule", required=True)
    login_parser.add_argument("--timeout-seconds", type=int, default=900)
    login_parser.set_defaults(func=cmd_login)

    fields_parser = subparsers.add_parser("show-fields", help="show form fields from the cached or refreshed template")
    fields_parser.add_argument("--rule", required=True)
    fields_parser.add_argument("--auto-login", action="store_true")
    fields_parser.add_argument("--refresh-template", action="store_true")
    fields_parser.add_argument("--timeout-seconds", type=int, default=900)
    fields_parser.set_defaults(func=cmd_show_fields)

    preview_parser = subparsers.add_parser("preview", help="build a payload and show field-level preview without submitting")
    preview_parser.add_argument("--rule", required=True)
    preview_parser.add_argument("--fields-json", required=True)
    preview_parser.add_argument("--auto-login", action="store_true")
    preview_parser.add_argument("--refresh-template", action="store_true")
    preview_parser.add_argument("--timeout-seconds", type=int, default=900)
    preview_parser.add_argument("--payload-out")
    preview_parser.set_defaults(func=cmd_preview)

    submit_parser = subparsers.add_parser("submit", help="submit a report from a field-title JSON file")
    submit_parser.add_argument("--rule", required=True)
    submit_parser.add_argument("--fields-json", required=True)
    submit_parser.add_argument("--auto-login", action="store_true")
    submit_parser.add_argument("--refresh-template", action="store_true")
    submit_parser.add_argument("--timeout-seconds", type=int, default=900)
    submit_parser.add_argument("--payload-out")
    submit_parser.add_argument("--out")
    submit_parser.set_defaults(func=cmd_submit)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": str(exc),
                    "type": exc.__class__.__name__,
                    "status": getattr(exc, "status", None),
                    "body": getattr(exc, "body", None),
                },
                ensure_ascii=False,
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
