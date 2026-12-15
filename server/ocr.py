"""이미지로 된 PDF에서 글 뽑기 (#33, F-02). PC 안에서만 돈다 (N-07: 서류 그림을 밖으로 보내지 않는다).

Windows 내장 OCR(Windows.Media.Ocr, 한국어 인식기)을 쓴다. 12/15 비교에서 RapidOCR(한국어)보다
글자 일치 0.97 대 0.87~0.89, 쪽당 0.2~0.7초 대 2~4초로 나았고 따로 받을 모델이 없다.
Windows가 아니거나 한국어 인식기가 없으면 None을 돌려주고, 부르는 쪽이 "원본 파일을 올려 주세요"로 안내한다.
"""
from __future__ import annotations

import asyncio
import logging
import struct
import sys
from pathlib import Path

log = logging.getLogger(__name__)

TARGET_WIDTH = 2000          # 쪽을 이 너비(픽셀) 안팎으로 그려 OCR에 넘긴다 (비교 때 쓴 값)
MAX_PAGES = 200


def available() -> bool:
    return _engine() is not None


_cached: list = []


def _engine():
    if _cached:
        return _cached[0]
    eng = None
    if sys.platform == "win32":
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.media.ocr import OcrEngine

            eng = OcrEngine.try_create_from_language(Language("ko"))
        except Exception as e:  # noqa: BLE001 (패키지 없음 · 인식기 없음)
            log.warning("Windows OCR을 쓸 수 없음: %s", type(e).__name__)
    _cached.append(eng)
    return eng


def _bmp(buf: bytes, width: int, height: int, stride: int) -> bytes:
    """pdfium BGRA 그림 → 32비트 BMP (위에서 아래로). Pillow 없이 Windows 디코더에 넘기려고."""
    row = width * 4
    pixels = buf if stride == row else b"".join(buf[y * stride:y * stride + row] for y in range(height))
    info = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, len(pixels), 2835, 2835, 0, 0)
    head = struct.pack("<2sIHHI", b"BM", 14 + len(info) + len(pixels), 0, 0, 14 + len(info))
    return head + info + pixels


async def _recognize(engine, data: bytes) -> str:
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(data)
    await writer.store_async()
    await writer.flush_async()
    writer.detach_stream()
    stream.seek(0)
    bitmap = await (await BitmapDecoder.create_async(stream)).get_software_bitmap_async()
    result = await engine.recognize_async(bitmap)
    return "\n".join(line.text for line in result.lines)


def ocr_pdf(path: Path, pages: list[int] | None = None) -> dict[int, str] | None:
    """{쪽 번호(0부터): OCR 글}. pages를 주면 그 쪽만. 쓸 수 없으면 None."""
    engine = _engine()
    if engine is None:
        return None
    import pypdfium2 as pdfium
    import pypdfium2.raw as pdfium_c
    from winrt.windows.media.ocr import OcrEngine

    limit = OcrEngine.max_image_dimension
    doc = pdfium.PdfDocument(str(path))
    try:
        out: dict[int, str] = {}
        for i in list(pages if pages is not None else range(len(doc)))[:MAX_PAGES]:
            if not 0 <= i < len(doc):
                continue
            page = doc[i]
            w, h = page.get_size()
            scale = min(max(1.5, TARGET_WIDTH / w), limit / max(w, h))
            bmp = page.render(scale=scale, force_bitmap_format=pdfium_c.FPDFBitmap_BGRA)
            data = _bmp(bytes(bmp.buffer), bmp.width, bmp.height, bmp.stride)
            out[i] = asyncio.run(_recognize(engine, data)).strip()
        return out
    finally:
        doc.close()
