"""
Turn one employee's punches into work sessions. No Frappe imports, so it can be
tested on its own.

A punch is a dict with "name", "time" (datetime) and "log_type" ("IN"/"OUT").
"""

from datetime import datetime, timedelta
from itertools import pairwise
from statistics import median

# Longest shift that can be paired. Night security regularly runs past 14 hours.
PAIR_WINDOW = timedelta(hours=16)
# Very long pairs need more than the buttons, or someone leaving gets paired with
# their own arrival the next morning. Past LONG_SHIFT the first punch must also
# fit the person's pattern as an arrival. If it was marked OUT, the limit is
# MISMARKED_SHIFT.
LONG_SHIFT = timedelta(hours=14)
MISMARKED_SHIFT = timedelta(hours=13)
# A second IN this soon after the first is a repeated tap.
REPEAT_TAP = timedelta(hours=2)
# Exceptions are raised from this hour on the day after the shift started.
RAISE_AFTER_HOUR = 12
# Past sessions further than this from a punch say nothing about it.
PATTERN_TOLERANCE_HOURS = 2.0
PATTERN_MIN_MATCHES = 3
DEFAULT_SHIFT_LENGTH = timedelta(hours=8)


def clock_hours(value):
	"""Hours since midnight for a datetime, time, timedelta or "HH:MM:SS" string."""
	if isinstance(value, timedelta):
		return (value.total_seconds() / 3600.0) % 24
	if isinstance(value, str):
		parts = [float(p) for p in value.split(":")]
		return parts[0] + (parts[1] / 60.0) + (parts[2] / 3600.0 if len(parts) > 2 else 0)
	return value.hour + (value.minute / 60.0) + (value.second / 3600.0)


def clock_gap(a, b):
	"""Distance between two times of day, going the short way round midnight."""
	diff = abs(clock_hours(a) - clock_hours(b))
	return min(diff, 24 - diff)


def nearest_occurrence(moment, clock_time):
	"""The datetime with this time of day that is closest to the given moment."""
	midnight = datetime.combine(moment.date(), datetime.min.time())
	candidate = midnight + timedelta(hours=clock_hours(clock_time))
	return min(
		(candidate + timedelta(days=d) for d in (-1, 0, 1)),
		key=lambda c: abs((c - moment).total_seconds()),
	)


def work_history(punches):
	"""Clean IN then OUT pairs, used to learn when this person arrives and leaves."""
	return [
		(first["time"], second["time"])
		for first, second in pairwise(punches)
		if first["log_type"] == "IN"
		and second["log_type"] == "OUT"
		and timedelta(hours=3) <= second["time"] - first["time"] <= PAIR_WINDOW
	]


def is_departure(punch, history):
	"""
	Was a lone punch someone leaving? The person's own pattern decides when it is
	clear; otherwise the button they pressed on the terminal does.
	"""
	arrivals = sum(clock_gap(punch["time"], start) <= PATTERN_TOLERANCE_HOURS for start, _ in history)
	departures = sum(clock_gap(punch["time"], end) <= PATTERN_TOLERANCE_HOURS for _, end in history)
	if departures >= PATTERN_MIN_MATCHES and departures >= 3 * arrivals:
		return True
	if arrivals >= PATTERN_MIN_MATCHES and arrivals >= 3 * departures:
		return False
	return punch["log_type"] == "OUT"


def usual_length(punch_time, history):
	"""How long this person's shifts ending around this time normally run."""
	lengths = [
		end - start for start, end in history
		if clock_gap(punch_time, end) <= PATTERN_TOLERANCE_HOURS
	]
	if not lengths:
		return DEFAULT_SHIFT_LENGTH
	return timedelta(seconds=median(length.total_seconds() for length in lengths))


def pair_punches(punches, history=()):
	"""
	Return sessions oldest first. Each has "in", "out" (punch dicts or None).
	Punches must be sorted by time.
	"""
	sessions = []
	i = 0
	while i < len(punches):
		anchor = punches[i]
		match = None
		for j in range(i + 1, len(punches)):
			current = punches[j]
			gap = current["time"] - anchor["time"]
			if gap > PAIR_WINDOW:
				break
			if current["log_type"] == "OUT":
				if anchor["log_type"] == "OUT" and gap > MISMARKED_SHIFT:
					break
				if gap > LONG_SHIFT and is_departure(anchor, history):
					break
				match = j
				break
			# An OUT followed hours later by an IN is two separate events.
			if anchor["log_type"] == "OUT" and gap >= REPEAT_TAP:
				break
		if match is None:
			sessions.append({"in": anchor, "out": None})
			i += 1
		else:
			sessions.append({"in": anchor, "out": punches[match]})
			i = match + 1
	return sessions


def build_sessions(punches):
	"""
	Pair the punches and describe each result:

	  type "COMPLETE"     in_time and out_time
	  type "MISSING_OUT"  in_time only
	  type "MISSING_IN"   out_time only

	"date" is the day the shift started (estimated when the IN is missing).
	"""
	history = work_history(punches)
	sessions = []
	for pair in pair_punches(punches, history):
		first, last = pair["in"], pair["out"]
		if last:
			sessions.append({
				"type": "COMPLETE", "date": first["time"].date(),
				"in_time": first["time"], "out_time": last["time"],
			})
		elif is_departure(first, history):
			started = first["time"] - usual_length(first["time"], history)
			sessions.append({
				"type": "MISSING_IN", "date": started.date(),
				"in_time": None, "out_time": first["time"],
			})
		else:
			sessions.append({
				"type": "MISSING_OUT", "date": first["time"].date(),
				"in_time": first["time"], "out_time": None,
			})

	# A day with a full session is done. Extra taps must not undo it.
	complete_days = {s["date"] for s in sessions if s["type"] == "COMPLETE"}
	result, seen = [], set()
	for session in sessions:
		if session["type"] != "COMPLETE":
			if session["date"] in complete_days or session["date"] in seen:
				continue
			seen.add(session["date"])
		result.append(session)
	return result


def ready_to_raise(session, now):
	"""
	True once a one-sided session can safely be called an exception: noon on the
	day after it started, and not while a clock-out could still arrive.
	"""
	noon = datetime.combine(session["date"] + timedelta(days=1), datetime.min.time()).replace(hour=RAISE_AFTER_HOUR)
	if session["type"] == "MISSING_OUT":
		return now >= max(noon, session["in_time"] + PAIR_WINDOW)
	return now >= noon
