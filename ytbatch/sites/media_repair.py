"""移除 MPEG-TS 分段前的圖片前綴，並驗證輸出確實是可解碼的影片（移植自 javrate下載器 v0.2.1）。"""
import re
import struct
import subprocess
from pathlib import Path

from yt_dlp.downloader.hls import HlsFD

CREATE_NO_WINDOW = 0x08000000
PNG = b'\x89PNG\r\n\x1a\n'


def png_end(data):
    if not data.startswith(PNG):
        return 0
    offset = 8
    for _ in range(128):
        if offset + 8 > len(data):
            return None
        length = struct.unpack('>I', data[offset:offset + 4])[0]
        if length > 1024 * 1024 or offset + 12 + length > 2 * 1024 * 1024:
            raise ValueError('圖片分段前綴大小異常。')
        end = offset + 12 + length
        if end > len(data):
            return None
        tag = data[offset + 4:offset + 8]
        offset = end
        if tag == b'IEND':
            return end
    raise ValueError('圖片分段前綴格式異常。')


def strip_fragment_prefix(data):
    if not data.startswith(PNG):
        return data
    offset = png_end(data)
    if offset is None or len(data) < offset + 377 or any(data[offset + n * 188] != 0x47 for n in range(3)):
        raise ValueError('分段以圖片開頭，但未找到有效 MPEG-TS 影片資料。')
    payload = data[offset:]
    if len(payload) % 188 or payload[::188].count(0x47) != len(payload) // 188:
        raise ValueError('影片分段的 TS 封包不完整。')
    return payload


class NormalizedHlsFD(HlsFD):
    """在 yt-dlp 組合/封裝前，先修正每個（已解密的）分段。"""
    def __init__(self, *args, **kwargs):
        self._opened_streams = []
        super().__init__(*args, **kwargs)

    def _remember_stream(self, result):
        self._opened_streams = [stream for stream in self._opened_streams if not stream.closed]
        self._opened_streams.append(result[0])
        return result

    def sanitize_open(self, *args, **kwargs):
        return self._remember_stream(super().sanitize_open(*args, **kwargs))

    def _prepare_and_start_frag_download(self, ctx, info_dict):
        result = super()._prepare_and_start_frag_download(ctx, info_dict)
        child = ctx.get('dl')
        if child:
            original = child.sanitize_open
            child.sanitize_open = lambda *args, **kwargs: self._remember_stream(original(*args, **kwargs))
        return result

    def real_download(self, *args, **kwargs):
        try:
            return super().real_download(*args, **kwargs)
        finally:
            # 進度掛鉤中止下載時 yt-dlp 不會關閉檔案把手；Windows 會因此無法立即續傳。
            for stream in self._opened_streams:
                if not stream.closed:
                    stream.close()
            self._opened_streams.clear()

    def _append_fragment(self, ctx, frag_content):
        if self.params.get('normalize_png_hls'):
            frag_content = strip_fragment_prefix(frag_content)
        return super()._append_fragment(ctx, frag_content)


def normalize_stream(source, destination, chunk_size=1024 * 1024, cancel=None):
    """只在驗證過的 188 位元組 TS 封包邊界移除前綴。"""
    buffer = b''
    eof = False
    removed = written = 0
    while True:
        if cancel and cancel.is_set():
            raise RuntimeError('影片修復已取消。')
        if not eof and len(buffer) < chunk_size:
            data = source.read(chunk_size)
            if not data:
                eof = True
            buffer += data
        if not buffer:
            return {'prefixes_removed': removed, 'bytes_written': written}
        if buffer.startswith(PNG):
            offset = png_end(buffer)
            if offset is None or len(buffer) < offset + 377:
                if eof:
                    raise ValueError('檔案末尾的圖片／影片分段不完整。')
                extra = source.read(chunk_size)
                eof = not extra
                buffer += extra
                continue
            if any(buffer[offset + n * 188] != 0x47 for n in range(3)):
                raise ValueError('圖片前綴後不是 MPEG-TS 影片。')
            buffer = buffer[offset:]
            removed += 1
            continue
        index = buffer.find(PNG)
        while index >= 0 and index % 188:
            index = buffer.find(PNG, index + 1)
        end = index if index >= 0 else len(buffer) // 188 * 188
        if not end:
            if eof:
                raise ValueError('檔案末尾有不完整的 TS 封包。')
            extra = source.read(chunk_size)
            eof = not extra
            buffer += extra
            continue
        payload = buffer[:end]
        if payload[::188].count(0x47) != end // 188:
            raise ValueError('影片串流包含無法辨識的資料，已停止修復。')
        destination.write(payload)
        written += end
        buffer = buffer[end:]


def inspect_video(path, ffmpeg):
    result = subprocess.run([ffmpeg, '-hide_banner', '-i', str(path)], capture_output=True,
                            encoding='utf-8', errors='replace', creationflags=CREATE_NO_WINDOW)
    text = result.stderr
    video = next((line for line in text.splitlines() if 'Stream #' in line and 'Video:' in line), '')
    codec = re.search(r'Video:\s*([^ ,(]+)', video)
    size = re.search(r'(?:,\s*|\s)(\d{1,5})x(\d{1,5})(?=[\s,\[])', video)
    duration = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', text)
    return {'codec': codec[1] if codec else None,
            'width': int(size[1]) if size else 0, 'height': int(size[2]) if size else 0,
            'duration': sum(float(duration[i + 1]) * scale for i, scale in enumerate((3600, 60, 1))) if duration else None,
            'audio': any('Audio:' in line and 'Stream #' in line for line in text.splitlines())}


def verify_video(path, ffmpeg, seek_samples=False):
    info = inspect_video(path, ffmpeg)
    if not info['codec'] or info['codec'] in ('png', 'mjpeg', 'gif', 'bmp', 'webp') or min(info['width'], info['height']) <= 1:
        raise ValueError('檔案不是有效的動態影片串流，未標記為完成。')
    samples = [0]
    if seek_samples and info['duration'] and info['duration'] > 10:
        samples += [info['duration'] / 2, max(0, info['duration'] - 3)]
    for at in samples:
        result = subprocess.run([ffmpeg, '-hide_banner', '-v', 'error', '-xerror',
                                 '-ss', str(at), '-i', str(path), '-map', '0:v:0', '-frames:v', '2', '-an', '-f', 'null', '-'],
                                capture_output=True, creationflags=CREATE_NO_WINDOW)
        if result.returncode:
            raise ValueError(f'影片在 {at:.1f} 秒的解碼檢查未通過。')
    return info


def normalize_partial(path):
    path = Path(path)
    with path.open('rb') as source:
        if source.read(8) != PNG:
            return None
    backup = path.with_name(path.name + '.png-backup')
    if backup.exists():
        raise ValueError('已有分段修復備份，請先檢查該下載資料夾。')
    temporary = path.with_name(path.name + '.normalizing')
    try:
        with path.open('rb') as source, temporary.open('wb') as destination:
            result = normalize_stream(source, destination)
        path.rename(backup)
        temporary.rename(path)
        return result
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
