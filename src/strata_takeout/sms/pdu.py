"""Decode a hex SMS PDU (3GPP TS 23.040) as old phones and SIM dumps store it: SMS-DELIVER (received) and SMS-SUBMIT (sent), with the
GSM 7-bit, 8-bit and UCS-2 data codings and concatenation headers skipped. Returns None for anything it does not understand
(status reports, malformed hex): the caller keeps the raw PDU instead."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone

GSM = (
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXT = {
    0x0A: "\f",
    0x14: "^",
    0x28: "{",
    0x29: "}",
    0x2F: "\\",
    0x3C: "[",
    0x3D: "~",
    0x3E: "]",
    0x40: "|",
    0x65: "€",
}


@dataclass
class Pdu:
    direction: str  # "in" | "out"
    address: str
    text: str
    at: datetime | None  # the service centre time stamp (received messages only)


def _septets(data: bytes, count: int, skip_bits: int = 0) -> list[int]:
    bits = int.from_bytes(data, "little") >> skip_bits
    return [(bits >> (7 * i)) & 0x7F for i in range(count)]


def _gsm7(septets: list[int]) -> str:
    out, esc = [], False
    for s in septets:
        if esc:
            out.append(GSM_EXT.get(s, " "))
            esc = False
        elif s == 0x1B:
            esc = True
        else:
            out.append(GSM[s])
    return "".join(out)


def _bcd(octets: bytes) -> str:
    return "".join(f"{b & 15:x}{b >> 4:x}" for b in octets)


def _address(buf: bytes, i: int) -> tuple[str, int]:
    """The address field at `i`: (number or alphanumeric name, index after it)."""
    digits, toa = buf[i], buf[i + 1]
    n = (digits + 1) // 2
    raw = buf[i + 2 : i + 2 + n]
    if (toa >> 4) & 7 == 5:  # alphanumeric sender, GSM 7-bit packed
        return _gsm7(_septets(raw, digits * 4 // 7)), i + 2 + n
    num = _bcd(raw)[:digits].replace("f", "")
    return ("+" if (toa >> 4) & 7 == 1 else "") + num, i + 2 + n


def _scts(buf: bytes) -> datetime | None:
    try:
        d = _bcd(buf[:7])
        tz = buf[6]
        quarters = ((tz & 7) * 10 + (tz >> 4)) * (
            -1 if tz & 8 else 1
        )  # semi-octet swapped, bit 3 of the low nibble is the sign
        year = 2000 + int(d[0:2])
        return datetime(
            year,
            int(d[2:4]),
            int(d[4:6]),
            int(d[6:8]),
            int(d[8:10]),
            int(d[10:12]),
            tzinfo=timezone(timedelta(minutes=15 * quarters)),
        ).astimezone(UTC)
    except (ValueError, IndexError):
        return None


def decode(hexpdu: str) -> Pdu | None:
    try:
        buf = bytes.fromhex(hexpdu.strip())
        i = 1 + buf[0]  # service centre address
        first = buf[i]
        i += 1
        mti = first & 3
        udhi = bool(first & 0x40)
        if mti == 1:  # SUBMIT: reference, destination, pid, dcs, (validity), ud
            i += 1
            addr, i = _address(buf, i)
            i += 1
            dcs = buf[i]
            i += 1
            vpf = (first >> 3) & 3
            i += {0: 0, 2: 1, 3: 7, 1: 7}[vpf]
            at = None
        elif mti == 0:  # DELIVER: originator, pid, dcs, scts, ud
            addr, i = _address(buf, i)
            i += 1
            dcs = buf[i]
            i += 1
            at = _scts(buf[i : i + 7])
            i += 7
        else:
            return None
        udl = buf[i]
        ud = buf[i + 1 :]
        if dcs & 0xC0 == 0:
            coding = (dcs >> 2) & 3
        elif dcs & 0xF0 == 0xF0:
            coding = 1 if dcs & 4 else 0
        else:
            coding = 0
        skip_bytes = 0
        if udhi and ud:
            skip_bytes = 1 + ud[0]
        if coding == 0:
            skip_bits = (7 - (skip_bytes * 8) % 7) % 7
            skip_septets = (skip_bytes * 8 + skip_bits) // 7
            text = _gsm7(_septets(ud, udl, 0))[skip_septets:]
        elif coding == 2:
            text = ud[skip_bytes:udl].decode("utf-16-be", "replace")
        else:
            text = ud[skip_bytes:udl].decode("latin-1")
        return Pdu("out" if mti == 1 else "in", addr, text, at)
    except (ValueError, IndexError, KeyError):
        return None
