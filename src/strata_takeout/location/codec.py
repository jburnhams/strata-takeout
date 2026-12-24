"""A track's fixes as bytes: zlib over little-endian (seconds since the first fix, lat*1e7, lon*1e7, elevation*10)."""

import struct
import zlib
from datetime import datetime, timedelta

_ROW = struct.Struct("<iiii")
NO_ELE = -(2**31)


def pack(fixes: list) -> bytes:
    t0 = fixes[0].at
    return zlib.compress(
        b"".join(
            _ROW.pack(
                int((f.at - t0).total_seconds()),
                round(f.lat * 1e7),
                round(f.lon * 1e7),
                NO_ELE if f.ele is None else round(f.ele * 10),
            )
            for f in fixes
        )
    )


def unpack(data: bytes, start: datetime) -> list[tuple[datetime, float, float, float | None]]:
    return [
        (start + timedelta(seconds=t), lat / 1e7, lon / 1e7, None if ele == NO_ELE else ele / 10)
        for t, lat, lon, ele in _ROW.iter_unpack(zlib.decompress(data))
    ]
