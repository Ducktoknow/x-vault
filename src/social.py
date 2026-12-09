"""Public Xiaohongshu notes and WeChat articles; no cookies or script execution."""
import json
import re
import time
from html import escape
from html.parser import HTMLParser
from urllib.parse import urlsplit, urljoin

import requests
from yt_dlp.utils import js_to_json

XHS_PAGE_HOSTS = {'www.xiaohongshu.com', 'xiaohongshu.com', 'www.rednote.com', 'rednote.com'}
HOSTS = {'www.rednote.com': '小红书', 'rednote.com': '小红书', 'www.xiaohongshu.com': '小红书', 'xiaohongshu.com': '小红书',
         'xhslink.com': '小红书', 'www.xhslink.com': '小红书', 'mp.weixin.qq.com': '公众号'}
LINKS = re.compile(r'https?://[^\s<>"\'“”，。！？；（）【】]+', re.I)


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
            prefix = r'(?:/(?:en|zh-CN|zh-TW))?' if p.hostname in ('www.rednote.com', 'rednote.com') else ''
            valid = re.fullmatch(prefix + r'/(?:explore|discovery/item)/[a-fA-F0-9]{24}/?', p.path)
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


def redirect_failure(destination, source):
    """Describe access gates without exposing query tokens or arbitrary path values."""
    target = urlsplit(destination)
    host = target.hostname or ''
    known = {'login', 'website-login', 'captcha', '404', 'error', 'not-found',
             'explore', 'discovery', 'item', 'mp', 'wappoc_appmsgcaptcha', 's'}
    path = '/' + '/'.join(part if part.lower() in known else '[其他]'
                          for part in target.path.strip('/').split('/')[:5])
    # Hostnames are needed to distinguish an official alternate domain from
    # a third-party redirect. Never expose credentials, query, or fragment.
    public_host = host if re.fullmatch(r'[a-zA-Z0-9.-]{1,253}', host) else '[未知域名]'
    location = public_host + path
    if 'captcha' in target.path.lower() or 'login' in target.path.lower():
        reason = '平台要求登录或验证，当前服务器未取得正文'
    elif any(part in target.path.lower().split('/') for part in ('404', 'not-found')):
        reason = '平台返回内容不可用页面；不代表笔记已删除，也可能是服务器访问受限'
    else:
        reason = '平台返回了尚未支持的跳转地址'
    return SocialError(source + '分享链接已识别，但' + reason + '（跳转：' + location + '）；未收藏或下载')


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
                    if target.hostname in XHS_PAGE_HOSTS and re.fullmatch(r'(?:/(?:en|zh-CN|zh-TW))?/login', target.path):
                        raise SocialError('小红书要求登录后查看，当前服务器无法读取这条笔记；尚未收藏，也未下载视频')
                    if target.hostname == 'mp.weixin.qq.com' and 'captcha' in target.path.lower():
                        raise SocialError('微信要求验证码验证，当前服务器无法读取这篇文章；尚未收藏，请稍后重试')
                    try:
                        url = checked_url(destination, source)[1]
                    except SocialError as exc:
                        raise redirect_failure(destination, source) from exc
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
            if host == 'ci.xiaohongshu.com' or any(host == d or host.endswith('.' + d) for d in ('xhscdn.com', 'rednotecdn.com', 'qpic.cn', 'qlogo.cn')):
                return p._replace(scheme='https').geturl()
    except ValueError:
        pass
    return None


class WeChatHTML(HTMLParser):
    """Extract readable text and native formatting from the article container."""
    VOID = {'img', 'br', 'hr', 'meta', 'link', 'input', 'source', 'wbr', 'area', 'embed'}
    BREAKS = {'p', 'section', 'div', 'blockquote', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'pre', 'ul', 'ol', 'tr', 'td', 'th'}

    SNAPSHOT_TAGS = {'p', 'section', 'div', 'blockquote', 'ul', 'ol', 'li', 'h1', 'h2', 'h3',
                     'h4', 'h5', 'h6', 'pre', 'code', 'span', 'strong', 'b', 'em', 'i', 'u',
                     's', 'del', 'br', 'hr', 'img', 'a', 'table', 'thead', 'tbody', 'tr', 'td', 'th'}
    STYLE_KEYS = {'color', 'background-color', 'font-size', 'font-weight', 'font-style', 'font-family',
                  'line-height', 'letter-spacing', 'text-align', 'text-indent', 'text-decoration',
                  'margin', 'margin-top', 'margin-bottom', 'margin-left', 'margin-right',
                  'padding', 'padding-top', 'padding-bottom', 'padding-left', 'padding-right',
                  'border', 'border-radius', 'border-color', 'border-width', 'border-style',
                  'width', 'max-width', 'height', 'vertical-align', 'white-space'}

    def __init__(self, base_url='https://mp.weixin.qq.com/'):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.stack = []
        self.blocks = []
        self.buffer = []
        self.block_kind = 'paragraph'
        self.title = []
        self.author = []
        self.warnings = []
        self.snapshot = []

    def active(self, identity):
        return any(attrs.get('id') == identity for _, attrs in self.stack)

    def ignored(self):
        return any(tag in ('script', 'style', 'noscript') or attrs.get('aria-hidden') == 'true'
                   or 'display:none' in attrs.get('style', '').replace(' ', '').lower()
                   for tag, attrs in self.stack)

    def kind(self):
        for tag, _ in reversed(self.stack):
            if tag == 'pre':
                return 'code'
            if re.fullmatch(r'h[1-6]', tag):
                return 'heading_' + str(min(int(tag[1]), 3))
            if tag == 'li':
                parent = next((t for t, _ in reversed(self.stack) if t in ('ul', 'ol')), 'ul')
                return 'numbered_list_item' if parent == 'ol' else 'bulleted_list_item'
            if tag == 'blockquote':
                return 'quote'
        return 'paragraph'

    def add_text(self, text):
        if not self.buffer:
            self.block_kind = self.kind()
        annotations = {}
        link = None
        for tag, attrs in self.stack:
            style = dict(part.split(':', 1) for part in attrs.get('style', '').lower().split(';') if ':' in part)
            style = {k.strip(): v.strip() for k, v in style.items()}
            weight = style.get('font-weight', '')
            if tag in ('b', 'strong') or weight in ('bold', 'bolder', '600', '700', '800', '900'):
                annotations['bold'] = True
            if tag in ('i', 'em') or style.get('font-style') == 'italic':
                annotations['italic'] = True
            decoration = style.get('text-decoration', '') + style.get('text-decoration-line', '')
            if tag == 'u' or 'underline' in decoration:
                annotations['underline'] = True
            if tag in ('s', 'del', 'strike') or 'line-through' in decoration:
                annotations['strikethrough'] = True
            if tag == 'code' and self.block_kind != 'code':
                annotations['code'] = True
            if tag == 'a':
                candidate = urljoin(self.base_url, attrs.get('href') or '')
                try:
                    parsed = urlsplit(candidate)
                    if attrs.get('href') and parsed.scheme in ('https', 'http') and parsed.hostname and not parsed.username and not parsed.password and len(candidate) <= 1800:
                        link = candidate
                except ValueError:
                    pass
        item = {'type': 'text', 'text': {'content': text}}
        if link:
            item['text']['link'] = {'url': link}
        if annotations:
            item['annotations'] = annotations
        if self.buffer and self.buffer[-1].get('annotations') == item.get('annotations') and self.buffer[-1]['text'].get('link') == item['text'].get('link'):
            self.buffer[-1]['text']['content'] += text
        else:
            self.buffer.append(item)

    def flush(self):
        if not self.buffer:
            return
        if self.block_kind != 'code':
            # Strip source indentation only, not explicit line breaks within a paragraph.
            while self.buffer and not self.buffer[0]['text']['content'].strip():
                self.buffer.pop(0)
            while self.buffer and not self.buffer[-1]['text']['content'].strip():
                self.buffer.pop()
            if self.buffer:
                self.buffer[0]['text']['content'] = self.buffer[0]['text']['content'].lstrip()
                self.buffer[-1]['text']['content'] = self.buffer[-1]['text']['content'].rstrip()
        if not self.buffer:
            return
        pending, length = [], 0

        def emit():
            if pending:
                value = {'rich_text': list(pending)}
                if self.block_kind == 'code':
                    value['language'] = 'plain text'
                self.blocks.append(('rich', {'object': 'block', 'type': self.block_kind, self.block_kind: value}))

        for item in self.buffer:
            text = item['text']['content']
            while text:
                if length == 1800 or len(pending) == 100:
                    emit()
                    pending, length = [], 0
                part, text = text[:1800-length], text[1800-length:]
                pending.append(dict(item, text=dict(item['text'], content=part)))
                length += len(part)
        emit()
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        inside = self.active('js_content') and not self.ignored() and attrs.get('aria-hidden') != 'true' and 'display:none' not in attrs.get('style', '').replace(' ', '').lower()
        if (inside or attrs.get('id') == 'js_content') and tag in self.SNAPSHOT_TAGS and attrs.get('aria-hidden') != 'true' and 'display:none' not in attrs.get('style', '').replace(' ', '').lower():
            safe = {}
            styles = []
            for part in attrs.get('style', '').split(';'):
                if ':' not in part:
                    continue
                key, value = (v.strip() for v in part.split(':', 1))
                if key.lower() in self.STYLE_KEYS and len(value) < 250 and not re.search(r'url|expression|[\\@<>]', value, re.I):
                    styles.append(key.lower() + ':' + value)
            if styles:
                safe['style'] = ';'.join(styles)
            if tag == 'img':
                image = image_url(attrs.get('data-src') or attrs.get('src'))
                if image:
                    safe['src'] = image
                    safe['alt'] = attrs.get('alt', '')
            if tag == 'a':
                link = urljoin(self.base_url, attrs.get('href') or '')
                try:
                    parsed = urlsplit(link)
                    if parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username and not parsed.password:
                        safe.update(href=link, rel='noopener noreferrer', target='_blank')
                except ValueError:
                    pass
            self.snapshot.append('<' + tag + ''.join(' ' + k + '="' + escape(v, quote=True) + '"' for k, v in safe.items()) + '>')
        if inside and tag in self.BREAKS | {'img', 'hr'}:
            self.flush()
        if inside and tag == 'br':
            self.add_text('\n')
        if inside and tag == 'hr':
            self.blocks.append(('rich', {'object': 'block', 'type': 'divider', 'divider': {}}))
        if inside and tag == 'img':
            url = image_url(attrs.get('data-src') or attrs.get('src'))
            if url:
                self.blocks.append(('image', url))
            else:
                self.warnings.append('部分图片无法保存，请查看原文')
        if inside and tag in ('iframe', 'video'):
            self.warnings.append('内嵌视频请在原文观看')
        if tag not in self.VOID:
            self.stack.append((tag, attrs))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.active('js_content') and not self.ignored() and tag in self.SNAPSHOT_TAGS:
            self.snapshot.append('</' + tag + '>')
        if self.active('js_content') and not self.ignored() and tag in self.BREAKS:
            self.flush()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        if self.ignored():
            return
        if self.active('activity-name'):
            self.title.append(data)
        elif self.active('js_name'):
            self.author.append(data)
        elif self.active('js_content'):
            self.snapshot.append(escape(data))
            if self.kind() != 'code':
                data = re.sub(r'[\t\r\n ]+', ' ', data)
            self.add_text(data)


def parse_page(source, url, html):
    warnings = []
    video_urls = []
    original_html = None
    original_video_url = None
    image_fallbacks = {}
    if source == '公众号':
        parser = WeChatHTML(url)
        parser.feed(html)
        parser.flush()
        title, author = ''.join(parser.title).strip(), ''.join(parser.author).strip()
        blocks, warnings = parser.blocks, parser.warnings
        original_html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="referrer" content="no-referrer">'
            '<meta http-equiv="Content-Security-Policy" content="default-src &apos;none&apos;; img-src https:; style-src &apos;unsafe-inline&apos;">'
            '<style>body{max-width:677px;margin:24px auto;padding:0 16px;font-family:system-ui;line-height:1.7;overflow-wrap:anywhere}img{max-width:100%;height:auto}pre{white-space:pre-wrap}</style>'
            '<body><h1>' + escape(title) + '</h1><p>' + escape(author) + '</p><article>'
            + ''.join(parser.snapshot) + '</article></body></html>')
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
            author = str((note.get('user') or {}).get('nickname') or (note.get('user') or {}).get('nickName') or '')
            kind = '视频' if note.get('type') == 'video' else '帖子'
            blocks = [('text', p.strip()) for p in desc.split('\n') if p.strip()]
            if kind == '视频':
                original_key = ((note.get('video') or {}).get('consumer') or {}).get('originVideoKey')
                if isinstance(original_key, str) and re.fullmatch(r'[A-Za-z0-9_/-]+(?:\.mp4)?', original_key) and '..' not in original_key:
                    original_video_url = image_url('https://sns-video-bd.xhscdn.com/' + original_key)
                streams = ((note.get('video') or {}).get('media') or {}).get('stream') or {}
                for variants in streams.values():
                    for variant in variants:
                        candidate = image_url(variant.get('masterUrl'))
                        if candidate and candidate not in video_urls:
                            video_urls.append(candidate)
            for item in note.get('imageList') or []:
                candidates = [item.get('urlDefault'), item.get('urlPre'), item.get('url')] + [i.get('url') for i in item.get('infoList', [])]
                image = next((u for v in candidates if (u := image_url(v))), None)
                file_id = item.get('fileId')
                if isinstance(file_id, str) and re.fullmatch(r'[A-Za-z0-9_/-]+', file_id) and '..' not in file_id:
                    original_image = 'https://ci.xiaohongshu.com/' + file_id + '?imageView2/format/jpg'
                    if image:
                        image_fallbacks[original_image] = image
                    image = original_image
                if image:
                    blocks.append(('image', image))
                else:
                    warnings.append('部分图片地址不受支持，未保存；请查看原文')
        except (ValueError, KeyError, TypeError, AttributeError):
            raise SocialError('小红书正文暂不可读取，可能需要登录、验证或内容已删除；未创建空收藏')
    if source == '小红书' and kind == '视频' and title and not blocks and (video_urls or original_video_url):
        blocks = [('text', title)]
    if not title or not blocks:
        raise SocialError('正文暂不可读取，可能需要登录、验证或页面采用动态加载；未创建空收藏')
    if len(blocks) > 500:
        raise SocialError('内容超出单次收藏长度，请分段收藏或保留原文')
    return {'source': source, 'url': url, 'title': title, 'author': author or '未知',
            'kind': kind, 'blocks': blocks, 'image_fallbacks': image_fallbacks, 'original_video_url': original_video_url, 'original_html': original_html, 'video_urls': video_urls[:3], 'warnings': list(dict.fromkeys(warnings))}


def inspect(text):
    found = find_url(text)
    if not found:
        raise SocialError('未识别到小红书或公众号链接')
    try:
        source, url, html = fetch_page(found[1])
        return parse_page(source, url, html)
    except requests.RequestException as exc:
        raise SocialError('平台连接失败或超时，请稍后重试') from exc



def download_image(url, directory):
    """Bounded CDN-only fetch; reject HTML and validate actual image bytes."""
    from pathlib import Path
    from .archive import verify_image_file
    checked = image_url(url)
    if not checked:
        raise SocialError('图片地址不是支持的平台 CDN')
    with requests.Session() as session:
        session.trust_env = False
        for _ in range(4):
            with session.get(checked, stream=True, allow_redirects=False, timeout=(5, 10),
                             headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://www.xiaohongshu.com/'}) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    checked = image_url(urljoin(checked, response.headers.get('Location', '')))
                    if not checked:
                        raise SocialError('图片跳转地址不受支持')
                    continue
                if response.status_code != 200:
                    raise SocialError('平台图片读取失败')
                data = bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > 4 * 1024 * 1024:
                        raise SocialError('图片超过 4 MiB 上传上限')
                suffix = ('.jpg' if data.startswith(b'\xff\xd8\xff') else '.png' if data.startswith(b'\x89PNG')
                          else '.webp' if data[:4] == b'RIFF' and data[8:12] == b'WEBP'
                          else '.gif' if data[:4] == b'GIF8' else None)
                if not suffix:
                    raise SocialError('平台未返回可上传的图片文件')
                target = Path(directory) / ('image' + suffix)
                target.write_bytes(data)
                verify_image_file(target)
                return target
    raise SocialError('图片跳转次数过多')
