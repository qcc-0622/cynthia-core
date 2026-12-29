"""High-confidence credential markers for optional processing, not a general DLP filter."""

import re
import unicodedata

_SECRET = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|\bBearer\s+\S+"
    r"|(?:sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{16,}"
    r"|(?:密码|口令|验证码|密钥|password|passcode|api[_ -]?key|access[_ -]?token|secret)"
    r"""['"]?\s*(?:[:=]|是|为)\s*\S+""",
    re.IGNORECASE,
)


def sensitive(text: str) -> bool:
    return bool(_SECRET.search(unicodedata.normalize("NFKC", text)))
