"""
NYC & Boston tab: computer-systems-analyst-type roles in the New York and Boston areas (plus remote US), scored for a
Canadian on TN status (USMCA "Computer Systems Analyst" category). Writes docs/tn.html.

Sources, all public:
  LinkedIn            logged-out job search: New York City metro, Greater Boston, and remote US, last 30 days
  eFinancialCareers   its own search API, around New York and Boston
  Built In            Built In NYC and Built In Boston search pages
  Remotive, RemoteOK  remote job boards' public APIs (US-eligible remote roles only)
  Employer boards     Greenhouse / Lever / Ashby / Workday boards of NYC & Boston employers (data/tn_boards.json,
                      found by tn_discover.py)

Each role gets a fit score out of 10 from its title (how cleanly it maps to the TN Computer Systems Analyst category)
and from the posting itself: roles that need US citizenship or a security clearance are dropped, roles that say they
sponsor visas move up, and roles that say they won't sponsor are flagged (a TN needs no petition, so many of those
employers still hire on TN, but it is worth knowing).

  python us_tn.py              # full run
  PB_QUICK=1 python us_tn.py   # short test run
"""
import concurrent.futures as cf
import datetime as dt
import html
import json
import os
import re
import sys
import time
from zoneinfo import ZoneInfo

import requests

import reqs

ROOT = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(ROOT, "template.html")   # the same page as the Canada book, switched to this book by CONF
OUT = os.path.join(ROOT, "docs", "tn.html")
BOARDS = os.path.join(ROOT, "data", "tn_boards.json")
SEEN_PATH = os.path.join(ROOT, "data", "tn_seen.json")
READ_PATH = os.path.join(ROOT, "data", "tn_reqs.json")
QUICK = os.environ.get("PB_QUICK") == "1"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}
try:
    _NOW = dt.datetime.now(ZoneInfo("America/Toronto"))
except Exception:   # no tz database on this machine: the workflow sets TZ=America/Toronto anyway
    _NOW = dt.datetime.now()
TODAY = _NOW.date()
READ_VERSION = 2


def _text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def _age(iso):
    try:
        return max(0, (TODAY - dt.date.fromisoformat(str(iso)[:10])).days)
    except Exception:
        return None


# ------------------------------------------------------------------------------------------------ what counts
# Tracks, from the cleanest TN "Computer Systems Analyst" fit down. Order matters: the first match wins.
TRACKS = [
    ("csa", 9, re.compile(r"programmer[ /-]?analyst|analyst[ /-]?programmer|systems? developer analyst|"
                          r"applications? development .{0,20}analyst", re.I)),
    ("bsa", 9, re.compile(r"business systems? analyst|\bIT business analyst|technical business analyst|"
                          r"business (technology|applications?|intelligence systems) analyst|"
                          r"solutions? analyst|functional analyst|(erp|crm|hris|salesforce|workday|servicenow|sap|oracle|"
                          r"netsuite|d365|dynamics)\b.{0,25}\banalyst|integration analyst|applications? analyst|"
                          r"application systems? analyst|technical analyst|systems? integration analyst", re.I)),
    ("csa", 10, re.compile(r"\bsystems? analyst|computer systems|information systems analyst|"
                           r"IT analyst|technology analyst|systems analysis", re.I)),
    ("bsa", 8, re.compile(r"\bbusiness analyst|\bproduct analyst|requirements analyst|systems? (specialist|consultant)|"
                          r"servicenow (administrator|admin|developer|engineer)|salesforce (administrator|admin)|"
                          r"workday (administrator|consultant|specialist)|implementation (analyst|consultant|specialist)", re.I)),
    ("ops", 8, re.compile(r"application support|applications? (support )?engineer|production support|site reliability|\bSRE\b|"
                          r"platform engineer|devops|dev ops|devsecops|systems? engineer|support engineer|reliability engineer|"
                          r"observability|cloud (engineer|analyst|architect)|infrastructure engineer|integration engineer|"
                          r"solutions? (engineer|architect)|technical (support|operations) (engineer|analyst)|"
                          r"incident (manager|analyst)|release (engineer|manager)|middleware|application architect", re.I)),
    ("swe", 7, re.compile(r"software (engineer|developer|development engineer)|\bdeveloper\b|programmer|full[- ]?stack|"
                          r"back[- ]?end|\.net\b|\bC#|java\b|python engineer|api engineer|application engineer|"
                          r"engineer,? (backend|platform|api|integrations?)", re.I)),
]
TRACK_NAME = {"csa": "Systems analyst", "bsa": "Business & solutions analyst", "ops": "Support & reliability",
              "swe": "Software engineering"}
STACK = re.compile(r"\.net\b|\bC#|\baws\b|azure|\bsql\b|java\b|servicenow|dynatrace|kafka|terraform|python|"
                   r"fintech|banking|financial|trading|wealth|insurance|payments|capital markets", re.I)
EXCLUDE = re.compile(r"\bintern(ship)?\b|co-?op\b|\bstudent|apprentice|summer 20|\bfellow(ship)?\b|"
                     r"help ?desk|desktop support|service desk|technician|field (service|support)|"
                     r"clearance|\bTS/SCI\b|top secret|\bsecret\b|polygraph|"
                     r"nurse|clinical (?!systems|applications|informatics)|physician|pharmacist|"
                     r"sales (representative|executive|development)|account executive|recruiter|teacher|"
                     r"data entry|warehouse|driver|mechanic|electrician|hvac|"
                     r"\b(game|gameplay|graphics|firmware|embedded|hardware|fpga|asic|rf|mechanical|chemical|"
                     r"civil|structural|manufacturing|process|quality|test|validation)\s+engineer", re.I)

# ------------------------------------------------------------------------------------------------ where
NYC = re.compile(r"new york|\bNYC\b|brooklyn|manhattan|queens|bronx|staten island|long island|jersey city|hoboken|"
                 r"newark|weehawken|secaucus|morristown|parsippany|iselin|edison|princeton|new brunswick|piscataway|"
                 r"basking ridge|bridgewater|berkeley heights|florham park|summit, nj|short hills|holmdel|red bank|"
                 r"stamford|greenwich|norwalk|westport|darien|white plains|purchase, ny|\brye\b|tarrytown|harrison, ny|"
                 r"armonk|westchester|melville|garden city|uniondale|mineola|lake success|new jersey|\bNJ\b", re.I)
NOT_NYC = re.compile(r"albany|buffalo|rochester|syracuse|ithaca|binghamton|utica|schenectady|\btroy\b|"
                     r"camden|cherry hill|mount laurel|atlantic city|hartford|new haven|new london|york, pa", re.I)
BOS = re.compile(r"boston|cambridge, ma|cambridge,? massachusetts|somerville|waltham|burlington, ma|quincy|woburn|"
                 r"lexington, ma|needham|newton|framingham|marlborough|andover|wilmington, ma|bedford, ma|braintree|"
                 r"canton, ma|dedham|watertown|brookline|wellesley|natick|norwood|chelsea, ma|everett, ma|malden|"
                 r"medford|wakefield|lowell|billerica|chelmsford|westborough|marlboro|hopkinton|foxborough|"
                 r"greater boston|massachusetts|\bMA\b", re.I)
NOT_BOS = re.compile(r"springfield|worcester|pittsfield|amherst|northampton|holyoke", re.I)
REMOTE = re.compile(r"remote|anywhere|work from home|\bWFH\b", re.I)
US_ONLY = re.compile(r"^\s*(united states|usa|us|u\.s\.?)( of america)?\s*$|united states \(remote\)|remote[,\- ]+(us|usa|united states)|"
                     r"(us|usa|united states)[,\- ]+remote", re.I)
OTHER_COUNTRY = re.compile(r"canada|united kingdom|\buk\b|london|europe|emea|apac|india|germany|france|ireland|poland|"
                           r"spain|portugal|netherlands|singapore|australia|brazil|mexico|argentina|philippines|japan|"
                           r"toronto|montr[eé]al|vancouver|bengaluru|bangalore|hyderabad|pune|chennai|mumbai|gurgaon|"
                           r"gurugram|noida|dublin|berlin|paris|amsterdam|warsaw|krak[oó]w|tel aviv|israel|sydney|tokyo|"
                           r"hong kong|shanghai|beijing|seoul|bogot[aá]|s[aã]o paulo|lisbon|madrid|barcelona|zurich|"
                           r"latam|latin america", re.I)


def area_of(loc, remote_hint=False):
    """'nyc', 'bos', 'remote' or None (outside the two areas)."""
    loc = loc or ""
    if NYC.search(loc) and not (NOT_NYC.search(loc) and not re.search(r"new york, ny|new york city|nyc|manhattan", loc, re.I)):
        return "nyc"
    if BOS.search(loc) and not (NOT_BOS.search(loc) and not re.search(r"boston", loc, re.I)):
        return "bos"
    if OTHER_COUNTRY.search(loc) and not re.search(r"\b(us|usa|u\.s\.|united states)\b", loc, re.I):
        return None
    if US_ONLY.search(loc) and (remote_hint or REMOTE.search(loc)):
        return "remote"   # "United States", "Remote (US)", "US - Remote"
    if REMOTE.search(loc) and (re.search(r"\b(us|usa|u\.s\.|united states|north america|americas|worldwide|anywhere)\b", loc, re.I)
                               or re.fullmatch(r"\s*remote\s*", loc, re.I)):
        return "remote"
    return None


def track_of(title):
    for k, s, rx in TRACKS:
        if rx.search(title):
            return k, s
    return None, 0


LVL_MGR = re.compile(r"\bmanager\b|director|\bhead\b|\bVP\b|vice president|chief", re.I)
LVL_SR = re.compile(r"senior|\bsr\.?\b|\blead\b|staff|principal|\bIII\b|\bIV\b|\b(level )?[345]\b|specialist ii|expert", re.I)
LVL_JR = re.compile(r"junior|\bjr\.?\b|entry|associate\b|\bI\b|new grad|graduate|early career", re.I)


def level_of(title):
    if LVL_MGR.search(title):
        return "Manager+"
    if LVL_SR.search(title):
        return "Senior"
    if LVL_JR.search(title):
        return "Junior"
    return "Mid"


# ------------------------------------------------------------------------------------------------ the posting itself
BAR = re.compile(r"security clearance|\bclearance (is )?required|active (secret|top secret|ts/sci)|\bTS/SCI\b|polygraph|"
                 r"must be a (u\.?s\.?|united states) citizen|(u\.?s\.?|united states) citizenship (is )?required|"
                 r"requires? (u\.?s\.?|united states) citizenship|\bcitizens? only\b|green card holders? only|"
                 r"(u\.?s\.?|united states) persons? only|\bITAR\b|public trust clearance|"
                 r"only (u\.?s\.?|united states) citizens", re.I)
NOSPON = re.compile(r"(not|unable to|cannot|can ?not|will not|won't|do not|does not|is not able to|are not able to)\s+"
                    r"(be able to\s+)?(provide|offer|support|consider)?\s*(visa\s+|employment\s+|immigration\s+)?sponsor|"
                    r"without (the need for )?(current or future |now or in the future )?(visa |employment )?sponsorship|"
                    r"\bno (visa |immigration |employment )?sponsorship|sponsorship (is |will )?(not|n't) (be )?"
                    r"(available|provided|offered)|not (eligible|available) for (visa )?sponsorship", re.I)
SPON = re.compile(r"(visa|immigration|h-?1b) sponsorship (is |may be )?(available|offered|provided)|"
                  r"(will|can|may|able to|happy to|open to) (provide |offer )?(visa )?sponsor|we sponsor|"
                  r"sponsorship (is |may be )?available|\bTN (visa|status)\b|h-?1b (transfer|sponsorship)", re.I)
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*\+?\s*)?(?:years|yrs)", re.I)
PAY = re.compile(r"\$\s?(\d{2,3}(?:,\d{3})(?:\.\d+)?|\d{2,3}(?:\.\d)?\s?[kK])\s*(?:-|–|—|to)\s*\$?\s?"
                 r"(\d{2,3}(?:,\d{3})(?:\.\d+)?|\d{2,3}(?:\.\d)?\s?[kK])")
HOURLY = re.compile(r"\$\s?(\d{2,3}(?:\.\d{1,2})?)\s*(?:-|–|to)\s*\$?\s?(\d{2,3}(?:\.\d{1,2})?)\s*(?:/|per)\s*(?:hour|hr)", re.I)


def _money(s):
    s = s.replace(",", "").replace(" ", "").lower()
    v = float(s[:-1]) * 1000 if s.endswith("k") else float(s)
    return v


def pay_of(text):
    """(low, high) in dollars a year, or None."""
    for m in PAY.finditer(text or ""):
        lo, hi = _money(m.group(1)), _money(m.group(2))
        if 30000 <= lo <= hi <= 1_000_000:
            return int(lo), int(hi)
    m = HOURLY.search(text or "")
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        if 15 <= lo <= hi <= 400:
            return int(lo * 2080), int(hi * 2080)
    return None


def read_posting(text):
    text = text or ""
    yrs = [int(a) for a, b in YEARS.findall(text) if 1 <= int(a) <= 20]
    nospon = bool(NOSPON.search(text))
    return dict(ok=bool(text.strip()), bar=bool(BAR.search(text)), nospon=nospon,
                spon=(not nospon) and bool(SPON.search(text)), yrs=min(yrs) if yrs else None, pay=pay_of(text))


# ------------------------------------------------------------------------------------------------ sources
STATS = dict(li_requests=0, li_limited=0)
LI_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LI_QUERIES = [
    ("computer systems analyst", 10), ("systems analyst", 10), ("business systems analyst", 10),
    ("IT business analyst", 8), ("technical business analyst", 6), ("solutions analyst", 6), ("technical analyst", 6),
    ("application analyst", 6), ("applications systems analyst", 4), ("application support analyst", 6),
    ("production support engineer", 5), ("site reliability engineer", 5), ("platform engineer", 4),
    ("devops engineer", 4), (".NET developer", 6), ("C# developer", 5), ("java developer", 4),
    ("software engineer", 5), ("application developer", 4), ("integration engineer", 4), ("ServiceNow", 4),
    ("cloud engineer AWS", 3), ("business analyst technology", 5),
]
LI_PLACES = [("New York City Metropolitan Area", {}, "nyc"), ("Greater Boston", {}, "bos"),
             ("United States", {"f_WT": "2"}, "remote")]


def linkedin(budget=None):
    budget = budget or (150 if QUICK else 1800)
    out, seen, read = [], set(), 0
    t0 = time.time()
    s = requests.Session()
    s.headers.update(UA)
    queries = LI_QUERIES[:3] if QUICK else LI_QUERIES
    for q, pages in queries:
        for place, extra, hint in LI_PLACES:
            for start in range(0, (2 if QUICK else pages) * 10, 10):
                if time.time() - t0 > budget:
                    return out, read
                r = None
                for wait in (0, 20, 45):
                    time.sleep(wait)
                    STATS["li_requests"] += 1
                    try:
                        r = s.get(LI_URL, params={"keywords": q, "location": place, "f_TPR": "r2592000",
                                                  "start": start, **extra}, timeout=40)
                    except requests.RequestException:
                        r = None
                        continue
                    if r.status_code != 429:
                        break
                    STATS["li_limited"] += 1
                if r is None or r.status_code != 200:
                    break
                cards = re.split(r"<li>\s*<div", r.text)[1:]
                fresh = 0
                for c in cards:
                    urn = re.search(r"jobPosting:(\d+)", c)
                    title = re.search(r'base-search-card__title">(.*?)</h3>', c, re.S)
                    comp = re.search(r'base-search-card__subtitle">(.*?)</h4>', c, re.S)
                    loc = re.search(r'job-search-card__location">(.*?)</span>', c, re.S)
                    when = re.search(r'datetime="(\d{4}-\d{2}-\d{2})"', c)
                    sal = re.search(r'salary-info">(.*?)</span>', c, re.S)
                    if not (urn and title and comp):
                        continue
                    read += 1
                    jid = urn.group(1)
                    if jid in seen:
                        continue
                    seen.add(jid)
                    fresh += 1
                    out.append(dict(c=_text(comp.group(1)), t=_text(title.group(1)), l=_text(loc.group(1) if loc else ""),
                                    u=f"https://www.linkedin.com/jobs/view/{jid}/", age=_age(when.group(1)) if when else None,
                                    src="LinkedIn", hint=hint, pay=pay_of(_text(sal.group(1))) if sal else None))
                if len(cards) < 10 or not fresh:
                    break
                time.sleep(1.5)
    if not out and STATS["li_limited"]:
        raise RuntimeError("LinkedIn rate-limited the sweep")
    return out, read


EFC_URL = "https://job-search-api.efinancialcareers.com/v1/efc/jobs/search"
EFC_PLACES = [("New York, NY, USA", 40.7128, -74.0060), ("Boston, MA, USA", 42.3601, -71.0589)]
EFC_QUERIES = ["systems analyst", "business systems analyst", "business analyst", "technical analyst", "application support",
               "production support", "site reliability", "developer", "software engineer", ".net", "java", "devops"]


def efc():
    out, seen, read = [], set(), 0
    for name, lat, lng in EFC_PLACES:
        for q in EFC_QUERIES[:2] if QUICK else EFC_QUERIES:
            for page in range(1, 4):
                r = requests.get(EFC_URL, params={"q": q, "location": name, "latitude": lat, "longitude": lng,
                                                  "locationPrecision": "City", "radius": 60, "radiusUnit": "km",
                                                  "countryCode2": "US", "page": page, "pageSize": 100,
                                                  "currencyCode": "USD", "language": "en"}, headers=UA, timeout=40)
                r.raise_for_status()
                rows = r.json().get("data") or []
                for x in rows:
                    read += 1
                    if x.get("id") in seen:
                        continue
                    seen.add(x.get("id"))
                    loc = x.get("jobLocation") or {}
                    out.append(dict(c=(x.get("companyName") or x.get("clientBrandName") or "").strip(),
                                    t=(x.get("title") or "").strip(), l=loc.get("displayName") or name,
                                    u="https://www.efinancialcareers.com" + (x.get("detailsPageUrl") or ""),
                                    age=_age(x.get("postedDate")), src="eFinancialCareers",
                                    pay=pay_of(x.get("salary") or "")))
                if len(rows) < 100:
                    break
                time.sleep(0.4)
    return out, read


BI_SITES = [("https://www.builtinnyc.com", "Built In NYC", "nyc"), ("https://www.builtinboston.com", "Built In Boston", "bos")]
BI_QUERIES = ["systems analyst", "business systems analyst", "business analyst", "technical analyst", "application support",
              "site reliability engineer", "platform engineer", "devops", ".NET", "java", "software engineer",
              "solutions engineer", "integration"]
BI_AGE = re.compile(r"(\d+)\s+(hour|day|week|month)s?\s+ago|yesterday|reposted", re.I)


def builtin():
    out, seen, read = [], set(), 0
    for base, label, hint in BI_SITES:
        for q in BI_QUERIES[:2] if QUICK else BI_QUERIES:
            for page in range(1, 2 if QUICK else 4):
                r = requests.get(f"{base}/jobs", params={"search": q, "page": page}, headers=UA, timeout=40)
                if r.status_code != 200:
                    break
                cards = r.text.split('data-id="job-card"')[1:]
                for c in cards:
                    c = c[:8000]
                    m = re.search(r'href="(/job/[^"]+/(\d+))"[^>]*>(.*?)</a>', c, re.S)
                    co = re.search(r'data-id="company-title"[^>]*>\s*<span>(.*?)</span>', c, re.S)
                    if not (m and co):
                        continue
                    read += 1
                    if m.group(2) in seen:
                        continue
                    seen.add(m.group(2))
                    flat = [x.strip() for x in re.sub(r"<[^>]+>", "|", c).split("|") if x.strip()]
                    flat = [html.unescape(x) for x in flat]
                    loc = next((x for x in flat if re.search(r", USA$|^USA$|\d+ Locations", x)), "")
                    work = next((x for x in flat if re.fullmatch(r"Remote|Hybrid|In-Office|Remote or Hybrid", x)), "")
                    pay_t = next((x for x in flat if re.search(r"(Annually|Hourly)$", x)), "")
                    age = None
                    am = next((BI_AGE.search(x) for x in flat if BI_AGE.search(x)), None)
                    if am:
                        if am.group(1):
                            n, unit = int(am.group(1)), am.group(2).lower()
                            age = n if unit == "day" else 0 if unit == "hour" else n * 7 if unit == "week" else n * 30
                        else:
                            age = 1
                    pay = None
                    pm = re.match(r"(\d+(?:\.\d+)?)K?-(\d+(?:\.\d+)?)K?\s+(Annually|Hourly)", pay_t)
                    if pm:
                        lo, hi = float(pm.group(1)), float(pm.group(2))
                        if pm.group(3) == "Hourly":
                            pay = (int(lo * 2080), int(hi * 2080))
                        elif "K" in pay_t:
                            pay = (int(lo * 1000), int(hi * 1000))
                    if not loc:
                        if not work.startswith("Remote"):
                            continue   # several locations, none shown on the card: can't place it
                        loc = "USA"
                    if work.startswith("Remote") and loc == "USA":
                        loc = "Remote, USA"
                    out.append(dict(c=_text(co.group(1)), t=_text(m.group(3)), l=loc, u=base + m.group(1), age=age,
                                    src=label, hint=hint if loc not in ("USA", "Remote, USA") else None, pay=pay,
                                    work=work))
                if len(cards) < 20:
                    break
                time.sleep(0.6)
    return out, read


US_REMOTE_OK = re.compile(r"\b(us|usa|u\.s\.|united states|north america|americas|worldwide|anywhere)\b", re.I)


def remotive():
    out, read = [], 0
    for q in ["systems analyst", "business analyst", "devops", "site reliability", "software engineer", ".net", "java"][:2 if QUICK else 7]:
        r = requests.get("https://remotive.com/api/remote-jobs", params={"search": q}, headers=UA, timeout=40)
        r.raise_for_status()
        for x in r.json().get("jobs") or []:
            read += 1
            where = x.get("candidate_required_location") or ""
            if where and not US_REMOTE_OK.search(where):
                continue
            out.append(dict(c=x.get("company_name") or "", t=x.get("title") or "", l=f"Remote ({where or 'anywhere'})",
                            u=x.get("url") or "", age=_age(x.get("publication_date")), src="Remotive", hint="remote",
                            pay=pay_of(x.get("salary") or ""), text=_text(x.get("description") or "")))
        time.sleep(1)
    return out, read


def remoteok():
    r = requests.get("https://remoteok.com/api", headers=UA, timeout=40)
    r.raise_for_status()
    out, read = [], 0
    for x in r.json()[1:]:
        read += 1
        where = x.get("location") or ""
        if where and not US_REMOTE_OK.search(where):
            continue
        lo, hi = x.get("salary_min") or 0, x.get("salary_max") or 0
        out.append(dict(c=x.get("company") or "", t=x.get("position") or "", l=f"Remote ({where or 'anywhere'})",
                        u=x.get("url") or "", age=_age(x.get("date")), src="RemoteOK", hint="remote",
                        pay=(int(lo), int(hi)) if lo and hi and lo <= hi else None, text=_text(x.get("description") or "")))
    return out, read


WD_NAMES = {"manulife": "John Hancock (Manulife)", "statestreet": "State Street", "fmr": "Fidelity Investments",
            "massmutual": "MassMutual", "libertymutual": "Liberty Mutual", "bnymellon": "BNY", "citi": "Citi",
            "pru": "Prudential", "aig": "AIG", "spgi": "S&P Global", "nasdaq": "Nasdaq", "blackrock": "BlackRock",
            "massgeneralbrigham": "Mass General Brigham", "ms": "Morgan Stanley", "travelers": "Travelers",
            "metlife": "MetLife", "tiaa": "TIAA", "voya": "Voya", "pfizer": "Pfizer", "bristolmyerssquibb": "Bristol Myers Squibb",
            "akamai": "Akamai", "wellington": "Wellington Management", "thermofisher": "Thermo Fisher",
            "pwc": "PwC", "cvshealth": "CVS Health", "moodys": "Moody's", "mskcc": "Memorial Sloan Kettering",
            "nyulangone": "NYU Langone", "mountsinai": "Mount Sinai", "bostonscientific": "Boston Scientific",
            "dfci": "Dana-Farber", "bcbsma": "Blue Cross Blue Shield MA", "hartford": "The Hartford",
            "guardianlife": "Guardian Life", "nyl": "New York Life", "axa": "AXA", "ssc": "SS&C", "broadridge": "Broadridge",
            "dtcc": "DTCC", "ice": "ICE", "marshmclennan": "Marsh McLennan", "lseg": "LSEG", "mufgub": "MUFG",
            "bmo": "BMO", "td": "TD", "rbc": "RBC", "scotiabank": "Scotiabank", "cibc": "CIBC", "bnpparibas": "BNP Paribas",
            "socgen": "Societe Generale", "barclays": "Barclays", "db": "Deutsche Bank", "ubs": "UBS", "nomura": "Nomura",
            "mizuho": "Mizuho", "jefferies": "Jefferies", "lazard": "Lazard", "pimco": "PIMCO", "invesco": "Invesco",
            "franklintempleton": "Franklin Templeton", "alliancebernstein": "AllianceBernstein", "northerntrust": "Northern Trust",
            "vanguard": "Vanguard", "schwab": "Charles Schwab", "biogen": "Biogen", "vrtx": "Vertex Pharmaceuticals",
            "moderna": "Moderna", "takeda": "Takeda", "dell": "Dell", "cognizant": "Cognizant", "verizon": "Verizon",
            "nytimes": "The New York Times", "paramount": "Paramount", "nbcuniversal": "NBCUniversal", "pepsico": "PepsiCo",
            "ibm": "IBM", "capgemini": "Capgemini"}


def _pretty(tok):
    return {"ro": "Ro", "drw": "DRW", "imc": "IMC"}.get(tok, tok[:1].upper() + tok[1:])


def wd_key(b):
    return "|".join(["tn", b["name"], b["tenant"], str(b["n"]), b["site"], ""])


def board_rows(b):
    """One employer board -> rows (titles already filtered to the tracks, so we only keep what matters)."""
    kind, out = b["ats"], []
    if kind == "greenhouse":
        d = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{b['tok']}/jobs", params={"content": "true"},
                         headers=UA, timeout=60).json()
        for j in d.get("jobs") or []:
            out.append(dict(c=(j.get("company_name") or b["name"]).strip(), t=j.get("title") or "",
                            l=(j.get("location") or {}).get("name") or "", u=j.get("absolute_url") or "",
                            age=_age(j.get("updated_at")), src="Employer board", text=_text(html.unescape(j.get("content") or ""))))
    elif kind == "lever":
        d = requests.get(f"https://api.lever.co/v0/postings/{b['tok']}", params={"mode": "json"}, headers=UA, timeout=60).json()
        for j in d:
            cats = j.get("categories") or {}
            lists = " ".join((l.get("text") or "") + " " + _text(l.get("content") or "") for l in j.get("lists") or [])
            sal = j.get("salaryRange") or {}
            out.append(dict(c=_pretty(b["tok"]), t=j.get("text") or "", l=cats.get("location") or "",
                            u=j.get("hostedUrl") or "", age=(TODAY - dt.datetime.fromtimestamp((j.get("createdAt") or 0) / 1000).date()).days
                            if j.get("createdAt") else None, src="Employer board",
                            hint="remote" if (j.get("workplaceType") == "remote") else None,
                            text=(j.get("descriptionPlain") or "") + " " + lists + " " + (j.get("additionalPlain") or ""),
                            pay=(int(sal["min"]), int(sal["max"])) if sal.get("min") and sal.get("max") and sal.get("interval", "per-year-salary") == "per-year-salary" else None))
    elif kind == "ashby":
        d = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{b['tok']}", params={"includeCompensation": "true"},
                         headers=UA, timeout=60).json()
        for j in d.get("jobs") or []:
            locs = [j.get("location") or ""] + [(x.get("location") or "") for x in j.get("secondaryLocations") or []]
            comp = (j.get("compensation") or {}).get("compensationTierSummary") or ""
            out.append(dict(c=_pretty(b["tok"]), t=j.get("title") or "", l="; ".join(x for x in locs if x),
                            u=j.get("jobUrl") or "", age=_age(j.get("publishedAt")), src="Employer board",
                            hint="remote" if j.get("isRemote") and not any(NYC.search(x) or BOS.search(x) for x in locs) else None,
                            text=(j.get("descriptionPlain") or "") + " " + comp, pay=pay_of(comp)))
    elif kind == "workday":
        base = f"https://{b['tenant']}.wd{b['n']}.myworkdayjobs.com"
        if reqs.WD_USE_CACHE and reqs.wd_blocked(base):
            return reqs.wd_cached_rows(wd_key(b), TODAY)[0]
        api = f"{base}/wday/cxs/{b['tenant']}/{b['site']}/jobs"
        hdr = {**UA, "Content-Type": "application/json", "Accept": "application/json"}
        seen = set()
        terms = ["analyst New York", "analyst Boston", "engineer New York", "engineer Boston", "developer", "systems"]
        for q in terms[:2] if QUICK else terms:
            for off in range(0, 60, 20):
                try:
                    r = reqs.wd_call("POST", api, json={"limit": 20, "offset": off, "searchText": q, "appliedFacets": {}},
                                     headers=hdr, timeout=40)
                except requests.RequestException:
                    break
                posts = r.json().get("jobPostings") or []
                for p in posts:
                    u = f"{base}/{b['site']}{p.get('externalPath', '')}"
                    if u in seen:
                        continue
                    seen.add(u)
                    posted = (p.get("postedOn") or "").lower()
                    age = 0 if "today" in posted else 1 if "yesterday" in posted else \
                        int(re.search(r"(\d+)", posted).group(1)) if re.search(r"(\d+)", posted) else None
                    out.append(dict(c=WD_NAMES.get(b["tenant"], b["tenant"]), t=p.get("title") or "",
                                    l=p.get("locationsText") or "", u=u, age=age, src="Employer board"))
                if len(posts) < 20:
                    break
    return out


def boards():
    try:
        bl = json.load(open(BOARDS, encoding="utf-8"))
    except Exception:
        return [], 0, []
    if QUICK:
        bl = bl[:12]
    out, errors = [], []

    def one(b):
        try:
            return board_rows(b), None
        except Exception as e:
            return [], f"{b['name']}: {type(e).__name__}"
    with cf.ThreadPoolExecutor(10) as ex:
        for rows, err in ex.map(one, bl):
            out += rows
            if err:
                errors.append(err)
    return out, len(out), errors


# ------------------------------------------------------------------------------------------------ industry (for the map)
IND_FIN = re.compile(r"bank|capital|financ|securities|asset|invest|fund|trading|markets?\b|insur|assur|mutual|\blife\b|credit|"
                     r"payment|\bpay\b|fintech|brokerage|wealth|equity|advisors|lending|mortgage|citi\b|morgan|goldman|fidelity|"
                     r"state street|\bbny\b|jane street|point72|\baqr\b|two sigma|citadel|robinhood|affirm|brex|\bramp\b|sofi|"
                     r"chime|betterment|gemini|carta|nasdaq|\bice\b|s&p|moody|broadridge|dtcc|metlife|prudential|\baig\b|"
                     r"travelers|hancock|tiaa|guardian|new york life|blackrock|vanguard|schwab|jefferies|lazard|barclays|"
                     r"deutsche|\bubs\b|bnp|mizuho|nomura|\btd\b|\brbc\b|\bbmo\b|cibc|scotiabank|wells fargo|jpmorgan|chase|"
                     r"american express|mastercard|\bvisa\b|paypal|bloomberg|\bion\b|hudson river|\bimc\b|schonfeld|dv trading|"
                     r"clear street|alphasense|\bbill\b|plaid|stripe|marqeta|toast|mufg|ss&c|marsh|lseg|pimco|invesco|"
                     r"franklin|alliancebernstein|northern trust|wellington|voya|hartford|liberty mutual|massmutual|axa", re.I)
IND_HEALTH = re.compile(r"health|hospital|medical|medicine|clinic|pharma|therapeut|\bbio|langone|sinai|sloan|dana-farber|brigham|"
                        r"\bcvs\b|pfizer|moderna|vertex|biogen|takeda|thermo|boston scientific|oscar|zocdoc|one medical|"
                        r"pathai|\bro\b|hims|cityblock|children|\bcare\b|amylyx|genomic|diagnostic|dental|nurs", re.I)
IND_SERV = re.compile(r"consult|deloitte|accenture|kpmg|pwc|\bey\b|ernst|capgemini|cognizant|infosys|wipro|\btcs\b|tata|\bibm\b|"
                      r"slalom|epam|globant|ltimindtree|mphasis|virtusa|hexaware|staffing|recruit|talent|search partners|"
                      r"robert half|insight global|teksystems|randstad|kforce|apex|collabera|cyber ?coders|dice|"
                      r"\bllp\b|law\b|mcguirewoods|advisory", re.I)
IND_TECH = re.compile(r"software|tech|\bai\b|data|cloud|systems|labs?\b|digital|\.io|app|platform|cyber|security|network|"
                      r"datadog|mongodb|gitlab|twilio|elastic|okta|hubspot|klaviyo|braze|squarespace|etsy|peloton|duolingo|"
                      r"spotify|palantir|notion|harvey|cohere|perplexity|supabase|vanta|cursor|replit|linear|hex\b|writer|"
                      r"modal|decagon|sierra|warp|sigma|compass|seatgeek|cargurus|simplisafe|formlabs|recorded future|"
                      r"new relic|trade desk|attentive|justworks|ziprecruiter|rapid7|akamai|dell|verizon|google|microsoft|"
                      r"amazon|meta\b|apple|ibm|oracle|salesforce|adobe|intuit|whoop|commvault|juniper|pluralsight|highlevel", re.I)


def industry(company):
    for cat, rx in (("fin", IND_FIN), ("health", IND_HEALTH), ("services", IND_SERV), ("tech", IND_TECH)):
        if rx.search(company or ""):
            return cat
    return "other"


AREA_NAME = {"nyc": "New York area", "bos": "Boston area", "remote": "Remote US"}
HAVE_YEARS = 5


# ------------------------------------------------------------------------------------------------ build
CO_STOP = re.compile(r"\b(inc|corp|corporation|ltd|limited|llc|lp|plc|co|company|group|the|holdings?|na|n\.a)\b\.?", re.I)


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", CO_STOP.sub(" ", (s or "").lower())).strip()


CO_SUFFIX = re.compile(r"[,\s]+(inc\.?|incorporated|llc|l\.l\.c\.?|llp|lp|l\.p\.?|ltd\.?|limited|plc|corp\.?|corporation|"
                       r"co\.?|company)$", re.I)


def tidy_co(c):
    """'State Street Corporation' -> 'State Street', 'Wellington Management Company, LLP' -> 'Wellington Management'."""
    c, prev = (c or "").strip(), None
    while prev != c:
        prev, c = c, CO_SUFFIX.sub("", c).strip(" ,")
    return c or prev


def main():
    rows, errors, read = [], [], {}
    sources = [("LinkedIn", linkedin), ("eFinancialCareers", efc), ("Built In", builtin), ("Remotive", remotive),
               ("RemoteOK", remoteok)]
    with cf.ThreadPoolExecutor(6) as ex:
        futs = {ex.submit(fn): name for name, fn in sources}
        fb = ex.submit(boards)
        for f in cf.as_completed(list(futs) + [fb]):
            try:
                if f is fb:
                    got, n, errs = f.result()
                    errors += errs
                    name = "Employer boards"
                else:
                    got, n = f.result()
                    name = futs[f]
                rows += got
                read[name] = n
            except Exception as e:
                name = futs.get(f, "Employer boards")
                errors.append(f"{name}: {type(e).__name__}")
                print(f"  ! {name} failed: {e}", file=sys.stderr)

    # keep what is in the two areas and on one of the tracks
    kept = {}
    for j in rows:
        j["t"] = re.sub(r"\s+", " ", j.get("t") or "").strip()
        j["l"] = re.sub(r"\s+", " ", j.get("l") or "").strip()
        if not j["t"] or not re.match(r"https?://", j.get("u") or "") or EXCLUDE.search(j["t"]):
            continue
        k, base = track_of(j["t"])
        if not k:
            continue
        a = area_of(j["l"], remote_hint=j.get("hint") == "remote")
        if a is None and j.get("hint") in ("nyc", "bos") and not j["l"]:
            a = j["hint"]
        if a is None and j.get("src") == "LinkedIn" and j.get("hint") in ("nyc", "bos") and \
                re.search(r"metropolitan area|greater boston", j["l"], re.I):
            a = j["hint"]
        if a is None:
            continue
        j.update(k=k, base=base, a=a)
        # one row per seat, even when it is posted for New York and remote, or on three job sites
        key = (norm(j["c"]).split() or [""])[0] + "|" + re.sub(r"[^a-z0-9]+", " ", j["t"].lower()).strip()
        prev = kept.get(key)
        # prefer a row placed in New York / Boston, then the employer's own board, then one with pay, then the freshest
        rank = (a != "remote", j["src"] == "Employer board", bool(j.get("pay")),
                -(j.get("age") if j.get("age") is not None else 99))
        if prev is None or rank > prev["_rank"]:
            j["_rank"] = rank
            kept[key] = j
    jobs = list(kept.values())
    # one name per employer: "Wellington Management Company, LLP" and "Wellington Management" are the same firm
    for j in jobs:
        j["c"] = tidy_co(j["c"])
    by_key = {}
    for j in jobs:
        by_key.setdefault(norm(j["c"]), set()).add(j["c"])
    for j in jobs:
        j["c"] = min(by_key[norm(j["c"])], key=lambda n: (len(n), n))
    print(f"{sum(read.values())} postings read; {len(jobs)} in NYC / Boston / remote US on a systems track")

    # read each posting (cached): citizenship / clearance bars, sponsorship, years asked, pay
    try:
        cache = json.load(open(READ_PATH, encoding="utf-8"))
    except Exception:
        cache = {}
    if cache.get("_v") != READ_VERSION:
        cache = {}
    for j in jobs:
        if j.get("text"):
            cache[j["u"]] = dict(read_posting(j["text"]), d=TODAY.isoformat())
    todo = [j for j in jobs if j["u"] not in cache]
    li = sorted((j for j in todo if "linkedin.com" in j["u"]), key=lambda j: (-j["base"], j.get("age") or 99))
    rest = [j for j in todo if "linkedin.com" not in j["u"]][: 60 if QUICK else 900]

    def one(j):
        try:
            return j["u"], read_posting(reqs.description(j["u"]))
        except Exception:
            return j["u"], None
    with cf.ThreadPoolExecutor(10) as ex:
        for u, r in ex.map(one, rest):
            if r and r["ok"]:
                cache[u] = dict(r, d=TODAY.isoformat())
    t0, limited, li_read = time.time(), 0, 0
    for j in li:
        if limited >= 3 or time.time() - t0 > (90 if QUICK else 1200):
            break
        try:
            r = read_posting(reqs.description(j["u"]))
            if r["ok"]:
                cache[j["u"]] = dict(r, d=TODAY.isoformat())
                li_read += 1
        except Exception as e:
            if "429" in str(e):
                limited += 1
        time.sleep(1.2)
    live = {j["u"] for j in jobs}
    cache = {u: r for u, r in cache.items() if u in live}
    cache["_v"] = READ_VERSION
    os.makedirs(os.path.dirname(READ_PATH), exist_ok=True)
    json.dump(cache, open(READ_PATH, "w", encoding="utf-8"), indent=0, sort_keys=True)
    reqs.wd_save_wanted(os.path.join(ROOT, "data", "wd_wanted_tn.json"))

    # score
    final, barred = [], 0
    for j in jobs:
        r = cache.get(j["u"]) or {}
        if r.get("bar"):
            barred += 1
            continue
        s = j["base"]
        stack = bool(STACK.search(j["t"]))
        if stack and s < 10:
            s += 1
        v = "spon" if r.get("spon") else "nospon" if r.get("nospon") else ""
        if v == "spon":
            s += 1
        elif v == "nospon":
            s -= 1
        lv = level_of(j["t"])
        if lv in ("Junior", "Manager+"):   # the profile is ~5 years as an individual contributor: mid and senior fit best
            s -= 1
        if (r.get("yrs") or 0) >= 10:      # asks for a decade or more
            s -= 1
        s = max(1, min(10, s))
        pay = j.get("pay") or (tuple(r["pay"]) if r.get("pay") else None)
        yrs = r.get("yrs")
        # the Canada book's row shape, so both books share one page (template.html)
        final.append(dict(s=s, c=j["c"], cat=industry(j["c"]), t=j["t"], l=j["l"], u=j["u"], a=j.get("age"), m=True, w="",
                          o="" if j["src"] == "Employer board" else j["src"], g=TRACK_NAME[j["k"]].lower(), lv=lv,
                          k=j["k"], st=j["k"], ad=None, tm=False, ev=False, pv="", ct=AREA_NAME[j["a"]], ar=j["a"],
                          r=dict(y=yrs, gap=yrs - HAVE_YEARS, h=HAVE_YEARS) if yrs is not None else None,
                          v=v, p=list(pay) if pay else None, rd=bool(r)))

    # new = first seen today
    try:
        seen = json.load(open(SEEN_PATH, encoding="utf-8"))
    except Exception:
        seen = {}
    first_run = not seen
    for j in final:
        seen.setdefault(j["u"], TODAY.isoformat())
        fs = dt.date.fromisoformat(seen[j["u"]])
        j["n"] = (not first_run) and fs == TODAY and (j["a"] is None or j["a"] <= 2)
        if j["a"] is None and not first_run:
            j["a"] = (TODAY - fs).days
    seen = {u: d for u, d in seen.items() if u in live or (TODAY - dt.date.fromisoformat(d)).days < 60}
    json.dump(seen, open(SEEN_PATH, "w", encoding="utf-8"), indent=0, sort_keys=True)

    # best fit first; on a tie: New York / Boston before remote, a stated pay range, then the freshest
    final.sort(key=lambda j: (-j["s"], j["ar"] == "remote", not j["p"], j["a"] if j["a"] is not None else 999))
    for i, j in enumerate(final):
        j["r"] = i
    if not final:
        raise SystemExit("no roles at all this run; keeping the previous page")
    edition = "morning" if _NOW.hour < 11 else "midday" if _NOW.hour < 17 else "evening"
    meta = dict(run=TODAY.strftime("%a %d %b %Y"), iso=TODAY.isoformat(), at=_NOW.strftime("%H:%M"), edition=edition,
                slot=os.environ.get("PB_SLOT") or f"{TODAY.isoformat()}-h{_NOW.hour // 2 * 2:02d}", read=read, errors=errors, barred=barred, boards=len(json.load(open(BOARDS, encoding="utf-8"))) if os.path.exists(BOARDS) else 0,
                firms=len({j["c"] for j in final}), li=STATS, li_read=li_read, wd=dict(reqs.WD_STATS))
    page = open(TEMPLATE, encoding="utf-8").read()
    payload = json.dumps({"meta": meta, "jobs": final, "alive": sorted(live)}, ensure_ascii=True).replace("<", "\\u003c")
    page = page.replace("/*__DATA__*/null", payload).replace("/*__CONF__*/null", '{"mode": "tn"}')
    page = page.replace("<title>Position Book</title>", "<title>NYC &amp; Boston · Position Book</title>")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    open(OUT, "w", encoding="utf-8").write(page)
    print(f"{len(final)} roles on the page ({barred} dropped for citizenship / clearance), "
          f"{sum(j['v'] == 'spon' for j in final)} say they sponsor, {sum(j['v'] == 'nospon' for j in final)} say they don't, "
          f"{sum(bool(j['p']) for j in final)} with pay; sources read: {read}")
    if errors:
        print("failures:", ", ".join(errors))


if __name__ == "__main__":
    main()
