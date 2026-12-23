
import os as _os

if _os.environ.get("ERP_OFFLINE") == "1":
    from . import offline as _offline
    _offline.sperren()
