"""Experimental, reversible multi-graph Wilds JXG files. No Blender dependency.

The game reads a byte count at 0x26, contiguous 56-byte headers, file-relative
tables, and local node indices. Its runtime discards the editor tail. No stock
multi-graph tail sample is known, so split() accepts only our canonical packing.
All constituent single-graph files must share file metadata including hash20.
"""
import struct

import jxg_format as fmt

HEAD, GRAPH, TAIL = 48, 56, 32
BODY = HEAD + GRAPH


def _offset(data, start, size=8, delta=0):
    """Move a non-null, file-relative pointer, without touching relative blob contents."""
    value = int.from_bytes(data[start:start+size], 'little')
    if value:
        value += delta
        if not 0 < value < 1 << (8*size):
            raise ValueError('JXG subgraph offset out of range')
        data[start:start+size] = value.to_bytes(size, 'little')
    return value


def _move(data, header, delta):
    for off in (16, 24):
        _offset(data, header+off, delta=delta)
    table = _offset(data, header+32, delta=delta)
    n = sum(struct.unpack_from('<HH', data, header+46))
    if table < BODY or table + GRAPH*n > len(data):
        raise ValueError('Invalid JXG subgraph node array')
    for i in range(n):
        record = table + i*GRAPH
        if any(data[record+20:record+28]):
            raise ValueError('Unknown node words cannot safely be moved')
        for off in (8, 12, 16, 28, 32):
            _offset(data, record+off, 4, delta)
    return n


def _editor(data, header, n, delta):
    entries = _offset(data, header+16, delta=delta)
    if entries < header + TAIL or entries + n*TAIL > len(data):
        raise ValueError('Invalid JXG editor block')
    for i in range(n):
        _offset(data, entries+i*TAIL+16, delta=delta)


def _align(data, residue=0):
    data.extend(bytes((residue-len(data)) & 15))


def pack(files):
    """Combine canonical single-graph bytes. No graph dictionary, ID, entry mode or link is edited."""
    parts = [bytes(d) for d in files]
    if not 1 <= len(parts) <= 255:
        raise ValueError('Expected one to 255 JXG graphs')
    prefix = parts[0][:24]
    metadata = parts[0][32:HEAD]
    for d in parts:
        if len(d) < BODY or d[:8] != b'\x06\0\0\0jexg' or d[38] != 1:
            raise ValueError('Expected a single v6 JXG per input')
        if d[:24] != prefix or d[32:HEAD] != metadata:
            raise ValueError('Per-file metadata differs. Set hash20 explicitly on the new graph.')
        if fmt.write(fmt.read(d)) != d:
            raise ValueError('Only canonical single-graph JXGs can be combined')
    if len(parts) == 1:
        return parts[0]
    result = bytearray(parts[0][:HEAD] + b''.join(d[HEAD:BODY] for d in parts))
    result[38] = len(parts)
    editor = []
    for i, d in enumerate(parts):
        tail, = struct.unpack_from('<Q', d, 24)
        # Preserve alignment of all regions of a single-file payload (first root at 0x68).
        _align(result, BODY % 16)
        shift = len(result)-BODY
        result.extend(d[BODY:tail])
        n = _move(result, HEAD+i*GRAPH, shift)
        editor.append((tail, n))
    tail = len(result)
    struct.pack_into('<Q', result, 24, tail)
    for d, (old, _) in zip(parts, editor):
        result.extend(d[old:old+TAIL])
    for i, (d, (old, n)) in enumerate(zip(parts, editor)):
        _align(result)
        delta = len(result) - old - TAIL
        result.extend(d[old+TAIL:])
        _editor(result, tail + i*TAIL, n, delta)
    return bytes(result)


def split(data):
    """Recover the individual JXGs. A noncanonical multi-graph layout fails without editing it."""
    d = bytes(data)
    if len(d) < HEAD or d[:8] != b'\x06\0\0\0jexg' or not d[38]:
        raise ValueError('Expected a nonempty v6 JXG')
    count = d[38]
    if count == 1:
        pack([d])
        return [d]
    head, tail = struct.unpack_from('<QQ', d, 16)
    if head != HEAD or tail < HEAD + GRAPH*count or tail+TAIL*count > len(d):
        raise ValueError('Invalid multi-graph header')
    starts = [struct.unpack_from('<Q', d, HEAD+GRAPH*i+16)[0] for i in range(count)]
    pieces = []
    for i, first in enumerate(starts):
        h, e = HEAD+GRAPH*i, tail+TAIL*i
        end = (starts[i+1] & ~15) if i+1 < count else tail
        if not HEAD + GRAPH*count <= first <= end <= tail:
            raise ValueError('Invalid subgraph body')
        out = bytearray(d[:HEAD] + d[h:h+GRAPH] + d[first:end])
        out[38] = 1
        n = _move(out, HEAD, BODY-first)
        old, = struct.unpack_from('<Q', d, e+16)
        last = old+n*TAIL
        if not tail + TAIL*count <= old <= last <= len(d):
            raise ValueError('Missing editor node array')
        for j in range(n):
            pos, slots = struct.unpack_from('<QQ', d, old+j*TAIL+16)
            if not old+n*TAIL <= pos <= pos+2*slots <= len(d):
                raise ValueError('Invalid editor output array')
            last = max(last, pos+2*slots)
        new = len(out)
        struct.pack_into('<Q', out, 24, new)
        out.extend(d[e:e+TAIL]+d[old:last])
        _editor(out, new, n, new+TAIL-old)
        pieces.append(bytes(out))
    if pack(pieces) != d:
        raise ValueError('Unknown multi-graph layout. Refusing a lossy conversion.')
    return pieces
