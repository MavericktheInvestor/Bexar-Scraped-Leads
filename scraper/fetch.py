"""
Bexar County Motivated Seller Lead Scraper
==========================================
Lead types: Affidavit of Heirship, Probate, Substitute Trustee,
            Tax Delinquency, Divorce, Foreclosure (NOFC + TAXDEED)
"""

import asyncio, json, re, csv, time, io, zipfile, tempfile, os
from datetime import datetime, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

try:
    from dbfread import DBF
    HAS_DBF = True
except ImportError:
    HAS_DBF = False

CLERK_BASE    = "https://bexar.tx.publicsearch.us"
LOOKBACK_DAYS = int(os.environ.get("LOOKBACK_DAYS", "7"))
SHEET_ID      = "1mC-bTqyRB-VHlLdNCzCfkaPRAq0TsLYSc93JhjbiVJk"
SHEET_NAME    = "Sheet1"

PROXY_USER = os.environ.get("PROXY_USER", "")
PROXY_PASS = os.environ.get("PROXY_PASS", "")
PROXY_LIST = [
    ("31.56.127.193",  "7684"),
    ("198.23.243.226", "6361"),
    ("38.154.185.97",  "6370"),
    ("191.96.254.138", "6185"),
]

# ── Target lead types ONLY ────────────────────────────────────────────────────
DOC_TYPE_MAP = {
    "AFFH":    "Affidavit of Heirship",
    "PRO":     "Probate",
    "SUBTRST": "Substitute Trustee",
    "TAXDLQ":  "Tax Delinquency",
    "DIV":     "Divorce",
    "NOFC":    "Notice of Foreclosure",
    "TAXDEED": "Tax Deed",
}
TARGET_TYPES = set(DOC_TYPE_MAP.keys())

# ── Portal word → standard code ───────────────────────────────────────────────
TYPE_ALIAS = {
    # Affidavit of Heirship
    "AFFIDAVITOFHEIRSHIP":       "AFFH",
    "AFFIDAVIT OF HEIRSHIP":     "AFFH",
    "AFFIDAVITOFHEIRSHIPS":      "AFFH",
    "AFFIDAVITOFHEIRS":          "AFFH",
    "HEIRSHIPAFFIDAVIT":         "AFFH",
    "HEIRSHIP":                  "AFFH",
    "AFFH":                      "AFFH",
    # Also catch plain AFFIDAVIT — Bexar often uses this for heirship docs
    "AFFIDAVIT":                 "AFFH",

    # Probate
    "PROBATE":                   "PRO",
    "PRO":                       "PRO",
    "PROBATEDOCUMENT":           "PRO",
    "PROBATEDOC":                "PRO",
    "LETTERSTESTAMENTARY":       "PRO",
    "LETTERSOFADMINISTRATION":   "PRO",
    "WILLPROBATE":               "PRO",
    "APPLICATIONFORPROBATE":     "PRO",
    "INVENTORYANDAPPRAISEMENT":  "PRO",

    # Substitute Trustee — filed right before foreclosure sale
    "SUBSTITUTETRUSTEE":         "SUBTRST",
    "SUBSTITUTE TRUSTEE":        "SUBTRST",
    "SUBSTITUTIONOFTRUSTEE":     "SUBTRST",
    "SUBSTITUTION OF TRUSTEE":   "SUBTRST",
    "APPOINTMENTOFSUBSTITUTE":   "SUBTRST",
    "SUBTRUSTEE":                "SUBTRST",
    "SUBTRST":                   "SUBTRST",
    "APPOINTMENTOFSUBTRUSTEEE":  "SUBTRST",

    # Tax Delinquency
    "TAXDELINQUENCY":            "TAXDLQ",
    "TAX DELINQUENCY":           "TAXDLQ",
    "TAXDLQ":                    "TAXDLQ",
    "DELINQUENTTAX":             "TAXDLQ",
    "DELINQUENT TAX":            "TAXDLQ",
    "TAXLIEN":                   "TAXDLQ",
    "TAX LIEN":                  "TAXDLQ",
    "STATETAXLIEN":              "TAXDLQ",
    "STATE TAX LIEN":            "TAXDLQ",
    "IRSLIEN":                   "TAXDLQ",
    "IRS LIEN":                  "TAXDLQ",
    "FEDERALLIEN":               "TAXDLQ",
    "FEDERAL LIEN":              "TAXDLQ",
    "LNCORPTX":                  "TAXDLQ",
    "LNIRS":                     "TAXDLQ",
    "LNFED":                     "TAXDLQ",
    "RELEASEOFSTATETAXLIEN":     "TAXDLQ",

    # Divorce
    "DIVORCE":                   "DIV",
    "DIV":                       "DIV",
    "DIVORCEDECREE":             "DIV",
    "DIVORCE DECREE":            "DIV",
    "DOMESTICRELATIONS":         "DIV",
    "DOMESTIC RELATIONS":        "DIV",
    "DIVORCEFINALDECREE":        "DIV",
    "FINALDECREEOFDIVORCE":      "DIV",
    "DRJUD":                     "DIV",
    "DOMESTICJUDGMENT":          "DIV",

    # Foreclosure
    "NOTICEOFFORECLOSURE":       "NOFC",
    "NOTICE OF FORECLOSURE":     "NOFC",
    "NOFC":                      "NOFC",
    "FORECLOSURE":               "NOFC",
    "NOTICEOFTRUSTEE":           "NOFC",
    "NOTICE OF TRUSTEE":         "NOFC",
    "NOTICEOFTRUSTEESALE":       "NOFC",
    "NOTICE OF TRUSTEE SALE":    "NOFC",
    "TRUSTEE SALE":              "NOFC",
    "TAXDEED":                   "TAXDEED",
    "TAX DEED":                  "TAXDEED",
    "LISPENDENS":                "NOFC",   # lis pendens = pre-foreclosure
    "LIS PENDENS":               "NOFC",
    "LP":                        "NOFC",
}

SHEET_HEADERS = [
    "First Name","Last Name",
    "Mailing Address","Mailing City","Mailing State","Mailing Zip",
    "Property Address","Property City","Property State","Property Zip",
    "Lead Type","Document Type","Date Filed","Document Number",
    "Amount/Debt Owed","Seller Score","Motivated Seller Flags",
    "Source","Public Records URL",
    "Status","Partner Notes","Date Contacted",
]

ROOT     = Path(__file__).resolve().parent.parent
DASH_DIR = ROOT / "dashboard"
DATA_DIR = ROOT / "data"
DASH_DIR.mkdir(exist_ok=True)
DATA_DIR.mkdir(exist_ok=True)

# ── Dates ─────────────────────────────────────────────────────────────────────
def date_range_mm():
    e = datetime.utcnow(); s = e - timedelta(days=LOOKBACK_DAYS)
    return s.strftime("%m/%d/%Y"), e.strftime("%m/%d/%Y")

def date_range_iso():
    e = datetime.utcnow(); s = e - timedelta(days=LOOKBACK_DAYS)
    return s.strftime("%Y-%m-%d"), e.strftime("%Y-%m-%d")

def to_iso(raw):
    if not raw: return ""
    raw = str(raw).strip()
    if re.match(r"^[-/\s]+$", raw): return ""
    if re.match(r"\d{4}-\d{2}-\d{2}", raw): return raw[:10]
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw)
    if m: return f"{m.group(3)}-{m.group(1).zfill(2)}-{m.group(2).zfill(2)}"
    return ""

def safe(v): return str(v).strip() if v else ""
def parse_amt(raw):
    c = re.sub(r"[^\d.]","",str(raw or ""))
    try: return float(c)
    except: return 0.0

def normalise_type(raw):
    """Convert any portal doc type string → (standard_code, label, is_target)."""
    if not raw: return "OTHER","Other",False
    key  = re.sub(r"\s+","",raw.strip().upper())
    code = TYPE_ALIAS.get(key)
    if not code:
        for ak, ac in TYPE_ALIAS.items():
            if key.startswith(ak) or ak.startswith(key):
                code = ac; break
    if not code: code = key
    label     = DOC_TYPE_MAP.get(code, raw.title())
    is_target = code in TARGET_TYPES
    return code, label, is_target

def blank_rec(doc_type, cat_label=None):
    return {
        "doc_num":"","doc_type":doc_type,
        "cat_label":cat_label or DOC_TYPE_MAP.get(doc_type,doc_type),
        "filed":"","owner":"","grantee":"","amount":0.0,
        "legal":"","clerk_url":CLERK_BASE,
        "prop_address":"","prop_city":"San Antonio",
        "prop_state":"TX","prop_zip":"",
        "mail_address":"","mail_city":"","mail_state":"TX","mail_zip":"",
        "flags":[],"score":0,"is_motivated":False,
    }

def split_name(full):
    if not full: return "",""
    if "," in full:
        p=[x.strip().title() for x in full.split(",",1)]; return p[1],p[0]
    p=full.strip().title().split()
    if len(p)==1: return "",p[0]
    return p[0]," ".join(p[1:])

# ── Scoring ───────────────────────────────────────────────────────────────────
def score_record(r, cutoff):
    """
    Score focused on the 6 target lead types.
    Base 30 + type bonus + modifiers. Max 100.
    """
    flags=[]; sc=30
    dt  = r.get("doc_type","")
    amt = r.get("amount",0.0)
    own = (r.get("owner") or "").upper()
    fd  = r.get("filed","")

    # ── Type scores ───────────────────────────────────────────────────────
    if dt == "SUBTRST":
        flags.append("Substitute trustee")
        sc += 35   # Imminent foreclosure — hottest signal
    if dt in ("NOFC","TAXDEED"):
        flags.append("Pre-foreclosure")
        sc += 30   # Active foreclosure
    if dt == "TAXDLQ":
        flags.append("Tax delinquency")
        sc += 25   # Financial distress
    if dt == "DIV":
        flags.append("Divorce")
        sc += 22   # Forced sale situation
    if dt == "AFFH":
        flags.append("Affidavit of heirship")
        sc += 20   # Estate/heirs want quick sale
    if dt == "PRO":
        flags.append("Probate / estate")
        sc += 18   # Estate situation

    # ── Combo bonuses ─────────────────────────────────────────────────────
    if "Substitute trustee" in flags and "Pre-foreclosure" in flags:
        sc += 15   # Double foreclosure signal
    if "Tax delinquency" in flags and "Pre-foreclosure" in flags:
        sc += 10   # Tax + foreclosure = very motivated

    # ── LLC/Corp owner ─────────────────────────────────────────────────────
    if any(k in own for k in ("LLC","INC","CORP","LTD","TRUST")):
        flags.append("LLC / corp owner"); sc += 8

    # ── Amount ────────────────────────────────────────────────────────────
    if amt > 100_000: sc += 10
    elif amt > 50_000: sc += 7
    elif amt > 10_000: sc += 4

    # ── Recency ──────────────────────────────────────────────────────────
    if fd and fd >= cutoff:
        flags.append("New this week"); sc += 5

    # ── Has address ──────────────────────────────────────────────────────
    if r.get("prop_address") and r["prop_address"] not in ("N/A",""):
        sc += 5

    return flags, min(sc, 100)

# ── Proxy ─────────────────────────────────────────────────────────────────────
def get_proxy_url(host,port):
    if PROXY_USER and PROXY_PASS:
        return f"http://{PROXY_USER}:{PROXY_PASS}@{host}:{port}"
    return f"http://{host}:{port}"

def find_working_proxy():
    print("🔌 Testing proxies …")
    for host,port in PROXY_LIST:
        proxies={"http":get_proxy_url(host,port),"https":get_proxy_url(host,port)}
        try:
            r=requests.get(CLERK_BASE,proxies=proxies,timeout=15,
                headers={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"})
            if r.status_code==200 and len(r.text)>100:
                print(f"  ✅ {host}:{port}"); return host,port
            else: print(f"  ✗ {host}:{port} → {r.status_code}")
        except Exception as e: print(f"  ✗ {host}:{port} → {e}")
    return None,None

# ── HTML parser ───────────────────────────────────────────────────────────────
def parse_html(html, verbose=False):
    recs=[]
    if re.search(r"loading results|please wait|host not",html,re.I): return []
    soup=BeautifulSoup(html,"lxml")
    for tbl in soup.find_all("table"):
        rows=tbl.find_all("tr")
        if len(rows)<2: continue
        hdr_cells=rows[0].find_all(["th","td"])
        hdrs=[c.get_text(" ",strip=True) for c in hdr_cells]
        hdr_lower=" ".join(hdrs).lower()
        if "grantor" not in hdr_lower and "doc" not in hdr_lower: continue
        if verbose: print(f"\n  HEADERS: {hdrs}")
        def fi(*frags):
            for f in frags:
                for i,h in enumerate(hdrs):
                    if f.lower() in h.lower(): return i
            return -1
        IX={"num":fi("doc number","instrument number","doc #","instrument #"),
            "type":fi("doc type","type"),"date":fi("recorded date","filed","recorded"),
            "own":fi("grantor","owner","seller"),"gnt":fi("grantee","lender","trustee"),
            "leg":fi("legal description","legal"),"addr":fi("property address","situs"),
            "book":fi("book","volume")}
        if verbose: print(f"  MAP: {IX}")
        for ri,tr in enumerate(rows[1:]):
            cells=tr.find_all(["td","th"])
            if len(cells)<4: continue
            if verbose and ri==0:
                print(f"  ROW0: {[c.get_text(' ',strip=True) for c in cells]}")
            def cv(*keys):
                for k in keys:
                    i=IX.get(k,-1)
                    if i>=0 and i<len(cells):
                        t=cells[i].get_text(" ",strip=True)
                        if t and not re.match(r"^[-/\s]+$",t): return t
                return ""
            def any_link():
                for c in cells:
                    for a in c.find_all("a"):
                        h=a.get("href","")
                        if h: return h if h.startswith("http") else CLERK_BASE+h
                return CLERK_BASE
            doc_num=re.sub(r"\s+","",cv("num","book"))
            if re.match(r"^\d{1,2}/\d{1,2}/\d{4}$",doc_num): doc_num=""
            if not doc_num:
                for c in cells:
                    t=re.sub(r"\s+","",c.get_text(strip=True))
                    if re.match(r"^\d{6,}$",t) or re.match(r"^\d{4}-\d{4,}$",t):
                        doc_num=t; break
            if not doc_num: continue
            raw_type=cv("type")
            code,label,is_target=normalise_type(raw_type)
            rec=blank_rec(code,label)
            rec.update({
                "doc_num":      doc_num,
                "raw_type":     raw_type,
                "filed":        to_iso(cv("date")),
                "owner":        cv("own"),
                "grantee":      cv("gnt"),
                "legal":        cv("leg"),
                "prop_address": cv("addr"),
                "clerk_url":    any_link(),
                "is_motivated": is_target,
            })
            recs.append(rec)
        if recs: break
    return recs

# ── Playwright ────────────────────────────────────────────────────────────────
async def playwright_scrape(start_mm,end_mm,start_iso,proxy_host,proxy_port):
    from playwright.async_api import async_playwright
    all_recs=[]
    pw_proxy=None
    if proxy_host and PROXY_USER:
        pw_proxy={"server":f"http://{proxy_host}:{proxy_port}",
                  "username":PROXY_USER,"password":PROXY_PASS}
        print(f"\n🌐 Proxy: {proxy_host}:{proxy_port}")
    async with async_playwright() as p:
        browser=await p.chromium.launch(
            headless=True,proxy=pw_proxy,
            args=["--no-sandbox","--disable-dev-shm-usage","--disable-gpu"])
        ctx=await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            viewport={"width":1280,"height":900},locale="en-US")
        page=await ctx.new_page()
        captured=[]
        async def on_resp(resp):
            try:
                ct=resp.headers.get("content-type","")
                if resp.status==200 and "json" in ct:
                    body=await resp.json()
                    items=_items(body)
                    if items: captured.append(items)
            except Exception: pass
        page.on("response",on_resp)
        try:
            await page.goto(CLERK_BASE,timeout=60000,wait_until="domcontentloaded")
            # Network silence is not search readiness: analytics/challenges may
            # keep requests active. Require the actual bounded-search controls.
            for _ in range(30):
                visible_text=await page.inner_text("body")
                if re.search(r"performing security verification|verify you are (?:a human|not a bot)|"
                             r"security service to protect against malicious bots|access denied|host not",
                             visible_text,re.I):
                    raise RuntimeError("County portal access blocked: security verification or access denial; "
                                       "refusing collection (no bypass attempted)")
                date_inputs=await page.query_selector_all(".react-datepicker__input")
                search=await page.query_selector("button[type='submit']")
                if len(date_inputs)==2 and search:
                    ready=await search.is_visible() and await search.is_enabled()
                    for field in date_inputs:
                        ready=ready and await field.is_visible() and await field.is_editable()
                    if ready: break
                await asyncio.sleep(1)
            else:
                raise RuntimeError("County search form not ready; refusing unbounded collection")
            print(f"  ✅ {await page.title()}")
            for txt in ["Close","Accept","I Agree","Continue","OK"]:
                try:
                    btn=page.get_by_role("button",name=re.compile(f"^{txt}$",re.I))
                    if await btn.count()>0 and await btn.first.is_visible():
                        await btn.first.click(); await asyncio.sleep(1.5)
                        print(f"  ✅ Dismissed: {txt}"); break
                except Exception: pass
            date_inputs=await page.query_selector_all(".react-datepicker__input")
            if len(date_inputs)!=2:
                raise RuntimeError("County date controls disappeared; refusing unbounded collection")
            for di,val in [(0,start_mm),(1,end_mm)]:
                await date_inputs[di].click()
                await page.keyboard.press("Control+a")
                await page.keyboard.press("Delete")
                await date_inputs[di].fill(val)
                await asyncio.sleep(0.5)
                await page.keyboard.press("Escape")
            print(f"  ✅ Dates: {start_mm} → {end_mm}")
            # Submit the control whose readiness was validated; never swallow
            # click failures and mistake stale/default results for this window.
            await search.click()
            await asyncio.sleep(5)
            for _ in range(30):
                html=await page.content()
                if re.search(r"loading results|please wait",html,re.I):
                    await asyncio.sleep(1); continue
                soup=BeautifulSoup(html,"lxml")
                trows=[r for r in soup.find_all("tr") if len(r.find_all("td"))>=4]
                if trows or captured: print(f"  ✅ {len(trows)} rows"); break
                await asyncio.sleep(1)
            for items in captured:
                for row in items:
                    if isinstance(row,dict):
                        rec=_api_row(row)
                        if rec: all_recs.append(rec)
            html=await page.content()
            html_recs=parse_html(html,verbose=True)
            all_recs.extend(html_recs)
            # Sample types for debug
            if html_recs:
                from collections import Counter
                raw_types=Counter(r.get("raw_type","?") for r in html_recs[:100])
                print(f"  Sample types seen: {dict(raw_types.most_common(10))}")
            print(f"  Page 1: {len(html_recs)} records")
            seen_pages={frozenset(r["doc_num"] for r in (html_recs or all_recs))}
            page_num=2
            while True:
                nxt=None
                for ns in [
                    "button[aria-label*='next' i]:not([disabled])",
                    "a[aria-label*='next' i]",
                    "li.next:not(.disabled) a",
                    "button:has-text('›'):not([disabled])",
                ]:
                    el=await page.query_selector(ns)
                    if el and await el.is_visible():
                        dis=await el.get_attribute("disabled")
                        ard=await el.get_attribute("aria-disabled")
                        cls=await el.get_attribute("class") or ""
                        if not dis and ard!="true" and "disabled" not in cls:
                            nxt=el; break
                if not nxt: print(f"  ✅ Done — {page_num-1} pages"); break
                if page_num>2000:
                    raise RuntimeError("Pagination exceeded 2000 pages with Next still available")
                captured.clear()
                await nxt.click(); await asyncio.sleep(2)
                for _ in range(15):
                    # Inspect rendered text, not scripts/styles containing the word loading.
                    h=await page.inner_text("body")
                    if not re.search(r"loading|please wait",h,re.I): break
                    await asyncio.sleep(1)
                else:
                    raise RuntimeError(f"Pagination page {page_num} is still loading")
                page_recs=[]
                for items in captured:
                    for row in items:
                        if isinstance(row,dict):
                            rec=_api_row(row)
                            if rec: page_recs.append(rec)
                more=parse_html(await page.content())
                fingerprint=frozenset(r["doc_num"] for r in (more or page_recs))
                if not fingerprint:
                    raise RuntimeError(f"No documents after navigating to page {page_num}")
                if fingerprint in seen_pages:
                    raise RuntimeError(f"Repeated document page at page {page_num}")
                seen_pages.add(fingerprint)
                all_recs.extend(page_recs)
                all_recs.extend(more)
                if page_num%10==0: print(f"  Page {page_num}: {len(all_recs)}")
                page_num+=1
        except Exception as e:
            print(f"\n  ✗ {e}")
            import traceback; traceback.print_exc()
            raise
        finally:
            await browser.close()
    return all_recs

def _items(body):
    if isinstance(body,list): return body
    if isinstance(body,dict):
        for k in ["hits","data","results","instruments","records","rows","items","value"]:
            v=body.get(k)
            if isinstance(v,list) and v: return v
            if isinstance(v,dict):
                inner=v.get("hits") or v.get("data") or []
                if inner: return inner
    return []

def _api_row(row):
    try:
        doc_num=safe(row.get("instrumentNumber") or row.get("docNumber") or
                     row.get("id") or row.get("documentNumber") or "")
        if not doc_num: return None
        raw_type=safe(row.get("docType") or row.get("documentType") or "")
        code,label,is_target=normalise_type(raw_type)
        filed=to_iso(row.get("filedDate") or row.get("recordedDate") or "")
        def names(keys):
            for k in keys:
                v=row.get(k)
                if not v: continue
                if isinstance(v,list):
                    parts=[safe(g.get("name") or g.get("fullName") or str(g)) for g in v if g]
                    if parts: return "; ".join(p for p in parts if p)
                elif isinstance(v,str) and v.strip(): return v.strip()
            return ""
        rec=blank_rec(code,label)
        rec.update({
            "doc_num":      doc_num,
            "raw_type":     raw_type,
            "filed":        filed,
            "owner":        names(["grantors","grantor","seller","debtor"]),
            "grantee":      names(["grantees","grantee","lender","trustee"]),
            "amount":       parse_amt(row.get("consideration") or row.get("amount") or 0),
            "legal":        safe(row.get("legalDescription") or row.get("legal") or ""),
            "clerk_url":    f"{CLERK_BASE}/doc/{doc_num}",
            "is_motivated": is_target,
        })
        return rec
    except: return None

# ── BCAD Parcel Lookup ────────────────────────────────────────────────────────
class ParcelLookup:
    ENDPOINT = "https://maps.bcad.org/arcgis/rest/services/PAMapSearch/MapServer/9/query"
    FIELDS = "pacs_prop_id,prop_val_yr,owner_name,situs,addr_line1,addr_line2,addr_line3,addr_city,addr_state,addr_zip"
    PAGE_SIZE = 500
    BATCH_SIZE = 50
    QUERY_BYTES = 1900
    BUDGET_SECONDS = 2400

    def _remaining(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("BCAD optional lookup budget exhausted")
        return remaining

    def _sleep(self, seconds):
        time.sleep(min(seconds, self._remaining()))
        self._remaining()

    def _progress(self):
        print(f"  BCAD names={self._name_count} batches={self._batch_count} "
              f"completed={self._completed} elapsed={time.monotonic() - self._started:.1f}s "
              f"status={self.status}")

    @staticmethod
    def _where(names):
        values = ",".join("'" + n.replace("'", "''") + "'" for n in names)
        return f"UPPER(owner_name) IN ({values})"

    def _page_params(self, where, offset):
        return {"where": where, "outFields": self.FIELDS, "returnGeometry": "false",
                "orderByFields": "pacs_prop_id,prop_val_yr,owner_name",
                "resultOffset": offset, "resultRecordCount": self.PAGE_SIZE}

    def _batches(self, names):
        from urllib.parse import urlencode
        batches, batch = [], []
        for name in names:
            self._remaining()
            candidate = batch + [name]
            where = self._where(candidate)
            forms = (self._page_params(where, 50000),
                     {"where": where, "returnCountOnly": "true"})
            fits = len(candidate) <= self.BATCH_SIZE and all(
                len(urlencode({"f": "json", **p}).encode("ascii")) <= self.QUERY_BYTES
                for p in forms)
            if not fits:
                if not batch:
                    raise RuntimeError("BCAD exact name exceeds query byte limit")
                batches.append(batch)
                batch = [name]
                where = self._where(batch)
                if any(len(urlencode({"f": "json", **p}).encode("ascii")) > self.QUERY_BYTES
                       for p in (self._page_params(where, 50000),
                                 {"where": where, "returnCountOnly": "true"})):
                    raise RuntimeError("BCAD exact name exceeds query byte limit")
            else:
                batch = candidate
        if batch:
            batches.append(batch)
        return batches

    def __init__(self, owners=(), session=None):
        self.idx = {}
        self.status = "not_requested"
        self._started = time.monotonic()
        self._deadline = self._started + self.BUDGET_SECONDS
        self._batch_count = self._completed = 0
        names = sorted({k for owner in owners for k in self._v(owner or "") if len(k) <= 160})
        self._name_count = len(names)
        if not names:
            return
        self.sess = session or requests.Session()
        try:
            self.status = "loading"
            self._load(names)
            self._remaining()
            self.status = "complete"
        except Exception:
            # Optional enrichment never exposes partial matches or exception URLs.
            self.idx.clear()
            self.status = "unavailable"
        self._progress()

    def _query(self, params):
        payload = None
        try:
            for attempt in range(3):
                remaining = self._remaining()
                # Cooperative elapsed budget: requests' timeout bounds inactivity,
                # not an adversarial drip-fed response's total wall time.
                response = self.sess.get(self.ENDPOINT, params={"f": "json", **params},
                                         timeout=min(45, remaining))
                self._remaining()
                if (response.status_code == 429 or 500 <= response.status_code < 600) and attempt < 2:
                    self._sleep(2 ** attempt)
                    continue
                response.raise_for_status()
                payload = response.json()
                self._remaining()
                break
        except TimeoutError:
            raise
        except Exception:
            raise RuntimeError("BCAD request failed") from None
        if not isinstance(payload, dict) or "error" in payload:
            raise RuntimeError("BCAD returned an API error")
        return payload

    def _count(self, where):
        count = self._query({"where": where, "returnCountOnly": "true"}).get("count")
        if type(count) is not int or not 0 <= count <= 50000:
            raise RuntimeError("BCAD returned an invalid or excessive targeted count")
        return count

    def _load(self, names):
        # Retain every sorted exact-name variant, bounded by encoded GET bytes.
        batches = self._batches(names)
        self._batch_count = len(batches)
        self._remaining()
        self._progress()
        for batch in batches:
            self._remaining()
            where = self._where(batch)
            expected = self._count(where)
            rows = []
            seen = set()
            while len(rows) < expected:
                payload = self._query(self._page_params(where, len(rows)))
                features = payload.get("features")
                if not isinstance(features, list) or not features:
                    raise RuntimeError("BCAD pagination ended before the advertised count")
                for feature in features:
                    self._remaining()
                    row = feature.get("attributes") if isinstance(feature, dict) else None
                    if not isinstance(row, dict):
                        raise RuntimeError("BCAD returned a malformed feature")
                    pid, year, owner = row.get("pacs_prop_id"), row.get("prop_val_yr"), row.get("owner_name")
                    if type(pid) is not int or type(year) is not int or not isinstance(owner, str) or not owner.strip():
                        raise RuntimeError("BCAD returned an invalid property identity")
                    identity = (pid, year, owner)
                    if identity in seen:
                        raise RuntimeError("BCAD repeated a property page")
                    seen.add(identity)
                    rows.append(row)
                if len(rows) > expected:
                    raise RuntimeError("BCAD exceeded the advertised count")
                if len(rows) < expected:
                    self._sleep(0.2)
            if self._count(where) != expected:
                raise RuntimeError("BCAD count changed during pagination")
            for row in rows:
                self._remaining()
                self._add(row)
            self._remaining()
            self._completed += 1
            if self._completed % 25 == 0:
                self._progress()
            self._sleep(0.2)
    def _add(self,row):
        owner=(row.get("owner_name") or row.get("owner") or "").upper().strip()
        if not owner: return
        p={"prop_address":row.get("situs") or row.get("situs_address") or row.get("site_address",""),
           "prop_city":row.get("situs_city", ""),
           "prop_zip":row.get("situs_zip", ""),
           "mail_address":row.get("mail_address") or ", ".join(safe(row.get(f)) for f in ("addr_line1", "addr_line2", "addr_line3") if safe(row.get(f))),
           "mail_city":row.get("addr_city") or row.get("mail_city", ""),
           "mail_state":row.get("addr_state") or row.get("mail_state", ""),
           "mail_zip":row.get("addr_zip") or row.get("mail_zip", "")}
        identity = (row["pacs_prop_id"], row["prop_val_yr"])
        p["bcad_property_id"], p["bcad_data_year"] = identity
        for k in self._v(owner):
            self.idx.setdefault(k, {})[identity] = p

    @staticmethod
    def _v(name):
        name = re.sub(r"\s+", " ", name).strip().upper()
        if not name or ("," not in name and len(name.split()) < 2):
            return []
        variants = {name}
        if "," in name:
            last, first = (part.strip() for part in name.split(",", 1))
            if not last or not first:
                return []
            variants.update((f"{last}, {first}", f"{last},{first}", f"{first} {last}", f"{last} {first}"))
        elif 2 <= len(name.split()) <= 4 and not any(
                token in name.split() for token in ("LLC", "INC", "CORP", "LTD", "TRUST", "BANK")):
            parts = name.split()
            variants.update((f"{parts[-1]}, {' '.join(parts[:-1])}", f"{parts[-1]},{' '.join(parts[:-1])}"))
        # Never index or query a surname/first name alone.
        return sorted(variants)

    def lookup(self, owner):
        matches = {}
        for key in self._v(owner or ""):
            matches.update(self.idx.get(key, {}))
        if len({pid for pid, year in matches}) != 1:
            return {}
        # BCAD may expose several valuation years; no values are used as scores.
        return matches[max(matches, key=lambda identity: identity[1])]

# ── CSV ───────────────────────────────────────────────────────────────────────
def export_csv(records,path):
    fields=["First Name","Last Name",
            "Mailing Address","Mailing City","Mailing State","Mailing Zip",
            "Property Address","Property City","Property State","Property Zip",
            "Lead Type","Document Type","Date Filed","Document Number",
            "Amount/Debt Owed","Seller Score","Motivated Seller Flags",
            "Source","Public Records URL"]
    with open(path,"w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader()
        for r in records:
            fn,ln=split_name(r.get("owner",""))
            w.writerow({
                "First Name":fn,"Last Name":ln,
                "Mailing Address":r.get("mail_address",""),
                "Mailing City":r.get("mail_city",""),
                "Mailing State":r.get("mail_state","TX"),
                "Mailing Zip":r.get("mail_zip",""),
                "Property Address":r.get("prop_address",""),
                "Property City":r.get("prop_city","San Antonio"),
                "Property State":r.get("prop_state","TX"),
                "Property Zip":r.get("prop_zip",""),
                "Lead Type":r.get("cat_label",""),
                "Document Type":r.get("doc_type",""),
                "Date Filed":r.get("filed",""),
                "Document Number":r.get("doc_num",""),
                "Amount/Debt Owed":r.get("amount",""),
                "Seller Score":r.get("score",0),
                "Motivated Seller Flags":" | ".join(r.get("flags",[])),
                "Source":"Bexar County Clerk",
                "Public Records URL":r.get("clerk_url",""),
            })

# ── Google Sheets ─────────────────────────────────────────────────────────────
def push_to_sheets(records):
    print("\n📊 Pushing to Google Sheets …")
    creds_json=os.environ.get("GOOGLE_CREDENTIALS","")
    if not creds_json: print("  ⚠  GOOGLE_CREDENTIALS not set"); return
    try:
        import google.oauth2.service_account as sa
        import googleapiclient.discovery as discovery
        creds=sa.Credentials.from_service_account_info(
            json.loads(creds_json),
            scopes=["https://www.googleapis.com/auth/spreadsheets",
                    "https://www.googleapis.com/auth/drive"])
        svc=discovery.build("sheets","v4",credentials=creds,cache_discovery=False)
        sheet=svc.spreadsheets()
        result=sheet.values().get(
            spreadsheetId=SHEET_ID,
            range=f"{SHEET_NAME}!A:V").execute()
        existing=result.get("values",[])
        existing_nums=set()
        for row in existing[1:]:
            if len(row)>13 and row[13]: existing_nums.add(str(row[13]).strip())
        print(f"  Existing rows: {len(existing)-1 if existing else 0}")
        new_recs=[r for r in records
                  if str(r.get("doc_num","")).strip() not in existing_nums]
        print(f"  New to add: {len(new_recs)}")
        if not new_recs: print("  ✅ Sheet up to date"); return
        def make_row(r):
            fn,ln=split_name(r.get("owner",""))
            return [fn,ln,
                r.get("mail_address",""),r.get("mail_city",""),
                r.get("mail_state","TX"),r.get("mail_zip",""),
                r.get("prop_address",""),r.get("prop_city","San Antonio"),
                r.get("prop_state","TX"),r.get("prop_zip",""),
                r.get("cat_label",""),r.get("doc_type",""),
                r.get("filed",""),r.get("doc_num",""),
                str(r.get("amount","")),str(r.get("score",0)),
                " | ".join(r.get("flags",[])),
                "Bexar County Clerk",r.get("clerk_url",""),
                "","",""]
        new_rows=[make_row(r) for r in new_recs]
        if not existing:
            sheet.values().update(
                spreadsheetId=SHEET_ID,range=f"{SHEET_NAME}!A1",
                valueInputOption="RAW",
                body={"values":[SHEET_HEADERS]+new_rows}).execute()
            print(f"  ✅ Created with {len(new_rows)} leads")
        else:
            sheet.batchUpdate(
                spreadsheetId=SHEET_ID,
                body={"requests":[{"insertDimension":{
                    "range":{"sheetId":0,"dimension":"ROWS",
                             "startIndex":1,"endIndex":1+len(new_rows)},
                    "inheritFromBefore":False}}]}).execute()
            sheet.values().update(
                spreadsheetId=SHEET_ID,range=f"{SHEET_NAME}!A2",
                valueInputOption="RAW",body={"values":new_rows}).execute()
        print(f"  ✅ {len(new_rows)} new leads added to top of sheet")
        print(f"  🔗 https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit")
    except Exception as e:
        print(f"  ✗ Sheets error: {e}")
        import traceback; traceback.print_exc()

# ── Main ──────────────────────────────────────────────────────────────────────
async def main():
    print("="*60)
    print("  Bexar County Motivated Seller Scraper")
    print(f"  {datetime.utcnow().isoformat()} UTC")
    print("="*60)

    s_mm,e_mm   = date_range_mm()
    s_iso,e_iso = date_range_iso()
    import os
    local_path = os.environ.get("LOCAL_COUNTY_SOURCE")
    if local_path:
        if not os.environ.get("LOCAL_SOURCE_END_DATE"):
            raise ValueError("LOCAL_SOURCE_END_DATE is required for local sources")
        try:
            from scraper.local_source_bounds import resolve_local_source_bounds
        except ModuleNotFoundError:
            from local_source_bounds import resolve_local_source_bounds
        try:
            local_lookback = int(os.environ.get("LOOKBACK_DAYS", "7"))
        except ValueError:
            raise ValueError("Invalid local source bounds") from None
        s_iso,e_iso = resolve_local_source_bounds(os.environ["LOCAL_SOURCE_END_DATE"], local_lookback)
    print(f"\n📅 Window: {s_iso} → {e_iso}")
    print(f"   Target types: {', '.join(DOC_TYPE_MAP.values())}\n")

    if local_path:
        try:
            from scraper.local_source_handoff import load_local_source
        except ModuleNotFoundError:
            from local_source_handoff import load_local_source
        raw_records = load_local_source(local_path, os.environ.get("LOCAL_SOURCE_SHA256", ""), s_iso, e_iso)
        resolve_local_source_bounds(e_iso, local_lookback)
        all_recs = []
        for raw in raw_records:
            code, label, is_target = normalise_type(raw["raw_type"])
            record = blank_rec(code, label)
            for field in ("doc_num", "filed", "owner", "grantee", "legal", "prop_address", "book", "lot", "block", "raw_type"):
                record[field] = raw[field]
            record["source_record_id"] = raw["source_record_id"]
            record["is_motivated"] = is_target
            record["clerk_url"] = CLERK_BASE
            all_recs.append(record)
    else:
        proxy_host,proxy_port = find_working_proxy()

        all_recs=[]
        proxies_to_try=[]
        if proxy_host:
            proxies_to_try.append((proxy_host,proxy_port))
            proxies_to_try+=[(h,p) for h,p in PROXY_LIST if (h,p)!=(proxy_host,proxy_port)]
        else:
            proxies_to_try=[(None,None)]

        # Keep individual searches below the portal's observed 10,000-result ceiling.
        # Finish every window before exporting any part of the requested lookback.
        cursor=datetime.strptime(s_iso,"%Y-%m-%d")
        last_day=datetime.strptime(e_iso,"%Y-%m-%d")
        while cursor<=last_day:
            window_end=min(cursor+timedelta(days=6),last_day)
            window_start_iso=cursor.strftime("%Y-%m-%d")
            print(f"\n📅 Collecting window: {window_start_iso} → {window_end:%Y-%m-%d}")
            window_recs=[]
            last_error=None
            for ph,pp in proxies_to_try:
                print(f"\n🏛  Scraping via {'proxy '+ph if ph else 'direct'} …")
                try:
                    recs=await playwright_scrape(cursor.strftime("%m/%d/%Y"),
                        window_end.strftime("%m/%d/%Y"),window_start_iso,ph,pp)
                except Exception as exc:
                    # Failed attempts never return partial records. Restart this
                    # entire window on the next configured route, not the next page.
                    last_error=exc
                    print(f"  ✗ Incomplete window ({type(exc).__name__}); trying next …")
                    continue
                if recs:
                    window_recs=recs
                    print(f"  ✅ {len(recs)} raw records")
                    break
                print("  ✗ Trying next …")
            if not window_recs:
                if last_error is not None:
                    raise last_error
                raise RuntimeError(f"No complete scrape for window {window_start_iso}; refusing to export")
            all_recs.extend(window_recs)
            cursor=window_end+timedelta(days=1)

    if not all_recs:
        raise RuntimeError("No complete scrape returned records; refusing to export")

    # Dedup
    seen=set(); unique=[]
    for r in all_recs:
        k=f"{r['doc_num']}|{r.get('doc_type','')}"
        if k not in seen: seen.add(k); unique.append(r)

    # Date filter
    in_window=[]
    for r in unique:
        fd=r.get("filed","")
        if not fd or fd>=s_iso: in_window.append(r)

    print(f"\n  Raw: {len(all_recs)} | Unique: {len(unique)} | In window: {len(in_window)}")

    # Enrichment is optional and only requested after complete collection.
    print("\n📦 Loading BCAD parcel data …")
    parcel = ParcelLookup(owners=[r.get("owner", "") for r in in_window if r.get("is_motivated")])

    # Enrich + score — keep only target types
    motivated=[]
    for r in in_window:
        hit=parcel.lookup(r.get("owner",""))
        if hit:
            # Fill each missing address as one coherent group. Default TX/San
            # Antonio fields must not survive an out-of-city/state match.
            for fields in [("prop_address", "prop_city", "prop_zip"),
                           ("mail_address", "mail_city", "mail_state", "mail_zip")]:
                if safe(r.get(fields[0])).upper() in ("", "N/A", "-") and hit.get(fields[0]):
                    for field in fields:
                        r[field] = hit.get(field, "")
        r["flags"],r["score"]=score_record(r,s_iso)
        if r.get("is_motivated"):
            motivated.append(r)

    motivated.sort(key=lambda x:x["score"],reverse=True)

    # Freeze ALL enriched SUBTRST filings before owner merge or exclusions.
    # Use in_window, not motivated: no score/business/contact predicate applies.
    try:
        from scraper.subtrst_sheet_sync import capture_subtrst, persist_archive
    except ModuleNotFoundError:
        from subtrst_sheet_sync import capture_subtrst, persist_archive
    subtrst_capture = capture_subtrst(in_window)

    # ── Owner-level merge ─────────────────────────────────────────────────────
    # If the same owner has multiple filings, stack their flags/doc types and
    # keep the highest score. This prevents burning 2 skip traces on one person.
    def owner_key(r):
        """Normalised key: uppercase, strip punctuation, last+first tokens."""
        raw = re.sub(r"[^A-Z0-9 ]", "", (r.get("owner") or "").upper().strip())
        return re.sub(r"\s+", " ", raw)

    owner_map = {}
    for r in motivated:
        k = owner_key(r)
        if not k:
            owner_map[id(r)] = r   # anonymous — keep as-is
            continue
        if k not in owner_map:
            owner_map[k] = dict(r)
            owner_map[k]["_doc_types"] = [r.get("doc_type","")]
            owner_map[k]["_doc_nums"]  = [r.get("doc_num","")]
        else:
            existing = owner_map[k]
            # Stack doc types and flags
            dt = r.get("doc_type","")
            if dt and dt not in existing["_doc_types"]:
                existing["_doc_types"].append(dt)
            dn = r.get("doc_num","")
            if dn and dn not in existing["_doc_nums"]:
                existing["_doc_nums"].append(dn)
            for flag in r.get("flags",[]):
                if flag not in existing["flags"]:
                    existing["flags"].append(flag)
            # Raise score if stacking distress signals (cap 100)
            if r["score"] > existing["score"]:
                existing["score"] = r["score"]
            if len(existing["_doc_types"]) > 1:
                existing["score"] = min(existing["score"] + 10, 100)
                if "Multiple distress signals" not in existing["flags"]:
                    existing["flags"].append("Multiple distress signals")
            # Prefer the record with the best address
            if not existing.get("prop_address") and r.get("prop_address"):
                for f in ["prop_address","prop_city","prop_zip",
                          "mail_address","mail_city","mail_state","mail_zip"]:
                    existing[f] = r.get(f, existing.get(f,""))

    motivated = list(owner_map.values())
    # Rebuild doc_num as pipe-joined list for multi-filing owners
    for r in motivated:
        if "_doc_nums" in r:
            r["doc_num"] = " | ".join(r.pop("_doc_nums"))
            r.pop("_doc_types", None)

    motivated.sort(key=lambda x:x["score"],reverse=True)
    print(f"  ✅ After owner merge: {len(motivated)} unique owners")

    # ── Institutional lender / government exclusion ───────────────────────────
    # These are lenders, servicers, credit unions, and agencies that appear on
    # tax delinquency filings as the creditor — NOT motivated sellers. Drop them.
    INSTITUTION_KEYWORDS = (
        "BANK", "MORTGAGE", "LENDING", "LENDER", "FINANCIAL", "FINANCE",
        "CREDIT UNION", "FEDERAL CREDIT", "FEDERAL SAVINGS",
        "FEDERAL RESERVE", "FEDERAL DEPOSIT",
        "FANNIE MAE", "FREDDIE MAC", "GINNIE MAE",
        "HOUSING AND URBAN DEVELOPMENT", "HUD", "FHA", "VA LOAN",
        "SECRETARY OF", "DEPARTMENT OF", "UNITED STATES OF AMERICA",
        "STATE OF TEXAS", "STATE OF ", "COUNTY OF", "CITY OF",
        "INTERNAL REVENUE", "IRS", "COMPTROLLER",
        "WELLS FARGO", "JPMORGAN", "CHASE BANK", "BANK OF AMERICA",
        "CITIBANK", "CITIGROUP", "US BANK", "USBANK",
        "ROCKET MORTGAGE", "QUICKEN LOAN", "PENNYMAC", "NEWREZ",
        "LOANCARE", "NATIONSTAR", "MR. COOPER", "MR COOPER",
        "SELENE FINANCE", "OCWEN", "PHH MORTGAGE", "SPECIALIZED LOAN",
        "ELECTRONIC REGISTRATION SYSTEMS", "MERS",
        "RANDOLPH-BROOKS", "BROADWAY BANK", "FROST BANK",
        "SECURITY STATE BANK", "GENERATIONS COMMUNITY",
        "TRUSTMARK", "AMERIPRISE", "AMERITAS",
        "HOMEOWNERS ASSOCIATION", "OWNERS ASSOCIATION", "COMMUNITY ASSOCIATION",
        "CONDOMINIUM ASSOCIATION", "TOWNHOUSE ASSOCIATION",
        "RESIDENTIAL COMMUNITY", "COMMUNITY INC",
        "HABITAT FOR HUMANITY", "AFFORDABLE HOUSING",
        "VETERANS LAND BOARD", "SMALL BUSINESS ADMINISTRATION",
        "INSURANCE COMPANY", "HOSPITAL DISTRICT",
        "HOMES OF TEXAS", "HOMES LLC", "HOMES LTD",
        "CONSTRUCTION LTD", "CONSTRUCTION LLC",
    )
    before_institution_filter = len(motivated)
    motivated = [
        r for r in motivated
        if not any(k in (r.get("owner") or "").upper() for k in INSTITUTION_KEYWORDS)
    ]
    dropped = before_institution_filter - len(motivated)
    if dropped:
        print(f"  🏦 Filtered out {dropped} institutional/lender records")

    # ── Business / LLC filter ─────────────────────────────────────────────────
    # Tag corp-owned records — excluded from skip trace queue but kept in sheet
    BUSINESS_KEYWORDS = ("LLC","INC","CORP","LTD","TRUST","LP ","L.P.","ASSOC",
                         "PROPERTIES","HOLDINGS","INVESTMENTS","REALTY","GROUP",
                         "PARTNERS","VENTURES","CAPITAL","FUND","ESTATE OF")
    for r in motivated:
        own = (r.get("owner") or "").upper()
        r["is_business"] = any(k in own for k in BUSINESS_KEYWORDS)
        if r["is_business"] and "Business / LLC owner" not in r["flags"]:
            r["flags"].append("Business / LLC owner")

    # Breakdown
    from collections import Counter
    type_counts=Counter(r["doc_type"] for r in motivated)
    print(f"\n  📊 Lead breakdown:")
    for dt,cnt in sorted(type_counts.items(),key=lambda x:-x[1]):
        label=DOC_TYPE_MAP.get(dt,dt)
        print(f"    {label:30} {cnt}")

    with_addr =sum(1 for r in motivated if r.get("prop_address") and r["prop_address"]!="N/A")
    high_score=[r for r in motivated if r["score"]>=70]

    print(f"\n  ✅ Total motivated leads: {len(motivated)}")
    print(f"  ✅ High score (70+):      {len(high_score)}")
    print(f"  ✅ With address:          {with_addr}")

    # Save only after the full requested collection has succeeded. Historical
    # seeds remain intact; this independent archive never changes old exports.
    if subtrst_capture:
        persist_archive(DATA_DIR/"subtrst_records.json", subtrst_capture,
                        datetime.utcnow().isoformat()+"Z")

    # Save
    payload={
        "scrape_complete": True,
        "fetched_at":   datetime.utcnow().isoformat()+"Z",
        "source":       "Bexar County Clerk / BCAD",
        "data_range":   f"{s_iso} to {e_iso}",
        "total":        len(motivated),
        "with_address": with_addr,
        "records":      motivated,
    }
    for dest in [DASH_DIR/"records.json",DATA_DIR/"records.json"]:
        dest.write_text(json.dumps(payload,indent=2,default=str))
        print(f"💾 {dest}")

    export_csv(motivated,DATA_DIR/"leads.csv")
    print(f"📊 {DATA_DIR/'leads.csv'}")

    push_to_sheets(motivated)

    print(f"\n🎉 Done — {len(motivated)} leads | {len(high_score)} high score (70+).\n")

if __name__=="__main__":
    asyncio.run(main())
