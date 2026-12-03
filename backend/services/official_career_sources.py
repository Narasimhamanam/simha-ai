"""Explicit, bounded adapters for public Indian employer application pages."""

import asyncio
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

import httpx

EXTRA_CAREER_PAGES = (
    ("Segura Invendors", "https://www.segurainvendors.com/careers.html"),
    ("Advaitecs", "https://www.advaitecs.com/careers"),
    ("Techril", "https://techril.com/careers"),
    ("GY Software Solutions", "https://www.gysoftwaresolutions.com/careers"),
    ("LivingAI Solutions", "https://livingai.in/careers/"),
    ("Clobrix", "https://clobrix.com/careers"),
    ("Tekksol Global", "https://www.tekksolglobal.com/careers.php"),
    ("ESOTAS", "https://esotas.com/index.php/careers/"),
)
_MAX_BYTES = 600_000
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_IGNORED = frozenset(("script", "style", "svg", "noscript", "template"))
_EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PAY = re.compile(r"(?:₹|INR\s*|Rs\.?\s*)[\d,.]+L?(?:\s*[-–]\s*(?:₹|INR\s*|Rs\.?\s*)?[\d,.]+L?)?\s*(?:LPA|/\s*(?:month|mo|year|yr)|per month|per year)\b", re.I)


@dataclass
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    parts: list = field(default_factory=list)

    def has_class(self, label):
        return any(token == label or token.startswith(label + "__")
                   for token in (self.attrs.get("class") or "").split())

    def nodes(self):
        pending = [self]
        while pending:
            node = pending.pop()
            yield node
            pending.extend(part for part in reversed(node.parts) if isinstance(part, _Node))

    def text(self):
        strings = []
        pending = [self]
        while pending:
            part = pending.pop()
            if isinstance(part, str):
                strings.append(part)
            else:
                pending.extend(reversed(part.parts))
        return " ".join(" ".join(strings).split())


class _Document(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("document")
        self.stack = [self.root]
        self.skip = None

    def handle_starttag(self, tag, attrs):
        if self.skip:
            if self.skip[0] == tag:
                self.skip = (tag, self.skip[1] + 1)
            return
        if tag in _IGNORED:
            self.skip = (tag, 1)
            return
        attrs = dict(attrs)
        if "hidden" in attrs or attrs.get("aria-hidden") == "true":
            if tag not in _VOID:
                self.skip = (tag, 1)
            return
        node = _Node(tag, attrs)
        self.stack[-1].parts.append(node)
        if tag not in _VOID:
            if len(self.stack) >= 160:
                raise ValueError("Career page nesting limit exceeded")
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[0] == tag:
                self.skip = (tag, self.skip[1] - 1) if self.skip[1] > 1 else None
            return
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.stack[-1].parts.append(data)


def _first(node, *, tag=None, cls=None, id_=None, text=None):
    return next((child for child in node.nodes() if (
        (not tag or child.tag == tag)
        and (not cls or child.has_class(cls))
        and (not id_ or child.attrs.get("id") == id_)
        and (not text or child.text().casefold() == text.casefold())
    )), None)


def _value(node):
    return node.text() if node else ""


def _email(value, url):
    address = value.strip().lower()
    host = urlsplit(url).hostname.removeprefix("www.")
    if _EMAIL.fullmatch(address) and address.split("@")[1] == host:
        local = address.split("@")[0]
        if not re.search(r"support|privacy|accommodat|abuse|no.?reply|security", local):
            return address
    return ""


def _role_mail(card, title, url):
    addresses = set()
    for node in card.nodes():
        href = node.attrs.get("href") or ""
        if node.tag != "a" or node.text().casefold() not in ("apply now", "apply"):
            continue
        if not href.lower().startswith("mailto:"):
            continue
        address, _, query = href[7:].partition("?")
        subject = parse_qs(query).get("subject", [""])[0]
        if " ".join(subject.casefold().split()) == "application for " + " ".join(title.casefold().split()):
            if email := _email(address, url):
                addresses.add(email)
    return next(iter(addresses)) if len(addresses) == 1 else ""


def _row(name, url, title, location, email="", skills="", pay=""):
    title = title.strip()[:240]
    location = location.strip()[:240]
    if not title or not location:
        return None
    domain = (urlsplit(url).hostname or "").removeprefix("www.")
    row = dict(name=name, domain=domain, title=title, location=location, url=url,
               provenanceUrl=url, source="Official careers", contact=None)
    if email:
        row["contact"] = dict(email=email, name="", source=url, includeRoleInSubject=True)
    if skills:
        row["skillsText"] = _EMAIL.sub("", skills)[:4000].strip()
    if pay:
        row.update(compensation=pay[:160], compensationSource=url)
    return row


def _segura(root, name, base):
    section = _first(root, id_="open-positions")
    if not section:
        return
    url = base + "#open-positions"
    for card in section.nodes():
        if not card.has_class("job-card"):
            continue
        title = _value(_first(card, cls="job-title"))
        location = pay = ""
        for node in card.nodes():
            if not node.has_class("job-meta-item"):
                continue
            if _first(node, cls="bi-geo-alt"):
                location = node.text()
            elif _first(node, cls="bi-currency-rupee") and _PAY.fullmatch(node.text()):
                pay = node.text()
        skills = " ".join((_value(_first(card, tag="p")), _value(_first(card, cls="job-tags")))).strip()
        yield _row(name, url, title, location, _role_mail(card, title, url), skills, pay)


def _techril(root, name, base):
    section = _first(root, id_="open-positions")
    if not section:
        return
    url = base + "#open-positions"
    for card in section.nodes():
        if not card.has_class("card") or not _first(card, tag="h3"):
            continue
        title = _value(_first(card, tag="h3"))
        details = [node.text() for node in card.nodes() if node.tag == "span" and node.has_class("inline-flex")]
        # Employer's row metadata is ordered Department, Location, Experience.
        if len(details) == 3:
            yield _row(name, url, title, details[1], _role_mail(card, title, url))


def _advaitecs(root, name, base):
    section = _first(root, cls="careers_openingsSection")
    if not section:
        return
    apply = _first(root, tag="section", id_="apply")
    address = ""
    if apply and re.search(r"send your (?:updated )?r[eé]sum[eé].{0,120}position .{0,90}subject line", apply.text(), re.I):
        emails = {_email((node.attrs.get("href") or "")[7:].split("?", 1)[0], base)
                  for node in apply.nodes() if node.tag == "a" and
                  (node.attrs.get("href") or "").lower().startswith("mailto:")}
        emails.discard("")
        if len(emails) == 1:
            address = next(iter(emails))
    for card in section.nodes():
        if not card.has_class("careers_openingCard"):
            continue
        title = _value(_first(card, cls="careers_openingTitle"))
        meta = _first(card, cls="careers_jobMetaList")
        location = _value(_first(meta, cls="careers_jobMetaItem")) if meta else ""
        skills = " ".join(node.text() for node in card.nodes() if node.has_class("careers_jobCheckList"))
        yield _row(name, base, title, location, address, skills)


def _gy(root, name, base):
    for section in root.nodes():
        if section.tag != "section" or not _first(section, tag="h2", text="Current Open Roles"):
            continue
        for node in section.nodes():
            # The openings use one heading and a Stack label per card.
            if node.tag != "div" or not (node.has_class("rounded-2xl") and node.has_class("p-6")):
                continue
            title = _value(_first(node, tag="h3"))
            location = _value(_first(node, tag="span", cls="items-center"))
            stack = next((el.text() for el in node.nodes() if el.tag == "div" and el.text().startswith("Stack:")), "")
            yield _row(name, base, title, location, _role_mail(node, title, base), stack)


def _esotas(root, name, base):
    for node in root.nodes():
        if not node.has_class("elementor-widget-text-editor"):
            continue
        text = node.text()
        title = next((el.text() for el in node.nodes() if el.tag == "h5" and
                      re.fullmatch(r"1\. Software Engineer Research\s*[–—-]\s*Internship", el.text(), re.I)), "")
        if not title:
            continue
        # Do not read instructions meant for the following numbered job.
        details = re.split(r"\b2\.\s+Software Engineer Trainee\b", text, maxsplit=1, flags=re.I)[0]
        location = re.search(r"work from office\s*@\s*(Bengaluru)\b", details, re.I)
        apply = re.search(r"send your r[eé]sum[eé]\s*:\s*(" + _EMAIL.pattern + ")", details, re.I)
        stipend = re.search(r"paid internship \(stipend\) for the qualified candidates", details, re.I)
        if location:
            yield _row(name, base, title.split(". ", 1)[1], location[1],
                       _email(apply[1], base) if apply else "", details,
                       "Paid stipend for qualifying candidates; amount not published" if stipend else "")
        break



def _livingai(root, name, base):
    for card in root.nodes():
        if card.tag != "article" or not card.has_class("job"):
            continue
        fragment = card.attrs.get("id") or ""
        if not re.fullmatch(r"[a-z0-9-]{1,80}", fragment) or "campus" in fragment:
            continue
        url = base + "#" + fragment
        title = _value(_first(card, cls="job-title"))
        if re.search(r"\bcampus\b", title, re.I):
            continue
        values = {
            _value(_first(part, cls="lbl")).casefold(): _value(_first(part, cls="val"))
            for part in card.nodes() if part.has_class("job-side-row")
        }
        pay = values.get("stipend", "") if re.search(r"\bintern\b", title, re.I) else values.get("full-time ctc", "")
        # Some roles request a separate portfolio link and exact subject incorporating
        # the applicant's full name. Keep these as employer website applications.
        compensation = pay if _PAY.fullmatch(pay) else ""
        if not compensation and values.get("compensation", "").casefold() == "stipend + hardware":
            compensation = "Stipend plus hardware; amount not published"
        detail = " ".join(node.text() for node in card.nodes() if node.has_class("job-section")
                          and not _first(node, tag="h4", text="How to apply"))
        yield _row(name, url, title, values.get("location", ""), skills=detail, pay=compensation)


def _clobrix(root, name, base):
    openings = _first(root, id_="openPositions")
    if not openings:
        return
    url = base + "#openPositions"
    for card in openings.nodes():
        if not card.has_class("border-radius-10") or not _first(card, tag="h4"):
            continue
        title = _value(_first(card, tag="h4"))
        location = pay = ""
        for node in card.nodes():
            if node.tag == "p" and _first(node, cls="fa-map-marker-alt"):
                location = node.text().split("|", 1)[0].strip()
            if node.tag == "span" and _PAY.fullmatch(node.text()):
                pay = node.text()
        # Role cards use a form; the bottom-of-page email is for open applications.
        yield _row(name, url, title, location, skills=card.text(), pay=pay)


def _tekksol(root, name, base):
    for card in root.nodes():
        if not card.has_class("job-card") or not _first(card, tag="h4"):
            continue
        title = _value(_first(card, tag="h4"))
        if not any(part.attrs.get("data-job-title") == title for part in card.nodes() if part.tag == "button"):
            continue
        location = next((node.text().split(":", 1)[1].strip() for node in card.nodes()
                         if node.tag == "span" and node.text().startswith("Location:")), "")
        yield _row(name, base, title, location, skills=_value(_first(card, cls="job-description")))

_ADAPTERS = dict(zip(EXTRA_CAREER_PAGES, (_segura, _advaitecs, _techril, _gy, _livingai, _clobrix, _tekksol, _esotas), strict=True))


async def fetch_official_careers(client: httpx.AsyncClient, name: str, url: str) -> list[dict]:
    """Read only the configured employer pages; never follow outbound links."""
    adapter = _ADAPTERS.get((name, url))
    if adapter is None:
        raise ValueError("Unconfigured employer careers source")
    data = bytearray()
    async with asyncio.timeout(8):
        async with client.stream("GET", url, follow_redirects=False) as response:
            response.raise_for_status()
            if "text/html" not in response.headers.get("content-type", "").casefold():
                raise ValueError("Unexpected career page content type")
            length = response.headers.get("content-length")
            if length and int(length) > _MAX_BYTES:
                raise ValueError("Career page too large")
            async for chunk in response.aiter_bytes(chunk_size=16384):
                if len(data) + len(chunk) > _MAX_BYTES:
                    raise ValueError("Career page too large")
                data.extend(chunk)
        document = _Document()
        document.feed(data.decode(response.encoding or "utf-8"))
        document.close()
        return [row for row in adapter(document.root, name, url) if row][:50]
