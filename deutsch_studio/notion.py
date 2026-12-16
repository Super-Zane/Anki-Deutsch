"""Scoped, synchronous Notion REST client. Call it on a background worker."""

from datetime import date, datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import socket
import time
from threading import Lock
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request
from uuid import UUID
from .provider import verified_opener


API_VERSION = "2026-03-11"
API_ROOT = "https://api.notion.com/v1"
_config_path = Path(__file__).resolve().parents[1] / ".local" / "notion-sources.json"
_configuration = json.loads(_config_path.read_text(encoding="utf-8")) if _config_path.is_file() else {}
CARDS_SOURCE = os.environ.get("DEUTSCH_STUDIO_CARDS_SOURCE", _configuration.get("CARDS_SOURCE", str(UUID(int=1))))
ARCHIVE_SOURCE = os.environ.get("DEUTSCH_STUDIO_ARCHIVE_SOURCE", _configuration.get("ARCHIVE_SOURCE", str(UUID(int=2))))
GERMAN_BACKEND = os.environ.get("DEUTSCH_STUDIO_GERMAN_BACKEND", _configuration.get("GERMAN_BACKEND", str(UUID(int=3))))

_CARD_SCHEMA = {
    "题目": "title", "模块": "select", "德语速览": "rich_text", "记忆线索": "rich_text",
    "原知识页": "url", "关联学习证据": "relation", "上次练习": "date", "下次复习": "date",
    "连续独立正确": "number", "复习阶段": "select", "最新反馈": "rich_text",
}
_ARCHIVE_SCHEMA = {
    "学习主题": "title", "模块": "select", "证据类型": "select", "证据日期": "date",
    "复习优先级": "select", "最新观察": "rich_text", "下一步训练": "rich_text", "原知识页": "url",
}
_KINDS = {"correction": "真实纠错", "mock_exam": "模考", "retest": "复测", "timing":"待评估"}
_PRIORITY = {"高", "中", "低"}
_MODULES = {"词汇", "语法", "口语", "听力", "阅读", "写作"}
_TEXT_FIELDS = {
    "observation": "观察", "next_training": "下一步训练", "field": "字段",
    "given": "作答", "expected": "正确表达", "error_type": "错误类型",
}
_FLAGS = {"hint_used": "使用提示", "independent_correct": "独立正确",
          "cross_day": "跨日复测", "transfer": "新语境应用"}
_BLOCK_TYPES = {
    "paragraph", "heading_1", "heading_2", "heading_3", "bulleted_list_item",
    "numbered_list_item", "quote", "callout", "toggle", "to_do", "table",
    "table_row", "column_list", "column",
}
_EXCLUDED_PAGES = {
    UUID(value).hex for value in _configuration.get("EXCLUDED_PAGES", ())
} | {UUID(CARDS_SOURCE).hex, UUID(ARCHIVE_SOURCE).hex}
_ID = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)
_PAGE_SUFFIX = re.compile(r"(?:^|[-/])(" + _ID.pattern + r")/?$", re.I)
_RECEIPT = "DeutschStudio evidence v1 "
_SNAPSHOT = "DeutschStudio archive snapshot v1 "


class NotionError(Exception):
    """Sanitized error and retry metadata suitable for the local outbox."""

    def __init__(self, code, *, status=None, retryable=False, retry_after=None,
                 receipt_rejected=False):
        super().__init__(f"Notion {code}" if status is None else f"Notion {code} ({status})")
        self.code = code
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.receipt_rejected = receipt_rejected


def _obj(value):
    return value if isinstance(value, dict) else {}


def _compact(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise NotionError("invalid_page_id")
    return UUID(value).hex


def _stamp(value, *, timestamp=False):
    if not isinstance(value, str):
        raise NotionError("invalid_date")
    try:
        if not timestamp and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value).isoformat()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value):
            raise ValueError
        parsed = datetime.fromisoformat(value).astimezone(timezone.utc)
        return parsed.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except (ValueError, OverflowError):
        raise NotionError("invalid_date") from None


def _date_order(value):
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    value = _stamp(value)
    return datetime.fromisoformat(value if len(value) > 10 else f"{value}T00:00:00Z")


def _prop(page, name, kind):
    prop = _obj(_obj(page.get("properties")).get(name))
    if prop.get("type") != kind or kind not in prop:
        raise NotionError("page_schema_mismatch")
    return prop[kind]


def _text(items):
    if not isinstance(items, list):
        raise NotionError("invalid_rich_text")
    return "".join(
        str(item.get("plain_text", _obj(item.get("text")).get("content", "")))
        for entry in items if (item := _obj(entry))
    )


def _rich(value):
    return [
        {"type": "text", "text": {"content": value[i:i + 1000]}}
        for i in range(0, len(value), 1000)
    ]


def _paragraph(marker, body):
    return {"type": "paragraph", "paragraph": {"rich_text": _rich(marker) + _rich("\n" + body)}}


def _select(page, name):
    return _obj(_prop(page, name, "select")).get("name") or ""


def _date(page, name):
    return _obj(_prop(page, name, "date")).get("start") or ""


def _source_id(url):
    if not isinstance(url, str) or len(url) > 2000 or any(ord(c) < 33 for c in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.netloc.lower() not in {
        "notion.so", "www.notion.so", "app.notion.com", "notion.com", "www.notion.com",
    }:
        return None
    match = _PAGE_SUFFIX.search(parts.path)
    return _compact(match[1]) if match else None


def _source_key(url):
    if not isinstance(url, str) or not url or len(url) > 2000 or any(ord(c) < 33 for c in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme == "https" and parts.hostname
                and parts.username is None and parts.password is None):
            return _source_id(url) or url
    except ValueError:
        pass
    return None


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def _event(values):
    if not isinstance(values, dict) or values.get("verified") is not True:
        raise NotionError("unverified_event")
    event_id = values.get("id")
    kind = values.get("kind")
    if (not isinstance(event_id, str) or not 1 <= len(event_id) <= 200 or not event_id.strip()
            or not isinstance(kind, str) or kind not in _KINDS):
        raise NotionError("invalid_event")
    event = {"id": event_id,"kind": kind,"occurred": _stamp(values.get("occurred"))}
    if values.get("subject") is not None:
        topic=_obj(values["subject"])
        title,source,module=topic.get("title"),topic.get("source"),topic.get("module")
        if (values.get("card_id") or not isinstance(title,str) or not 1<=len(title.strip())<=180 or
                not isinstance(module,str) or module not in _MODULES|{"同义替换"} or not isinstance(source,str)
                or (source and (not _source_id(source) or _source_id(source) in _EXCLUDED_PAGES))
                or (not source and not title.startswith(("Anki A2 · ","Anki B1 · ")) and not
                    (kind=="timing" and values.get("mode")=="daily" and title=="德语每日复盘 · "+event["occurred"]
                     and event_id in ("ai-day-"+event["occurred"]+"-preview","ai-day-"+event["occurred"]+"-final")))
                or values.get("fsrs_next") is not None):
            raise NotionError("invalid_standalone_topic")
        event.update(card_id="",subject=dict(title=title.strip(),source=source,module=module,ref=_compact(topic.get("ref"))))
    else:
        event["card_id"]=_compact(values.get("card_id"))
        if values.get("origin_hash"):
            if not isinstance(values["origin_hash"],str) or not re.fullmatch("[a-f0-9]{64}",values["origin_hash"]):
                raise NotionError("invalid_source_version")
            event["origin_hash"]=values["origin_hash"]
    if type(values.get("sequence_ms")) is int and 0<values["sequence_ms"]<10**16:
        event["sequence_ms"]=values["sequence_ms"]
    for field in _TEXT_FIELDS:
        value = values.get(field, "")
        if not isinstance(value, str) or len(value) > 4000:
            raise NotionError("invalid_event_text")
        event[field] = value.strip()
    if not event["observation"]:
        raise NotionError("missing_observation")
    for field in _FLAGS:
        if field in values:
            if not isinstance(values[field], bool):
                raise NotionError("invalid_event_flag")
            event[field] = values[field]
    priority = values.get("priority")
    if priority is not None:
        if not isinstance(priority, str) or priority not in _PRIORITY:
            raise NotionError("invalid_priority")
        event["priority"] = priority
    mode = values.get("mode", "sprint")
    if mode not in ("sprint", "fsrs", "daily", "output") or (mode=="daily")!=(kind=="timing"):
        raise NotionError("invalid_mode")
    event["mode"] = mode
    if values.get("fsrs_next") is not None:
        if mode != "fsrs" or values.get("fsrs_verified") is not True:
            raise NotionError("unverified_fsrs_date")
        event["fsrs_next"] = _stamp(values["fsrs_next"])
    return event


class Notion:
    def __init__(self, token: str, *, opener=None, timeout: float = 15, allowed_page_ids=()):
        if (not isinstance(token, str) or not token or not token.isascii()
                or any(not 33 <= ord(char) <= 126 for char in token)):
            raise NotionError("invalid_token")
        self._token = token
        self._authorized_origins=frozenset(_compact(v) for v in allowed_page_ids)
        self._opener = verified_opener() if opener is None else opener
        self._interval=0.36 if opener is None else 0
        self._next_request=0
        self._timeout = timeout
        self._schemas = None
        self._bot_id = None
        self._write_lock = Lock()
        self._pending = set()

    def _request(self, method, path, *, body=None, query=None, before_send=None):
        url = API_ROOT + path
        if query:
            url += "?" + urlencode(query)
        data = None if body is None else json.dumps(body, ensure_ascii=True).encode()
        if data is not None and len(data) > 500_000:
            raise NotionError("payload_limit")
        request = Request(url, method=method, data=data, headers={
            "User-Agent": "DeutschStudio/1.0 (Anki macOS)", "Authorization": f"Bearer {self._token}",
            "Notion-Version": API_VERSION,
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        if self._interval:
            wait=self._next_request-time.monotonic()
            if wait>0:time.sleep(wait)
            self._next_request=time.monotonic()+self._interval
        if before_send is not None:
            before_send()
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                raw = response.read(8_000_001)
        except HTTPError as error:
            status = error.code
            wait = error.headers.get("Retry-After", "") if error.headers else ""
            try:
                retry_after = float(wait)
                if not math.isfinite(retry_after) or retry_after < 0:
                    retry_after = None
            except ValueError:
                retry_after = None
            error.close()
            raise NotionError("http_error", status=status, retry_after=retry_after,
                              retryable=status in (408, 409, 429) or status >= 500) from None
        except (URLError, OSError, HTTPException) as exc:
            # DNS and explicit connection refusal happen before the server
            # receives this request. A timeout after send remains ambiguous.
            cause=exc.reason if isinstance(exc,URLError) else exc
            rejected=isinstance(cause,(socket.gaierror,ConnectionRefusedError))
            raise NotionError("connect_failed" if rejected else "transport_error",retryable=True) from None
        try:
            result = json.loads(raw) if len(raw) <= 8_000_000 else None
        except (ValueError, RecursionError):
            result = None
        if not isinstance(result, dict):
            raise NotionError("invalid_response", retryable=True)
        return result

    def _list(self, method, path, *, body=None):
        cursor, seen = None, set()
        while True:
            args = {"page_size": 100}
            if cursor is not None:
                args["start_cursor"] = cursor
            result = (self._request(method, path, body={**(body or {}), **args})
                      if method == "POST" else self._request(method, path, query=args))
            if _obj(result.get("request_status")).get("type") == "incomplete":
                raise NotionError("incomplete_query")
            if (result.get("object") != "list" or not isinstance(result.get("results"), list)
                    or not isinstance(result.get("has_more"), bool)):
                raise NotionError("invalid_page_list", retryable=True)
            for item in result["results"]:
                if not isinstance(item, dict):
                    raise NotionError("invalid_page_list", retryable=True)
                yield item
            if not result["has_more"]:
                return
            cursor = result.get("next_cursor")
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise NotionError("invalid_cursor", retryable=True)
            seen.add(cursor)

    def validate(self) -> dict:
        """Retrieve and verify both configured data sources without mutating Notion."""
        self._schemas = None
        schemas = {}
        for source, expected in ((CARDS_SOURCE, _CARD_SCHEMA), (ARCHIVE_SOURCE, _ARCHIVE_SCHEMA)):
            result = self._request("GET", f"/data_sources/{source}")
            if result.get("object") != "data_source" or _compact(result.get("id")) != _compact(source):
                raise NotionError("wrong_data_source")
            properties = _obj(result.get("properties"))
            for name, kind in expected.items():
                if _obj(properties.get(name)).get("type") != kind:
                    raise NotionError(f"schema_mismatch_{name}")
            schemas[source] = properties
        card_schema = schemas[CARDS_SOURCE]
        relation = _obj(card_schema["关联学习证据"].get("relation"))
        if _compact(relation.get("data_source_id")) != _compact(ARCHIVE_SOURCE):
            raise NotionError("wrong_archive_relation")
        archive_schema = schemas[ARCHIVE_SOURCE]
        expected_options = (
            (card_schema, "模块", _MODULES | {"同义替换"}),
            (card_schema, "复习阶段", {"待练", "复习中", "稳定"}),
            (archive_schema, "模块", _MODULES | {"综合"}),
            (archive_schema, "证据类型", set(_KINDS.values()) | {"自评", "学习目标", "待评估"}),
            (archive_schema, "复习优先级", _PRIORITY),
        )
        for schema, name, names in expected_options:
            options = _obj(schema[name].get("select")).get("options")
            if not isinstance(options, list):
                raise NotionError(f"schema_mismatch_{name}")
            actual = {item["name"] for item in map(_obj, options)
                      if isinstance(item.get("name"), str) and isinstance(item.get("id"), str)
                      and item["id"]}
            if not names <= actual:
                raise NotionError(f"schema_mismatch_{name}")
        self._schemas = schemas
        # A caller inspecting the schema cannot mutate the adapter's verified options.
        return json.loads(json.dumps(schemas))

    def _ensure_schema(self):
        if self._schemas is None:
            self.validate()

    def _check_page(self, page, source, *, page_id=None):
        parent = _obj(page.get("parent"))
        actual = _compact(page.get("id"))
        if (page.get("object") != "page" or parent.get("type") != "data_source_id"
                or _compact(parent.get("data_source_id")) != _compact(source)
                or (page_id is not None and actual != page_id)):
            raise NotionError("page_outside_source")
        return actual

    def _page(self, page_id, source):
        page = self._request("GET", f"/pages/{UUID(page_id)}")
        self._check_page(page, source, page_id=page_id)
        if page.get("in_trash") or page.get("archived") or page.get("is_archived"):
            raise NotionError("inactive_page")
        return page

    def _query(self, source, body):
        for page in self._list("POST", f"/data_sources/{source}/query", body=body):
            self._check_page(page, source)
            if not (page.get("in_trash") or page.get("archived") or page.get("is_archived")):
                yield page

    def _relations(self, page):
        related = _prop(page, "关联学习证据", "relation")
        meta = page["properties"]["关联学习证据"]
        if not isinstance(related, list):
            raise NotionError("invalid_archive_relation")
        if meta.get("has_more"):
            field_id = meta.get("id")
            if not isinstance(field_id, str) or not field_id:
                raise NotionError("invalid_archive_relation")
            # Property IDs in a page response are already URL-encoded by Notion.
            path = f"/pages/{UUID(page['id'])}/properties/{quote(field_id, safe='%')}"
            related = [item.get("relation") for item in self._list("GET", path)]
        return list(dict.fromkeys(_compact(_obj(item).get("id")) for item in related))

    def cards(self, since: str | None = None) -> list[dict]:
        """Return all active cards, or cards edited on or after a UTC watermark."""
        self._ensure_schema()
        body = {"sorts": [{"timestamp": "last_edited_time", "direction": "ascending"}]}
        if since is not None:
            body["filter"] = {
                "timestamp": "last_edited_time",
                "last_edited_time": {"on_or_after": _stamp(since, timestamp=True)},
            }
        cards = {}
        for page in self._query(CARDS_SOURCE, body):
            card_id = _compact(page["id"])
            cards[card_id] = {
                "id": card_id,
                "prompt": _text(_prop(page, "题目", "title")).strip(),
                "answer": _text(_prop(page, "德语速览", "rich_text")).strip(),
                "hint": _text(_prop(page, "记忆线索", "rich_text")).strip(),
                "module": _select(page, "模块"),
                "source": _prop(page, "原知识页", "url") or "",
                "evidence": self._relations(page),
                "edited": _stamp(page.get("last_edited_time"), timestamp=True),
            }
        return list(cards.values())

    def original_updated(self, page_id, *, allowed_page_ids):
        page_id = _compact(page_id)
        if page_id in _EXCLUDED_PAGES or page_id not in {_compact(v) for v in allowed_page_ids}:
            raise NotionError("knowledge_outside_scope")
        data = self._request("GET", f"/pages/{UUID(page_id)}")
        if (_compact(data.get("id")) != page_id or data.get("object") != "page"
                or data.get("archived") or data.get("in_trash")):
            raise NotionError("source_missing")
        return _stamp(data.get("last_edited_time"), timestamp=True)

    def german_children(self):
        """Only physical subpages of this German backend. Do not follow mentions or links."""
        result=[]
        for block in self._list("GET",f"/blocks/{UUID(GERMAN_BACKEND)}/children"):
            if block.get("type")!="child_page" or block.get("in_trash") or block.get("archived"):
                continue
            name=_obj(block.get("child_page")).get("title","")
            if not isinstance(name,str) or not name or re.search(
                    "指南|维护|历史|记录中心|操作说明|备份|旧版|数据库|学习档案|指令|提示词|权限|API|Agent",name,re.I):
                continue
            if not re.search(r"(德语|练习|句型|语法|词汇|搭配|口语|听力|阅读|写作|模考|Deutsch|[A-C][12]\b|Grammatik|Wortschatz)",name,re.I):
                continue
            page_id=_compact(block["id"])
            if page_id not in _EXCLUDED_PAGES:result.append(page_id)
        return result

    def knowledge_blocks(self, card_id: str, *, allowed_page_ids) -> list[dict]:
        """Read a vetted original page's own text and structural children."""
        self._ensure_schema()
        card = self._page(_compact(card_id), CARDS_SOURCE)
        original = _source_id(_prop(card, "原知识页", "url"))
        if (not original or original in _EXCLUDED_PAGES
                or original not in {_compact(value) for value in allowed_page_ids}):
            raise NotionError("knowledge_outside_scope")
        return self.original_blocks(original,allowed_page_ids=allowed_page_ids)

    def original_blocks(self,original,*,allowed_page_ids):
        original=_compact(original)
        if original in _EXCLUDED_PAGES or original not in {_compact(v) for v in allowed_page_ids}:
            raise NotionError("knowledge_outside_scope")
        output, visited = [], {original}

        def read(parent, depth):
            if depth > 12:
                raise NotionError("knowledge_depth_limit")
            for block in self._list("GET", f"/blocks/{UUID(parent)}/children"):
                block_id = _compact(block.get("id"))
                if block_id in visited or len(visited) >= 2000:
                    raise NotionError("knowledge_block_limit")
                visited.add(block_id)
                kind = block.get("type")
                if kind not in _BLOCK_TYPES or block.get("in_trash") or block.get("archived"):
                    continue
                content = _obj(block.get(kind))
                if kind == "table_row":
                    block_text = "\t".join(_text(cell) for cell in content.get("cells", []))
                else:
                    block_text = _text(content.get("rich_text", []))
                if block_text:
                    output.append({"id": block_id, "type": kind, "text": block_text,
                                   "depth": depth, "edited": block.get("last_edited_time", "")})
                if block.get("has_children"):
                    read(block_id, depth + 1)

        read(original, 0)
        return output

    def _select_id(self, field, label):
        options = self._schemas[ARCHIVE_SOURCE][field]["select"]["options"]
        for option in options:
            if _obj(option).get("name") == label:
                return {"select": {"id": option["id"]}}
        raise NotionError("archive_option_missing")

    def _archive_summary(self, page):
        return {
            "证据日期": _date(page, "证据日期"),
            "证据类型": _select(page, "证据类型"),
            "复习优先级": _select(page, "复习优先级"),
            "最新观察": _text(_prop(page, "最新观察", "rich_text")),
            "下一步训练": _text(_prop(page, "下一步训练", "rich_text")),
            "原知识页": _prop(page, "原知识页", "url") or "",
        }

    def _summary_patch(self, event, current):
        values = {
            "证据日期": event["occurred"], "证据类型": _KINDS[event["kind"]],
            "最新观察": event["observation"],
        }
        if event["next_training"]:
            values["下一步训练"] = event["next_training"]
        if "priority" in event:
            values["复习优先级"] = event["priority"]
        properties = {}
        for name, value in values.items():
            if name == "证据日期" and current.get(name):
                if _date_order(current[name]) == _date_order(value):
                    continue
            if current.get(name) == value:
                continue
            if name == "证据日期":
                properties[name] = {"date": {"start": value}}
            elif name in ("证据类型", "复习优先级"):
                properties[name] = self._select_id(name, value)
            else:
                properties[name] = {"rich_text": _rich(value)}
        return properties

    def _archive_query(self, title):
        return self._query(ARCHIVE_SOURCE, {
            "filter": {"property": "学习主题", "title": {"equals": title}},
        })

    def _history(self, page_id):
        if self._bot_id is None:
            bot = self._request("GET", "/users/me")
            if bot.get("object") != "user" or bot.get("type") != "bot":
                raise NotionError("wrong_connection_identity")
            self._bot_id = _compact(bot.get("id"))
        receipts, snapshots = {}, set()
        for block in self._list("GET", f"/blocks/{UUID(page_id)}/children"):
            if block.get("type") != "paragraph" or block.get("archived") or block.get("in_trash"):
                continue
            creator = _obj(block.get("created_by")).get("id")
            if not isinstance(creator, str) or not _ID.fullmatch(creator) or _compact(creator) != self._bot_id:
                continue
            if block.get("last_edited_by") and _compact(_obj(block["last_edited_by"]).get("id")) != self._bot_id:
                continue
            rich = _obj(block.get("paragraph")).get("rich_text", [])
            mark = _text(rich).partition("\n")[0]
            if mark.startswith(_SNAPSHOT):
                snapshots.add(mark.removeprefix(_SNAPSHOT))
            if mark.startswith(_RECEIPT):
                try:
                    value = json.loads(mark.removeprefix(_RECEIPT))
                    key = value["key"]
                    if key in receipts:
                        raise NotionError("duplicate_evidence_receipt")
                    _compact(value["card"])
                    _stamp(value["at"])
                    if "seq" in value and type(value["seq"]) is not int:
                        raise ValueError
                    if value.get("due"):
                        _stamp(value["due"])
                    if not all(re.fullmatch(r"[0-9a-f]{64}", value[name]) for name in ("key", "digest")):
                        raise ValueError
                except (ValueError, KeyError, TypeError):
                    raise NotionError("invalid_evidence_receipt") from None
                receipts[key] = value
        return receipts, snapshots

    def _target_archive(self, card, title, module, source, key, subject_id=None):
        card_id = _compact(card["id"]) if card is not None else _compact(subject_id)
        linked = set(self._relations(card)) if card is not None else set()
        pages = {_compact(page["id"]): page for page in self._archive_query(title)}
        for page_id in linked - pages.keys():
            try:
                pages[page_id] = self._page(page_id, ARCHIVE_SOURCE)
            except NotionError as error:
                if error.code != "inactive_page":
                    raise
        exact, owned, found = [], [], []
        conflict = None
        for page_id, page in pages.items():
            if _select(page, "证据类型") == "学习目标":
                continue
            same_topic = (_text(_prop(page, "学习主题", "title")).strip() == title
                          and _select(page, "模块") == module)
            recorded_source = _source_key(_prop(page, "原知识页", "url"))
            same_source = source is not None and recorded_source == _source_key(source)
            if not (page_id in linked or (same_topic and (same_source or recorded_source is None))):
                continue
            history, snapshots = self._history(page_id)
            candidate = (page, history, snapshots)
            card_history = any(receipt["card"] == card_id for receipt in history.values())
            if key in history:
                found.append(candidate)
            elif card_history:
                owned.append(candidate)
            elif same_topic and (same_source or page_id in linked):
                if history or (source and recorded_source and not same_source):
                    conflict = "archive_topic_conflict"
                else:
                    exact.append(candidate)
            elif same_topic and source is None and not history:
                conflict = "archive_topic_ambiguous"
        matches = found or owned or exact
        if len(matches) > 1:
            raise NotionError("archive_topic_ambiguous")
        if not (found or owned) and conflict:
            raise NotionError(conflict)
        return matches[0] if matches else (None, {}, set())

    def _write_receipt(self, key, before_receipt, method, path, body):
        def begin():
            if before_receipt is not None:
                before_receipt()
            self._pending.add(key)

        try:
            return self._request(method, path, body=body, before_send=begin)
        except NotionError as error:
            # A rate limit or explicit terminal 4xx rejected this particular mutation.
            if error.code=="connect_failed" or (error.status is not None and 400 <= error.status < 500 and error.status not in (408, 409)):
                self._pending.discard(key)
                error.receipt_rejected = True
            raise

    def _snapshot(self, current, snapshots):
        if not any(value for name, value in current.items() if name != "原知识页"):
            return []
        digest = _digest(current)
        if digest in snapshots:
            return []
        body = "\n".join(f"{name}：{value}" for name, value in current.items() if value)
        block = _paragraph(_SNAPSHOT + digest, "原有档案内容\n" + body)
        if len(block["paragraph"]["rich_text"]) > 100:
            raise NotionError("archive_snapshot_too_large")
        return [block]

    def _verify_summary(self, response, patch):
        after = self._archive_summary(response)
        for name, value in patch.items():
            if name == "证据日期":
                agrees = _date_order(after[name]) == _date_order(value["date"]["start"])
            elif "select" in value:
                agrees = self._select_id(name, after[name]) == value
            else:
                agrees = after[name] == _text(value["rich_text"])
            if not agrees:
                raise NotionError("archive_write_unverified", retryable=True)

    def _patch_archive(self, page_id, current, patch, before_mutation=None):
        if not patch:
            return
        current_page = self._page(page_id, ARCHIVE_SOURCE)
        if self._archive_summary(current_page) != current:
            raise NotionError("archive_changed", retryable=True)
        response = self._request("PATCH", f"/pages/{UUID(page_id)}", body={"properties": patch},before_send=before_mutation)
        self._check_page(response, ARCHIVE_SOURCE, page_id=page_id)
        self._verify_summary(response, patch)

    def _link_card(self, original, archive_id, event, receipt, history, before_mutation=None):
        card_id = event["card_id"]
        card = self._page(card_id, CARDS_SOURCE)
        if (_prop(card, "题目", "title") != _prop(original, "题目", "title")
                or _prop(card, "原知识页", "url") != _prop(original, "原知识页", "url")
                or _select(card, "模块") != _select(original, "模块")):
            raise NotionError("review_card_changed", retryable=True)
        patch = {}
        current_relations = self._relations(card)
        if archive_id not in current_relations:
            current_relations.append(archive_id)
            relation = self._schemas[CARDS_SOURCE]["关联学习证据"]["relation"]
            limit = relation.get("limit")
            if len(current_relations) > (min(limit, 100) if isinstance(limit, int) else 100):
                raise NotionError("archive_relation_limit")
            patch["关联学习证据"] = {"relation": [{"id": str(UUID(value))} for value in current_relations]}
        if "due" in receipt:
            latest = max(
                (item for item in history.values() if item["card"] == card_id and item.get("due")),
                key=lambda item: (_date_order(item["at"]),item.get("seq",0),item["key"]),
            )
            if latest == receipt and _date_order(_date(card, "下次复习")) != _date_order(receipt["due"]):
                patch["下次复习"] = {"date": {"start": receipt["due"]}}
        if not patch:
            return
        result = self._request("PATCH", f"/pages/{UUID(card_id)}", body={"properties": patch},before_send=before_mutation)
        self._check_page(result, CARDS_SOURCE, page_id=card_id)
        if "关联学习证据" in patch and not set(current_relations) <= set(self._relations(result)):
            raise NotionError("card_relation_unverified", retryable=True)
        if ("下次复习" in patch and _date_order(_date(result, "下次复习"))
                != _date_order(receipt["due"])):
            raise NotionError("fsrs_mirror_unverified", retryable=True)

    @staticmethod
    def _verify_content(card,fingerprint_expected):
        from .knowledge import fingerprint,plain
        version=fingerprint(dict(prompt=plain(_text(_prop(card,"题目","title"))),module=_select(card,"模块"),
            source=_prop(card,"原知识页","url") or "",answer=plain(_text(_prop(card,"德语速览","rich_text"))),
            hint=plain(_text(_prop(card,"记忆线索","rich_text")))))
        if not fingerprint_expected or version!=fingerprint_expected:
            raise NotionError("review_card_version_changed")

    def mirror(self,event,active):
        if (event.get("mode")!="fsrs" or event.get("fsrs_verified") is not True
                or type(event.get("log_id")) is not int or event["log_id"]<=0):
            raise NotionError("unverified_fsrs_date")
        due=_stamp(event.get("fsrs_next"))
        if len(due)!=10:raise NotionError("invalid_date")
        self._ensure_schema()
        card_id=_compact(event["card_id"])
        current=self._page(card_id,CARDS_SOURCE)
        self._verify_content(current,event.get("origin_hash"))
        if _date(current,"下次复习")==due:return
        def check():
            if not active():raise NotionError("send_paused",retryable=True)
        result=self._request("PATCH",f"/pages/{UUID(card_id)}",before_send=check,
                             body={"properties":{"下次复习":{"date":{"start":due}}}})
        self._check_page(result,CARDS_SOURCE,page_id=card_id)
        if _date(result,"下次复习")!=due:raise NotionError("fsrs_mirror_unverified",retryable=True)

    def push(self, event: dict, *, pending_receipt=False, before_receipt=None, before_mutation=None) -> str:
        """Record one verified event and link its archive. Return the archive page ID."""
        event = _event(event)
        key = _digest(event["id"])
        subject = event.get("subject")
        subject_id=subject["ref"] if subject else event["card_id"]
        receipt = {"key": key, "digest": _digest(event), "card": subject_id,
                   "at": event["occurred"]}
        if event.get("sequence_ms"):
            receipt["seq"]=event["sequence_ms"]
        if "fsrs_next" in event:
            receipt["due"] = event["fsrs_next"]
        caption={"daily":"背词用时复盘","output":"B1 输出练习","fsrs":"FSRS","sprint":"冲刺"}[event["mode"]]
        evidence = [f"{event['occurred']} · {_KINDS[event['kind']]} · {caption}"]
        evidence.extend(f"{label}：{event[name]}" for name, label in _TEXT_FIELDS.items() if event[name])
        evidence.extend(f"{label}：{'是' if event[name] else '否'}" for name, label in _FLAGS.items() if name in event)
        evidence_text = "\n".join(evidence)
        with self._write_lock:
            self._ensure_schema()
            if subject:
                card=None
                title,module,source=subject["title"],subject["module"],subject["source"] or None
                if source:
                    self.original_updated(_source_id(source),allowed_page_ids=self._authorized_origins)
            else:
                card = self._page(event["card_id"], CARDS_SOURCE)
                title = _text(_prop(card, "题目", "title")).strip()
                module = _select(card, "模块")
                source = _prop(card, "原知识页", "url")
                if event.get("origin_hash"):
                    self._verify_content(card,event["origin_hash"])
            if not title or len(title) > 2000 or module not in _MODULES | {"同义替换"}:
                raise NotionError("card_topic_unavailable")
            module = "词汇" if module == "同义替换" else module
            if source and not _source_key(source):
                raise NotionError("invalid_card_source")
            page, history, snapshots = self._target_archive(card, title, module, source, key, subject_id)
            if key not in history and (pending_receipt or key in self._pending):
                raise NotionError("receipt_pending", retryable=True)
            if key in history and any(history[key].get(name) != value for name, value in receipt.items()):
                raise NotionError("event_id_conflict")
            current = self._archive_summary(page) if page is not None else {}
            if key in history:
                receipt = history[key]
            elif page is not None:
                receipt["base"] = _digest(current)
            marker = _RECEIPT + json.dumps(receipt, sort_keys=True, separators=(",", ":"))
            block = _paragraph(marker, evidence_text)
            if page is None:
                patch = self._summary_patch(event, {})
                properties = {
                    **patch,
                    "学习主题": {"title": _rich(title)},
                    "模块": self._select_id("模块", module),
                }
                if source:
                    properties["原知识页"] = {"url": source}
                page = self._write_receipt(key, before_receipt, "POST", "/pages", {
                    "parent": {"type": "data_source_id", "data_source_id": ARCHIVE_SOURCE},
                    "properties": properties, "children": [block],
                })
                page_id = self._check_page(page, ARCHIVE_SOURCE)
                self._verify_summary(page, patch)
                history, _ = self._history(page_id)
            else:
                page_id = _compact(page["id"])
                patch = {}
                later = any((_date_order(value["at"]),value.get("seq",0),value["key"])
                            > (_date_order(event["occurred"]),receipt.get("seq",0),key) for value in history.values())
                if not later and _date_order(current["证据日期"]) <= _date_order(event["occurred"]):
                    patch = self._summary_patch(event, current)
                    if event["kind"]=="timing" and _date_order(current["证据日期"])==_date_order(event["occurred"]) and current["证据类型"]!="待评估":
                        # Add the dated paragraph without replacing a substantive
                        # correction or retest recorded on the same day.
                        patch={k:v for k,v in patch.items() if k=="复习优先级" and event.get("priority")=="高"}
                if key not in history:
                    blocks = self._snapshot(current, snapshots) if patch else []
                    self._write_receipt(key, before_receipt, "PATCH", f"/blocks/{UUID(page_id)}/children",
                                        {"children": [*blocks, block]})
                    history, _ = self._history(page_id)
                if history.get(key) != receipt:
                    raise NotionError("receipt_unverified", retryable=True)
                if patch and receipt.get("base") != _digest(current):
                    raise NotionError("archive_changed")
                self._patch_archive(page_id, current, patch,before_mutation)
            if history.get(key) != receipt:
                raise NotionError("receipt_unverified", retryable=True)
            self._pending.discard(key)
            if card is not None:
                self._link_card(card, page_id, event, receipt, history,before_mutation)
            return page_id
