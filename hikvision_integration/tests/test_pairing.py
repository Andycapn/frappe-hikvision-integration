"""Punch pairing, with made-up punches."""

from datetime import date, datetime, timedelta
from unittest import TestCase

from hikvision_integration.pairing import (
	build_sessions,
	clock_gap,
	clock_hours,
	nearest_occurrence,
	ready_to_raise,
)


def at(day, clock):
	return datetime.fromisoformat(f"2026-03-{day:02d} {clock}:00")


def punches(*rows):
	return [{"name": str(i), "time": at(d, c), "log_type": t} for i, (d, c, t) in enumerate(rows)]


def summary(sessions):
	return [(s["date"].day, s["type"]) for s in sessions]


def nights(first, last):
	rows = []
	for day in range(first, last + 1):
		rows += [(day, "18:00", "IN"), (day + 1, "06:30", "OUT")]
	return rows


def days(first, last):
	rows = []
	for day in range(first, last + 1):
		rows += [(day, "07:30", "IN"), (day, "17:00", "OUT")]
	return rows


class TestPairing(TestCase):
	def test_clock_values(self):
		self.assertEqual(clock_hours(timedelta(hours=18, minutes=30)), 18.5)
		self.assertEqual(clock_hours("18:30:00"), 18.5)
		self.assertEqual(clock_hours(at(1, "18:30")), 18.5)
		self.assertEqual(clock_gap("23:00:00", "01:00:00"), 2)
		self.assertEqual(nearest_occurrence(at(2, "23:00"), timedelta(hours=6)), at(3, "06:00"))
		self.assertEqual(nearest_occurrence(at(2, "05:00"), "06:00:00"), at(2, "06:00"))

	def test_long_night_shift_pairs(self):
		sessions = build_sessions(punches((1, "17:41", "IN"), (2, "08:00", "OUT")))
		self.assertEqual(summary(sessions), [(1, "COMPLETE")])

	def test_departure_is_not_paired_with_next_morning(self):
		rows = punches((1, "15:10", "OUT"), (2, "06:40", "OUT"), (2, "15:00", "OUT"))
		self.assertEqual(summary(build_sessions(rows)), [(1, "MISSING_IN"), (2, "COMPLETE")])
		# The same when the wrong button was pressed on the way out.
		rows = punches(*days(1, 5), (8, "16:15", "IN"), (9, "07:20", "OUT"), (9, "18:30", "OUT"))
		self.assertEqual(summary(build_sessions(rows))[-2:], [(8, "MISSING_IN"), (9, "COMPLETE")])

	def test_moving_from_days_to_nights_still_pairs(self):
		rows = punches(*days(1, 5), (8, "17:10", "IN"), (9, "06:40", "OUT"))
		self.assertEqual(summary(build_sessions(rows))[-1], (8, "COMPLETE"))

	def test_next_day_is_not_swallowed(self):
		rows = punches((1, "07:30", "IN"), (2, "07:30", "IN"), (2, "17:00", "OUT"))
		self.assertEqual(summary(build_sessions(rows)), [(1, "MISSING_OUT"), (2, "COMPLETE")])

	def test_extra_tap_does_not_undo_a_full_day(self):
		rows = punches((1, "07:30", "IN"), (1, "17:00", "OUT"), (1, "17:05", "OUT"))
		self.assertEqual(summary(build_sessions(rows)), [(1, "COMPLETE")])

	def test_lone_out_is_missing_in(self):
		sessions = build_sessions(punches((1, "17:00", "OUT")))
		self.assertEqual(summary(sessions), [(1, "MISSING_IN")])
		self.assertIsNone(sessions[0]["in_time"])

	def test_lone_morning_out_belongs_to_previous_night(self):
		rows = punches(*nights(1, 4), (8, "06:30", "OUT"))
		self.assertEqual(summary(build_sessions(rows))[-1], (7, "MISSING_IN"))

	def test_pattern_beats_wrong_button(self):
		rows = punches(*days(1, 5), (8, "17:10", "IN"))
		self.assertEqual(summary(build_sessions(rows))[-1], (8, "MISSING_IN"))
		rows = punches(*days(1, 5), (8, "07:20", "OUT"))
		self.assertEqual(summary(build_sessions(rows))[-1], (8, "MISSING_OUT"))

	def test_unclear_pattern_follows_the_button(self):
		# Rotating guards arrive and leave at both 06:00 and 18:00.
		history = []
		for day in range(1, 5):
			history += [(day, "06:00", "IN"), (day, "18:00", "OUT")]
		history += nights(6, 9)
		for button, kind in (("IN", "MISSING_OUT"), ("OUT", "MISSING_IN")):
			rows = punches(*history, (14, "18:00", button))
			self.assertEqual(build_sessions(rows)[-1]["type"], kind)

	def test_wait_until_noon_next_day(self):
		session = build_sessions(punches((1, "07:30", "IN")))[0]
		self.assertFalse(ready_to_raise(session, at(1, "23:59")))
		self.assertFalse(ready_to_raise(session, at(2, "11:59")))
		self.assertTrue(ready_to_raise(session, at(2, "12:00")))

	def test_late_starter_waits_for_the_whole_window(self):
		session = build_sessions(punches((1, "22:00", "IN")))[0]
		self.assertFalse(ready_to_raise(session, at(2, "13:00")))
		self.assertTrue(ready_to_raise(session, at(2, "14:00")))
		self.assertEqual(session["date"], date(2026, 3, 1))
