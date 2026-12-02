"""Synthetic-only tests for the authenticated local source protocol."""
import copy
import unittest

from scraper.local_county_source import CollectionError, parse_page, collect_window

START = END = "2026-11-19"
URL = ("https://bexar.tx.publicsearch.us/results?department=RP&keywordSearch=false"
       "&recordedDateRange=20261119%2C20261119&searchOcrText=false&searchType=quickSearch")
HEADER = ["Select all documents", "Actions", "Document status icons"] + [
    name + ", activate to sort" for name in
    ["Grantor", "Grantee", "Doc Type", "Recorded Date", "Doc Number",
     "Book/Volume/Page", "Legal Description", "Lot", "Block", "NCB",
     "County Block", "Property Address"]]


def row(n=1):
    return [f"Document {334266220+n}, not selected, checkbox",
            f"More options for document {334266220+n}", "", "SYNTHETIC OWNER",
            "SYNTHETIC GRANTEE", "DEED", "11/19/2026", f"2026{n:07d}",
            "BOOK", "SYNTHETIC LEGAL", "1", "2", "3", "4", "N/A"]


def page(start=1, end=2, total=2):
    return {"url": URL,
            "texts": [f'{start}-{end} of {total} results for "11/19/2026-11/19/2026"',
                      f"{start}-{end} of {total} results for"],
            "rows": [HEADER[:]] + [row(n) for n in range(start, end+1)],
            "controls": [{"type": 50000, "name": "next page", "enabled": end < total}]}


class Driver:
    def __init__(self, pages):
        self.pages = pages
        self.index = 0

    def snapshot(self):
        return copy.deepcopy(self.pages[self.index])

    def next_page(self):
        self.index += 1


class LocalCountySourceTests(unittest.TestCase):
    def test_observed_native_limit_offset_are_verified_against_page_range(self):
        snapshot = page(51, 100, 809)
        snapshot['url'] += '&limit=50&offset=50'
        self.assertEqual(parse_page(snapshot, START, END)['start'], 51)
        for suffix in ('&limit=50&offset=0', '&limit=50&offset=-1',
                       '&limit=all&offset=50', '&limit=25&offset=50'):
            bad = page(51, 100, 809)
            bad['url'] += suffix
            with self.subTest(suffix=suffix), self.assertRaises(CollectionError):
                parse_page(bad, START, END)

    def test_observed_recorded_dates_allow_single_digit_month_without_changing_calendar_date(self):
        snapshot = page(1, 1, 1)
        snapshot['url'] = URL.replace('20261119%2C20261119', '20260826%2C20260901')
        snapshot['texts'] = ['1-1 of 1 results for "08/26/2026-09/01/2026"', '1-1 of 1 results for']
        snapshot['rows'][1][6] = '8/26/2026'
        self.assertEqual(parse_page(snapshot, '2026-08-26', '2026-09-01')['records'][0]['filed'], '2026-08-26')
        for invalid in ('8/32/2026', '8/26/2025', ' 8/26/2026', '8/26/2026extra'):
            snapshot['rows'][1][6] = invalid
            with self.subTest(value=invalid), self.assertRaises(CollectionError):
                parse_page(snapshot, '2026-08-26', '2026-09-01')

    def test_rejects_unproven_query_scope(self):
        invalid = [URL.replace("https:", "http:"),
                   URL.replace("bexar.tx", "other.tx"), URL.replace("/results?", "/other?"),
                   URL.replace("department=RP", "department=OPR"),
                   URL.replace("20261119%2C20261119", "20261118%2C20261119"),
                   URL + "&searchTerm=", URL + "&keywords=abc", URL + "&docTypes=DEED",
                   URL + "&department=RP", URL + "&unknown=1",
                   URL.replace("keywordSearch=false", "keywordSearch=true"),
                   URL.replace("searchOcrText=false", "searchOcrText=true"),
                   URL.replace("searchType=quickSearch", "searchType=advancedSearch"),
                   URL.replace("department=RP&", ""),
                   URL.replace("https://", "https://user@"), URL + "#hidden"]
        for url in invalid:
            snapshot = page()
            snapshot["url"] = url
            with self.subTest(url=url), self.assertRaises(CollectionError):
                parse_page(snapshot, START, END)
        for start, end in [("2026-11-31", END), (END, "2026-11-18"),
                           ("20261119", END), (None, END)]:
            with self.subTest(start=start, end=end), self.assertRaises(CollectionError):
                parse_page(page(), start, end)
        snapshot = page()
        snapshot["url"] += "&page=1&pageSize=50&sortBy=docNumber&sortOrder=asc"
        self.assertEqual(parse_page(snapshot, START, END)["total"], 2)

    def test_rejects_ambiguous_or_inconsistent_page_evidence(self):
        cases = []
        for field, value in [("texts", []), ("texts", ["Loading"]),
                             ("texts", ["1-2 of 10000 results for"]),
                             ("texts", ["1-2 of 2 results for", "1-2 of 3 results for"]),
                             ("texts", ["0-1 of 2 results for"]),
                             ("texts", ["2-1 of 2 results for"]),
                             ("texts", ["1-3 of 2 results for"]),
                             ("texts", ["1-1 of 2 results for"]),
                             ("rows", []), ("rows", [HEADER]),
                             ("controls", []),
                             ("controls", [{"type":50000,"name":"next page","enabled":True}]),
                             ("controls", [{"type":50000,"name":"next page","enabled":"false"}])]:
            snapshot = page()
            snapshot[field] = value
            cases.append(snapshot)
        snapshot = page()
        snapshot["controls"] *= 2
        cases.append(snapshot)
        snapshot = page()
        snapshot["controls"][0]["type"] = 50004
        cases.append(snapshot)
        for index in range(15):
            snapshot = page()
            snapshot["rows"][0][index] = "Unexpected column"
            cases.append(snapshot)
        for index, value in [(0, "Document ???, not selected, checkbox"),
                             (7, " 20260000001"), (7, "2026-000001"),
                             (7, "20260000001\n"), (7, "123"),
                             (6, "11/31/2026"), (6, "11/18/2026"),
                             (6, "1/19/2026"), (5, ""), (3, None)]:
            snapshot = page()
            snapshot["rows"][1][index] = value
            cases.append(snapshot)
        for length in (14, 16):
            snapshot = page()
            snapshot["rows"][1] = (row() + [""])[:length]
            cases.append(snapshot)
        cases.extend([None, {}, {"url": URL, "texts": None}])
        for index, snapshot in enumerate(cases):
            with self.subTest(case=index):
                with self.assertRaises(CollectionError) as error:
                    parse_page(snapshot, START, END)
                self.assertNotIn("SYNTHETIC", str(error.exception))

    def test_collects_all_contiguous_pages_before_marking_complete(self):
        driver = Driver([page(1, 2, 5), page(3, 4, 5), page(5, 5, 5)])
        result = collect_window(driver, START, END)
        self.assertEqual(result["start_date"], START)
        self.assertEqual(result["end_date"], END)
        self.assertEqual(result["source_total"], 5)
        self.assertEqual(result["pages"], 3)
        self.assertIs(result["source_complete"], True)
        self.assertEqual(len(result["records"]), 5)
        self.assertEqual([r["doc_num"] for r in result["records"]],
                         [row(n)[7] for n in range(1, 6)])
        self.assertEqual(driver.index, 2)
        single = collect_window(Driver([page()]), START, END)
        self.assertEqual(single["pages"], 1)

    def test_collection_rejects_gaps_overlap_total_drift_and_duplicates(self):
        sequences = [[page(2, 2, 2)], [page(1, 2, 4), page(4, 4, 4)],
                     [page(1, 2, 4), page(2, 4, 4)],
                     [page(1, 2, 4), page(1, 2, 4)],
                     [page(1, 2, 4), page(3, 5, 5)],
                     [page(1, 2, 4), page(3, 3, 3)]]
        for across_pages in (False, True):
            for duplicate_field in (0, 7):
                snapshots = [page(1, 2, 4), page(3, 4, 4)] if across_pages else [page()]
                if across_pages:
                    snapshots[1]["rows"][1][duplicate_field] = snapshots[0]["rows"][1][duplicate_field]
                else:
                    snapshots[0]["rows"][2][duplicate_field] = snapshots[0]["rows"][1][duplicate_field]
                sequences.append(snapshots)
        for index, snapshots in enumerate(sequences):
            with self.subTest(case=index), self.assertRaises(CollectionError):
                collect_window(Driver(snapshots), START, END)

    def test_driver_failures_are_sanitized(self):
        class BrokenDriver(Driver):
            def next_page(self):
                raise RuntimeError("SYNTHETIC PRIVATE ROW")
        with self.assertRaises(CollectionError) as error:
            collect_window(BrokenDriver([page(1, 2, 4)]), START, END)
        self.assertNotIn("SYNTHETIC", str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
        with self.assertRaises(CollectionError):
            collect_window(Driver([]), START, END)

    def test_explicit_zero_is_complete_only_without_table_or_conflicts(self):
        zero = {"url": URL, "texts": ['0 results for "11/19/2026-11/19/2026"'],
                "rows": [], "controls": []}
        parsed = parse_page(zero, START, END)
        self.assertEqual((parsed["start"], parsed["end"], parsed["total"]), (0, 0, 0))
        self.assertEqual(parsed["records"], [])
        result = collect_window(Driver([zero]), START, END)
        self.assertEqual(result, {"start_date": START, "end_date": END,
                                 "source_total": 0, "pages": 1, "records": [],
                                 "source_complete": True})
        for field, value in [("texts", ["No results found"]),
                             ("texts", ['0 results for "11/18/2026-11/19/2026"']),
                             ("texts", zero["texts"] + ["1-2 of 2 results for"]),
                             ("rows", [HEADER]), ("rows", [HEADER, row()]),
                             ("controls", [{"type":50000,"name":"next page","enabled":True}])]:
            invalid = copy.deepcopy(zero)
            invalid[field] = value
            with self.subTest(field=field, value=value), self.assertRaises(CollectionError):
                parse_page(invalid, START, END)
        with self.assertRaises(CollectionError):
            collect_window(Driver([page(1, 2, 4), zero]), START, END)

    def test_page_rejects_duplicates_before_driver_can_advance(self):
        for duplicate_field in (0, 7):
            snapshot = page()
            snapshot["rows"][2][duplicate_field] = snapshot["rows"][1][duplicate_field]
            with self.subTest(field=duplicate_field), self.assertRaises(CollectionError):
                parse_page(snapshot, START, END)

    def test_collects_809_synthetic_records_with_final_short_page(self):
        snapshots = [page(start, min(start + 49, 809), 809)
                     for start in range(1, 810, 50)]
        result = collect_window(Driver(snapshots), START, END)
        self.assertEqual(result["source_total"], 809)
        self.assertEqual(len(result["records"]), 809)
        self.assertEqual(result["pages"], len(snapshots))
        self.assertEqual(len({r["source_record_id"] for r in result["records"]}), 809)

    def test_normalizes_full_uia_strings_without_changing_identifiers(self):
        parsed = parse_page(page(), START, END)
        self.assertEqual((parsed["start"], parsed["end"], parsed["total"]), (1, 2, 2))
        self.assertFalse(parsed["next_enabled"])
        self.assertEqual(parsed["records"][0], {
            "source_record_id": "334266221", "doc_num": "20260000001",
            "raw_type": "DEED", "filed": START, "owner": "SYNTHETIC OWNER",
            "grantee": "SYNTHETIC GRANTEE", "legal": "SYNTHETIC LEGAL",
            "prop_address": "N/A", "book": "BOOK", "lot": "1", "block": "2"})


if __name__ == "__main__":
    unittest.main()
