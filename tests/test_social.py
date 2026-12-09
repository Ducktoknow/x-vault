"""Public platform parsing, existing shortcut contract and transfer lifecycle."""
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from src import social, xhs_video
from src.notion import NotionPublisher
from tests.test_two_shortcuts import app_for as base_app_for, idle, HEADERS


def app_for(monkeypatch, root, **kwargs):
    mod = base_app_for(monkeypatch, root, **kwargs)
    monkeypatch.setattr(mod, "collection_data_source_id", lambda **kw: "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
    return mod

NOTE_ID = '6411cf99000000001300b6d9'
NOTE = 'https://www.xiaohongshu.com/explore/' + NOTE_ID
WECHAT = 'https://mp.weixin.qq.com/s/abc_def'
PIC = 'https://mmbiz.qpic.cn/mmbiz_png/example/640'
HTML = f'''<h1 id="activity-name">测试文章</h1><a id="js_name">作者甲</a>
<div id="js_content"><p>第一段<b>加粗</b></p><section><img data-src="{PIC}"><p>第二段</p></section>
<script>不应保存</script></div><p>页面广告不应保存</p>'''


def xhs_html(video=False):
    note = {'title': '笔记标题', 'desc': '第一段\n第二段', 'type': 'video' if video else 'normal',
            'user': {'nickname': '作者乙'}, 'imageList': [{'urlDefault': 'http://sns-webpic.xhscdn.com/image1'},
                {'infoList': [{'url': 'https://sns-webpic.xhscdn.com/image2'}]}]}
    return '<script>window.__INITIAL_STATE__=' + json.dumps(
        {'note': {'noteDetailMap': {NOTE_ID: {'note': note}}}}) + ';</script>'


@pytest.mark.parametrize('text,source', [
    ('分享文字 http://xhslink.com/a/Abc123，复制打开', '小红书'),
    (NOTE + '?xsec_token=test&xsec_source=pc_share', '小红书'),
    ('文章 ' + WECHAT, '公众号'),
    ('https://mp.weixin.qq.com/s?__biz=MzA=&mid=123&idx=1&sn=test', '公众号'),
])
def test_share_urls_preserve_identity(text, source):
    platform, url = social.find_url(text)
    assert platform == source and url.startswith('https://')
    if '?' in text:
        assert url.split('?')[1] == text.split('?')[1]


@pytest.mark.parametrize('url', [
    'https://mp.weixin.qq.com.evil.test/s/abc', 'https://mp.weixin.qq.com@localhost/s/abc',
    'https://mp.weixin.qq.com:443/s/abc', 'https://mp.weixin.qq.com/cgi-bin/home',
    'https://www.xiaohongshu.com/user/profile/' + NOTE_ID, 'https://127.0.0.1/s/abc',
])
def test_url_restrictions(url):
    with pytest.raises(social.SocialError):
        social.checked_url(url)


def test_wechat_preserves_paragraph_image_order():
    result = social.parse_page('公众号', WECHAT, HTML)
    assert result['title'] == '测试文章' and result['author'] == '作者甲'
    assert [k for k, v in result['blocks']] == ['rich', 'image', 'rich']
    runs = result['blocks'][0][1]['paragraph']['rich_text']
    assert ''.join(r['text']['content'] for r in runs) == '第一段加粗'
    assert runs[1]['annotations']['bold'] is True
    assert result['blocks'][1] == ('image', PIC)
    assert result['blocks'][2][1]['paragraph']['rich_text'][0]['text']['content'] == '第二段'


def test_xhs_reads_only_target_note_and_image_order():
    result = social.parse_page('小红书', NOTE, xhs_html())
    assert result['author'] == '作者乙'
    assert result['blocks'] == [('text', '第一段'), ('text', '第二段'),
        ('image', 'https://sns-webpic.xhscdn.com/image1'), ('image', 'https://sns-webpic.xhscdn.com/image2')]
    assert social.parse_page('小红书', NOTE, xhs_html(True))['kind'] == '视频'
    with pytest.raises(social.SocialError):
        social.parse_page('小红书', NOTE.replace(NOTE_ID, '0' * 24), xhs_html())


@pytest.mark.parametrize('source,url,html', [
    ('公众号', WECHAT, '<h1>请完成验证</h1>'), ('小红书', NOTE, '<html>登录后查看</html>'),
    ('公众号', WECHAT, '<h1 id="activity-name">标题</h1><div id="js_content"></div>'),
])
def test_restricted_or_empty_content_never_becomes_success(source, url, html):
    with pytest.raises(social.SocialError):
        social.parse_page(source, url, html)


class Response:
    def __init__(self, body=b'', status=200, **headers):
        self.body = body
        self.status_code = status
        self.headers = {'Content-Type': 'text/html; charset=utf-8', **headers}
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def iter_content(self, size): yield self.body


def install_session(monkeypatch, responses):
    calls = []
    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, url, **kwargs):
            calls.append(url)
            assert kwargs['allow_redirects'] is False and kwargs['stream'] is True
            return responses[len(calls)-1]
    monkeypatch.setattr(social.requests, 'Session', Session)
    return calls


def test_short_link_resolution_and_no_external_redirect(monkeypatch):
    calls = install_session(monkeypatch, [Response(status=302, Location=NOTE + '?xsec_token=a'), Response(xhs_html().encode())])
    assert social.inspect('http://xhslink.com/a/Abc')['title'] == '笔记标题'
    assert len(calls) == 2 and calls[1].endswith('?xsec_token=a')
    calls = install_session(monkeypatch, [Response(status=302, Location='http://127.0.0.1/private')])
    with pytest.raises(social.SocialError): social.inspect(NOTE)
    assert len(calls) == 1


def test_oversize_response(monkeypatch):
    install_session(monkeypatch, [Response(b'a' * (4 * 1024 * 1024 + 1))])
    with pytest.raises(social.SocialError, match='过大'): social.inspect(NOTE)


def test_publisher_order_long_text_and_partial_write(monkeypatch):
    article = social.parse_page('公众号', WECHAT, HTML)
    article['blocks'].append(('text', '长' * 4001))
    pub = NotionPublisher('fake', 'parent')
    metadata = []
    monkeypatch.setattr(pub, 'create_collection_page', lambda *a, **kw: (metadata.append((a, kw)) or ('id', 'https://notion.so/page')))
    monkeypatch.setattr(pub, 'upload', lambda path: 'html-upload')
    blocks = []
    monkeypatch.setattr(pub, 'append', lambda _, b: blocks.extend(b))
    url, warnings = pub.publish_social(article)
    assert not warnings and url == 'https://notion.so/page'
    assert metadata[0][0][0] == '公众号｜测试文章'
    assert metadata[0][0][2:4] == ('公众号', '文章')
    assert metadata[0][1] == {'author': '作者甲'}
    image_index = next(i for i, b in enumerate(blocks) if b['type'] == 'image')
    assert ''.join(r['text']['content'] for r in blocks[image_index-1]['paragraph']['rich_text']) == '第一段加粗'
    assert blocks[image_index+1]['paragraph']['rich_text'][0]['text']['content'] == '第二段'
    assert ''.join(b['paragraph']['rich_text'][0]['text']['content'] for b in [b for b in blocks if b['type'] == 'paragraph'][-3:]) == '长' * 4001
    monkeypatch.setattr(pub, 'append', lambda *a: (_ for _ in ()).throw(RuntimeError('secret')))
    assert pub.publish_social(article)[1] and 'secret' not in str(pub.publish_social(article))


@pytest.mark.parametrize('url,source,html', [(WECHAT, '公众号', HTML), (NOTE, '小红书', xhs_html())])
def test_existing_shortcut_and_web_save(monkeypatch, tmp_path, url, source, html):
    mod = app_for(monkeypatch, str(tmp_path))
    monkeypatch.setattr(mod.social, 'inspect', lambda _: social.parse_page(source, url, html))
    calls = []
    monkeypatch.setattr(mod.NotionPublisher, 'publish_social', lambda self, a: (calls.append(a) or ('https://notion.so/page', [])))
    monkeypatch.setattr(mod, 'inspect_post', lambda _: pytest.fail('must not route to X'))
    with patch.object(mod, 'queue_worker', side_effect=idle), TestClient(mod.app) as c:
        assert c.post('/api/shortcut/save', json={'url': url}).status_code == 401
        for endpoint in ('/api/shortcut/save', '/api/save'):
            result = c.post(endpoint, headers=HEADERS, json={'url': url}).json()
            assert result['status'] == 'complete' and result['notion_url']
        result = c.post('/api/shortcut/save', headers=HEADERS, json={'url': url, 'video_action': 'download_only'}).json()
        assert result['status'] == 'failed'
    assert len(calls) == 2


def test_video_choice_bookmark_download_and_cleanup(monkeypatch, tmp_path):
    mod = app_for(monkeypatch, str(tmp_path))
    monkeypatch.setattr(mod.social, 'inspect', lambda _: social.parse_page('小红书', NOTE, xhs_html(True)))
    saved = []
    monkeypatch.setattr(mod.NotionPublisher, 'publish_social', lambda self, a: (saved.append(a) or ('https://notion.so/page', [])))
    work = []
    def download(url, directory, limit, **kwargs):
        assert url == NOTE
        work.append(directory)
        file = directory / 'video.mp4'
        file.write_bytes(b'video')
        return file
    monkeypatch.setattr(mod.xhs_video, 'download', download)
    with patch.object(mod, 'queue_worker', side_effect=idle), TestClient(mod.app) as c:
        assert c.post('/api/save', headers=HEADERS, json={'url': NOTE}).json()['status'] == 'needs_choice'
        assert not saved
        assert c.post('/api/shortcut/save', headers=HEADERS, json={'url': NOTE}).json()['status'] == 'complete'
        assert len(saved) == 1 and not work
        r = c.post('/api/shortcut/save', headers={**HEADERS, 'x-forwarded-proto': 'https'},
                   json={'url': NOTE, 'video_action': 'download_only'}).json()
        assert r['status'] == 'download_ready' and r['download_url'].startswith('https://')
        assert r['download_url'].endswith('/video.mp4')
        response = c.get(r['download_url'])
        assert response.content == b'video'
        assert response.headers['content-type'].startswith('video/mp4')
        assert '.mp4' in response.headers['content-disposition']
        assert '.zip' not in response.headers['content-disposition']
        assert c.get(r['download_url']).status_code == 404
        assert not work[0].exists() and len(saved) == 1


def test_failures_no_false_success_or_secret_leak(monkeypatch, tmp_path):
    mod = app_for(monkeypatch, str(tmp_path))
    monkeypatch.setattr(mod.social, 'inspect', lambda _: social.parse_page('公众号', WECHAT, HTML))
    with patch.object(mod, 'queue_worker', side_effect=idle), TestClient(mod.app) as c:
        monkeypatch.setattr(mod.NotionPublisher, 'publish_social', lambda *a: (_ for _ in ()).throw(RuntimeError('secret-token')))
        r = c.post('/api/shortcut/save', headers=HEADERS, json={'url': WECHAT}).json()
        assert r['status'] == 'failed' and 'secret-token' not in str(r)
        monkeypatch.setattr(mod.NotionPublisher, 'publish_social', lambda *a: ('https://notion.so/page', ['正文未完整写入']))
        r = c.post('/api/shortcut/save', headers=HEADERS, json={'url': WECHAT}).json()
        assert r['status'] == 'partial'
        monkeypatch.setattr(mod, 'notion_credentials', lambda: (None, None, 'none'))
        monkeypatch.setattr(mod.social, 'inspect', lambda _: pytest.fail('no unnecessary parsing'))
        assert c.post('/api/shortcut/save', headers=HEADERS, json={'url': WECHAT}).json()['status'] == 'setup_required'


def test_video_tickets_expire(monkeypatch):
    now = [100]
    monkeypatch.setattr(xhs_video.time, 'time', lambda: now[0])
    ticket = xhs_video.issue_ticket(NOTE)
    now[0] = 401
    assert xhs_video.claim_ticket(ticket) is None


def test_downloader_limits_and_extractor(monkeypatch, tmp_path):
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: {'kind': '视频', 'url': NOTE, 'title': '视频', 'video_urls': ['https://sns-video.xhscdn.com/video.mp4']})
    class YDL:
        def __init__(self, opts):
            assert opts['allowed_extractors'] == ['XiaoHongShu']
            assert opts['noplaylist'] and opts['max_filesize'] == 1024 * 1024
            self.opts = opts
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def process_ie_result(self, info, download):
            assert download
            self.opts['progress_hooks'][0]({'downloaded_bytes': 4})
            (tmp_path / 'video.mp4').write_bytes(b'\x00\x00\x00\x18ftypisomdata')
    monkeypatch.setattr(xhs_video.yt_dlp, 'YoutubeDL', YDL)
    assert xhs_video.download(NOTE, tmp_path, 1).read_bytes().startswith(b'\x00\x00\x00\x18ftyp')
    (tmp_path / 'second.mp4').write_bytes(b'other')
    with pytest.raises(social.SocialError): xhs_video.download(NOTE, tmp_path, 1)


def test_web_notion_video_upload_and_temp_cleanup(monkeypatch, tmp_path):
    mod = app_for(monkeypatch, str(tmp_path))
    monkeypatch.setattr(mod.social, 'inspect', lambda _: social.parse_page('小红书', NOTE, xhs_html(True)))
    paths = []
    def download(url, directory, limit, **kwargs):
        p = directory / 'video.mp4'
        p.write_bytes(b'video')
        paths.append(p)
        return p
    def publish(self, article, video_path=None):
        assert video_path.read_bytes() == b'video'
        return 'https://notion.so/page', []
    monkeypatch.setattr(mod.xhs_video, 'download', download)
    monkeypatch.setattr(mod.NotionPublisher, 'publish_social', publish)
    with patch.object(mod, 'queue_worker', side_effect=idle), TestClient(mod.app) as c:
        result = c.post('/api/save', headers=HEADERS, json={'url': NOTE, 'destination': 'notion'}).json()
        assert result['status'] == 'complete'
    assert paths and not paths[0].exists()


def test_notion_video_upload_failure_is_partial(monkeypatch, tmp_path):
    monkeypatch.setattr(social, 'download_image', lambda url, directory: tmp_path / 'image.jpg')
    article = social.parse_page('小红书', NOTE, xhs_html(True))
    publisher = NotionPublisher('fake', 'parent')
    monkeypatch.setattr(publisher, 'create_collection_page', lambda *a, **kw: ('id', 'https://notion.so/page'))
    monkeypatch.setattr(publisher, 'upload', lambda p: None)
    blocks = []
    monkeypatch.setattr(publisher, 'append', lambda _, b: blocks.extend(b))
    url, warnings = publisher.publish_social(article, tmp_path / 'video.mp4')
    assert url and warnings and not any(b['type'] == 'video' for b in blocks)
    monkeypatch.setattr(publisher, 'upload', lambda p: 'upload-id')
    blocks.clear()
    assert not publisher.publish_social(article, tmp_path / 'video.mp4')[1]
    assert any(b.get('video', {}).get('file_upload', {}).get('id') == 'upload-id' for b in blocks)


def test_failed_download_also_cleans_temp_files(monkeypatch, tmp_path):
    mod = app_for(monkeypatch, str(tmp_path), notion=False)
    monkeypatch.setattr(mod.social, 'inspect', lambda _: social.parse_page('小红书', NOTE, xhs_html(True)))
    dirs = []
    def download(url, directory, limit, **kwargs):
        dirs.append(directory)
        (directory / 'unfinished.part').write_bytes(b'partial')
        raise social.SocialError('restricted')
    monkeypatch.setattr(mod.xhs_video, 'download', download)
    with patch.object(mod, 'queue_worker', side_effect=idle), TestClient(mod.app) as c:
        result = c.post('/api/shortcut/save', headers=HEADERS,
                        json={'url': NOTE, 'video_action': 'download_only'}).json()
        assert result['status'] == 'download_ready'
        assert c.get(result['download_url']).status_code == 502
        assert not dirs[0].exists()
        assert c.get(result['download_url']).status_code == 404


def test_x_share_with_secondary_social_link_keeps_original_route():
    assert social.find_url('https://x.com/user/status/123 ' + WECHAT) is None


def test_download_progress_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: {'kind': '视频', 'url': NOTE, 'title': '视频', 'video_urls': ['https://sns-video.xhscdn.com/video.mp4']})
    class YDL:
        def __init__(self, opts): self.opts = opts
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def process_ie_result(self, info, download):
            self.opts['progress_hooks'][0]({'downloaded_bytes': 2 * 1024 * 1024})
    monkeypatch.setattr(xhs_video.yt_dlp, 'YoutubeDL', YDL)
    with pytest.raises(social.SocialError, match='大小限制'):
        xhs_video.download(NOTE, tmp_path, 1)


def test_xhs_video_direct_links_are_preserved_and_allowlisted():
    raw = xhs_html(True).split('=', 1)[1].split(';</script>')[0]
    state = json.loads(raw)
    state['note']['noteDetailMap'][NOTE_ID]['note']['video'] = {
        'media': {'stream': {'h264': [
            {'masterUrl': 'https://sns-video.xhscdn.com/video.mp4'},
            {'masterUrl': 'http://127.0.0.1/private'}]}}}
    result = social.parse_page('小红书', NOTE, '<script>window.__INITIAL_STATE__=' + json.dumps(state) + ';</script>')
    assert result['video_urls'] == ['https://sns-video.xhscdn.com/video.mp4']


@pytest.mark.parametrize('url,location,message', [
    (NOTE, 'https://www.xiaohongshu.com/login?redirectPath=%2Fdiscovery%2Fitem', '要求登录'),
    (WECHAT, 'https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha?poc_token=private', '验证码'),
])
def test_real_access_gate_redirects_are_not_invalid_share_links(monkeypatch, url, location, message):
    calls = install_session(monkeypatch, [Response(status=302, Location=location)])
    with pytest.raises(social.SocialError, match=message) as error:
        social.inspect(url)
    assert len(calls) == 1
    assert 'private' not in str(error.value)
    assert '格式无效' not in str(error.value)


def test_restricted_platform_shortcut_never_publishes(monkeypatch, tmp_path):
    mod = app_for(monkeypatch, str(tmp_path))
    install_session(monkeypatch, [Response(status=302, Location='https://www.xiaohongshu.com/login')])
    monkeypatch.setattr(mod.NotionPublisher, 'publish_social', lambda *a, **k: pytest.fail('must not publish blocked content'))
    with patch.object(mod, 'queue_worker', side_effect=idle), TestClient(mod.app) as c:
        result = c.post('/api/shortcut/save', headers=HEADERS, json={'url': NOTE}).json()
        assert result['status'] == 'failed' and '要求登录' in result['message']
        assert 'notion_url' not in result


def test_mobile_public_note_schema_and_identity():
    note = {'noteId': NOTE_ID, 'title': '手机页面', 'desc': '正文', 'user': {'nickname': '作者'},
            'type': 'video', 'imageList': [{'url': 'https://sns-webpic.xhscdn.com/image'}],
            'video': {'media': {'stream': {'h264': [{'masterUrl': 'https://sns-video.xhscdn.com/video.mp4'}]}}}}
    html = '<script>window.__INITIAL_STATE__=' + json.dumps({'noteData': {'data': {'noteData': note}}}) + ';</script>'
    result = social.parse_page('小红书', NOTE, html)
    assert result['title'] == '手机页面' and result['kind'] == '视频'
    assert result['blocks'] == [('text', '正文'), ('image', 'https://sns-webpic.xhscdn.com/image')]
    assert len(result['video_urls']) == 1
    with pytest.raises(social.SocialError):
        social.parse_page('小红书', NOTE.replace(NOTE_ID, '0' * 24), html)


def test_wechat_rich_reading_structure_and_snapshot():
    body = f'''<h1 id="activity-name">文章标题</h1><a id="js_name">作者</a><div id="js_content">
    <h2>一级小节</h2><p>普通<strong>加粗<em>同时斜体</em></strong><span style="font-weight:700;text-decoration:underline">重点</span><br>换行<a href="/s/next">继续阅读</a></p>
    <blockquote><p>引用内容</p></blockquote><ul><li>第一项</li><li>第二项</li></ul><ol><li>有序项</li></ol>
    <pre><code>  code &lt;x&gt;\n    next</code></pre><hr>
    <p style="text-align:center;color:rgb(255,0,0);font-size:20px">图片前</p><img data-src="{PIC}"><p>图片后</p>
    </div>'''
    a = social.parse_page('公众号', WECHAT, body)
    native = [v for k, v in a['blocks'] if k == 'rich']
    assert [v['type'] for v in native] == ['heading_2', 'paragraph', 'quote', 'bulleted_list_item',
        'bulleted_list_item', 'numbered_list_item', 'code', 'divider', 'paragraph', 'paragraph']
    runs = native[1]['paragraph']['rich_text']
    assert ''.join(r['text']['content'] for r in runs) == '普通加粗同时斜体重点\n换行继续阅读'
    assert any(r.get('annotations', {}).get('bold') and r.get('annotations', {}).get('italic') for r in runs)
    assert any(r.get('annotations', {}).get('underline') for r in runs)
    assert runs[-1]['text']['link']['url'] == 'https://mp.weixin.qq.com/s/next'
    assert native[6]['code']['rich_text'][0]['text']['content'] == '  code <x>\n    next'
    snapshot = a['original_html']
    assert 'text-align:center;color:rgb(255,0,0);font-size:20px' in snapshot
    assert snapshot.index('图片前') < snapshot.index(PIC) < snapshot.index('图片后')


def test_wechat_no_text_loss_when_rich_runs_exceed_notion_limits():
    text = '内容😀' * 1300
    a = social.parse_page('公众号', WECHAT, '<h1 id="activity-name">长文</h1><div id="js_content"><p><b>' + text + '</b></p><p>' + ''.join('<em>x</em><b>y</b>' for _ in range(130)) + '</p></div>')
    blocks = [v for k, v in a['blocks'] if k == 'rich']
    assert ''.join(r['text']['content'] for b in blocks for r in b[b['type']]['rich_text']) == text + 'xy' * 130
    assert all(len(b[b['type']]['rich_text']) <= 100 for b in blocks)
    assert all(len(r['text']['content']) <= 1800 for b in blocks for r in b[b['type']]['rich_text'])
    assert all(r['annotations']['bold'] for b in blocks[:3] for r in b['paragraph']['rich_text'])


def test_wechat_snapshot_strips_active_content_and_unsafe_links():
    html = '''<h1 id="activity-name">安全正文</h1><div id="js_content"><p onclick="evil()" style="color:red;background-image:url(https://evil.test);position:fixed">正文</p>
    <script>alert('evil')</script><iframe src="https://evil.test"></iframe>
    <a href="javascript:evil()">文字保留</a><img src="https://evil.test/pixel">
    <span style="display:none">隐藏内容</span><p>结尾</p></div>'''
    a = social.parse_page('公众号', WECHAT, html)
    snapshot = a['original_html']
    assert '<script' not in snapshot and 'onclick' not in snapshot and 'javascript:' not in snapshot
    assert 'evil.test' not in snapshot and 'position:fixed' not in snapshot and '隐藏内容' not in snapshot
    assert '文字保留' in snapshot and 'color:red' in snapshot and '结尾' in snapshot


def test_wechat_layout_upload_failure_keeps_readable_body(monkeypatch):
    a = social.parse_page('公众号', WECHAT, HTML)
    publisher = NotionPublisher('fake', 'parent')
    monkeypatch.setattr(publisher, 'create_collection_page', lambda *a, **kw: ('page', 'https://notion.so/page'))
    monkeypatch.setattr(publisher, 'upload', lambda p: None)
    blocks = []
    monkeypatch.setattr(publisher, 'append', lambda _, b: blocks.extend(b))
    url, warnings = publisher.publish_social(a)
    assert url and any('原文排版' in w for w in warnings)
    assert any('第一段' in str(b) for b in blocks)
    assert any(b['type'] == 'image' for b in blocks)


def test_wechat_original_layout_is_uploaded_and_attached(monkeypatch):
    a = social.parse_page('公众号', WECHAT, HTML)
    publisher = NotionPublisher('fake', 'parent')
    monkeypatch.setattr(publisher, 'create_collection_page', lambda *a, **kw: ('page', 'https://notion.so/page'))
    paths, blocks = [], []
    def upload(path):
        paths.append(path)
        assert path.suffix == '.html'
        html = path.read_text()
        assert '第一段' in html and '加粗' in html and PIC in html
        return 'layout-upload-id'
    monkeypatch.setattr(publisher, 'upload', upload)
    monkeypatch.setattr(publisher, 'append', lambda _, b: blocks.extend(b))
    _, warnings = publisher.publish_social(a)
    assert not warnings
    toggle = next(b for b in blocks if b['type'] == 'toggle')
    assert toggle['toggle']['children'][0]['embed']['file_upload']['id'] == 'layout-upload-id'
    assert paths and not paths[0].exists()
    assert any(b['type'] == 'paragraph' and '第一段' in str(b) for b in blocks)


def test_html_embed_rejection_cannot_prevent_body_save(monkeypatch):
    a = social.parse_page('公众号', WECHAT, HTML)
    publisher = NotionPublisher('fake', 'parent')
    monkeypatch.setattr(publisher, 'create_collection_page', lambda *a, **kw: ('page', 'https://notion.so/page'))
    monkeypatch.setattr(publisher, 'upload', lambda p: 'upload')
    saved = []
    def append(_, blocks):
        if any(b['type'] == 'toggle' for b in blocks):
            raise RuntimeError('unsupported embed')
        saved.extend(blocks)
    monkeypatch.setattr(publisher, 'append', append)
    _, warnings = publisher.publish_social(a)
    assert any('第一段' in str(b) for b in saved)
    assert any('正文已保存' in w for w in warnings)


def test_share_link_followed_by_chinese_parenthesis():
    assert social.find_url('http://xhslink.com/m/4r3zDQRTgtS（小红书图文）') == ('小红书', 'https://xhslink.com/m/4r3zDQRTgtS')


def test_unexpected_platform_redirect_does_not_blame_user_link(monkeypatch):
    calls = install_session(monkeypatch, [Response(status=302,
        Location='https://www.xiaohongshu.com/website-login/captcha?token=private')])
    with pytest.raises(social.SocialError, match='分享链接已识别') as error:
        social.inspect(NOTE)
    assert 'private' not in str(error.value) and '请分享具体' not in str(error.value)
    assert len(calls) == 1


def test_health_reports_only_valid_deployment_revision(monkeypatch):
    from src.app import health
    monkeypatch.setenv('RENDER_GIT_COMMIT', 'a' * 40)
    assert health()['revision'] == 'a' * 8
    monkeypatch.setenv('RENDER_GIT_COMMIT', 'not-a-revision')
    assert 'revision' not in health()


@pytest.mark.parametrize('location,reason', [
    ('https://www.xiaohongshu.com/404?redirectPath=secret', '内容不可用'),
    ('https://www.xiaohongshu.com/website-login/captcha?token=secret', '登录或验证'),
    ('https://evil.test/secret?token=secret', '尚未支持'),
])
def test_redirect_diagnostics_are_actionable_and_redacted(monkeypatch, location, reason):
    calls = install_session(monkeypatch, [Response(status=302, Location=location)])
    with pytest.raises(social.SocialError) as error:
        social.inspect(NOTE)
    assert reason in str(error.value) and '跳转：' in str(error.value)
    assert 'secret' not in str(error.value)
    assert social.urlsplit(location).hostname in str(error.value)
    assert len(calls) == 1



def test_unknown_note_hostname_is_visible_without_leaking_credentials():
    error = social.redirect_failure('https://user:password@alternate.example/discovery/item/abcdef?xsec_token=secret#private', '小红书')
    message = str(error)
    assert 'alternate.example/discovery/item/[其他]' in message
    assert all(value not in message for value in ('password', 'secret', 'private', 'abcdef'))


@pytest.mark.parametrize('host', ['www.xiaohongshu.com', 'xiaohongshu.com', 'www.rednote.com', 'rednote.com'])
def test_xhs_and_rednote_share_same_platform(host):
    url = 'https://' + host + '/discovery/item/' + NOTE_ID + '?xsec_token=signature'
    source, checked = social.find_url(url)
    assert source == '小红书' and checked.endswith('?xsec_token=signature')
    ticket = xhs_video.issue_ticket(checked)
    assert xhs_video.claim_ticket(ticket) == checked


def test_shortlink_rednote_redirect_keeps_signature_and_parses(monkeypatch):
    target = 'https://www.rednote.com/discovery/item/' + NOTE_ID + '?xsec_token=signature'
    calls = install_session(monkeypatch, [Response(status=302, Location=target), Response(xhs_html(True).encode())])
    result = social.inspect('http://xhslink.com/m/BoE7W9D2Lp')
    assert result['source'] == '小红书' and result['kind'] == '视频'
    assert calls[1] == target and result['url'] == target


@pytest.mark.parametrize('url', [
    'https://www.rednote.com.evil.test/discovery/item/' + NOTE_ID,
    'https://www.rednote.com@evil.test/discovery/item/' + NOTE_ID,
    'https://creator.rednote.com/discovery/item/' + NOTE_ID,
    'https://www.rednote.com:444/discovery/item/' + NOTE_ID,
])
def test_rednote_alias_does_not_relax_host_validation(url):
    with pytest.raises(social.SocialError): social.checked_url(url)


def test_localized_rednote_note_and_login(monkeypatch):
    url = 'https://www.rednote.com/en/discovery/item/' + NOTE_ID
    assert social.find_url(url)[1] == url
    install_session(monkeypatch, [Response(status=302, Location='https://www.rednote.com/en/login')])
    with pytest.raises(social.SocialError, match='登录'): social.inspect(url)


def test_rednote_author_camelcase():
    raw = xhs_html().replace('nickname', 'nickName')
    assert social.parse_page('小红书', NOTE, raw)['author'] == '作者乙'


def test_xhs_images_uploaded_in_order_and_tempfiles_cleaned(monkeypatch, tmp_path):
    article = social.parse_page('小红书', NOTE, xhs_html())
    paths = []
    def download(url, directory):
        path = Path(directory) / 'image.jpg'
        path.write_bytes(b'jpeg')
        paths.append((path, url))
        return path
    monkeypatch.setattr(social, 'download_image', download)
    pub = NotionPublisher('fake', 'parent')
    monkeypatch.setattr(pub, 'create_collection_page', lambda *a, **kw: ('id', 'https://notion.so/page'))
    monkeypatch.setattr(pub, 'upload', lambda p: 'upload-' + str(len(paths)))
    blocks = []
    monkeypatch.setattr(pub, 'append', lambda _, b: blocks.extend(b))
    assert not pub.publish_social(article)[1]
    assert [b['image']['file_upload']['id'] for b in blocks if b['type']=='image'] == ['upload-1', 'upload-2']
    assert all(not p.exists() for p, url in paths)


def test_image_download_validates_actual_bytes_and_size(monkeypatch, tmp_path):
    install_session(monkeypatch, [Response(b'\xff\xd8\xff'+b'a'*20)])
    assert social.download_image('https://sns-webpic.xhscdn.com/image', tmp_path).suffix == '.jpg'
    install_session(monkeypatch, [Response(b'<html>blocked</html>')])
    with pytest.raises(social.SocialError): social.download_image('https://sns-webpic.xhscdn.com/image', tmp_path)
    install_session(monkeypatch, [Response(b'a'*(4*1024*1024+1))])
    with pytest.raises(social.SocialError): social.download_image('https://sns-webpic.xhscdn.com/image', tmp_path)


def test_fake_mp4_zip_cannot_be_delivered_as_video(monkeypatch, tmp_path):
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: {'kind': '视频', 'url': NOTE, 'title': '视频', 'video_urls': ['https://sns-video.xhscdn.com/v.mp4']})
    class YDL:
        def __init__(self, options): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def process_ie_result(self, *args, **kwargs):
            (tmp_path / 'fake.mp4').write_bytes(b'PK\x03\x04zip-content')
    monkeypatch.setattr(xhs_video.yt_dlp, 'YoutubeDL', YDL)
    with pytest.raises(social.SocialError, match='真正的 MP4'):
        xhs_video.download(NOTE, tmp_path, 1)


@pytest.mark.parametrize('host', ['sns-web-i10.rednotecdn.com', 'sns-video.rednotecdn.com', 'ci.xiaohongshu.com'])
def test_rednote_media_hosts_are_supported(host):
    url = 'http://' + host + '/asset?signature=keep'
    assert social.image_url(url) == 'https://' + host + '/asset?signature=keep'


@pytest.mark.parametrize('host', ['rednotecdn.com.evil.test', 'evilrednotecdn.com', 'ci.xiaohongshu.com.evil.test'])
def test_media_aliases_do_not_accept_lookalike_domains(host):
    assert social.image_url('https://' + host + '/asset') is None


def test_rednote_cdn_images_and_video_are_not_dropped():
    raw = xhs_html(True).replace('sns-webpic.xhscdn.com', 'sns-web-i10.rednotecdn.com')
    raw = raw.replace('"type": "video"', '"type": "video", "video": {"media": {"stream": {"h264": [{"masterUrl": "https://sns-video.rednotecdn.com/v.mp4"}]}}}')
    a = social.parse_page('小红书', NOTE, raw)
    assert len([v for k, v in a['blocks'] if k == 'image']) == 2
    assert a['video_urls'] == ['https://sns-video.rednotecdn.com/v.mp4']
    assert not a['warnings']



def test_xhs_collection_title_has_platform_prefix_but_body_keeps_original(monkeypatch):
    a = social.parse_page('小红书', NOTE, xhs_html())
    a['blocks'] = [('text', '正文')]
    p = NotionPublisher('fake', 'parent')
    titles, blocks = [], []
    monkeypatch.setattr(p, 'create_collection_page', lambda title, *args, **kw: (titles.append(title) or ('page', 'https://notion.so/page')))
    monkeypatch.setattr(p, 'append', lambda _, b: blocks.extend(b))
    p.publish_social(a)
    assert titles == ['小红书｜笔记标题']
    assert blocks[0]['heading_1']['rich_text'][0]['text']['content'] == '笔记标题'


def test_original_media_identifiers_preferred_without_fabricating_keys():
    note = {'noteId': NOTE_ID, 'title': '原媒体', 'desc': '说明', 'type': 'video',
            'imageList': [{'fileId': 'notes_pre_post/image-id', 'url': 'https://sns-webpic.xhscdn.com/preview'}],
            'video': {'consumer': {'originVideoKey': 'original/video.mp4'}, 'media': {'stream': {'h264': [{'masterUrl': 'https://sns-video.xhscdn.com/share.mp4'}]}}}}
    html = '<script>window.__INITIAL_STATE__=' + json.dumps({'noteData': {'data': {'noteData': note}}}) + ';</script>'
    a = social.parse_page('小红书', NOTE, html)
    assert a['original_video_url'] == 'https://sns-video-bd.xhscdn.com/original/video.mp4'
    assert a['blocks'][-1] == ('image', 'https://ci.xiaohongshu.com/notes_pre_post/image-id?imageView2/format/jpg')
    assert a['image_fallbacks'][a['blocks'][-1][1]] == 'https://sns-webpic.xhscdn.com/preview'


def test_video_download_ignores_original_and_uses_playback(monkeypatch, tmp_path):
    playback = 'https://sns-video.xhscdn.com/share.mp4'
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: {'kind': '视频', 'title': '视频', 'url': NOTE, 'video_urls': [playback], 'original_video_url': 'https://sns-video-bd.xhscdn.com/original.mp4'})
    class YDL:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def process_ie_result(self, info, download):
            assert [f['url'] for f in info['formats']] == [playback]
            (tmp_path / 'xiaohongshu-test.mp4').write_bytes(b'\x00\x00\x00\x18ftypisomdata')
    monkeypatch.setattr(xhs_video.yt_dlp, 'YoutubeDL', YDL)
    assert xhs_video.download(NOTE, tmp_path, 100).suffix == '.mp4'


def test_original_is_never_requested_even_when_available(monkeypatch, tmp_path):
    from yt_dlp.utils import DownloadError
    original, playback = 'https://sns-video-bd.xhscdn.com/original.mp4', 'https://sns-video.xhscdn.com/share.mp4'
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: {'kind': '视频', 'title': '视频', 'url': NOTE, 'video_urls': [playback], 'original_video_url': original})
    calls = []
    class YDL:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def process_ie_result(self, info, download):
            calls.append(info['formats'][0]['url'])
            if calls[-1] == original:
                (tmp_path / 'xiaohongshu-test.mp4.part').write_bytes(b'partial')
                raise DownloadError('expired')
            assert not list(tmp_path.glob('*.part'))
            (tmp_path / 'xiaohongshu-test.mp4').write_bytes(b'\x00\x00\x00\x18ftypisomdata')
    monkeypatch.setattr(xhs_video.yt_dlp, 'YoutubeDL', YDL)
    assert xhs_video.download(NOTE, tmp_path, 100).suffix == '.mp4'
    assert calls == [playback]


def test_prepared_ticket_preserves_single_use_video_snapshot(monkeypatch):
    a = {'url': NOTE, 'kind': '视频', 'title': '视频', 'video_urls': ['https://sns-video.xhscdn.com/v.mp4']}
    ticket = xhs_video.issue_ticket(NOTE, article=a)
    a['video_urls'].clear()
    url, prepared = xhs_video.claim_ticket(ticket, prepared=True)
    assert url == NOTE and prepared['video_urls'] == ['https://sns-video.xhscdn.com/v.mp4']
    assert xhs_video.claim_ticket(ticket, prepared=True) is None


def test_prepared_download_does_not_reparse_platform_page(monkeypatch, tmp_path):
    a = {'url': NOTE, 'kind': '视频', 'title': '视频', 'video_urls': ['https://sns-video.xhscdn.com/v.mp4']}
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: pytest.fail('must reuse successful parsing'))
    class YDL:
        def __init__(self, opts): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def process_ie_result(self, info, download):
            assert info['formats'][0]['url'] == a['video_urls'][0]
            (tmp_path / 'video.mp4').write_bytes(b'\x00\x00\x00\x18ftypisomdata')
    monkeypatch.setattr(xhs_video.yt_dlp, 'YoutubeDL', YDL)
    assert xhs_video.download(NOTE, tmp_path, 100, prepared=a).suffix == '.mp4'


def test_prepared_ticket_rejects_mismatched_note():
    with pytest.raises(social.SocialError, match='不匹配'):
        xhs_video.issue_ticket(NOTE, article={'kind': '视频', 'url': NOTE.replace(NOTE_ID, '0'*24)})



def test_original_only_note_is_not_downloaded(monkeypatch, tmp_path):
    monkeypatch.setattr(xhs_video, 'inspect', lambda _: {'kind': '视频', 'url': NOTE,
        'original_video_url': 'https://sns-video-bd.xhscdn.com/huge.mp4', 'video_urls': []})
    with pytest.raises(social.SocialError, match='未获得可下载'):
        xhs_video.download(NOTE, tmp_path, 100)
