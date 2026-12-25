# Garmin AI

This repository is public. Never commit secrets, server addresses, real health data or planning notes.

## In a Claude Code cloud session

- `scripts/cloud.sh start` prepares the machine. `scripts/cloud.sh test` runs everything CI runs.
- `scripts/cloud.sh web` serves the website on invented data (`frontend/dev/mock-api.mjs`). Check screens there with the installed Chrome.
- There is no `.env` and no access to the server, the production database or real accounts. Do not ask for credentials or work around this. If a task needs them, say it has to be done on the Mac.
- Work on a branch and open a pull request. `gh pr` does not work here; use `gh api repos/omerdweck/garmin-ai/pulls`.
- Production is deployed by the "Deploy" workflow, only when the user asks. The approval in GitHub is the user's: never approve a waiting deployment, and never change rulesets, environments or secrets.
- Push before stopping: files that were not pushed can be lost with the machine.

## Everywhere

- Comments in code and configuration are in English.
- A new migration must follow the current head. Check for two heads after merging `main`.
