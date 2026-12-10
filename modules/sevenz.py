"""Минимальный 7z-ридер на чистой stdlib: распаковка архивов Goldberg.

Официальные релизы Detanup01/gbe_fork выкладывают Windows-сборки ТОЛЬКО в
.7z (zip-ассетов нет), поэтому нужен свой распаковщик. Поддержаны кодеки
Copy / LZMA / LZMA2 (ими 7-Zip пакует релизы по умолчанию), один folder =
один поток. CRC32 распакованных данных сверяется с заголовком архива
(проверка целостности). Сложные цепочки (BCJ2, AES) не поддержаны —
честная ошибка вместо тихой порчи данных.
"""
import lzma
import struct
import zlib

SIG = b"7z\xbc\xaf\x27\x1c"


class SevenZError(Exception):
    pass


class _Reader:
    def __init__(self, data):
        self.d = data
        self.i = 0

    def byte(self):
        b = self.d[self.i]
        self.i += 1
        return b

    def take(self, n):
        b = self.d[self.i:self.i + n]
        if len(b) != n:
            raise SevenZError("обрыв заголовка 7z")
        self.i += n
        return b

    def num(self):
        first = self.byte()
        mask = 0x80
        value = 0
        for i in range(8):
            if (first & mask) == 0:
                value |= (first & (mask - 1)) << (8 * i)
                return value
            value |= self.byte() << (8 * i)
            mask >>= 1
        return value

    def bits(self, n):
        out = []
        b = 0
        for i in range(n):
            if i % 8 == 0:
                b = self.byte()
            out.append(bool(b & (1 << (i % 8))))
        return out


def _crcs(r, n):
    if r.byte():
        return [struct.unpack("<I", r.take(4))[0] for _ in range(n)]
    defined = r.bits(n)
    return [struct.unpack("<I", r.take(4))[0] if d else None for d in defined]


def _folder(r):
    num_coders = r.num()
    coders = []
    num_in = num_out = 0
    for _ in range(num_coders):
        flags = r.byte()
        cid = r.take(flags & 0x0F)
        ins = outs = 1
        if flags & 0x10:
            ins = r.num()
            outs = r.num()
        props = b""
        if flags & 0x20:
            props = r.take(r.num())
        coders.append({"id": cid.hex(), "in": ins, "out": outs, "props": props})
        num_in += ins
        num_out += outs
    binds = [(r.num(), r.num()) for _ in range(num_out - 1)]
    num_packed = num_in - len(binds)
    if num_packed > 1:
        packed = [r.num() for _ in range(num_packed)]
    else:
        used = {i for i, _ in binds}
        packed = [i for i in range(num_in) if i not in used]
    return {"coders": coders, "binds": binds, "packed": packed,
            "num_in": num_in, "num_out": num_out}


def _streams_info(r):
    info = {"pack_pos": 0, "pack_sizes": [], "folders": [], "sub": None}
    while True:
        t = r.byte()
        if t == 0x00:
            return info
        if t == 0x06:
            info["pack_pos"] = r.num()
            n = r.num()
            while True:
                tt = r.byte()
                if tt == 0x00:
                    break
                if tt == 0x09:
                    info["pack_sizes"] = [r.num() for _ in range(n)]
                elif tt == 0x0A:
                    info["pack_crcs"] = _crcs(r, n)
                else:
                    raise SevenZError(f"PackInfo: неизвестный блок {tt:#x}")
        elif t == 0x07:
            while True:
                tt = r.byte()
                if tt == 0x00:
                    break
                if tt == 0x0B:
                    nf = r.num()
                    if r.byte():
                        raise SevenZError("external folders не поддержаны")
                    info["folders"] = [_folder(r) for _ in range(nf)]
                elif tt == 0x0C:
                    for f in info["folders"]:
                        f["unpack"] = [r.num() for _ in range(f["num_out"])]
                elif tt == 0x0A:
                    info["folder_crcs"] = _crcs(r, len(info["folders"]))
                else:
                    raise SevenZError(f"UnpackInfo: неизвестный блок {tt:#x}")
        elif t == 0x08:
            sub = {"num": [1] * len(info["folders"]), "sizes": [], "crcs": []}
            while True:
                tt = r.byte()
                if tt == 0x00:
                    break
                if tt == 0x0D:
                    sub["num"] = [r.num() for _ in info["folders"]]
                elif tt == 0x09:
                    sub["sizes"] = [r.num() for n in sub["num"] for _ in range(n - 1)]
                elif tt == 0x0A:
                    sub["crcs"] = _crcs(r, sum(sub["num"]))
                else:
                    raise SevenZError(f"SubStreamsInfo: неизвестный блок {tt:#x}")
            info["sub"] = sub
        else:
            raise SevenZError(f"StreamsInfo: неизвестный блок {t:#x}")


def _decode_folder(data, si, fi):
    f = si["folders"][fi]
    if len(f["coders"]) != 1 or f["num_in"] != 1 or f["num_out"] != 1:
        raise SevenZError("сложные цепочки кодеков (BCJ2/AES) не поддержаны")
    c = f["coders"][0]
    start = 32 + si["pack_pos"] + sum(si["pack_sizes"][:f["packed"][0]])
    packed = data[start:start + si["pack_sizes"][f["packed"][0]]]
    size = f["unpack"][0]
    cid = c["id"]
    props = c["props"]
    if cid == "00":
        out = packed
    elif cid == "21":
        if not props or props[0] > 40:
            raise SevenZError("битые свойства LZMA2")
        p = props[0]
        dict_size = 0xFFFFFFFF if p == 40 else (2 | (p & 1)) << (p // 2 + 11)
        dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW,
                                    filters=[{"id": lzma.FILTER_LZMA2, "dict_size": dict_size}])
        out = dec.decompress(packed, max_length=size)
    elif cid == "030101":
        if len(props) < 5:
            raise SevenZError("битые свойства LZMA")
        lc = props[0] % 9
        lp = (props[0] // 9) % 5
        pb = props[0] // 45
        dict_size = max(struct.unpack("<I", props[1:5])[0], 1)
        dec = lzma.LZMADecompressor(format=lzma.FORMAT_RAW,
                                    filters=[{"id": lzma.FILTER_LZMA1, "dict_size": dict_size,
                                              "lc": lc, "lp": lp, "pb": pb}])
        out = dec.decompress(packed, max_length=size)
    else:
        raise SevenZError(f"кодек {cid} не поддержан")
    if len(out) != size:
        raise SevenZError(f"распаковано {len(out)} из {size} байт")
    crc = (si.get("folder_crcs") or [None] * len(si["folders"]))[fi]
    if crc is not None and zlib.crc32(out) != crc:
        raise SevenZError("CRC32 распакованных данных не совпал")
    return out


def _folder_substreams(si, fi):
    f = si["folders"][fi]
    sub = si.get("sub")
    if not sub:
        return [(f["unpack"][0], (si.get("folder_crcs") or [None])[fi])]
    n = sub["num"][fi]
    offset = sum(sub["num"][:fi])
    so = sum(sub["num"][j] - 1 for j in range(fi))
    sizes = [sub["sizes"][so + k] for k in range(n - 1)]
    sizes.append(f["unpack"][0] - sum(sizes))
    crcs = [sub["crcs"][offset + k] if sub["crcs"] else None for k in range(n)]
    return list(zip(sizes, crcs))


def _parse_header(data):
    if data[:6] != SIG:
        raise SevenZError("не 7z-архив")
    nh_off, nh_size, nh_crc = struct.unpack("<QQI", data[12:32])
    nh = data[32 + nh_off:32 + nh_off + nh_size]
    if len(nh) != nh_size or zlib.crc32(nh) != nh_crc:
        raise SevenZError("битый заголовок 7z")
    r = _Reader(nh)
    t = r.byte()
    if t == 0x17:
        si = _streams_info(r)
        raw = b""
        for fi in range(len(si["folders"])):
            raw += _decode_folder(data, si, fi)
        r = _Reader(raw)
        t = r.byte()
    if t != 0x01:
        raise SevenZError(f"ожидался Header, получен {t:#x}")
    si = None
    names = []
    empty_stream = []
    empty_file = []
    while True:
        t = r.byte()
        if t == 0x00:
            break
        if t == 0x04:
            si = _streams_info(r)
        elif t == 0x05:
            n = r.num()
            while True:
                pt = r.num()
                if pt == 0x00:
                    break
                psize = r.num()
                pend = r.i + psize
                if pt == 0x11:
                    if r.byte():
                        raise SevenZError("external names не поддержаны")
                    names = r.take(pend - r.i).decode("utf-16-le").split("\x00")[:-1]
                elif pt == 0x0E:
                    empty_stream = r.bits(n)
                elif pt == 0x0F:
                    empty_file = r.bits(sum(empty_stream))
                else:
                    r.i = pend
        else:
            raise SevenZError(f"Header: неизвестный блок {t:#x}")
    if si is None:
        si = {"pack_pos": 0, "pack_sizes": [], "folders": [], "sub": None}
    return si, names, empty_stream, empty_file


def _locate(si, si_idx):
    k = 0
    for fi in range(len(si["folders"])):
        subs = _folder_substreams(si, fi)
        if si_idx < k + len(subs):
            return fi, si_idx - k, subs
        k += len(subs)
    raise SevenZError("индекс подпотока вне архива")


def list_files(data):
    si, names, es, ef = _parse_header(data)
    subs = []
    for fi in range(len(si["folders"])):
        subs.extend(_folder_substreams(si, fi))
    out = []
    si_idx = 0
    for i, name in enumerate(names):
        if es and es[i]:
            out.append((name, 0, False))
            continue
        size = subs[si_idx][0] if si_idx < len(subs) else 0
        si_idx += 1
        out.append((name, size, True))
    return out


def extract(data, want, path_filter=""):
    si, names, es, ef = _parse_header(data)
    want = {w.lower() for w in want}
    pf = path_filter.lower()
    result = {}
    si_idx = 0
    folder_cache = {}
    for i, name in enumerate(names):
        if es and es[i]:
            continue
        norm = name.replace("\\", "/")
        base = norm.rsplit("/", 1)[-1].lower()
        fi, off, subs = _locate(si, si_idx)
        si_idx += 1
        if base not in want or (pf and pf not in norm.lower()):
            continue
        if fi not in folder_cache:
            folder_cache[fi] = _decode_folder(data, si, fi)
        blob = folder_cache[fi]
        start = sum(s for s, _ in subs[:off])
        size, crc = subs[off]
        chunk = blob[start:start + size]
        if crc is not None and zlib.crc32(chunk) != crc:
            raise SevenZError(f"CRC32 не совпал: {name}")
        result[norm] = chunk
    return result
