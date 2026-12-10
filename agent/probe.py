#!/usr/bin/env python3
"""Read-only probe of a Hikvision access terminal.

Prints what the terminal and its firmware support and summarises its users, so
the user-sync agent can be designed against facts. It cannot change anything:
every request goes through `Terminal.request`, which only allows the few read
calls listed below.

Settings come from environment variables (never from files in this repo):
  HIK_HOST        terminal address, for example 10.20.11.50
  HIK_USER        a login for the terminal
  HIK_PASS        its password
  HIK_SCHEME      http (default) or https
  HIK_VERIFY_TLS  set to 0 to accept a self-signed certificate

Names and employee numbers are hidden unless --show-users is given.
Run with Python 3.8+ and nothing else installed.
"""

import argparse
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

PAGE = 30
MAX_USERS = 5000

# The only calls the probe may make. (method, path without query)
READ_ONLY = {
	("GET", "/ISAPI/System/deviceInfo"),
	("GET", "/ISAPI/System/time"),
	("GET", "/ISAPI/AccessControl/UserInfo/capabilities"),
	("GET", "/ISAPI/AccessControl/CaptureFaceData"),
	("GET", "/ISAPI/AccessControl/CaptureFaceData/capabilities"),
	("GET", "/ISAPI/Intelligent/FDLib/capabilities"),
	("GET", "/ISAPI/Intelligent/FDLib"),
	("POST", "/ISAPI/AccessControl/UserInfo/Count"),
	("POST", "/ISAPI/AccessControl/UserInfo/Search"),
}

# GET endpoints worth knowing about: status code and size only, unless --save.
PROBES = [
	"/ISAPI/System/time",
	"/ISAPI/AccessControl/UserInfo/capabilities?format=json",
	"/ISAPI/AccessControl/CaptureFaceData",
	"/ISAPI/AccessControl/CaptureFaceData/capabilities",
	"/ISAPI/Intelligent/FDLib/capabilities?format=json",
	"/ISAPI/Intelligent/FDLib?format=json",
]


class Terminal:
	def __init__(self, host, user, password, scheme="http", verify_tls=True, timeout=15):
		self.base = f"{scheme}://{host}"
		self.timeout = timeout
		self.credentials = (user, password)
		self.context = None
		if scheme == "https" and not verify_tls:
			self.context = ssl.create_default_context()
			self.context.check_hostname = False
			self.context.verify_mode = ssl.CERT_NONE

	def opener(self):
		"""A new opener per request: Python's digest handler stops after five challenges per handler."""
		manager = urllib.request.HTTPPasswordMgrWithDefaultRealm()
		manager.add_password(None, self.base, *self.credentials)
		handlers = [urllib.request.HTTPDigestAuthHandler(manager), urllib.request.HTTPBasicAuthHandler(manager)]
		if self.context:
			handlers.append(urllib.request.HTTPSHandler(context=self.context))
		return urllib.request.build_opener(*handlers)

	def request(self, method, path, body=None):
		"""Returns (status, text). Refuses anything not on the read-only list."""
		if (method, path.split("?")[0]) not in READ_ONLY:
			raise PermissionError(f"Refused: {method} {path} is not a read-only call")
		data = json.dumps(body).encode() if body is not None else None
		request = urllib.request.Request(self.base + path, data=data, method=method)
		if data:
			request.add_header("Content-Type", "application/json")
		try:
			with self.opener().open(request, timeout=self.timeout) as response:
				return response.status, response.read().decode("utf-8", "replace")
		except urllib.error.HTTPError as error:
			return error.code, error.read().decode("utf-8", "replace")

	def count(self):
		status, text = self.request("POST", "/ISAPI/AccessControl/UserInfo/Count?format=json", {})
		return json.loads(text).get("UserInfoCount", {}) if status == 200 else None

	def users(self):
		"""Every user, read in pages."""
		found, position = [], 0
		while len(found) < MAX_USERS:
			status, text = self.request("POST", "/ISAPI/AccessControl/UserInfo/Search?format=json", {
				"UserInfoSearchCond": {"searchID": "probe", "searchResultPosition": position, "maxResults": PAGE},
			})
			if status != 200:
				raise RuntimeError(f"User search failed with status {status}: {text[:200]}")
			result = json.loads(text).get("UserInfoSearch", {})
			page = result.get("UserInfo") or []
			found.extend(page)
			position += len(page)
			if not page or result.get("responseStatusStrg") != "MORE":
				return found
		return found


def tag(xml, name):
	match = re.search(rf"<{name}>([^<]*)</{name}>", xml)
	return match.group(1) if match else None


def parse_time(value):
	try:
		return datetime.strptime((value or "")[:19], "%Y-%m-%dT%H:%M:%S")
	except ValueError:
		return None


def summarise(users, now=None):
	"""Counts only; no names or numbers."""
	now = now or datetime.now()
	summary = {
		"total": len(users),
		"enabled": 0, "disabled": 0, "expired": 0, "not_started": 0,
		"with_face": 0, "without_face": 0, "with_card": 0,
		"user_types": Counter(), "validity_time_types": Counter(), "end_years": Counter(),
		"non_numeric_numbers": 0, "duplicate_numbers": 0, "duplicate_names": 0,
		"fields": Counter(), "valid_fields": Counter(),
	}
	numbers, names = Counter(), Counter()
	for user in users:
		valid = user.get("Valid") or {}
		summary["fields"].update(user.keys())
		summary["valid_fields"].update(valid.keys())
		summary["enabled" if valid.get("enable", True) else "disabled"] += 1
		end, begin = parse_time(valid.get("endTime")), parse_time(valid.get("beginTime"))
		if end:
			summary["end_years"][end.year] += 1
			if end < now:
				summary["expired"] += 1
		if begin and begin > now:
			summary["not_started"] += 1
		summary["validity_time_types"][valid.get("timeType", "?")] += 1
		summary["user_types"][user.get("userType", "?")] += 1
		summary["with_face" if (user.get("numOfFace") or 0) > 0 else "without_face"] += 1
		if (user.get("numOfCard") or 0) > 0:
			summary["with_card"] += 1
		number = str(user.get("employeeNo", ""))
		if not number.isdigit():
			summary["non_numeric_numbers"] += 1
		numbers[number] += 1
		names[(user.get("name") or "").strip().lower()] += 1
	summary["duplicate_numbers"] = sum(1 for n, c in numbers.items() if c > 1)
	summary["duplicate_names"] = sum(1 for n, c in names.items() if c > 1 and n)
	return summary


def show(title, rows):
	print(f"\n== {title}")
	for row in rows:
		print("  " + row)


def run(terminal, save_dir=None, show_users=False):
	if save_dir:
		save_dir = Path(save_dir)
		save_dir.mkdir(parents=True, exist_ok=True)

	status, info = terminal.request("GET", "/ISAPI/System/deviceInfo")
	if status != 200:
		print(f"Could not read device info (status {status}). Check address, login and scheme.")
		return 1
	show("Device", [f"{label}: {tag(info, name) or '?'}" for label, name in (
		("name", "deviceName"), ("model", "model"), ("firmware", "firmwareVersion"),
		("firmware date", "firmwareReleasedDate"), ("encoder", "encoderVersion"))])
	if save_dir:
		(save_dir / "deviceInfo.xml").write_text(re.sub(r"<(serialNumber|macAddress|deviceID)>[^<]*<", r"<\1>hidden<", info))

	rows = []
	for path in PROBES:
		status, text = terminal.request("GET", path)
		rows.append(f"{status}  {path.split('?')[0]}  ({len(text)} bytes)")
		if save_dir:
			(save_dir / (path.split("?")[0].strip("/").replace("/", "_") + ".txt")).write_text(text)
	show("What the terminal answers to (200 = supported, 404/405 = not on this firmware)", rows)

	count = terminal.count()
	show("User count reported by the terminal", [json.dumps(count)] if count is not None else ["not available"])

	users = terminal.users()
	summary = summarise(users)
	show("Users read", [f"total: {summary['total']}"] + [
		f"{label}: {summary[key]}" for label, key in (
			("enabled", "enabled"), ("disabled", "disabled"), ("validity ended", "expired"),
			("validity not started", "not_started"), ("with a face", "with_face"), ("without a face", "without_face"),
			("with a card", "with_card"), ("non-numeric employee numbers", "non_numeric_numbers"),
			("duplicate employee numbers", "duplicate_numbers"), ("duplicate names", "duplicate_names"))])
	if count and count.get("userNumber") not in (None, summary["total"]):
		print(f"  WARNING: terminal says {count.get('userNumber')} users, search returned {summary['total']}")
	show("Shape of the data", [
		f"user types: {dict(summary['user_types'])}",
		f"validity time types: {dict(summary['validity_time_types'])}",
		f"validity end years: {dict(sorted(summary['end_years'].items()))}",
		f"user fields: {sorted(summary['fields'])}",
		f"validity fields: {sorted(summary['valid_fields'])}"])

	if show_users:
		show("Users (personal data)", [
			f"{u.get('employeeNo')}\t{u.get('name')}\tenabled={(u.get('Valid') or {}).get('enable')}\t"
			f"end={(u.get('Valid') or {}).get('endTime')}\tfaces={u.get('numOfFace')}" for u in users])
	if save_dir:
		(save_dir / "users_summary.json").write_text(json.dumps(summary, indent=1, default=dict))
		print(f"\nSaved responses to {save_dir}. Review them before sharing; users are not saved.")
	return 0


def main(argv=None):
	parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument("--save", metavar="DIR", help="also write the raw capability responses to this folder")
	parser.add_argument("--show-users", action="store_true", help="list every user, with names and numbers")
	args = parser.parse_args(argv)
	missing = [v for v in ("HIK_HOST", "HIK_USER", "HIK_PASS") if not os.environ.get(v)]
	if missing:
		sys.exit("Set these environment variables first: " + ", ".join(missing))
	terminal = Terminal(
		os.environ["HIK_HOST"], os.environ["HIK_USER"], os.environ["HIK_PASS"],
		scheme=os.environ.get("HIK_SCHEME", "http"), verify_tls=os.environ.get("HIK_VERIFY_TLS", "1") != "0",
	)
	return run(terminal, args.save, args.show_users)


if __name__ == "__main__":
	sys.exit(main())
