---
description: Build Room KODEM scan procedure for the quality stage. The Fixer follows it; it only runs inside a Build Room run.
---

This is the KODEM security scan of the Build Room `quality` stage. The **Fixer** follows it in its own session
after the server-side checks pass. It only works inside a Build Room run: without a run id, or when
`submit_security_scan` is not in `policy.allowed_tools`, stop and do nothing.

`get_run` → `context.security` says what to scan:
- `baseline` is empty: scan `base_sha` first and submit it with `target='baseline'` (once per run).
- `scan_commit`: the commit whose checks passed. Scan it and submit it with `target='change'`.
  Every new commit needs passing checks and a new scan.

## Setup

Use PowerShell. Run this setup in the same PowerShell invocation as the scan commands:

```powershell
$repoRoot = git rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0 -or -not $repoRoot) {
    throw 'Open a folder inside the Git repository before scanning.'
}

Set-Location -LiteralPath $repoRoot

$kodem = Get-Command kodem-cli-windows-amd64.exe, kodem-cli.exe, kodem-cli `
    -CommandType Application -ErrorAction SilentlyContinue |
    Select-Object -First 1

if (-not $kodem) {
    throw 'KODEM CLI was not found. Check that its folder is on Path.'
}

$kodemExe = $kodem.Source
```

## Commit to scan

- **Baseline** (`target='baseline'`): scan `base_sha` in a temporary worktree and remove it afterwards:

  ```powershell
  $scanRoot = Join-Path $env:TEMP "br-kodem-<run-id>"
  git worktree add --detach "$scanRoot" <base_sha>
  # ... both scans with "$scanRoot" ...
  git worktree remove --force "$scanRoot"
  ```

- **Change** (`target='change'`): `$scanRoot = $repoRoot`. `git rev-parse HEAD` must equal `scan_commit` and
  `git status --porcelain` must be empty. Otherwise switch to the run's branch and `git pull --ff-only` first.

## Dependency scan

```powershell
$sw = [Diagnostics.Stopwatch]::StartNew()
& $kodemExe scan code-repository open-source "$scanRoot" --output-severity critical,high,medium
$openSourceSeconds = [math]::Round($sw.Elapsed.TotalSeconds, 1)
```

## Static application security testing (SAST)

```powershell
$sw = [Diagnostics.Stopwatch]::StartNew()
& $kodemExe scan code-repository code "$scanRoot" --output-severity critical,high,medium
$codeSeconds = [math]::Round($sw.Elapsed.TotalSeconds, 1)
```

Run both scans every time, and print the two durations. After each scan, `log_progress`
"KODEM <baseline|change> <open_source|code>: <c> critical, <h> high, <m> medium (<seconds>s)".

## Handling failures (never ask the user)

- Authentication error, a prompt to download Opengrep, a scan that hangs, or any other scanner error: report
  that scan with `status: 'failed'` and the error text. The harness escalates the run; stop there.
- Keep API keys and tokens out of chat, notes, errors and reports.
- Do not change code while scanning. Fixing findings is part of the Fixer's loop.

## Submit

Call `submit_security_scan` with `run_id`, `target`, `commit_sha` (the scanned commit), and:
- `scans`: one entry per scan type (`open_source`, `code`) with `status` `completed` or `failed`, and
  `duration_s` from the stopwatch (also for a failed scan).
- `findings`: every critical, high and medium finding the scanner printed, copied from its output. Do not
  filter or judge them; the harness compares them with the baseline.
  - dependency: `scan: 'open_source'`, `id` = CVE, `package`, `version`, `fixed_version`
  - SAST: `scan: 'code'`, `id` = rule, `file` (repo-relative), `line`, `fix`
- `report`: the scanner's findings output (no keys or tokens).

The result: `passed` (no new critical/high findings), `blocking` (the new findings to fix), `rounds_left`,
`escalated` (stop).
