"""Parse explicit call outcomes, SKU references, quantities and callback times."""
import re
from datetime import datetime, timedelta

YES = re.compile(r"^(?:(?:yes|yeah|yep|sure|okay|ok|correct|absolutely|go ahead)(?:[, .]+(?:please|sir|thank you|this is|this is us|that's right|go ahead|(?:i am|i'm) ready|(?:i am|i'm) available|please do|i can|have time))?[.!]*|(?:i'm|i am) (?:available|ready)(?: to (?:place an |take an )?order)?[.!]*)$")
NO = re.compile(
    r"^(?:no(?:[, ]+(?:thanks|thank you|sir|please|i don't|i do not))?|nope|skip(?: it)?|pass|"
    r"not interested|no need(?: for it)?|nothing else|that's all|"
    r"(?:no[, ]+)?i (?:do not|don't) (?:want|need) (?:it|this|that|those|any|anything|any products)"
    r"|(?:i )?(?:will not|won't) order (?:it|this))[.!]*$"
)
FINAL = re.compile(r"^(?:(?:yes|okay|ok)[, ]+)?(?:this is (?:the|my) final order|(?:it is|that's) final|final(?: order)?|confirm(?:ed| (?:it|that|the order|my order|this order))?|(?:please )?(?:place|submit) (?:it|(?:my|the|this) order)|(?:yes|correct|looks good)[, ]+(?:please )?(?:place|confirm|submit) (?:it|(?:the|my|this) order))(?:[, ]+(?:please|sir))?[.!]*$")
REFUSAL = re.compile(r"(?:prefer not|rather not|don't (?:want to|wish to) (?:share|say|answer)|won't (?:share|say|tell|answer)|will not (?:share|say|tell|answer)|not (?:sharing|telling|saying)|decline to answer|none of your business|don't know|do not know|can't tell|cannot tell)")
PACK = re.compile(r"\b(\d+(?:\.\d+)?)\s*[- ]?\s*(millilit(?:res?|ers?)|ml|lit(?:res?|ers?)|ltr|l|grams?|gm|g|kilograms?|kg)\b")
BOX = re.compile(r"\b(\d+)\s*(?:more\s+|additional\s+)?(?:box(?:es)?|cartons?|cases?)\b")
NUMBERS = {word: i for i, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
)}
TENS = {word: i * 10 for i, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2
)}


def confirms_retailer(text, name):
    """Accept direct yes answers and positive statements naming the expected outlet."""
    if YES.fullmatch(text):
        return True
    if text.rstrip().endswith("?"):
        return False
    words = re.sub(r"[^\w'\s]", " ", text).split()
    reply = " ".join(words)
    outlet = " ".join(re.sub(r"[^\w'\s]", " ", name.casefold()).split())
    if re.search(r"\b(?:no|not|wrong|isn't|don't|never)\b", reply):
        return False
    if re.fullmatch(r"(?:yes|yeah|yep) (?:it is|this is|you are|speaking|that's correct|that's right)(?: indeed)?", reply):
        return True
    if re.match(r"^yes (?:please )?(?:send|give|add|i want|i would like)\b", reply):
        return True
    return bool(re.fullmatch(
        r"(?:(?:yes|yeah|yep)(?: (?:it is|this is|you're speaking with|you are speaking with|speaking))?"
        r"|(?:it is|this is|you're speaking with|you are speaking with|speaking)) "
        r"(?:indeed )?(?:(?:a|the) )?" + re.escape(outlet) + r"(?: here| speaking)?",
        reply,
    ))


def quantities(text):
    ones = "|".join(NUMBERS)
    tens = "|".join(TENS)
    pattern = rf"\b(?:(?:{ones})(?: hundred)(?: and)?(?: (?:{tens})(?:[- ](?:{ones}))?| (?:{ones}))?|(?:{tens})(?:[- ](?:{ones}))?|{ones})\b"
    def numeric(match):
        words = match.group().replace("-", " ").split()
        total = 0
        if "hundred" in words:
            total = NUMBERS[words[0]] * 100
            words = words[2:]
        return str(total + sum(NUMBERS.get(word, TENS.get(word, 0)) for word in words))
    text = re.sub(r"\bhalf a dozen\b", "6", text)
    text = re.sub(r"\b(?:a|one) dozen\b", "12", text)
    return re.sub(pattern, numeric, text)


def size_keys(text):
    units = {"ml": (1, "v"), "l": (1000, "v"), "g": (1, "m"), "kg": (1000, "m")}
    out = set()
    for match in PACK.finditer(text):
        amount, unit = match.groups()
        if unit.startswith("milli"):
            unit = "ml"
        elif unit.startswith(("lit", "ltr")):
            unit = "l"
        elif unit.startswith("kilo"):
            unit = "kg"
        elif unit.startswith("gram") or unit == "gm":
            unit = "g"
        factor, kind = units[unit]
        out.add((float(amount) * factor, kind))
    return out


def find_skus(text, catalog, family=None):
    explicit = re.findall(r"\bp\d{3}\b", text, re.I)
    if explicit:
        return list(dict.fromkeys(s.upper() for s in explicit if s.upper() in catalog))
    sizes = size_keys(text)
    matches = []
    aliases = {"parachute coconut oil": ("parachute coconut", "coconut oil"),
               "nihar naturals coconut oil": ("nihar naturals", "nihar coconut", "coconut oil"),
               "set wet deodorant": ("deodorant", "deo"), "livon serum": ("serum",),
               "saffola peanut butter": ("peanut butter",), "saffola masala oats": ("masala oats",)}
    for sku, p in catalog.items():
        name, brand = p["name"].casefold(), p["brand"].casefold()
        if sizes and not (sizes & size_keys(p["pack"].lower())):
            continue
        variants = [name, name.removeprefix(brand + " "), *aliases.get(name, ())]
        named = [len(v.split()) for v in variants if re.search(r"\b" + re.escape(v) + r"\b", text)]
        brand_mentioned = re.search(r"\b" + re.escape(brand) + r"\b", text)
        if named:
            score = 3 + max(named) + (3 if brand_mentioned else 0)
        elif brand_mentioned:
            score = 3
            if brand == "parachute" and sizes and name == "parachute coconut oil" and "bottle" not in text:
                score += 1
        elif family and (name in family or brand in family) and sizes:
            score = 2
        else:
            continue
        matches.append((score, sku))
    if not matches:
        return []
    best = max(score for score, _ in matches)
    return [sku for score, sku in matches if score == best]


def callback_time(text, now):
    relative = re.search(r"\b(\d+)\s*-?\s*(min(?:ute)?s?|hr?s?|hours?)\b", text)
    if relative:
        count = int(relative[1])
        seconds = count * (60 if relative[2].startswith("m") else 3600)
        return now + timedelta(seconds=seconds) if 0 < seconds <= 30 * 86400 else None
    if re.search(r"\bhalf an hour\b", text):
        return now + timedelta(minutes=30)
    if re.search(r"\b(?:an|a) hour\b", text):
        return now + timedelta(hours=1)
    iso = re.search(r"\b(\d{4}-\d{2}-\d{2})[ t](\d{2}:\d{2})\b", text)
    if iso:
        try:
            candidate = datetime.fromisoformat(iso[1] + "T" + iso[2]).replace(tzinfo=now.tzinfo)
            return candidate if candidate > now else None
        except ValueError:
            return None
    m = re.search(r"\b(\d{1,2})(?::([0-5]\d))?\s*(a\.?m\.?|p\.?m\.?)\b", text)
    if m:
        hours = int(m[1])
        if not 1 <= hours <= 12:
            return None
        hours = hours % 12 + (12 if m[3].startswith("p") else 0)
    else:
        m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
        if not m:
            return None
        hours = int(m[1])
    candidate = now.replace(hour=hours, minute=int(m[2] or 0), second=0, microsecond=0)
    if "tomorrow" in text or ("today" not in text and candidate <= now):
        candidate += timedelta(days=1)
    return candidate if candidate > now else None


def amount(text, pack_is_reference=True):
    candidate = re.sub(r"\bp\d{3}\b", "", text)
    if pack_is_reference:
        candidate = PACK.sub("", candidate)
    if re.search(r"\b(?:about|around|roughly|maybe|approximately|between)\s+\d", candidate):
        return None
    if re.search(r"(?:^|\s)[-−]\s*\d|\b(?:negative|minus)\b|\d+\.\d+|\d+\s*/\s*\d+", candidate):
        return None
    candidate = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", candidate)
    numbers = re.findall(r"\b\d+\b", candidate)
    return int(numbers[0]) if len(numbers) == 1 else None


def bulk_options(text, catalog):
    """Return pack counts for a total weight or volume expressed by the retailer."""
    measures = list(PACK.finditer(text))
    if len(measures) != 1 or amount(text) is not None:
        return None
    measure = measures[0]
    if re.match(r"\s+(?:packs?|bottles?|bottle size|variants?)\b", text[measure.end():]):
        return None
    if not re.search(r"\b(?:litres?|liters?|kg|kilograms?)\b", measure.group()) and "total" not in text:
        return None
    if re.search(r"[-−]\s*$", text[:measure.start()]):
        return None
    if not (sizes := size_keys(measure.group())):
        return None
    total, kind = next(iter(sizes))
    options = {}
    for sku, product in catalog.items():
        pack = size_keys(product["pack"].lower())
        if not pack:
            continue
        size, pack_kind = next(iter(pack))
        if kind == pack_kind and total > 0 and size > 0 and (total / size).is_integer():
            options[sku] = int(total / size)
    return measure.group(), options
