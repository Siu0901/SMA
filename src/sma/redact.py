""" LLM 에 넘기기 전에 글에서 비밀값을 지운다. 이름은 남기고 값만 `***` 로 바꾼다 """

import re
from collections.abc import Iterable

MASK = "***"
KNOWN_MIN_LENGTH = 6

# 이름에 이 낱말이 들어 있으면 그 값을 비밀값으로 본다
_SENSITIVE = (
    r"(?:passw(?:or)?d|passwd|passphrase|requirepass|masterauth|pwd|secret|token|credential"
    r"|(?<=[a-z0-9_.\-])key"
    r"|(?<![a-z])auth(?:orization)?(?![a-z]))"
)
_NAME = rf"[\w.\-]*{_SENSITIVE}[\w.\-]*+"

# 이름은 낱말의 처음에서만 찾는다. 낱말 중간마다 다시 찾으면 줄바꿈 없는 긴 글에서 몇 분씩 걸린다
_START = r"(?<![\w.\-])"

_VALUE = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s"',;&{}\[\]]+)"""

# -----BEGIN PRIVATE KEY----- 부터 -----END PRIVATE KEY----- 까지 통째로
_PEM = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL
)

# postgres://user:비밀번호@host 의 비밀번호
_URL_PASSWORD = re.compile(r"(?i)(?P<head>[a-z][a-z0-9+.\-]{0,30}://[^\s:/@]*:)[^\s@/]+(?=@)")

# Authorization 헤더의 값: Bearer xxxxx, Basic xxxxx
_AUTH_SCHEME = re.compile(r"(?i)\b(?P<scheme>bearer|basic)[ \t]+[A-Za-z0-9._~+/=\-]{8,}")

# 명령줄 옵션: --password abc, --requirepass abc, redis.conf 의 `requirepass abc`
_FLAG = re.compile(
    rf"(?i)(?P<head>(?:{_START}--?{_NAME}|\brequirepass|\bmasterauth)[ \t]+)"
    rf"(?P<value>(?!-){_VALUE})"
)

# NAME=값 처럼 붙어 있으면 환경 변수일 수 있다. 비밀번호에 , 나 & 가 있어도 끝까지 지운다
_ASSIGNMENT = re.compile(
    rf"""(?i)(?P<head>["']?{_START}{_NAME}(?:(?P<env>=(?![=\s]))|["']?[ \t]*[=:](?!=)[ \t]*))"""
    rf"""(?P<value>(?(env)(?:"[^"\n]*"|'[^'\n]*'|[^\s"']+)|{_VALUE}))"""
)

_SHAPES = re.compile(
    r"\bsk-[\w\-]{20,}"  # Anthropic, OpenAI
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{30,}"  # GitHub
    r"|\bglpat-[\w\-]{20,}"  # GitLab
    r"|\bhf_[A-Za-z0-9]{30,}"  # Hugging Face
    r"|\bAKIA[0-9A-Z]{16}\b"  # AWS 액세스 키 ID
    r"|\bAIza[\w\-]{35}"  # Google API 키
    r"|\bxox[abprs]-[\w\-]{10,}"  # Slack
    r"|\b[MNO][\w\-]{22,27}\.[\w\-]{6}\.[\w\-]{27,}"  # 디스코드 봇 토큰
    r"|\beyJ[\w\-]{8,}\.eyJ[\w\-]{8,}\.[\w\-]{8,}"  # JWT
)


def redact(text: str, known: Iterable[str] = ()) -> str:
    """
    `text` 에서 비밀값을 `***` 로 바꿔 돌려준다.
    `known` 은 이미 알고 있는 비밀값이다 (이 프로그램의 토큰 등).
    모양과 상관없이 그대로 찾아 지운다.
    """
    # 긴 것부터 지운다. 짧은 값이 긴 값의 일부일 때 긴 값이 반쯤 남지 않게 한다
    for secret in sorted(set(known), key=len, reverse=True):
        if len(secret) >= KNOWN_MIN_LENGTH:
            text = text.replace(secret, MASK)

    text = _PEM.sub(MASK, text)
    text = _URL_PASSWORD.sub(lambda m: m["head"] + MASK, text)
    text = _AUTH_SCHEME.sub(lambda m: f"{m['scheme']} {MASK}", text)
    text = _FLAG.sub(_mask_value, text)
    text = _ASSIGNMENT.sub(_mask_value, text)
    return _SHAPES.sub(MASK, text)


def _mask_value(match: re.Match[str]) -> str:
    """ 이름과 구분 기호는 남기고 값만 바꾼다. 값이 따옴표로 싸여 있으면 따옴표도 남긴다 """
    value: str = match["value"]
    if value[0] in "\"'" and value[-1] == value[0]:
        if len(value) == 2:
            return match[0]  # 빈 값
        return f"{match['head']}{value[0]}{MASK}{value[0]}"
    return match["head"] + MASK
