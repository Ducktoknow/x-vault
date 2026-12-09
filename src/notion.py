"""Notion page+media upload, including multipart video within workspace plan limits."""
import math
import mimetypes
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
import time
import requests

from .archive import safe_file_download, valid_cdn_url, verify_image_file
from .notion_reading import reading_blocks, author_label, thread_members, text_block

NOTION_VERSION = "2026-03-11"
PART_SIZE = 10 * 1024 * 1024  # <20 MiB per part
MAX_ARTICLE_IMAGES = 80
# Upload small article pictures. Larger ones link to the original X CDN to
# avoid Notion Free limits and slow uploads on free hosting.
ARTICLE_IMAGE_UPLOAD_MAX_BYTES = 4 * 1024 * 1024


def rt(s, link=None):
    obj = {"type": "text", "text": {"content": str(s)[:2000]}}
    if link:
        obj["text"]["link"] = {"url": link}
    return obj


def paragraph(text, link=None):
    return {"object": "block", "type": "paragraph", "paragraph": {"rich_text": [rt(text, link)]}}


def split_text(text, n=1800):
    return [text[i:i+n] for i in range(0, len(text), n)] or [""]


class NotionPublisher:
    def __init__(self, token, parent_page_id, session=None, *, data_source_id=None):
        self.token = token
        self.parent = parent_page_id.replace("-", "")
        self.data_source_id = data_source_id
        self.session = session or requests.Session()
        self.max_size = None
        self._schema_ready = False
        self._schema_warnings = []

    def call(self, method, path, **kwargs):
        hdr = {"Authorization": f"Bearer {self.token}", "Notion-Version": NOTION_VERSION}
        response = self.session.request(method, "https://api.notion.com/v1" + path,
                                        headers=hdr, timeout=120, **kwargs)
        for retry in range(2):
            if response.status_code != 429:
                break
            time.sleep(min(float(response.headers.get("Retry-After", "2")), 5))
            response = self.session.request(method, "https://api.notion.com/v1" + path,
                                            headers=hdr, timeout=120, **kwargs)
        if not response.ok:
            raise RuntimeError(f"Notion {response.status_code}: {response.text[:700]}")
        return response.json()

    def max_upload_size(self):
        if self.max_size is None:
            bot = self.call("GET", "/users/me")
            self.max_size = int((bot.get("bot") or {}).get("workspace_limits", {}).get("max_file_upload_size_in_bytes") or 5*1024*1024)
        return self.max_size

    def upload(self, path: Path):
        size = path.stat().st_size
        if size > self.max_upload_size():
            return None
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        multi = size > 20*1024*1024
        n = math.ceil(size / PART_SIZE) if multi else 1
        payload = {"mode": "multi_part" if multi else "single_part", "filename": path.name,
                   "content_type": content_type}
        if multi:
            payload["number_of_parts"] = n
        created = self.call("POST", "/file_uploads", json=payload)
        with path.open("rb") as fh:
            for i in range(n):
                if multi:
                    # Requests buffers one 10-MiB part; never the whole video.
                    data = fh.read(PART_SIZE)
                    file_value = (path.name, data, content_type)
                else:
                    file_value = (path.name, fh, content_type)
                self.call("POST", f"/file_uploads/{created['id']}/send",
                          files={"file": file_value},
                          data={"part_number": str(i+1)} if multi else {})
        if multi:
            self.call("POST", f"/file_uploads/{created['id']}/complete", json={})
        return created["id"]

    def create_page(self, title):
        page = self.call("POST", "/pages", json={
            "parent": {"type": "page_id", "page_id": self.parent},
            "properties": {"title": {"type": "title", "title": [rt(title[:95])]}}
        })
        return page["id"], page["url"]

    def create_collection_page(self, title, original_url, source, content_type, *, author="未知"):
        """Create a structured Notion database row with the existing rich body."""
        if not self.data_source_id:
            return self.create_page(title)
        from .notion_database import page_properties, ensure_schema
        if not self._schema_ready:
            _, _, self._schema_warnings = ensure_schema(self, self.data_source_id)
            self._schema_ready = True
        page = self.call("POST", "/pages", json={
            "parent": {"type": "data_source_id", "data_source_id": self.data_source_id},
            "properties": page_properties(title, source, content_type, original_url, author),
        })
        return page["id"], page["url"]

    def append(self, page_id, blocks):
        for i in range(0, len(blocks), 50):
            self.call("PATCH", f"/blocks/{page_id}/children", json={"children": blocks[i:i+50]})

    def _article_image_block(self, image_url, warnings, caption="文章配图"):
        """Upload small X images to Notion; show larger ones via X CDN.

        safe_file_download checks Content-Length when available, then counts
        actual streamed bytes, enforcing a hard cap even when the server does
        not report its content length. Files beyond the cap are never kept.
        """
        if not valid_cdn_url(image_url) or len(image_url) > 1800:
            warnings.append("文章配图地址不符合 Notion 图片链接要求，已保留原图链接")
            return paragraph("⚠️ 文章配图无法嵌入，请在 X 查看原图",
                             image_url if valid_cdn_url(image_url) else None)

        def external():
            # External blocks show the image inline, not a Markdown URL.
            return {"object": "block", "type": "image", "image": {
                "type": "external", "external": {"url": image_url},
                "caption": [rt(caption[:150] + " · X 原图外链（可能失效）")]}}

        try:
            # Notion workspace limit may be lower than our 4 MiB threshold.
            # max_upload_size() caches the server's reported upload quota.
            max_bytes = min(ARTICLE_IMAGE_UPLOAD_MAX_BYTES, self.max_upload_size())
            if max_bytes <= 0:
                return external()
            suffix = Path(urlsplit(image_url).path).suffix.lower()
            if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
                suffix = ".jpg"
            with tempfile.TemporaryDirectory(prefix="xvault-small-article-img-") as folder:
                path = Path(folder) / ("article-image" + suffix)
                safe_file_download(image_url, path, max_bytes=max_bytes)
                verify_image_file(path)
                if path.stat().st_size > max_bytes:
                    return external()
                upload_id = self.upload(path)
                if upload_id:
                    return {"object": "block", "type": "image", "image": {
                        "type": "file_upload", "file_upload": {"id": upload_id},
                        "caption": [rt(caption[:180])]}}
        except Exception:
            # Oversized image (Content-Length / streaming), forbidden CDN or
            # failed Notion upload: X CDN remains a reasonable fallback.
            # No partial-success warning for an intentional external image.
            pass
        return external()

    def _article_body_blocks(self, text, warnings):
        """Interleave text and real image blocks, preserving Article order."""
        count = 0

        def image(url, caption):
            nonlocal count
            count += 1
            if count > MAX_ARTICLE_IMAGES:
                if count == MAX_ARTICLE_IMAGES + 1:
                    warnings.append("文章图片超过数量上限，余下图片仅保留为原链接")
                return paragraph("文章配图：" + caption, url if valid_cdn_url(url) else None)
            return self._article_image_block(url, warnings, caption)

        return reading_blocks(text, image_block=image)

    def publish(self, archive, archive_dir, public_base_url="", share_key="", *, on_created=None, ephemeral=False, metadata_only=False):
        first = next((post for post in archive["posts"] if not post.get("is_quote")), archive["posts"][0])
        members = thread_members(archive["posts"])
        total = len(members)
        position = 0
        title = (first.get("article_title") or first["text"].replace("\n", " ")[:75]
                 or f"X帖子 {archive['tweet_id']}").strip()
        item_type = ("文章" if first.get("is_article") or first.get("article_title")
                     else "视频" if any(m.get("kind") == "video" for post in archive["posts"]
                                         for m in post.get("media", [])) else "帖子")
        page_id, page_url = self.create_collection_page(f"X｜{title}", archive["source"], "X", item_type,
                                                         author=author_label(first))
        if on_created is not None:
            on_created(page_url)
        warnings = list(self._schema_warnings)
        blocks = [text_block("heading_1", title[:1800]),
                  paragraph("作者：" + author_label(first)),
                  paragraph("来源：X · " + ("Thread" if total else item_type)),
                  paragraph("原帖：" + archive["source"], archive["source"]),
                  paragraph("保存正文、配图、视频封面与原帖链接；视频文件不下载或上传。" if metadata_only else
                            ("视频临时处理中转完成后会从服务器删除。" if ephemeral else
                             "原始内容和媒体也保存在自托管服务中。"))]
        if total:
            blocks.append(paragraph(f"Thread：已获取 {total} 段；完整性未验证"))
        if total or first.get("is_article") or first.get("article_title"):
            blocks.append({"object": "block", "type": "table_of_contents", "table_of_contents": {}})
        blocks.append({"object": "block", "type": "divider", "divider": {}})
        for post in archive["posts"]:
            is_article = bool(post.get("is_article") or post.get("article_title"))
            if post.get("is_quote"):
                blocks.append(text_block("heading_3", "引用帖 · " + author_label(post)))
            elif total:
                position += 1
                blocks.append(text_block("heading_2", f"{position}/{total} · " + author_label(post)))
            elif not is_article:
                blocks.append(text_block("heading_2", "正文"))
            elif post is not first:
                blocks.append(text_block("heading_2", str(post.get("article_title") or "文章")))
            if post.get("created_at"):
                blocks.append(paragraph("发布于：" + str(post["created_at"])))
            # X Articles contain Markdown image markers in post.text; writing
            # them as ordinary paragraphs shows URLs, not the actual pictures.
            # A dedicated converter embeds each X CDN image as a real image at its
            # original position. Ordinary posts remain unchanged.
            cover = post.get("article_cover_url") or ""
            if post.get("is_article") or post.get("article_title"):
                if valid_cdn_url(cover) and cover not in post["text"]:
                    blocks.append(self._article_image_block(cover, warnings, "文章封面"))
                body = post["text"]
                article_title = str(post.get("article_title") or "")
                if article_title and body.startswith(article_title + "\n\n"):
                    body = body[len(article_title) + 2:]
                blocks.extend(self._article_body_blocks(body, warnings))
            else:
                blocks.extend(reading_blocks(post["text"]))
                if valid_cdn_url(cover):
                    blocks.append({"object": "block", "type": "image", "image": {
                        "type": "external", "external": {"url": cover}}})
            blocks.append(paragraph("在 X 打开", post["url"]))
            for medium in post["media"]:
                if is_article and medium.get("kind") == "image" and medium.get("source") and medium["source"] in post["text"]:
                    continue
                if metadata_only:
                    if medium["kind"] == "video":
                        blocks.append(paragraph("▶️ 在 X 播放原视频", post["url"]))
                        candidates = medium.get("direct_urls") or []
                        for number, video_url in enumerate(candidates[:3], 1):
                            if valid_cdn_url(video_url) and len(video_url) <= 1900:
                                blocks.append(paragraph(f"视频解析直链 {number}（可能过期）", video_url))
                        if candidates:
                            blocks.append(paragraph("⚠️ 上面是视频 CDN 的临时地址，可能过期或需要平台请求头；失效后可用原帖重新解析下载。"))
                        thumbnail = medium.get("thumbnail_url") or ""
                        if valid_cdn_url(thumbnail):
                            blocks.append({"object": "block", "type": "image", "image": {
                                "type": "external", "external": {"url": thumbnail}}})
                        else:
                            blocks.append(paragraph("视频封面暂不可用，可通过原帖链接观看。"))
                    elif medium["kind"] == "image" and valid_cdn_url(medium.get("source") or ""):
                        blocks.append({"object": "block", "type": "image", "image": {
                            "type": "external", "external": {"url": medium["source"]}}})
                    continue
                file_name = medium.get("file")
                if not file_name:
                    blocks.append(paragraph("⚠️ 媒体文件未能下载。"))
                    continue
                path = archive_dir / file_name
                if not path.is_file():
                    blocks.append(paragraph("⚠️ 本地媒体缺失。"))
                    continue
                upload_id = None
                try:
                    upload_id = self.upload(path)
                except Exception as exc:
                    warnings.append(f"Notion 上传 {path.name} 失败：{exc}")
                if upload_id:
                    medium["notion_stored"] = True
                    kind = "image" if medium["kind"] == "image" else "video"
                    # Notion itself becomes owner of media; no public link needed.
                    blocks.append({"object": "block", "type": kind,
                                   kind: {"type": "file_upload", "file_upload": {"id": upload_id}}})
                elif ephemeral:
                    blocks.append(paragraph(f"⚠️ {path.name} 未能上传至 Notion，请选择下载到本机保存。"))
                    warnings.append(f"{path.name} 未上传 Notion（可能超过账户限额）；服务器不留存视频，可重新选择本机下载")
                elif public_base_url:
                    from urllib.parse import quote
                    media_url = (public_base_url.rstrip("/") + f"/media/{archive['tweet_id']}/" +
                                 quote(path.name) + f"?key={share_key}")
                    blocks.append(paragraph(f"下载归档{'视频' if medium['kind']=='video' else '图片'}：{path.name}", media_url))
                    warnings.append(f"{path.name} 超过 Notion 文件上传额度，已链接到私有自托管归档")
                else:
                    blocks.append(paragraph(f"本地已归档 {path.name}；超过 Notion 上传限制，未生成公网文件链接"))
                    warnings.append(f"{path.name} 超过 Notion 上传额度，请通过自建服务下载")
        if archive.get("errors"):
            blocks.append({"object": "block", "type": "heading_2", "heading_2": {"rich_text": [rt("归档警告")]}})
            blocks += [paragraph(msg[:1900]) for msg in archive["errors"][:30]]
        try:
            self.append(page_id, blocks)
        except Exception as exc:
            # Surface partial page ID, so caller can avoid accidental duplication.
            raise RuntimeError(f"Notion 页面已创建但填充失败；页面地址 {page_url}；原因：{exc}") from exc
        return page_url, warnings
    def publish_tiktok(self, original_url, preview):
        """Save TikTok metadata and perishable CDN links, without media download."""
        name = str(preview.get("title") or "TikTok 视频")[:100]
        page_id, page_url = self.create_collection_page("TikTok｜" + name, original_url, "TikTok", "视频",
                                                         author=str(preview.get("author") or "未知"))
        blocks = [paragraph("原视频：" + original_url, original_url),
                  paragraph("作者：" + str(preview.get("author") or "未知")),
                  paragraph("视频说明：" + name)]
        blocks.extend(paragraph("⚠️ " + warning) for warning in self._schema_warnings)
        duration = preview.get("duration")
        if duration is not None:
            blocks.append(paragraph(f"时长：{duration} 秒"))
        image = str(preview.get("thumbnail") or "")
        # External Notion blocks require HTTPS and accessible image assets.
        if image.startswith("https://") and len(image) < 1800:
            blocks.append({"object": "block", "type": "image", "image": {
                "type": "external", "external": {"url": image}}})
        urls = preview.get("video_urls") or []
        for idx, url in enumerate(urls[:3], 1):
            if isinstance(url, str) and url.startswith("https://") and len(url) < 1900:
                blocks.append(paragraph(f"解析视频直链 {idx}（可能过期）", url))
        blocks.append(paragraph("⚠️ 视频直链包含平台签名，通常会过期，也可能要求特定请求头；请保留原视频链接，过期后重新解析下载。"))
        try:
            self.append(page_id, blocks)
        except Exception as exc:
            raise RuntimeError(f"Notion 页面已创建但内容写入失败；页面地址 {page_url}；原因：{exc}") from exc
        return page_url

    def publish_social(self, article, video_path=None):
        """Save ordered public article blocks without downloading video files."""
        page_id, page_url = self.create_collection_page(
            article['source'] + '｜' + article['title'], article['url'], article['source'], article['kind'],
            author=article['author'])
        warnings = list(article['warnings']) + self._schema_warnings
        blocks = [text_block('heading_1', article['title'][:1800]),
                  paragraph('作者：' + article['author']),
                  paragraph(article['source'] + '原文：' + article['url'], article['url'])]
        if article['kind'] == '视频' and video_path is None:
            blocks.append(paragraph('视频未下载；可通过原文观看，或使用「下载视频到相册」快捷指令。'))
        for url in article.get('video_urls', []):
            blocks.append(paragraph('视频解析直链（可能过期，失效后请使用原文重新解析）', url))
        if article['source'] != '小红书' and any(kind == 'image' for kind, _ in article['blocks']):
            blocks.append(paragraph('图片引用平台原图，可能受防盗链或链接有效期限制；请保留原文。'))
        layout_block = None
        if article.get('original_html'):
            try:
                with tempfile.TemporaryDirectory(prefix='wechat-layout-') as directory:
                    snapshot = Path(directory) / 'wechat-article.html'
                    snapshot.write_text(article['original_html'], encoding='utf-8')
                    upload_id = self.upload(snapshot)
                if not upload_id:
                    raise ValueError('upload limit')
                layout_block = {'object': 'block', 'type': 'toggle', 'toggle': {
                    'rich_text': [rt('查看原文排版（保留字体、颜色和段落样式）')],
                    'children': [{'object': 'block', 'type': 'embed', 'embed': {
                        'type': 'file_upload', 'file_upload': {'id': upload_id}}}]}}
            except Exception:
                warnings.append('原文排版副本未上传；下方仍保留可编辑正文，请通过原文链接查看原始排版')
        for kind, value in article['blocks']:
            if kind == 'rich':
                blocks.append(value)
            elif kind == 'image':
                if article['source'] == '小红书':
                    try:
                        from .social import download_image
                        with tempfile.TemporaryDirectory(prefix='xhs-image-') as directory:
                            try:
                                image_path = download_image(value, directory)
                            except Exception:
                                fallback = article.get('image_fallbacks', {}).get(value)
                                if not fallback:
                                    raise
                                image_path = download_image(fallback, directory)
                                warnings.append('原图无法读取，已回退预览图片；预览图可能带平台水印')
                            upload_id = self.upload(image_path)
                        if not upload_id:
                            raise ValueError('upload limit')
                        blocks.append({'object': 'block', 'type': 'image', 'image': {
                            'type': 'file_upload', 'file_upload': {'id': upload_id}}})
                        continue
                    except Exception:
                        warnings.append('图片上传 Notion 未完成，已保留平台图片链接；显示可能受平台限制')
                blocks.append({'object': 'block', 'type': 'image', 'image': {
                    'type': 'external', 'external': {'url': value}}})
            else:
                blocks.extend(paragraph(part) for part in split_text(value))
        if video_path is not None:
            try:
                upload_id = self.upload(video_path)
                if not upload_id:
                    raise ValueError('upload limit')
                blocks.append({'object': 'block', 'type': 'video', 'video': {
                    'type': 'file_upload', 'file_upload': {'id': upload_id}}})
            except Exception:
                warnings.append('视频未上传 Notion，可能超过账户文件上限；可选择下载到本机')
        blocks.extend(paragraph('⚠️ ' + warning) for warning in warnings)
        try:
            self.append(page_id, blocks)
        except Exception:
            return page_url, ['页面已创建，但正文未完整写入，请打开页面检查后再重试']
        if layout_block:
            try:
                self.append(page_id, [layout_block])
            except Exception:
                warnings.append('正文已保存，但原文排版副本未能附加，请通过原文链接查看原始排版')
        return page_url, warnings
