import hashlib
import json
from typing import Any


def hash_request(request: dict[str, Any]) -> str:
    """What a request asked for, to compare with one sent again under the same key."""
    return hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
