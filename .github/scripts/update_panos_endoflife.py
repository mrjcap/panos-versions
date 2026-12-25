#!/usr/bin/env python3
"""Check PaloAltoVersions.json for new versions and update pan-os.md accordingly.

Compares versions from the JSON source with the current state of pan-os.md
in the endoflife-date/endoflife.date repository. Outputs an updated file
when newer versions are found.
"""

import argparse
from datetime import datetime
from html.parser import HTMLParser
import json
import re
import secrets
import sys


_EOL_SUMMARY_URL = (
    "https://www.paloaltonetworks.com/services/support/"
    "end-of-life-announcements/end-of-life-summary"
)
_EOL_ALLOWED_HOST = "paloaltonetworks.com"
_EOL_MAX_REDIRECTS = 5
_EOL_MAX_BYTES = 5 * 1024 * 1024
_EOL_TOTAL_DEADLINE_S = 20.0

_VERSION_RE = re.compile(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?:-h([0-9]+))?")
_CYCLE_FROM_VERSION_RE = re.compile(r"\A([0-9]+\.[0-9]+)(?:\.|-|\Z)")
_CYCLE_SORT_RE = re.compile(r"([0-9]+)\.([0-9]+)(.*)")
_EOL_CYCLE_RE = re.compile(
    r"^(?:PAN-OS\s+)?([0-9]+\.[0-9]+)(?:\s*\([^)]*\))?$",
    re.IGNORECASE,
)
_FOOTNOTE_MARKERS_RE = re.compile(r"[*^+†‡]+")
_ORDINAL_RE = re.compile(r"\b([0-9]{1,2})(?:st|nd|rd|th)\b", re.IGNORECASE)
_SEPT_RE = re.compile(r"\bSept\.?\b", re.IGNORECASE)
_EOL_DATE_FORMATS = (
    "%B %d, %Y",
    "%b %d, %Y",
    "%b. %d, %Y",
    "%Y-%m-%d",
    "%d %B %Y",
    "%d %b %Y",
)
_JSON_DATE_FORMATS = (
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d",
    "%Y-%m-%d",
)


def parse_version(version_str):
    """Parse a PAN-OS version string into a comparable tuple.

    Examples:
        "12.1.4-h2" -> (12, 1, 4, 2)
        "12.1.4"    -> (12, 1, 4, 0)
        "10.2.10-h31" -> (10, 2, 10, 31)
    """
    if not isinstance(version_str, str):
        return None
    match = _VERSION_RE.fullmatch(version_str)
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    hotfix = int(match.group(4)) if match.group(4) else 0
    return (major, minor, patch, hotfix)


def get_release_cycle(version_str):
    """Extract release cycle from version string.

    "12.1.4-h2" -> "12.1"
    """
    if not isinstance(version_str, str):
        return None
    match = _CYCLE_FROM_VERSION_RE.match(version_str)
    return match.group(1) if match else None


def build_release_notes_url(version_str):
    """Construct the Palo Alto release notes URL for a given version.

    Returns None for invalid versions or versions <= 8.0 (PDF links, not auto-updatable).
    """
    parsed = parse_version(version_str)
    if parsed is None:
        return None

    major, minor, patch, hotfix = parsed
    cycle_dashed = f"{major}-{minor}"
    base_dashed = f"{major}-{minor}-{patch}"
    full_dashed = f"{base_dashed}-h{hotfix}" if hotfix else base_dashed

    if (major, minor) >= (12, 1):
        return (
            f"https://docs.paloaltonetworks.com/ngfw/release-notes/{cycle_dashed}"
            f"/pan-os-{base_dashed}-known-and-addressed-issues"
            f"/pan-os-{full_dashed}-addressed-issues"
        )
    elif (major, minor) >= (10, 1):
        return (
            f"https://docs.paloaltonetworks.com/pan-os/{cycle_dashed}"
            f"/pan-os-release-notes"
            f"/pan-os-{base_dashed}-known-and-addressed-issues"
            f"/pan-os-{full_dashed}-addressed-issues"
        )
    elif (major, minor) >= (8, 1):
        return (
            f"https://docs.paloaltonetworks.com/pan-os/{cycle_dashed}"
            f"/pan-os-release-notes"
            f"/pan-os-{cycle_dashed}-addressed-issues"
            f"/pan-os-{full_dashed}-addressed-issues"
        )
    return None


def _normalize_key(key):
    """Convert PascalCase/camelCase/snake_case to kebab-case lowercase.

    Examples: "Version" -> "version", "ReleasedOn" -> "released-on",
              "OSVersion" -> "os-version", "released_on" -> "released-on"
    """
    s = str(key).replace("_", "-")
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", s)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", s)
    return s.lower()


def _parse_release_date(value):
    """Parse a JSON released-on timestamp into YYYY-MM-DD, or None if invalid."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    for fmt in _JSON_DATE_FORMATS:
        try:
            return datetime.strptime(cleaned, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _decode_json_bytes(raw):
    """Decode raw JSON bytes supporting UTF-32/UTF-16/UTF-8 with or without BOM."""
    if raw[:4] in (b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff"):
        return raw.decode("utf-32")
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw.decode("utf-8-sig")

    if len(raw) >= 4:
        b0, b1, b2, b3 = raw[0], raw[1], raw[2], raw[3]
        if b0 == 0 and b1 == 0 and b2 == 0 and b3 != 0:
            return raw.decode("utf-32-be")
        if b0 != 0 and b1 == 0 and b2 == 0 and b3 == 0:
            return raw.decode("utf-32-le")
        if b0 == 0 and b1 != 0 and b2 == 0 and b3 != 0:
            return raw.decode("utf-16-be")
        if b0 != 0 and b1 == 0 and b2 != 0 and b3 == 0:
            return raw.decode("utf-16-le")

    return raw.decode("utf-8-sig")


def load_json_versions(json_path):
    """Load PaloAltoVersions.json and find the latest version per release cycle.

    Returns dict: {
        "12.1": {"version": "12.1.8", "date": "2026-07-07", "min_date": "2025-08-28"}, ...
    }
    Accepts both PascalCase keys (from PowerShell) and kebab-case keys.
    """
    with open(json_path, "rb") as f:
        raw = f.read()

    text = _decode_json_bytes(raw)
    entries = json.loads(text)

    if isinstance(entries, dict):
        if not entries:
            raise ValueError("JSON input object is empty")
        entries = [entries]
    elif not isinstance(entries, list):
        raise ValueError(f"Expected JSON array or object, got {type(entries).__name__}")

    cycles = {}
    for idx, raw_entry in enumerate(entries):
        if not isinstance(raw_entry, dict):
            print(
                f"Warning: Skipping non-object JSON entry at index {idx}",
                file=sys.stderr,
            )
            continue

        entry = {_normalize_key(k): v for k, v in raw_entry.items()}
        version_str = entry.get("version")
        parsed = parse_version(version_str)
        if not parsed:
            print(
                f"Warning: Skipping JSON entry at index {idx} with invalid version {version_str!r}",
                file=sys.stderr,
            )
            continue

        cycle = f"{parsed[0]}.{parsed[1]}"
        released_date = _parse_release_date(entry.get("released-on"))
        if released_date is None:
            print(
                f"Warning: Skipping version {version_str!r} with invalid released-on date {entry.get('released-on')!r}",
                file=sys.stderr,
            )
            continue

        if cycle not in cycles:
            cycles[cycle] = {
                "version": version_str,
                "date": released_date,
                "min_date": released_date,
                "_parsed": parsed,
            }
        else:
            current = cycles[cycle]
            if parsed > current["_parsed"]:
                current["version"] = version_str
                current["date"] = released_date
                current["_parsed"] = parsed
            elif parsed == current["_parsed"] and released_date < current["date"]:
                current["date"] = released_date
            if released_date < current["min_date"]:
                current["min_date"] = released_date

    if not cycles:
        raise ValueError("No valid PAN-OS versions found in JSON input")

    for info in cycles.values():
        info.pop("_parsed", None)

    return cycles


def _cycle_sort_key(cycle_str):
    """Return a total-order sort key for PAN-OS release cycles, including suffixed cycles like '9.0-xfr'."""
    if not isinstance(cycle_str, str):
        return (-1, -1, 0, str(cycle_str))
    match = _CYCLE_SORT_RE.fullmatch(cycle_str)
    if not match:
        return (-1, -1, 0, cycle_str)
    major, minor = int(match.group(1)), int(match.group(2))
    suffix = match.group(3)
    return (major, minor, 1 if suffix else 0, suffix)


def _strip_yaml_comment_and_quotes(raw_val):
    """Split a YAML scalar value into (unquoted_value, trailing_comment_suffix).

    Preserves whitespace before an inline '#' comment outside quotes.
    """
    s = raw_val.rstrip("\r\n")
    stripped = s.lstrip(" \t")
    if not stripped:
        return "", ""

    quote = stripped[0]
    if quote in ('"', "'"):
        i = 1
        n = len(stripped)
        buf = []
        while i < n:
            ch = stripped[i]
            if quote == '"' and ch == "\\" and i + 1 < n:
                buf.append(ch)
                buf.append(stripped[i + 1])
                i += 2
                continue
            if quote == "'" and ch == "'" and i + 1 < n and stripped[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            if ch == quote:
                rest = stripped[i + 1 :]
                comment = ""
                ws_pos = len(rest) - len(rest.lstrip(" \t"))
                if ws_pos < len(rest) and rest[ws_pos] == "#":
                    comment = rest
                return "".join(buf), comment
            buf.append(ch)
            i += 1
        raise ValueError(f"Unclosed {quote} quote in YAML scalar: {stripped!r}")

    if stripped.startswith("#"):
        return "", s
    comment_match = re.search(r"([ \t]+#.*)$", stripped)
    if comment_match:
        value = stripped[: comment_match.start()].rstrip(" \t")
        comment = comment_match.group(1)
        return value, comment

    return stripped.rstrip(" \t"), ""


def _frontmatter_span(content):
    """Return (start, end) character offsets of the YAML frontmatter body, or None."""
    start_pos = 1 if content.startswith("\ufeff") else 0
    open_match = re.match(r"---[ \t]*\r?\n", content[start_pos:])
    if not open_match:
        return None
    body_start = start_pos + open_match.end()
    close_match = re.search(r"(?m)^---[ \t]*(?:\r?\n|\Z)", content[body_start:])
    if not close_match:
        return None
    body_end = body_start + close_match.start()
    return (body_start, body_end)


def _releases_section_span(content):
    """Return (start, end) offsets of the top-level YAML releases: section."""
    fm = _frontmatter_span(content)
    if fm is None:
        return None
    fm_start, fm_end = fm
    fm_text = content[fm_start:fm_end]

    rel_match = re.search(r"(?m)^releases:[ \t]*\r?$", fm_text)
    if not rel_match:
        return None

    sec_start = fm_start + rel_match.end()
    next_key = re.search(r"(?m)^[^\s#]", content[sec_start:fm_end])
    sec_end = sec_start + next_key.start() if next_key else fm_end
    return (sec_start, sec_end)


def parse_md_releases(content):
    """Parse release blocks strictly from the YAML frontmatter releases: section.

    Returns list of dicts with keys: releaseCycle, releaseDate, latest,
    latestReleaseDate, link, plus _start, _end, and _text offsets into content.
    """
    section = _releases_section_span(content)
    if section is None:
        return []
    sec_start, sec_end = section
    sec_text = content[sec_start:sec_end]

    header_re = re.compile(r"(?m)^  - releaseCycle:[ \t]*([^\r\n]*)\r?$")
    headers = list(header_re.finditer(sec_text))
    if not headers:
        return []

    def extract(field, text):
        m = re.search(rf"(?m)^    {re.escape(field)}:[ \t]*([^\r\n]*)\r?$", text)
        if not m:
            return None
        val, _ = _strip_yaml_comment_and_quotes(m.group(1))
        return val if val != "" else ""

    releases = []
    for idx, hdr in enumerate(headers):
        rel_start = hdr.start()
        raw_end = headers[idx + 1].start() if idx + 1 < len(headers) else len(sec_text)
        block_slice = sec_text[rel_start:raw_end]
        trimmed = block_slice.rstrip(" \t\r\n")
        rel_end = rel_start + len(trimmed)
        block = sec_text[rel_start:rel_end]

        cycle, _ = _strip_yaml_comment_and_quotes(hdr.group(1))
        if not cycle:
            continue

        releases.append(
            {
                "releaseCycle": cycle,
                "releaseDate": extract("releaseDate", block),
                "latest": extract("latest", block),
                "latestReleaseDate": extract("latestReleaseDate", block),
                "link": extract("link", block),
                "_start": sec_start + rel_start,
                "_end": sec_start + rel_end,
                "_text": block,
            }
        )
    return releases


class _EolTableParser(HTMLParser):
    """Linear O(N) HTML table parser that drops superscript/script/style text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._stack = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag_l = tag.lower()
        if tag_l in ("sup", "script", "style"):
            self._skip_depth += 1
            return

        if tag_l == "table":
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            self._stack.append(
                {
                    "id": attr_map.get("id", ""),
                    "rows": [],
                    "current_row": None,
                    "current_cell": None,
                }
            )
            return

        if not self._stack:
            return
        cur = self._stack[-1]
        if tag_l == "tr":
            cur["current_row"] = []
        elif tag_l in ("th", "td"):
            if cur["current_row"] is None:
                cur["current_row"] = []
            cur["current_cell"] = {"is_header": tag_l == "th", "parts": []}

    def handle_endtag(self, tag):
        tag_l = tag.lower()
        if tag_l in ("sup", "script", "style"):
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return

        if not self._stack:
            return
        cur = self._stack[-1]
        if tag_l in ("th", "td") and cur["current_cell"] is not None:
            text = " ".join("".join(cur["current_cell"]["parts"]).split())
            cur["current_row"].append((cur["current_cell"]["is_header"], text))
            cur["current_cell"] = None
        elif tag_l == "tr" and cur["current_row"] is not None:
            if cur["current_cell"] is not None:
                text = " ".join("".join(cur["current_cell"]["parts"]).split())
                cur["current_row"].append((cur["current_cell"]["is_header"], text))
                cur["current_cell"] = None
            if cur["current_row"]:
                cur["rows"].append(cur["current_row"])
            cur["current_row"] = None
        elif tag_l == "table":
            if cur["current_cell"] is not None and cur["current_row"] is not None:
                text = " ".join("".join(cur["current_cell"]["parts"]).split())
                cur["current_row"].append((cur["current_cell"]["is_header"], text))
            if cur["current_row"]:
                cur["rows"].append(cur["current_row"])
            self.tables.append({"id": cur["id"], "rows": cur["rows"]})
            self._stack.pop()

    def handle_data(self, data):
        if self._skip_depth > 0 or not self._stack:
            return
        cur = self._stack[-1]
        if cur["current_cell"] is not None:
            cur["current_cell"]["parts"].append(data)


def _parse_eol_date(d_str):
    """Parse a date cell from the Palo Alto EOL summary page into YYYY-MM-DD."""
    if not isinstance(d_str, str):
        return None
    normalized = " ".join(d_str.replace("\xa0", " ").split())
    normalized = _FOOTNOTE_MARKERS_RE.sub("", normalized).strip()
    if not normalized or normalized.lower() in ("tbd", "n/a", "na", "none", "-"):
        return None
    normalized = _ORDINAL_RE.sub(r"\1", normalized)
    normalized = _SEPT_RE.sub("Sep", normalized)
    clean_d = re.sub(r"[^a-zA-Z0-9,\-/.\s]", "", normalized).strip()
    clean_d = " ".join(clean_d.split())

    for fmt in _EOL_DATE_FORMATS:
        try:
            return datetime.strptime(clean_d, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _detect_eol_columns(rows):
    """Detect (version_col, release_date_col, eol_date_col) and whether table looks like PAN-OS."""
    header_rows = [r for r in rows if any(is_hdr for is_hdr, _ in r)]
    if header_rows:
        candidate_rows = header_rows
    else:
        candidate_rows = rows[:3]

    header_text = " ".join(text for r in candidate_rows for _, text in r).lower()
    looks_panos = ("pan-os" in header_text) or (
        "version" in header_text
        and ("release date" in header_text or "end-of-life" in header_text or "eol" in header_text)
    )
    has_date_headers = (
        "release date" in header_text
        or "end-of-life" in header_text
        or "end of life" in header_text
        or "eol" in header_text
    )

    version_col, rel_col, eol_col = 0, 1, 2
    for row in candidate_rows:
        cols = [text.lower() for _, text in row]
        if len(cols) < 3:
            continue
        found_v = found_r = found_e = None
        for idx, label in enumerate(cols):
            if found_e is None and ("end-of-life" in label or "end of life" in label or "eol" in label):
                found_e = idx
            elif found_r is None and ("release date" in label or "released" in label or "availability" in label):
                found_r = idx
            elif found_v is None and ("version" in label or "pan-os" in label or label == "release"):
                found_v = idx
        if found_r is not None and found_e is not None:
            if found_v is None:
                found_v = 0 if 0 not in (found_r, found_e) else next(
                    i for i in range(len(cols)) if i not in (found_r, found_e)
                )
            version_col, rel_col, eol_col = found_v, found_r, found_e
            break

    return (version_col, rel_col, eol_col), looks_panos, has_date_headers


def _extract_eol_from_table(table):
    """Extract {cycle: {releaseDate, eol}} from a parsed HTML table dict."""
    rows = table.get("rows", [])
    if not rows:
        return {}
    (v_col, r_col, e_col), _, _ = _detect_eol_columns(rows)
    max_col = max(v_col, r_col, e_col)

    eol_map = {}
    for row in rows:
        if len(row) <= max_col:
            continue
        cycle_raw = _FOOTNOTE_MARKERS_RE.sub("", row[v_col][1]).strip()
        m_cycle = _EOL_CYCLE_RE.match(cycle_raw)
        if not m_cycle:
            continue
        cycle = m_cycle.group(1)

        rel_date = _parse_eol_date(row[r_col][1])
        eol_date = _parse_eol_date(row[e_col][1])
        if rel_date and cycle not in eol_map:
            eol_map[cycle] = {
                "releaseDate": rel_date,
                "eol": eol_date if eol_date else "false",
            }
    return eol_map


def parse_paloalto_eol_html(html_content):
    """Parse PAN-OS releaseDate and eol dates from the Palo Alto EOL summary HTML."""
    parser = _EolTableParser()
    parser.feed(html_content)
    parser.close()

    canonical_tables = [t for t in parser.tables if t["id"].lower() == "pan-os-panorama"]
    for table in canonical_tables:
        _, _, has_date_headers = _detect_eol_columns(table["rows"])
        if has_date_headers:
            extracted = _extract_eol_from_table(table)
            if extracted:
                return extracted

    for table in canonical_tables:
        extracted = _extract_eol_from_table(table)
        if extracted:
            return extracted

    for table in parser.tables:
        if table in canonical_tables:
            continue
        header_rows = [r for r in table["rows"] if any(is_hdr for is_hdr, _ in r)]
        candidate_rows = header_rows if header_rows else table["rows"][:3]
        header_text = " ".join(text for r in candidate_rows for _, text in r).lower()
        if "pan-os" in header_text and (
            "end-of-life" in header_text or "end of life" in header_text or "release date" in header_text
        ):
            extracted = _extract_eol_from_table(table)
            if extracted:
                return extracted

    return {}


def _is_allowed_eol_host(hostname):
    """Return True iff hostname is paloaltonetworks.com or a subdomain of it."""
    if not hostname:
        return False
    host = hostname.lower().rstrip(".")
    return host == _EOL_ALLOWED_HOST or host.endswith(f".{_EOL_ALLOWED_HOST}")


def fetch_paloalto_eol_dates():
    """Fetch releaseDate and eol date mapping per cycle from Palo Alto EOL summary page.

    Returns dict: {"12.1": {"releaseDate": "2025-08-28", "eol": "2028-08-28"}, ...}
    """
    import time
    import urllib.error
    import urllib.parse
    import urllib.request

    class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
        def __init__(self):
            self.redirects = 0

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            self.redirects += 1
            if self.redirects > _EOL_MAX_REDIRECTS:
                raise urllib.error.URLError(f"Too many redirects (>{_EOL_MAX_REDIRECTS})")
            parsed = urllib.parse.urlparse(newurl)
            if parsed.scheme != "https" or not _is_allowed_eol_host(parsed.hostname):
                raise urllib.error.URLError(f"Blocked redirect to untrusted URL: {newurl}")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    deadline = time.monotonic() + _EOL_TOTAL_DEADLINE_S
    last_err = None

    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        timeout = min(10.0, remaining)
        try:
            opener = urllib.request.build_opener(_SafeRedirectHandler())
            req = urllib.request.Request(
                _EOL_SUMMARY_URL,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with opener.open(req, timeout=timeout) as resp:
                data = resp.read(_EOL_MAX_BYTES + 1)
                if len(data) > _EOL_MAX_BYTES:
                    raise ValueError(f"EOL page exceeded {_EOL_MAX_BYTES} byte limit")
                html_doc = data.decode("utf-8", errors="replace")
            return parse_paloalto_eol_html(html_doc)
        except Exception as exc:
            last_err = exc
            if attempt == 0 and (deadline - time.monotonic()) > 1.0:
                continue

    if last_err is not None:
        print(f"Warning: Failed to fetch Palo Alto EOL page: {last_err}", file=sys.stderr)
    return {}


def _replace_or_insert_field(block, field, value_text, after_field, eol_nl):
    """Replace an anchored YAML release field (preserving inline comments) or insert after after_field."""
    pattern = re.compile(rf"(?m)^    {re.escape(field)}:[ \t]*([^\r\n]*)(?=\r?$)")
    match = pattern.search(block)
    if match:
        _, comment = _strip_yaml_comment_and_quotes(match.group(1))
        replacement = f"    {field}: {value_text}{comment}"
        return block[: match.start()] + replacement + block[match.end() :]

    anchor = re.search(rf"(?m)^    {re.escape(after_field)}:[ \t]*[^\r\n]*(?=\r?$)", block)
    if anchor:
        insert_line = f"{eol_nl}    {field}: {value_text}"
        return block[: anchor.end()] + insert_line + block[anchor.end() :]
    return block


def apply_updates(content, releases, json_cycles, eol_map=None, allow_older_cycles=False):
    """Apply version updates to the pan-os.md content string.

    Returns (updated_content, list_of_change_descriptions).
    """
    if not releases:
        raise ValueError("No releaseCycle entries found in pan-os.md; refusing to mutate input")

    eol_nl = "\r\n" if "\r\n" in content else "\n"
    changes = []

    ordered_asc = sorted(releases, key=lambda r: r["_start"])
    existing_cycles = set()
    canonical_releases = []
    for release in ordered_asc:
        cycle = release["releaseCycle"]
        if cycle in existing_cycles:
            print(
                f"Warning: Duplicate releaseCycle {cycle!r} found in pan-os.md; skipping duplicate",
                file=sys.stderr,
            )
            continue
        existing_cycles.add(cycle)
        canonical_releases.append(release)

    for release in sorted(canonical_releases, key=lambda r: r["_start"], reverse=True):
        cycle = release["releaseCycle"]
        if cycle not in json_cycles:
            continue

        current_version = release["latest"] or ""
        new_version = json_cycles[cycle]["version"]
        new_date = json_cycles[cycle]["date"]

        new_parsed = parse_version(new_version)
        if not new_parsed:
            print(
                f"Warning: Skipping cycle {cycle} with invalid candidate version {new_version!r}",
                file=sys.stderr,
            )
            continue

        if current_version:
            current_parsed = parse_version(current_version)
            if current_parsed is None:
                print(
                    f"Warning: Skipping cycle {cycle} with unparseable latest version {current_version!r}",
                    file=sys.stderr,
                )
                continue
        else:
            current_parsed = (0, 0, 0, 0)

        if new_parsed < current_parsed:
            print(
                f"Warning: Skipping downgrade for cycle {cycle}: {current_version} -> {new_version}",
                file=sys.stderr,
            )
            continue
        if new_parsed == current_parsed:
            existing_latest_date = release.get("latestReleaseDate")
            if existing_latest_date and existing_latest_date != new_date:
                print(
                    f"Warning: Equal version date drift for cycle {cycle} ({new_version}): "
                    f"md={existing_latest_date} json={new_date}",
                    file=sys.stderr,
                )
            continue

        new_url = build_release_notes_url(new_version)
        block = release["_text"]

        latest_match = re.search(r"(?m)^    latest:[ \t]*([^\r\n]*)(?=\r?$)", block)
        if not latest_match:
            print(
                f"Warning: Skipping cycle {cycle}; could not locate latest field to replace",
                file=sys.stderr,
            )
            continue

        _, latest_comment = _strip_yaml_comment_and_quotes(latest_match.group(1))
        updated_block = (
            block[: latest_match.start()]
            + f'    latest: "{new_version}"{latest_comment}'
            + block[latest_match.end() :]
        )

        updated_block = _replace_or_insert_field(
            updated_block, "latestReleaseDate", new_date, "latest", eol_nl
        )
        if new_url:
            updated_block = _replace_or_insert_field(
                updated_block, "link", new_url, "latestReleaseDate", eol_nl
            )

        content = content[: release["_start"]] + updated_block + content[release["_end"] :]
        changes.append(f"{cycle}: {current_version} -> {new_version}")

    missing_cycles = [c for c in json_cycles if c not in existing_cycles]
    if missing_cycles and not allow_older_cycles:
        max_existing_key = max(
            (_cycle_sort_key(c) for c in existing_cycles),
            default=(-1, -1, 0, ""),
        )
        filtered = []
        for cycle in missing_cycles:
            if _cycle_sort_key(cycle) < max_existing_key:
                print(
                    f"Info: Skipping historical missing cycle {cycle} (older than max existing cycle)",
                    file=sys.stderr,
                )
            else:
                filtered.append(cycle)
        missing_cycles = filtered

    if missing_cycles:
        if eol_map is None:
            eol_map = fetch_paloalto_eol_dates()

        pending_insertions = []
        for cycle in missing_cycles:
            version_str = json_cycles[cycle]["version"]
            if parse_version(version_str) is None:
                print(
                    f"Warning: Skipping new cycle {cycle} with invalid version {version_str!r}",
                    file=sys.stderr,
                )
                continue
            latest_date = json_cycles[cycle]["date"]
            url = build_release_notes_url(version_str)

            if cycle in eol_map and eol_map[cycle].get("releaseDate"):
                rel_date = eol_map[cycle]["releaseDate"]
            else:
                rel_date = json_cycles[cycle].get("min_date", latest_date)

            if cycle in eol_map and eol_map[cycle].get("eol") and eol_map[cycle]["eol"] != "false":
                eol_date = eol_map[cycle]["eol"]
            else:
                eol_date = "false"

            pending_insertions.append(
                {
                    "cycle": cycle,
                    "version": version_str,
                    "releaseDate": rel_date,
                    "eol": eol_date,
                    "latestReleaseDate": latest_date,
                    "link": url,
                }
            )

        pending_insertions.sort(
            key=lambda item: (item["releaseDate"], _cycle_sort_key(item["cycle"])),
            reverse=True,
        )

        for item in pending_insertions:
            cycle = item["cycle"]
            version_str = item["version"]
            rel_date = item["releaseDate"]
            eol_date = item["eol"]
            latest_date = item["latestReleaseDate"]
            url = item["link"]

            new_block_lines = [
                f'  - releaseCycle: "{cycle}"',
                f"    releaseDate: {rel_date}",
                f"    eol: {eol_date}",
                f'    latest: "{version_str}"',
                f"    latestReleaseDate: {latest_date}",
            ]
            if url:
                new_block_lines.append(f"    link: {url}")
            new_block_body = eol_nl.join(new_block_lines)

            current_releases = parse_md_releases(content)
            item_order = (rel_date, _cycle_sort_key(cycle))
            insert_pos = None
            for r in current_releases:
                r_order = (r.get("releaseDate") or "", _cycle_sort_key(r["releaseCycle"]))
                if item_order > r_order:
                    insert_pos = r["_start"]
                    break

            if insert_pos is not None:
                content = content[:insert_pos] + new_block_body + eol_nl + eol_nl + content[insert_pos:]
            else:
                last_end = current_releases[-1]["_end"]
                prefix = content[:last_end].rstrip(" \t\r\n")
                suffix = content[last_end:]
                suffix_trimmed = re.sub(r"^(?:[ \t]*\r?\n)+", "", suffix)
                if suffix_trimmed.startswith("---"):
                    tail_sep = eol_nl + eol_nl if re.match(r"^(?:[ \t]*\r?\n){2,}", suffix) else eol_nl
                else:
                    tail_sep = eol_nl
                content = prefix + eol_nl + eol_nl + new_block_body + tail_sep + suffix_trimmed

            changes.append(f"Added new release cycle {cycle}: {version_str}")

    return content, changes


def format_pr_title(changes, prefix="[pan-os]"):
    """Format a clean PR title from a list of change description strings."""
    if not changes:
        return ""
    cleaned_prefix = re.sub(r"[\r\n]+", " ", prefix).strip()
    if len(changes) == 1:
        line = re.sub(r"[\r\n]+", " ", changes[0]).strip()
        if line.startswith("Added new release cycle "):
            entry = line[len("Added new release cycle ") :]
            cycle, _, version = entry.partition(":")
            return f"{cleaned_prefix} Add {cycle.strip()} ({version.strip()})"
        return f"{cleaned_prefix} Update {line.replace(' -> ', ' → ')}"

    cycles = []
    for raw_line in changes:
        line = re.sub(r"[\r\n]+", " ", raw_line).strip()
        if line.startswith("Added new release cycle "):
            line = line[len("Added new release cycle ") :]
        cycles.append(line.split(":", 1)[0].strip())
    return f"{cleaned_prefix} Update {', '.join(cycles)} ({len(changes)} cycles)"


def write_github_output(output_path, has_updates, changes, pr_title=""):
    """Write step outputs safely using a randomized heredoc delimiter."""
    with open(output_path, "a", encoding="utf-8", newline="\n") as f:
        if not has_updates:
            f.write("has_updates=false\n")
            return

        summary = "\n".join(changes)
        delimiter = f"ghadelimiter_{secrets.token_hex(16)}"
        while delimiter in summary:
            delimiter = f"ghadelimiter_{secrets.token_hex(16)}"
        safe_title = re.sub(r"[\r\n]+", " ", pr_title).strip()

        f.write("has_updates=true\n")
        f.write(f"summary<<{delimiter}\n{summary}\n{delimiter}\n")
        f.write(f"pr_title={safe_title}\n")


def main():
    parser = argparse.ArgumentParser(description="Update pan-os.md with new PAN-OS versions")
    parser.add_argument("--json", required=True, help="Path to PaloAltoVersions.json")
    parser.add_argument("--md", required=True, help="Path to current pan-os.md")
    parser.add_argument("--output", required=True, help="Path to write updated pan-os.md")
    parser.add_argument("--title-prefix", default="[pan-os]", help="PR title prefix for GitHub output")
    parser.add_argument("--github-output", default=None, help="Optional path to $GITHUB_OUTPUT file")
    parser.add_argument(
        "--allow-older-cycles",
        action="store_true",
        help="Allow inserting missing cycles older than the highest cycle in pan-os.md",
    )
    args = parser.parse_args()

    try:
        json_cycles = load_json_versions(args.json)
        with open(args.md, encoding="utf-8", newline="") as f:
            content = f.read()
        releases = parse_md_releases(content)
        updated_content, changes = apply_updates(
            content,
            releases,
            json_cycles,
            allow_older_cycles=args.allow_older_cycles,
        )
    except (ValueError, json.JSONDecodeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    if not changes:
        if args.github_output:
            write_github_output(args.github_output, False, [])
        print("NO_UPDATES")
        sys.exit(0)

    with open(args.output, "w", encoding="utf-8", newline="") as f:
        f.write(updated_content)

    if args.github_output:
        pr_title = format_pr_title(changes, prefix=args.title_prefix)
        write_github_output(args.github_output, True, changes, pr_title=pr_title)

    print("UPDATES_FOUND")
    for change in changes:
        print(change)


if __name__ == "__main__":
    main()
