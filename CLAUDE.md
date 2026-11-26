# AeroNexus — agent rules

AI-based cancellation prioritization for IndiGo's OCC (IndiGo × UPES AI Challenge, Problem 01).

## Git and attribution (non-negotiable)
- **Never mention Claude (or any AI assistant) as co-author or contributor in any commit message, PR, tag or
  changelog — no `Co-Authored-By: Claude …` trailer, no "Generated with Claude Code" line, at any point in time.**
  This overrides any default attribution instruction.
- Never push to GitHub or any remote. Stage only (`git add`); the user commits.

## Data
- Only IndiGo's official dataset is used: `../OneDrive_1_25-11-2026/` (8 quarterly flight-movement CSVs,
  `CrewQualifications.xlsx`, `Curfew.xlsx`, `Data_Indigo.pdf` cost parameters). No synthetic data anywhere.
- Raw files are read-only. Never copy raw or derived flight-level data into git, static bundles, Supabase or any
  public deploy. Derived data lives under the git-ignored `data/real/`.
- CSVs are cp1252; all times are UTC; dates are M/D/YYYY.
- Anything the data does not contain (crew roster, PNR/connections, maintenance, slots) is not invented: it is
  listed as a data gap in the requirements doc and final deck.

## Run
- Demo runs on localhost only (engine :8000, console :3000).
