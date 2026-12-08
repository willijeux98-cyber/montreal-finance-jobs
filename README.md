# Position Book

Every analyst-level seat in Canadian high finance, pulled from each firm's own hiring system, placed in its city, scored against one profile and ranked every two hours.

- `fetch.py` pulls, filters and scores postings, then writes `docs/index.html`.
- `template.html` is the page design (light, one page: hero, city picker, seat filters, the list, the firm map, the pipeline).
- `data/seen.json` remembers when each posting first appeared, so new ones get flagged.
- `.github/workflows/clock.yml` starts it every two hours from 6 am to midnight, Montreal time (nine builds a day).
  GitHub's own timer skipped most scheduled runs, so the clock waits for each slot itself, starts both books, then
  starts itself again; an hourly schedule only restarts the chain if it ever stops.

## What makes the book
- **Seats:** private equity and VC, hedge funds, asset and pension investing, investment banking, sales and trading, credit, research, real assets, corporate development and deal advisory, quant and investment risk. Corporate and retail banking, operations, compliance and other support seats are dropped.
- **Level:** analyst level only. No manager, director or VP titles, no internships, and nothing whose posting asks for more than three years of experience.
- **Where:** anywhere in Canada. Each role gets a city (Toronto, Montréal, Vancouver, Calgary, Ottawa and every other city that turns up), or "multi-city / remote". Roles outside Canada are dropped.
- **Score:** out of 10, from the firm, the seat and what the posting itself asks for against the profile in `fetch.py` (`PROFILE`). 6 and above are listed (6 is a long shot).

## Coverage
- `firms_seed.py`: hand-picked Canadian employers with their head-office city (pensions, PE, VC, hedge funds, asset managers, banks and dealers, M&A boutiques, deal advisory, real estate investors, corporate M&A teams).
- `directories.py`: every CVCA member (PE, VC, family offices, private debt, M&A boutiques, with website and city) and every PMAC member firm (portfolio managers, used to recognise small asset managers).
- `rc_directory.py`: every Réseau Capital member and investor with a website.
- `discover.py` + `clean_boards.py`: read each firm's site and careers pages, find its real job board (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, BambooHR, Workable, Recruitee, Rippling, Jobvite, Teamtailor, UKG...), drop portfolio-company boards. Firms with no job system get their careers page watched directly.
- `net.py`: LinkedIn (entry and associate level, all of Canada), eFinancialCareers and the federal Job Bank, for firms the boards don't cover.
- `.github/workflows/weekly-discover.yml` refreshes the directories and re-runs discovery every Monday.

## NYC & Boston tab (`docs/tn.html`)
A second page for computer-systems-analyst-type roles in the New York and Boston areas plus remote US, scored for a
Canadian on TN status (USMCA "Computer Systems Analyst" category).
- `us_tn.py` reads LinkedIn (NYC metro, Greater Boston, remote US), eFinancialCareers, Built In NYC and Built In
  Boston, Remotive, RemoteOK and the Greenhouse / Lever / Ashby / Workday boards in `data/tn_boards.json`, keeps the
  systems tracks (systems analyst, business and solutions analyst, support and reliability, software), reads each
  posting (cached in `data/tn_reqs.json`) and writes `docs/tn.html` from the same `template.html` as the Canada book
  (switched to this book by `CONF = {"mode": "tn"}`), so both pages share one design.
- Score out of 10: the title's track (systems analyst 10, programmer and business-systems analyst 9, business analyst
  and support / SRE 8, software 7), +1 for the profile's stack or finance in the title, +1 when the posting says it
  sponsors visas, -1 when it says it won't, -1 for junior or manager titles, -1 for 10+ years asked. Postings that
  need US citizenship or a security clearance are dropped.
- `tn_discover.py` re-checks the employer boards (Mondays, in the weekly discovery job).
- `.github/workflows/tn.yml` builds it, started by the same clock on the same two-hour slots.

## Workday boards come from the owner's PC
Since mid-November 2026 Cloudflare in front of Workday's US hosts (wd1, wd3, wd5...) refuses GitHub's servers, which
cut RBC, TD, BMO, CIBC, Manulife, Sun Life, PSP, OMERS, Ontario Teachers, Brookfield, Blackstone, BlackRock and others
out of both books. A home connection is answered normally, so:
- `wd_local.py` runs on the PC every two hours (Windows scheduled task "Position Book - Workday", 05:40 to 23:40) from
  its own clone (`C:\Users\Willi\PositionBook-Workday`, marked by a `.wd-clone` file). It pulls every blocked Workday
  board for both books plus the posting texts the last builds asked for (`data/wd_wanted_*.json`), and pushes
  `data/wd_cache.json`. Its log is `logs/wd_local.log` in that clone.
- On GitHub, `sources.py` / `us_tn.py` / `reqs.py` read those boards from `data/wd_cache.json` (fetches older than five
  days count as missing; the Canada book then keeps the board's last rows). Workday's Canadian host (wd10: CDPQ, CPP
  Investments...) still answers GitHub and is read live.

## Run it locally
```
pip install -r requirements.txt
python fetch.py            # a full build
PB_QUICK=1 python fetch.py # a short LinkedIn / eFinancialCareers / Job Bank sweep, for testing
```
