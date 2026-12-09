"""Xiaohongshu transfers: bounded, expiring, one-use downloads."""
import secrets
import threading
import time
from pathlib import Path

import requests
import yt_dlp
from yt_dlp.utils import DownloadError
from .social import checked_url, inspect, SocialError

_TICKETS = {}
_LOCK = threading.Lock()
_SLOTS = threading.BoundedSemaphore(2)


def issue_ticket(url):
    source, url = checked_url(url, '小红书')
    if '/explore/' not in url and '/discovery/item/' not in url:
        raise SocialError('请先解析小红书笔记链接')
    now = time.time()
    with _LOCK:
        for key, (_, expiry) in list(_TICKETS.items()):
            if expiry <= now:
                del _TICKETS[key]
        if len(_TICKETS) >= 100:
            raise SocialError('下载请求过多，请稍后重试')
        token = secrets.token_urlsafe(32)
        _TICKETS[token] = (url, now + 300)
    return token


def claim_ticket(token):
    with _LOCK:
        item = _TICKETS.pop(token, None)
    return item[0] if item and item[1] > time.time() else None


def download(url, directory, max_file_mb):
    _, url = checked_url(url, '小红书')
    article = inspect(url)
    if article['kind'] != '视频' or not (article.get('video_urls') or article.get('original_video_url')):
        raise SocialError('未获得可下载的小红书视频地址，请稍后重试')
    limit = max(1, min(int(max_file_mb), 150)) * 1024 * 1024
    if not _SLOTS.acquire(blocking=False):
        raise SocialError('当前下载任务较多，请稍后重试')

    def check_size(progress):
        if max(progress.get('downloaded_bytes') or 0, progress.get('total_bytes') or 0) > limit:
            raise SocialError('视频超过下载大小限制（最高 150 MB）')

    try:
        original = article.get('original_video_url')
        if original:
            # Use only the known platform origin, never a caller-supplied URL.
            from .social import image_url
            if not image_url(original):
                raise SocialError('原视频地址不受支持')
            try:
                with requests.head(original, timeout=10, allow_redirects=False) as response:
                    length = response.headers.get('Content-Length', '')
                    if length.isdigit() and int(length) > limit:
                        raise SocialError(f'平台原视频约 {int(length)/1024/1024:.0f} MiB，超过当前 {limit//1024//1024} MiB 下载上限；未改用可能带水印的分享版')
            except requests.RequestException:
                pass  # The streamed download still enforces its size limit.
        with yt_dlp.YoutubeDL({
            'quiet': True, 'no_warnings': True, 'noplaylist': True,
            'allowed_extractors': ['XiaoHongShu'], 'socket_timeout': 15,
            'retries': 1, 'fragment_retries': 1, 'format': 'best[ext=mp4]',
            'outtmpl': str(Path(directory) / 'xiaohongshu-%(id)s.%(ext)s'),
            'restrictfilenames': True, 'max_filesize': limit, 'progress_hooks': [check_size],
        }) as ydl:
            # Mobile public pages use a different state tree from yt-dlp's
            # desktop extractor. Reuse its bounded downloader with URLs from
            # our allowlisted parser instead of fetching the desktop page again.
            ydl.process_ie_result({
                'id': article['url'].split('?')[0].rstrip('/').split('/')[-1],
                'title': article['title'],
                'formats': [{'format_id': str(i), 'url': value, 'ext': 'mp4'}
                            for i, value in enumerate([original] if original else article['video_urls'])],
            }, download=True)
        files = [p for p in Path(directory).iterdir()
                 if p.is_file() and not p.is_symlink() and p.suffix in ('.mp4', '.webm', '.mov')]
        if len(files) != 1 or not 0 < files[0].stat().st_size <= limit:
            raise SocialError('未获得有效的单个视频文件，可能受平台限制或超过大小上限')
        path = files[0]
        header = path.open('rb').read(12)
        if path.suffix.lower() != '.mp4' or len(header) < 12 or header[4:8] != b'ftyp':
            raise SocialError('未获得真正的 MP4 视频，未生成 ZIP 或其他替代文件')
        return path
    except DownloadError as exc:
        raise SocialError('小红书视频下载失败，可能需要登录或验证，请稍后重试') from exc
    finally:
        _SLOTS.release()
