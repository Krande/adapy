"""Moved to :mod:`ada.api.member_dict` (model code, used without the viewer's server package).

Kept so ``ada.comms.msg_handling.member_dict`` still resolves: it is the same module object.
"""

import sys

from ada.api import member_dict as _member_dict

sys.modules[__name__] = _member_dict
