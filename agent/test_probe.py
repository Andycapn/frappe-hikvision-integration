"""Tests for the read-only probe. No terminal needed: a fake one runs on localhost.

Run from the repo root:  python3 -m unittest agent.test_probe
"""

import hashlib
import json
import threading
import unittest
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

from agent import probe

USERS = [
	{"employeeNo": str(n), "name": f"Person {n}", "userType": "normal", "numOfFace": 1 if n % 2 else 0, "numOfCard": 0,
	 "Valid": {"enable": n != 3, "beginTime": "2020-01-01T00:00:00",
		"endTime": "2020-06-01T23:59:59" if n == 4 else "2037-12-31T23:59:59", "timeType": "local"}}
	for n in range(1, 8)
]
SEEN = []


class FakeTerminal(BaseHTTPRequestHandler):
	"""Answers like a terminal that wants digest authentication."""

	nonce = "abc123"

	def log_message(self, *args):
		pass

	def authorised(self):
		header = self.headers.get("Authorization", "")
		if not header.startswith("Digest "):
			return False
		fields = dict(part.strip().split("=", 1) for part in header[7:].split(","))
		fields = {k: v.strip('"') for k, v in fields.items()}
		ha1 = hashlib.md5(b"admin:isapi:secret").hexdigest()
		ha2 = hashlib.md5(f"{self.command}:{fields['uri']}".encode()).hexdigest()
		expected = hashlib.md5(
			f"{ha1}:{self.nonce}:{fields['nc']}:{fields['cnonce']}:auth:{ha2}".encode()).hexdigest()
		return fields.get("response") == expected

	def reply(self, status, body, kind="application/json"):
		self.send_response(status)
		self.send_header("Content-Type", kind)
		self.end_headers()
		self.wfile.write(body.encode())

	def handle_any(self):
		length = int(self.headers.get("Content-Length") or 0)
		body = self.rfile.read(length).decode() if length else ""
		if not self.authorised():
			self.send_response(401)
			self.send_header("WWW-Authenticate", f'Digest realm="isapi", qop="auth", nonce="{self.nonce}"')
			self.end_headers()
			return
		path = self.path.split("?")[0]
		SEEN.append((self.command, path))
		if path == "/ISAPI/System/deviceInfo":
			self.reply(200, "<DeviceInfo><deviceName>Test</deviceName><model>DS-K1T673</model>"
				"<serialNumber>SECRET</serialNumber></DeviceInfo>", "application/xml")
		elif path == "/ISAPI/AccessControl/UserInfo/Count":
			self.reply(200, json.dumps({"UserInfoCount": {"userNumber": len(USERS)}}))
		elif path == "/ISAPI/AccessControl/UserInfo/Search":
			cond = json.loads(body)["UserInfoSearchCond"]
			start, size = cond["searchResultPosition"], min(cond["maxResults"], 3)
			page = USERS[start:start + size]
			more = start + size < len(USERS)
			self.reply(200, json.dumps({"UserInfoSearch": {
				"responseStatusStrg": "MORE" if more else "OK", "numOfMatches": len(page), "UserInfo": page}}))
		else:
			self.reply(404, "not here")

	do_GET = do_POST = do_PUT = do_DELETE = handle_any


class TestProbe(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.server = HTTPServer(("127.0.0.1", 0), FakeTerminal)
		threading.Thread(target=cls.server.serve_forever, daemon=True).start()
		cls.terminal = probe.Terminal(f"127.0.0.1:{cls.server.server_port}", "admin", "secret")

	@classmethod
	def tearDownClass(cls):
		cls.server.shutdown()

	def test_reads_all_users_in_pages_with_digest_login(self):
		self.assertEqual(len(self.terminal.users()), len(USERS))
		self.assertEqual(self.terminal.count()["userNumber"], len(USERS))

	def test_summary_counts(self):
		summary = probe.summarise(USERS, now=datetime(2026, 12, 10))
		self.assertEqual((summary["total"], summary["disabled"], summary["expired"]), (7, 1, 1))
		self.assertEqual((summary["with_face"], summary["without_face"]), (4, 3))
		self.assertEqual(summary["duplicate_numbers"], 0)

	def test_refuses_anything_that_could_write(self):
		for method, path in (
			("PUT", "/ISAPI/AccessControl/UserInfo/Modify?format=json"),
			("POST", "/ISAPI/AccessControl/UserInfo/Record?format=json"),
			("PUT", "/ISAPI/AccessControl/UserInfo/Delete?format=json"),
			("POST", "/ISAPI/System/reboot"),
		):
			with self.assertRaises(PermissionError):
				self.terminal.request(method, path)

	def test_report_hides_personal_data_unless_asked(self):
		import contextlib
		import io

		output = io.StringIO()
		with contextlib.redirect_stdout(output):
			self.assertEqual(probe.run(self.terminal), 0)
		text = output.getvalue()
		self.assertIn("DS-K1T673", text)
		self.assertNotIn("Person 1", text)
		self.assertNotIn("SECRET", text)
		self.assertTrue(all(call in probe.READ_ONLY for call in SEEN))


if __name__ == "__main__":
	unittest.main()
