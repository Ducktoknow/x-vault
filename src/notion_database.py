"""X Vault Notion database bootstrap, metadata schema and durable selection.

Notion API 2026-03-11 separates database containers from data sources.
Collection initialization is an explicit authenticated user action; importing
this module never creates resources in the user's workspace.
"""
import re
import threading
import time
from urllib.parse import unquote

from .notion import NotionPublisher

_LOCK = threading.Lock()
UUID = re.compile(r"^[0-9a-fA-F-]{32,36}$")
COLLECTION_NAME = "X Vault 收藏库"


def fields():
    def select(names):
        return {"type": "select", "select": {"options": [{"name": name} for name in names]}}
    return {
        "标题": {"type": "title", "title": {}},
        "作者": {"type": "rich_text", "rich_text": {}},
        "来源": select(["X", "TikTok", "小红书", "公众号"]),
        "内容类型": select(["文章", "帖子", "视频"]),
        # Explicit manual user choice. AI must never update this field.
        "阅读状态": select(["待读", "已读", "已实践"]),
        "用途": select(["待实践", "知识参考", "观点", "其他"]),
        "分类": select(["AI工具", "技术开发", "产品创业", "商业", "生活", "其他"]),
        "原文链接": {"type": "url", "url": {}},
        "收藏时间": {"type": "created_time", "created_time": {}},
        "AI关键词": {"type": "multi_select", "multi_select": {"options": []}},
        "AI摘要": {"type": "rich_text", "rich_text": {}},
    }


def ensure_schema(notion, source_id):
    """Serialize saves and upgrades that share the same service process."""
    with _LOCK:
        return _ensure_schema(notion, source_id)


def _ensure_schema(notion, source_id):
    """Add V2.1 columns and rename legacy AI fields without clearing values."""
    source = notion.call("GET", f"/data_sources/{source_id}")
    props = source.get("properties") or {}
    if not props:
        raise RuntimeError("Notion 未返回收藏库字段，无法确认数据库结构")
    changes = {}
    for name, old_name in (("AI关键词", "关键词"), ("AI摘要", "AI 摘要")):
        existing = props.get(name) or props.get(old_name)
        if existing and existing.get("type") != fields()[name]["type"]:
            raise RuntimeError("收藏库的 " + name + " 字段类型不兼容，请先检查 Notion 字段设置")
    for name, old_name in (("AI关键词", "关键词"), ("AI摘要", "AI 摘要")):
        if name not in props:
            if old_name in props:
                old = props[old_name]
                changes[old.get("id") or old_name] = {"name": name}
            else:
                changes[name] = fields()[name]
    if "作者" not in props:
        changes["作者"] = fields()["作者"]
    elif props["作者"].get("type") != "rich_text":
        raise RuntimeError("收藏库的作者字段必须是文本类型，请检查 Notion 字段设置")
    if changes:
        notion.call("PATCH", f"/data_sources/{source_id}", json={"properties": changes})
        props = notion.call("GET", f"/data_sources/{source_id}").get("properties") or {}
        if any(props.get(name, {}).get("type") != fields()[name]["type"]
               for name in ("作者", "AI关键词", "AI摘要")):
            raise RuntimeError("Notion 收藏库字段升级未确认成功，请稍后重试")
    warnings = []
    database_id = (source.get("parent") or {}).get("database_id")
    if database_id:
        try:
            warnings = reorder_views(notion, database_id, source_id, props)
        except Exception:
            warnings.append("收藏库排序或列顺序未确认，可在 Notion 中手动调整")
    return props, bool(changes), warnings



def _property_key(value):
    # Schema IDs can be percent-encoded while view IDs are raw.
    return unquote(value) if isinstance(value, str) else None


def ordered_columns(props, existing=()):
    """Use real property IDs; retain custom columns and their display settings."""
    current = {_property_key(item["property_id"]): item for item in existing if item.get("property_id")}
    names = [name for name in fields() if not name.startswith("AI") and name in props]
    names += [name for name in props if name not in names and name not in
              ("AI关键词", "AI摘要", "关键词", "AI 摘要")]
    names += [name for name in ("关键词", "AI 摘要", "AI关键词", "AI摘要") if name in props]
    result = []
    for name in names:
        prop_id = props[name].get("id")
        if prop_id:
            result.append(dict(current.get(_property_key(prop_id)) or {"property_id": prop_id, "visible": True}))
    # Keep view properties unknown to this source (e.g. special UI columns).
    known = {_property_key(column["property_id"]) for column in result}
    result += [dict(item) for item in existing if _property_key(item.get("property_id")) not in known]
    return result


def reorder_views(notion, database_id, source_id, props):
    """Keep collection tables newest first while preserving filters and layout."""
    warnings = []
    known_fields = set(props) | {_property_key(prop.get("id")) for prop in props.values() if prop.get("id")}
    params = {"database_id": database_id, "page_size": 100}
    while True:
        page = notion.call("GET", "/views", params=params)
        for ref in page.get("results") or []:
            ref = ref.get("view") or ref
            view = notion.call("GET", f"/views/{ref['id']}")
            if view.get("type") != "table" or view.get("data_source_id") != source_id:
                continue
            config = view.get("configuration") or {"type": "table"}
            columns = ordered_columns(props, config.get("properties") or [])
            time_id = (props.get("收藏时间") or {}).get("id") or "收藏时间"
            time_fields = {"收藏时间", _property_key(time_id)}

            def sort_key(item):
                return _property_key(item.get("property") or item.get("property_id"))

            def is_time(item):
                return (item.get("timestamp") == "created_time"
                        or sort_key(item) in time_fields)

            def newest_first(items):
                return (bool(items) and is_time(items[0])
                        and items[0].get("direction") == "descending"
                        and not any(is_time(item) for item in items[1:]))

            current_sorts = view.get("sorts") or []
            # Never prepend a new rule to an opaque sort on every save.
            if any(sort_key(item) not in known_fields
                   and item.get("timestamp") not in ("created_time", "last_edited_time")
                   for item in current_sorts):
                warnings.append("视图「" + str(view.get("name") or ref["id"]) + "」排序字段无法识别，保留原设置")
                continue
            sorts = [{"property": time_id, "direction": "descending"}]
            sorts += [dict(item) for item in current_sorts if not is_time(item)]
            sorted_correctly = newest_first(current_sorts)
            payload = {}
            if columns and columns != config.get("properties"):
                payload["configuration"] = dict(config, type="table", properties=columns)
            if payload or not sorted_correctly:
                # Send sorts explicitly with layout updates: column maintenance
                # must never depend on omitted-sort behavior of the view API.
                payload["sorts"] = sorts
                if "filter" in view:
                    payload["filter"] = view["filter"]
                try:
                    notion.call("PATCH", f"/views/{ref['id']}", json=payload)
                    saved = notion.call("GET", f"/views/{ref['id']}")
                    confirmed = saved.get("sorts") or []
                    if not newest_first(confirmed):
                        warnings.append("视图「" + str(view.get("name") or ref["id"]) + "」收藏时间倒序未确认，请检查视图设置")
                except Exception:
                    warnings.append("视图「" + str(view.get("name") or ref["id"]) + "」排序或列顺序未更新，可在 Notion 中手动调整")
        if not page.get("has_more"):
            return warnings
        cursor = page.get("next_cursor")
        if not cursor or cursor == params.get("start_cursor"):
            raise RuntimeError("Notion 视图分页未返回新的游标")
        params["start_cursor"] = cursor


def init_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS notion_collection (
        id INTEGER PRIMARY KEY CHECK (id=1),
        parent_page_id TEXT NOT NULL,
        database_id TEXT NOT NULL,
        data_source_id TEXT NOT NULL,
        database_url TEXT NOT NULL,
        created_at INTEGER NOT NULL)""")


def read(db):
    return db.execute("SELECT * FROM notion_collection WHERE id=1").fetchone()


def clear(db):
    db.execute("DELETE FROM notion_collection WHERE id=1")


def create(token, parent_page_id, *, publisher_factory=NotionPublisher):
    """Create one database and its initial data source under a verified page."""
    notion = publisher_factory(token, parent_page_id)
    created = notion.call("POST", "/databases", json={
        "parent": {"type": "page_id", "page_id": parent_page_id},
        "title": [{"type": "text", "text": {"content": COLLECTION_NAME}}],
        "initial_data_source": {"properties": fields()},
        "is_inline": False,
    })
    dbid = str(created.get("id") or "")
    sources = created.get("data_sources") or []
    source_id = str(sources[0].get("id") or "") if sources and isinstance(sources[0], dict) else ""
    # Some responses don't include data_sources: retrieve before writing config.
    if not source_id and dbid:
        info = notion.call("GET", f"/databases/{dbid}")
        sources = info.get("data_sources") or []
        source_id = str(sources[0].get("id") or "") if sources and isinstance(sources[0], dict) else ""
    if not UUID.fullmatch(dbid) or not UUID.fullmatch(source_id):
        raise RuntimeError("Notion 已尝试创建数据库，但未返回可用的数据源 ID；请检查 Notion 页面，避免重复创建。")
    # Views are optional conveniences. The database remains usable even if the
    # Notion account denies Update content or view creation is unavailable.
    view_warnings = []
    try:
        props = notion.call("GET", f"/data_sources/{source_id}").get("properties") or {}
    except Exception:
        props = {}
        view_warnings.append("列顺序")
    for name, property_name, value in (
        ("待阅读", "阅读状态", "待读"),
        ("待实践", "用途", "待实践"),
        ("已读归档", "阅读状态", "已读"),
    ):
        try:
            notion.call("POST", "/views", json={
                "database_id": dbid, "data_source_id": source_id,
                "name": name, "type": "table",
                "sorts": [{"property": "收藏时间", "direction": "descending"}],
                "filter": {"property": property_name, "select": {"equals": value}},
                **({"configuration": {"type": "table", "properties": ordered_columns(props)}} if props else {}),
            })
        except Exception:
            view_warnings.append(name)
    if props:
        try:
            view_warnings.extend(reorder_views(notion, dbid, source_id, props))
        except Exception:
            view_warnings.append("默认视图列顺序")
    return {"database_id": dbid, "data_source_id": source_id,
            "view_warnings": view_warnings,
            "database_url": str(created.get("url") or "https://www.notion.so/" + dbid.replace("-", ""))}


def ensure_initialized(db_connection, token, parent_page_id, *, factory=None):
    """Serialize requests; don't create again for an already configured page."""
    with _LOCK:
        with db_connection() as db:
            existing = read(db)
            if existing:
                if existing["parent_page_id"].replace("-", "") == parent_page_id.replace("-", ""):
                    return dict(existing), False
                raise ValueError("收藏父页面已改变，请检查连接配置，不能继续使用旧数据库")
        new = create(token, parent_page_id, publisher_factory=factory or NotionPublisher)
        with db_connection() as db:
            db.execute("""INSERT INTO notion_collection
                (id,parent_page_id,database_id,data_source_id,database_url,created_at)
                VALUES (1,?,?,?,?,?)""", (parent_page_id, new["database_id"],
                    new["data_source_id"], new["database_url"], int(time.time())))
            return dict(read(db)), True


def page_properties(title, source, content_type, original_url, author="未知"):
    """Keep user-owned classification and reading state untouched by AI."""
    return {
        "标题": {"title": [{"type": "text", "text": {"content": str(title)[:95]}}]},
        "作者": {"rich_text": [{"type": "text", "text": {"content": str(author or "未知")[:200]}}]},
        "来源": {"select": {"name": source}},
        "内容类型": {"select": {"name": content_type}},
        "阅读状态": {"select": {"name": "待读"}},
        "原文链接": {"url": original_url},
    }


def reconnect(db_connection, token, parent_page_id, database_id, *, publisher_factory=NotionPublisher):
    """Rebind an existing database after ephemeral service settings are reset."""
    from .notion_config import parse_page_id, NotionSetupError
    dbid = parse_page_id(database_id)
    notion = publisher_factory(token, parent_page_id)
    obj = notion.call("GET", f"/databases/{dbid}")
    if obj.get("object") != "database":
        raise NotionSetupError("链接不是一个可访问的 Notion 数据库")
    parent = obj.get("parent") or {}
    parent_id = str(parent.get("page_id") or "").replace("-", "").lower()
    if parent.get("type") != "page_id" or parent_id != parent_page_id.replace("-", "").lower():
        raise NotionSetupError("该数据库不在已授权的收藏父页面下，请选择正确的数据库链接")
    sources = obj.get("data_sources") or []
    if len(sources) > 1:
        raise NotionSetupError("该数据库包含多个数据源，无法安全确定收藏位置，请选择单一数据源的收藏库")
    source_id = str(sources[0].get("id") or "") if sources and isinstance(sources[0], dict) else ""
    if not UUID.fullmatch(source_id):
        raise NotionSetupError("该数据库没有可用的数据源")
    source = notion.call("GET", f"/data_sources/{source_id}")
    props = source.get("properties") or {}
    needed = {"标题": "title", "原文链接": "url", "阅读状态": "select",
              "来源": "select", "内容类型": "select"}
    if not all(isinstance(props.get(k), dict) and props[k].get("type") == v for k, v in needed.items()):
        raise NotionSetupError("该数据库缺少 X Vault 所需字段，不能作为收藏数据库绑定")
    with _LOCK:
        with db_connection() as db:
            row = read(db)
            if row and row["database_id"].replace("-", "") != dbid.replace("-", ""):
                raise NotionSetupError("已有其他数据库绑定；请先解除连接后重新配置")
            if not row:
                db.execute("""INSERT INTO notion_collection
                    (id,parent_page_id,database_id,data_source_id,database_url,created_at)
                    VALUES (1,?,?,?,?,?)""", (parent_page_id, dbid, source_id,
                           obj.get("url") or "https://www.notion.so/" + dbid, int(time.time())))
            return dict(read(db))

def recover_existing(db_connection, token, parent_page_id, *, publisher_factory=NotionPublisher):
    """Recover a unique existing collection under the authorized parent; never create one."""
    from .notion_config import NotionSetupError
    normalize = lambda value: str(value).replace('-', '').lower()
    with db_connection() as db:
        existing = read(db)
        if existing:
            if normalize(existing['parent_page_id']) != normalize(parent_page_id):
                raise NotionSetupError('收藏父页面已改变，请在设置中重新连接原有收藏库')
            return dict(existing)
    notion = publisher_factory(token, parent_page_id)
    candidates = set()
    params = {'page_size': 100}
    seen_cursors = set()
    while True:
        page = notion.call('GET', f'/blocks/{parent_page_id}/children', params=dict(params))
        for block in page.get('results') or []:
            if block.get('type') != 'child_database' or block.get('archived') or block.get('in_trash'):
                continue
            title = re.sub(r'[\s_-]+', '', (block.get('child_database') or {}).get('title', '')).lower()
            if title in ('xvault', 'xvault收藏库') and UUID.fullmatch(str(block.get('id') or '')):
                candidates.add(block['id'])
        if not page.get('has_more'):
            break
        cursor = page.get('next_cursor')
        if not cursor or cursor in seen_cursors:
            raise NotionSetupError('收藏库列表读取不完整，请稍后重试或手动连接已有收藏库')
        seen_cursors.add(cursor)
        params['start_cursor'] = cursor
    if not candidates:
        raise NotionSetupError('未找到原有 X Vault 收藏库，请在 Notion 设置中使用「连接已有收藏库」；本次未创建独立页面')
    if len(candidates) != 1:
        raise NotionSetupError('找到多个 X Vault 收藏库，请在 Notion 设置中选择原有数据库；本次未创建独立页面')
    return reconnect(db_connection, token, parent_page_id, candidates.pop(), publisher_factory=publisher_factory)
