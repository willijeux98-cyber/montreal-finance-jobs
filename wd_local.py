"""
Fetch the Workday boards GitHub can't reach, from this PC, and push them to the repo for the next builds.

Since mid-November 2026 Cloudflare in front of Workday's US hosts (wd1, wd3, wd5...) refuses GitHub's servers, which
cut RBC, TD, BMO, Manulife, PSP, OMERS, Ontario Teachers, Brookfield and many more out of the books. A home connection
is answered normally. So a Windows scheduled task runs this every two hours (05:40 to 23:40, before each build slot):

  1. brings its own clone up to date with main (it never touches your working copy: it refuses to run without the
     .wd-clone marker file in its folder),
  2. pulls every blocked Workday board for both books, and the text of the postings the last builds asked for
     (data/wd_wanted_ca.json, data/wd_wanted_tn.json),
  3. writes data/wd_cache.json and pushes it. On GitHub, reqs.py / sources.py / us_tn.py read the boards from it.

If the PC is off, the builds use the last fetch for up to reqs.WD_MAX_AGE days, then keep each board's last rows.
"""
import concurrent.futures as cf
import datetime as dt
import json
import os
import subprocess
import sys
import time
import traceback

ROOT = os.path.dirname(os.path.abspath(__file__))
os.environ["PB_WD_GAP"] = "0.3"          # a home connection isn't throttled; stay polite anyway
os.environ.pop("GITHUB_ACTIONS", None)   # always fetch live here
LOG = os.path.join(ROOT, "logs", "wd_local.log")
CACHE = os.path.join(ROOT, "data", "wd_cache.json")
MAX_TEXTS = 600                          # posting texts fetched per run (the rest wait for the next run)
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
RUN_LIMIT = 45 * 60                      # a run normally takes 8-22 minutes
# Right after the PC wakes, the network can be half up and a request can hang forever (a DNS lookup has no
# timeout). One hung run blocked every later run on 9 Dec 2026, so: every socket gets a timeout, git never waits
# for a login prompt, and a watchdog ends the run if it goes past RUN_LIMIT.
import socket
import threading
socket.setdefaulttimeout(60)
GIT_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    try:
        old = open(LOG, encoding="utf-8").read().splitlines()[-400:]
    except Exception:
        old = []
    open(LOG, "w", encoding="utf-8").write("\n".join(old + [line]) + "\n")


def git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, creationflags=NO_WINDOW,
                       env=GIT_ENV, timeout=180)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()[:300]}")
    return r.stdout


def fetch_all():
    import reqs
    import sources
    import us_tn
    today = dt.date.today()
    try:
        old = json.load(open(CACHE, encoding="utf-8"))
    except Exception:
        old = {}
    lists, failed = {}, []

    jobs = []
    # the Canada book's own source list (hand-picked boards + data/boards.json, deduplicated), so the keys match
    for fn, label in sources.build_sources():
        d = getattr(fn, "__defaults__", None) or ()
        if len(d) == 5 and d[0] == "workday":
            _, key, name, cat, hq = d
            tenant, n, site = key[0], int(key[1]), key[2]
            if reqs.wd_blocked(f"https://{tenant}.wd{n}.myworkdayjobs.com"):
                jobs.append((sources.wd_key("ca", name, tenant, n, site),
                             lambda a=(name, cat, hq, tenant, n, site): sources.workday(*a)))
    for b in json.load(open(os.path.join(ROOT, "data", "tn_boards.json"), encoding="utf-8")):
        if b["ats"] == "workday" and reqs.wd_blocked(f"https://{b['tenant']}.wd{b['n']}.myworkdayjobs.com"):
            jobs.append((us_tn.wd_key(b), lambda b=b: (us_tn.board_rows(b), None)))

    import fetch   # the Canada book's title and location filters (importing it builds nothing)

    def useful(book, r):
        """Only rows the book could show: the rest would be dropped on GitHub anyway, and keep the file small."""
        if book == "tn":
            t, l = r.get("t") or "", r.get("l") or ""
            return bool(t) and not us_tn.EXCLUDE.search(t) and us_tn.track_of(t)[0] and us_tn.area_of(l) is not None
        j = dict(r, t0=r.get("t") or "", t=fetch.clean_title(r.get("t") or ""))
        return bool(j["t"]) and not fetch.title_out(j) and fetch.keep_location(j)

    def one(job):
        key, fn = job
        try:
            rows, total = fn()
            book = key.split("|")[0]
            # the posting date, not its age, so an unchanged posting stays the same line from one run to the next
            rows = [dict({k: v for k, v in r.items() if k not in ("text", "age")},
                         pd=(today - dt.timedelta(days=r["age"])).isoformat() if r.get("age") is not None else None)
                    for r in rows if useful(book, r)]
            return key, dict(d=today.isoformat(), total=total if total is not None else len(rows), rows=rows), None
        except Exception as e:
            return key, None, f"{key}: {type(e).__name__} {str(e)[:120]}"
    with cf.ThreadPoolExecutor(6) as ex:
        for key, entry, err in ex.map(one, jobs):
            if entry:
                lists[key] = entry
            else:
                failed.append(err)
                if key in (old.get("lists") or {}):
                    lists[key] = old["lists"][key]      # keep the last good fetch; the builds age it out

    wanted = set()
    for name in ("wd_wanted_ca.json", "wd_wanted_tn.json"):
        try:
            wanted |= set(json.load(open(os.path.join(ROOT, "data", name), encoding="utf-8")))
        except Exception:
            pass
    old_desc = old.get("desc") or {}
    desc = {u: t for u, t in old_desc.items() if u in wanted}
    todo = [u for u in sorted(wanted) if u not in desc and reqs.wd_blocked(u)][:MAX_TEXTS]

    def text(u):
        try:
            return u, reqs.description(u)[:20000]
        except Exception:
            return u, None
    with cf.ThreadPoolExecutor(6) as ex:
        for u, t in ex.map(text, todo):
            if t is not None:
                desc[u] = t
    return dict(at=dt.datetime.now().isoformat(timespec="minutes"), lists=lists, desc=desc,
                failed=failed, stats=dict(reqs.WD_STATS)), len(jobs), len(todo)


def write(cache):
    # one board per line, so git stores each run as a small change
    with open(CACHE, "w", encoding="utf-8") as fh:
        fh.write('{"at": %s, "failed": %s, "stats": %s,\n"lists": {\n' % (
            json.dumps(cache["at"]), json.dumps(cache["failed"]), json.dumps(cache["stats"])))
        fh.write(",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False, sort_keys=True)}"
                            for k, v in sorted(cache["lists"].items())))
        fh.write('},\n"desc": {\n')
        fh.write(",\n".join(f"{json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(cache["desc"].items())))
        fh.write("}}\n")


def main():
    if not os.path.exists(os.path.join(ROOT, ".wd-clone")):
        sys.exit("wd_local.py only runs in its own clone (a folder with a .wd-clone file); it resets that folder to main.")
    t0 = time.time()
    git("config", "user.name", "position-book-pc")                        # this clone only: commits and rebases
    git("config", "user.email", "position-book-bot@users.noreply.github.com")
    git("fetch", "-q", "origin")
    git("reset", "-q", "--hard", "origin/main")
    cache, boards, texts = fetch_all()
    write(cache)
    json.load(open(CACHE, encoding="utf-8"))   # never push a file the builds can't read
    rows = sum(len(e["rows"]) for e in cache["lists"].values())
    msg = (f"{len(cache['lists'])}/{boards} boards, {rows} roles, {len(cache['desc'])} posting texts "
           f"({texts} asked for), {len(cache['failed'])} failed, {round(time.time() - t0)} s")
    git("add", "data/wd_cache.json")
    if not git("status", "--porcelain", "data/wd_cache.json").strip():
        log("no change: " + msg)
        return
    git("commit", "-q", "-m", f"Workday boards from the PC: {msg} [skip ci]")
    for i in range(3):
        try:
            git("pull", "-q", "--rebase", "-X", "theirs", "origin", "main")
            git("push", "-q", "origin", "HEAD:main")
            log("pushed: " + msg)
            return
        except Exception as e:
            try:
                git("rebase", "--abort")
            except Exception:
                pass
            if i == 2:
                raise
            time.sleep(15)


def watchdog():
    log(f"FAILED: still running after {RUN_LIMIT // 60} minutes; stopped so the next run can start")
    os._exit(3)


if __name__ == "__main__":
    t = threading.Timer(RUN_LIMIT, watchdog)
    t.daemon = True
    t.start()
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        log("FAILED: " + traceback.format_exc().strip().replace("\n", " | ")[-1200:])
        sys.exit(1)
