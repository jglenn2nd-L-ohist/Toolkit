#!/usr/bin/env python3
"""
jsa_store.py — one storage layer for every writer (email scraper, proactive scraper, backfill).

Fixes the two-writers problem: every write re-reads the latest file, merges, and
retries on a SHA conflict instead of overwriting whoever wrote last.

Data repo is set by env var JSA_DATA_REPO so moving to a private repo is a one-line change.
"""

import os, re, json, base64, time, urllib.request, urllib.error
from datetime import datetime, timezone

DATA_REPO    = os.environ.get('JSA_DATA_REPO', 'jglenn2nd-L-ohist/Toolkit')
JOBS_FILE    = 'jsa_jobs.json'
REJECTS_FILE = 'jsa_rejects.json'
REJECTS_KEEP = 1500          # rolling window of DETAILED rejects, for auditing
SEEN_FILE    = 'jsa_seen.json'
SEEN_KEEP    = 20000         # 12-01: rejected job IDs remembered (~2 weeks of runs). Before this,
                             # only the last 1,500 rejects were remembered, less than one day's run,
                             # so yesterday's rejects were re-checked and re-counted every day.
STATS_KEEP   = 60


def _api(path):
    return f'https://api.github.com/repos/{DATA_REPO}/contents/{path}'


NET_TIMEOUT = 30   # seconds; without this a stalled connection hangs the run forever


def _req(token, url, method='GET', body=None, attempts=3):
    """GitHub API call with a timeout and retries on network blips / 5xx.
    4xx errors (401, 403, 404, 409) are raised immediately — retrying won't fix them."""
    for i in range(attempts):
        req = urllib.request.Request(url, method=method,
            data=json.dumps(body).encode() if body else None,
            headers={'Authorization': f'token {token}', 'Accept': 'application/vnd.github.v3+json',
                     'Content-Type': 'application/json', 'User-Agent': 'JSA'})
        try:
            with urllib.request.urlopen(req, timeout=NET_TIMEOUT) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code >= 500 and i < attempts - 1:
                print(f'  GitHub {e.code}, retrying ({i + 1}/{attempts - 1})', flush=True)
                time.sleep(5 * (i + 1)); continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            if i < attempts - 1:
                print(f'  network error ({e}), retrying ({i + 1}/{attempts - 1})', flush=True)
                time.sleep(5 * (i + 1)); continue
            raise


def _raw(token, url):
    """File body via the raw media type: works for files over GitHub's 1 MB JSON limit."""
    req = urllib.request.Request(url, headers={'Authorization': f'token {token}', 'User-Agent': 'JSA',
                                                'Accept': 'application/vnd.github.raw'})
    with urllib.request.urlopen(req, timeout=NET_TIMEOUT) as r:
        return r.read().decode('utf-8')


def read(token, path, default):
    try:
        meta = _req(token, _api(path))
        if meta.get('content'):
            return json.loads(base64.b64decode(meta['content']).decode('utf-8')), meta['sha']
        # Over 1 MB the API sends the sha but no content — fetch the body separately.
        return json.loads(_raw(token, _api(path))), meta['sha']
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return default, None
        raise


def write(token, path, data, sha, message):
    body = {'message': message,
            'content': base64.b64encode(json.dumps(data, separators=(',', ':')).encode()).decode()}  # compact: ~35% smaller
    if sha:
        body['sha'] = sha
    return _req(token, _api(path), 'PUT', body)['content']['sha']


# ── KEYS ──────────────────────────────────────────────────
def url_key(j):
    url = (j.get('url') or '').strip().lower().rstrip('/')
    m = re.search(r'/jobs/view/(?:[^/?]*-)?(\d{6,})', url) or re.search(r'currentjobid=(\d+)', url)
    if m:
        return f'linkedin:{m.group(1)}'
    # 12-21: Indeed and Glassdoor keep the job's ID in the query string. Cutting at '?' gave
    # every Indeed job the same identity, so one removed Indeed job blocked all of them.
    m = re.search(r'indeed\.com.*[?&]jk=([0-9a-z]+)', url)
    if m:
        return f'indeed:{m.group(1)}'
    m = re.search(r'indeed\.com.*[?&]ad=([^&#]{8,60})', url)
    if m:
        return f'indeed-ad:{m.group(1)}'
    m = re.search(r'glassdoor\.com.*[?&](?:joblistingid|jl)=(\d+)', url)
    if m:
        return f'glassdoor:{m.group(1)}'
    return url.split('?')[0]


_CO_SUFFIX = r'\b(the|inc|llc|pllc|llp|lp|ltd|plc|corp|corporation|co|company|p a|pa)\b'
DISMISS_DAYS = 90   # a removed company+title stays blocked this long (catches reposts with new IDs)


def norm_company(c):
    c = re.sub(r'[^a-z0-9]+', ' ', (c or '').lower())
    return re.sub(r'\s+', ' ', re.sub(_CO_SUFFIX, ' ', c)).strip()


def norm_title(t):
    t = (t or '').lower()
    t = re.sub(r'\((remote|hybrid|on-?site)[^)]*\)', ' ', t)
    t = re.sub(r'[-\u2013|]\s*(remote|hybrid|on-?site)\b.*$', ' ', t)
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9]+', ' ', t)).strip()


def alt_key(j):
    """Company+title identity. MUST match altKey() in index.html."""
    return norm_company(j.get('company')) + '|' + norm_title(j.get('title'))


def _company_root(c):
    """'A Full Renovation – Residential Remodeling' -> 'a full renovation'.
    Employers often post one job under several LinkedIn company pages that share a root name."""
    return norm_company(re.split(r'\s[–—|-]\s|,|\(', c or '')[0])


def _title_core(t):
    """Title with level markers removed: 'Business Analyst II' -> 'business analyst'."""
    t = re.sub(r'\b(i{1,3}|iv|[1-4]|level \w+|entry level|junior|jr)\b', ' ', norm_title(t))
    return re.sub(r'\s+', ' ', t).strip()


def near_key(j):
    """Looser identity than alt_key: company root + title core + location. None when the
    company is unknown ('See posting'), because unrelated employers would collide."""
    root = _company_root(j.get('company'))
    if not root or root == 'see posting':
        return None
    loc = re.sub(r'[^a-z]+', ' ', (j.get('location') or '').lower()).strip()
    return root + '|' + _title_core(j.get('title')) + '|' + loc


def dismissed_keys(data):
    """company|title keys you removed in the app within DISMISS_DAYS."""
    cutoff = datetime.now(timezone.utc).timestamp() - DISMISS_DAYS * 86400
    out = set()
    for d in data.get('dismissedKeys', []):
        try:
            if datetime.fromisoformat(d['at'].replace('Z', '+00:00')).timestamp() >= cutoff:
                out.add(d['k'])
        except Exception:
            out.add(d.get('k', ''))
    return out


# ── MERGE-WRITE ───────────────────────────────────────────
IDS_PER_DAY = 400_000   # LinkedIn assigns job IDs in order, ~400k a day (measured Dec 2026, approximate)


def linkedin_id(j):
    k = url_key(j)
    return int(k.split(':')[1]) if k.startswith('linkedin:') else None


def update_frontier(data, ids):
    """Record the newest LinkedIn job ID seen and when. The app estimates each job's TRUE
    original age from (frontier - id) / IDS_PER_DAY — reposts reset LinkedIn's 'posted' date,
    but they keep their original ID."""
    ids = [i for i in ids if i]
    if not ids:
        return
    top, f = max(ids), data.get('idFrontier') or {}
    if top > f.get('id', 0):
        data['idFrontier'] = {'id': top, 'at': datetime.now(timezone.utc).isoformat(), 'perDay': IDS_PER_DAY}


def merge_jobs(token, new_jobs, rejects, run_stat, message, retries=4, replace_ids=None,
               set_last_run=True, seen_ids=None):
    """
    Add new_jobs to jsa_jobs.json, append rejects to jsa_rejects.json, record run_stat.
    replace_ids: set of job ids to REMOVE from the live file (used by backfill).
    Re-reads before each attempt so concurrent writers (the app, the other scraper) never lose data.
    """
    for attempt in range(retries):
        data, sha = read(token, JOBS_FILE, {'jobs': [], 'outreach': [], 'dismissed': []})
        jobs = data.get('jobs', [])
        if replace_ids:
            jobs = [j for j in jobs if j.get('id') not in replace_ids]
        dismissed = {d.lower().rstrip('/') for d in data.get('dismissed', [])}
        seen_u = {url_key(j) for j in jobs if j.get('url')} | {url_key({'url': d}) for d in dismissed}
        seen_a = {alt_key(j) for j in jobs} | dismissed_keys(data)
        seen_n = {near_key(j) for j in jobs} - {None}
        added, near_dupes = [], 0
        for j in new_jobs:
            if url_key(j) in seen_u or alt_key(j) in seen_a:
                continue
            nk = near_key(j)
            if nk and nk in seen_n:
                near_dupes += 1                 # same job under another company page / level label
                continue
            seen_u.add(url_key(j)); seen_a.add(alt_key(j)); added.append(j)
            if nk:
                seen_n.add(nk)
        if near_dupes:
            print(f'  {near_dupes} near-duplicate(s) dropped (same company root + title + location)')
            run_stat['nearDupes'] = near_dupes

        now = datetime.now(timezone.utc).isoformat()
        update_frontier(data, list(seen_ids or []) + [linkedin_id(j) for j in list(new_jobs) + list(rejects)])
        # Removed jobs were stored as full LinkedIn tracking URLs (~150 chars each); keep only the key.
        data['dismissed'] = sorted({url_key({'url': d}) for d in data.get('dismissed', []) if d})
        data['jobs'] = added + jobs
        if set_last_run:           # only the email scraper owns lastRun
            data['lastRun'] = now
        data['savedAt'] = now
        data['runStats'] = (data.get('runStats', []) + [run_stat])[-STATS_KEEP:]
        try:
            write(token, JOBS_FILE, data, sha, message)
            break
        except urllib.error.HTTPError as e:
            if e.code in (409, 422) and attempt < retries - 1:
                time.sleep(2 + attempt * 2)
                continue
            raise

    if rejects:
        for attempt in range(retries):
            rj, rsha = read(token, REJECTS_FILE, {'rejects': []})
            rj['rejects'] = (rejects + rj.get('rejects', []))[:REJECTS_KEEP]
            try:
                write(token, REJECTS_FILE, rj, rsha, message + ' (rejects)')
                break
            except urllib.error.HTTPError as e:
                if e.code in (409, 422) and attempt < retries - 1:
                    time.sleep(2 + attempt * 2)
                    continue
                raise
        remember_rejects(token, rejects, message)
    return added


def seen_keys(token):
    """Keys of every job rejected in the last ~2 weeks — scrapers skip these entirely."""
    data, _ = read(token, SEEN_FILE, {'keys': []})
    return set(data.get('keys', []))


def remember_rejects(token, rejects, message, retries=4):
    new = [url_key(r) for r in rejects if r.get('url')]
    if not new:
        return
    for attempt in range(retries):
        data, sha = read(token, SEEN_FILE, {'keys': []})
        keep, have = [], set()
        for k in new + data.get('keys', []):          # newest first, no repeats
            if k not in have:
                have.add(k); keep.append(k)
        data['keys'] = keep[:SEEN_KEEP]
        try:
            write(token, SEEN_FILE, data, sha, message + ' (seen)')
            return
        except urllib.error.HTTPError as e:
            if e.code in (409, 422) and attempt < retries - 1:
                time.sleep(2 + attempt * 2)
                continue
            raise


def summarize(records):
    """{source: {pass: n, review: n, reject: n}} + top reject reasons. For logs and runStats."""
    by_src, reasons = {}, {}
    for r in records:
        s = r.get('source', 'Other')
        by_src.setdefault(s, {'pass': 0, 'review': 0, 'reject': 0})
        by_src[s][r['filter_status']] += 1
        if r['filter_status'] != 'pass':
            for code in r.get('filter_reasons', []):
                key = code.split(':')[0]
                reasons[key] = reasons.get(key, 0) + 1
    return by_src, dict(sorted(reasons.items(), key=lambda x: -x[1]))


def print_summary(by_src, reasons):
    print('\n  Source         pass  review  reject   garbage%')
    for s, c in sorted(by_src.items()):
        tot = sum(c.values()) or 1
        print(f"  {s:<13}{c['pass']:>5}{c['review']:>8}{c['reject']:>8}{100*c['reject']/tot:>10.0f}%")
    print('  Top reasons:', ', '.join(f'{k}={v}' for k, v in list(reasons.items())[:8]) or 'none')
