"""Pure published-index bounds tests; all dates are synthetic fixtures."""
from datetime import datetime, timezone
import unittest

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)


class LocalSourceBoundsTests(unittest.TestCase):
    def resolve(self, end_date, lookback_days, now_utc=NOW):
        try:
            from scraper.local_source_bounds import resolve_local_source_bounds
        except ImportError:
            self.fail('Published-index bounds resolver is not implemented')
        return resolve_local_source_bounds(end_date, lookback_days, now_utc)

    def test_certified_end_anchors_ninety_day_span_not_capture_clock(self):
        self.assertEqual(self.resolve('2026-11-25', 90), ('2026-08-27', '2026-11-25'))

    def test_rejects_nonliteral_or_impossible_dates_with_generic_error(self):
        for value in ('20261125', '2026-W48-3', '2026-11-5', ' 2026-11-25',
                      '2026-11-25 ', '2026-11-25\n', '2026-11-25T00:00:00Z',
                      '２０２６-１１-２５', '2026-02-30', '', None, True, 20261125):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, '^Invalid local source bounds$'):
                self.resolve(value, 90)

    def test_rejects_future_or_more_than_thirty_one_days_old_end(self):
        for end in ('2026-12-03', '2026-10-31'):
            with self.subTest(end=end), self.assertRaises(ValueError):
                self.resolve(end, 90)
        self.assertEqual(self.resolve('2026-11-01', 1), ('2026-10-31', '2026-11-01'))
        self.assertEqual(self.resolve('2026-12-02', 1), ('2026-12-01', '2026-12-02'))

    def test_lookback_is_integer_one_through_ninety_excluding_bool(self):
        for value in (True, False, 0, -1, 91, 1.0, '7', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.resolve('2026-11-25', value)

    def test_clock_must_be_utc_aware_datetime(self):
        from datetime import timedelta
        for clock in (datetime(2026, 12, 2), NOW.date(), '2026-12-02',
                      NOW.astimezone(timezone(timedelta(hours=1)))):
            with self.subTest(clock=clock), self.assertRaises(ValueError):
                self.resolve('2026-11-25', 7, clock)

    def test_default_clock_is_aware_utc(self):
        from unittest.mock import patch
        from scraper import local_source_bounds as bounds
        calls = []
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                calls.append(tz)
                return cls(2026, 12, 2, 12, tzinfo=timezone.utc)
        with patch.object(bounds, 'datetime', Clock):
            self.assertEqual(bounds.resolve_local_source_bounds('2026-11-25', 7),
                             ('2026-11-18', '2026-11-25'))
        self.assertEqual(calls, [timezone.utc])


if __name__ == '__main__':
    unittest.main()
