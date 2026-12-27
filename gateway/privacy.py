"""Replaces private details with [PHONE], [EMAIL], [AADHAAR] and [PAN]."""

import json
import re

from gateway.number_words import ONE_DIGIT, REPEATS, TENS_DIGIT, TWO_DIGITS

# Changing these would break a tool chat, a Gemini signature or a picture.
KEEP = {"role", "type", "id", "tool_call_id", "extra_content", "image_url", "input_audio", "file"}


def _any_of(words) -> str:
    # Longer words come first, so "chhah" is not read as "chh" and a rest.
    return "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))


# \w does not include Hindi vowel signs, so the whole Hindi range is added.
_LETTER = r"[^\W\d_]|[\u0900-\u0965\u0970-\u097f]"
_NUMBER = (
    rf"(?P<repeat>{_any_of(REPEATS)})\s+(?:(?P<digit>\d)(?!\d)|(?P<again>{_any_of(ONE_DIGIT)}))"
    rf"|(?P<tens>{_any_of(TENS_DIGIT)})(?:[\s-]+(?P<unit>{_any_of(ONE_DIGIT)}))?"
    rf"|(?P<two>{_any_of(TWO_DIGITS)})"
    rf"|(?P<one>{_any_of(ONE_DIGIT)})"
)
# A line break inside JSON text is written as \n, and its "n" is not part of the next word.
# The first check, for a possible first letter, only saves time.
_FIRST = "".join(sorted({w[0] for w in (*ONE_DIGIT, *TWO_DIGITS, *TENS_DIGIT, *REPEATS)}))
_WORD = re.compile(
    rf"(?=[{_FIRST}])(?:(?<!{_LETTER.replace('|', ')(?<!')})|(?<=\\[nrt]))(?:{_NUMBER})(?!{_LETTER})", re.I
)
_GAP = re.compile(r"[\s,.\-]+")
_ESCAPED_HINDI = re.compile(r"(?<!\\)\\u(09[0-9a-fA-F]{2})")

# What may stand between two digits of one number.
_S = r"[ \t.\-()/\u00a0\u200b-\u200d\u2010-\u2015]{0,3}"
_START, _END = r"(?<![\d+])", r"(?!\d)"

EMAIL = re.compile(r"(?<![\w.%+-])[\w.%+-]{1,64}@(?:[\w-]{1,63}\.){1,8}[^\W\d_]{2,24}")
PAN = re.compile(
    rf"(?<![A-Za-z0-9])([A-Z](?:{_S}[A-Z]){{4}}){_S}(\d(?:{_S}\d){{3}}){_S}([A-Z])(?![A-Za-z0-9])",
    re.I,
)
AADHAAR_GROUPS = re.compile(rf"{_START}\d{{4}}([ .-]{{1,3}})\d{{4}}\1\d{{4}}{_END}")
TWELVE = re.compile(rf"{_START}\d(?:{_S}\d){{11}}{_END}")
PHONE_PLUS = re.compile(rf"\+{_S}(?:91(?:{_S}\d){{10}}|(?!91)\d(?:{_S}\d){{7,14}}){_END}")
PHONE = re.compile(rf"(?<!\d)(?:(?:00)?91{_S}0?{_S}|0{_S})?[6-9](?:{_S}\d){{9}}{_END}")
# A landline has 11 digits, and the first is 0.
LANDLINE = re.compile(
    rf"{_START}(?=(?:{_S}\d){{11}}{_END})\(?0\d{{2,4}}\)?[ -]?\d{{3,4}}[ -]?\d{{3,4}}{_END}"
)

_ID_WORD = (
    r"(?:order|ord|invoice|inv|txn|transaction|awb|utr|ऑर्डर|आर्डर"
    r"|(?:refund|booking|ticket|tracking|payment|reference|ref)[ _-]?(?:id|no|number))"
)
_ID_BEFORE = re.compile(
    rf"(?<![^\W_]){_ID_WORD}[ _-]?(?:id|no|num|number|नंबर|आईडी)?"
    r"[ \t#:=_.\-\"'\\]{0,8}(?:(?:is|hai|है)[ \t:]{1,3})?$",
    re.I,
)
_PRICE_BEFORE = re.compile(r"(?:₹|\$|(?<![^\W_])(?:rs|inr|usd)\.?)\s{0,3}$", re.I)
_PRICE_AFTER = re.compile(r"\s{0,3}(?:rupees|rupaye|rupay|rs\b|inr\b|रुपये|रुपए|/-)", re.I)
_COUNTING = re.compile(r"(?<!\d)9\D+10\D+11(?!\d)")
_DECIMAL = re.compile(r"\d{1,3}\.\d+")
_NOT_PRIVATE = re.compile(
    r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"  # UUID
    r"|(?<!\d)(?:19|20)\d\d[-/.](?:0?\d|1[0-2])[-/.](?:[0-2]?\d|3[01])(?!\d)"  # dates
    r"|(?<!\d)(?:[0-2]?\d|3[01])[-/.](?:0?\d|1[0-2])[-/.](?:19|20)\d\d(?!\d)",
    re.I,
)


class _Plain:
    """The text with every digit as 0-9, and where each letter was in the original."""

    def __init__(self, original: str):
        self.text, self.starts, self.ends, self.from_word = "", [], [], set()
        parts, done, last_word = [], 0, None
        for match in _WORD.finditer(original):
            gap = original[done : match.start()]
            if last_word is not None and _GAP.fullmatch(gap):
                parts.append(self._add(" ", done, match.start()))
            else:
                parts.append(self._copy(gap, done))
            digits = _read(match)
            self.from_word.update(range(len(self.starts), len(self.starts) + len(digits)))
            parts.append(self._add(digits, *match.span()))
            done = last_word = match.end()
        parts.append(self._copy(original[done:], done))
        self.text = "".join(parts)

    def _copy(self, text: str, at: int) -> str:
        self.starts.extend(range(at, at + len(text)))
        self.ends.extend(range(at + 1, at + len(text) + 1))
        if text.isascii():
            return text
        return "".join(str(int(c)) if c.isdecimal() else c for c in text)

    def _add(self, text: str, start: int, end: int) -> str:
        self.starts.extend([start] * len(text))
        self.ends.extend([end] * len(text))
        return text


def _read(match: re.Match) -> str:
    found = {name: value.lower() for name, value in match.groupdict().items() if value}
    if "repeat" in found:
        digit = str(int(found["digit"])) if "digit" in found else ONE_DIGIT[found["again"]]
        return digit * REPEATS[found["repeat"]]
    if "tens" in found:
        return TENS_DIGIT[found["tens"]] + ONE_DIGIT.get(found.get("unit"), "0")
    return TWO_DIGITS[found["two"]] if "two" in found else ONE_DIGIT[found["one"]]


def _is_pan(match: re.Match, plain: _Plain) -> bool:
    letters = match[1]
    if letters.lower() == "order":
        return False
    together = match[0].isalnum()
    one_by_one = not re.search(r"[A-Za-z]{2}", letters)
    spoken = any(i in plain.from_word for i in range(*match.span(2)))
    return together or one_by_one or spoken or (letters + match[3]).isupper()


def _is_number_only(match: re.Match, plain: _Plain, before: str, may_be_id: bool = True) -> bool:
    """True for an order ID, a price, a date or a list, which are not private."""
    start, end = match.span()
    found = match[0]
    for other in _NOT_PRIVATE.finditer(plain.text, max(0, start - 40), end + 40):
        if other.start() < end and start < other.end():
            return True
    if _COUNTING.search(found) or _DECIMAL.fullmatch(found):
        return True
    if found.isdigit():
        # Other digits in the same word mean a longer code, not a phone number.
        left = re.search(r"[A-Za-z0-9]*$", plain.text[max(0, start - 40) : start])[0]
        right = re.match(r"[A-Za-z0-9]*", plain.text[end : end + 40])[0]
        if re.search(r"\d", left + right):
            return True
    earlier = before + plain.text[max(0, start - 60) : start]
    return bool(
        (may_be_id and _ID_BEFORE.search(earlier))
        or _PRICE_BEFORE.search(earlier)
        or _PRICE_AFTER.match(plain.text, end)
    )


def _find(text: str, before: str) -> list[tuple[int, int, str]]:
    """Returns the start, end and label of each private detail."""
    plain = _Plain(text)
    found = []
    taken = bytearray(len(text))

    def add(start, end, label):
        if not any(taken[start:end]):
            taken[start:end] = b"\1" * (end - start)
            found.append((start, end, label))

    def add_plain(match, label):
        add(plain.starts[match.start()], plain.ends[match.end() - 1], label)

    if "@" in text:
        for m in EMAIL.finditer(text):
            add(*m.span(), "[EMAIL]")
    if len(re.findall(r"\d", plain.text)) < 4:
        return found
    for m in PAN.finditer(plain.text):
        if _is_pan(m, plain):
            add_plain(m, "[PAN]")
    for m in PHONE_PLUS.finditer(plain.text):
        add_plain(m, "[PHONE]")
    for m in AADHAAR_GROUPS.finditer(plain.text):
        if not _is_number_only(m, plain, before):
            add_plain(m, "[AADHAAR]")
    for m in TWELVE.finditer(plain.text):
        one_by_one = not re.search(r"\d\d", m[0])
        spoken = any(i in plain.from_word for i in range(*m.span()))
        if (one_by_one or spoken) and not _is_number_only(m, plain, before):
            digits = re.sub(r"\D", "", m[0])
            add_plain(m, "[PHONE]" if re.match("91[6-9]", digits) else "[AADHAAR]")
    for m in PHONE.finditer(plain.text):
        # "order 9876543210" may be a mobile number, so a word before it does not make it an ID.
        if not _is_number_only(m, plain, before, may_be_id=False):
            add_plain(m, "[PHONE]")
    for m in LANDLINE.finditer(plain.text):
        if not _is_number_only(m, plain, before):
            add_plain(m, "[PHONE]")
    for m in TWELVE.finditer(plain.text):
        if m[0].isdigit() and not _is_number_only(m, plain, before):
            add_plain(m, "[AADHAAR]")
    return found


def hide(text: str, before: str = "") -> tuple[str, int]:
    """Returns the text without private details, and how many were hidden.

    "before" is the name of the field that holds the text, such as "order_id".
    """
    readable = _ESCAPED_HINDI.sub(lambda m: chr(int(m[1], 16)), text)
    found = _find(readable, before)
    if not found:
        return text, 0
    parts, done = [], 0
    for start, end, label in sorted(found):
        parts += [readable[done:start], label]
        done = end
    return "".join(parts) + readable[done:], len(found)


def _hide_data(value, name: str = ""):
    if isinstance(value, str):
        if name == "arguments":
            return _hide_arguments(value)
        return hide(value, f"{name}: ")
    if isinstance(value, int) and not isinstance(value, bool):
        text, count = hide(str(value), f"{name}: ")
        return (text, count) if count else (value, 0)
    if isinstance(value, list):
        results = [_hide_data(item, name) for item in value]
        return [item for item, _ in results], sum(count for _, count in results)
    if isinstance(value, dict):
        result, total = {}, 0
        for key, item in value.items():
            if key not in KEEP:
                item, count = _hide_data(item, key)
                total += count
            result[key] = item
        return result, total
    return value, 0


def _hide_arguments(text: str) -> tuple[str, int]:
    """Tool arguments are JSON inside a text, and must still be valid JSON afterwards."""
    try:
        data = json.loads(text)
    except ValueError:
        return hide(text)
    data, count = _hide_json(data)
    return (json.dumps(data, ensure_ascii=False), count) if count else (text, 0)


def _hide_json(value, name: str = ""):
    """Like _hide_data, but every field is searched, because a tool may use any name."""
    if isinstance(value, dict):
        result, total = {}, 0
        for key, item in value.items():
            new_key, in_key = hide(key)
            item, in_item = _hide_json(item, key)
            result[new_key] = item
            total += in_key + in_item
        return result, total
    if isinstance(value, list):
        results = [_hide_json(item, name) for item in value]
        return [item for item, _ in results], sum(count for _, count in results)
    if isinstance(value, str):
        return hide(value, f"{name}: ")
    return _hide_data(value, name)


def hide_request(request: dict) -> tuple[dict, int]:
    """Hides private details in all messages, and in the fields that describe the customer."""
    hidden, total = dict(request), 0
    for name in ("messages", "user", "metadata"):
        if name in request:
            search = _hide_data if name == "messages" else _hide_json
            hidden[name], count = search(request[name], name)
            total += count
    return hidden, total
