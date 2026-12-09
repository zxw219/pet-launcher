"""Stream one WebP into a stable logical-pixel input region."""

from math import ceil, floor

from PySide6.QtCore import QFile, QIODevice, QRect, Qt
from PySide6.QtGui import QImage, QImageReader, QPainter

FRAME_SIZE = 320
FRAME_COUNT = 60
FRAME_DELAY_MS = 50


def build_union_bitmap(path, size, dpr, cancelled):
    device = QFile(str(path))
    if not device.open(QIODevice.ReadOnly):
        raise ValueError(device.errorString())
    try:
        return _decode_union(QImageReader(device, b"webp"), size, dpr, cancelled)
    finally:
        device.close()


def _decode_union(reader, size, dpr, cancelled):
    if (not reader.canRead() or not reader.supportsAnimation() or reader.imageCount() != FRAME_COUNT
            or reader.size().width() != FRAME_SIZE or reader.size().height() != FRAME_SIZE):
        raise ValueError("动图须为可解码的 320×320、60 帧 WebP")
    pixels = ceil(size * dpr)
    union = QImage(pixels, pixels, QImage.Format_ARGB32_Premultiplied)
    if union.isNull():
        raise ValueError("无法创建动图的联合遮罩")
    union.fill(Qt.transparent)
    painter = QPainter(union)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    target = QRect(0, 0, pixels, pixels)
    try:
        for _ in range(FRAME_COUNT):
            if cancelled.is_set():
                return None
            image = reader.read()
            if image.isNull() or not image.hasAlphaChannel() or reader.nextImageDelay() != FRAME_DELAY_MS:
                raise ValueError("动图缺少透明帧、帧长不符或解码失败")
            # Source-over keeps every nonzero alpha pixel contributed by any frame.
            painter.drawImage(target, image)
    finally:
        painter.end()

    # QWidget masks use logical pixels. Include a logical cell if even one
    # physical pixel it touches is painted, including at fractional scales.
    alpha = union.convertToFormat(QImage.Format_Alpha8)
    bits, stride = alpha.constBits(), alpha.bytesPerLine()
    logical = QImage(size, size, QImage.Format_MonoLSB)
    logical.setColor(0, 0xffffffff)
    logical.setColor(1, 0xff000000)
    logical.fill(0)
    dest, dest_stride = logical.bits(), logical.bytesPerLine()
    cells = [(floor(i * dpr), min(pixels, ceil((i + 1) * dpr))) for i in range(size)]
    for y, (start, end) in enumerate(cells):
        if cancelled.is_set():
            return None
        rows = [bits[index * stride:index * stride + pixels] for index in range(start, end)]
        for x, (left, right) in enumerate(cells):
            if any(any(row[left:right]) for row in rows):
                dest[y * dest_stride + x // 8] |= 1 << (x % 8)
    return logical
