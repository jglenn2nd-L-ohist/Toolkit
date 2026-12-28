#!/usr/bin/env python3
"""
jsa_filters.py — the ONE place JSA eligibility rules live.

Both scrapers and the backfill import this module. Change a rule here,
commit, and every stage picks it up on its next run.

Design principle: FAIL CLOSED.
  pass   -> job is proven eligible            -> status 'New'
  review -> eligibility can't be proven       -> status 'Review'
  reject -> job is proven ineligible          -> jsa_rejects.json (with reason)

evaluate() never silently drops anything. Every decision carries reason codes.
"""

import re

FILTER_VERSION = '2026-12-28.1'   # bump when rules change; stamped on every record

# ── WHERE YOU CAN WORK ────────────────────────────────────
ALLOWED_STATES = {'GA', 'FL', 'NC', 'SC'}
# Texas is allowed only for these metros (edit freely)
ALLOWED_TX_CITIES = {
    # Dallas-Fort Worth metro
    'dallas', 'fort worth', 'irving', 'plano', 'frisco', 'richardson', 'addison', 'arlington',
    'lewisville', 'farmers branch', 'carrollton', 'burleson', 'mansfield', 'red oak',
    'lancaster', 'denton', 'mckinney', 'allen', 'garland', 'mesquite', 'grand prairie',
    'coppell', 'grapevine', 'southlake', 'rockwall', 'flower mound', 'cedar hill', 'desoto',
    'duncanville', 'euless', 'bedford', 'hurst', 'keller', 'the colony', 'little elm',
    'prosper', 'westlake', 'wylie', 'rowlett', 'dfw',
    # Houston metro
    'houston', 'sugar land', 'katy', 'the woodlands', 'pasadena', 'spring', 'humble',
    'cypress', 'tomball', 'conroe', 'pearland', 'league city', 'baytown', 'missouri city',
    'stafford', 'kingwood', 'friendswood', 'bellaire', 'webster', 'richmond', 'rosenberg',
}
# Metro-area labels LinkedIn uses with no state ('Greater Chicago Area')
METRO_STATES = {
    'chicago': 'IL', 'baton rouge': 'LA', 'new orleans': 'LA', 'denver': 'CO',
    'new york': 'NY', 'boston': 'MA', 'seattle': 'WA', 'phoenix': 'AZ', 'san francisco': 'CA',
    'los angeles': 'CA', 'bay area': 'CA', 'philadelphia': 'PA', 'pittsburgh': 'PA',
    'detroit': 'MI', 'minneapolis': 'MN', 'st. louis': 'MO', 'kansas city': 'MO',
    'nashville': 'TN', 'austin': 'TX', 'san antonio': 'TX', 'salt lake': 'UT',
    'las vegas': 'NV', 'portland': 'OR', 'washington dc': 'DC', 'dc-baltimore': 'DC',
    'columbus': 'OH', 'cleveland': 'OH', 'cincinnati': 'OH', 'indianapolis': 'IN',
    'milwaukee': 'WI', 'richmond, va': 'VA', 'birmingham': 'AL',
}

STATE_NAMES = {
    'alabama': 'AL', 'alaska': 'AK', 'arizona': 'AZ', 'arkansas': 'AR', 'california': 'CA',
    'colorado': 'CO', 'connecticut': 'CT', 'delaware': 'DE', 'district of columbia': 'DC',
    'florida': 'FL', 'georgia': 'GA', 'hawaii': 'HI', 'idaho': 'ID', 'illinois': 'IL',
    'indiana': 'IN', 'iowa': 'IA', 'kansas': 'KS', 'kentucky': 'KY', 'louisiana': 'LA',
    'maine': 'ME', 'maryland': 'MD', 'massachusetts': 'MA', 'michigan': 'MI',
    'minnesota': 'MN', 'mississippi': 'MS', 'missouri': 'MO', 'montana': 'MT',
    'nebraska': 'NE', 'nevada': 'NV', 'new hampshire': 'NH', 'new jersey': 'NJ',
    'new mexico': 'NM', 'new york': 'NY', 'north carolina': 'NC', 'north dakota': 'ND',
    'ohio': 'OH', 'oklahoma': 'OK', 'oregon': 'OR', 'pennsylvania': 'PA',
    'rhode island': 'RI', 'south carolina': 'SC', 'south dakota': 'SD', 'tennessee': 'TN',
    'texas': 'TX', 'utah': 'UT', 'vermont': 'VT', 'virginia': 'VA', 'washington': 'WA',
    'west virginia': 'WV', 'wisconsin': 'WI', 'wyoming': 'WY',
}
STATE_CODES = set(STATE_NAMES.values())

FOREIGN = [
    'canada', 'united kingdom', ' uk', 'england', 'australia', 'india', 'philippines',
    'egypt', 'vietnam', 'france', 'singapore', 'new zealand', 'mexico', 'brazil',
    'germany', 'ireland', 'poland', 'romania', 'colombia', 'argentina', 'pakistan',
    'toronto', 'ontario', 'vancouver', 'london', 'bangalore', 'bengaluru', 'hyderabad',
    'manila', 'cairo', 'emea', 'apac', 'latam',
]

US_REMOTE_MARKERS = ['united states', 'remote', 'usa', 'u.s.', 'nationwide', 'anywhere in the us']

# ── WHAT YOU'RE TARGETING ─────────────────────────────────
# Your 11 stated titles (+ 'bi analyst'). The old email scraper had drifted to ~50 patterns
# (tax, actuarial, credit, audit...). Add back anything you actually want.
TARGET_TITLES = [
    'data analyst', 'business analyst', 'operations analyst', 'business intelligence',
    'bi analyst', 'marketing analyst', 'strategy analyst', 'analytics engineer',
    'reporting analyst', 'product analyst', 'systems analyst', 'supply chain analyst',
    # added 09-24 after reject audit — families you have actually applied to
    'analytics specialist', 'data analytics', 'insights', 'data visualization',
    'logistics analyst', 'sales operations', 'revenue operations', 'analytics associate',
    'operations data', 'marketing analytics',
    # added 10-02 from your applications: Distribution, Pricing, Dealer System, Data & Automation
    'distribution analyst', 'pricing analyst', 'system analyst',
]
# 'data' anywhere before 'analyst' also counts (Data & Automation Analyst, Data Impact Analyst)
TARGET_REGEX = (r'\bdata\b.{0,25}\banalyst\b'
                # 12-01: widened at your request — RevOps (abbreviation was missed), customer success,
                # market research, workforce management, and campaign analyst roles
                r'|\b(revops|rev ops|customer success|market research|workforce|campaign)\b.{0,40}\banalyst\b'
                r'|\banalyst\b.{0,25}\b(campaign|workforce|revops)\b')
# Titles containing these words but no TARGET_TITLES match go to REVIEW, not reject.
# Your call on each; promote recurring families into TARGET_TITLES.
ANALYST_WORDS = r'\b(analyst|analytics|insights?|intelligence)\b'
# 10-02: you applied to ~0 of 118 'title_unlisted' jobs (treasury, budget, procurement, real estate...).
# 'reject' sends them to the rejects log (auditable) instead of your Review queue.
UNLISTED_POLICY = 'reject'

# Word-boundary regexes so 'staff' doesn't hit 'staffing', 'lead' doesn't hit 'leader'
TITLE_EXCLUDE = [
    r'\bsenior\b', r'\bsr\b\.?', r'\blead\b', r'\bprincipal\b', r'\bstaff\b',
    r'\bintern(ship)?\b', r'\bco-?op\b', r'\bdirector\b', r'\bvp\b', r'\bvice president\b',
    r'\bhead of\b', r'\bmanager\b', r'\bsummer 20\d\d\b',
    r'cyber ?security', r'information security', r'\binfosec\b', r'network security',
    r'\bsoc analyst\b', r'threat intel', r'penetration test', r'\bvulnerability\b',
    r'\bcollections\b', r'accounts (payable|receivable)', r'\bcard dispute', r'\bchargeback',
    r'software engineer', r'\bdevops\b', r'cloud engineer', r'full[- ]?stack',
    r'\bwarehouse\b', r'\bpurchasing\b', r'\badministrative\b',
    r'demand\b.{0,15}plann', r'(supply|material|inventory|demand) plann', r'\bforecast', r'salesforce admin', r'\bfp&a\b', r'\bcapex\b',
    r'\b(java|c\+\+|\.net) developer\b', r'\bskillbridge\b',
    # 10-02, from 263 removals vs 30 applications:
    r'\b(financial|finance|accounting|treasury|budget|tax|audit|fiscal)\b',          # 40 removed, 0 applied
    r'\b(iii|iv|vi)\b', r'\banalyst\s+(3|4|5|v)\b', r'\badvanced\b',            # level III+: you apply at I-II
    r'\b20(27|28)\b', r'future leaders', r'rotational', r'early careers?\b', r'new grad',  # degree-track programs
    r'\d+\s*(month|mo)\s*contract', r'\(contract\)',
    r'\b(erp|oracle|sap|servicenow|workday|essbase|hcm)\b',                          # platform admin roles
    r'\b(esg|sustainability|brokerage|investment|investor|private equity|real estate|401\s*k|payroll|'
    r'medical coding|nurse|crime|fraud|risk|compliance|regulatory|collateral|procurement|sourcing|'
    r'commission|rebate|insurance sales)\b',
]

JUNK_TITLE = [r'^your job alert for', r'^jobs? (similar|for you)', r'^see all', r'^view ']

# ── JD BODY RULES ─────────────────────────────────────────
JD_REJECT = {
    'clearance_required': r'(security clearance|active (secret|top secret|ts)|ts/sci|'
                          r'secret clearance|public trust|clearance (is )?required|'
                          r'must (be able to )?(obtain|hold|possess) (a|an) [a-z ]{0,20}clearance)',
    'masters_required':   r"(master'?s degree (is )?required|requires? an? master'?s|"
                          r"master'?s degree in [^.]{0,60}\b(is )?required)",
}
# Body terms from your exclusion list. These go to REVIEW, not reject: phrases like
# 'user stories' appear in plenty of normal analyst JDs, and silent keyword kills are
# how good roles vanish without you ever seeing them.
JD_REVIEW = {
    'jd_term:sdlc/wireframes/user_stories': r'\b(sdlc|wireframes?|user stories)\b',
    'jd_term:erp_implementation':           r'(erp implementation|\bepicor\b|\banaplan\b)',
    'jd_term:onsite_or_hybrid':             r'\b(hybrid|on-?site|in[- ]office)\b',
}
RESIDENCY_TRIGGERS = (
    r'(must (reside|live|be located|be based)|residents? of|reside in|located in one of|'
    r'eligible (states|locations)|able to work from|open to candidates (in|located)|'
    r'(only|currently) (hiring|accepting) (in|from)|not able to (hire|consider) (in|candidates))'
)

# LinkedIn 'Remote (US)' searches return postings whose location is a specific city
# (e.g. 'Columbia, MD'). Some are remote-anywhere with an HQ label; most in practice are
# state-restricted or hybrid. 'reject' keeps your feed clean (rejects file is the audit trail);
# 'review' surfaces them for your call.
REMOTE_OUT_OF_AREA_POLICY = 'review'

SALARY_FLOOR = 50000   # annual; only applied when a salary is actually posted

COMPANY_BLOCK = []   # lowercase substrings; empty on purpose — add only after evidence

# ── MIND-ALTERING PRODUCTS (excluded at your request) ─────
DRUG_COMPANY = (r'\b(cannabis|marijuana|dispensary|dispensaries|hemp|cbd|thc|tobacco|vape|vaping|'
                r'nicotine|brewing|brewery|breweries|distill\w*|spirits|winery|wineries|liquor|'
                r'jeeter|dreamfields)\b')

# ── HEALTHCARE (10-09: excluded at your request) ──────────
# Checked against company name and title only. The JD body is NOT checked, because
# nearly every JD mentions "healthcare" in its benefits section.
HEALTHCARE_COMPANY = (
    r'\b(health|healthcare|hospitals?|medical|medicine|clinics?|clinical|pharma\w*|pharmacy|'
    r'oncology|pediatrics?|orthodontics?|dental|dentistry|surgical|surgery|surgeons?|anesthesi\w*|'
    r'cardiology|radiology|dermatology|ortho\w*|physicians?|nursing|hospice|rehab\w*|'
    r'behavioral|biotech|life sciences|eye|sight|vision care|children s healthcare)\b')
HEALTHCARE_NAMES = [   # health organizations whose names don't say so
    'kaiser permanente', 'elevance', 'anthem', 'cigna', 'humana', 'aetna', 'unitedhealth', 'optum',
    'centene', 'molina', 'mckesson', 'cencora', 'cardinal', 'wellstar', 'piedmont', 'emory',
    'northside', 'grady', 'navicent', 'adventhealth', 'hca', 'mayo', 'cleveland clinic', 'upmc',
    'sharecare', 'oncohealth', 'spring health', 'springhealth', 'brightspring', 'privia',
    'assistrx', 'practicesuite', 'carisk', 'enlyte', 'mount sinai', 'baptist', 'waystar', 'cerner',
    'epic systems', 'athenahealth', 'labcorp', 'quest diagnostics', 'cvs', 'walgreens', 'davita',
    'fresenius', 'medline', 'stryker', 'medtronic', 'abbott', 'pfizer', 'iqvia', 'veradigm',
]
HEALTHCARE_TITLE = (r'\b(healthcare|health care|clinical|medical|patient|hospital|pharmacy|'
                    r'epic|cerner|ehr|emr|mychart|revenue cycle|rcm|hedis|'
                    r'provider data|nurse|nursing)\b')

# ── STAFFING AGENCIES (10-09) ─────────────────────────────
# A staffing-agency posting passes when the job is remote or in the Atlanta metro.
# Agency roles that would require moving are rejected.
# Other settings: 'atlanta_only', 'remote_only'.
STAFFING_POLICY = 'no_relocation'
STAFFING_NAMES = [
    'robert half', 'kforce', 'insight global', 'teksystems', 'tek systems', 'aerotek', 'actalent',
    'randstad', 'adecco', 'manpower', 'experis', 'kelly services', 'apex systems', 'motion recruitment',
    'addison group', 'russell tobin', 'ektello', 'collabera', 'aquent', 'sotalent', 'swooped', 'lhh',
    'harnham', 'calculated hire', 'allegis', 'jobgether', 'divine talent', 'talenthop', 'cybercoders',
    'beacon hill', 'hays', 'modis', 'akkodis', 'vaco', 'creative circle', 'judge group', 'system one',
    'spherion', 'express employment', 'robert walters', 'michael page', 'page group', 'planet group',
    'diverse lynx', 'mastech', 'infojini', 'atrium', 'brooksource', 'eliassen', 'signature consultants',
    'ascendo', 'yoh', 'volt', 'k force', 'jobot', 'dice', 'hirequest', 'lancesoft', 'rangam',
    'pyramid consulting', 'tekwissen', 'artech', 'net2source', 'mindlance', 'idr', 'fns',
    'global business ser', 'programmers io', 'cloud computing sgs',
]
STAFFING_WORDS = (r'\b(staffing|recruit\w*|talent|personnel|placement|resourcing|'
                  r'search group|workforce solutions|employment services|hire)\b')

ATLANTA_METRO = [
    'atlanta', 'norcross', 'alpharetta', 'duluth', 'marietta', 'roswell', 'sandy springs',
    'johns creek', 'peachtree corners', 'smyrna', 'kennesaw', 'decatur', 'dunwoody', 'lawrenceville',
    'suwanee', 'buford', 'brookhaven', 'chamblee', 'tucker', 'stone mountain', 'college park',
    'east point', 'mcdonough', 'cumming', 'douglasville', 'lithia springs', 'austell', 'conyers',
    'snellville', 'fayetteville, ga', 'peachtree city', 'newnan', 'woodstock', 'canton, ga',
    'acworth', 'doraville', 'union city', 'morrow', 'stockbridge', 'milton, ga', 'vinings',
    'lilburn', 'loganville', 'dacula', 'hapeville', 'forest park', 'covington, ga', 'mableton',
]


def _norm_co(c):
    return re.sub(r'\s+', ' ', re.sub(r'[^a-z0-9]+', ' ', (c or '').lower())).strip()


def is_healthcare(company, title):
    co = _norm_co(company)
    if co and (re.search(HEALTHCARE_COMPANY, co) or any(re.search(r'\b' + n + r'\b', co) for n in HEALTHCARE_NAMES)):
        return 'company'
    if re.search(HEALTHCARE_TITLE, (title or '').lower()):
        return 'title'
    return None


def is_staffing(company):
    co = _norm_co(company)
    if not co or co == 'see posting':
        return False
    return bool(re.search(STAFFING_WORDS, co) or any(re.search(r'\b' + n + r'\b', co) for n in STAFFING_NAMES))


def in_atlanta_metro(location):
    loc = (location or '').lower()
    return any(c in loc for c in ATLANTA_METRO)


# ── LOCATION PARSING ──────────────────────────────────────
def _states_in(text):
    """All US state codes mentioned in text (names or ', XX' / ' XX ' codes)."""
    t = ' ' + text.lower() + ' '
    found = {code for name, code in STATE_NAMES.items()
             if re.search(r'\b' + name + r'\b(?! city)', t)}
    # 'washington' alone is ambiguous with DC; ignore if 'washington dc/d.c.' present
    if re.search(r'washington,?\s*d\.?c', t):
        found.discard('WA'); found.add('DC')
    for m in re.finditer(r'(?:,|\()\s*([A-Z]{2})\b', text):
        if m.group(1) in STATE_CODES:
            found.add(m.group(1))
    return found


def classify_location(location):
    """
    Returns (loc_class, detail):
      'allowed'    -> in your area
      'out_of_area'-> a US location outside your area   (detail = state)
      'foreign'    -> outside the US
      'us_remote'  -> 'United States' / 'Remote' with no city: needs JD proof
      'unknown'    -> no location data at all
    """
    loc = (location or '').strip()
    if not loc:
        return 'unknown', ''
    low = loc.lower()
    if any(f in ' ' + low for f in FOREIGN):
        return 'foreign', loc
    states = _states_in(loc)
    if states:
        if states & ALLOWED_STATES:
            return 'allowed', ','.join(sorted(states))
        if states == {'TX'}:
            if any(c in low for c in ALLOWED_TX_CITIES):
                return 'allowed', 'TX'
            return 'out_of_area', 'TX (not Dallas/Houston)'
        return 'out_of_area', ','.join(sorted(states))
    if any(city in low for city in ALLOWED_TX_CITIES | {'atlanta', 'charlotte', 'raleigh',
            'tampa', 'orlando', 'miami', 'jacksonville', 'charleston', 'columbia'}):
        return 'allowed', loc
    for metro, st in METRO_STATES.items():
        if metro in low:
            return ('allowed' if st in ALLOWED_STATES else 'out_of_area'), st
    if any(m in low for m in US_REMOTE_MARKERS):
        return 'us_remote', loc
    return 'unknown', loc


def _residency_check(jd):
    """For remote jobs: find sentences restricting where you can live."""
    sents = [x for x in re.split(r'(?<=[.!?])\s+|\n', jd) if x.strip()]
    for i, sent in enumerate(sents):
        if re.search(RESIDENCY_TRIGGERS, sent, re.I):
            # state lists often follow on the next line/bullet
            states = _states_in(' '.join(sents[i:i + 2]))
            if re.search(r'\bGA\b', ' '.join(sents[i:i + 2])):
                return None                  # bare 'GA' in a list, e.g. 'in GA, FL'
            if not states:
                continue
            if 'GA' in states:
                return None                  # restriction exists but includes Georgia
            return 'residency_restricted:' + ','.join(sorted(states))
    return None


def _state_only_label(location):
    '''True for labels like 'Florida (Remote)' or 'Remote, TX': a state and no city.'''
    states = _states_in(location or '')
    if not states or 'GA' in states:
        return False
    rest = (location or '').lower()
    for name, code in STATE_NAMES.items():
        if code in states:
            rest = re.sub(r'\b' + name + r'\b', ' ', rest)
    for code in states:
        rest = re.sub(r'\b' + code.lower() + r'\b', ' ', rest)
    rest = re.sub(r'\b(remote|united states|usa|us|only|in|or|and)\b', ' ', rest)
    return not re.search(r'[a-z]', rest)


def _salary_top(s):
    '''Highest annual figure in a posted salary. None if absent or open-ended.'''
    if not s:
        return None
    t = s.lower().replace(',', '')
    nums = re.findall(r'(\d+\.?\d*)\s*(k\b)?', t)
    if not nums:
        return None
    if re.search(r'\+|\b(from|starting|minimum|at least)\b', t) and len(nums) == 1:
        return None                      # '$45K+' has no stated top
    any_k = any(k for _, k in nums)
    top = max(float(n) * (1000 if (k or (any_k and float(n) < 1000)) else 1) for n, k in nums)
    if re.search(r'/\s*hr\b|hour', t):
        top *= 2080
    elif re.search(r'/\s*wk\b|week', t):
        top *= 52
    elif re.search(r'/\s*mo\b|month', t):
        top *= 12
    return top


# ── MAIN ENTRY POINT ──────────────────────────────────────
def evaluate(job, jd_text=None):
    """
    job: dict with at least title, company, location
    jd_text: full job description if enrichment fetched it (None = not available)
    Returns {'filter_status', 'filter_reasons', 'loc_class', 'filter_version'}
    """
    title = (job.get('title') or '').strip()
    tl = title.lower()
    company = (job.get('company') or '').lower()
    reject, review = [], []

    # 1. Title
    if not title or any(re.search(p, tl) for p in JUNK_TITLE):
        reject.append('junk_title')
    else:
        for p in TITLE_EXCLUDE:
            m = re.search(p, tl)
            if m:
                reject.append('title_excluded:' + m.group(0).strip())
                break
        if not reject and not any(p in tl for p in TARGET_TITLES) and not re.search(TARGET_REGEX, tl):
            if re.search(ANALYST_WORDS, tl):
                (reject if UNLISTED_POLICY == 'reject' else review).append('title_unlisted')
            else:
                reject.append('title_not_target')

    # 1b. Salary (only when posted): reject only if the TOP of the range misses the floor
    top = _salary_top(job.get('salary'))
    if top is not None and top < SALARY_FLOOR:
        reject.append(f'salary_below_floor:{int(top)}')

    # 2. Company
    if any(c in company for c in COMPANY_BLOCK):
        reject.append('company_blocked')
    if re.search(DRUG_COMPANY, _norm_co(job.get('company'))):
        reject.append('mind_altering_products')
    hc = is_healthcare(job.get('company'), title)
    if hc:
        reject.append('healthcare:' + hc)

    # 3. Location (allowlist, fail closed)
    loc_class, detail = classify_location(job.get('location'))
    if loc_class == 'unknown':
        m = re.search(r'[A-Z][a-zA-Z .]+,\s*[A-Z]{2}\b', title)   # e.g. 'Data Analyst 2 - Minnetonka, MN'
        if m and _states_in(m.group(0)):
            loc_class, detail = classify_location(m.group(0))
    # Remote roles: you do not relocate for them, so only a non-Georgia residency rule matters
    where = f"{tl} {(job.get('location') or '').lower()}"
    in_person = re.search(r'\b(hybrid|on-?site|in[- ]office)\b', where)
    says_remote = not in_person and (loc_class == 'us_remote' or 'remote' in where)

    if says_remote and loc_class != 'foreign' and _state_only_label(job.get('location')):
        reject.append('remote_state_restricted:' + ','.join(sorted(_states_in(job.get('location')))))

    if loc_class == 'foreign':
        reject.append('foreign:' + detail)
    elif says_remote:
        if jd_text is None and loc_class != 'allowed':
            review.append('remote_unverified')
        elif loc_class == 'unknown':
            review.append('location_unknown')
    elif loc_class == 'out_of_area':
        if job.get('remote_search') and REMOTE_OUT_OF_AREA_POLICY == 'review' \
                and not (jd_text and _residency_check(jd_text)):
            review.append('remote_hq_elsewhere:' + detail)
        else:
            reject.append('out_of_area:' + detail)
    elif loc_class == 'unknown':
        review.append('location_unknown')

    # 3b. Staffing agencies: remote is fine anywhere; hybrid or on-site must be metro Atlanta
    if is_staffing(job.get('company')) and not in_atlanta_metro(job.get('location')):
        where = f"{tl} {(job.get('location') or '').lower()}"
        in_person = re.search(r'\b(hybrid|on-?site|in[- ]office)\b', where)
        remote = not in_person and (loc_class in ('us_remote', 'unknown')
                                    or job.get('remote_search') or 'remote' in where)
        if STAFFING_POLICY == 'no_relocation':
            if not remote:
                reject.append('staffing_needs_relocation')
            elif jd_text and re.search(r'\b(hybrid|on-?site|in[- ]office)\b', jd_text, re.I):
                review.append('staffing_check_remote')
        elif STAFFING_POLICY == 'atlanta_only':
            reject.append('staffing_outside_atlanta')
        elif STAFFING_POLICY == 'remote_only' and remote:
            reject.append('staffing_remote')

    # 4. JD body
    if jd_text:
        for code, pat in JD_REJECT.items():
            if re.search(pat, jd_text, re.I):
                reject.append(code)
        remote_role = says_remote or loc_class == 'unknown' or (
            job.get('remote_search') and not in_person
            and not re.search(r'\b(hybrid|on-?site|in[- ]office)\b', jd_text, re.I))
        if remote_role:
            r = _residency_check(jd_text)
            if r:
                reject.append(r)
        for code, pat in JD_REVIEW.items():
            if code == 'jd_term:onsite_or_hybrid' and loc_class != 'us_remote':
                continue    # hybrid in Atlanta is fine; hybrid on a 'remote' job is not
            if re.search(pat, jd_text, re.I):
                review.append(code)

    status = 'reject' if reject else ('review' if review else 'pass')
    return {
        'filter_status': status,
        'filter_reasons': reject + review,
        'loc_class': loc_class,
        'filter_version': FILTER_VERSION,
    }
