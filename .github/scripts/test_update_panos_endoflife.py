#!/usr/bin/env python3
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import update_panos_endoflife as mod
from update_panos_endoflife import (
    _normalize_key,
    apply_updates,
    build_release_notes_url,
    fetch_paloalto_eol_dates,
    format_pr_title,
    get_release_cycle,
    load_json_versions,
    parse_md_releases,
    parse_paloalto_eol_html,
    parse_version,
    write_github_output,
)


def _find_bash():
    for candidate in (
        shutil.which("bash"),
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Windows\System32\bash.exe",
    ):
        if candidate and Path(candidate).exists():
            return candidate
    return None


class TestUpdatePanOsEndOfLife(unittest.TestCase):

    def test_parse_version_strict(self):
        self.assertEqual(parse_version("12.2.2"), (12, 2, 2, 0))
        self.assertEqual(parse_version("12.1.4-h2"), (12, 1, 4, 2))
        self.assertEqual(parse_version("10.2.10-h31"), (10, 2, 10, 31))
        self.assertIsNone(parse_version("12.2.5\n"))
        self.assertIsNone(parse_version("12.2.5\r\n"))
        self.assertIsNone(parse_version("١٢.٢.٥"))
        self.assertIsNone(parse_version("12.1.4-h٢"))
        self.assertIsNone(parse_version("invalid"))
        self.assertIsNone(parse_version(None))
        self.assertIsNone(parse_version(1225))

    def test_get_release_cycle_strict(self):
        self.assertEqual(get_release_cycle("12.2.2"), "12.2")
        self.assertEqual(get_release_cycle("12.1.4-h2"), "12.1")
        self.assertEqual(get_release_cycle("10.2"), "10.2")
        self.assertIsNone(get_release_cycle("12.2abc"))
        self.assertIsNone(get_release_cycle("١٢.٢.٥"))
        self.assertIsNone(get_release_cycle(None))

    def test_normalize_key_acronyms_and_separators(self):
        self.assertEqual(_normalize_key("Version"), "version")
        self.assertEqual(_normalize_key("ReleasedOn"), "released-on")
        self.assertEqual(_normalize_key("released_on"), "released-on")
        self.assertEqual(_normalize_key("released-on"), "released-on")
        self.assertEqual(_normalize_key("OSVersion"), "os-version")
        self.assertEqual(_normalize_key("PANOSVersion"), "panos-version")
        self.assertEqual(_normalize_key("V2Release"), "v2-release")

    def test_build_release_notes_url_all_tiers_and_malformed(self):
        self.assertIsNone(build_release_notes_url("8.0.20"))
        self.assertIsNone(build_release_notes_url("7.1.26"))
        self.assertIsNone(build_release_notes_url("invalid"))
        self.assertIsNone(build_release_notes_url("12.2.5\n"))
        self.assertIsNone(build_release_notes_url("12.2.5;id"))
        self.assertIsNone(build_release_notes_url("12.2"))
        self.assertEqual(
            build_release_notes_url("8.1.24"),
            "https://docs.paloaltonetworks.com/pan-os/8-1/pan-os-release-notes/pan-os-8-1-addressed-issues/pan-os-8-1-24-addressed-issues",
        )
        self.assertEqual(
            build_release_notes_url("10.0.12-h6"),
            "https://docs.paloaltonetworks.com/pan-os/10-0/pan-os-release-notes/pan-os-10-0-addressed-issues/pan-os-10-0-12-h6-addressed-issues",
        )
        self.assertEqual(
            build_release_notes_url("10.1.14-h20"),
            "https://docs.paloaltonetworks.com/pan-os/10-1/pan-os-release-notes/pan-os-10-1-14-known-and-addressed-issues/pan-os-10-1-14-h20-addressed-issues",
        )
        self.assertEqual(
            build_release_notes_url("11.2.16-h5"),
            "https://docs.paloaltonetworks.com/pan-os/11-2/pan-os-release-notes/pan-os-11-2-16-known-and-addressed-issues/pan-os-11-2-16-h5-addressed-issues",
        )
        self.assertEqual(
            build_release_notes_url("12.1.11-h2"),
            "https://docs.paloaltonetworks.com/ngfw/release-notes/12-1/pan-os-12-1-11-known-and-addressed-issues/pan-os-12-1-11-h2-addressed-issues",
        )
        self.assertEqual(
            build_release_notes_url("12.2.2"),
            "https://docs.paloaltonetworks.com/ngfw/release-notes/12-2/pan-os-12-2-2-known-and-addressed-issues/pan-os-12-2-2-addressed-issues",
        )

    def test_load_json_versions_encodings_and_edge_cases(self):
        sample = [
            {"Version": "12.1.4-h2", "ReleasedOn": "2026/02/04 11:11:55"},
            {"Version": "12.1.2", "ReleasedOn": "2025/08/28 10:33:07"},
            {"Version": "12.1.4-h2", "ReleasedOn": "2026/02/03 09:00:00"},
            {"version": "11.2.1", "released-on": "2024/07/08 12:04:42"},
            {"version": "12.1.9", "released-on": "Unknown"},
            {"version": "not-a-version", "released-on": "2026/01/01 00:00:00"},
            "bad-entry",
        ]
        raw_json = json.dumps(sample)
        encoded_cases = [
            ("utf-8", raw_json.encode("utf-8")),
            ("utf-8-sig", raw_json.encode("utf-8-sig")),
            ("utf-16-le-bom", raw_json.encode("utf-16")),
            ("utf-16-be-bom", b"\xfe\xff" + raw_json.encode("utf-16-be")),
            ("utf-32-le-bom", b"\xff\xfe\x00\x00" + raw_json.encode("utf-32-le")),
            ("utf-32-be-bom", b"\x00\x00\xfe\xff" + raw_json.encode("utf-32-be")),
            ("utf-16-le-nobom", raw_json.encode("utf-16-le")),
            ("utf-16-be-nobom", raw_json.encode("utf-16-be")),
            ("utf-32-le-nobom", raw_json.encode("utf-32-le")),
            ("utf-32-be-nobom", raw_json.encode("utf-32-be")),
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            for label, payload in encoded_cases:
                with self.subTest(encoding=label):
                    fp = Path(tmpdir) / f"versions-{label}.json"
                    fp.write_bytes(payload)
                    stderr_buf = io.StringIO()
                    with redirect_stderr(stderr_buf):
                        cycles = load_json_versions(fp)
                    self.assertEqual(cycles["12.1"]["version"], "12.1.4-h2")
                    self.assertEqual(cycles["12.1"]["date"], "2026-02-03")
                    self.assertEqual(cycles["12.1"]["min_date"], "2025-08-28")
                    self.assertEqual(cycles["11.2"]["version"], "11.2.1")
                    self.assertIn("Unknown", stderr_buf.getvalue())

            single_fp = Path(tmpdir) / "single.json"
            single_fp.write_text(
                json.dumps({"Version": "12.2.5", "released_on": "2026-12-16"}),
                encoding="utf-8",
            )
            self.assertEqual(
                load_json_versions(single_fp),
                {"12.2": {"version": "12.2.5", "date": "2026-12-16", "min_date": "2026-12-16"}},
            )

            for bad_name, bad_payload in [
                ("empty-array.json", "[]"),
                ("empty-obj.json", "{}"),
                ("scalar.json", '"hello"'),
                ("all-bad.json", json.dumps([{"version": "12.2.5", "released-on": "Unknown"}])),
            ]:
                bad_fp = Path(tmpdir) / bad_name
                bad_fp.write_text(bad_payload, encoding="utf-8")
                with redirect_stderr(io.StringIO()):
                    with self.assertRaises(ValueError):
                        load_json_versions(bad_fp)

        live_json = Path(__file__).resolve().parents[2] / "PaloAltoVersions.json"
        live_cycles = load_json_versions(live_json)
        self.assertGreaterEqual(len(live_cycles), 1)
        for cycle, info in live_cycles.items():
            self.assertIsNotNone(parse_version(info["version"]))
            self.assertRegex(info["date"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
            self.assertRegex(info["min_date"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
            self.assertLessEqual(info["min_date"], info["date"])
            self.assertEqual(get_release_cycle(info["version"]), cycle)

    def test_parse_md_releases_isolates_frontmatter_and_comments(self):
        md_content = """---
title: PAN-OS
releases:
  - releaseCycle: "12.1" # active
    releaseDate: 2025-08-28
    eol: 2028-08-28
#    latest: "99.9.9"
    nested:
      latest: "88.8.8"
    latest: "12.1.4" # keep this comment
    latestReleaseDate:   2026-02-04 # date comment
    link: https://docs.paloaltonetworks.com/ngfw/release-notes/12-1/pan-os-12-1-4-known-and-addressed-issues/pan-os-12-1-4-addressed-issues # link note

auto:
  - releaseCycle: "77.7"
    latest: "77.7.7"
---

Body text with a fake block:
```yaml
releases:
  - releaseCycle: "66.6"
    latest: "66.6.6"
```
"""
        releases = parse_md_releases(md_content)
        self.assertEqual(len(releases), 1)
        r = releases[0]
        self.assertEqual(r["releaseCycle"], "12.1")
        self.assertEqual(r["releaseDate"], "2025-08-28")
        self.assertEqual(r["latest"], "12.1.4")
        self.assertEqual(r["latestReleaseDate"], "2026-02-04")
        self.assertTrue(r["link"].endswith("pan-os-12-1-4-addressed-issues"))

        self.assertEqual(parse_md_releases("no frontmatter here"), [])
        self.assertEqual(parse_md_releases("---\ntitle: X\n---\nbody"), [])
        unclosed_md = '---\nreleases:\n  - releaseCycle: "12.1"\n    latest: "12.1.4\n---\n'
        with self.assertRaises(ValueError):
            parse_md_releases(unclosed_md)

    def test_apply_updates_exact_multiple_and_preserves_comments(self):
        md_content = """---
releases:
  - releaseCycle: "12.1"
    releaseDate: 2025-08-28
    eol: 2028-08-28
#    latest: "0.0.0"
    nested:
      latest: "0.0.1"
    latest: "12.1.4" # keep-me
    latestReleaseDate: 2026-02-04 # date-note
    link: https://docs.paloaltonetworks.com/ngfw/release-notes/12-1/pan-os-12-1-4-known-and-addressed-issues/pan-os-12-1-4-addressed-issues # url-note

  - releaseCycle: "11.2"
    releaseDate: 2024-05-02
    eol: 2027-05-02
    latest: '11.2.4'
    latestReleaseDate: 2024-11-05
    link: https://docs.paloaltonetworks.com/pan-os/11-2/pan-os-release-notes/pan-os-11-2-4-known-and-addressed-issues/pan-os-11-2-4-addressed-issues
---
"""
        json_cycles = {
            "12.1": {"version": "12.1.8", "date": "2026-07-07", "min_date": "2025-08-28"},
            "11.2": {"version": "11.2.16", "date": "2026-10-15", "min_date": "2024-05-02"},
        }
        releases = parse_md_releases(md_content)
        updated, changes = apply_updates(md_content, list(releases), json_cycles, eol_map={})

        expected = """---
releases:
  - releaseCycle: "12.1"
    releaseDate: 2025-08-28
    eol: 2028-08-28
#    latest: "0.0.0"
    nested:
      latest: "0.0.1"
    latest: "12.1.8" # keep-me
    latestReleaseDate: 2026-07-07 # date-note
    link: https://docs.paloaltonetworks.com/ngfw/release-notes/12-1/pan-os-12-1-8-known-and-addressed-issues/pan-os-12-1-8-addressed-issues # url-note

  - releaseCycle: "11.2"
    releaseDate: 2024-05-02
    eol: 2027-05-02
    latest: "11.2.16"
    latestReleaseDate: 2026-10-15
    link: https://docs.paloaltonetworks.com/pan-os/11-2/pan-os-release-notes/pan-os-11-2-16-known-and-addressed-issues/pan-os-11-2-16-addressed-issues
---
"""
        self.assertEqual(updated, expected)
        self.assertEqual(changes, ["11.2: 11.2.4 -> 11.2.16", "12.1: 12.1.4 -> 12.1.8"])

    def test_apply_updates_stub_block_inserts_date_and_link_and_preserves_crlf(self):
        md_content = (
            "---\r\n"
            "releases:\r\n"
            '  - releaseCycle: "12.1"\r\n'
            "    releaseDate: 2025-08-28\r\n"
            "    eol: false\r\n"
            '    latest: ""\r\n'
            "---\r\n"
        )
        json_cycles = {"12.1": {"version": "12.1.8", "date": "2026-07-07", "min_date": "2025-08-28"}}
        updated, changes = apply_updates(md_content, parse_md_releases(md_content), json_cycles, eol_map={})
        expected = (
            "---\r\n"
            "releases:\r\n"
            '  - releaseCycle: "12.1"\r\n'
            "    releaseDate: 2025-08-28\r\n"
            "    eol: false\r\n"
            '    latest: "12.1.8"\r\n'
            "    latestReleaseDate: 2026-07-07\r\n"
            "    link: https://docs.paloaltonetworks.com/ngfw/release-notes/12-1/pan-os-12-1-8-known-and-addressed-issues/pan-os-12-1-8-addressed-issues\r\n"
            "---\r\n"
        )
        self.assertEqual(updated, expected)
        self.assertEqual(changes, ["12.1:  -> 12.1.8"])

    def test_apply_updates_downgrade_equal_drift_duplicates_and_bad_latest(self):
        md_content = """---
releases:
  - releaseCycle: "12.1"
    releaseDate: 2025-08-28
    eol: 2028-08-28
    latest: "12.1.9"
    latestReleaseDate: 2026-08-01
    link: https://example.com/12-1-9

  - releaseCycle: "12.1"
    releaseDate: 2025-08-28
    eol: 2028-08-28
    latest: "12.1.1"
    latestReleaseDate: 2025-08-28
    link: https://example.com/dup

  - releaseCycle: "11.2"
    releaseDate: 2024-05-02
    eol: 2027-05-02
    latest: "11.2.4"
    latestReleaseDate: 2024-11-05
    link: https://example.com/11-2-4

  - releaseCycle: "11.1"
    releaseDate: 2023-11-02
    eol: 2027-05-03
    latest: "11.1.0-xfr"
    latestReleaseDate: 2023-11-02
    link: https://example.com/11-1

  - releaseCycle: "10.2"
    releaseDate: 2022-02-27
    eol: 2026-02-27
    latestReleaseDate: 2025-01-01
    link: https://example.com/10-2
---
"""
        json_cycles = {
            "12.1": {"version": "12.1.8", "date": "2026-07-07", "min_date": "2025-08-28"},
            "11.2": {"version": "11.2.4", "date": "2024-11-06", "min_date": "2024-05-02"},
            "11.1": {"version": "11.1.16", "date": "2026-07-07", "min_date": "2023-11-02"},
            "10.2": {"version": "10.2.15", "date": "2026-01-01", "min_date": "2022-02-27"},
        }
        stderr_buf = io.StringIO()
        with redirect_stderr(stderr_buf):
            updated, changes = apply_updates(md_content, parse_md_releases(md_content), json_cycles, eol_map={})
        self.assertEqual(changes, [])
        self.assertEqual(updated, md_content)
        err = stderr_buf.getvalue()
        self.assertIn("Duplicate releaseCycle", err)
        self.assertIn("Skipping downgrade", err)
        self.assertIn("Equal version date drift", err)
        self.assertIn("unparseable latest version", err)
        self.assertIn("could not locate latest field", err)

    def test_apply_updates_new_cycles_ordering_and_zombie_guard(self):
        md_no_blank_before_sep = """---
releases:
  - releaseCycle: "9.0-xfr"
    releaseDate: 2019-09-19
    eol: 2020-09-19
    latest: "9.0-XFR (VM-Series only)"
    latestReleaseDate: 2019-09-19
    link: https://example.com/9-0-xfr

  - releaseCycle: "9.0"
    releaseDate: 2019-02-06
    eol: 2022-03-01
    latest: "9.0.17-h5"
    latestReleaseDate: 2023-12-30
    link: https://docs.paloaltonetworks.com/pan-os/9-0/pan-os-release-notes/pan-os-9-0-addressed-issues/pan-os-9-0-17-h5-addressed-issues
   
---
"""
        json_cycles = {
            "9.1": {"version": "9.1.19", "date": "2024-05-22", "min_date": "2019-12-13"},
            "9.0": {"version": "9.0.17-h5", "date": "2023-12-30", "min_date": "2019-02-05"},
            "8.1": {"version": "8.1.24", "date": "2022-10-11", "min_date": "2018-03-01"},
            "8.0": {"version": "8.0.20", "date": "2019-10-23", "min_date": "2017-01-29"},
        }

        stderr_buf = io.StringIO()
        with redirect_stderr(stderr_buf):
            updated_default, changes_default = apply_updates(
                md_no_blank_before_sep,
                parse_md_releases(md_no_blank_before_sep),
                json_cycles,
                eol_map={},
            )
        self.assertEqual(changes_default, ["Added new release cycle 9.1: 9.1.19"])
        self.assertNotIn('releaseCycle: "8.0"', updated_default)
        self.assertNotIn('releaseCycle: "8.1"', updated_default)
        self.assertIn("Skipping historical missing cycle", stderr_buf.getvalue())

        updated, changes = apply_updates(
            md_no_blank_before_sep,
            parse_md_releases(md_no_blank_before_sep),
            json_cycles,
            eol_map={},
            allow_older_cycles=True,
        )
        parsed_order = [r["releaseCycle"] for r in parse_md_releases(updated)]
        self.assertEqual(parsed_order, ["9.1", "9.0-xfr", "9.0", "8.1", "8.0"])
        self.assertNotIn("\n\n\n", updated)
        self.assertNotIn("\n   \n", updated)
        r_8_0 = next(r for r in parse_md_releases(updated) if r["releaseCycle"] == "8.0")
        self.assertIsNone(r_8_0["link"])
        self.assertEqual(
            changes,
            [
                "Added new release cycle 9.1: 9.1.19",
                "Added new release cycle 8.1: 8.1.24",
                "Added new release cycle 8.0: 8.0.20",
            ],
        )

        md_rel = """---
releases:
  - releaseCycle: "12.1"
    releaseDate: 2025-08-28
    eol: 2028-08-28
    latest: "12.1.8"
    latestReleaseDate: 2026-07-07
    link: https://example.com/12-1
---
"""
        updated_rel, _ = apply_updates(
            md_rel,
            parse_md_releases(md_rel),
            {
                "12.2": {"version": "12.2.2", "date": "2026-07-30", "min_date": "2026-07-30"},
                "12.3": {"version": "12.3.1", "date": "2026-05-01", "min_date": "2026-05-01"},
            },
            eol_map={
                "12.2": {"releaseDate": "2026-07-30", "eol": "2029-07-30"},
                "12.3": {"releaseDate": "2026-05-01", "eol": "false"},
            },
        )
        self.assertEqual([r["releaseCycle"] for r in parse_md_releases(updated_rel)], ["12.2", "12.3", "12.1"])

        md_with_blank = md_no_blank_before_sep.replace("\n   \n---\n", "\n\n---\n")
        updated_blank, _ = apply_updates(
            md_with_blank,
            parse_md_releases(md_with_blank),
            {"8.1": json_cycles["8.1"]},
            eol_map={},
            allow_older_cycles=True,
        )
        self.assertNotIn("\n\n\n", updated_blank)
        self.assertTrue(updated_blank.rstrip().endswith("\n\n---"))

    def test_parse_paloalto_eol_html_live_quirks(self):
        sample_html = """
        <html><body>
          <table id="pan-os-panorama">
            <tr><th>Plugin Version</th><th>Notes</th></tr>
            <tr><td>vCenter 5.0</td><td>not the pan-os table</td></tr>
          </table>
          <table id="pan-os-panorama">
            <tr><th>End-of-Life Date</th><th>Version</th><th>Release Date</th></tr>
            <tr><td>July 30th, 2029<sup>1</sup></td><td>12.2**</td><td>July 30th, 2026</td></tr>
            <tr><td>January&nbsp;17,&nbsp;2027</td><td>PAN-OS 12.1^</td><td>August 28th, 2025</td></tr>
            <tr><td>TBD</td><td>12.3+</td><td>Sept. 1st, 2026</td></tr>
            <tr><td>January 1st, 2025</td><td>11.1.4</td><td>June 27th, 2024</td></tr>
            <tr><td>January 1, 2021</td><td>12.1</td><td>January 1, 2020</td></tr>
            <tr><td>short</td><td>row</td></tr>
          </table>
          <table id="cortex-xdr">
            <tr><th>Product</th><th>Release Date</th><th>End-of-Life Date</th></tr>
            <tr><td>10.2</td><td>January 1, 2022</td><td>January 1, 2023</td></tr>
          </table>
        </body></html>
        """
        eol_map = parse_paloalto_eol_html(sample_html)
        self.assertEqual(eol_map["12.2"], {"releaseDate": "2026-07-30", "eol": "2029-07-30"})
        self.assertEqual(eol_map["12.1"], {"releaseDate": "2025-08-28", "eol": "2027-01-17"})
        self.assertEqual(eol_map["12.3"], {"releaseDate": "2026-09-01", "eol": "false"})
        self.assertNotIn("11.1", eol_map)
        self.assertNotIn("10.2", eol_map)

        fallback_html = """
        <table>
          <tr><td>PAN-OS Version</td><td>Release Date</td><td>End-of-Life Date</td></tr>
          <tr><td>12.2</td><td>May 2nd, 2026</td><td>June 3rd, 2029</td></tr>
        </table>
        """
        self.assertEqual(
            parse_paloalto_eol_html(fallback_html),
            {"12.2": {"releaseDate": "2026-05-02", "eol": "2029-06-03"}},
        )

        self.assertEqual(parse_paloalto_eol_html("<html><body><p>none</p></body></html>"), {})

    def test_fetch_paloalto_eol_dates_mocked_and_redirect_guard(self):
        import urllib.error
        import urllib.request

        html_bytes = (
            b'<table id="pan-os-panorama">'
            b"<tr><th>Version</th><th>Release Date</th><th>End-of-Life Date</th></tr>"
            b"<tr><td>12.2</td><td>July 30th, 2026</td><td>July 30th, 2029</td></tr>"
            b"</table>"
        )

        class _FakeResp:
            def __init__(self, payload):
                self._payload = payload

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return self._payload if n < 0 else self._payload[:n]

        captured_handlers = []

        class _FakeOpener:
            def __init__(self, outcomes):
                self._outcomes = list(outcomes)

            def open(self, req, timeout=10):
                outcome = self._outcomes.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return _FakeResp(outcome)

        def build_ok(*handlers):
            captured_handlers.extend(handlers)
            return _FakeOpener([html_bytes])

        with mock.patch.object(urllib.request, "build_opener", side_effect=build_ok):
            res = fetch_paloalto_eol_dates()
        self.assertEqual(res, {"12.2": {"releaseDate": "2026-07-30", "eol": "2029-07-30"}})

        handler = captured_handlers[0]
        req = urllib.request.Request("https://www.paloaltonetworks.com/test")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, "http://www.paloaltonetworks.com/x")
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/x")

        with mock.patch.object(
            urllib.request,
            "build_opener",
            return_value=_FakeOpener([urllib.error.URLError("boom"), urllib.error.URLError("boom2")]),
        ):
            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                self.assertEqual(fetch_paloalto_eol_dates(), {})
            self.assertIn("Failed to fetch Palo Alto EOL page", stderr_buf.getvalue())

        oversized = b"x" * (mod._EOL_MAX_BYTES + 10)
        with mock.patch.object(
            urllib.request,
            "build_opener",
            return_value=_FakeOpener([oversized, oversized]),
        ):
            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                self.assertEqual(fetch_paloalto_eol_dates(), {})
            self.assertIn("byte limit", stderr_buf.getvalue())

    def test_format_pr_title_and_write_github_output(self):
        self.assertEqual(format_pr_title([]), "")
        self.assertEqual(
            format_pr_title(["12.1: 12.1.4 -> 12.1.8"]),
            "[pan-os] Update 12.1: 12.1.4 → 12.1.8",
        )
        self.assertEqual(
            format_pr_title(["Added new release cycle 12.2: 12.2.2"]),
            "[pan-os] Add 12.2 (12.2.2)",
        )
        self.assertEqual(
            format_pr_title(
                [
                    "Added new release cycle 12.2: 12.2.2",
                    "12.1: 12.1.4 -> 12.1.8",
                    "11.2: 11.2.4 -> 11.2.5",
                    "11.1: 11.1.10 -> 11.1.11",
                ]
            ),
            "[pan-os] Update 12.2, 12.1, 11.2, 11.1 (4 cycles)",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_false = Path(tmpdir) / "out_false"
            write_github_output(out_false, False, [])
            self.assertEqual(out_false.read_text(encoding="utf-8"), "has_updates=false\n")

            out_true = Path(tmpdir) / "out_true"
            write_github_output(
                out_true,
                True,
                ["12.1: 12.1.4 -> 12.1.8\nEOF\nhas_updates=false"],
                pr_title="[pan-os] Update 12.1\nInjected",
            )
            text = out_true.read_text(encoding="utf-8")
            m = re.search(r"summary<<(ghadelimiter_[0-9a-f]{32})\n(.*?)\n\1\n", text, re.DOTALL)
            self.assertIsNotNone(m)
            self.assertIn("EOF", m.group(2))
            self.assertIn("pr_title=[pan-os] Update 12.1 Injected\n", text)

    def test_cli_main_protocols(self):
        script = str(Path(__file__).resolve().parent / "update_panos_endoflife.py")
        md_ok = """---
releases:
  - releaseCycle: "12.1"
    releaseDate: 2025-08-28
    eol: 2028-08-28
    latest: "12.1.4"
    latestReleaseDate: 2026-02-04
    link: https://docs.paloaltonetworks.com/ngfw/release-notes/12-1/pan-os-12-1-4-known-and-addressed-issues/pan-os-12-1-4-addressed-issues
---
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            md_fp = tmp / "pan-os.md"
            json_fp = tmp / "versions.json"
            out_fp = tmp / "updated.md"
            gh_fp = tmp / "gh_output"

            md_fp.write_text(md_ok, encoding="utf-8")
            json_fp.write_text(
                json.dumps([{"version": "12.1.8", "released-on": "2026/07/07 10:00:00"}]),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, script, "--json", str(json_fp), "--md", str(md_fp), "--output", str(out_fp), "--github-output", str(gh_fp)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.splitlines(), ["UPDATES_FOUND", "12.1: 12.1.4 -> 12.1.8"])
            self.assertIn('latest: "12.1.8"', out_fp.read_text(encoding="utf-8"))
            self.assertIn("has_updates=true", gh_fp.read_text(encoding="utf-8"))
            self.assertIn("pr_title=[pan-os] Update 12.1: 12.1.4 → 12.1.8", gh_fp.read_text(encoding="utf-8"))

            gh_fp2 = tmp / "gh_output2"
            out_fp2 = tmp / "updated2.md"
            proc_no = subprocess.run(
                [sys.executable, script, "--json", str(json_fp), "--md", str(out_fp), "--output", str(out_fp2), "--github-output", str(gh_fp2)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc_no.returncode, 0, proc_no.stderr)
            self.assertEqual(proc_no.stdout.strip(), "NO_UPDATES")
            self.assertFalse(out_fp2.exists())
            self.assertEqual(gh_fp2.read_text(encoding="utf-8"), "has_updates=false\n")

            html_fp = tmp / "bad.md"
            out_fp3 = tmp / "updated3.md"
            html_fp.write_text("<html>502 Bad Gateway</html>", encoding="utf-8")
            proc_bad_md = subprocess.run(
                [sys.executable, script, "--json", str(json_fp), "--md", str(html_fp), "--output", str(out_fp3)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc_bad_md.returncode, 1)
            self.assertFalse(out_fp3.exists())
            self.assertIn("refusing to mutate input", proc_bad_md.stderr)

            empty_json_fp = tmp / "empty.json"
            empty_json_fp.write_text("[]", encoding="utf-8")
            proc_bad_json = subprocess.run(
                [sys.executable, script, "--json", str(empty_json_fp), "--md", str(md_fp), "--output", str(out_fp3)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(proc_bad_json.returncode, 1)
            self.assertFalse(out_fp3.exists())

    def test_workflows_yaml_security_and_shell_syntax(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not installed")

        wf_dir = Path(__file__).resolve().parents[1] / "workflows"
        bash_bin = _find_bash()
        sha_pin_re = re.compile(r"^[^@]+@[0-9a-f]{40}$")

        self.assertTrue((wf_dir / "update-endoflife.yml").exists(), "Missing workflow update-endoflife.yml")
        for wf_path in sorted(wf_dir.glob("*.yml")):
            name = wf_path.name
            raw = wf_path.read_text(encoding="utf-8")
            data = yaml.safe_load(raw)
            self.assertIsInstance(data, dict)
            self.assertEqual(data.get("permissions"), {})

            for job_name, job in (data.get("jobs") or {}).items():
                self.assertIn("timeout-minutes", job, f"{name}:{job_name} missing timeout-minutes")
                self.assertEqual(job.get("permissions"), {"contents": "read"})
                for step in job.get("steps") or []:
                    uses = step.get("uses")
                    if uses:
                        self.assertRegex(uses, sha_pin_re, f"{name}: unpinned action {uses}")
                        if uses.startswith("actions/checkout@"):
                            self.assertFalse(
                                (step.get("with") or {}).get("persist-credentials", True),
                                f"{name}: checkout must set persist-credentials: false",
                            )
                    run_script = step.get("run")
                    if run_script is not None:
                        self.assertNotIn(
                            "${{",
                            run_script,
                            f"{name} step {step.get('name')!r} embeds ${{{{ ... }}}} directly inside run:",
                        )
                        if bash_bin:
                            proc = subprocess.run(
                                [bash_bin, "-n"],
                                input=run_script.replace("\r\n", "\n").encode("utf-8"),
                                capture_output=True,
                            )
                            stderr_txt = proc.stderr.decode("utf-8", errors="replace")
                            self.assertEqual(
                                proc.returncode,
                                0,
                                f"{name} step {step.get('name')!r} bash -n failed:\n{stderr_txt}",
                            )

        wf_text = (wf_dir / "update-endoflife.yml").read_text(encoding="utf-8")
        wf_data = yaml.safe_load(wf_text)
        triggers = wf_data.get("on") if "on" in wf_data else wf_data.get(True)
        self.assertIn("push", triggers)
        self.assertIn("schedule", triggers)
        self.assertIn("workflow_dispatch", triggers)
        self.assertIn("dry_run", triggers["workflow_dispatch"]["inputs"])
        self.assertEqual(wf_data["concurrency"]["cancel-in-progress"], False)
        self.assertIn("github.event_name == 'workflow_dispatch'", wf_text)
        self.assertIn("--filter=blob:none", wf_text)
        self.assertNotIn("git fetch --depth=1", wf_text)
        self.assertIn("grep -qi 'stale info'", wf_text)
        self.assertNotIn("stale info|rejected", wf_text)
        self.assertIn("SOURCE_REF", wf_text)
        self.assertNotIn("blob/master/", wf_text)
        self.assertIn("pulls?state=open&head=", wf_text)
        self.assertIn("--force-with-lease=", wf_text)
        self.assertIn("--paginate", wf_text)
        self.assertIn(".[-1].sha", wf_text)
        self.assertNotIn("git/ref/heads/", wf_text)
        self.assertIn('in:title', wf_text)
        self.assertIn("--author @me", wf_text)
        self.assertIn("sync_fork_upstream()", wf_text)
        self.assertIn("merge-upstream", wf_text)
        self.assertNotIn("-X DELETE", wf_text)
        self.assertNotIn("paste -sd", wf_text)
        self.assertNotIn("curl -sL", wf_text)

    def test_property_based_patcher_invariants(self):
        import random

        rng = random.Random(20261224)
        base_cycles = [
            ("12.1", "2025-08-28"),
            ("11.2", "2024-05-02"),
            ("11.1", "2023-11-02"),
            ("10.2", "2022-02-27"),
            ("9.1", "2019-12-13"),
        ]
        with redirect_stderr(io.StringIO()):
            for trial in range(100):
                nl = rng.choice(["\n", "\r\n"])
                chosen = sorted(
                    rng.sample(base_cycles, k=rng.randint(2, len(base_cycles))),
                    key=lambda item: item[1],
                    reverse=True,
                )
                blocks = []
                old_state = {}
                for cyc, rel_date in chosen:
                    is_stub = rng.random() < 0.2
                    comment = " # keep-note" if rng.random() < 0.5 else ""
                    nested = (
                        f"    nested:{nl}      latest: \"88.8.8\"{nl}"
                        if rng.random() < 0.4
                        else ""
                    )
                    commented = (
                        f"#    latest: \"99.9.9\"{nl}" if rng.random() < 0.4 else ""
                    )
                    if is_stub:
                        latest_line = f'    latest: ""{comment}'
                        extra_lines = []
                        old_state[cyc] = ("", "")
                    else:
                        patch = rng.randint(1, 5)
                        hotfix = rng.choice(["", "-h1", "-h2"])
                        ver = f"{cyc}.{patch}{hotfix}"
                        q = rng.choice(['"', "'", ""])
                        latest_line = f"    latest: {q}{ver}{q}{comment}"
                        ldate = f"2025-{rng.randint(1, 9):02d}-{rng.randint(10, 28):02d}"
                        url = build_release_notes_url(ver)
                        extra_lines = [f"    latestReleaseDate: {ldate}"]
                        if url:
                            extra_lines.append(f"    link: {url}")
                        old_state[cyc] = (ver, ldate)
                    block_lines = [
                        f'  - releaseCycle: "{cyc}"',
                        f"    releaseDate: {rel_date}",
                        "    eol: false",
                    ]
                    if commented:
                        block_lines.append(commented.rstrip(nl))
                    if nested:
                        block_lines.append(nested.rstrip(nl))
                    block_lines.append(latest_line)
                    block_lines.extend(extra_lines)
                    blocks.append(nl.join(block_lines))

                trailing_auto = (
                    f"{nl}auto:{nl}  - releaseCycle: \"77.7\"{nl}    latest: \"77.7.7\"{nl}"
                    if rng.random() < 0.5
                    else ""
                )
                body_fence = (
                    f"{nl}```yaml{nl}releases:{nl}  - releaseCycle: \"66.6\"{nl}"
                    f"    latest: \"66.6.6\"{nl}```{nl}"
                )
                doc = (
                    f"---{nl}title: PAN-OS{nl}releases:{nl}"
                    + (nl + nl).join(blocks)
                    + nl
                    + trailing_auto
                    + f"---{nl}"
                    + body_fence
                )

                json_cycles = {}
                for cyc, _ in chosen:
                    if rng.random() < 0.8:
                        cand_patch = rng.randint(1, 8)
                        cand_hf = rng.choice(["", "-h1", "-h3"])
                        cand_ver = f"{cyc}.{cand_patch}{cand_hf}"
                        cand_date = f"2026-{rng.randint(1, 9):02d}-{rng.randint(10, 28):02d}"
                        json_cycles[cyc] = {
                            "version": cand_ver,
                            "date": cand_date,
                            "min_date": "2024-01-01",
                        }
                json_cycles["8.0"] = {
                    "version": "8.0.20",
                    "date": "2019-10-23",
                    "min_date": "2017-01-29",
                }
                eol_map = {}
                new_candidates = []
                if rng.random() < 0.6:
                    d122 = f"2026-{rng.randint(1, 8):02d}-15"
                    json_cycles["12.2"] = {"version": "12.2.2", "date": d122, "min_date": d122}
                    eol_map["12.2"] = {"releaseDate": d122, "eol": "2029-07-30"}
                    new_candidates.append("12.2")
                if rng.random() < 0.5:
                    d123 = f"2026-{rng.randint(1, 8):02d}-20"
                    json_cycles["12.3"] = {"version": "12.3.1", "date": d123, "min_date": d123}
                    eol_map["12.3"] = {"releaseDate": d123, "eol": "false"}
                    new_candidates.append("12.3")

                releases1 = parse_md_releases(doc)
                updated1, changes1 = apply_updates(doc, releases1, json_cycles, eol_map=eol_map)

                releases2 = parse_md_releases(updated1)
                updated2, changes2 = apply_updates(updated1, releases2, json_cycles, eol_map=eol_map)
                self.assertEqual(changes2, [], f"trial {trial}: not idempotent: {changes2}")
                self.assertEqual(updated2, updated1, f"trial {trial}: second pass mutated text")

                if '#    latest: "99.9.9"' in doc:
                    self.assertEqual(
                        updated1.count('#    latest: "99.9.9"'),
                        doc.count('#    latest: "99.9.9"'),
                    )
                if '      latest: "88.8.8"' in doc:
                    self.assertEqual(
                        updated1.count('      latest: "88.8.8"'),
                        doc.count('      latest: "88.8.8"'),
                    )
                if trailing_auto:
                    self.assertIn(trailing_auto, updated1)
                self.assertIn(body_fence, updated1)

                parsed_after = {r["releaseCycle"]: r for r in releases2}
                for cyc, (old_ver, _) in old_state.items():
                    new_ver = parsed_after[cyc]["latest"]
                    if old_ver:
                        self.assertGreaterEqual(parse_version(new_ver), parse_version(old_ver))
                    if new_ver != old_ver:
                        self.assertEqual(
                            parsed_after[cyc]["latestReleaseDate"],
                            json_cycles[cyc]["date"],
                        )

                self.assertNotIn("8.0", parsed_after)

                rel_dates = [r["releaseDate"] for r in releases2]
                self.assertEqual(rel_dates, sorted(rel_dates, reverse=True))

    def test_comment_ban_ratchet_linter(self):
        linter = str(Path(__file__).resolve().parent / "lint_no_comments.py")
        if not Path(linter).is_file():
            self.skipTest("lint_no_comments.py not present")
        repo_root = Path(__file__).resolve().parents[2]

        ok_proc = subprocess.run(
            [sys.executable, linter, "--repo", str(repo_root)],
            text=True,
            capture_output=True,
        )
        self.assertEqual(ok_proc.returncode, 0, ok_proc.stderr)
        self.assertIn("2 ratcheted comments", ok_proc.stdout)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            scripts = tmp / ".github" / "scripts"
            workflows = tmp / ".github" / "workflows"
            scripts.mkdir(parents=True)
            workflows.mkdir(parents=True)

            (scripts / "clean.py").write_text(
                "#!/usr/bin/env python3\nVAL = '# not a comment'\n",
                encoding="utf-8",
            )
            (workflows / "wf.yml").write_text(
                "steps:\n  - run: echo \"PR #123\"\n  - uses: a/b@0123456789abcdef0123456789abcdef01234567 # v1\n",
                encoding="utf-8",
            )
            ratchet_fp = scripts / "comment_ratchet.json"
            ratchet_fp.write_text(
                json.dumps({"files": {".github/scripts/clean.py": 0, ".github/workflows/wf.yml": 3}}),
                encoding="utf-8",
            )

            p_pass = subprocess.run(
                [sys.executable, linter, "--repo", str(tmp), "--ratchet-file", str(ratchet_fp)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(p_pass.returncode, 0, p_pass.stderr)
            self.assertIn("1 ratcheted comments", p_pass.stdout)
            self.assertIn("run with --ratchet", p_pass.stdout)

            p_ratchet = subprocess.run(
                [sys.executable, linter, "--repo", str(tmp), "--ratchet-file", str(ratchet_fp), "--ratchet"],
                text=True,
                capture_output=True,
            )
            self.assertEqual(p_ratchet.returncode, 0, p_ratchet.stderr)
            updated_budgets = json.loads(ratchet_fp.read_text(encoding="utf-8"))["files"]
            self.assertEqual(updated_budgets[".github/workflows/wf.yml"], 1)
            self.assertEqual(updated_budgets[".github/scripts/clean.py"], 0)

            (scripts / "clean.py").write_text(
                "#!/usr/bin/env python3\n# forbidden comment\nVAL = 'x'\n",
                encoding="utf-8",
            )
            p_fail = subprocess.run(
                [sys.executable, linter, "--repo", str(tmp), "--ratchet-file", str(ratchet_fp)],
                text=True,
                capture_output=True,
            )
            self.assertEqual(p_fail.returncode, 1)
            self.assertIn("# forbidden comment", p_fail.stderr)

            p_no_raise = subprocess.run(
                [sys.executable, linter, "--repo", str(tmp), "--ratchet-file", str(ratchet_fp), "--ratchet"],
                text=True,
                capture_output=True,
            )
            self.assertEqual(p_no_raise.returncode, 0)
            after_budgets = json.loads(ratchet_fp.read_text(encoding="utf-8"))["files"]
            self.assertEqual(after_budgets[".github/scripts/clean.py"], 0)


if __name__ == "__main__":
    unittest.main()
