"""Pure validation for snapshots from a separately authenticated local driver.

This module never opens a browser, reads credentials, exports, or logs row data.
The driver supplies snapshot() and next_page(); next_page waits for refreshed UI.
"""
import re
from datetime import date, datetime
from urllib.parse import parse_qsl, urlsplit


def validate_window(start_date, end_date):
    """Return validated inclusive date bounds; accept only ISO calendar dates."""
    try:
        if any(not isinstance(v, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v)
               for v in (start_date, end_date)):
            raise ValueError
        start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
        if start > end:
            raise ValueError
        return start, end
    except (TypeError, ValueError):
        raise CollectionError("Invalid collection date window") from None


def _validate_url(url, start, end):
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != "bexar.tx.publicsearch.us"
                or parsed.path != "/results" or parsed.fragment):
            raise ValueError
        pairs = parse_qsl(parsed.query, keep_blank_values=True, strict_parsing=True)
        query = dict(pairs)
        required = {"department": "RP", "keywordSearch": "false",
                    "searchOcrText": "false", "searchType": "quickSearch",
                    "recordedDateRange": start.strftime("%Y%m%d") + "," + end.strftime("%Y%m%d")}
        harmless = {"page", "pageSize", "sortBy", "sortOrder", "sort", "sortDirection", "limit", "offset"}
        if (len(pairs) != len(query) or set(query) - set(required) - harmless
                or any(query.get(k) != v for k, v in required.items())):
            raise ValueError
        if 'limit' in query and query['limit'] not in ('25', '50'):
            raise ValueError
        if 'offset' in query and (not re.fullmatch(r'[0-9]+', query['offset']) or int(query['offset']) >= 10000):
            raise ValueError
        return query
    except (TypeError, ValueError, AttributeError):
        raise CollectionError("Unverified county query scope") from None


class CollectionError(RuntimeError):
    """The source cannot be proved complete; no partial result is returned."""


_HEADER = ["Select all documents", "Actions", "Document status icons"] + [
    name + ", activate to sort" for name in
    ["Grantor", "Grantee", "Doc Type", "Recorded Date", "Doc Number",
     "Book/Volume/Page", "Legal Description", "Lot", "Block", "NCB",
     "County Block", "Property Address"]]
_SUMMARY = re.compile(r'([0-9]+)-([0-9]+) of ([0-9]+|[0-9]{1,3}(?:,[0-9]{3})+) results for(?: "([^"]+)")?')


def parse_page(snapshot, start_date, end_date):
    """Validate one UIA snapshot; positions are trusted only after header validation."""
    bounds = validate_window(start_date, end_date)
    if not isinstance(snapshot, dict):
        raise CollectionError("Invalid source snapshot")
    query = _validate_url(snapshot.get("url"), *bounds)
    texts, rows, controls = (snapshot.get(k) for k in ("texts", "rows", "controls"))
    if (not isinstance(texts, list) or not all(isinstance(t, str) for t in texts)
            or not isinstance(rows, list) or not isinstance(controls, list)
            or not all(isinstance(c, dict) for c in controls)):
        raise CollectionError("Invalid source snapshot structure")
    summaries = set()
    date_label = bounds[0].strftime("%m/%d/%Y") + "-" + bounds[1].strftime("%m/%d/%Y")
    for text in texts:
        if "results for" not in text:
            continue
        if text == '0 results for "' + date_label + '"':
            summaries.add((0, 0, 0))
            continue
        match = _SUMMARY.fullmatch(text)
        if not match or (match[4] is not None and match[4] != date_label):
            raise CollectionError("Unverified result summary")
        summaries.add(tuple(int(match[i].replace(",", "")) for i in (1, 2, 3)))
    if len(summaries) != 1:
        raise CollectionError("Missing or conflicting result summaries")
    start, end, total = summaries.pop()
    if 'offset' in query and int(query['offset']) != max(0, start - 1):
        raise CollectionError('URL pagination offset contradicts the result range')
    if total and 'limit' in query:
        limit = int(query['limit'])
        if end - start + 1 > limit or (end < total and end - start + 1 != limit):
            raise CollectionError('URL page limit contradicts the result range')
    if (start, end, total) == (0, 0, 0):
        # Zero wording is intentionally exact and synthetic-tested, not inferred
        # from missing rows, a loading screen, or the absence of a table alone.
        if rows or any(c.get("name") == "next page" and
                       (c.get("type") != 50000 or c.get("enabled") is not False)
                       for c in controls):
            raise CollectionError("Zero summary contradicts source UI")
        return {"start": 0, "end": 0, "total": 0, "records": [], "next_enabled": False}
    if not (1 <= start <= end <= total < 10000):
        raise CollectionError("Invalid or capped result range")
    next_buttons = [c for c in controls if c.get("name") == "next page"]
    if (len(next_buttons) != 1 or next_buttons[0].get("type") != 50000
            or type(next_buttons[0].get("enabled")) is not bool):
        raise CollectionError("Unverified next-page control")
    next_enabled = next_buttons[0]["enabled"]
    if next_enabled != (end < total):
        raise CollectionError("Next-page state contradicts source total")
    if not rows or rows[0] != _HEADER:
        raise CollectionError("Unrecognized source table header")
    if len(rows) - 1 != end - start + 1:
        raise CollectionError("Source row count contradicts range")
    records = []
    seen_ids, seen_documents = set(), set()
    for cells in rows[1:]:
        if (not isinstance(cells, list) or len(cells) != 15
                or not all(isinstance(c, str) for c in cells)):
            raise CollectionError("Invalid source table row")
        identity = re.fullmatch(r"Document ([0-9]+), not selected, checkbox", cells[0])
        if not identity or not re.fullmatch(r"[0-9]{11}", cells[7]) or not cells[5].strip():
            raise CollectionError("Invalid source record identity or type")
        document_key = (cells[7], cells[5])
        if identity[1] in seen_ids or document_key in seen_documents:
            raise CollectionError("Duplicate source record")
        seen_ids.add(identity[1])
        seen_documents.add(document_key)
        try:
            if not re.fullmatch(r"[0-9]{1,2}/[0-9]{1,2}/[0-9]{4}", cells[6]):
                raise ValueError
            filed = datetime.strptime(cells[6], "%m/%d/%Y").date()
            if not bounds[0] <= filed <= bounds[1]:
                raise ValueError
        except ValueError:
            raise CollectionError("Invalid or out-of-window recorded date") from None
        records.append({
            "source_record_id": identity[1], "doc_num": cells[7], "raw_type": cells[5],
            "filed": filed.isoformat(), "owner": cells[3], "grantee": cells[4],
            "legal": cells[9], "prop_address": cells[14], "book": cells[8],
            "lot": cells[10], "block": cells[11],
        })
    return {"start": start, "end": end, "total": total, "records": records,
            "next_enabled": next_enabled}


def collect_window(driver, start_date, end_date):
    """Collect only fully verified pages; driver waits after each next-page click.

    Returns pages as an integer number of verified snapshots. No partial result
    escapes on failure. Driver exceptions are sanitized to avoid disclosing rows.
    """
    validate_window(start_date, end_date)
    records = []
    pages = 0
    expected_start = 1
    source_total = None
    seen_ids, seen_documents = set(), set()
    while True:
        try:
            snapshot = driver.snapshot()
        except Exception:
            raise CollectionError("Local driver could not read source snapshot") from None
        page = parse_page(snapshot, start_date, end_date)
        if source_total is None:
            source_total = page["total"]
            if source_total == 0:
                expected_start = 0
        if page["total"] != source_total or page["start"] != expected_start:
            raise CollectionError("Source total changed or page range is not contiguous")
        for record in page["records"]:
            key = (record["doc_num"], record["raw_type"])
            if record["source_record_id"] in seen_ids or key in seen_documents:
                raise CollectionError("Duplicate source record")
            seen_ids.add(record["source_record_id"])
            seen_documents.add(key)
        pages += 1
        records.extend(page["records"])
        expected_start = page["end"] + 1
        if not page["next_enabled"]:
            if len(records) != source_total:
                raise CollectionError("Collected record count contradicts source total")
            return {"start_date": start_date, "end_date": end_date,
                    "source_total": source_total, "pages": pages,
                    "records": records, "source_complete": True}
        try:
            driver.next_page()
        except Exception:
            raise CollectionError("Local driver could not advance source page") from None
