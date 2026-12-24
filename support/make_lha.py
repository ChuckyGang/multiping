#!/usr/bin/env python3
"""
Create an LHA archive with -lh5- compression, the method every Amiga LhA
since 1.x reads. No other tools needed.

Level-0 headers with '\\' in paths, as Amiga LhA writes them. The attribute
byte holds the Amiga protection bits: 0 = rwed. A file that does not get
smaller is stored (-lh0-).

Usage:
  python3 support/make_lha.py output.lha arcpath:realpath ...
  python3 support/make_lha.py --store output.lha arcpath:realpath ...
  e.g. make_lha.py out.lha multiping/multiping:out/multiping
"""

import heapq
import os
import struct
import sys
import time

# ---------------------------------------------------------------- CRC-16/ARC

_CRC = []
for _i in range(256):
    _c = _i
    for _ in range(8):
        _c = (_c >> 1) ^ 0xA001 if _c & 1 else _c >> 1
    _CRC.append(_c)


def _crc16(data):
    crc = 0
    for b in data:
        crc = (crc >> 8) ^ _CRC[(crc ^ b) & 0xFF]
    return crc


# --------------------------------------------------------------------- -lh5-

DICT = 8192             # window
MAXMATCH = 256
THRESHOLD = 3           # shortest match
NC = 255 + MAXMATCH + 2 - THRESHOLD     # literal/length codes: 510
NP = 14                 # distance codes
NT = 19                 # codes for the code lengths
CBIT, PBIT, TBIT = 9, 4, 5
BLOCK = 16384           # symbols per Huffman block (at most 65535)
CHAIN = 256             # how many earlier places to try for a match


class _Bits:
    def __init__(self):
        self.out = bytearray()
        self.acc = 0
        self.n = 0

    def put(self, nbits, value):
        self.acc = (self.acc << nbits) | value
        self.n += nbits
        while self.n >= 8:
            self.n -= 8
            self.out.append((self.acc >> self.n) & 0xFF)
        self.acc &= (1 << self.n) - 1

    def done(self):
        if self.n:
            self.out.append((self.acc << (8 - self.n)) & 0xFF)
        return bytes(self.out)


def _tokens(data):
    """LZ77: ints < 256 are literals, tuples are (length, distance)."""
    n = len(data)
    head, prev = {}, [0] * n
    toks = []

    def insert(i):
        if i + THRESHOLD <= n:
            k = data[i:i + THRESHOLD]
            prev[i] = head.get(k, -1)
            head[k] = i

    def longest(i):
        best, dist = 0, 0
        if i + THRESHOLD > n:
            return 0, 0
        limit = min(MAXMATCH, n - i)
        j = head.get(data[i:i + THRESHOLD], -1)
        tries = CHAIN
        while j >= 0 and i - j <= DICT and tries:
            if best == 0 or data[j + best] == data[i + best]:
                m = THRESHOLD
                while m < limit and data[j + m] == data[i + m]:
                    m += 1
                if m > best:
                    best, dist = m, i - j
                    if m == limit:
                        break
            j = prev[j]
            tries -= 1
        return best, dist

    i = 0
    cur = longest(0) if n else (0, 0)
    while i < n:
        insert(i)
        length, dist = cur
        nxt = longest(i + 1) if i + 1 < n else (0, 0)
        if length >= THRESHOLD and nxt[0] <= length:
            toks.append((length, dist))
            for k in range(i + 1, i + length):
                insert(k)
            i += length
            cur = longest(i) if i < n else (0, 0)
        else:                       # literal, or a longer match starts next
            toks.append(data[i])
            i += 1
            cur = nxt
    return toks


def _lengths(freq):
    """Huffman code lengths, at most 16 bits."""
    freq = list(freq)
    while True:
        heap = [(f, s, (s,)) for s, f in enumerate(freq) if f]
        lens = [0] * len(freq)
        if len(heap) < 2:
            return lens             # none or one symbol: written specially
        heapq.heapify(heap)
        while len(heap) > 1:
            a, b = heapq.heappop(heap), heapq.heappop(heap)
            for s in a[2] + b[2]:
                lens[s] += 1
            heapq.heappush(heap, (a[0] + b[0], min(a[1], b[1]), a[2] + b[2]))
        if max(lens) <= 16:
            return lens
        freq = [(f + 1) // 2 if f else 0 for f in freq]     # flatten, try again


def _codes(lens):
    """Canonical codes: by length, then by symbol."""
    codes, code = [0] * len(lens), 0
    for length in range(1, 17):
        for s, l in enumerate(lens):
            if l == length:
                codes[s] = code
                code += 1
        code <<= 1
    return codes


def _only(freq):
    """The single symbol in use, or None when there are several."""
    used = [s for s, f in enumerate(freq) if f]
    return (used[0] if used else 0) if len(used) < 2 else None


def _strip(lens):
    n = len(lens)
    while n and lens[n - 1] == 0:
        n -= 1
    return n


def _put_small(bits, freq, nbit, special):
    """Write the lengths of the T or P code. Returns (lens, codes)."""
    one = _only(freq)
    if one is not None:
        bits.put(nbit, 0)
        bits.put(nbit, one)
        return [0] * len(freq), [0] * len(freq)
    lens = _lengths(freq)
    n = _strip(lens)
    bits.put(nbit, n)
    i = 0
    while i < n:
        k = lens[i]
        i += 1
        if k <= 6:
            bits.put(3, k)
        else:
            bits.put(k - 3, (1 << (k - 3)) - 2)
        if i == special:
            while i < 6 and lens[i] == 0:
                i += 1
            bits.put(2, (i - 3) & 3)
    return lens, _codes(lens)


def _clen_symbols(lens):
    """C code lengths as (T symbol, extra bits, extra value)."""
    n, i, out = _strip(lens), 0, []
    while i < n:
        k = lens[i]
        i += 1
        if k:
            out.append((k + 2, 0, 0))
            continue
        run = 1
        while i < n and lens[i] == 0:
            i += 1
            run += 1
        if run == 19:
            out.append((0, 0, 0))
            run = 18
        if run <= 2:
            out += [(0, 0, 0)] * run
        elif run <= 18:
            out.append((1, 4, run - 3))
        else:
            out.append((2, CBIT, run - 20))
    return n, out


def lh5(data):
    bits = _Bits()
    toks = _tokens(data)
    for start in range(0, len(toks), BLOCK):
        syms = []                   # (C symbol, P symbol or -1, extra bits)
        cf, pf = [0] * NC, [0] * NP
        for t in toks[start:start + BLOCK]:
            if isinstance(t, tuple):
                c, d = t[0] + 256 - THRESHOLD, t[1] - 1
                p = d.bit_length()
                pf[p] += 1
                syms.append((c, p, d))
            else:
                c = t
                syms.append((c, -1, 0))
            cf[c] += 1

        bits.put(16, len(syms))
        one = _only(cf)
        if one is not None:
            bits.put(TBIT, 0)
            bits.put(TBIT, 0)
            bits.put(CBIT, 0)
            bits.put(CBIT, one)
            cl = cc = [0] * NC
        else:
            cl = _lengths(cf)
            cc = _codes(cl)
            n, ts = _clen_symbols(cl)
            tf = [0] * NT
            for s, _, _ in ts:
                tf[s] += 1
            tl, tc = _put_small(bits, tf, TBIT, 3)
            bits.put(CBIT, n)
            for s, nb, v in ts:
                bits.put(tl[s], tc[s])
                if nb:
                    bits.put(nb, v)
        pl, pc = _put_small(bits, pf, PBIT, -1)
        for c, p, d in syms:
            bits.put(cl[c], cc[c])
            if p >= 0:
                bits.put(pl[p], pc[p])
                if p > 1:
                    bits.put(p - 1, d & ((1 << (p - 1)) - 1))
    return bits.done()


# ------------------------------------------------------------------- archive

def _dos_time(t):
    """MS-DOS date and time, local time. 1980 is where it starts."""
    y, mo, d, h, mi, s = time.localtime(t)[:6]
    if y < 1980:
        y, mo, d, h, mi, s = 1980, 1, 1, 0, 0, 0
    return ((y - 1980) << 25) | (mo << 21) | (d << 16) | (h << 11) | (mi << 5) | (s // 2)


def _entry(arcpath, data, mtime, store):
    method, packed = b'-lh0-', data
    if not store and data:
        p = lh5(data)
        if len(p) < len(data):
            method, packed = b'-lh5-', p
    name = arcpath.replace('/', '\\').encode('latin-1')
    body = (method
            + struct.pack('<III', len(packed), len(data), _dos_time(mtime))
            + struct.pack('BBB', 0, 0, len(name))       # protection rwed, level 0
            + name
            + struct.pack('<H', _crc16(data)))
    if len(body) > 255:
        sys.exit("path too long for the archive: " + arcpath)
    return bytes([len(body), sum(body) & 0xFF]) + body + packed


def create(output_path, entries, store=False):
    """entries: list of (path in the archive, real file). Returns the total
    size of the files."""
    total, out = 0, bytearray()
    for arcpath, real in entries:
        with open(real, 'rb') as src:
            data = src.read()
        total += len(data)
        out += _entry(arcpath, data, os.path.getmtime(real), store)
    out.append(0)                   # end of archive
    with open(output_path, 'wb') as f:
        f.write(out)
    return total


if __name__ == '__main__':
    args = sys.argv[1:]
    store = '--store' in args
    args = [a for a in args if a != '--store']
    if len(args) < 2:
        sys.exit(__doc__)
    entries = []
    for arg in args[1:]:
        arc, sep, real = arg.partition(':')
        entries.append((arc, real if sep else arc))
    total = create(args[0], entries, store)
    size = os.path.getsize(args[0])
    print(f"Created {args[0]}: {len(entries)} file(s), {total:,} -> {size:,} bytes"
          + (f" ({100 * size // total}%)" if total else ""))
