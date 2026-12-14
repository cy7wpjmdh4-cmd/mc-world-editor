# -*- coding: utf-8 -*-
"""纯 Python Snappy 解压 (raw 格式, 无 frame 头)"""

def decompress(data):
    n = 0; shift = 0; p = 0
    while True:
        b = data[p]; p += 1
        n |= (b & 0x7f) << shift
        if not (b & 0x80): break
        shift += 7
    out = bytearray()
    L = len(data)
    while p < L:
        tag = data[p]; p += 1
        t = tag & 3
        if t == 0:                                  # literal
            ln = tag >> 2
            if ln < 60:
                ln += 1
            else:
                extra = ln - 59
                ln = int.from_bytes(data[p:p+extra], "little") + 1
                p += extra
            out += data[p:p+ln]; p += ln
        else:
            if t == 1:
                ln = ((tag >> 2) & 0x7) + 4
                off = ((tag >> 5) << 8) | data[p]; p += 1
            elif t == 2:
                ln = (tag >> 2) + 1
                off = int.from_bytes(data[p:p+2], "little"); p += 2
            else:
                ln = (tag >> 2) + 1
                off = int.from_bytes(data[p:p+4], "little"); p += 4
            start = len(out) - off
            if start < 0:
                raise ValueError("bad offset")
            for i in range(ln):
                out.append(out[start + i])
    return bytes(out)
