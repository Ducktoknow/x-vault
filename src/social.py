"""Public Xiaohongshu notes and WeChat articles; no cookies or script execution."""
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit, urljoin

import requests
from yt_dlp.utils import js_to_json

HOSTS = {'www.xiaohongshu.com': '小红书', 'xiaohongshu.com': '小红书',
         'xhslink.com': '小红书', 'www.xhslink.com': '小红书', 'mp.weixin.qq.com': '公众号'}
LINKS = re.compile(r'https?://[^\s<>"\'“”，。！？；）]+', re.I)


class SocialError(ValueError):
    pass


def checked_url(url, platform=None):
    try:
        p = urlsplit(url)
        source = HOSTS.get(p.hostname)
        if not source or (platform and source != platform):
            raise ValueError()
        if p.scheme not in ('http', 'https') or p.username or p.password or p.port:
            raise ValueError()
        if source == '公众号':
            valid = p.path == '/s' or re.fullmatch(r'/s/[\w-]+', p.path)
        elif p.hostname in ('xhslink.com', 'www.xhslink.com'):
            valid = re.fullmatch(r'/(?:[A-Za-z]/)?[A-Za-z0-9]+/?', p.path)
        else:
            valid = re.fullmatch(r'/(?:explore|discovery/item)/[a-fA-F0-9]{24}/?', p.path)
        if not valid:
            raise ValueError()
        # Keep platform signatures and WeChat article identity query parameters.
        return source, p._replace(scheme='https', netloc=('www.xiaohongshu.com' if p.hostname == 'xiaohongshu.com' else p.netloc), fragment='').geturl()
    except ValueError as exc:
        raise SocialError('请分享具体的小红书笔记或公众号文章链接') from exc


def find_url(text):
    for match in LINKS.finditer(text):
        url = match.group().rstrip('，。！？!;；,.)]}）>\u200b')
        try:
            if urlsplit(url).hostname in {'x.com', 'www.x.com', 'twitter.com', 'www.twitter.com', 'mobile.twitter.com', 'mobile.x.com', 'tiktok.com', 'www.tiktok.com', 'vm.tiktok.com', 'vt.tiktok.com'}:
                return None
            if urlsplit(url).hostname in HOSTS:
                return checked_url(url)
        except ValueError:
            raise SocialError('平台链接格式无效，请重新复制分享链接')
    return None


def fetch_page(url):
    source, url = checked_url(url)
    deadline = time.monotonic() + 20
    with requests.Session() as session:
        session.trust_env = False
        for _ in range(5):
            if time.monotonic() >= deadline:
                raise SocialError('平台读取超时，请稍后重试')
            checked_url(url, source)
            with session.get(url, headers={'User-Agent': 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1',
                                      'Accept': 'text/html,application/xhtml+xml', 'Accept-Language': 'zh-CN,zh;q=0.9'},
                             timeout=(5, 8), allow_redirects=False, stream=True) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    destination = urljoin(url, response.headers.get('Location', ''))
                    target = urlsplit(destination)
                    # Recognize access gates without following them or mistaking
                    # a valid share link for malformed user input.
                    if target.hostname in ('www.xiaohongshu.com', 'xiaohongshu.com') and target.path == '/login':
                        raise SocialError('小红书要求登录后查看，当前服务器无法读取这条笔记；尚未收藏，也未下载视频')
                    if target.hostname == 'mp.weixin.qq.com' and 'captcha' in target.path.lower():
                        raise SocialError('微信要求验证码验证，当前服务器无法读取这篇文章；尚未收藏，请稍后重试')
                    url = checked_url(destination, source)[1]
                    continue
                if response.status_code != 200:
                    raise SocialError('平台暂时无法访问该内容，请确认链接公开可读后重试')
                if 'text/html' not in response.headers.get('Content-Type', '').lower():
                    raise SocialError('平台未返回可读取的文章页面')
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024 or time.monotonic() > deadline:
                        raise SocialError('内容过大或读取超时，请稍后重试')
                return source, url, data.decode('utf-8', errors='replace')
    raise SocialError('分享链接跳转过多，请使用原文链接')


def image_url(value):
    if not isinstance(value, str):
        return None
    value = 'https:' + value if value.startswith('//') else value
    try:
        p = urlsplit(value)
        if p.scheme in ('http', 'https') and not p.username and not p.password and not p.port and len(value) < 1800:
            host = p.hostname or ''
            if any(host == d or host.endswith('.' + d) for d in ('xhscdn.com', 'qpic.cn', 'qlogo.cn')):
                return p._replace(scheme='https').geturl()
    except ValueError:
        pass
    return None


class WeChatHTML(HTMLParser):
    """Only read the article container; retain paragraph/image order."""
    VOID = {'img', 'br', 'hr', 'meta', 'link', 'input', 'source', 'wbr', 'area', 'embed'}
    BREAKS = {'p', 'section', 'div', 'blockquote', 'li', 'h1', 'h2', 'h3', 'h4'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.blocks = []
        self.buffer = []
        self.title = []
        self.author = []
        self.warnings = []

    def active(self, identity):
        return any(i == identity for _, i in self.stack)

    def flush(self):
        text = ''.join(self.buffer).strip()
        if text:
            self.blocks.append(('text', text))
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if self.active('js_content') and tag in self.BREAKS | {'br', 'img'}:
            self.flush()
        if self.active('js_content') and tag == 'img':
            url = image_url(attrs.get('data-src') or attrs.get('src'))
            if url:
                self.blocks.append(('image', url))
            else:
                self.warnings.append('部分图片无法保存，请查看原文')
        if self.active('js_content') and tag in ('iframe', 'video'):
            self.warnings.append('内嵌视频请在原文观看')
        if tag not in self.VOID:
            self.stack.append((tag, attrs.get('id')))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.active('js_content') and tag in self.BREAKS:
            self.flush()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if any(tag in ('script', 'style', 'noscript') for tag, _ in self.stack):
            return
        if self.active('activity-name'):
            self.title.append(data)
        elif self.active('js_name'):
            self.author.append(data)
        elif self.active('js_content'):
            self.buffer.append(data)


def parse_page(source, url, html):
    warnings = []
    video_urls = []
    if source == '公众号':
        parser = WeChatHTML()
        parser.feed(html)
        parser.flush()
        title, author = ''.join(parser.title).strip(), ''.join(parser.author).strip()
        blocks, warnings = parser.blocks, parser.warnings
        kind = '文章'
    else:
        match = re.search(r'window\.__INITIAL_STATE__\s*=\s*', html)
        try:
            # Convert JS literals safely; never evaluate remote JavaScript.
            raw = html[match.end():].split('</script>', 1)[0].strip().rstrip(';') if match else ''
            state = json.loads(js_to_json(raw))
            note_id = urlsplit(url).path.rstrip('/').split('/')[-1]
            note = (state.get('note', {}).get('noteDetailMap', {}).get(note_id) or {}).get('note')
            if not note:
                note = state['noteData']['data']['noteData']
                if note.get('noteId') != note_id:
                    raise ValueError('unexpected mobile note identity')
            title = str(note.get('title') or '').strip()
            desc = str(note.get('desc') or '').strip()
            title = title or desc.split('\n')[0][:100]
            author = str((note.get('user') or {}).get('nickname') or '')
            kind = '视频' if note.get('type') == 'video' else '帖子'
            blocks = [('text', p.strip()) for p in desc.split('\n') if p.strip()]
            if kind == '视频':
                streams = ((note.get('video') or {}).get('media') or {}).get('stream') or {}
                for variants in streams.values():
                    for variant in variants:
                        candidate = image_url(variant.get('masterUrl'))
                        if candidate and candidate not in video_urls:
                            video_urls.append(candidate)
            for item in note.get('imageList') or []:
                candidates = [item.get('urlDefault'), item.get('urlPre'), item.get('url')] + [i.get('url') for i in item.get('infoList', [])]
                image = next((u for v in candidates if (u := image_url(v))), None)
                if image:
                    blocks.append(('image', image))
                else:
                    warnings.append('部分图片无法保存，请查看原文')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SocialError('小红书正文暂不可读取，可能需要登录、验证或内容已删除；未创建空收藏')
    if source == '小红书' and kind == '视频' and title and not blocks and video_urls:
        blocks = [('text', title)]
    if not title or not blocks:
        raise SocialError('正文暂不可读取，可能需要登录、验证或页面采用动态加载；未创建空收藏')
    if len(blocks) > 500:
        raise SocialError('内容超出单次收藏长度，请分段收藏或保留原文')
    return {'source': source, 'url': url, 'title': title, 'author': author or '未知',
            'kind': kind, 'blocks': blocks, 'video_urls': video_urls[:3], 'warnings': list(dict.fromkeys(warnings))}


def inspect(text):
    found = find_url(text)
    if not found:
        raise SocialError('未识别到小红书或公众号链接')
    try:
        source, url, html = fetch_page(found[1])
        return parse_page(source, url, html)
    except requests.RequestException as exc:
        raise SocialError('平台连接失败或超时，请稍后重试') from exc
