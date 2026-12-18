from __future__ import annotations

import hashlib
import json
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from app.kindle.thumbnail import _safe_identifier, ensure_asin

APNX_FORMATS = {'.azw3', '.mobi', '.azw', '.prc'}
DEFAULT_BYTES_PER_PAGE = 2300
MAX_APNX_PAGES = 65535

_ASIN_RECORD = 113
_KF8_BOUNDARY_RECORD = 121
_CDE_TYPE_RECORD = 501
_ALT_ASIN_RECORD = 504
_EXTH_FLAG = 0x40
_MAX_RECORD_READ = 2 * 1024 * 1024


@dataclass(frozen=True)
class MobiApnxInfo:
    asin: str
    cde_type: str
    text_len: int
    is_kf8: bool
    acr: str


def _parse_exth(record: bytes, mobi_header_len: int) -> dict[int, bytes]:
    if len(record) < 132 or 16 + mobi_header_len < 132:
        return {}
    exth_flags = struct.unpack('>I', record[128:132])[0]
    if not (exth_flags & _EXTH_FLAG):
        return {}
    offset = 16 + mobi_header_len
    if offset + 12 > len(record) or record[offset:offset + 4] != b'EXTH':
        return {}
    header_length, count = struct.unpack('>II', record[offset + 4:offset + 12])
    if header_length < 12 or offset + header_length > len(record) or count > 4096:
        return {}
    result: dict[int, bytes] = {}
    pos = offset + 12
    end = offset + header_length
    for _ in range(count):
        if pos + 8 > end:
            break
        rec_type, rec_len = struct.unpack('>II', record[pos:pos + 8])
        if rec_len < 8 or pos + rec_len > end:
            break
        if rec_type not in result:
            result[rec_type] = record[pos + 8:pos + rec_len]
        pos += rec_len
    return result


def _decode_exth_text(raw: Optional[bytes]) -> str:
    if not raw:
        return ''
    return raw.decode('utf-8', errors='replace').strip('\x00 ')


def _parse_mobi_record(record: bytes) -> Optional[tuple[int, int, dict[int, bytes]]]:
    """解析单个 PalmDOC + MOBI 记录，返回 (text_len, mobi_version, exth_map)。"""
    if len(record) < 40 or record[16:20] != b'MOBI':
        return None
    text_len = struct.unpack('>I', record[4:8])[0]
    mobi_header_len, _mobi_type, _encoding, _uid, file_version = struct.unpack(
        '>IIIII', record[20:40],
    )
    exth = _parse_exth(record, mobi_header_len)
    return text_len, file_version, exth


def _read_pdb_record(stream, offsets: list[int], file_size: int, index: int) -> bytes:
    if index < 0 or index >= len(offsets):
        return b''
    start = offsets[index]
    end = offsets[index + 1] if index + 1 < len(offsets) else file_size
    if start < 0 or end <= start or start >= file_size:
        return b''
    length = min(end - start, _MAX_RECORD_READ)
    stream.seek(start)
    return stream.read(length)


def read_mobi_info(book_path: str | Path) -> Optional[MobiApnxInfo]:
    """读取 AZW3 / MOBI 头部信息，支持纯 MOBI_7、纯 KF8（AZW3）与双格式组合包。"""
    path = Path(book_path)
    if path.suffix.lower() not in APNX_FORMATS or not path.is_file():
        return None
    try:
        file_size = path.stat().st_size
        if file_size < 86:
            return None
        with path.open('rb') as stream:
            pdb_header = stream.read(78)
            if len(pdb_header) < 78:
                return None
            acr = pdb_header[:32].split(b'\x00', 1)[0].decode('utf-8', errors='replace').strip()
            num_records = struct.unpack('>H', pdb_header[76:78])[0]
            if num_records < 1 or 78 + num_records * 8 > file_size:
                return None
            table_raw = stream.read(num_records * 8)
            if len(table_raw) < num_records * 8:
                return None
            offsets = [
                struct.unpack('>I', table_raw[i * 8:i * 8 + 4])[0]
                for i in range(num_records)
            ]
            rec0 = _read_pdb_record(stream, offsets, file_size, 0)
            parsed = _parse_mobi_record(rec0)
            if parsed is None:
                return None
            text_len, file_version, exth = parsed

            # 双格式 MOBI（MOBI6 + KF8）：跟进 EXTH 121 指向的 KF8 头记录
            # （Calibre 指向 KF8 头本身，部分 KindleGen 文件指向其前的 BOUNDARY 标记记录）
            kf8_exth: dict[int, bytes] = {}
            is_kf8 = file_version >= 8
            if not is_kf8:
                boundary_raw = exth.get(_KF8_BOUNDARY_RECORD)
                if boundary_raw and len(boundary_raw) == 4:
                    boundary_idx = struct.unpack('>I', boundary_raw)[0]
                    if 0 < boundary_idx < num_records and boundary_idx != 0xFFFFFFFF:
                        kf8_rec = _read_pdb_record(stream, offsets, file_size, boundary_idx)
                        if kf8_rec == b'BOUNDARY' and boundary_idx + 1 < num_records:
                            kf8_rec = _read_pdb_record(
                                stream, offsets, file_size, boundary_idx + 1,
                            )
                        kf8_parsed = _parse_mobi_record(kf8_rec)
                        if kf8_parsed is not None and kf8_parsed[1] >= 8:
                            text_len, file_version, kf8_exth = kf8_parsed
                            is_kf8 = True
    except OSError:
        return None

    asin = next(
        (
            cand for cand in (
                _decode_exth_text(kf8_exth.get(_ASIN_RECORD)),
                _decode_exth_text(kf8_exth.get(_ALT_ASIN_RECORD)),
                _decode_exth_text(exth.get(_ASIN_RECORD)),
                _decode_exth_text(exth.get(_ALT_ASIN_RECORD)),
            )
            if _safe_identifier(cand)
        ),
        '',
    )
    cde_type = next(
        (
            cand for cand in (
                _decode_exth_text(kf8_exth.get(_CDE_TYPE_RECORD)),
                _decode_exth_text(exth.get(_CDE_TYPE_RECORD)),
            )
            if _safe_identifier(cand)
        ),
        'EBOK',
    )
    return MobiApnxInfo(
        asin=asin,
        cde_type=cde_type,
        text_len=int(text_len),
        is_kf8=is_kf8,
        acr=acr,
    )


def compute_page_offsets(text_len: int, page_count: int = 0,
                         bytes_per_page: int = DEFAULT_BYTES_PER_PAGE) -> list[int]:
    """计算每页在未压缩正文字节流中的起始偏移。"""
    length = max(1, int(text_len))
    pages = int(page_count or 0)
    if pages > 0:
        count = min(pages, MAX_APNX_PAGES, length)
        step = max(1, length // count)
        return [i * step for i in range(count)]
    step = max(256, int(bytes_per_page))
    if (length + step - 1) // step > MAX_APNX_PAGES:
        step = max(step, (length + MAX_APNX_PAGES - 1) // MAX_APNX_PAGES)
    offsets = list(range(0, length, step))
    return offsets[:MAX_APNX_PAGES] or [0]


def build_apnx_bytes(info: MobiApnxInfo, page_count: int = 0,
                     bytes_per_page: int = DEFAULT_BYTES_PER_PAGE,
                     content_guid: str = '') -> bytes:
    """按 Calibre APNXBuilder 格式构造 Kindle .apnx 二进制内容。"""
    offsets = compute_page_offsets(
        info.text_len, page_count=page_count, bytes_per_page=bytes_per_page,
    )
    guid = (content_guid or '').strip()
    if not guid:
        seed = f'{info.asin}:{info.acr}:{info.text_len}'.encode('utf-8')
        guid = hashlib.sha256(seed).hexdigest()[:8]

    content_header: dict[str, str] = {
        'contentGuid': guid,
        'asin': info.asin,
        'cdeType': info.cde_type,
    }
    if info.is_kf8:
        content_header['format'] = 'MOBI_8'
        content_header['fileRevisionId'] = '1'
        content_header['acr'] = info.acr
    else:
        content_header['fileRevisionId'] = '1'

    page_header = {
        'asin': info.asin,
        'pageMap': '(1,a,1)',
    }

    content_bytes = json.dumps(
        content_header, ensure_ascii=False, separators=(',', ':'),
    ).encode('utf-8')
    page_header_bytes = json.dumps(
        page_header, ensure_ascii=False, separators=(',', ':'),
    ).encode('utf-8')

    header = struct.pack('>HHII', 1, 1, 12 + len(content_bytes), len(content_bytes))
    page_meta = struct.pack('>HHHH', 1, len(page_header_bytes), len(offsets), 32)
    page_offsets = struct.pack(f'>{len(offsets)}I', *offsets)
    return header + content_bytes + page_meta + page_header_bytes + page_offsets


def apnx_path_for(book_path: str | Path) -> Path:
    path = Path(book_path)
    return path.with_suffix('.sdr') / f'{path.stem}.apnx'


def write_kindle_apnx(book_path: str | Path, page_count: int = 0) -> Optional[Path]:
    """为已写入 Kindle 的 AZW3/MOBI 生成配套 .sdr/<stem>.apnx 页码索引。"""
    path = Path(book_path)
    if path.suffix.lower() not in APNX_FORMATS or not path.is_file():
        return None
    ensure_asin(path)
    info = read_mobi_info(path)
    if info is None or not info.asin or info.text_len <= 0:
        return None
    payload = build_apnx_bytes(info, page_count=page_count)
    target = apnx_path_for(path)
    temporary = target.with_name(target.name + '.part')
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(payload)
        os.replace(temporary, target)
        return target
    except OSError:
        temporary.unlink(missing_ok=True)
        return None
