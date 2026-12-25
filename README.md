# PAN-OS version tracker

Tracks available Palo Alto Networks PAN-OS releases in a single JSON file,
including whether Palo Alto marks a release as preferred or base.

[![Update endoflife.date PAN-OS](https://github.com/mrjcap/panos-versions/actions/workflows/update-endoflife.yml/badge.svg)](https://github.com/mrjcap/panos-versions/actions/workflows/update-endoflife.yml)

## How it works

An off-repo job queries a live firewall via the PAN-OS XML API, pulls the
current software catalog along with release guidance, and commits the updated
[`PaloAltoVersions.json`](./PaloAltoVersions.json) to this repository.

The updater script runs privately and is not included in this repository.

## Data format

`PaloAltoVersions.json` contains a flat array of release objects (for `12.x`,
available versions currently begin at `.2`):

```json
[
  {
    "version": "11.1.13-h3",
    "released-on": "2026/03/18 13:43:07",
    "latest": "no",
    "preferred": true,
    "base": false
  },
  {
    "version": "11.1.0",
    "released-on": "2023/11/02 12:02:50",
    "latest": "no",
    "preferred": false,
    "base": true
  }
]
```

### Fields

- `version`: Release string (e.g. `11.2.6` or `11.1.13-h3`).
- `released-on`: Release timestamp from the firewall (`YYYY/MM/DD HH:mm:ss`).
- `latest`: Raw `latest` flag returned by the firewall XML API (`"yes"` or
  `"no"`); not guaranteed unique across cycles (multiple branches can carry
  `"yes"` at once).
- `preferred`: `true` if Palo Alto currently recommends this release for production.
- `base`: `true` if this is a baseline image required before installing
  maintenance releases in the feature family.

A release has both flags set to `false` when it is neither a base image nor
currently preferred. Flags update on every run as Palo Alto adjusts guidance.

## Usage examples

### Read local JSON with PowerShell

```powershell
$panosVersions = Get-Content -Raw -Path '.\PaloAltoVersions.json' | ConvertFrom-Json

# Filter preferred releases
$preferred = $panosVersions | Where-Object { $_.preferred -eq $true }
$preferred | Select-Object version, released-on, latest
```

### Fetch directly from GitHub

```powershell
$url = 'https://raw.githubusercontent.com/mrjcap/panos-versions/master/PaloAltoVersions.json'
$panosVersions = Invoke-RestMethod -Uri $url
```

### Select a target release

```powershell
# Pick preferred releases first, fall back to base
$target = $panosVersions | Where-Object { $_.preferred -eq $true }
if (-not $target) {
    $target = $panosVersions | Where-Object { $_.base -eq $true }
}

$target | Select-Object version, preferred, base, latest
```

## Release guidance endpoints

Palo Alto exposes release guidance through operational CLI commands and their
XML API counterparts:

- Preferred releases: `request system software info preferred`

  ```text
  https://<firewall>/api/?type=op&cmd=<request><system><software><info><preferred></preferred></info></software></system></request>
  ```

- Base releases: `request system software info base`

  ```text
  https://<firewall>/api/?type=op&cmd=<request><system><software><info><base></base></info></software></system></request>
  ```

## Automated endoflife.date updates

A GitHub Actions workflow ([`update-endoflife.yml`](.github/workflows/update-endoflife.yml))
acts as a level-triggered reconciler to keep
[endoflife.date](https://github.com/endoflife-date/endoflife.date) in sync:

1. Runs on pushes modifying `PaloAltoVersions.json`, every 6 hours on a schedule
   (`17 */6 * * *`), or via manual `workflow_dispatch`.
2. Shallow-fetches upstream `master` directly into `upstream/` and runs
   `.github/scripts/update_panos_endoflife.py` against `products/pan-os.md`.
3. Queries the upstream REST `/pulls` API for an open PR on
   `<fork-owner>:update-panos-versions`:
   - If one exists with only bot-authored commits, updates the fork branch in
     place with `--force-with-lease` and keeps any maintainer-edited PR title.
   - Otherwise checks for any open `@me` PR whose title starts with `[pan-os]`;
     if none exists, pushes the branch and opens a PR with retry and
     ambiguous-failure recovery.

A companion CI workflow ([`ci.yml`](.github/workflows/ci.yml)) runs bytecode
compilation, unit tests (`python -W error -m unittest`) on Python 3.12 and 3.13,
and YAML plus `bash -n` validation on workflow `run:` blocks.

### Manual trigger

```bash
# Live run
gh workflow run update-endoflife.yml --repo mrjcap/panos-versions

# Dry run (checks for updates without pushing or creating/updating a PR)
gh workflow run update-endoflife.yml --repo mrjcap/panos-versions -f dry_run=true
```

### Workflow secrets and variables

| Name | Type | Required | Purpose |
| --- | --- | --- | --- |
| `ENDOFLIFE_PAT` | Secret | Yes | Pushes fork branch & manages upstream PRs |
| `FORK_REPO` | Variable | No | Fork slug (default: `mrjcap/endoflife.date`) |
| `GIT_NAME` | Variable | No | Commit author name (default: PAT login) |
| `GIT_EMAIL` | Variable | No | Commit email (default: PAT noreply) |
