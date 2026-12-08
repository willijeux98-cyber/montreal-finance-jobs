"""
Finds the public job boards of NYC- and Boston-area employers for the NYC & Boston tab (us_tn.py).

Each candidate below is a guess at an employer's board on Greenhouse, Lever, Ashby or Workday. This script asks each
board for its postings and keeps the ones that answer and list at least one role in New York, New Jersey,
Connecticut, Massachusetts or remote US. The result goes to data/tn_boards.json; us_tn.py reads those boards on
every run. Re-run it now and then (python tn_discover.py) to pick up new employers.
"""
import concurrent.futures as cf
import json
import os
import re

import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "data", "tn_boards.json")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126 Safari/537.36", "Accept": "application/json"}
AREA = re.compile(r"new york|\bNYC\b|brooklyn|manhattan|queens|jersey city|hoboken|newark|\bNJ\b|new jersey|stamford|"
                  r"greenwich|norwalk|white plains|connecticut|\bCT\b|\bNY\b|boston|cambridge|somerville|waltham|"
                  r"burlington|quincy|woburn|lexington|needham|newton|framingham|massachusetts|\bMA\b|"
                  r"remote|united states|\bUSA?\b", re.I)

# --- candidates: employers with sizeable NYC / Boston tech or IT teams (any industry) --------------------------------
GREENHOUSE = """datadog mongodb squarespace etsy peloton betterment oscar flatironhealth justworks dataminr braze seatgeek
urbancompass vimeo zocdoc toast hubspot hubspotjobs klaviyo draftkings rapid7 simplisafe ezcater formlabs pathai cybereason
point72 twosigma janestreet hudsonrivertrading wehrtyou virtu tradeweb affirm nerdwallet gemini paxos chainalysis
moderntreasury robinhood sofi chime plaid brex attentive cityblock ro hims noom headway capitalrx schrodinger unqork
sigmacomputing clearstreet imc optiver akunacapital carta addepar wealthfront cloudflare twilio okta elastic gitlab
newrelic grubhub olo yext digitalocean liveramp intapp cargurus recordedfuture bitsight drift hopper flywire everquote
ginkgobioworks takeda wayfair mathworks akamai onemedical nuna doubleverify integralads taboola outbrain payoneer
riskified lemonade oscarhealth enigma rokt fanatics betterup grammarly ziprecruiter tripadvisor coursera duolingo
movableink catchpoint thetradedesk pagerduty sprinklr bitly kensho spglobal pdtpartners citadelsecurities citadel
greylock mlp millenniumadvisors schonfeld balyasny dvtrading clearwatersecurities bridgewater aqr wellington
alphasense iex nasdaq ice tradestation ssctechnologies broadridge fiserv jpmorgan blackstone kkr apollo carlyle
bain bcg mckinsey ey kpmg deloitte pwc accenture cognizant infosys wipro tcs capgemini slalom thoughtworks
epam globant ness virtusa hexaware ltimindtree mphasis ust""".split()
LEVER = """palantir whoop attentive cityblock ro hopper spotify plaid kpmg neuralink zocdoc mediaocean drw
jumptrading kalshi bolt sheertex sevenrooms nomi greenlight pagaya ramp""".split()
ASHBY = """ramp notion linear mercury retool vanta clay harvey hebbia modal deel runway sierra decagon glean
writer cohere perplexity hex dbt cursor anysphere replit vercel supabase posthog warp""".split()
# Workday: (tenant, data-center number, site)
WORKDAY = [
    ("manulife", 3, "MFCJH_Jobs"), ("statestreet", 1, "Global"), ("fmr", 1, "FidelityCareers"),
    ("massmutual", 1, "MassMutual"), ("libertymutual", 5, "LMI"), ("bnymellon", 1, "BNY_Careers"),
    ("citi", 5, "2"), ("pru", 5, "Careers"), ("aig", 1, "aig"), ("spgi", 5, "SPGI_Careers"),
    ("nasdaq", 1, "Global_External_Site"), ("blackrock", 1, "BlackRock_Professional"),
    ("massgeneralbrigham", 1, "MGBExternal"), ("ms", 5, "External"), ("travelers", 5, "External"),
    ("metlife", 1, "External"), ("tiaa", 1, "Search"), ("voya", 1, "VoyaJobs"), ("pfizer", 1, "PfizerCareers"),
    ("bristolmyerssquibb", 5, "BMS"), ("akamai", 1, "akamaicareers"), ("wellington", 5, "External"),
    ("thermofisher", 5, "ThermoFisherCareers"), ("pwc", 3, "Global_Experienced_Careers"),
    ("cvshealth", 1, "CVS_Health_Careers"), ("moodys", 5, "External"), ("mskcc", 1, "MSKCareers"),
    ("nyulangone", 1, "NYULangone"), ("mountsinai", 1, "MountSinai"), ("bostonscientific", 1, "BSC"),
    ("dfci", 1, "DFCI"), ("bcbsma", 1, "Careers"), ("pointclickcare", 3, "PointClickCare"),
    ("hartford", 5, "Careers_External"), ("guardianlife", 5, "Guardian-Life-Careers"), ("nyl", 1, "NYL"),
    ("axa", 3, "AXA_Careers"), ("ssc", 1, "SSCTechnologies"), ("broadridge", 5, "Careers"),
    ("dtcc", 1, "DTCC_External_Career_Site"), ("ice", 1, "ICE"), ("marshmclennan", 1, "MMC"),
    ("lseg", 3, "Careers"), ("mufgub", 1, "MUFG-Careers"), ("bmo", 3, "External"), ("td", 3, "TD_Bank_Careers"),
    ("rbc", 3, "RBC_Careers"), ("scotiabank", 3, "2"), ("cibc", 3, "search"), ("bnpparibas", 3, "Careers"),
    ("socgen", 3, "SG_Careers"), ("barclays", 3, "External_Career_Site_Barclays"), ("db", 3, "DBWebsite"),
    ("ubs", 3, "UBS_Careers"), ("nomura", 1, "Nomura_Americas"), ("mizuho", 1, "mizuhoamericas"),
    ("jefferies", 1, "JefferiesCareers"), ("lazard", 1, "LazardCareers"), ("pimco", 1, "pimco-careers"),
    ("invesco", 1, "IVZ"), ("franklintempleton", 5, "Primary-External-1"), ("alliancebernstein", 1, "alliancebernsteincareers"),
    ("northerntrust", 1, "northerntrust"), ("vanguard", 5, "vanguard_external"), ("schwab", 5, "SchwabCareers"),
    ("biogen", 5, "external"), ("vrtx", 501, "vertex_careers"), ("moderna", 1, "M_tx"), ("takeda", 3, "External"),
    ("dell", 1, "External"), ("cognizant", 1, "Cognizant_Careers"), ("verizon", 12, "verizon-careers"),
    ("nytimes", 5, "NYT"), ("paramount", 5, "Paramount"), ("nbcuniversal", 5, "NBCUCareers"),
    ("pepsico", 5, "PepsiCoCareers"), ("ibm", 1, "IBM"), ("capgemini", 3, "Capgemini_Careers"),
]


def gh(tok):
    r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{tok}/jobs", headers=UA, timeout=25)
    if r.status_code != 200:
        return None
    jobs = r.json().get("jobs") or []
    name = ((jobs[0].get("company_name") if jobs else None) or tok)
    return name, sum(bool(AREA.search((j.get("location") or {}).get("name") or "")) for j in jobs)


def lv(tok):
    r = requests.get(f"https://api.lever.co/v0/postings/{tok}?mode=json", headers=UA, timeout=25)
    if r.status_code != 200 or not isinstance(r.json(), list):
        return None
    jobs = r.json()
    return tok, sum(bool(AREA.search((j.get("categories") or {}).get("location") or "")) for j in jobs)


def ab(tok):
    r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{tok}", headers=UA, timeout=25)
    if r.status_code != 200:
        return None
    jobs = r.json().get("jobs") or []
    return tok, sum(bool(AREA.search(j.get("location") or "") or j.get("isRemote")) for j in jobs)


def wd(tenant, n, site):
    api = f"https://{tenant}.wd{n}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
    hits = 0
    for q in ("New York", "Boston"):
        r = requests.post(api, json={"limit": 20, "offset": 0, "searchText": q, "appliedFacets": {}},
                          headers={**UA, "Content-Type": "application/json"}, timeout=25)
        if r.status_code != 200:
            return None
        hits += sum(bool(AREA.search(p.get("locationsText") or "")) for p in r.json().get("jobPostings") or [])
    return tenant, hits


def main():
    found = []

    def run(kind, fn, arg):
        try:
            res = fn(*arg) if isinstance(arg, tuple) else fn(arg)
        except Exception:
            return None
        if not res or not res[1]:
            return None
        name, hits = res
        row = dict(ats=kind, name=name, area_jobs=hits)
        if kind == "workday":
            row.update(tenant=arg[0], n=arg[1], site=arg[2])
        else:
            row["tok"] = arg
        return row

    tasks = ([("greenhouse", gh, t) for t in dict.fromkeys(GREENHOUSE)] + [("lever", lv, t) for t in dict.fromkeys(LEVER)]
             + [("ashby", ab, t) for t in dict.fromkeys(ASHBY)] + [("workday", wd, w) for w in WORKDAY])
    # On GitHub, Workday's US hosts refuse every probe (Cloudflare), so they can't be re-checked from there: keep the
    # ones already on the list as they are (the PC fetches their roles, see wd_local.py).
    kept_wd = []
    if os.environ.get("GITHUB_ACTIONS") == "true":
        try:
            kept_wd = [r for r in json.load(open(OUT, encoding="utf-8")) if r["ats"] == "workday" and str(r["n"]) != "10"]
        except Exception:
            kept_wd = []
        tasks = [t for t in tasks if not (t[0] == "workday" and str(t[2][1]) != "10")]
    with cf.ThreadPoolExecutor(12) as ex:
        for row in ex.map(lambda a: run(*a), tasks):
            if row:
                found.append(row)
    have = {(r["tenant"], r["site"]) for r in found if r["ats"] == "workday"}
    found += [r for r in kept_wd if (r["tenant"], r["site"]) not in have]
    found.sort(key=lambda r: (-r["area_jobs"], r["name"].lower()))
    try:
        before = len(json.load(open(OUT, encoding="utf-8")))
    except Exception:
        before = 0
    if before and len(found) < before * 0.6:   # a bad network day, not 40% of employers vanishing: keep the old list
        raise SystemExit(f"only {len(found)} boards answered (had {before}); keeping data/tn_boards.json as it was")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(found, open(OUT, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
    by = {}
    for r in found:
        by[r["ats"]] = by.get(r["ats"], 0) + 1
    print(f"{len(found)} of {len(tasks)} candidate boards answer with NYC/Boston/remote-US roles: {by}")


if __name__ == "__main__":
    main()
