# Agent Notes

## Git

- Do not add "Co-Authored-By" lines or any self-attribution in commit messages.

## Keep the working tree clean

- Keep shared agent instructions in `AGENTS.md` only. Don't add tool-specific instruction files or
  redirects. Keep this file focused on reusable workflows, not individual tournament updates.
- Check `git status --short` before and after each task. Leave only intentional project changes.
  Remove your own scratch files, even if ignored. Never delete pre-existing files without permission.
- Keep one-off scripts, scrape previews, simulations, screenshots, audits and logs outside the repo.
  Use `mktemp -d` or Python's `TemporaryDirectory()` and clean up when done. Don't create repo-local
  `tmp/`, `backups/`, `.private/` or other scratch folders, or hide them with `.gitignore`.
- For committed snapshots of `gp_tracker.db` and forecast files, use Git history. If you need to preserve
  uncommitted data, save a dated copy under `~/.local/share/gp/backups/` and report its path.
  Use SQLite's `.backup` for a live database. Never create `gp_tracker.db.backup-*` in the repo.
- Reuse `.venv`; don't create a second environment. For one-off checks use `python3 -B` and
  `pytest -p no:cacheprovider`. Keep logs in the terminal, as `./dev.sh` does.
- Keep backend modules in `server/`, frontend code in `client/`, reusable tools in `scripts/` and
  lasting documentation in `docs/`. Don't make project code or documentation depend on scratch files.
  Run backend commands from the repository root (`.venv/bin/python -B -m server.app` for Flask alone).

## Tournament Update Workflow

When a Grand Prix event is finished, update it in this order:

1. Scrape the finished event from Chess-Results.
   - Use the numeric Chess-Results tournament ID from `tnr<id>.aspx`.
   - Check available sections first. Open and Ladies sections may have different source tournament IDs.
   - The backend/admin scrape flow lives in `server/app.py`:
     - `/api/admin/scrape/sections`
     - `/api/admin/scrape/preview`
     - `/api/admin/scrape/validate`
     - `/api/admin/scrape/commit`
   - The admin UI for this flow is `client/app/admin/scrape/page.tsx`.

2. Validate results before committing rankings.
   - Validation uses `ResultValidator` in `server/tournaments/result_validator.py`.
   - It sets `result_status` values such as `valid`, `walkover`, `incomplete`, and `withdrawn`.
   - Rankings only count Kenyan players whose result status is `valid` or `NULL`.

3. Save tournament data through `Database.save_tournament(...)`.
   - Main persistence logic is in `server/db.py`.
   - Ladies sections should use `section='ladies'`.
   - Ladies tournament rows usually use an ID like `<open_id>_ladies` when stored under the open event family.
   - Preserve `source_id` when the Chess-Results source ID differs from the stored DB ID.

4. Recalculate rankings.
   - Use `db.recalculate_rankings(...)`.
   - Open rankings use Open-section results only.
   - Ladies rankings include female players from all sections and all players from Ladies sections.
   - `scripts/recalculate.py` recalculates all seasons.

5. Update upcoming/planned events.
   - Static upcoming/planned tournament data is in `client/lib/active-tournaments.ts`.
   - Once an event is scraped and saved as completed, remove it from `upcomingTournaments`.
   - If an event is postponed or not completed, update/move its static record instead of removing it.
   - Show the green rankings-update dot in the nav: set `RANKINGS_UPDATE_EXPIRES_AT` in
     `client/components/layout/main-nav.tsx` to 10:00 Nairobi time the morning after the update
     (e.g. `2026-11-23T10:00:00+03:00` for results published on November 22).

6. Regenerate the qualification forecast.
   - Run `python3 scripts/update_forecast.py` and commit `client/lib/qualification-forecast.json` with the data.
   - It reads `gp_tracker.db`, the upcoming events in `client/lib/active-tournaments.ts`, `client/lib/qualifiers.json`
     (Kenya #1, junior champion, excluded players; also used by the rankings page) and `data/fide_bio_ken.csv`.
   - Set `juniorChampion` in `client/lib/qualifiers.json` once the national junior championship is decided.
   - Kenya #1 is the top active Kenyan (top active Kenyan woman for Ladies) on the FIDE list named by
     `kenyaNumber1List`; until that list is in `data/fide_list.json`, `kenyaNumber1` is only the current leader and
     the forecast simulates the race. When that list is imported, set `kenyaNumber1` to its actual #1.
   - New events get default forecast settings; add an `EVENT_PARAMS` entry in `server/forecasting/qualification_model.py` when the
     format, draw or chance of a Ladies section is known.
   - Player pages show each odds change from the forecast published before the latest event, read from the existing
 `client/lib/qualification-forecast.json`; reruns after the same event keep that baseline. If the file was already
 regenerated for a new event before the previous one was pushed, pass the published forecast with `--baseline`
 (see the script's docstring).
 - The deploy workflow runs `python3 scripts/update_forecast.py --check` and fails if the forecast is stale.
     Player pages also hide the forecast when the API's tournaments differ from the modelled ones.
   - Current ratings come from the FIDE list in `data/fide_bio_ken.csv`, plus Chess-Results rating changes for events
 that ended after `rated_through` in `data/fide_list.json`. When FIDE publishes a new monthly list (the 1st), run
 `python3 scripts/update_fide_bio.py` (it also refreshes birth years and sex), then confirm `rated_through` covers
 exactly the events FIDE rated; edit it if an event was rated late. Then regenerate the forecast.
   - Published odds should only move when a Grand Prix event finishes. Ship model refinements (and FIDE list
     refreshes that arrive between events) together with the next event update, not on their own. Keep them on a
     branch until then. Before saving the new event, regenerate the forecast with the refined model on the pre-event
     data (`python3 scripts/update_forecast.py`). That rerun becomes the baseline, so each player's change reflects
     only the new event. Then save the event and regenerate again as usual.
 - If odds are deliberately published between events (for example when an event is added), measure the changes
 from the published odds with `--baseline <published.json> --rebaseline "<reason>"`; player pages then read
 "since <reason>". The next finished event resets this to the usual "since before <event>".

7. Deploy and verify cache revalidation.
   - A successful Fly deployment does not by itself refresh the frontend. Public API fetches use the Next.js Data Cache with the `gp-data` tag.
   - The Fly workflow must successfully call `https://www.1700chess.sh/api/revalidate` after deploying data.
   - Verify the public site, tournament detail, Open rankings, and Ladies rankings after deployment. Do not treat a correct Fly API response as sufficient proof that the frontend is fresh.

## Production Cache Revalidation

- `REVALIDATE_SECRET` must use the same strong value in GitHub Actions and the production Vercel project. The deployment workflow synchronizes that value to Fly for admin-triggered invalidation.
- Never print, log, commit, or expose the secret while testing. Load it from the relevant secret store or a protected temporary file and remove temporary files afterward.
- The canonical endpoint is `https://www.1700chess.sh/api/revalidate`. Do not use a host that redirects to `www`: HTTP clients may drop the `Authorization` header across a host redirect, and a redirect can otherwise look like a successful invalidation.
- Missing revalidation configuration is a deployment failure. Never silently skip invalidation and report success.
- Expected endpoint behavior:
  - An unauthenticated `POST` returns `401`. A `503` means Vercel does not have `REVALIDATE_SECRET` in that deployment.
  - An authenticated `POST` returns JSON containing `{"revalidated":true,"tag":"gp-data"}`.
- After revalidation, use a cache-busting query string when checking rendered production pages. Confirm that the new tournament appears, completed/upcoming counts are correct, and both ranking categories include the expected players.
- If the Fly API has new data but rendered pages do not, suspect the Next.js tagged Data Cache first. If static upcoming data changed but completed results did not, that is especially strong evidence that the frontend build deployed while the data cache remained stale.
- When adding or rotating this secret, redeploy Vercel so the route receives the new environment value. Also update GitHub Actions; the next Fly deployment will stage the same value on Fly.

## Known Footguns

- Some CLI scrape scripts currently have broken multiline string literals and may not compile:
  - `scripts/rescrape_all_tournaments.py`
  - `scripts/scrape_2026_tournaments.py`
  - `scripts/backfill_ladies_2025.py`
- The admin scrape path in `server/app.py` is the more reliable source of truth for the current workflow.
- A production database update can be correct while the public site remains stale. Compare the direct Fly API with cache-busted rendered pages and confirm that the revalidation workflow did not skip or redirect.

## Quick Checks

Useful local checks after an update:

```bash
sqlite3 -header -column gp_tracker.db "select id, name, short_name, start_date, end_date, location, rounds, section, source_id from tournaments order by start_date desc, name desc;"
sqlite3 -header -column gp_tracker.db "select season, count(*) from player_rankings group by season order by season desc;"
.venv/bin/python -B -m pytest -q -p no:cacheprovider scripts/
python3 -B scripts/update_forecast.py --check
```
