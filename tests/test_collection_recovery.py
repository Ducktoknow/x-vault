"""Recover the existing collection without creating or guessing a destination."""
import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from src import notion_database
from src.notion_config import NotionSetupError
from tests.test_notion_database import PARENT, DATABASE, SOURCE
from tests.test_social import WECHAT, HTML
from tests.test_two_shortcuts import app_for, idle, HEADERS


@pytest.fixture
def database(tmp_path):
    @contextmanager
    def connect():
        db = sqlite3.connect(tmp_path / 'test.sqlite')
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()
    with connect() as db:
        notion_database.init_table(db)
    return connect


def fake_notion(children, *, schema=None, parent=PARENT, sources=None):
    calls = []
    class Notion:
        def __init__(self, *args): pass
        def call(self, method, path, **kwargs):
            assert method == 'GET', 'recovery must never create or change remote content'
            calls.append((path, kwargs))
            if path.endswith('/children'):
                return children(kwargs.get('params') or {}) if callable(children) else {'results': children, 'has_more': False}
            if path.startswith('/databases/'):
                return {'object': 'database', 'parent': {'type': 'page_id', 'page_id': parent},
                        'data_sources': sources if sources is not None else [{'id': SOURCE}], 'url': 'https://notion.so/' + DATABASE}
            if path.startswith('/data_sources/'):
                return {'properties': notion_database.fields() if schema is None else schema}
            pytest.fail(path)
    return Notion, calls


def child(id=DATABASE):
    return {'id': id, 'type': 'child_database', 'child_database': {'title': 'X Vault 收藏库'}}


def test_recover_paginated_database_and_reuse_binding(database):
    def pages(params):
        return {'results': [child()], 'has_more': False} if params.get('start_cursor') else {
            'results': [{'type': 'child_page', 'id': 'irrelevant'}], 'has_more': True, 'next_cursor': 'next'}
    factory, calls = fake_notion(pages)
    result = notion_database.recover_existing(database, 'fake', PARENT, publisher_factory=factory)
    assert result['database_id'].replace('-', '') == DATABASE.replace('-', '')
    assert result['data_source_id'] == SOURCE
    assert len(calls) == 4
    def forbidden(*a): pytest.fail('already bound collection needs no rediscovery')
    assert notion_database.recover_existing(database, 'fake', PARENT, publisher_factory=forbidden) == result
    with database() as db:
        assert db.execute('SELECT COUNT(*) FROM notion_collection').fetchone()[0] == 1


@pytest.mark.parametrize('children,message', [([], '未找到'), ([child(), child('cccccccc-cccc-cccc-cccc-cccccccccccc')], '多个')])
def test_no_or_ambiguous_collection_never_falls_back(database, children, message):
    factory, _ = fake_notion(children)
    with pytest.raises(NotionSetupError, match=message):
        notion_database.recover_existing(database, 'fake', PARENT, publisher_factory=factory)
    with database() as db:
        assert notion_database.read(db) is None


@pytest.mark.parametrize('options', [{'schema': {}}, {'parent': '0'*32}, {'sources': [{'id': SOURCE}, {'id': 'c'*32}]}])
def test_recovery_validates_parent_fields_and_single_source(database, options):
    factory, _ = fake_notion([child()], **options)
    with pytest.raises(NotionSetupError):
        notion_database.recover_existing(database, 'fake', PARENT, publisher_factory=factory)
    with database() as db:
        assert notion_database.read(db) is None


def test_existing_binding_does_not_cross_parent(database):
    factory, _ = fake_notion([child()])
    notion_database.recover_existing(database, 'fake', PARENT, publisher_factory=factory)
    with pytest.raises(NotionSetupError, match='父页面'):
        notion_database.recover_existing(database, 'fake', '0'*32, publisher_factory=factory)


def test_wechat_shortcut_writes_collection_fields(monkeypatch, tmp_path):
    app = app_for(monkeypatch, str(tmp_path))
    from src.social import parse_page
    article = parse_page('公众号', WECHAT, HTML)
    article['original_html'] = None  # isolate database routing from HTML upload
    monkeypatch.setattr(app.social, 'inspect', lambda _: article)
    recovered, created = [], []
    def recover(connect, token, parent):
        recovered.append(parent)
        return {'data_source_id': SOURCE}
    monkeypatch.setattr(app.notion_database, 'recover_existing', recover)
    def call(self, method, path, **kwargs):
        if path.startswith('/data_sources/'):
            return {'properties': notion_database.fields()}
        if path == '/pages':
            created.append(kwargs['json'])
            return {'id': 'page', 'url': 'https://notion.so/page'}
        if path == '/blocks/page/children':
            return {}
        pytest.fail(path)
    monkeypatch.setattr(app.NotionPublisher, 'call', call)
    with patch.object(app, 'queue_worker', side_effect=idle), TestClient(app.app) as c:
        result = c.post('/api/shortcut/save', headers=HEADERS, json={'url': WECHAT}).json()
    assert result['status'] == 'complete' and recovered
    assert created[0]['parent'] == {'type': 'data_source_id', 'data_source_id': SOURCE}
    props = created[0]['properties']
    assert props['来源']['select']['name'] == '公众号'
    assert props['内容类型']['select']['name'] == '文章'
    assert props['作者']['rich_text'][0]['text']['content'] == '作者甲'
    assert props['原文链接']['url'] == WECHAT
    assert props['阅读状态']['select']['name'] == '待读'


def test_unresolved_collection_never_creates_standalone_page(monkeypatch, tmp_path):
    app = app_for(monkeypatch, str(tmp_path))
    from src.social import parse_page
    monkeypatch.setattr(app.social, 'inspect', lambda _: parse_page('公众号', WECHAT, HTML))
    def recover(*a): raise NotionSetupError('请连接已有收藏库')
    monkeypatch.setattr(app.notion_database, 'recover_existing', recover)
    monkeypatch.setattr(app.NotionPublisher, 'publish_social', lambda *a: pytest.fail('no standalone page'))
    with patch.object(app, 'queue_worker', side_effect=idle), TestClient(app.app) as c:
        result = c.post('/api/shortcut/save', headers=HEADERS, json={'url': WECHAT}).json()
        assert result['status'] == 'setup_required' and '已有收藏库' in result['message']


@pytest.mark.parametrize('already_bound', [False, True])
def test_x_queue_writes_existing_collection_and_metadata(monkeypatch, tmp_path, already_bound):
    app = app_for(monkeypatch, str(tmp_path))
    monkeypatch.setattr(app, 'notion_credentials', lambda: ('fake', PARENT, 'manual'))
    monkeypatch.setattr(app, 'inspect_post', lambda _: {'has_video': False})
    monkeypatch.setattr(app, 'archive_post', lambda *a, **kw: {
        'tweet_id': '123', 'source': 'https://x.com/i/status/123', 'errors': [],
        'posts': [{'id': '123', 'text': '正文', 'author_name': '作者甲', 'author_username': 'writer',
                   'url': 'https://x.com/writer/status/123', 'created_at': '', 'media': []}]})
    factory, recovery_calls = fake_notion([child()])
    recover = notion_database.recover_existing
    monkeypatch.setattr(app.notion_database, 'recover_existing', lambda connect, token, parent:
        recover(connect, token, parent, publisher_factory=factory))
    created = []
    def call(self, method, path, **kwargs):
        if path.startswith('/data_sources/'):
            return {'properties': notion_database.fields()}
        if path == '/pages':
            created.append(kwargs['json'])
            return {'id': 'page', 'url': 'https://notion.so/x-page'}
        if path == '/blocks/page/children': return {}
        pytest.fail(path)
    monkeypatch.setattr(app.NotionPublisher, 'call', call)
    with patch.object(app, 'queue_worker', side_effect=idle), TestClient(app.app) as c:
        if already_bound:
            with app.conn() as db:
                db.execute('INSERT INTO notion_collection VALUES (1,?,?,?,?,?)',
                           (PARENT, DATABASE, SOURCE, 'https://notion.so/database', 1))
        response = c.post('/api/save', headers=HEADERS, json={'url':'https://x.com/writer/status/123'})
        assert response.json()['status'] == 'queued'
        app.process_one('123')
        result = c.get('/api/archives/123', headers=HEADERS).json()['job']
        assert result['status'] == 'complete' and result['notion_url'] == 'https://notion.so/x-page'
        assert app.collection_data_source_id() == SOURCE
    assert created[0]['parent'] == {'type':'data_source_id','data_source_id':SOURCE}
    props = created[0]['properties']
    assert props['作者']['rich_text'][0]['text']['content'] == '作者甲 (@writer)'
    assert props['来源']['select']['name'] == 'X'
    assert props['原文链接']['url'] == 'https://x.com/i/status/123'
    assert bool(recovery_calls) is not already_bound


def test_x_missing_collection_never_creates_orphan_page(monkeypatch, tmp_path):
    app = app_for(monkeypatch, str(tmp_path))
    monkeypatch.setattr(app, 'notion_credentials', lambda: ('fake', PARENT, 'manual'))
    monkeypatch.setattr(app, 'inspect_post', lambda _: {'has_video': False})
    monkeypatch.setattr(app, 'archive_post', lambda *a, **kw: {
        'tweet_id':'123','source':'https://x.com/i/status/123','errors':[], 'posts':[]})
    def recover(*a): raise NotionSetupError('未找到原有收藏库，请连接已有收藏库')
    monkeypatch.setattr(app.notion_database, 'recover_existing', recover)
    monkeypatch.setattr(app.NotionPublisher, 'publish', lambda *a, **kw: pytest.fail('must not create orphan'))
    with patch.object(app, 'queue_worker', side_effect=idle), TestClient(app.app) as c:
        c.post('/api/save', headers=HEADERS, json={'url':'https://x.com/writer/status/123'})
        app.process_one('123')
        result = c.get('/api/archives/123', headers=HEADERS).json()['job']
        assert result['status'] == 'partial' and not result['notion_url']
        assert any('已有收藏库' in warning for warning in result['warnings'])
