#!/usr/bin/env python3
"""Split a ^-delimited Romanian company export into PF / SRL / SA files,
then optionally find websites (SRL, SA) and LinkedIn company pages (SRL).

  python split_companies.py firme1000.csv                  # split and search all SA and SRL
  python split_companies.py firme1000.csv --limit 20       # trial run
  python split_companies.py firme1000.csv --find none      # split only, offline
  python split_companies.py firme1000.csv --out results --sep ";"

With --find, the website goes into the WEB column (the input value is kept in
WEB_ORIGINAL), LinkedIn pages go into LINKEDIN, and all.csv holds every company.
The input file is never modified. --find is on by default.

API key: environment variable SERPER_API_KEY or BRAVE_API_KEY.
Python 3.8+, standard library only.
"""
import argparse
import csv
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# "PF" here means every natural-person form. Use --strict-pf for FORMA_JURIDICA == PF only.
PERSON_FORMS = {"PF", "PFA", "II", "IF", "AF"}

# Never accepted as a company's own website.
NOT_OWN_SITE = (
    "listafirme.ro", "risco.ro", "termene.ro", "totalfirme.ro", "confidas.ro", "firme.info",
    "listafirme.eu", "romanian-companies.eu", "anaf.ro", "mfinante.gov.ro", "onrc.ro",
    "lege5.ro", "cylex.ro", "paginiaurii.ro", "infobel.com", "kompass.com", "europages",
    "dnb.com", "facebook.com", "linkedin.com", "instagram.com", "youtube.com",
    "wikipedia.org", "google.", "olx.ro", "ejobs.ro", "bestjobs.eu", "emag.ro",
)

# Words too common to identify a company.
GENERIC = set("""com impex comimpex prod prodcom prodimpex serv service servcom servimpex exim
trans group grup invest international intl company co trading construct consulting consult
romania srl sa snc si and of holding general distribution expert""".split())

UA = "Mozilla/5.0 (compatible; company-enricher/1.0)"
EXTRA = ["WEB_ORIGINAL", "WEBSITE_STATUS", "WEBSITE_CANDIDATE"]
EXTRA_SRL = EXTRA + ["LINKEDIN", "LINKEDIN_STATUS"]


class ApiStop(Exception):
    """Bad key, no credits or repeated rate limiting: stop searching, keep what we have."""


# ---------- text helpers ----------

def plain(text):
    """Lowercase, no diacritics."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def words(text):
    return re.findall(r"[a-z0-9]+", plain(text))


def clean_name(name):
    """Company name without '(RADIATA)' and the legal form."""
    name = re.sub(r"\(.*?radiat.*?\)", " ", name, flags=re.I)
    name = re.sub(r"\bS\.?\s?R\.?\s?L\.?(\s?-\s?D\.?)?(?!\w)|\bS\.\s?A\.(?!\w)|\bSA\b|\bSNC\b",
                  " ", name, flags=re.I)
    return " ".join(name.split()).strip(" .-")


def key_words(name):
    all_words = words(clean_name(name))
    return [w for w in all_words if w not in GENERIC and len(w) > 1] or all_words


# ---------- network ----------

def request(url, data=None, headers=None, timeout=10, limit=1_000_000):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        body = resp.read(limit)
        try:
            return body.decode(charset, "replace"), resp.geturl()
        except LookupError:
            return body.decode("utf-8", "replace"), resp.geturl()


def fetch(url):
    """(html, final_url) or (None, None)."""
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        return None, None
    try:
        return request(url)
    except Exception:  # dead sites, bad certificates, timeouts
        return None, None


class Search:
    def __init__(self, provider, cache, pause):
        self.provider, self.cache, self.pause = provider, cache, pause
        self.key = os.environ.get(f"{provider.upper()}_API_KEY", "")
        if provider != "guess" and not self.key:
            sys.exit(f"Set the {provider.upper()}_API_KEY environment variable first.")

    def __call__(self, query):
        """List of {'url', 'title'}; cached so re-runs cost nothing."""
        if self.provider == "guess":
            return []
        cache_key = f"{self.provider}:{query}"
        if cache_key in self.cache:
            return self.cache[cache_key]
        for attempt in range(4):
            time.sleep(self.pause)
            try:
                if self.provider == "serper":
                    body, _ = request(
                        "https://google.serper.dev/search",
                        data=json.dumps({"q": query, "gl": "ro"}).encode(),
                        headers={"X-API-KEY": self.key, "Content-Type": "application/json"})
                    hits = [{"url": h.get("link", ""), "title": h.get("title", "")}
                            for h in json.loads(body).get("organic", [])]
                else:
                    body, _ = request(
                        "https://api.search.brave.com/res/v1/web/search?"
                        + urllib.parse.urlencode({"q": query, "count": 10}),
                        headers={"X-Subscription-Token": self.key, "Accept": "application/json"})
                    hits = [{"url": h.get("url", ""), "title": h.get("title", "")}
                            for h in json.loads(body).get("web", {}).get("results", [])]
                self.cache[cache_key] = hits
                return hits
            except urllib.error.HTTPError as err:
                if err.code in (401, 402, 403) or (err.code == 400 and self.provider == "serper"):
                    raise ApiStop(f"search API refused the request (HTTP {err.code}): "
                                  "check the key and remaining credits")
                time.sleep(2 ** attempt)
            except (urllib.error.URLError, TimeoutError, ValueError):
                time.sleep(2 ** attempt)
        raise ApiStop("search API keeps failing (rate limit or network)")


# ---------- website ----------

def root_of(url):
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def usable(host):
    return "." in host and not any(bad in host for bad in NOT_OWN_SITE)


def guesses(name):
    keys, full = key_words(name), words(clean_name(name))
    stems = []
    for parts in (full, keys):
        for stem in ("".join(parts), "-".join(parts)):
            if 4 <= len(stem) <= 40 and stem not in stems:
                stems.append(stem)
    return [f"{stem}{tld}" for stem in stems for tld in (".ro", ".com")]


def site_pages(host):
    """Home page plus up to 4 contact / about / terms pages."""
    for start in (f"https://{host}", f"https://www.{host}", f"http://{host}"):
        home, final = fetch(start)
        if home:
            break
    else:
        return []
    pages = [(home, final)]
    links = re.findall(r'href=["\']([^"\'#]+)', home, flags=re.I)
    wanted = [urllib.parse.urljoin(final, html.unescape(link)) for link in links
              if re.search(r"contact|despre|about|termen|confiden|gdpr", link, re.I)]
    wanted = [u for u in dict.fromkeys(wanted) if root_of(u) == root_of(final)]
    for url in wanted[:4] or [urllib.parse.urljoin(final, "/contact")]:
        body, where = fetch(url)
        if body:
            pages.append((body, where))
    return pages


def evidence(row, host, pages):
    """'verified_cui', 'verified_reg_no', 'probable_name' or ''."""
    raw = " ".join(body for body, _ in pages)
    text = html.unescape(re.sub(r"<(script|style)\b.*?</\1>|<[^>]+>", " ", raw, flags=re.I | re.S))
    cui = row.get("CUI", "").strip()
    if cui.isdigit() and int(cui) > 0 and len(cui) >= 5:
        if re.search(rf"(?<![\d.+])(?:RO\s?)?{cui}(?!\d)", text):
            return "verified_cui"
    reg = row.get("COD_INMATRICULARE", "").strip()
    if "/" in reg and re.search(rf"(?<!\w){re.escape(reg)}(?!\d)", text.replace(" / ", "/")):
        return "verified_reg_no"
    keys = key_words(row["DENUMIRE"])
    compact = "".join(keys)
    label = "".join(words(host.rsplit(".", 1)[0]))
    page_words = set(words(text))
    if len(compact) >= 5 and compact in label and all(k in page_words for k in keys):
        return "probable_name"
    return ""


def find_website(row, search):
    listed = row.get("WEB", "").strip()
    candidates = []
    if re.search(r"[a-z]\.[a-z]{2,}", listed, re.I):  # skips phone numbers in the WEB column
        candidates.append(root_of(listed))
    name = clean_name(row["DENUMIRE"])
    town = re.sub(r"^(Municipiul|Oraş|Sat|Comuna|Loc\.)\s+", "",
                  row.get("ADR_LOCALITATE", "").split(",")[0])
    hits = search(f'"{name}" {town} site oficial contact')
    candidates += [root_of(h["url"]) for h in hits[:6]]
    candidates += guesses(row["DENUMIRE"])
    candidates = [c for c in dict.fromkeys(candidates) if usable(c)]

    best = ("", "", [])
    for host in candidates:
        pages = site_pages(host)
        if not pages:
            continue
        final = root_of(pages[0][1])
        if not usable(final):
            continue
        status = evidence(row, final, pages)
        if status.startswith("verified"):
            return (f"https://{final}", status, ""), pages
        if status and not best[0]:
            best = (f"https://{final}", status, pages)
    if best[0]:
        return (best[0], best[1], ""), best[2]
    if listed and candidates and root_of(listed) == candidates[0]:
        return (f"https://{candidates[0]}", "from_csv_unverified", ""), []
    unproven = next((root_of(h["url"]) for h in hits if usable(root_of(h["url"]))), "")
    return ("", "not_found", unproven), []


# ---------- LinkedIn (search results and the company's own site; LinkedIn is never scraped) ----------

LINKEDIN_RE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/company/([^/?#\"'<>\s]+)", re.I)


def linkedin_url(slug):
    return f"https://www.linkedin.com/company/{slug}"


def find_linkedin(row, search, pages, website_status):
    if website_status.startswith("verified"):
        for body, _ in pages:
            found = LINKEDIN_RE.search(body)
            if found:
                return linkedin_url(found.group(1)), "linked_from_website"
    name = clean_name(row["DENUMIRE"])
    full, keys = "".join(words(name)), key_words(row["DENUMIRE"])
    for hit in search(f'"{name}" site:linkedin.com/company'):
        found = LINKEDIN_RE.match(hit["url"])
        if not found:
            continue
        slug = "".join(words(urllib.parse.unquote(found.group(1))))
        title = re.split(r"\s*[|:]\s*|\s+[-–]\s+", hit["title"])[0]
        title_words = words(clean_name(title))
        exact = len(full) >= 4 and full in (slug, "".join(title_words))
        all_keys = len(keys) >= 2 and all(k in title_words for k in keys)
        if exact or all_keys:
            return linkedin_url(found.group(1)), "name_match_check"
    return "", "not_found"


# ---------- files ----------

def read_rows(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="^", quoting=csv.QUOTE_NONE)
        rows = list(reader)
    if not rows or "FORMA_JURIDICA" not in reader.fieldnames:
        sys.exit("Expected a ^-delimited file with a FORMA_JURIDICA column.")
    return reader.fieldnames, rows


def write_rows(path, fields, rows, sep="^"):
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        if sep == "^":  # same layout as the input file
            style = dict(quoting=csv.QUOTE_NONE, quotechar=None, escapechar="\\")
        else:  # quote values that contain the separator or quotes
            style = dict(quoting=csv.QUOTE_MINIMAL)
        writer = csv.DictWriter(fh, fields, delimiter=sep, restval="", **style)
        writer.writeheader()
        writer.writerows(rows)


def split(rows, strict_pf):
    groups = {"pf": [], "srl": [], "sa": [], "other": []}
    for row in rows:
        form = row["FORMA_JURIDICA"].strip().upper()
        if form == "PF" or (form in PERSON_FORMS and not strict_pf):
            groups["pf"].append(row)
        elif form in ("SRL", "SA"):
            groups[form.lower()].append(row)
        else:
            groups["other"].append(row)
    return groups


def enrich(row, with_linkedin, search):
    try:
        (site, status, candidate), pages = find_website(row, search)
        row.update(WEB_ORIGINAL=row.get("WEB", ""), WEBSITE_STATUS=status,
                   WEBSITE_CANDIDATE=candidate)
        if site:
            row["WEB"] = site
            print(f"  found: {row['DENUMIRE']} -> {site} ({status})", flush=True)
        if with_linkedin:
            if search.provider == "guess" and not status.startswith("verified"):
                row.update(LINKEDIN="", LINKEDIN_STATUS="not_searched")
            else:
                url, li_status = find_linkedin(row, search, pages, status)
                row.update(LINKEDIN=url, LINKEDIN_STATUS=li_status)
        return None
    except ApiStop as stop:
        row.setdefault("WEBSITE_STATUS", "not_searched")
        if with_linkedin:
            row.setdefault("LINKEDIN_STATUS", "not_searched")
        return str(stop)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", type=Path)
    ap.add_argument("--out", type=Path, default=Path("output"))
    ap.add_argument("--sep", choices=["^", ";", ","], default="^",
                    help="separator of the saved files; use ';' or ',' for Excel")
    ap.add_argument("--find", choices=["auto", "serper", "brave", "guess", "none"], default="auto",
                    help="how to search by company name (default: auto = serper or "
                         "brave if its API key is set, otherwise guess); none = split only")
    ap.add_argument("--limit", type=int, help="look up only the first N SRL and first N SA")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--pause", type=float, default=0.2, help="seconds before each API call")
    ap.add_argument("--strict-pf", action="store_true",
                    help="pf.csv holds only PF; PFA, II, IF, AF go to other.csv")
    args = ap.parse_args()
    if args.find == "auto":
        args.find = next((p for p in ("serper", "brave")
                          if os.environ.get(f"{p.upper()}_API_KEY")), "guess")
    if args.find == "none":
        args.find = None

    fields, rows = read_rows(args.input)
    groups = split(rows, args.strict_pf)
    args.out.mkdir(parents=True, exist_ok=True)

    def save(name):
        extra = {"srl": EXTRA_SRL, "sa": EXTRA}.get(name, []) if args.find else []
        write_rows(args.out / f"{name}.csv", list(fields) + extra, groups[name], args.sep)

    def save_all():  # every company, in input order, with whatever has been found
        write_rows(args.out / "all.csv", list(fields) + EXTRA_SRL, rows, args.sep)

    for name in groups:
        save(name)
        print(f"{name}.csv: {len(groups[name])} rows")
    if not args.find:
        return
    print(f"\nSearching by company name, method: {args.find}")
    if args.find == "guess":
        print("No API key set: only likely domain names are tried, so many sites will be missed.")

    def report():  # short file and console list of every link there is
        cols = ["DENUMIRE", "FORMA_JURIDICA", "CUI", "WEB", "WEBSITE_STATUS",
                "LINKEDIN", "LINKEDIN_STATUS"]
        found = [{c: r.get(c, "") for c in cols} for r in rows
                 if re.search(r"[a-z]\.[a-z]{2,}", r.get("WEB", ""), re.I) or r.get("LINKEDIN")]
        write_rows(args.out / "found.csv", cols, found, args.sep)
        print(f"\n{len(found)} companies have a website or LinkedIn page "
              "(including websites already in your file):")
        for r in found[:30]:
            print("  " + " | ".join(filter(None, (r["DENUMIRE"], r["WEB"], r["LINKEDIN"]))))
        failed = sum(r.get("WEBSITE_STATUS") == "not_found" for r in rows)
        print(f"{failed} searched with no website confirmed.")
        print(f"Full list: {(args.out / 'found.csv').resolve()}")

    cache_file = args.out / "search_cache.json"
    cache = json.loads(cache_file.read_text("utf-8")) if cache_file.exists() else {}
    search = Search(args.find, cache, args.pause)
    stopped = None
    for name in ("sa", "srl"):
        todo = groups[name][: args.limit]
        with ThreadPoolExecutor(args.workers) as pool:
            for start in range(0, len(todo), 25):  # save after every batch
                batch = todo[start:start + 25]
                errors = list(pool.map(lambda r: enrich(r, name == "srl", search), batch))
                stopped = next((e for e in errors if e), None)
                save(name)
                cache_file.write_text(json.dumps(dict(cache), ensure_ascii=False), "utf-8")
                print(f"{name}: {start + len(batch)}/{len(todo)}", flush=True)
                save_all()
                if stopped:
                    report()
                    sys.exit(f"Stopped: {stopped}. Run the same command again to resume.")
    report()
    print("Done.")


if __name__ == "__main__":
    main()
