"""
Job-board fetchers for every hiring system the discovery scan finds.

Each fetcher returns (postings, count_read). A posting is a dict:
  c (company), cat, t (title), l (location text), u (url), age (days or None), hq (Canadian head office?)
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import re
import xml.etree.ElementTree as ET

import requests

import reqs  # wd_call: paced, patient Workday requests

ROOT = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126 Safari/537.36",
      "Accept": "application/json, text/html;q=0.9",
      "Accept-Language": "en-CA,en;q=0.9,fr;q=0.8"}
TODAY = dt.date.today()

# Firms with a Canadian head office, and that city. "N locations" postings are kept for these, and a careers page
# that names no city is read as the head office. Directory firms (CVCA, Reseau Capital) are added in build_sources().
try:
    from firms_seed import SEED
except Exception:
    SEED = []
FIRM_CITY = {n: c for n, d, cat, c in SEED if c}
CA_HQ = set(FIRM_CITY)


def _get(url, **kw):
    r = requests.get(url, headers=kw.pop("headers", UA), timeout=40, **kw)
    r.raise_for_status()
    return r


def _iso_age(s):
    try:
        d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00")).date()
        return (TODAY - d).days
    except Exception:
        return None


def _ms_age(ms):
    try:
        return (TODAY - dt.datetime.utcfromtimestamp(int(ms) / 1000).date()).days
    except Exception:
        return None


def _p(c, cat, t, l, u, age, hq):
    return dict(c=c, cat=cat, t=(t or "").strip(), l=(l or "").strip(), u=u, age=age, hq=hq)


# ---------------------------------------------------------------- Workday
def _wd_days(txt):
    t = (txt or "").lower()
    if "today" in t or "aujourd" in t:
        return 0
    if "yesterday" in t or "hier" in t:
        return 1
    m = re.search(r"(\d+)(\+?)", t)
    return (int(m.group(1)) + (1 if m.group(2) else 0)) if m else None


CA_SEARCH = ("Canada", "Toronto", "Montreal", "Montréal", "Vancouver", "Calgary")


def wd_key(book, name, tenant, n, site, lang=None):
    return "|".join([book, name, tenant, str(n), site, lang or ""])


def workday(name, cat, hq, tenant, n, site, lang=None):
    base = f"https://{tenant}.wd{n}.myworkdayjobs.com"
    if reqs.WD_USE_CACHE and reqs.wd_blocked(base):
        return reqs.wd_cached_rows(wd_key("ca", name, tenant, n, site, lang), TODAY)
    api = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    hdr = {**UA, "Content-Type": "application/json", "Accept": "application/json"}
    if lang:
        hdr["Accept-Language"] = lang

    def page(off, text=""):
        return reqs.wd_call("POST", api, json={"limit": 20, "offset": off, "searchText": text, "appliedFacets": {}},
                            headers=hdr, timeout=40).json()

    first = page(0)
    total = first.get("total", 0) or 0
    posts = list(first.get("jobPostings", []))
    queries = [("", total)]
    if total > 2000:  # very large global boards: only pull what mentions Canada or a Canadian finance city
        posts = []
        queries = []
        for q in CA_SEARCH:
            d = page(0, q)
            posts += d.get("jobPostings", [])
            queries.append((q, d.get("total", 0) or 0))
    for q, tot in queries:
        with cf.ThreadPoolExecutor(6) as ex:
            for d in ex.map(lambda o: page(o, q), range(20, min(tot, 2000), 20)):
                posts += d.get("jobPostings", [])
    hinted = set()
    if total > 2000:
        hinted = {p.get("externalPath") for p in posts}
    elif not hq:
        try:
            d = page(0, "Canada")
            extra = list(d.get("jobPostings", []))
            for off in range(20, min(d.get("total", 0) or 0, 400), 20):
                extra += page(off, "Canada").get("jobPostings", [])
            hinted = {p.get("externalPath") for p in extra}
        except Exception:
            pass
    out, seen = [], set()
    for p in posts:
        u = f"{base}/{site}{p.get('externalPath', '')}"
        if u in seen:
            continue
        seen.add(u)
        row = _p(name, cat, p.get("title"), p.get("locationsText"), u, _wd_days(p.get("postedOn")), hq)
        row["hint"] = p.get("externalPath") in hinted   # the board's own search says Canada is involved
        out.append(row)
    return out, total


# ---------------------------------------------------------------- JSON ATS
def greenhouse(name, cat, hq, tok):
    jobs = _get(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs").json().get("jobs", [])
    out = []
    for j in jobs:
        row = _p(name, cat, j["title"], (j.get("location") or {}).get("name"), j["absolute_url"],
                 _iso_age(j.get("first_published") or j.get("updated_at")), hq)
        row["api"] = f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs/{j.get('id')}"
        out.append(row)
    return out, len(jobs)


def lever(name, cat, hq, tok):
    jobs = _get(f"https://api.lever.co/v0/postings/{tok}?mode=json").json()
    return [_p(name, cat, j.get("text"), (j.get("categories") or {}).get("location") or
               ", ".join((j.get("categories") or {}).get("allLocations") or []),
               j.get("hostedUrl"), _ms_age(j.get("createdAt")), hq) for j in jobs], len(jobs)


def ashby(name, cat, hq, tok):
    jobs = _get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}").json().get("jobs", [])
    out = []
    for j in jobs:
        loc = j.get("location") or ""
        sec = ", ".join(x.get("location", "") for x in (j.get("secondaryLocations") or []) if isinstance(x, dict))
        out.append(_p(name, cat, j.get("title"), ", ".join(x for x in (loc, sec) if x), j.get("jobUrl"),
                      _iso_age(j.get("publishedAt")), hq))
    return out, len(jobs)


def smartrecruiters(name, cat, hq, tok):
    out, off, total = [], 0, 0
    while True:
        d = _get(f"https://api.smartrecruiters.com/v1/companies/{tok}/postings", params={"limit": 100, "offset": off}).json()
        total = d.get("totalFound", 0)
        for j in d.get("content", []):
            loc = j.get("location") or {}
            out.append(_p(name, cat, j.get("name"), ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x),
                          f"https://jobs.smartrecruiters.com/{tok}/{j.get('id')}", _iso_age(j.get("releasedDate")), hq))
        off += 100
        if off >= total or off >= 1000:
            break
    return out, total


def bamboohr(name, cat, hq, sub):
    res = _get(f"https://{sub}.bamboohr.com/careers/list").json().get("result", [])
    out = []
    for j in res:
        loc = j.get("location") or {}
        out.append(_p(name, cat, j.get("jobOpeningName"), ", ".join(x for x in (loc.get("city"), loc.get("state")) if x),
                      f"https://{sub}.bamboohr.com/careers/{j.get('id')}", None, hq))
    return out, len(res)




def recruitee(name, cat, hq, sub):
    res = _get(f"https://{sub}.recruitee.com/api/offers/").json().get("offers", [])
    return [_p(name, cat, j.get("title"), j.get("location") or j.get("city"), j.get("careers_url"),
               _iso_age(j.get("published_at") or j.get("created_at")), hq) for j in res], len(res)


def rippling(name, cat, hq, tok):
    items = _get(f"https://ats.rippling.com/api/v2/board/{tok}/jobs").json().get("items", [])
    out = []
    for j in items:
        locs = j.get("locations") or j.get("workLocations") or []
        loc = ", ".join((x.get("name") if isinstance(x, dict) else str(x)) for x in locs)
        out.append(_p(name, cat, j.get("name"), loc, j.get("url"), None, hq))
    return out, len(items)


def breezy(name, cat, hq, sub):
    res = _get(f"https://{sub}.breezy.hr/json").json()
    out = []
    for j in res:
        loc = j.get("location") or {}
        out.append(_p(name, cat, j.get("name"), loc.get("name") if isinstance(loc, dict) else str(loc), j.get("url"),
                      _iso_age(j.get("published_date")), hq))
    return out, len(res)


def pinpoint(name, cat, hq, sub):
    res = _get(f"https://{sub}.pinpointhq.com/postings.json").json().get("data", [])
    out = []
    for j in res:
        loc = j.get("location") or {}
        out.append(_p(name, cat, j.get("title"), loc.get("name") if isinstance(loc, dict) else "", j.get("url"), None, hq))
    return out, len(res)


def teamtailor(name, cat, hq, sub):
    t = _get(f"https://{sub}.teamtailor.com/jobs.rss", headers={**UA, "Accept": "application/rss+xml"}).text
    root = ET.fromstring(t)
    out = []
    for it in root.iter("item"):
        title = it.findtext("title")
        link = it.findtext("link")
        loc = " ".join((e.text or "") for e in it if e.tag.endswith("location") or e.tag.endswith("city"))
        out.append(_p(name, cat, title, loc, link, None, hq))
    return out, len(out)




CA_RX = re.compile(r"canada|toronto|montr[eé]al|vancouver|calgary|ottawa|edmonton|winnipeg|halifax|qu[eé]bec|"
                   r"\b(ON|QC|BC|AB|MB|SK|NS|NB|NL|PE)\b", re.I)


def workable(name, cat, hq, tok):
    url, out, nxt = f"https://apply.workable.com/api/v3/accounts/{tok}/jobs", [], None
    for _ in range(30):
        body = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
        if nxt:
            body["token"] = nxt
        r = requests.post(url, json=body, headers={**UA, "Content-Type": "application/json"}, timeout=40)
        r.raise_for_status()
        d = r.json()
        for j in d.get("results", []):
            locs = [", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)
                    for l in (j.get("locations") or []) if l.get("city")]
            if not locs:
                l = j.get("location") or {}
                locs = [", ".join(x for x in (l.get("city"), l.get("region"), l.get("country")) if x)]
            mt = [l for l in locs if CA_RX.search(l or "")]
            out.append(_p(name, cat, j.get("title"), ", ".join(mt) if mt else ", ".join(x for x in locs if x),
                          f"https://apply.workable.com/{tok}/j/{j.get('shortcode')}/", _iso_age(j.get("published")), hq))
        nxt = d.get("nextPage")
        if not nxt:
            break
    return out, len(out)


def jobvite(name, cat, hq, tok):
    t = _get(f"https://jobs.jobvite.com/{tok}/jobs/positions", headers={**UA, "Accept": "text/html"}).text
    out = []
    for href, inner in re.findall(r'<a[^>]+href="(/' + re.escape(tok) + r'/job/[^"]+)"[^>]*>(.*?)</a>', t, re.S):
        parts = [x.strip() for x in re.split(r"<[^>]+>", inner) if x.strip()]
        title = html.unescape(parts[0]) if parts else ""
        loc = html.unescape(parts[-1]) if len(parts) > 1 else ""
        out.append(_p(name, cat, title, loc, "https://jobs.jobvite.com" + href, None, hq))
    return out, len(out)


def ultipro(name, cat, hq, company, board, host="recruiting.ultipro.com"):
    base, out, skip = f"https://{host}/{company}/JobBoard/{board}", [], 0
    for _ in range(20):
        r = requests.post(f"{base}/JobBoardView/LoadSearchResults",
                          json={"opportunitySearch": {"Top": 100, "Skip": skip, "QueryString": "", "OrderBy": [], "Filters": []}},
                          headers={**UA, "Content-Type": "application/json"}, timeout=40)
        r.raise_for_status()
        d = r.json()
        res = d.get("opportunities", [])
        for j in res:
            loc = ", ".join(((x.get("Address") or {}).get("City") or "") for x in (j.get("Locations") or []) if isinstance(x, dict))
            out.append(_p(name, cat, j.get("Title"), loc, f"{base}/OpportunityDetail?opportunityId={j.get('Id')}",
                          _iso_age(j.get("PostedDate")), hq))
        skip += 100
        if not res or skip >= d.get("totalCount", 0):
            break
    return out, len(out)


def rmk(name, cat, hq, base):
    """SAP SuccessFactors career sites publish every job in /sitemap.xml."""
    r = requests.get(base.rstrip("/") + "/sitemap.xml", headers=UA, timeout=90)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    items = list(root.iter("item"))
    if items:
        for it in items:
            t = it.findtext("title") or ""
            m = re.match(r"(.*)\s+\(([^()]*)\)\s*$", t)
            out.append(_p(name, cat, m.group(1) if m else t, m.group(2) if m else "", it.findtext("link"), None, hq))
    else:
        for loc in (e for e in root.iter() if str(e.tag).endswith("loc")):   # any sitemap namespace
            u = loc.text or ""
            m = re.search(r"/job/([^/]+)/\d+/?$", u)
            if m:
                slug = requests.utils.unquote(m.group(1)).replace("-", " ")
                city = slug.split(" ")[0]
                out.append(_p(name, cat, slug[len(city):].strip() or slug, city, u, None, hq))
                continue
            m = re.search(r"/jobs/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-([^/]+)/?$", u)
            if m:   # Metro-style URLs: title and place run together in the slug
                slug = requests.utils.unquote(m.group(1)).replace("-", " ")
                out.append(_p(name, cat, slug[:1].upper() + slug[1:], "", u, None, hq))
    return out, len(out)


RMK_ROW = re.compile(r'<tr class="data-row".*?</tr>', re.S)


def rmk_search(name, cat, hq, base):
    """A firm's own corner of a SuccessFactors site (Jarislowsky Fraser at jobs.scotiabank.com/JFL): its sitemap is
    the parent's, so read the search pages instead, 25 jobs a page."""
    out, seen, root = [], set(), re.match(r"https?://[^/]+", base).group(0)
    for start in range(0, 500, 25):
        t = _get(base.rstrip("/") + "/search/", params={"q": "", "locationsearch": "", "startrow": start},
                 headers={**UA, "Accept": "text/html"}).text
        fresh = 0
        for row in RMK_ROW.findall(t):
            a = re.search(r'<a[^>]+class="jobTitle-link"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', row, re.S)
            if not a or a.group(1) in seen:
                continue
            seen.add(a.group(1))
            fresh += 1
            loc = re.search(r'<span class="jobLocation">\s*(.*?)\s*</span>', row, re.S)
            title = _clean(a.group(2).replace("&amp;apos;", "'"))
            link = root + html.unescape(html.unescape(a.group(1)))   # hrefs arrive double-escaped ("&amp;apos;")
            out.append(_p(name, cat, title, _clean(loc.group(1)) if loc else "", link, None, hq))
        if fresh < 25:
            break
    return out, len(out)


def jibe(name, cat, hq, base):
    """Jibe career sites (KPMG): JSON API. Only a User-Agent header, or it returns nothing. Searched city by city."""
    out, seen = [], set()
    for city in ("Toronto", "Montreal", "Vancouver", "Calgary", "Ottawa", "Edmonton", "Winnipeg", "Halifax", "Waterloo"):
        page = 1
        while page <= 20:
            r = requests.get(f"{base}/api/jobs", params={"location": city, "limit": 100, "page": page},
                             headers={"User-Agent": UA["User-Agent"]}, timeout=40)
            r.raise_for_status()
            jobs = r.json().get("jobs", [])
            for j in jobs:
                x = j.get("data", {})
                u = f"{base}/professionals/jobs/{x.get('slug')}"
                if u in seen:
                    continue
                seen.add(u)
                out.append(_p(name, cat, x.get("title"), x.get("full_location") or x.get("city"), u,
                              _iso_age(x.get("posted_date")), hq))
            if len(jobs) < 100:
                break
            page += 1
    return out, len(out)


def wprss(name, cat, hq, feed):
    """WordPress job feed (BNP Paribas Canada: Montreal and Toronto offices; the feed doesn't say which)."""
    out = []
    for p in range(1, 11):
        r = requests.get(feed, params={"paged": p}, headers=UA, timeout=40)
        items = re.findall(r"<item>.*?<title>(.*?)</title>.*?<link>(.*?)</link>", r.text, re.S)
        if r.status_code != 200 or not items:
            break
        for t, l in items:   # a city in the title still wins; otherwise "Canada", city unconfirmed
            out.append(_p(name, cat, html.unescape(t).replace("\u200b", ""), "Canada", l.strip(), None, hq))
    return out, len(out)


def phenom(name, cat, hq, base, prefix, locale, country):
    """Phenom career sites (Air Canada, BRP, Bell): the page's own search widget endpoint."""
    page = requests.get(base + prefix + "/search-results", headers=UA, timeout=40).text
    m = re.search(r'"pageId"\s*:\s*"([^"]+)"', page)
    page_id = m.group(1) if m else "page11"
    out, frm, total = [], 0, 1
    while frm < min(total, 2000):
        body = {"lang": locale, "deviceType": "desktop", "country": country, "pageName": "search-results",
                "ddoKey": "refineSearch", "sortBy": "", "subsearch": "", "from": frm, "jobs": True, "counts": True,
                "all_fields": ["category", "city"], "size": 100, "clearAll": False, "jdsource": "facets",
                "isSliderEnable": False, "pageId": page_id, "siteType": "external", "keywords": "", "global": True,
                "selected_fields": {}, "locationData": {}}
        r = requests.post(base + "/widgets", json=body, headers={**UA, "Content-Type": "application/json"}, timeout=40)
        r.raise_for_status()
        d = r.json().get("refineSearch", {})
        total = d.get("totalHits") or 0
        jobs = (d.get("data") or {}).get("jobs") or []
        if not jobs:
            break
        for j in jobs:
            loc = j.get("location") or ", ".join(x for x in (j.get("city"), j.get("state")) if x)
            out.append(_p(name, cat, j.get("title"), loc, f"{base}{prefix}/job/{j.get('jobId')}",
                          _iso_age(j.get("postedDate")), hq))
        frm += len(jobs)
    return out, total


def lbc(name, cat, hq, base):
    """Laurentian Bank's Next.js career site: CSRF token, then its search API."""
    s = requests.Session()
    s.headers.update(UA)
    sf = {"Referer": base + "/fr", "Origin": base, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Accept": "*/*"}
    s.get(base + "/fr", timeout=40)
    tok = s.get(base + "/api/csrf", headers=sf, timeout=40).json()["token"]
    out, off = [], 0
    while off < 1000:
        body = {"index_name": "rs-lbc-index-fr-prod", "search_value": "", "offset": off, "limit": 100,
                "facets": ["locations", "jobtype", "jobcategories"],
                "query": {"filter_query": {"must": []}, "sort_query": [{"field": "postedon", "order": "desc"}], "search": ""},
                "search_fields": ["title", "locations", "jobcategories", "jobtype"]}
        r = s.post(base + "/api/jobs", json=body, headers={**sf, "x-csrf-token": tok, "accept": "application/json",
                                                         "accept-language": "fr"}, timeout=40)
        r.raise_for_status()
        vals = r.json().get("value", [])
        for j in vals:
            out.append(_p(name, cat, j.get("title"), ", ".join(j.get("locations") or j.get("city") or []),
                          base + "/fr/job-detail" + (j.get("joburl") or ""), _iso_age(j.get("postedon")), hq))
        if len(vals) < 100:
            break
        off += 100
    return out, len(out)


# ---------------------------------------------------------------- National Bank (Avature HTML)
NBC_ROW = re.compile(r'data-map="job-detail-link"\s+href="([^"]+)"\s+title="([^"]*)".*?</th>\s*<td>\s*(.*?)\s*</td>', re.S)


def nbc(name="National Bank", cat="ib", hq=True):
    out, off, seen = [], 0, set()
    while off < 1200:
        t = _get(f"https://emplois.bnc.ca/en_CA/careers/SearchJobs/?jobOffset={off}", headers={**UA, "Accept": "text/html"}).text
        new = [r for r in NBC_ROW.findall(t) if r[0] not in seen]
        if not new:
            break
        for u, title, loc in new:
            seen.add(u)
            out.append(_p(name, cat, html.unescape(title), html.unescape(re.sub(r"\s+", " ", loc)), u, None, hq))
        off += 20
    return out, len(out)


# ---------------------------------------------------------------- careers-page watcher (no job system)
JOBISH = re.compile(r"\b(analyst|analyste|associate|associ[ée]e?|intern|internship|stagiaire|stage|vice[- ]pr[ée]sidente?|"
                    r"director|directeur|directrice|manager|gestionnaire|conseill[eè]re?|advisor|controller|contr[ôo]leur|"
                    r"specialist|sp[ée]cialiste|coordinator|coordonnat\w*|officer|trader|comptable|accountant|principal)\b", re.I)
NOT_JOB = re.compile(r"^(our|nos|notre|meet|voir|see|view|read|lire|about|à propos)\b|team|[ée]quipe|portfolio compan|"
                     r"entreprises en portefeuille|discover more|open jobs|conseil d.administration|board of|newsletter|annual report|rapport annuel|"
                     r"press release|communiqu|podcast|webinar|event|[ée]v[ée]nement|linkedin|cookie", re.I)
NAVISH = re.compile(r"^(careers?|carri[eè]res?|jobs?|emplois?|join us|contact|login|apply|postuler|learn more|"
                    r"en savoir plus|home|accueil|privacy)$", re.I)


def _home(name):
    c = FIRM_CITY.get(name)
    return f"{c} (head office)" if c else "Location not stated"


def _clean(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _scan_careers(t, name, cat, hq, url, strip_chrome):
    drop = "script|style|nav|footer|header" if strip_chrome else "script|style|nav"
    body = re.sub(r"<(" + drop + r")\b.*?</\1>", " ", t, flags=re.S | re.I)
    out, seen = [], set()
    for href, inner in re.findall(r'<a[^>]+href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', body, re.S | re.I):
        head = re.search(r"<h[1-6][^>]*>(.*?)</h[1-6]>", inner, re.S | re.I)   # job cards: the title is the heading
        text = _clean(head.group(1) if head else inner)
        text = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", text)
        if re.search(r"open jobs|\d{1,3}(,\d{3})+|discover more|view & apply|voir l.offre", text, re.I):
            text = re.split(r"\s{0,1}(view & apply|→|\d{1,3}(?:,\d{3})+)", text)[0].strip()
            if re.search(r"jobs$|discover more", text, re.I):
                continue
        if not (8 <= len(text) <= 110) or NAVISH.match(text) or NOT_JOB.search(text) or not JOBISH.search(text):
            continue
        link = requests.compat.urljoin(url, href)
        if not re.match(r"https?://", link, re.I):
            continue
        if link.rstrip("/") == url.rstrip("/"):
            link = url + "#" + re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
        if link in seen or text.lower() in seen:
            continue
        seen.add(link)
        seen.add(text.lower())
        locm = re.search(r'class="[^"]*location[^"]*"[^>]*>(.*?)</(?:p|div|li)>', inner, re.S | re.I)
        loc = _clean(locm.group(1)) if locm else ""
        oc = OTHER_CITY.search(text)
        out.append(_p(name, cat, text, loc or (oc.group(0) if oc else _home(name)), link, None, hq))
    for h in re.findall(r"<h[2-4][^>]*>(.*?)</h[2-4]>", body, re.S | re.I):  # jobs listed as headings, no link
        text = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", _clean(h))
        if 8 <= len(text) <= 110 and JOBISH.search(text) and not NOT_JOB.search(text) and text.lower() not in seen:
            seen.add(text.lower())
            oc = OTHER_CITY.search(text)
            out.append(_p(name, cat, text, oc.group(0) if oc else _home(name),
                          url + "#" + re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-"), None, hq))
    return out


def careers_page(name, cat, hq, url):
    try:
        t = _get(url, headers={**UA, "Accept": "text/html"}).text
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code in (401, 403, 404, 410):
            return [], 0   # page moved or bot-blocked: an empty watch, not a failure (discovery re-finds it on Monday)
        raise
    strip = True
    out = _scan_careers(t, name, cat, hq, url, strip_chrome=True)
    if not out:   # job cards often wrap each title in <header>/<footer>: look again without stripping those
        strip = False
        out = _scan_careers(t, name, cat, hq, url, strip_chrome=False)
    if not out:   # the list sits in an embedded job board (Sigma-RH, Jobillico...): read the frame instead
        for src in re.findall(r'<iframe[^>]+src=["\'](https?://[^"\']+)["\']', t, re.I)[:2]:
            if re.search(r"youtube|vimeo|google|maps|cookie", src, re.I):
                continue
            try:
                ft = _get(html.unescape(src), headers={**UA, "Accept": "text/html"}).text
            except Exception:
                continue
            out = _scan_careers(ft, name, cat, hq, html.unescape(src), strip_chrome=False)
            if out:
                return out, len(out)
    # paged listings (Drupal / WordPress "?page=1"): follow up to 6 more pages
    if out and re.search(r'href="[^"]*[?&]page=1\b', t):
        have = {j["u"] for j in out}
        for n in range(1, 7):
            try:
                more = _scan_careers(_get(url + ("&" if "?" in url else "?") + f"page={n}",
                                          headers={**UA, "Accept": "text/html"}).text, name, cat, hq, url, strip)
            except Exception:
                break
            fresh = [j for j in more if j["u"] not in have]
            if not fresh:
                break
            have |= {j["u"] for j in fresh}
            out += fresh
    return out, len(out)


# ---------------------------------------------------------------- Oracle Recruiting Cloud (Innergex, Lazard, J.P. Morgan)
def oracle(name, cat, hq, host, site, keywords=None):
    """keywords: for very large global boards (J.P. Morgan), search city by city instead of reading everything."""
    out, seen, read = [], set(), 0
    for kw in (keywords or [None]):
        off, total = 0, 1
        while off < min(total, 1000):
            u = (f"{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                 f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},facetsList=NONE,"
                 + (f"keyword={kw}," if kw else "") + f"limit=100,offset={off}")
            it = (_get(u).json().get("items") or [{}])[0]
            total = it.get("TotalJobsCount") or 0
            reqs = it.get("requisitionList") or []
            for r in reqs:
                link = f"{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{r.get('Id')}"
                if link in seen:
                    continue
                seen.add(link)
                locs = [r.get("PrimaryLocation") or ""] + [x.get("Name", "") for x in (r.get("secondaryLocations") or []) if isinstance(x, dict)]
                out.append(_p(name, cat, r.get("Title"), ", ".join(x for x in locs if x), link, _iso_age(r.get("PostedDate")), hq))
            if not reqs:
                break
            off += len(reqs)
            read += len(reqs)
    return out, read


# ---------------------------------------------------------------- iCIMS (Mackenzie Investments)
ICIMS_ROW = re.compile(r'<a[^>]+href="(https://[^"]+\.icims\.com/jobs/\d+/[^"?]+/job)[^"]*"[^>]*>(.*?)</a>', re.S)


def icims(name, cat, hq, host):
    """iCIMS career sites: the search page in its 'iframe' form is plain HTML, 50 or so jobs a page."""
    out, seen = [], set()
    for pr in range(0, 20):
        t = _get(f"https://{host}/jobs/search", params={"pr": pr, "in_iframe": 1, "schemaId": "", "o": ""},
                 headers={**UA, "Accept": "text/html"}).text
        rows = ICIMS_ROW.findall(t)
        locs = [re.sub(r"\s+", " ", html.unescape(x)).strip()
                for x in re.findall(r'(?s)Job Locations?\s*</span>\s*<span[^>]*>(.*?)</span>', t)]
        fresh = 0
        for i, (link, inner) in enumerate(rows):
            if link in seen:
                continue
            seen.add(link)
            fresh += 1
            title = re.sub(r"^\s*Job Title\s*", "", _clean(inner))
            loc = locs[i] if i < len(locs) else ""
            loc = re.sub(r"^CA-(\w\w)-", r"\1, ", loc)   # "CA-ON-Greater Toronto Area" -> "ON, Greater Toronto Area"
            out.append(_p(name, cat, title, loc, link, None, hq))
        if not fresh:
            break
    return out, len(out)


# ---------------------------------------------------------------- registry
FETCHERS = {
    "workday": lambda n, c, h, k: workday(n, c, h, k[0], int(k[1]), k[2]),
    "greenhouse": lambda n, c, h, k: greenhouse(n, c, h, k),
    "lever": lambda n, c, h, k: lever(n, c, h, k),
    "ashby": lambda n, c, h, k: ashby(n, c, h, k),
    "smartrecruiters": lambda n, c, h, k: smartrecruiters(n, c, h, k),
    "bamboohr": lambda n, c, h, k: bamboohr(n, c, h, k),
    "workable": lambda n, c, h, k: workable(n, c, h, k),
    "recruitee": lambda n, c, h, k: recruitee(n, c, h, k),
    "rippling": lambda n, c, h, k: rippling(n, c, h, k),
    "breezy": lambda n, c, h, k: breezy(n, c, h, k),
    "pinpoint": lambda n, c, h, k: pinpoint(n, c, h, k),
    "teamtailor": lambda n, c, h, k: teamtailor(n, c, h, k),
    "ultipro": lambda n, c, h, k: ultipro(n, c, h, *k),
    "rmk": lambda n, c, h, k: rmk(n, c, h, k),
    "rmk_search": lambda n, c, h, k: rmk_search(n, c, h, k),
    "workday_fr": lambda n, c, h, k: workday(n, c, h, k[0], int(k[1]), k[2], lang="fr-CA"),
    "phenom": lambda n, c, h, k: phenom(n, c, h, *k),
    "lbc": lambda n, c, h, k: lbc(n, c, h, k),
    "jibe": lambda n, c, h, k: jibe(n, c, h, k),
    "wprss": lambda n, c, h, k: wprss(n, c, h, k),
    "jobvite": lambda n, c, h, k: jobvite(n, c, h, k),
    "careers": lambda n, c, h, k: careers_page(n, c, h, k),
    "oracle": lambda n, c, h, k: oracle(n, c, h, *k),
    "icims": lambda n, c, h, k: icims(n, c, h, k),
    "amazon": lambda n, c, h, k: amazon(n, c, h, k),
}

def amazon(name, cat, hq, category):
    """amazon.jobs: the site's own JSON search, Canadian postings in one job category."""
    import datetime as _dt
    out, off, hits = [], 0, 0
    while True:
        d = _get("https://www.amazon.jobs/en/search.json",
                 params={"normalized_country_code[]": "CAN", "category[]": category, "result_limit": 100,
                         "offset": off, "sort": "recent"}).json()
        hits = d.get("hits", 0) or 0
        jobs = d.get("jobs") or []
        for j in jobs:
            try:
                age = (TODAY - _dt.datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").date()).days
            except ValueError:
                age = None
            out.append(_p(name, cat, j.get("title"), j.get("normalized_location") or j.get("location"),
                          "https://www.amazon.jobs" + (j.get("job_path") or ""), age, hq))
        off += 100
        if not jobs or off >= min(hits, 600):
            return out, hits


# Boards that discovery can't find on its own (verified by hand). kind, key, name, cat
MANUAL = [
    ("workday", ["cdpq", 10, "CDPQ"], "CDPQ", "pension"),
    # added after the 8 Nov audit of major firms with no detectable board (each endpoint verified to return postings)
    ("workday", ["cppib", 10, "cppinvestments"], "CPP Investments", "pension"),
    ("workday", ["imcoinvest", 3, "IMCO"], "IMCO", "pension"),
    ("workday", ["optrust", 3, "OPTrust"], "OPTrust", "pension"),
    ("workday", ["agf", 3, "AGF_Careers"], "AGF", "am"),
    ("workday", ["hamiltonlane", 108, "search"], "Hamilton Lane", "pe_vc"),
    ("greenhouse", "cclim", "Connor Clark & Lunn", "am"),
    ("greenhouse", "cclfg", "Connor Clark & Lunn", "am"),
    ("greenhouse", "cclconfidential", "Connor Clark & Lunn", "am"),
    ("greenhouse", "cclinfrastructure", "Connor Clark & Lunn", "am"),
    ("icims", "careersen-mackenzieinvestments.icims.com", "Mackenzie Investments", "am"),
    ("oracle", ["https://icbpjb.fa.ocs.oraclecloud.com", "LazardProfessionalCareers"], "Lazard", "advisory"),
    ("oracle", ["https://jpmc.fa.oraclecloud.com", "CX_1001", ["Toronto", "Montreal", "Calgary", "Vancouver"]],
     "J.P. Morgan", "ib"),
    # added 8 Dec 2026: global banks and alternatives with Canadian seats (Workday US hosts: fetched by the PC, wd_local.py)
    ("workday", ["ms", 5, "External"], "Morgan Stanley", "ib"),
    ("workday", ["barclays", 3, "External_Career_Site_Barclays"], "Barclays", "ib"),
    ("workday", ["db", 3, "DBWebsite"], "Deutsche Bank", "ib"),
    ("workday", ["aresmgmt", 1, "External"], "Ares Management", "pe_vc"),
    ("workday", ["athene", 5, "Apollo_Careers"], "Apollo", "pe_vc"),
    # added 8 Dec 2026: more global banks, managers and funds (most rarely hire in Canada; caught the day they do)
    ("workday", ["mizuho", 1, "mizuhoamericas"], "Mizuho", "ib"),
    ("workday", ["wellington", 5, "External"], "Wellington Management", "am"),
    ("workday", ["nb", 1, "NBCareers"], "Neuberger Berman", "am"),
    ("workday", ["vanguard", 5, "vanguard_external"], "Vanguard", "am"),
    ("workday", ["invesco", 1, "IVZ"], "Invesco", "am"),
    ("workday", ["oaktree", 1, "Oaktree"], "Oaktree", "pe_vc"),
    ("workday", ["troweprice", 5, "TRowePrice"], "T. Rowe Price", "am"),
    ("greenhouse", "bridgewater89", "Bridgewater", "hedge"),
    ("greenhouse", "wehrtyou", "Hudson River Trading", "hedge"),
    ("greenhouse", "optiverus", "Optiver", "hedge"),
    ("greenhouse", "akunacapital", "Akuna Capital", "hedge"),
    ("greenhouse", "fiveringsllc", "Five Rings", "hedge"),
    ("greenhouse", "vikingglobalinvestors", "Viking Global", "hedge"),
    ("greenhouse", "generalatlantic", "General Atlantic", "pe_vc"),
    ("greenhouse", "hpsinvestmentpartners", "HPS Investment Partners", "pe_vc"),
    # added 8 Dec 2026: top tech firms. Only their finance seats count (strategic finance, FP&A, corp dev, treasury, IR)
    ("greenhouse", "stripe", "Stripe", "tech"),
    ("greenhouse", "anthropic", "Anthropic", "tech"),
    ("greenhouse", "databricks", "Databricks", "tech"),
    ("greenhouse", "coinbase", "Coinbase", "tech"),
    ("greenhouse", "brex", "Brex", "tech"),
    ("greenhouse", "robinhood", "Robinhood", "tech"),
    ("greenhouse", "airbnb", "Airbnb", "tech"),
    ("greenhouse", "pinterest", "Pinterest", "tech"),
    ("greenhouse", "reddit", "Reddit", "tech"),
    ("greenhouse", "dropbox", "Dropbox", "tech"),
    ("greenhouse", "datadog", "Datadog", "tech"),
    ("greenhouse", "mongodb", "MongoDB", "tech"),
    ("greenhouse", "toast", "Toast", "tech"),
    ("greenhouse", "okta", "Okta", "tech"),
    ("greenhouse", "doordashusa", "DoorDash", "tech"),
    ("greenhouse", "lyft", "Lyft", "tech"),
    ("greenhouse", "instacart", "Instacart", "tech"),
    ("greenhouse", "affirm", "Affirm", "tech"),
    ("greenhouse", "mercury", "Mercury", "tech"),
    ("greenhouse", "carta", "Carta", "tech"),
    ("greenhouse", "spacex", "SpaceX", "tech"),
    ("greenhouse", "scaleai", "Scale AI", "tech"),
    ("greenhouse", "samsara", "Samsara", "tech"),
    ("greenhouse", "gitlab", "GitLab", "tech"),
    ("greenhouse", "twilio", "Twilio", "tech"),
    ("greenhouse", "asana", "Asana", "tech"),
    ("greenhouse", "discord", "Discord", "tech"),
    ("greenhouse", "waymo", "Waymo", "tech"),
    ("greenhouse", "adyen", "Adyen", "tech"),
    ("greenhouse", "chime", "Chime", "tech"),
    ("greenhouse", "gusto", "Gusto", "tech"),
    ("greenhouse", "figma", "Figma", "tech"),
    ("greenhouse", "faire", "Faire", "tech"),
    ("greenhouse", "questrade", "Questrade", "tech"),
    ("ashby", "openai", "OpenAI", "tech"),
    ("ashby", "cohere", "Cohere", "tech"),
    ("ashby", "ramp", "Ramp", "tech"),
    ("ashby", "snowflake", "Snowflake", "tech"),
    ("ashby", "wealthsimple", "Wealthsimple", "tech"),
    ("ashby", "1password", "1Password", "tech"),
    ("ashby", "plaid", "Plaid", "tech"),
    ("ashby", "perplexity", "Perplexity", "tech"),
    ("ashby", "elevenlabs", "ElevenLabs", "tech"),
    ("ashby", "harvey", "Harvey", "tech"),
    ("ashby", "sierra", "Sierra", "tech"),
    ("ashby", "notion", "Notion", "tech"),
    ("ashby", "decagon", "Decagon", "tech"),
    ("lever", "palantir", "Palantir", "tech"),
    ("lever", "spotify", "Spotify", "tech"),
    ("workday", ["nvidia", 5, "NVIDIAExternalCareerSite"], "NVIDIA", "tech"),
    ("workday", ["salesforce", 12, "External_Career_Site"], "Salesforce", "tech"),
    ("workday", ["mastercard", 1, "CorporateCareers"], "Mastercard", "tech"),
    ("workday", ["paypal", 1, "jobs"], "PayPal", "tech"),
    ("amazon", "finance-accounting", "Amazon", "tech"),
    ("ultipro", ["BEN5000BENTK", "066c0f8e-eef6-4dac-8b14-99dbb5fbc4ab", "recruiting.ultipro.ca"], "BentallGreenOak", "re"),
    ("ultipro", ["BEN5000BENTK", "6f7f3dc0-d599-4e78-9ee5-fa1703eb67ac", "recruiting.ultipro.ca"], "BentallGreenOak", "re"),
    ("ultipro", ["cad5000cfcl", "89aff150-d66c-444e-b2df-be190dad9e87", "recruiting.ultipro.ca"], "Cadillac Fairview", "re"),
    ("workday", ["investpsp", 3, "psp_careers"], "PSP Investments", "pension"),
    ("workday", ["fieracapital", 3, "Career"], "Fiera Capital", "am"),
    ("workday", ["desjardins", 10, "Desjardins"], "Desjardins", "ib"),
    ("workday", ["ardian", 103, "ArdianCareers"], "Ardian", "pe_vc"),
    ("workday", ["omers", 3, "OMERS_External"], "OMERS", "pension"),
    ("workday", ["brookfield", 5, "brookfield"], "Brookfield", "pe_vc"),
    ("workday", ["blackstone", 1, "Blackstone_Careers"], "Blackstone", "pe_vc"),
    ("workday", ["carlyle", 1, "Carlyle"], "Carlyle", "pe_vc"),
    ("workday", ["blackrock", 1, "BlackRock_Professional"], "BlackRock", "am"),
    ("workday", ["statestreet", 1, "Global"], "State Street", "am"),
    ("workday", ["bmo", 3, "External"], "BMO", "ib"),
    ("workday", ["cibc", 3, "search"], "CIBC", "ib"),
    ("workday", ["td", 3, "TD_Bank_Careers"], "TD", "ib"),
    ("workday", ["raymondjames", 1, "RaymondJamesCareers"], "Raymond James", "ib"),
    ("workday", ["tmx", 3, "TMX_Careers"], "TMX Group", "markets"),
    ("workday", ["manulife", 3, "MFCJH_Jobs"], "Manulife", "insurer"),
    ("workday", ["sunlife", 3, "Experienced-Jobs"], "Sun Life", "insurer"),
    ("greenhouse", "squarepointcapital", "Squarepoint", "hedge"),
    ("greenhouse", "drweng", "DRW", "hedge"),
    ("greenhouse", "point72", "Point72", "hedge"),
    ("greenhouse", "schonfeld", "Schonfeld", "hedge"),
    ("greenhouse", "aqr", "AQR", "hedge"),
    ("greenhouse", "mangroup", "Man Group", "hedge"),
    ("greenhouse", "towerresearchcapital", "Tower Research", "hedge"),
    ("greenhouse", "jumptrading", "Jump Trading", "hedge"),
    ("greenhouse", "janestreet", "Jane Street", "hedge"),
    ("greenhouse", "imc", "IMC", "hedge"),
    ("greenhouse", "virtu", "Virtu", "hedge"),
    ("greenhouse", "worldquant", "WorldQuant", "hedge"),
    ("greenhouse", "flowtraders", "Flow Traders", "hedge"),
    ("greenhouse", "exoduspoint", "ExodusPoint", "hedge"),
    ("greenhouse", "stepstone", "StepStone", "pe_vc"),
    ("ashby", "georgian", "Georgian", "pe_vc"),
    ("ashby", "inoviacapital", "Inovia Capital", "pe_vc"),
    ("ashby", "pinebridge", "PineBridge", "am"),
    ("rippling", "novacap", "Novacap", "pe_vc"),
    ("bamboohr", "pictonmahoney", "Picton Mahoney", "am"),
    # added after the 28 Sep coverage audit (each endpoint verified to return postings)
    ("workday", ["bdc", 10, "BDC_Careers"], "BDC", "pe_vc"),
    ("workday", ["intactfc", 3, "intactfc"], "Intact", "insurer"),
    ("workday", ["cogeco", 3, "Cogeco_Careers"], "Cogeco", "corpdev"),
    ("workday", ["cgf", 10, "CG"], "Canaccord Genuity", "ib"),
    ("workday", ["rbc", 3, "RBCGLOBAL1"], "RBC", "ib"),
    ("workday", ["rbc", 3, "RBCEARLYTALENT1"], "RBC", "ib"),
    ("workday", ["pwc", 3, "Global_Experienced_Careers"], "PwC", "advisory"),
    ("workday", ["pwc", 3, "Global_Campus_Careers"], "PwC", "advisory"),
    ("greenhouse", "canadainfrastructurebank", "Canada Infrastructure Bank", "pension"),
    ("workable", "export-development-canada", "EDC", "insurer"),
    ("jobvite", "addendacapital-fr", "Addenda Capital", "am"),
    ("ultipro", ["MNP5000MNPL", "062c8fba-7371-4cd7-9e8a-94a0b8019ffc", "recruiting.ultipro.ca"], "MNP", "advisory"),
    ("rmk", "https://careers.deloitte.ca", "Deloitte", "advisory"),
    ("rmk", "https://careers.ey.com", "EY", "advisory"),
    ("rmk", "https://jobs.scotiabank.com", "Scotiabank", "ib"),
    ("rmk", "https://careers.cn.ca", "CN", "corpdev"),
    ("rmk", "https://jobs.bombardier.com", "Bombardier", "corpdev"),
    ("rmk", "https://emploi.hydroquebec.com", "Hydro-Quebec", "corpdev"),
    ("jibe", "https://careers.kpmg.ca", "KPMG", "advisory"),
    ("wprss", "https://www.bnpparibas.ca/en/jobs/feed/", "BNP Paribas", "ib"),
    ("careers", "https://valnetconcept.applytojob.com/apply", "Valnet", "pe_vc"),
    ("careers", "https://www.boralex.com/fr/nous-rejoindre/nos-offres-demploi", "Boralex", "corpdev"),
    # JavaScript-only career sites, read through the feeds their pages use
    ("lbc", "https://jobs.banquelaurentienne.ca", "Laurentian Bank", "ib"),
    ("phenom", ["https://careers.aircanada.com", "/ca/en", "en_ca", "ca"], "Air Canada", "corpdev"),
    ("phenom", ["https://careers.brp.com", "/global/en", "en_global", "global"], "BRP", "corpdev"),
    ("phenom", ["https://jobs.bell.ca", "/ca/en", "en_ca", "ca"], "Bell", "corpdev"),
    ("smartrecruiters", "Videotron", "Quebecor", "corpdev"),
    # Desjardins again in French: some titles only exist in French and would be missed in English
    ("workday_fr", ["desjardins", 10, "Desjardins"], "Desjardins", "ib"),
    ("workday_fr", ["cdpq", 10, "CDPQ"], "CDPQ", "pension"),
    # added after the 2 Oct audit of boards that were returning nothing
    ("oracle", ["https://fa-ewqm-saasfaprod1.fa.ocs.oraclecloud.com", "CX_1"], "Innergex", "corpdev"),
    ("ashby", "lightspeedhq", "Lightspeed", "corpdev"),
    ("rmk", "https://talent.metro.ca", "Metro", "corpdev"),
    # added 17 Dec 2026, Montreal coverage audit: firms whose careers pages hand off to a job system discovery missed
    ("workday", ["lifeworks", 3, "External"], "TELUS Health", "am"),   # TELUS Health's board (ex-LifeWorks)
    ("rmk", "https://careers.telus.com", "TELUS", "corpdev"),
    ("rmk_search", "https://jobs.scotiabank.com/JFL", "Jarislowsky Fraser", "am"),
]


try:
    from firms_seed import SEED
    SEED_NAMES = {x[0] for x in SEED}
except Exception:
    SEED_NAMES = set()

OTHER_CITY = re.compile(r"\b(toronto|montr[eé]al|vancouver|calgary|edmonton|ottawa|winnipeg|halifax|waterloo|mississauga|"
                        r"new york|boston|chicago|houston|san francisco|london|paris|madrid|milan|frankfurt|"
                        r"zurich|luxembourg|singapore|hong kong|tokyo|sydney|dubai)\b", re.I)


MANUAL_NAMES = {m[2] for m in MANUAL} | {"National Bank"}
FIRM_CITY.update({"Valnet": "Montréal", "Bell": "Montréal", "Quebecor": "Montréal"})
CA_HQ |= set(FIRM_CITY)


CAREERS_PATH = re.compile(r"career|carri|job|emploi|join|joindre|rejoindre|talent|postes|opportunit|hiring|recrut|travailler|work-with", re.I)
NEWSY_PATH = re.compile(r"/(news|nouvelles|announcements?|actualit[eé]s|blogue?|insights|news_items|investment_fund|press|communiques?)(/|$)", re.I)


CAREERS_HOST = re.compile(r"^https?://(careers?|carrieres?|jobs|emplois?|talent|recrutement)\.", re.I)


def real_careers_url(u):
    """Discovery sometimes lands on a news story or blog post that mentions careers. Skip those.
    A careers subdomain counts too (carrieres.optimumfinancier.com/en/available-positions)."""
    path = re.sub(r"^https?://[^/]+", "", u or "")
    last = [x for x in path.split("/") if x][-1:] or [""]
    careersy = CAREERS_PATH.search(path) or CAREERS_HOST.match(u or "")
    return bool(careersy) and not NEWSY_PATH.search(path) and last[0].count("-") <= 4


def build_sources():
    """Merge hand-verified boards with data/boards.json from discover.py. Returns [(callable, label)]."""
    seen, srcs, owner = set(), [], {}

    def add(kind, key, name, cat):
        key = [str(x) for x in key] if isinstance(key, list) else key
        k = (kind, json.dumps(key, sort_keys=True).lower())
        tenant = (kind, (key[0] if isinstance(key, list) else key).lower())
        if k in seen or kind not in FETCHERS:
            return
        if kind != "careers" and owner.get(tenant, name) != name:
            return  # e.g. Desjardins' own board listed again under "Desjardins Capital"
        owner.setdefault(tenant, name)
        seen.add(k)
        hq = name in CA_HQ
        srcs.append((lambda kind=kind, key=key, name=name, cat=cat, hq=hq: FETCHERS[kind](name, cat, hq, key), name))

    for kind, key, name, cat in MANUAL:
        add(kind, key, name, cat)
    srcs.append((nbc, "National Bank"))
    seen.add(("nbc", "nbc"))
    try:
        found = json.load(open(os.path.join(ROOT, "data", "boards.json"), encoding="utf-8"))
    except FileNotFoundError:
        found = []
    for f in found:
        name, cat = f["name"], f["cat"]
        rc = f.get("rc", False) and name not in SEED_NAMES  # directory firms we know nothing else about
        if f.get("city") and f.get("src") in ("cvca", "rc") and name not in SEED_NAMES:   # the seed list's city always wins
            FIRM_CITY.setdefault(name, f["city"])
            CA_HQ.add(name)
        if f["boards"]:
            for kind, key in f["boards"]:
                add(kind, key, name, cat)
        elif f.get("careers") and (name in CA_HQ or rc) and name not in MANUAL_NAMES and real_careers_url(f["careers"]):
            host = re.sub(r"^https?://", "", f["careers"]).split("/")[0].lower()
            if cat == "pe_vc" and re.match(r"(careers|jobs|talent)\.", host):
                continue  # VC "careers." sites are portfolio-company talent boards, not the fund's own jobs
            add("careers", f["careers"], name, cat)
    from net import linkedin, jobbank, efc
    srcs.append((linkedin, "LinkedIn sweep"))
    srcs.append((jobbank, "Job Bank sweep"))
    srcs.append((efc, "eFinancialCareers sweep"))
    return srcs
