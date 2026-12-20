"""Attach a Wilds v6 graph without reserializing a JCNS v102 constraint table."""
import struct

from jcns_parser import header_field_offset, read_header


def add_graph(blob, path, *, first=False):
    """Return a new bytes object with section 5 first or last. Never replace a graph.

    The existing section table is left in the file, unreferenced. The other data
    keeps its exact offsets and values. Path is engine-relative, without the .6.
    """
    if (not isinstance(path, str) or not path.lower().endswith('.jntexprgraph')
            or path.lower().startswith('natives/') or any(ord(c) < 32 or c in '\\:' for c in path)
            or any(part in ('', '.', '..') for part in path.split('/'))
            or path.split('/')[-1].lower() == '.jntexprgraph'):
        raise ValueError('Expected an engine-relative path ending in .jntexprgraph')
    if len(blob) < 0xf0 or blob[:8] != b'f\0\0\0jcns':
        raise ValueError('Expected a Wilds v102 JCNS')
    tags, table, n = struct.unpack_from('<Q8xQI', blob, 16)
    if (n != 1 or not (48 <= tags < len(blob) and 48 <= table <= len(blob)-8)
            or blob[tags] != 15 or struct.unpack_from('<Q', blob, table)[0] != 80):
        raise ValueError('Expected a single Wilds v102 constraint body')
    hdr = read_header(blob)
    count, old = hdr['SectionCount'], hdr['SectionTableEntry']
    if hdr['JointExprGraphInfoEntry']:
        raise ValueError('JCNS already contains a graph reference')
    if count > 5 or (count and not hdr['HeaderEnd'] <= old <= len(blob)-4*count):
        raise ValueError('Invalid JCNS section table')
    ids = struct.unpack_from('<%dI' % count, blob, old) if count else ()
    if len(set(ids)) != count or any(i > 4 for i in ids):
        raise ValueError('Unknown, duplicate or existing graph section')
    order = (5,) + ids if first else ids + (5,)
    out = bytearray(blob)
    out.extend(bytes(-len(out) % 16))
    section_table = len(out)
    out.extend(struct.pack('<%dI' % (count+1), *order))
    out.extend(bytes(-len(out) % 8))
    ref = len(out)
    out.extend(struct.pack('<Q', ref+8))
    out.extend(path.encode('utf-16le') + b'\0\0')
    out.extend(bytes(-len(out) % 8))
    struct.pack_into('<Q', out, header_field_offset(hdr, 'SectionTableEntry'), section_table)
    struct.pack_into('<Q', out, header_field_offset(hdr, 'JointExprGraphInfoEntry'), ref)
    struct.pack_into('<B', out, header_field_offset(hdr, 'SectionCount'), count+1)
    return bytes(out)
