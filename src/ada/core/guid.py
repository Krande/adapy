# IfcOpenShell - IFC toolkit and geometry engine
# Copyright (C) 2021 Thomas Krijnen <thomas@aecgeeks.com>
#
# This file is part of IfcOpenShell.
#
# IfcOpenShell is free software: you can redistribute it and/or modify
# it under the terms of the GNU Lesser General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# IfcOpenShell is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Lesser General Public License for more details.
#
# You should have received a copy of the GNU Lesser General Public License
# along with IfcOpenShell.  If not, see <http://www.gnu.org/licenses/>.

"""Reads and writes encoded GlobalIds"""

from __future__ import absolute_import, annotations, division, print_function

import base64
import hashlib
import string
import uuid
from functools import reduce

chars = string.digits + string.ascii_uppercase + string.ascii_lowercase + "_$"

# base64 packs bits as a GlobalId does, in 6-bit digits from the top, but with other characters.
_base64_to_guid_chars = bytes.maketrans(
    (string.ascii_uppercase + string.ascii_lowercase + string.digits + "+/").encode(), chars.encode()
)


def compress(g):
    """The 22-character GlobalId of a GUID given as 32 hexadecimal digits"""
    data = bytes.fromhex(g)
    if len(data) != 16:
        raise ValueError(f"expected 32 hexadecimal digits, got {g!r}")
    # Two zero bytes in front make 18 bytes, i.e. 24 digits without padding. The first two digits are always zero.
    return base64.b64encode(b"\0\0" + data).translate(_base64_to_guid_chars)[2:].decode()


def expand(g):
    def b64(v):
        return reduce(lambda a, b: a * 64 + b, map(lambda c: chars.index(c), v))

    bs = [b64(g[0:2])]
    for i in range(5):
        d = b64(g[2 + 4 * i : 6 + 4 * i])
        bs += [(d >> (8 * (2 - j))) % 256 for j in range(3)]
    return "".join(["%02x" % b for b in bs])


def split(g):
    return "{%s-%s-%s-%s-%s}" % (g[:8], g[8:12], g[12:16], g[16:20], g[20:])


def new():
    return compress(uuid.uuid4().hex)


def get_guid(name=None):
    """A random GUID, or the GUID that always belongs to `name` (str or bytes) if one is given"""
    if name is None:
        return new()
    if not isinstance(name, bytes):
        name = name.encode()
    return compress(hashlib.md5(name, usedforsecurity=False).hexdigest())


def create_guid(name=None):
    """Creates a guid from a random name or bytes or generates a random guid"""
    return get_guid(name)
