"""
Find figures in an answer that appear nowhere in the data the model was given,
which usually means it did mental arithmetic or made them up.

A safety net only: it cannot tell that a real number was attached to the wrong
thing, and it ignores small plain counts and years.
"""
import re

_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CLAIM = re.compile(
    r"(?P<approx>(?:~|≈|\babout\b|\baround\b|\broughly\b|\bapproximately\b|\bnearly\b|\balmost\b)\s*)?"
    r"(?P<money>[$₹]\s?)?"
    rf"(?<![\w.,])(?P<number>{_NUMBER})"
    r"(?P<suffix>[KkMmB](?![A-Za-z])|\s?(?:thousand|million|billion)\b)?"
    r"(?P<percent>\s?%)?",
    re.IGNORECASE,
)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}


def _values(text):
    return [float(n.replace(",", "")) for n in re.findall(_NUMBER, text)]


def unverified_numbers(answer, sources):
    """The figures quoted in `answer` that do not match any number in `sources`."""
    known = _values(sources)
    missing = []
    for claim in _CLAIM.finditer(str(answer)):
        number = claim["number"]
        value = float(number.replace(",", ""))
        decimals = len(number.split(".")[1]) if "." in number else 0
        suffix = (claim["suffix"] or "").strip().lower()
        if len(suffix) == 1 and not claim["money"]:
            suffix = ""  # "1M" and "3M" are periods, not millions
        scale = _SCALE.get(suffix, 1)
        plain = not (claim["money"] or claim["percent"] or suffix or decimals)
        if plain and (value < 1000 or ("," not in number and 1900 <= value <= 2100)):
            continue

        # Rounding in the last digit shown is fine; "about" allows 1%.
        tolerance = 0.5 * 10 ** -decimals * scale + 1e-9
        target = value * scale
        if claim["approx"]:
            tolerance = max(tolerance, target * 0.01)
        candidates = known
        if claim["percent"]:
            candidates = known + [k * 100 for k in known]  # 0.02 in the data is 2%
        if not any(abs(k - target) <= tolerance for k in candidates):
            quoted = claim.group(0)[len(claim["approx"] or ""):].strip()
            if quoted not in missing:
                missing.append(quoted)
    return missing
